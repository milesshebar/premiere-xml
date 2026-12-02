#!/usr/bin/env python3
"""
fcp7_builder.py — Build FCP7 xmeml files that Adobe Premiere Pro imports reliably.

This module encodes lessons learned importing generated XML into Premiere. Use it instead of rewriting XML generation from scratch.

Key design choices (see ../SKILL.md for the why):
  - Top-level is <sequence>, not <project><bin> (Premiere silently drops project/bin)
  - xmeml version="4" (most broadly compatible)
  - pproTicks computed with correct 1001/1000 NTSC multiplier on every clipitem
  - File-ID reuse: first instance gets the full <file> element, subsequent instances
    get a bare <file id="..."/> reference (matches FCP7 masterclip behavior)
  - Premiere-specific audio attributes (premiereTrackType, premiereChannelType,
    currentExplodedTrackIndex) always set, or audio routing breaks
  - Non-drop-frame timecode only

Usage:
    from fcp7_builder import FCP7Sequence
    from media_probe import probe

    seq = FCP7Sequence(name="My Sequence", timebase=30, ntsc=True, width=1920, height=1080)
    meta = probe("/path/to/clip.mp4")
    clip = seq.add_clip(meta, start_frame=0)
    clip.add_marker(frame=90, name="Intro")
    seq.write("/tmp/out.xml")
"""
from __future__ import annotations

import math
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote
from xml.dom import minidom

PPRO_TICKS_PER_SEC = 254016000000


def _sub(parent: ET.Element, tag: str, text: Any = None, **attrs: str) -> ET.Element:
    """Append a child element. `text` is stringified; attrs set on the element."""
    el = ET.SubElement(parent, tag, {k: str(v) for k, v in attrs.items()})
    if text is not None:
        el.text = str(text)
    return el


def refuse_overwrite(inputs, outputs) -> None:
    """Exit (status 1) if any output path is, or links to, any input path: no script here ever writes over a file it
    reads. Outputs that don't exist yet are compared by resolved path."""
    import os
    import sys
    ins = [str(i) for i in inputs if i]
    for out in (str(o) for o in outputs if o):
        for src in ins:
            if os.path.realpath(out) == os.path.realpath(src) or (
                    os.path.exists(out) and os.path.exists(src) and os.path.samefile(out, src)):
                sys.exit(f"{out} is the same file as the input {src}: write to a new path")


def premiere_url_path(path: str) -> str:
    """Percent-encode a path the way Premiere's own xmeml exports do: ONLY spaces, '%', control characters and
    non-ASCII (as UTF-8 bytes). Every other ASCII character stays raw (& ( ) ' + [ ] * ? ...; the XML writer escapes &).
    Premiere does not decode %26 and friends: "Salt %26 Pepper.mp4" came in as "Salt  Pepper.mp4" and went
    to Link Media (observed on Premiere 26.5.2, 2026). A survey of Premiere exports: raw _ . - * ' ? ( ) + [ ] " & |, encoded only space and UTF-8.
    """
    out = []
    for ch in path:
        if ch == "%" or ch == " " or ord(ch) < 33 or ord(ch) > 126:
            out.append(quote(ch, safe=""))
        else:
            out.append(ch)
    return "".join(out)


def make_pathurl(filepath: str | Path) -> str:
    """Build a Premiere-compatible file:// URL (localhost form, Premiere's own encoding; see premiere_url_path)."""
    path = str(Path(filepath).expanduser().resolve())
    return "file://localhost" + premiere_url_path(path)


def pathurl_to_path(url: str, *, xml_escaped: bool = False) -> str:
    """Inverse of make_pathurl: a <pathurl> value -> filesystem path. ElementTree hands you the text with XML entities
    already decoded; text pulled out with a regex still has them (&amp;), so pass xml_escaped=True there or every
    file with '&' in its name goes missing (observed, 2026)."""
    from html import unescape
    from urllib.parse import unquote
    if xml_escaped:
        url = unescape(url)
    for prefix in ("file://localhost/", "file:///", "file:/"):   # Premiere's form, RFC 8089 empty authority, short form
        if url.startswith(prefix):
            url = "/" + url[len(prefix):]
            break
    return unquote(url)   # only %XX sequences; '+' and other punctuation stay as written


def frames_to_ppro_ticks(frames: int, timebase: int, ntsc: bool) -> int:
    """Convert frames to Premiere internal ticks (254016000000 ticks/sec).
    NTSC multiplier (1001/1000) is applied when ntsc=True. Integer arithmetic throughout, so large counts stay exact."""
    num = int(frames) * PPRO_TICKS_PER_SEC * (1001 if ntsc else 1000)
    den = int(timebase) * 1000
    return (2 * num + den) // (2 * den)   # exact integer math, rounded half up (exact for 24/25/30/48/50/60)


def frames_to_tc(frames: int, timebase: int) -> str:
    """frames -> HH:MM:SS:FF (non-drop-frame)."""
    total_seconds, f = divmod(int(frames), timebase)
    h, rem = divmod(total_seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}:{f:02d}"


def convert_frames_across_rates(frames: int,
                                 from_tb: int, from_ntsc: bool,
                                 to_tb: int, to_ntsc: bool) -> int:
    """Convert a frame count between two rates, using real time as the pivot."""
    if from_tb == to_tb and from_ntsc == to_ntsc:
        return frames
    from_fps = (from_tb * 1000 / 1001) if from_ntsc else float(from_tb)
    to_fps = (to_tb * 1000 / 1001) if to_ntsc else float(to_tb)
    return round((frames / from_fps) * to_fps)


@dataclass
class Marker:
    name: str
    comment: str
    in_frame: int
    out_frame: int = -1  # -1 = point marker


@dataclass
class Clip:
    """One clipitem placed on a timeline track. Created via FCP7Sequence.add_clip()."""
    meta: dict[str, Any]           # from media_probe.probe()
    seq_start: int                  # timeline frame (at sequence rate)
    seq_end: int                    # timeline frame (at sequence rate)
    source_in: int                  # source frame (at clip's native rate)
    source_out: int                 # source frame (at clip's native rate)
    video_track: int                # 1-indexed; 0 = audio-only, skip video
    audio_track: int                # 1-indexed; 0 = video-only, skip audio
    clip_id: str
    file_id: str
    masterclip_id: str
    log_note: str = ""
    markers: list[Marker] = field(default_factory=list)

    def add_marker(self, frame: int | None = None, *,
                   timecode: str | None = None,
                   name: str = "", comment: str = "",
                   duration_frames: int = 0) -> None:
        """Add a timeline marker. Specify frame OR timecode (HH:MM:SS[:FF])."""
        if frame is None and timecode is None:
            raise ValueError("must pass frame= or timecode=")
        if frame is None:
            frame = _tc_to_frames(timecode, self.meta["timebase"])  # type: ignore[arg-type]
        out_frame = -1 if duration_frames == 0 else frame + duration_frames
        self.markers.append(Marker(
            name=name or timecode or f"frame-{frame}",
            comment=comment,
            in_frame=int(frame),
            out_frame=int(out_frame),
        ))


def df_timecode_to_frames(tc: str, timebase: int) -> int:
    """Drop-frame HH:MM:SS;FF (29.97 or 59.94) -> frame count. Drops 2 (or 4) frame numbers at the start of every minute
    except each tenth. Raises ValueError for other rates and for labels drop-frame skips (e.g. 00:01:00;00 at 29.97)."""
    if timebase not in (30, 60):
        raise ValueError(f"drop-frame timecode {tc!r} is only defined at 29.97 and 59.94 (timebase 30/60, NTSC)")
    h, m, s, f = (int(x) for x in tc.replace(";", ":").replace(".", ":").split(":"))
    drop = timebase // 15
    if not (0 <= m < 60 and 0 <= s < 60 and 0 <= f < timebase) or (s == 0 and m % 10 and f < drop):
        raise ValueError(f"{tc!r} is not a valid drop-frame timecode at timebase {timebase}")
    minutes = h * 60 + m
    return ((h * 3600 + m * 60 + s) * timebase + f) - drop * (minutes - minutes // 10)


def _tc_to_frames(tc: str, timebase: int) -> int:
    parts = tc.split(":")
    if len(parts) == 3:
        h, m, s = [int(p) for p in parts]
        f = 0
    elif len(parts) == 4:
        h, m, s, f = [int(p) for p in parts]
    else:
        raise ValueError(f"bad timecode: {tc}")
    return (h * 3600 + m * 60 + s) * timebase + f


class FCP7Sequence:
    """Build one FCP7 xmeml sequence that Premiere can import."""

    def __init__(self, name: str, *,
                 timebase: int = 30, ntsc: bool = True,
                 width: int = 1920, height: int = 1080,
                 sample_rate: int = 48000):
        self.name = name
        self.timebase = int(timebase)
        self.ntsc = bool(ntsc)
        self.width = int(width)
        self.height = int(height)
        self.sample_rate = int(sample_rate)
        self.uuid = str(uuid.uuid4())
        self.clips: list[Clip] = []
        self._clip_counter = 0
        self._file_counter = 0
        self._masterclip_counter = 0
        # filepath -> (file_id, masterclip_id) for reuse
        self._file_index: dict[str, tuple[str, str]] = {}

    # ------------------------------------------------------------------
    # building the sequence
    # ------------------------------------------------------------------

    def add_clip(self, meta: dict[str, Any], *,
                 start_frame: int,
                 duration_frames: int | None = None,
                 source_in_frame: int = 0,
                 video_track: int = 1,
                 audio_track: int = 1,
                 log_note: str = "") -> Clip:
        """
        Place a clip on the timeline.

        meta: dict from media_probe.probe()
        start_frame: timeline position (in SEQUENCE frames)
        duration_frames: how long the clip occupies on the timeline (in SEQUENCE frames).
                         Defaults to the clip's full native duration converted to sequence rate.
        source_in_frame: where the clip starts within its source file (CLIP native frames)
        video_track / audio_track: 1-indexed. Pass 0 to skip (e.g., 0 for video_track if audio-only).
        """
        clip_tb = meta["timebase"]
        clip_ntsc = meta["ntsc"]
        native_duration = meta["duration_frames"]

        if duration_frames is None:
            # Full clip, converted to sequence rate
            duration_frames = convert_frames_across_rates(
                native_duration - source_in_frame,
                clip_tb, clip_ntsc,
                self.timebase, self.ntsc,
            )

        # source_out in clip-native frames
        source_span_frames = convert_frames_across_rates(
            duration_frames,
            self.timebase, self.ntsc,
            clip_tb, clip_ntsc,
        )
        source_out_frame = source_in_frame + source_span_frames

        self._clip_counter += 1
        clip_id = f"clipitem-{self._clip_counter}"

        file_path = meta["path"]
        if file_path in self._file_index:
            file_id, masterclip_id = self._file_index[file_path]
        else:
            self._file_counter += 1
            self._masterclip_counter += 1
            file_id = f"file-{self._file_counter}"
            masterclip_id = f"masterclip-{self._masterclip_counter}"
            self._file_index[file_path] = (file_id, masterclip_id)

        # Audio-only: no video
        if meta.get("is_audio_only"):
            video_track = 0
        # No audio stream: no audio
        if meta.get("audio_channels", 0) == 0:
            audio_track = 0

        clip = Clip(
            meta=meta,
            seq_start=int(start_frame),
            seq_end=int(start_frame + duration_frames),
            source_in=int(source_in_frame),
            source_out=int(source_out_frame),
            video_track=video_track,
            audio_track=audio_track,
            clip_id=clip_id,
            file_id=file_id,
            masterclip_id=masterclip_id,
            log_note=log_note,
        )
        if not meta.get("is_still") and (clip_tb, bool(clip_ntsc)) != (self.timebase, self.ntsc):
            # Mixed rate: the clipitem's in/out are re-expressed at the sequence rate and clamped to the file, so
            # take the attainable length from there and use it for the timeline end too (end - start == out - in).
            _, _, _, src_in, src_out = self._clipitem_timing(clip)
            if src_out - src_in <= 0:
                raise ValueError(f"{meta['name']}: source in {source_in_frame} leaves nothing of the file to place")
            clip.seq_end = clip.seq_start + (src_out - src_in)
        self.clips.append(clip)
        return clip

    # ------------------------------------------------------------------
    # serialization
    # ------------------------------------------------------------------

    def to_element(self) -> ET.Element:
        """Return the <xmeml> root element."""
        root = ET.Element("xmeml", {"version": "4"})
        seq = _sub(root, "sequence", id="sequence-1")
        _sub(seq, "uuid", self.uuid)
        total_frames = max((c.seq_end for c in self.clips), default=0)
        _sub(seq, "duration", total_frames)
        self._append_rate(seq)
        _sub(seq, "name", self.name)
        media = _sub(seq, "media")
        self._seen_files: set[str] = set()   # file ids already defined in full (video and audio share it)

        # --- video ---
        video = _sub(media, "video")
        self._append_video_format(video)
        self._append_video_tracks(video)

        # --- audio ---
        audio = _sub(media, "audio")
        _sub(audio, "numOutputChannels", 2)
        self._append_audio_format(audio)
        self._append_audio_outputs(audio)
        self._append_audio_tracks(audio)

        return root

    def to_xml_string(self) -> str:
        """Return the full XML as a string, pretty-printed, with DOCTYPE."""
        root = self.to_element()
        rough = ET.tostring(root, encoding="unicode")
        pretty = minidom.parseString(rough).toprettyxml(indent="\t")
        # minidom adds its own declaration; strip it and add our declaration + DOCTYPE
        body_lines = [l for l in pretty.splitlines() if l.strip() and not l.startswith("<?xml")]
        return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + "\n".join(body_lines) + "\n"

    def write(self, path: str | Path) -> Path:
        """Write the XML to disk. Returns the resolved path."""
        out = Path(path).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(self.to_xml_string(), encoding="utf-8")
        return out

    # ------------------------------------------------------------------
    # internal: XML assembly
    # ------------------------------------------------------------------

    def _append_rate(self, parent: ET.Element) -> None:
        rate = _sub(parent, "rate")
        _sub(rate, "timebase", self.timebase)
        _sub(rate, "ntsc", "TRUE" if self.ntsc else "FALSE")

    def _append_video_format(self, video: ET.Element) -> None:
        fmt = _sub(video, "format")
        sc = _sub(fmt, "samplecharacteristics")
        self._append_rate(sc)
        _sub(sc, "width", self.width)
        _sub(sc, "height", self.height)
        _sub(sc, "anamorphic", "FALSE")
        _sub(sc, "pixelaspectratio", "square")
        _sub(sc, "fielddominance", "none")

    def _append_audio_format(self, audio: ET.Element) -> None:
        fmt = _sub(audio, "format")
        sc = _sub(fmt, "samplecharacteristics")
        _sub(sc, "depth", 16)
        _sub(sc, "samplerate", self.sample_rate)

    def _append_audio_outputs(self, audio: ET.Element) -> None:
        outputs = _sub(audio, "outputs")
        for i in (1, 2):
            g = _sub(outputs, "group")
            _sub(g, "index", i)
            _sub(g, "numchannels", 1)
            _sub(g, "downmix", 0)
            ch = _sub(g, "channel")
            _sub(ch, "index", i)

    def _append_video_tracks(self, video: ET.Element) -> None:
        # Group clips by video_track (skip those with video_track=0)
        track_map: dict[int, list[Clip]] = {}
        for c in self.clips:
            if c.video_track > 0:
                track_map.setdefault(c.video_track, []).append(c)
        if not track_map:
            # Premiere still wants at least one empty video track
            _sub(video, "track")
            return
        max_track = max(track_map)
        seen_files = self._seen_files     # shared with audio: Premiere rejects a file id defined in full twice
        for tn in range(1, max_track + 1):
            track_el = _sub(video, "track")
            for clip in track_map.get(tn, []):
                self._append_clipitem(track_el, clip, is_audio=False, seen_files=seen_files)

    def _append_audio_tracks(self, audio: ET.Element) -> None:
        track_map: dict[int, list[Clip]] = {}
        for c in self.clips:
            if c.audio_track > 0:
                track_map.setdefault(c.audio_track, []).append(c)
        if not track_map:
            return
        max_track = max(track_map)
        seen_files = self._seen_files     # one full <file> definition per id across video AND audio (see above)
        for tn in range(1, max_track + 1):
            track_el = _sub(
                audio, "track",
                currentExplodedTrackIndex="0",
                premiereTrackType="Stereo",
            )
            for clip in track_map.get(tn, []):
                self._append_clipitem(track_el, clip, is_audio=True, seen_files=seen_files)

    def _clipitem_timing(self, clip: Clip) -> tuple[int, bool, int, int, int]:
        """(timebase, ntsc, duration, in, out) as the clipitem should carry them.

        Mixed-rate (non-still) clips are expressed at the sequence rate in real time.
        `in` is rounded UP so that Premiere's first frame, floor(in * clip_fps / seq_fps),
        is exactly clip.source_in; `out` keeps the timeline length (end - start)."""
        m = clip.meta
        if m.get("is_still") or (m["timebase"], bool(m["ntsc"])) == (self.timebase, self.ntsc):
            return m["timebase"], bool(m["ntsc"]), m["duration_frames"], clip.source_in, clip.source_out
        f_clip = m["timebase"] * 1000 / 1001 if m["ntsc"] else float(m["timebase"])
        f_seq = self.timebase * 1000 / 1001 if self.ntsc else float(self.timebase)
        src_in = math.ceil(clip.source_in * f_seq / f_clip - 1e-9)
        duration = int(m["duration_frames"] * f_seq / f_clip)
        # Rounding `in` up can push `out` one frame past the file's last whole frame at the
        # sequence rate; Premiere then flags the clip out of range. Clamp to the file.
        src_out = min(src_in + (clip.seq_end - clip.seq_start), duration)
        return self.timebase, self.ntsc, duration, src_in, src_out

    def _append_clipitem(self, track: ET.Element, clip: Clip, *,
                          is_audio: bool, seen_files: set[str]) -> None:
        attrs = {"id": clip.clip_id + ("-audio" if is_audio else "")}
        if is_audio:   # Premiere's own exports say "mono" for 1-channel sources (observed in sample exports)
            attrs["premiereChannelType"] = "mono" if clip.meta.get("audio_channels") == 1 else "stereo"
        ci = _sub(track, "clipitem", **attrs)
        _sub(ci, "masterclipid", clip.masterclip_id)
        _sub(ci, "name", clip.meta["name"])
        _sub(ci, "enabled", "TRUE")

        # Rate, duration, in/out and pproTicks. Same-rate clips: the clip's own frames.
        # Mixed-rate clips: Premiere's own exports write all four at the SEQUENCE rate, in
        # real time (a long Premiere export: 25 and 59.94 fps clipitems in a 23.976 sequence
        # carry <rate> 24 NTSC and in / pproTicks-seconds = 23.976). Written at the native
        # rate, Resolve put such clips at ~80% of their source time (observed on Resolve, 2026).
        tb, ntsc, dur, src_in, src_out = self._clipitem_timing(clip)
        _sub(ci, "duration", dur)
        clip_rate = _sub(ci, "rate")
        _sub(clip_rate, "timebase", tb)
        _sub(clip_rate, "ntsc", "TRUE" if ntsc else "FALSE")

        _sub(ci, "start", clip.seq_start)
        _sub(ci, "end", clip.seq_end)
        _sub(ci, "in", src_in)
        _sub(ci, "out", src_out)

        # pproTicksIn/Out are the SOURCE in/out as real time (Premiere's own export:
        # in 524 -> pproTicksIn 524 * 10594584000 at 23.976). Writing the timeline
        # position here sent audio past the end of the file (zebra), observed on Premiere, 2026.
        _sub(ci, "pproTicksIn", frames_to_ppro_ticks(src_in, tb, ntsc))
        _sub(ci, "pproTicksOut", frames_to_ppro_ticks(src_out, tb, ntsc))

        if not is_audio:
            _sub(ci, "alphatype", "none")
            _sub(ci, "pixelaspectratio", "square")
            _sub(ci, "anamorphic", "FALSE")

        # File element: full definition first time, bare reference subsequently
        if clip.file_id in seen_files:
            _sub(ci, "file", id=clip.file_id)
        else:
            self._append_file_full(ci, clip)
            seen_files.add(clip.file_id)

        if is_audio:
            # Audio clipitem needs sourcetrack info
            st = _sub(ci, "sourcetrack")
            _sub(st, "mediatype", "audio")
            _sub(st, "trackindex", 1)

        # Markers go on the video clipitem (Premiere attaches them to the clip instance); an audio-only
        # clip carries them on its audio clipitem instead (observed, Premiere 27.0, 2026: they import as clip markers
        # on the audio file's project item, at the right frames).
        if not is_audio or clip.video_track == 0:
            for m in clip.markers:
                m_el = _sub(ci, "marker")
                _sub(m_el, "name", m.name)
                _sub(m_el, "comment", m.comment)
                _sub(m_el, "in", m.in_frame)
                _sub(m_el, "out", m.out_frame)

        if not is_audio and clip.log_note:
            log = _sub(ci, "logginginfo")
            _sub(log, "lognote", clip.log_note)

    def _append_file_full(self, parent: ET.Element, clip: Clip) -> None:
        m = clip.meta
        f = _sub(parent, "file", id=clip.file_id)
        _sub(f, "name", m["name"])
        _sub(f, "pathurl", make_pathurl(m["path"]))
        clip_rate = _sub(f, "rate")
        _sub(clip_rate, "timebase", m["timebase"])
        _sub(clip_rate, "ntsc", "TRUE" if m["ntsc"] else "FALSE")
        # Stills in Premiere's own exports have a timecode and NO file <duration> (observed, 2026);
        # this builder used to write the opposite.
        if not m.get("is_still"):
            _sub(f, "duration", m["duration_frames"])
        if True:   # every file, stills included, gets a <timecode>
            tc = _sub(f, "timecode")
            tc_rate = _sub(tc, "rate")
            _sub(tc_rate, "timebase", m["timebase"])
            _sub(tc_rate, "ntsc", "TRUE" if m["ntsc"] else "FALSE")
            # Real embedded start TC when the probe found one (Resolve links by it). A drop-frame
            # source TC (';' before the frames) keeps its DF label and gets its real frame number.
            raw = m.get("timecode") or "00:00:00:00"
            if ";" in raw or "." in raw:
                if not m["ntsc"]:
                    raise ValueError(f"{m['name']}: drop-frame timecode {raw!r} on a non-NTSC file")
                frame = df_timecode_to_frames(raw, m["timebase"])
                hh, mm, ss, ff = (int(x) for x in raw.replace(";", ":").replace(".", ":").split(":"))
                _sub(tc, "string", f"{hh:02d}:{mm:02d}:{ss:02d};{ff:02d}")
                _sub(tc, "frame", frame)
                _sub(tc, "displayformat", "DF")
            else:
                try:
                    hh, mm, ss, ff = (int(x) for x in raw.split(":"))
                except ValueError:
                    hh = mm = ss = ff = 0
                _sub(tc, "string", f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}")
                _sub(tc, "frame", ((hh * 60 + mm) * 60 + ss) * m["timebase"] + ff)
                _sub(tc, "displayformat", "NDF")

        media = _sub(f, "media")
        if not m.get("is_audio_only") and m.get("width"):
            video = _sub(media, "video")
            vsc = _sub(video, "samplecharacteristics")
            vsc_rate = _sub(vsc, "rate")
            _sub(vsc_rate, "timebase", m["timebase"])
            _sub(vsc_rate, "ntsc", "TRUE" if m["ntsc"] else "FALSE")
            _sub(vsc, "width", m["width"])
            _sub(vsc, "height", m["height"])
            _sub(vsc, "anamorphic", "FALSE")
            _sub(vsc, "pixelaspectratio", "square")
            _sub(vsc, "fielddominance", "none")
        if m.get("audio_channels", 0) > 0:
            audio = _sub(media, "audio")
            asc = _sub(audio, "samplecharacteristics")
            _sub(asc, "depth", 16)
            _sub(asc, "samplerate", m.get("sample_rate") or 48000)
            _sub(audio, "channelcount", m["audio_channels"])


if __name__ == "__main__":
    # Smoke test: build a minimal sequence and print it
    import sys
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print("usage: fcp7_builder.py <media_file> [out.xml]\n\nSmoke test: probe one media file and print (or write) "
              "a one-clip sequence. Import the module for real use (see the docstring).",
              file=sys.stdout if len(sys.argv) > 1 else sys.stderr)
        sys.exit(0 if len(sys.argv) > 1 else 1)
    sys.path.insert(0, str(Path(__file__).parent))
    from media_probe import probe
    refuse_overwrite([sys.argv[1]], sys.argv[2:3])
    meta = probe(sys.argv[1])
    seq = FCP7Sequence(
        name=Path(sys.argv[1]).stem,
        timebase=meta["timebase"],
        ntsc=meta["ntsc"],
        width=meta["width"] or 1920,
        height=meta["height"] or 1080,
        sample_rate=meta["sample_rate"] or 48000,
    )
    seq.add_clip(meta, start_frame=0)
    if len(sys.argv) >= 3:
        out = seq.write(sys.argv[2])
        print(f"wrote {out}")
    else:
        print(seq.to_xml_string())
