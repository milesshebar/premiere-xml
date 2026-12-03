# Time, rates, timecode and pproTicks

Everything about time in FCP7 xmeml: frame counts at a nominal rate with an NTSC flag, Premiere's tick unit, mixed-rate
clipitems, timecode, and clock drift between devices. Get this wrong and clips drift, audio comes in zebra'd, or a clip
lands on the wrong frame. Evidence words as in `structure.md`.

## Contents

- The core model
- Probing and classifying a rate
- Frame <-> timecode
- Seconds <-> frames (SRT and other wall-clock times)
- Premiere ticks (pproTicks): source points
- Mixed-rate clipitems: the sequence rate, in real time
- Moving a clip's source (trims, rebased packages)
- Sentinels and displayed timecode
- Drop-frame vs non-drop-frame
- Clocks, drift and real time
- Rate reference table
- Gotchas summary

## The core model

Every `<rate>` has `<timebase>` (integer nominal rate: 24, 25, 30, 50, 60) and `<ntsc>` (TRUE = 1001/1000 pulldown).

- Actual fps: `ntsc=TRUE` -> `timebase * 1000 / 1001` (30 NTSC = 29.97003, 24 NTSC = 23.97602); else `timebase`.
- **Frame counts are at the nominal rate.** 300 frames at 30 NTSC play over 10.01 real seconds.
- Hold `(timebase, ntsc)` as the rate everywhere; derive real fps only for seconds-based math.

## Probing and classifying a rate

ffprobe `r_frame_rate` is rational (`"30000/1001"`) or decimal (`"29.970030"`). Pick the nearest standard rate
with integer and NTSC candidates on equal terms, so an exact 24/30/48/60 never turns into NTSC
(`media_probe._classify_rate`):

```python
from fractions import Fraction

def classify_rate(r_frame_rate: str) -> tuple[int, bool]:
    fps = float(Fraction(r_frame_rate))
    cands = [(abs(fps - tb), tb, False) for tb in (24, 25, 30, 48, 50, 60)]
    cands += [(abs(fps - tb * 1000 / 1001), tb, True) for tb in (24, 30, 48, 60)]
    dist, tb, ntsc = min(cands)
    return (tb, ntsc) if dist < 0.06 else (max(1, round(fps)), False)
```

- Phone footage is often VFR; `r_frame_rate` may differ from `avg_frame_rate`. VFR phone files showed dropped-frame
  gaps and a video start a few tens of ms after zero (observed, 2026): conform such sources by time, not frame count.
  If Premiere shows the last frame at or before t, a 0.021 s video start shows frame k-1 at k/fps (an assumption,
  never verified).
- Sony XAVC `M01.XML` sidecars count TC and Duration in **formatFps** frames, not captureFps (59.94p HFR clips;
  observed, 2026).

## Frame <-> timecode

Non-drop-frame:

```python
def tc_to_frames(tc: str, timebase: int) -> int:
    h, m, s, f = (list(map(int, tc.split(":"))) + [0])[:4]
    return ((h * 3600 + m * 60 + s) * timebase) + f

def frames_to_tc(frames: int, timebase: int) -> str:
    total_seconds, f = divmod(frames, timebase)
    h, rem = divmod(total_seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}:{f:02d}"

def frames_to_seconds(frames: int, timebase: int, ntsc: bool) -> float:
    return frames / ((timebase * 1000 / 1001) if ntsc else float(timebase))
```

Timecode math ignores pulldown (correct for XML frame counts); wall-clock durations divide by the actual fps.

## Seconds <-> frames (SRT and other wall-clock times)

SRT/VTT times and CapCut microseconds are real seconds: convert with the ACTUAL fps.

```python
def seconds_to_frames(seconds: float, timebase: int, ntsc: bool) -> int:
    return round(seconds * ((timebase * 1000 / 1001) if ntsc else float(timebase)))
```

At 60 s and 29.97: 1798 frames, not 1800. The difference compounds.

## Premiere ticks (pproTicks): source points

Premiere's internal unit is **254016000000 ticks per second**. Every clipitem should carry `<pproTicksIn>` and
`<pproTicksOut>`:

- **They hold the SOURCE in/out (the same instants as `<in>`/`<out>`), not the timeline start/end** (Premiere export:
  `in` 524 -> `pproTicksIn` 5551562016000 at 23.976). The builder once wrote timeline positions; in a long
  stringout the audio then pointed thousands of frames past the end of its files: hatched "zebra" audio and A/V out of
  line (measured, Premiere 2026).
- Compute them at the clipitem's own declared `<rate>`, with the NTSC multiplier:

```python
PPRO_TICKS_PER_SEC = 254016000000

def frames_to_ppro_ticks(frames: int, timebase: int, ntsc: bool) -> int:
    if ntsc:
        return frames * PPRO_TICKS_PER_SEC * 1001 // (timebase * 1000)
    return frames * PPRO_TICKS_PER_SEC // timebase
```

- Ticks per frame are whole numbers at every common rate (a quick check on any XML: `pproTicksIn == in x this`):

| Rate | Ticks per frame | 48 kHz samples per frame |
|---|---|---|
| 23.976 (24 NTSC) | 10594584000 | 2002 |
| 24 | 10584000000 | 2000 |
| 25 | 10160640000 | 1920 |
| 29.97 (30 NTSC) | 8475667200 | 1601.6 |
| 30 | 8467200000 | 1600 |
| 50 | 5080320000 | 960 |
| 59.94 (60 NTSC) | 4237833600 | 800.8 |
| 60 | 4233600000 | 800 |

- Omitting pproTicks makes Premiere infer them from frames + rate, and it guesses wrong for NTSC. A 25 fps PAL clip in
  a 23.976 sequence, the case where the tick value really moves, landed right with them (measured, Premiere 2026).
- Premiere's sound follows `pproTicksIn`; its picture follows `<in>` (see the mixed-rate and Time Remap rules).
- `.prproj` files and Premiere's transcripts use the same tick unit.

## Mixed-rate clipitems: the sequence rate, in real time

When a clip's rate differs from the sequence's (a 25 or 59.94 clip in a 23.976 sequence, a 23.976 clip on a 30p
timeline), Premiere's exports write the clipitem's `<rate>`, `<duration>`, `<in>`/`<out>` and pproTicks at the
**SEQUENCE rate, in real time** (a long Premiere export: 25 and 59.94 fps clipitems carry
`<rate>` 24 NTSC, and `in / (pproTicksIn / 254016000000)` = 23.976 exactly). The `<file>` keeps its own rate.

- `fcp7_builder` does this (`_clipitem_timing`). Callers pass `source_in_frame` in the clip's native
  frames; the builder writes `in = ceil(source_in * seq_fps / clip_fps)`, `duration = int(file_frames * seq_fps /
  clip_fps)`, `out = in + timeline length` clamped to that duration, and ticks from those. Checked against that
  export: every mixed-rate clipitem reproduced exactly (rate, in, pproTicksIn). Stills keep their own rate.
- **Why ceil:** Premiere shows source frame `floor(in * clip_fps / seq_fps)` of a mixed-rate clip, so rounding `in` up
  makes the first frame exactly `source_in` (measured, Premiere 26.5.2, 2026).
- **Clamp to the file.** Rounding up can push `out` one frame past the file's last whole frame at the sequence rate, and
  Premiere flags the clip out of range. Convert durations with floor, then check the implied source out is inside the
  file (859 frames of 59.94 -> 344 sequence frames -> 860 back: walk down one; observed, Premiere 2026).
- **Audio-only clipitems at the sequence rate too** (measured, Premiere 2026). Written in a fake 30 NTSC rate on another
  sequence rate, Premiere (which conforms audio to its own frame counting) saw the points overshoot the media by ~25%
  and striped the clip "out of range". The builder's mixed-rate path now converts these; when hand-building, give
  audio the sequence rate, `duration_frames = floor(seconds * seq_fps) - 1`, and make the clipitem's out equal the
  file's duration exactly.
- Converting any frame count between rates: go through real time (`frames / from_fps * to_fps`), never through
  nominal timebases (`fcp7_builder.convert_frames_across_rates`).
- **Superseded:** this file once said a clipitem's duration and in/out count in the clip's native frames. Written
  native, Resolve placed such clips at about 80% of their source time (observed, 2026), and Premiere very likely did
  the same. Audio clipitems at the sequence rate with `<duration>` left native also imported (measured,
  Premiere 2026), but Premiere's own shape has duration at the sequence rate too.
- **Resolve reads a mixed-rate `<in>` as nominal timecode, not real time**: 0.1% off for NTSC media on a non-NTSC
  sequence. Give Resolve its own copy (`resolve.md`, `scripts/xmeml_for_resolve.py`).
- Premiere frame-samples a 59.94p clip in a 23.976 sequence in real time; Interpret Footage -> 23.976 in the bin turns
  it into 2.5x slow motion (practice note, 2026).

## Moving a clip's source (trims, rebased packages)

When media is replaced by trimmed copies (a "trimmed package"), every clipitem's source points
move by the trim's start:

- Same-rate clips: `in/out -= trim_start_frames`, pproTicks = frames x ticks-per-frame (observed,
  Premiere 2026).
- Mixed-rate clips: a trim starting at source frame k shifts both picture and sound by `k / clip_fps` seconds = N
  sequence frames, not a whole number for 23.976 media on 30p. Choose k (within a window below the handle) so N is
  nearly whole, move `in` by `round(N)`, assert each clip still shows the same source frame (`floor(in * clip_fps /
  seq_fps)`), and report the sound's residual shift (a few ms). Recompute Time Remap from the new pre-speed in
  (it imported with frames matching; observed on Premiere 26.5.2, 2026).
- Each trimmed segment gets its own `<file>` id and masterclipid, defined in full once; give the trim a timecode of
  source TC + k so its timecode is its position in the source.
- Sound shifts by exactly k source frames of ticks, always a whole number (254016000000 is divisible by both 24000 and
  30000).

## Sentinels and displayed timecode

- **`-1` in `<start>`/`<end>` means "not set"** (a clip edge under a transition), not frame 0. Derive it from the other
  bound and `out - in` (or the transition's edit point). Nested-sequence audio clipitems carry it too, and two audio
  items can overlap at a J-cut: pick the one with the largest overlap (two xmeml readers).
- **Displayed timecode = `<start>`/`<end>` + the sequence's `<timecode><frame>`** (Premiere sequences conventionally
  start at 01:00:00:00); ignoring it puts every position exactly one hour off. Source timecode = `<in>` converted to
  the file's rate + the file's `<timecode><frame>` (its reel TC). `<frame>` wins over the `<string>`. (An xmeml
  importer, checked against a Premiere export.) Conversely, a file-local frame = an EDL's source TC frame - the file's
  `<timecode><frame>`; inside a multicam or nest, master frame = inner `in` + (T - inner `start`) (a
  generator, read off a Premiere export).
- A sequence's video EDL is the authoritative picture cut list; its XML's audio clipitems can J/L-cut around it.
- Resolve's `AddMarker` frame is relative to the timeline start (markers placed by absolute frame landed 86,400 frames
  late; observed, Resolve 2026).

## Drop-frame vs non-drop-frame

- DF timecode drops 2 frame numbers a minute (4 at 59.94) except every 10th minute, so its display tracks wall clock.
- **Sequence and marker timecode is NDF** (`<displayformat>NDF</displayformat>`). Over an hour at 29.97, NDF display
  runs 3.6 s behind wall clock: fine for editorial prep, wrong for broadcast. A source file's drop-frame start timecode
  (`;` before the frames, from ffprobe) is kept: the file `<timecode>` gets the DF string, `<displayformat>DF` and its
  true frame number (`fcp7_builder.df_timecode_to_frames`: 01:00:00;00 at 29.97 is frame 107892, not 108000). DF at
  rates other than 29.97/59.94, on a non-NTSC file, or a label DF skips (00:01:00;00) raises an error.
  Observed, Premiere 27.0, 2026: a 29.97 file with DF start timecode 01:00:00;00 imported with its project item
  starting at 3599.9964 s, which is frame 107892 (NDF would read 3603.6 s). Premiere took that start from the media:
  the same DF `<timecode>` on a file with no embedded timecode left the item starting at 0. The XML's file timecode
  is therefore not a way to give media a start timecode it lacks.
- FCP7 carries no DF flag on a clipitem, so every timecode a reader derives is NDF by construction. A sequence is DF
  when its `timecode/displayformat` is DF or its string contains `;` (a checker's rule, unverified on real
  exports).
- Sony FX6 counts DF at 59.94 and NDF at 23.98; its NDF counters free-run per body, so they compare only within one
  card, and S&Q switches it to record-run (measured, 2026).

## Clocks, drift and real time

- **Field-recorder BWF clocks vs camera NDF timecode drift ~3.6 s/hour** (the 1/1001 label drift: free-run NDF TC falls
  behind real time, BWF `time_reference` stamps real seconds). Placing WAVs by raw time of day accumulates tens of
  seconds by afternoon. Measure two anchors per shoot day (word-matching camera scratch against the recorder works)
  and apply a per-day linear correction; playback rates match, so head-aligned clips stay in sync (observed, 2026).
- **Jammed 23.976 timecode: real time = TC x 1.001** reproduced Premiere's own multicam placements (observed, Premiere
  2026). A transcript anchored by one constant offset to 23.976 media keeps a residual ~0.1% drift (up to 4 s over a
  long recording; observed, 2026): use a linear correction when frame accuracy matters.
- Clocks find candidates, audio proves a sync (`audio.md`, "External recorders").

## Rate reference table

| Source | Typical fps | timebase | ntsc |
|---|---|---|---|
| US government archive film transfers, US broadcast news archives | 29.97 | 30 | TRUE |
| YouTube (varies) | 23.976 or 29.97 | 24 or 30 | TRUE |
| European news-agency archives, PAL broadcast | 25 (50) | 25 (50) | FALSE |
| Modern cinema | 23.976 or 24 | 24 | TRUE or FALSE |
| iPhone | 29.97 or 59.94, sometimes true 30 | 30 or 60 | TRUE (FALSE for true 30) |
| CapCut timeline (default) | 30.000 | 30 | FALSE |
| Drone (varies) | 23.976, 25, 29.97, 59.94 | varies | varies |
| Stills (jpg/png) | n/a | 30 | TRUE (default) |

## Gotchas summary

- `<timebase>` is an integer; `<ntsc>TRUE</ntsc>` means pulldown (23.976, 29.97, 59.94).
- Frame counts are nominal; real time divides by the actual fps; SRT -> frames uses the actual fps.
- pproTicks = SOURCE in/out, at the clipitem's rate, with the 1001/1000 multiplier.
- Mixed-rate clipitems: sequence rate, real time, `in` rounded up, `out` clamped to the file. Resolve needs a twin.
- `-1` is "not set"; add the sequence `<timecode>` for displayed positions.
- Sequence timecode NDF; source DF start timecode kept as DF with its true frame number; BWF vs NDF drifts 3.6 s/h.

## Placing synced files on a timeline

An offset table's `offset_s` is `ref_t = take_t + offset_s`. `sync_stack.py` turns seconds into frames at the sequence
rate (`seconds * timebase [* 1000/1001 if NTSC]`, exact fractions) and rounds to the nearest frame; the residual is
at most half a frame and is written in the clip's log note. Details: `audio.md`, "Stacking from an offset table".
