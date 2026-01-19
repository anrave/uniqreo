#!/usr/bin/env python3
"""
Video Comparison Tool

Compares two video files and reports differences in fingerprints,
metadata, and quality metrics.

Usage:
    uv run compare.py video1.mp4 video2.mp4
    uv run compare.py original.mp4 outputs/original-1.mp4 --detailed
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def check_ffmpeg() -> bool:
    """Check if ffmpeg is available in PATH."""
    if shutil.which("ffmpeg") is None:
        print("ERROR: ffmpeg not found. Install it with: brew install ffmpeg")
        return False
    if shutil.which("ffprobe") is None:
        print("ERROR: ffprobe not found. Install it with: brew install ffmpeg")
        return False
    return True


def get_file_md5(filepath: Path) -> str:
    """Calculate MD5 hash of a file."""
    hash_md5 = hashlib.md5()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            hash_md5.update(chunk)
    return hash_md5.hexdigest()


def get_file_size(filepath: Path) -> int:
    """Get file size in bytes."""
    return filepath.stat().st_size


def format_size(size_bytes: int) -> str:
    """Format file size in human readable form."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.2f} KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f} MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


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


def get_keyframes(filepath: Path) -> list[float]:
    """Extract keyframe timestamps from video."""
    try:
        cmd = [
            "ffprobe",
            "-v", "quiet",
            "-select_streams", "v:0",
            "-skip_frame", "nokey",
            "-show_entries", "frame=pts_time",
            "-print_format", "json",
            str(filepath)
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        data = json.loads(result.stdout)
        keyframes = []
        for frame in data.get("frames", []):
            pts = frame.get("pts_time")
            if pts is not None:
                keyframes.append(float(pts))
        return keyframes
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        return []


def get_volume_stats(filepath: Path) -> dict:
    """Get audio volume statistics using volumedetect filter."""
    try:
        cmd = [
            "ffmpeg",
            "-i", str(filepath),
            "-af", "volumedetect",
            "-vn",
            "-f", "null",
            "-"
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        stderr = result.stderr

        stats = {}
        patterns = {
            "mean_volume": r"mean_volume:\s*([-\d.]+)\s*dB",
            "max_volume": r"max_volume:\s*([-\d.]+)\s*dB",
        }
        for key, pattern in patterns.items():
            match = re.search(pattern, stderr)
            if match:
                stats[key] = float(match.group(1))

        return stats
    except subprocess.CalledProcessError:
        return {}


def calculate_ssim_psnr(video1: Path, video2: Path) -> dict:
    """Calculate SSIM and PSNR between two videos."""
    metrics = {"ssim": None, "psnr": None}

    try:
        # Calculate SSIM
        cmd = [
            "ffmpeg",
            "-i", str(video1),
            "-i", str(video2),
            "-lavfi", "ssim=stats_file=-",
            "-f", "null",
            "-"
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        # Look for the All: line in stderr
        ssim_match = re.search(r"All:([\d.]+)", result.stderr)
        if ssim_match:
            metrics["ssim"] = float(ssim_match.group(1))
    except subprocess.CalledProcessError:
        pass

    try:
        # Calculate PSNR
        cmd = [
            "ffmpeg",
            "-i", str(video1),
            "-i", str(video2),
            "-lavfi", "psnr=stats_file=-",
            "-f", "null",
            "-"
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        # Look for average psnr in stderr
        psnr_match = re.search(r"average:([\d.]+)", result.stderr)
        if psnr_match:
            psnr_val = float(psnr_match.group(1))
            if psnr_val < 100:  # inf means identical
                metrics["psnr"] = psnr_val
    except subprocess.CalledProcessError:
        pass

    return metrics


def extract_stream_info(info: dict, stream_type: str) -> dict | None:
    """Extract stream information for a specific type."""
    for stream in info.get("streams", []):
        if stream.get("codec_type") == stream_type:
            return stream
    return None


def format_keyframes(keyframes: list[float], max_show: int = 6) -> str:
    """Format keyframe positions for display."""
    if not keyframes:
        return "N/A"
    if len(keyframes) <= max_show:
        return ",".join(f"{k:.1f}" for k in keyframes)
    else:
        shown = keyframes[:max_show]
        return ",".join(f"{k:.1f}" for k in shown) + f"... ({len(keyframes)} total)"


def ssim_quality_label(ssim: float | None) -> str:
    """Get quality label for SSIM value."""
    if ssim is None:
        return "N/A"
    if ssim >= 0.99:
        return "Virtually identical"
    elif ssim >= 0.95:
        return "Visually identical"
    elif ssim >= 0.90:
        return "Very similar"
    elif ssim >= 0.80:
        return "Similar"
    else:
        return "Different"


def psnr_quality_label(psnr: float | None) -> str:
    """Get quality label for PSNR value."""
    if psnr is None:
        return "N/A (identical)"
    if psnr >= 50:
        return "Excellent quality"
    elif psnr >= 40:
        return "Good quality"
    elif psnr >= 30:
        return "Acceptable quality"
    else:
        return "Poor quality"


def print_report(video1: Path, video2: Path, detailed: bool = False):
    """Print comparison report."""
    print("Analyzing videos...")

    # Gather all information
    info1 = get_video_info(video1)
    info2 = get_video_info(video2)

    if info1 is None:
        print(f"ERROR: Could not read video info from {video1}")
        return
    if info2 is None:
        print(f"ERROR: Could not read video info from {video2}")
        return

    md5_1 = get_file_md5(video1)
    md5_2 = get_file_md5(video2)

    size1 = get_file_size(video1)
    size2 = get_file_size(video2)

    keyframes1 = get_keyframes(video1)
    keyframes2 = get_keyframes(video2)

    volume1 = get_volume_stats(video1)
    volume2 = get_volume_stats(video2)

    metrics = calculate_ssim_psnr(video1, video2)

    vstream1 = extract_stream_info(info1, "video")
    vstream2 = extract_stream_info(info2, "video")

    astream1 = extract_stream_info(info1, "audio")
    astream2 = extract_stream_info(info2, "audio")

    duration1 = float(info1.get("format", {}).get("duration", 0))
    duration2 = float(info2.get("format", {}).get("duration", 0))

    size_diff = ((size2 - size1) / size1 * 100) if size1 > 0 else 0

    # Table formatting
    W = 70  # total width
    C1 = 16  # label column
    C2 = 24  # video 1 column
    C3 = 24  # video 2 column

    def hline(left: str, mid: str, right: str, fill: str = "─"):
        return f"{left}{fill * (C1 + 1)}{mid}{fill * (C2 + 1)}{mid}{fill * (C3 + 1)}{right}"

    def row(label: str, v1: str, v2: str, note: str = ""):
        v2_with_note = f"{v2} {note}".strip()
        return f"│ {label:<{C1}}│ {v1:<{C2}}│ {v2_with_note:<{C3}}│"

    def section(title: str):
        return f"│ {title:<{W - 2}}│"

    def header():
        return f"│ {'':<{C1}}│ {'Video 1':<{C2}}│ {'Video 2':<{C3}}│"

    # Build report
    print()
    print(hline("┌", "┬", "┐"))
    title = "VIDEO COMPARISON REPORT"
    print(f"│{title:^{W}}│")
    print(hline("├", "┼", "┤"))

    # File names
    name1 = video1.name[:C2 - 1] if len(video1.name) > C2 else video1.name
    name2 = video2.name[:C3 - 1] if len(video2.name) > C3 else video2.name
    print(row("File", name1, name2))
    print(hline("├", "┼", "┤"))

    # File Info
    size_note = f"({size_diff:+.0f}%)" if abs(size_diff) >= 1 else "="
    print(row("Size", format_size(size1), format_size(size2), size_note))

    hash_note = "DIFFERENT" if md5_1 != md5_2 else "SAME"
    print(row("MD5", md5_1[:16], md5_2[:16], hash_note))

    dur_note = "=" if abs(duration1 - duration2) < 0.01 else f"Δ{abs(duration2-duration1):.3f}s"
    print(row("Duration", f"{duration1:.3f}s", f"{duration2:.3f}s", dur_note))

    print(hline("├", "┼", "┤"))

    # Video Stream
    if vstream1 and vstream2:
        codec1 = vstream1.get("codec_name", "N/A")
        codec2 = vstream2.get("codec_name", "N/A")
        print(row("Video codec", codec1, codec2, "=" if codec1 == codec2 else ""))

        bitrate1 = int(vstream1.get("bit_rate", 0) or info1.get("format", {}).get("bit_rate", 0) or 0)
        bitrate2 = int(vstream2.get("bit_rate", 0) or info2.get("format", {}).get("bit_rate", 0) or 0)
        br1_str = f"{bitrate1 // 1000} kbps" if bitrate1 else "N/A"
        br2_str = f"{bitrate2 // 1000} kbps" if bitrate2 else "N/A"
        print(row("Bitrate", br1_str, br2_str))

        res1 = f"{vstream1.get('width', '?')}x{vstream1.get('height', '?')}"
        res2 = f"{vstream2.get('width', '?')}x{vstream2.get('height', '?')}"
        print(row("Resolution", res1, res2, "=" if res1 == res2 else ""))

        fps1 = vstream1.get("r_frame_rate", "N/A")
        fps2 = vstream2.get("r_frame_rate", "N/A")
        print(row("Frame rate", str(fps1), str(fps2), "=" if fps1 == fps2 else ""))

        kf_note = "=" if keyframes1 == keyframes2 else "DIFFERENT"
        print(row("Keyframes", f"{len(keyframes1)} frames", f"{len(keyframes2)} frames", kf_note))

    print(hline("├", "┼", "┤"))

    # Audio Stream
    if astream1 and astream2:
        profile1 = astream1.get("profile", astream1.get("codec_name", "N/A"))
        profile2 = astream2.get("profile", astream2.get("codec_name", "N/A"))
        print(row("Audio codec", str(profile1), str(profile2), "=" if profile1 == profile2 else ""))

        mean_vol1 = volume1.get("mean_volume")
        mean_vol2 = volume2.get("mean_volume")
        vol1_str = f"{mean_vol1:.1f} dB" if mean_vol1 is not None else "N/A"
        vol2_str = f"{mean_vol2:.1f} dB" if mean_vol2 is not None else "N/A"
        vol_diff = ""
        if mean_vol1 is not None and mean_vol2 is not None:
            vol_diff = f"Δ{abs(mean_vol2-mean_vol1):.1f}dB"
        print(row("Mean volume", vol1_str, vol2_str, vol_diff))

        sr1 = astream1.get("sample_rate", "N/A")
        sr2 = astream2.get("sample_rate", "N/A")
        print(row("Sample rate", f"{sr1} Hz", f"{sr2} Hz", "=" if sr1 == sr2 else ""))
    elif not astream1 and not astream2:
        print(row("Audio", "None", "None", "="))
    else:
        print(row("Audio", "Present" if astream1 else "None", "Present" if astream2 else "None", "MISMATCH"))

    print(hline("├", "┴", "┤"))

    # Similarity Metrics
    ssim = metrics.get("ssim")
    psnr = metrics.get("psnr")

    ssim_str = f"{ssim:.4f}" if ssim else "N/A"
    ssim_label = ssim_quality_label(ssim)
    print(f"│ {'SSIM':<12} {ssim_str:<10} {ssim_label:<{W - 26}}│")

    psnr_str = f"{psnr:.1f} dB" if psnr else "inf (identical)"
    psnr_label = psnr_quality_label(psnr)
    print(f"│ {'PSNR':<12} {psnr_str:<10} {psnr_label:<{W - 26}}│")

    print(hline("├", "─", "┤"))

    # Verdict
    is_unique = md5_1 != md5_2
    keyframes_different = keyframes1 != keyframes2
    quality_good = (ssim is None or ssim >= 0.95) and (psnr is None or psnr >= 30)

    if is_unique and keyframes_different and quality_good:
        verdict = "✓ UNIQUE - Different fingerprints, good quality"
    elif is_unique and quality_good:
        verdict = "✓ UNIQUE - Different fingerprints"
    elif is_unique:
        verdict = "⚠ UNIQUE - Quality degradation detected"
    else:
        verdict = "✗ IDENTICAL - Same file"

    print(f"│{verdict:^{W}}│")
    print(f"└{'─' * W}┘")

    # Detailed output
    if detailed:
        print("\n─── Detailed Information ───\n")

        print(f"Video 1: {video1}")
        print(f"  MD5: {md5_1}")
        print(f"  Keyframes ({len(keyframes1)}): {', '.join(f'{k:.2f}' for k in keyframes1)}")

        print(f"\nVideo 2: {video2}")
        print(f"  MD5: {md5_2}")
        print(f"  Keyframes ({len(keyframes2)}): {', '.join(f'{k:.2f}' for k in keyframes2)}")


def main():
    parser = argparse.ArgumentParser(
        description="Compare two video files and report differences in fingerprints and quality.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
    uv run compare.py video1.mp4 video2.mp4
    uv run compare.py original.mp4 outputs/original-1.mp4 --detailed
        """
    )
    parser.add_argument(
        "video1",
        type=Path,
        help="First video file (usually original)"
    )
    parser.add_argument(
        "video2",
        type=Path,
        help="Second video file (usually processed)"
    )
    parser.add_argument(
        "-d", "--detailed",
        action="store_true",
        help="Show detailed frame-by-frame analysis"
    )
    parser.add_argument(
        "-e", "--extract-frames",
        action="store_true",
        help="Extract and save comparison frames"
    )

    args = parser.parse_args()

    # Check ffmpeg availability
    if not check_ffmpeg():
        sys.exit(1)

    # Validate input files
    if not args.video1.exists():
        print(f"ERROR: File not found: {args.video1}")
        sys.exit(1)
    if not args.video2.exists():
        print(f"ERROR: File not found: {args.video2}")
        sys.exit(1)

    # Run comparison
    print_report(args.video1, args.video2, detailed=args.detailed)

    if args.extract_frames:
        print("\nNote: Frame extraction not implemented in this version.")


if __name__ == "__main__":
    main()
