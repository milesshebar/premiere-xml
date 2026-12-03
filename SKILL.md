---
name: premiere-xml
description: This skill should be used when the user asks to "generate Premiere XML", "create FCP7 XML", "build a Premiere timeline programmatically", "import a transcript into Premiere", "convert SRT to Premiere markers", "build multicam XML", "make an NLE timeline from Python", "convert a CapCut project to Premiere", "send this edit to Resolve as XML", or needs to produce, read, check or repair a timeline that Adobe Premiere Pro imports via File > Import, or reports that a generated XML imported wrong. Covers FCP7 xmeml (Premiere's preferred import format), rational-time/NTSC frame-rate math, Premiere-specific extensions like pproTicks, links, clip volume, fades, Basic Motion and Time Remap, codec-gating source media before import, selects/stringout timelines, the captions/subtitles workflow, CapCut drafts as a source, DaVinci Resolve interop, and verifying an import inside Premiere.
---

# Premiere XML (FCP7 xmeml)

Build, read, check and verify timelines Adobe Premiere Pro imports. The format is **FCP7 xmeml version 4**, which
Premiere's File > Import reads reliably; NOT Apple/Adobe FCPXML 1.8+ (a different schema). DaVinci Resolve reads the
same xmeml with a few differences.

The rules below were learned by importing generated XML into Premiere (26.x, 2025-2026) and watching it fail. Each
reference file says how its facts were established (measured, observed, claimed, unverified) and on which version;
`references/premiere-quirks.md` is the lessons log and the table of superseded claims.
If `LOCAL.md` exists next to this file, read it for site-specific notes.

## When to use

Building a Premiere sequence from a shot list, transcript, script or any structured data; loading a transcript as
markers or captions; stacking multicam angles; converting another NLE's edit (CapCut) to xmeml; giving Resolve the same
cut; reading or repairing a Premiere XML export; any mention of `xmeml`, `fcp7`, `pproTicks` or `pathurl`; an XML that
imported wrong. Not for: FCPXML 1.8+, Resolve `.drt`, editing `.prproj` files (reading them: `references/prproj.md`),
After Effects `.mogrt` templates.

## Load-bearing rules

1. **Top level is `<xmeml version="4">` with `<sequence>` children, not `<project><bin><clip>`.** Premiere silently
   drops project/bin wrappers on import. Ship one sequence per file.
2. **Write the header:** `<?xml ...?>` then a bare `<!DOCTYPE xmeml>` (no DTD URL). Without it Premiere showed a blank
   project. ElementTree drops it; re-add it.
3. **xmeml markers are clip markers on the timeline instance.** Source-clip markers need ExtendScript.
4. **One full `<file id>` definition per source per DOCUMENT** (video and audio tracks alike), every later use a bare
   `<file id="x"/>`, and the definition describes the REAL media (all channels, rate, duration), never the first clip
   that uses it. Duplicates or audio clipitems on a video-only definition make Premiere refuse the XML.
5. **`pathurl` = `file://localhost` + the path, percent-encoding ONLY spaces, `%`, controls and non-ASCII**; leave
   `& ( ) ' +` raw (the writer escapes `&`). Premiere doesn't decode `%26` and sends the file to Link Media. Use
   `fcp7_builder.make_pathurl()`; read back with `pathurl_to_path()`.
6. **NTSC is a flag, not a rate:** `<timebase>30</timebase><ntsc>TRUE</ntsc>` = 29.97 counted at 30.
7. **`pproTicksIn`/`pproTicksOut` on every clipitem hold the SOURCE in/out** (254016000000 ticks/s, with the 1001/1000
   NTSC factor), not the timeline position. Timeline values gave hatched "zebra" audio.
8. **Stills** have no inherent length: 300 frames default; Premiere's own still shape is a `<file>` with a `<timecode>`
   and no `<duration>`.
9. **Sequence and marker timecode is NDF only** (3.6 s/hour display drift on long NTSC). A source file's drop-frame
   start timecode (`;`) is kept as DF with its true frame number; DF at other rates is refused.
10. **Codec-gate every source BEFORE writing the XML** (AV1-in-mp4 from yt-dlp, MPEG-4 Part 2, VP9/Opus, 10-bit H.264,
    GIF/WebP). Premiere imports the XML and then fails per clip. The gate is a conservative allowlist, not a
    compatibility test. Repair at the original filename, originals into `z_source/` (never overwritten).
    `scripts/ppro_gate.py`; details `references/media.md`.
11. **Mixed-rate clipitems are written at the SEQUENCE rate, in real time** (`<rate>`, `<duration>`, `<in>`/`<out>`,
    pproTicks), `in` rounded up, `out` clamped to the file. Resolve reads such an `<in>` as timecode (0.1% off for NTSC
    media on a non-NTSC sequence): give Resolve its own copy (`scripts/xmeml_for_resolve.py`).
12. **Basic Motion `center` is normalized to the SOURCE display frame** (Position px = sequence centre + center x
    source px), `scale` is % of native pixels, and Scale to Frame Size isn't in xmeml: write a fit scale for every clip
    whose size differs from the sequence.
13. **Links, speed and gain travel only in Premiere's own shapes:** `<link>` groups (`xmeml_link.py`), Time Remap for
    constant speed (`xmeml_speed.py`), one Audio Levels filter for gain (Premiere's import caps it at +15 dB;
    `xmeml_fold_gain.py` lists the rest for Audio Gain). Never link multicam angles.
14. **Check, then round-trip.** No validator matches Premiere, and it fails two ways: an empty "File Import Failure"
    dialog, or silently importing nothing. Run `xmeml_check.py`, then import with `prrun` and read every clip back
    (`references/import-verify.md`). A Resolve import proves nothing about Premiere.

## Which reference to read

| Task | Read |
|---|---|
| Writing or parsing XML: element tree, child orders, `<file>` rules, pathurl, stills, markers, nests, reading Premiere exports | `references/structure.md` |
| Frame rates, NTSC, pproTicks, mixed-rate clipitems, `-1` sentinels, timecode, DF, clock drift, rebasing onto trims | `references/timecode.md` |
| Audio tracks and channel shapes, levels and the +15 dB cap, fades, links, the summed mix, camera channels, syncing recorders (and `audio_sync.py`), stacking synced angles from an offset table | `references/audio.md` |
| Reframes (Basic Motion), rotation flags, opacity, HDR tone mapping, constant speed (Time Remap) | `references/motion-speed.md` |
| Probing and the codec gate, repairs, timecode in transcodes, duplicate names, trimmed packages, frame-check hygiene | `references/media.md` |
| Checking whether recorder audio stacked under picture in an XML actually lines up (`xmeml_sync_check.py`) | `references/audio.md`, "Checking a sync inside an existing XML" |
| Premiere refused or mangled an import; checking an XML; importing and reading back by script (`prrun`); after import | `references/import-verify.md` |
| The same cut in DaVinci Resolve: what it reads differently, its scripting API, OTIO | `references/resolve.md` |
| A CapCut project as the source: draft JSON, timing, transforms, speed, volume, titles | `references/capcut-to-xmeml.md` |
| Transcripts and SRT: markers vs a captions track | `references/captions-srt.md` |
| Reading a `.prproj` (sequence length, proxies, transcripts, Motion keyframes) | `references/prproj.md` |
| Reading an editor's hand syncs (offsets between picture and sound files) out of a `.prproj` or xmeml | `references/prproj.md`, "Hand syncs" |
| When something was learned, and which claims were superseded | `references/premiere-quirks.md` |

## Workflow

1. **Probe** every source (`scripts/media_probe.py` or `scripts/probe_tree.py`) and **gate** it (`scripts/ppro_gate.py`
   scan -> `--fix` -> scan).
2. **Classify** the sequence rate into `(timebase, ntsc)` (`references/timecode.md`).
3. **Build** with `fcp7_builder.FCP7Sequence`: `add_clip(meta, start_frame=..., duration_frames=...,
   source_in_frame=..., video_track=..., audio_track=..., log_note=...)` with `meta` from `probe(path)`, source in in the
   clip's native frames; `clip.add_marker(frame= | timecode=, name=, comment=, duration_frames=0)`; `seq.write(path)`.
   The builder handles file-id reuse, mixed-rate timing, pproTicks, timecode and the audio attributes.
4. **Post-process** as needed, each writing a new file: `xmeml_link.py`, `premiere_canon.py`, `xmeml_fold_gain.py`,
   `xmeml_speed.py`, then `xmeml_for_resolve.py` for a Resolve twin.
5. **Check** (`xmeml_check.py`; `xmeml_mix_check.py` if levels came from elsewhere; `xmeml_frame_check.py` against a
   reference render; `xmeml_sync_check.py` for stacked recorder audio), then **import and read back** in Premiere
   (`prrun` + `scripts/jsx/import_readback.jsx`) and, for Resolve, `resolve_interop_check.py`.

## Captions and transcripts

xmeml has no caption track Premiere imports. Either put SRT cues on the clip as markers (`--mode markers`), or import
the SRT itself as a captions track (`--mode captions`; Window > Text > Captions > Import captions from file, or
`seq.createCaptionTrack()` by script). `scripts/srt_to_premiere.py` does both; `references/captions-srt.md`.

## Multicam

- Don't write FCP7 `<multiclip>`. Stack angles on V1, V2, V3... and ISOs on A1, A2... at their synced offsets, with no
  `<link>`s, then in Premiere: Create Multi-Camera Source Sequence with **Synchronize Point: In Points** (so it doesn't
  re-sync by timecode).
- Angles should share timebase/ntsc and size, or multicam creation can refuse (whether Premiere accepts 59.94
  angles stacked with 23.98 ones is untested). A safe generator takes the sequence rate and size from the
  first angle and the duration from the shortest.
- `scripts/sync_stack.py` writes this stack from an offset table (unverified in Premiere, 2026).
- Use lossless WAV ISOs, not the AAC inside camera files; stack every co-rolling camera and recorder channel
  (`references/audio.md`, "External recorders and sync").

## Common errors

| Symptom in Premiere | Likely cause |
|---|---|
| "File Import Failure" with an empty message, or no sequence at all | a `<file id>` defined twice, a file definition that doesn't match the media, a raw `&` in a `<name>`, a missing DOCTYPE; run `xmeml_check.py`, then `xmeml_compare.py` and `xmeml_bisect.py` |
| Clips silently missing | `<project><bin>` wrapper; put sequences at top level |
| Clip goes to Link Media though the file exists | `pathurl` percent-encodes `& ( ) ' +` (`%26`); or the media isn't on this Mac |
| Media offline immediately after import | `pathurl` not `file://localhost/...` |
| Hatched "zebra" audio, A/V out of line | `pproTicksIn/Out` hold timeline positions instead of source in/out |
| Clips at the wrong source time on NTSC or mixed-rate media | missing pproTicks, or mixed-rate clipitems written at the clip's native rate |
| Audio on the wrong channel / no audio / silent camera audio | missing Premiere audio attributes; or the mic is on channels 3/4 of a multi-mono MXF |
| Clips arrive unlinked | no `<link>` groups (`xmeml_link.py`) |
| Reframes land in the wrong place, vertical clips worst | `center` normalized to the sequence instead of the source |
| Small clips not filling the frame | no Basic Motion fit scale (Scale to Frame Size isn't in xmeml) |
| Clips tipped 90 degrees | rotation flags honored inconsistently; bake the rotation into a transcode |
| iPhone HDR clips blown out | Auto Tone Map Media off (set it after import) |
| Clip Volume stops at +15 dB | Premiere's import cap; add the rest as Audio Gain (`xmeml_fold_gain.py` lists it) |
| Sped clip a frame late or 0.91x reads 0.90x | Premiere-style rounded Time Remap keyframes / `in` (`xmeml_speed.py` writes exact ones) |
| Timeline correct in Premiere, 0.1% off in Resolve | NTSC media on a non-NTSC sequence; use the Resolve twin |
| Multicam creation fails | angles with mismatched rates or sizes, or linked angles |
| Timecodes drift 0.1% on NTSC content | real drop-frame material; these scripts write NDF |

## Scripts

All in `scripts/`. Python 3.9+ standard library only, plus `ffprobe`/`ffmpeg` on PATH. Claude
**runs** the CLIs and **imports** the two libraries without reading them end to end. Every CLI answers `--help` without
side effects (`media_probe.py FILE` and `fcp7_builder.py FILE [out.xml]` are also smoke tests that take a media file).
Post-processors never edit their input (they refuse an output path that is an input); the one in-place write is
`xmeml_repath.py --text FILE --do`, which rewrites that sidecar after copying it to `FILE.pre-repath` (never over an
existing backup). The text-editing ones (`xmeml_speed`, `xmeml_fold_gain`, `xmeml_for_resolve`, `xmeml_link`,
`xmeml_repath`) leave every other byte unchanged. The xmeml tools were each diffed against the
original tools they were generalized from.

Build:
- **`fcp7_builder.py`** (import): `FCP7Sequence`, `add_clip()`, `add_marker()`, `to_xml_string()`, `write()`;
  `make_pathurl()` / `premiere_url_path()` / `pathurl_to_path()`; `frames_to_ppro_ticks()`.
- **`media_probe.py`** (import): `probe(path) -> {path, name, is_still, is_audio_only, duration_seconds,
  duration_frames, timebase, ntsc, width, height, sample_rate, audio_channels, timecode}`.
- **`sync_stack.py SYNC.json OUT.xml [--layout multicam|full] [--include-unsure] [--name N]`**: stack the angles and
  recorders of an offset table (`sync_table.py`) into one sequence per overlap group; hand rows beat audio rows, only
  `locked` rows count, contradictions and open cycles refuse the group. Frame accuracy only. The Premiere import and
  Multi-Camera Source Sequence are unverified (synthetic tests only, 2026); `references/audio.md`.
- **`srt_to_premiere.py`**: media + SRT -> XML with cue markers and/or the SRT for a captions track.
- **`probe_tree.py`** -> **`ppro_gate.py`** -> **`build_stringout.py`**: probe a media tree, gate and repair it, then
  put everything on one stringout timeline grouped by folder (`--path-map`, `--split-on-prefix`, `--order`, `--titles`,
  `--exclude`; validated on a large multi-group stringout). Run `probe_tree.py` as a file, not a heredoc.

Post-process:
- **`xmeml_link.py IN OUT`**: link `X` / `X-audio` pairs in Premiere's markup; `--matched-back` for sound from another file.
- **`premiere_canon.py IN OUT dedup trans order`**: one definition per file id, Premiere's audio-transition markup,
  Premiere's clipitem child order (each a switch, so it doubles as a bisect tool).
- **`xmeml_speed.py IN SPEC.json OUT`**: constant speed as Time Remap (30p sequences verified).
- **`xmeml_fold_gain.py IN GAINS.json OUT RESIDUAL.json`**: full gain into Audio Levels, the part over +15 dB listed.
- **`xmeml_for_resolve.py IN OUT`**: the Resolve twin (NTSC media on a non-NTSC sequence); one-shot.
- **`xmeml_repath.py IN OUT OLD=NEW ...`**: rewrite media path prefixes after a move, then list missing files.

Sync:
- **`audio_sync.py --ref REC... --take CLIP... --out sync.json`**: where each take sits on each recording, by audio
  cross-correlation. It proposes and a person confirms: every row is `locked`, `unsure`, `rejected` or `none`, with its
  measured stats, and exit 1 means some take has no `locked` row. Optional `--seed table.json`, `--window`, `--channel`,
  `--band`. Thresholds set from a private validation set of real recordings (2026). Details: `references/audio.md`,
  "External recorders and sync".
- **`sync_table.py`** (import, plus `check TABLE.json`): the offset table the sync tools share (`load`, `dump`, `merge`,
  `pairs_for`, `validate`). `ref_t = take_t + offset_s`, files keyed by full path.

Check:
- **`xmeml_check.py X.xml`**: run first, always. Missing media, clipitems out of range, duplicate definitions; exit 1.
- **`xmeml_compare.py X.xml --ref A.xml ...`**: paths, attributes and child orders no genuine Premiere export has.
- **`xmeml_survey.py EXPORT.xml`**: audio clipitem/track shapes and file definitions in a Premiere export, to mirror.
- **`xmeml_bisect.py X.xml OUTDIR`**: variants that each drop one feature, to find what Premiere refuses.
- **`xmeml_mix_check.py X.xml`**: simulate the summed mix (levels, fades, speed): LUFS, true peak, stretches over a ceiling.
- **`xmeml_frame_check.py REF.mov X.xml OUTDIR`**: redraw each visible clip from the XML and correlate with a reference render.
- **`xmeml_sync_check.py X.xml [--windows 3] [--max-frames 1]`**: measure whether each picture clip and the recorder
  audio stacked with it line up, in windows across the whole overlap. Lag is positive when the recorder plays LATER
  than the picture's audio. Exit 1 on a fail; exit 3 when nothing failed but a pair was unmeasurable (never a pass).
  Thresholds shared with `audio_sync.py`'s chunk check. Audio sync proposes; a person confirms.
- **`prproj_seqlen.py P.prproj NAME`**: sequence length from a saved Premiere project.
- **`hand_sync.py P.prproj|X.xml --out sync.json [--sequence NAME] [--min-overlap 8] [--tolerance 0.01]`**: an editor's
  hand syncs (picture and sound from different files placed together) as `hand` rows in the shared offset table.
  **Rows are `locked` only from sequences you name with `--sequence`** (repeatable, globs like `"*sync*"`); without it
  every row is `unsure`, because an ordinary edit (a music bed under a long clip) looks like a sync. Streams the project;
  flattens nests and multicam angles; conflicting placements make one `unsure` row listing them; a shape it doesn't know
  or a corrupt file is a plain error, exit 2. It proposes; a person confirms (synthetic tests only, 2026).
- **`resolve_interop_check.py X.xml OUT.json --project NAME`**: import into a scratch Resolve project (empties it), read
  every clip back, optional check render. Needs Resolve running.
- **`jsx/import_readback.jsx`, `jsx/read_motion.jsx`**: ExtendScript for `prrun` (this repo's `bridge/`, optional):
  import one XML and read it back (describe + frames), and dump every clip's Motion. Header variables at the top of each.

## Quick start

One media file with a transcript as markers:

```bash
python ~/.claude/skills/premiere-xml/scripts/srt_to_premiere.py \
  /path/to/media.mp4 /path/to/transcript.srt --out /path/to/output.xml --mode markers
```

Custom, in Python:

```python
import os, sys
sys.path.insert(0, os.path.expanduser("~/.claude/skills/premiere-xml/scripts"))
from fcp7_builder import FCP7Sequence
from media_probe import probe

seq = FCP7Sequence(name="My Sequence", timebase=30, ntsc=True)
meta = probe("/path/to/clip.mp4")
clip = seq.add_clip(meta, start_frame=0)
clip.add_marker(frame=90, name="intro", comment="Speaker starts here")
seq.write("/path/to/output.xml")
```

Then `python ~/.claude/skills/premiere-xml/scripts/xmeml_check.py /path/to/output.xml` and Premiere > File > Import.
