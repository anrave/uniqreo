#!/usr/bin/env python3
"""
Video Uniqueization Tool

Generates multiple unique copies of video files with different digital
fingerprints while maintaining visual/audio quality.

Usage:
    uv run uniq.py -n 5
"""

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path


SUPPORTED_FORMATS = {".mp4", ".mov", ".avi", ".mkv"}


def check_ffmpeg() -> bool:
    """Check if ffmpeg is available in PATH."""
    if shutil.which("ffmpeg") is None:
        print("ERROR: ffmpeg not found. Install it with: brew install ffmpeg")
        return False
    if shutil.which("ffprobe") is None:
        print("ERROR: ffprobe not found. Install it with: brew install ffmpeg")
        return False
    return True


def get_video_info(filepath: Path) -> dict | None:
    """Get video information using ffprobe."""
    try:
        cmd = [
            "ffprobe",
            "-v", "quiet",
            "-print_format", "json",
            "-show_format",
            "-show_streams",
            str(filepath)
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        return json.loads(result.stdout)
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        return None


def get_video_fps(info: dict) -> float:
    """Extract FPS from video info."""
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "video":
            fps_str = stream.get("r_frame_rate", "30/1")
            if "/" in fps_str:
                num, den = fps_str.split("/")
                return float(num) / float(den) if float(den) != 0 else 30.0
            return float(fps_str)
    return 30.0


def get_video_duration(info: dict) -> float:
    """Extract duration from video info."""
    # Try format duration first
    if "format" in info and "duration" in info["format"]:
        return float(info["format"]["duration"])
    # Fall back to stream duration
    for stream in info.get("streams", []):
        if "duration" in stream:
            return float(stream["duration"])
    return 0.0


def has_audio_stream(info: dict) -> bool:
    """Check if video has an audio stream."""
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "audio":
            return True
    return False


def generate_unique_params() -> dict:
    """Generate randomized parameters for uniqueization.

    All parameters use continuous ranges where possible to maximize
    uniqueness across many copies.
    """
    return {
        # Video encoding params (all continuous)
        "crf": random.uniform(18.0, 23.0),  # Float CRF for more variation
        "preset": random.choice(["medium", "slow", "slower"]),
        "gop_seconds": random.uniform(2.0, 10.0),

        # Subtle video adjustments (imperceptible but changes fingerprint)
        "brightness": random.uniform(-0.02, 0.02),  # -2% to +2%
        "contrast": random.uniform(0.98, 1.02),     # -2% to +2%
        "saturation": random.uniform(0.98, 1.02),   # -2% to +2%
        "noise_strength": random.uniform(0.5, 2.0), # Very subtle noise

        # Audio params (all continuous)
        "volume_db": random.uniform(-3.0, 1.0),
        "trim_ms": random.uniform(50.0, 200.0),  # Now continuous
        "pitch_shift": random.uniform(0.997, 1.003),
        "audio_bitrate": random.randint(126, 130),  # 126-130 kbps variation

        # Random timestamp for metadata
        "timestamp": datetime.now().isoformat(),

        # Unique seed for any additional randomization
        "seed": random.randint(0, 2**32 - 1),
    }


def process_video(
    input_path: Path,
    output_path: Path,
    params: dict,
    video_info: dict,
    verbose: bool = False
) -> bool:
    """Process a single video with uniqueization parameters."""
    fps = get_video_fps(video_info)
    duration = get_video_duration(video_info)
    has_audio = has_audio_stream(video_info)

    # Calculate GOP (keyframe interval) in frames
    gop = int(fps * params["gop_seconds"])

    # Calculate trim duration (remove small amount from end)
    trim_seconds = params["trim_ms"] / 1000.0
    new_duration = max(duration - trim_seconds, duration * 0.99)  # Don't trim more than 1%

    # Build video filter chain for subtle modifications
    video_filters = []

    # Subtle brightness/contrast/saturation adjustments (eq filter)
    video_filters.append(
        f"eq=brightness={params['brightness']:.4f}"
        f":contrast={params['contrast']:.4f}"
        f":saturation={params['saturation']:.4f}"
    )

    # Add very subtle noise (imperceptible but changes fingerprint)
    video_filters.append(
        f"noise=alls={params['noise_strength']:.2f}:allf=t"
    )

    # Build ffmpeg command
    cmd = [
        "ffmpeg",
        "-y",  # Overwrite output
        "-i", str(input_path),
    ]

    # Video encoding options with filters
    cmd.extend([
        "-vf", ",".join(video_filters),
        "-c:v", "libx264",
        "-preset", params["preset"],
        "-crf", f"{params['crf']:.2f}",
        "-g", str(gop),
    ])

    # Audio handling
    if has_audio:
        # Build audio filter chain
        audio_filters = []

        # Volume adjustment
        volume_factor = 10 ** (params["volume_db"] / 20)  # Convert dB to linear
        audio_filters.append(f"volume={volume_factor:.6f}")

        # Subtle pitch shift using asetrate and aresample
        audio_filters.append(f"asetrate=44100*{params['pitch_shift']:.6f}")
        audio_filters.append("aresample=44100")

        cmd.extend([
            "-c:a", "aac",
            "-b:a", f"{params['audio_bitrate']}k",
            "-af", ",".join(audio_filters),
        ])
    else:
        cmd.extend(["-an"])  # No audio

    # Duration trim
    cmd.extend(["-t", f"{new_duration:.3f}"])

    # Metadata stripping
    cmd.extend([
        "-map_metadata", "-1",
        "-metadata", f"creation_time={params['timestamp']}",
    ])

    # Output options
    cmd.extend([
        "-movflags", "+faststart",
        str(output_path)
    ])

    # Run ffmpeg
    try:
        if verbose:
            print(f"  Running: {' '.join(cmd)}")
            result = subprocess.run(cmd, check=True)
        else:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=True
            )
        return True
    except subprocess.CalledProcessError as e:
        if verbose:
            print(f"  ffmpeg error: {e}")
        else:
            stderr = e.stderr if hasattr(e, 'stderr') and e.stderr else "Unknown error"
            print(f"  ffmpeg error: {stderr[:200]}")
        return False


def find_video_files(input_dir: Path) -> list[Path]:
    """Find all supported video files in the input directory."""
    videos = []
    for f in input_dir.iterdir():
        if f.is_file() and f.suffix.lower() in SUPPORTED_FORMATS:
            videos.append(f)
    return sorted(videos)


def get_next_index(output_dir: Path, stem: str) -> int:
    """Find the next available index for output files.

    Scans existing files matching pattern {stem}-{N}.mp4 and returns N+1
    for the highest N found, or 1 if no matching files exist.
    """
    pattern = re.compile(rf"^{re.escape(stem)}-(\d+)\.mp4$")

    max_index = 0
    if output_dir.exists():
        for f in output_dir.iterdir():
            match = pattern.match(f.name)
            if match:
                index = int(match.group(1))
                max_index = max(max_index, index)

    return max_index + 1


def main():
    parser = argparse.ArgumentParser(
        description="Generate unique copies of video files with different digital fingerprints.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
    uv run uniq.py -n 5                    # Generate 5 copies of each input
    uv run uniq.py -n 3 -i custom_inputs/  # Custom input directory
    uv run uniq.py -n 2 -o custom_outputs/ # Custom output directory
        """
    )
    parser.add_argument(
        "-n", "--count",
        type=int,
        default=3,
        help="Number of unique copies to generate per input file (default: 3)"
    )
    parser.add_argument(
        "-i", "--input",
        type=Path,
        default=Path("inputs"),
        help="Input directory containing source videos (default: inputs/)"
    )
    parser.add_argument(
        "-o", "--output",
        type=Path,
        default=Path("outputs"),
        help="Output directory for generated copies (default: outputs/)"
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Show detailed ffmpeg output"
    )

    args = parser.parse_args()

    # Check ffmpeg availability
    if not check_ffmpeg():
        sys.exit(1)

    # Validate input directory
    if not args.input.exists():
        print(f"ERROR: Input directory '{args.input}' does not exist")
        sys.exit(1)

    if not args.input.is_dir():
        print(f"ERROR: '{args.input}' is not a directory")
        sys.exit(1)

    # Find video files
    video_files = find_video_files(args.input)
    if not video_files:
        print(f"ERROR: No video files found in '{args.input}'")
        print(f"Supported formats: {', '.join(sorted(SUPPORTED_FORMATS))}")
        sys.exit(1)

    # Create output directory
    args.output.mkdir(parents=True, exist_ok=True)

    # Process statistics
    total_files = len(video_files)
    total_copies = 0
    failed_files = []
    skipped_files = []

    print(f"\nProcessing {total_files} video file(s), generating {args.count} copies each...")
    print(f"Output directory: {args.output.absolute()}\n")

    for file_idx, video_file in enumerate(video_files, 1):
        print(f"[{file_idx}/{total_files}] {video_file.name}")

        # Get video info
        video_info = get_video_info(video_file)
        if video_info is None:
            print(f"  WARNING: Skipping '{video_file.name}': Unable to read video stream")
            skipped_files.append(video_file.name)
            continue

        # Find starting index for this file
        start_index = get_next_index(args.output, video_file.stem)

        # Generate copies
        for i in range(args.count):
            copy_idx = start_index + i
            output_name = f"{video_file.stem}-{copy_idx}.mp4"
            output_path = args.output / output_name

            params = generate_unique_params()

            print(f"  Creating copy {i + 1}/{args.count}: {output_name}")
            if args.verbose:
                print(f"    CRF: {params['crf']:.2f}, GOP: {params['gop_seconds']:.2f}s, "
                      f"Noise: {params['noise_strength']:.2f}")
                print(f"    Brightness: {params['brightness']:+.4f}, Contrast: {params['contrast']:.4f}, "
                      f"Saturation: {params['saturation']:.4f}")
                print(f"    Volume: {params['volume_db']:+.2f}dB, Pitch: {params['pitch_shift']:.6f}, "
                      f"Audio: {params['audio_bitrate']}kbps")

            success = process_video(
                video_file,
                output_path,
                params,
                video_info,
                verbose=args.verbose
            )

            if success:
                total_copies += 1
                print(f"    ✓ Created successfully")
            else:
                failed_files.append(f"{video_file.name} -> {output_name}")
                print(f"    ✗ Failed")

    # Print summary
    print("\n" + "=" * 50)
    print("SUMMARY")
    print("=" * 50)
    print(f"Files processed: {total_files}")
    print(f"Copies created:  {total_copies}")

    if skipped_files:
        print(f"Skipped files:   {len(skipped_files)}")
        for name in skipped_files:
            print(f"  - {name}")

    if failed_files:
        print(f"Failed copies:   {len(failed_files)}")
        for name in failed_files:
            print(f"  - {name}")

    print(f"\nOutput directory: {args.output.absolute()}")

    # Exit code
    if failed_files or skipped_files:
        sys.exit(1)


if __name__ == "__main__":
    main()
