#!/usr/bin/env python3
"""
media_probe.py — ffprobe wrapper for FCP7 XML generation.

Probes a media file and returns a normalized dict with everything the FCP7
builder needs: duration in seconds and frames, (timebase, ntsc) rate tuple,
resolution, audio metadata, and a `is_still` flag.

Handles video, audio-only, still images (jpg/png), and PDFs (treated as stills).

Usage:
    from media_probe import probe
    meta = probe("/path/to/clip.mp4")

CLI:
    python media_probe.py /path/to/clip.mp4
"""
from __future__ import annotations

import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any

STILL_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tiff", ".webp"}
AUDIO_EXTS = {".wav", ".mp3", ".aif", ".aiff", ".flac", ".m4a", ".ogg"}

# Default duration for stills: 10 seconds at 29.97fps
STILL_DEFAULT_FRAMES = 300
STILL_DEFAULT_TIMEBASE = 30
STILL_DEFAULT_NTSC = True


def _ffprobe(path: str) -> dict[str, Any]:
    """Run ffprobe and return the parsed JSON."""
    cmd = [
        "ffprobe",
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


def _classify_rate(r_frame_rate: str) -> tuple[int, bool]:
    """ffprobe r_frame_rate string -> (timebase, ntsc)."""
    try:
        frac = Fraction(r_frame_rate)
        fps = float(frac)
    except (ValueError, ZeroDivisionError):
        return (30, True)

    # Nearest standard rate, integer and NTSC (x 1000/1001) candidates compared on equal terms, so exact 24/30/48/60
    # stay non-NTSC and 24000/1001 etc. stay NTSC; 29.97 written as 2997/100 still lands on NTSC 30.
    candidates = [(abs(fps - tb), tb, False) for tb in (24, 25, 30, 48, 50, 60)]
    candidates += [(abs(fps - tb * 1000 / 1001), tb, True) for tb in (24, 30, 48, 60)]
    dist, tb, ntsc = min(candidates)
    if dist < 0.06:   # nearest wins; 30 and 29.97 are 0.03 apart
        return (tb, ntsc)

    # Fallback: round and mark non-NTSC
    return (max(1, round(fps)), False)


def probe(path: str | Path) -> dict[str, Any]:
    """
    Probe a media file and return normalized metadata.

    Returns a dict with keys:
        path: str (absolute)
        name: str (filename)
        is_still: bool
        is_audio_only: bool
        duration_seconds: float
        duration_frames: int (at timebase rate)
        timebase: int
        ntsc: bool
        width: int (0 for audio-only)
        height: int (0 for audio-only)
        sample_rate: int (0 if no audio)
        audio_channels: int (0 if no audio)
    """
    path = Path(path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(str(path))

    ext = path.suffix.lower()

    # Stills: don't bother with ffprobe for full metadata, use image dims
    if ext in STILL_EXTS:
        width, height = _probe_image_dimensions(path)
        return {
            "path": str(path),
            "name": path.name,
            "is_still": True,
            "is_audio_only": False,
            "duration_seconds": STILL_DEFAULT_FRAMES / (STILL_DEFAULT_TIMEBASE * 1000 / 1001),
            "duration_frames": STILL_DEFAULT_FRAMES,
            "timebase": STILL_DEFAULT_TIMEBASE,
            "ntsc": STILL_DEFAULT_NTSC,
            "width": width,
            "height": height,
            "sample_rate": 0,
            "audio_channels": 0,
        }

    # Video or audio file
    data = _ffprobe(str(path))
    streams = data.get("streams", [])
    fmt = data.get("format", {})
    duration_seconds = float(fmt.get("duration", 0.0))

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    is_audio_only = video_stream is None and audio_stream is not None

    if video_stream:
        timebase, ntsc = _classify_rate(video_stream.get("r_frame_rate", "30000/1001"))
        width = int(video_stream.get("width", 0))
        height = int(video_stream.get("height", 0))
    else:
        # Audio-only: fall back to still defaults for rate
        timebase = STILL_DEFAULT_TIMEBASE
        ntsc = STILL_DEFAULT_NTSC
        width = 0
        height = 0

    actual_fps = (timebase * 1000 / 1001) if ntsc else float(timebase)
    duration_frames = round(duration_seconds * actual_fps)

    # Embedded start timecode (Sony/Resolve/Premiere exports carry one). The XML must
    # carry it too: Resolve links clips by timecode extents (observed on Resolve, 2026).
    timecode = (fmt.get("tags") or {}).get("timecode") or next(
        ((s.get("tags") or {}).get("timecode") for s in streams if (s.get("tags") or {}).get("timecode")), None)

    if audio_stream:
        sample_rate = int(audio_stream.get("sample_rate", 0))
        audio_channels = int(audio_stream.get("channels", 0))
    else:
        sample_rate = 0
        audio_channels = 0

    return {
        "path": str(path),
        "name": path.name,
        "is_still": False,
        "is_audio_only": is_audio_only,
        "duration_seconds": duration_seconds,
        "duration_frames": duration_frames,
        "timebase": timebase,
        "ntsc": ntsc,
        "width": width,
        "height": height,
        "sample_rate": sample_rate,
        "audio_channels": audio_channels,
        "timecode": timecode,
    }


def _probe_image_dimensions(path: Path) -> tuple[int, int]:
    """Get (width, height) of an image. Tries ffprobe, falls back to 1920x1080."""
    try:
        cmd = [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height",
            "-of", "csv=p=0",
            str(path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        w, h = result.stdout.strip().split(",")
        return (int(w), int(h))
    except Exception:
        return (1920, 1080)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print("usage: media_probe.py <path>\n\nPrint the normalized ffprobe metadata the FCP7 builder uses, as JSON.",
              file=sys.stdout if len(sys.argv) > 1 else sys.stderr)
        sys.exit(0 if len(sys.argv) > 1 else 1)
    meta = probe(sys.argv[1])
    print(json.dumps(meta, indent=2))
