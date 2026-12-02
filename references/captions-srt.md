# SRT / Transcripts → Premiere

FCP7 xmeml has no caption track element that Adobe Premiere imports (claimed: `<captionitem>`/`<text-style>` were reported ignored; not re-tested on 26.x). Getting transcripts into Premiere requires one of two approaches, depending on what the editor wants to see.

## Contents

- Path A: SRT cues as clipitem markers
- Path B: Native Premiere captions track
- Combined workflow (what `srt_to_premiere.py` does)
- Parakeet JSON with word timings
- Caption burn-in (not this skill's job)
- What this skill does NOT do

## Path A: SRT cues as clipitem markers

Convert each SRT cue into a `<marker>` inside the clipitem representing the media file. The editor sees markers along the clip's timeline and clip-source view. This is the best path for:
- Annotation / review workflows
- Jumping to specific quotes during editorial
- Chapter markers for long-form content
- Any case where "captions" aren't meant to be burned into the final render

The marker's `<name>` becomes the marker label in Premiere's UI (keep it short — ~40 chars). The full cue text goes in `<comment>`.

Audio-only media (a WAV): the markers go on the audio clipitem, and import as clip markers on the WAV's project item at the cue frames (observed, Premiere 27.0, 2026). Cue times snap to the sequence's frame grid (1.000 s lands on frame 30 of 29.97, shown as 1.001 s).

```xml
<clipitem id="ci-1">
  <!-- ... -->
  <marker>
    <name>We started with the hardest question...</name>
    <comment>We started with the hardest question, which was where to begin.</comment>
    <in>4</in>                <!-- source frame at cue start -->
    <out>-1</out>             <!-- point marker -->
  </marker>
  <marker>
    <name>And that is where the second part comes in</name>
    <comment>And that is where the second part comes in, as you will see.</comment>
    <in>54</in>
    <out>-1</out>
  </marker>
  <!-- ... -->
</clipitem>
```

**Frame math**: SRT timestamps are wall-clock seconds. Convert to frames at the clip's rate using *actual* fps (not nominal) — see `timecode.md` for `srt_time_to_frames()`.

**Range markers**: set `<out>` to the cue's end frame instead of `-1`. Premiere displays range markers as a band. Useful if the editor wants to see cue duration at a glance. Tradeoff: more visual clutter.

**Marker name truncation**: Premiere's marker label UI cuts off long names. 30-50 characters is a practical limit. Strategy: put the first N characters in `<name>`, full text in `<comment>`, let the editor hover to see full.

## Path B: Native Premiere captions track

Premiere's File > Import reads `.srt` files directly and creates a captions item in the project panel (observed, Premiere 26.5, 2026). The editor drags the captions track onto the timeline above the corresponding clip; Premiere handles burn-in via the Essential Graphics captions export.

Workflow:

1. Generate the FCP7 XML for the media (without markers — just the clipitem on a sequence)
2. Output a *parallel* `.srt` file alongside the XML
3. Import BOTH into Premiere: File > Import for the XML, then File > Import again for the SRT
4. Drag the SRT captions track from the project panel onto a caption lane on the sequence. Alternative that worked (Premiere 26.5, 2026): Window > Text > Captions > **Import captions from file**, Subtitle format, insert at the sequence start; in ExtendScript, `seq.createCaptionTrack(srtProjectItem, 0, Sequence.CAPTION_FORMAT_SUBTITLE)` after importing the SRT

This is the workflow most editors expect. Titles from another NLE (CapCut `subtitle` texts) go the same way: export them as an SRT; xmeml can't carry caption styling, so set the caption track's style once by hand (`capcut-to-xmeml.md`).

**SRT timecode offset**: if the clip in the sequence has a non-zero source in-point (e.g., a trimmed selection starting at 00:01:30), the SRT timestamps need to be offset so that cue #1 starts at the *timeline* position where the clip starts, not 00:00:00. Premiere does NOT auto-offset the captions to match the clip's timeline position — they start at the sequence's 00:00:00 regardless (observed on Premiere 26.5, 2026, inserting at the sequence start). Pre-offset the SRT, or use Path A (markers) instead. (Unverified counter-claim: some transcription steps offset SRTs by the source file's embedded start timecode "to align with the source"; no import result is recorded for that. The Premiere 26.5 import above inserted the SRT at the sequence start, matching this paragraph.)

**SRT format requirements** for clean Premiere import (claimed: common practice, not tested one by one):
- CRLF line endings preferred (`\r\n`), though LF usually works
- Blank line between cues (required)
- Timecode format `HH:MM:SS,mmm` (comma, not period, before milliseconds)
- Cue index numbering starts at 1, monotonically increasing
- UTF-8 encoding (no BOM)

**WebVTT also works** as of Premiere 2020+ (claimed, not tested here), but SRT is more broadly compatible.

## Combined workflow (what `srt_to_premiere.py` does)

The `scripts/srt_to_premiere.py` script supports both paths:

```bash
# Path A: markers
python srt_to_premiere.py media.mp4 transcript.srt --out out.xml --mode markers

# Path B: captions (passes SRT through unchanged, generates XML without markers)
python srt_to_premiere.py media.mp4 transcript.srt --out out.xml --mode captions

# Both: generates XML with markers AND copies the SRT alongside for optional captions import
python srt_to_premiere.py media.mp4 transcript.srt --out out.xml --mode both
```

Default mode is `markers` because it's the most useful for editorial review and requires only one import step.

## Parakeet JSON with word timings

Parakeet (via `parakeet-mlx`) produces JSON with per-token or per-sentence timestamps. To convert to markers at higher granularity than SRT cues allow:

```python
import json
with open("transcript.json") as f:
    data = json.load(f)

# parakeet-mlx JSON shape: {"sentences": [{"start": float, "end": float, "text": str, "tokens": [...]}]}
cues = [(s["start"], s["end"], s["text"]) for s in data["sentences"]]

# Or at word level:
words = []
for sentence in data["sentences"]:
    for token in sentence["tokens"]:
        if token.get("text", "").strip():
            words.append((token["start"], token["end"], token["text"]))
```

Word-level markers are usually too dense for a Premiere timeline (one marker per word is unreadable). Sentence-level is the practical sweet spot and matches what the SRT already contains.

## Caption burn-in (not this skill's job)

If the goal is burn-in captions on the final video, handle that in Premiere's Essential Graphics panel or via ffmpeg post-export. This skill only produces the XML that gets the transcript *into* Premiere; styling and burn-in are editorial decisions made in the NLE.

## What this skill does NOT do

- **Generate `<captionitem>` or `<text-style>` elements** — these exist in Adobe FCPXML 1.10+ but are NOT part of FCP7 xmeml. Adding them to FCP7 XML causes Premiere to ignore them silently (claimed, not re-tested on 26.x).
- **Produce a true Captions track in the XML** — not possible in FCP7 xmeml. The closest equivalent is Path A (markers) or Path B (separate SRT import).
- **Embed word-level karaoke-style highlighting** — this is a post-import styling task in Premiere's graphics panel, not an XML generation task.
- **Handle multi-language captions** — one SRT per language, imported separately as sibling captions tracks in Premiere.
