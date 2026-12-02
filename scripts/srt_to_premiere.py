#!/usr/bin/env python3
"""
srt_to_premiere.py — Convert a media file + SRT transcript into a Premiere-
importable FCP7 XML, with cues placed as timeline markers.

Also supports a parallel SRT passthrough so Premiere's native caption import
can be used alongside the XML.

Usage:
    srt_to_premiere.py <media_file> <srt_file> --out <output.xml>
                       [--mode markers|captions|both]
                       [--name "Sequence Name"]
                       [--max-marker-name 50]

Modes:
    markers  (default) — cues become timeline markers on the clip
    captions           — no markers; SRT is passed through for separate import
    both               — markers AND SRT passthrough

The passthrough SRT is written next to --out with the same basename + .srt.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from fcp7_builder import FCP7Sequence, refuse_overwrite  # noqa: E402
from media_probe import probe  # noqa: E402


@dataclass
class SrtCue:
    index: int
    start_seconds: float
    end_seconds: float
    text: str


def parse_srt(path: str | Path) -> list[SrtCue]:
    """Parse a SubRip file into cues. Handles CRLF/LF and comma/period ms separators."""
    raw = Path(path).read_text(encoding="utf-8-sig")  # strip BOM if present
    # Split on blank lines (handle both \r\n and \n)
    blocks = [b.strip() for b in raw.replace("\r\n", "\n").split("\n\n") if b.strip()]
    cues: list[SrtCue] = []
    for block in blocks:
        lines = block.split("\n")
        if len(lines) < 2:
            continue
        try:
            idx = int(lines[0].strip())
        except ValueError:
            # Some SRTs omit the index line
            idx = len(cues) + 1
            lines = [""] + lines
        tc_line = lines[1]
        if "-->" not in tc_line:
            continue
        start_str, end_str = [s.strip() for s in tc_line.split("-->")]
        text = "\n".join(lines[2:]).strip()
        cues.append(SrtCue(
            index=idx,
            start_seconds=_srt_time_to_seconds(start_str),
            end_seconds=_srt_time_to_seconds(end_str),
            text=text,
        ))
    return cues


def _srt_time_to_seconds(tc: str) -> float:
    """'00:00:01,500' or '00:00:01.500' -> 1.5"""
    tc = tc.replace(",", ".")
    h, m, rest = tc.split(":")
    s, _, ms = rest.partition(".")
    ms = ms or "0"
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")[:3]) / 1000


def seconds_to_frames(seconds: float, timebase: int, ntsc: bool) -> int:
    """Real-world seconds -> frame count at nominal timebase.

    Note: uses ACTUAL fps (with NTSC pulldown) because SRT times are wall-clock.
    """
    actual_fps = (timebase * 1000 / 1001) if ntsc else float(timebase)
    return round(seconds * actual_fps)


def build_sequence(media_file: str | Path, srt_cues: list[SrtCue], *,
                    name: str, mode: str, max_marker_name: int) -> FCP7Sequence:
    meta = probe(media_file)

    seq = FCP7Sequence(
        name=name,
        timebase=meta["timebase"],
        ntsc=meta["ntsc"],
        width=meta["width"] or 1920,
        height=meta["height"] or 1080,
        sample_rate=meta["sample_rate"] or 48000,
    )
    clip = seq.add_clip(meta, start_frame=0)

    if mode in ("markers", "both"):
        tb = meta["timebase"]
        ntsc = meta["ntsc"]
        for cue in srt_cues:
            start_frame = seconds_to_frames(cue.start_seconds, tb, ntsc)
            end_frame = seconds_to_frames(cue.end_seconds, tb, ntsc)
            # Compact single-line label for the marker UI
            flat = " ".join(cue.text.split())
            label = flat if len(flat) <= max_marker_name else flat[:max_marker_name - 1] + "…"
            clip.add_marker(
                frame=start_frame,
                name=label,
                comment=cue.text,
                duration_frames=max(0, end_frame - start_frame),
            )

    return seq


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Build a Premiere-importable FCP7 XML from media + SRT.",
    )
    ap.add_argument("media_file", help="video/audio file (the clip on the timeline)")
    ap.add_argument("srt_file", help="SubRip transcript")
    ap.add_argument("--out", required=True, help="output .xml path")
    ap.add_argument("--mode", choices=("markers", "captions", "both"),
                    default="markers",
                    help="markers: cues as clip markers (default); "
                         "captions: no markers, SRT passthrough; "
                         "both: markers + SRT passthrough")
    ap.add_argument("--name", default=None, help="sequence name (default: media filename)")
    ap.add_argument("--max-marker-name", type=int, default=50,
                    help="truncate marker labels to this length (default 50)")
    args = ap.parse_args()

    media = Path(args.media_file).expanduser().resolve()
    srt = Path(args.srt_file).expanduser().resolve()
    out = Path(args.out).expanduser().resolve()

    passthrough = out.with_suffix(".srt") if args.mode in ("captions", "both") else None
    refuse_overwrite([media, srt], [out, passthrough if passthrough != srt else None])
    if not media.exists():
        print(f"error: media file not found: {media}", file=sys.stderr)
        return 1
    if not srt.exists():
        print(f"error: srt file not found: {srt}", file=sys.stderr)
        return 1

    name = args.name or media.stem
    cues = parse_srt(srt)
    print(f"parsed {len(cues)} cues from {srt.name}")

    seq = build_sequence(
        media, cues,
        name=name,
        mode=args.mode,
        max_marker_name=args.max_marker_name,
    )
    written = seq.write(out)
    print(f"wrote {written}")

    if args.mode in ("captions", "both"):
        if passthrough.resolve() != srt.resolve():
            shutil.copy2(srt, passthrough)
            print(f"copied SRT passthrough to {passthrough}")
        else:
            print(f"SRT already in place at {passthrough}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
