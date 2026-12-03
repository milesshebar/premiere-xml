# Audio in xmeml: tracks, channels, levels, fades, links, the mix

How sound is described, routed, leveled, faded and linked to picture in an xmeml Premiere imports, and how to sync
external recorders before it goes in. Evidence words as in `structure.md`.

## Contents

- Tracks, outputs and channel types
- Native shapes for multi-channel files
- The `<file>` must describe the real audio
- Clip volume: Audio Levels
- Fades: audio transitions
- Links: picture and sound as one clip
- The summed mix
- Camera channels and phone audio
- External recorders and sync (and `sync_stack.py`, stacking from an offset table)

## Tracks, outputs and channel types

- **Premiere-only attributes are required for reliable routing**: `premiereTrackType` on the audio `<track>`
  (`Stereo`, `Mono`, `5.1`), `currentExplodedTrackIndex` on the track, `premiereChannelType` on the clipitem (`stereo`,
  `mono`), and a `<sourcetrack><mediatype>audio</mediatype><trackindex>N</trackindex></sourcetrack>` saying which
  channel/stream of the file it plays. Omitting them gives wrong channels or no audio.
- **`<outputs>` routing** (one `<group>` per output channel, `numchannels` 1, `downmix` 0) makes stereo work;
  without it Premiere downmixes unpredictably. For multicam ISOs one generator wrote `numOutputChannels` = max(2, ISO
  count) with one group per ISO (imported; claimed, Premiere 2026).
- What Premiere's own exports write (read 2026): a stereo file is exploded into two tracks with
  `currentExplodedTrackIndex` 0 and 1 and `totalExplodedTrackCount="2"`; a standalone mono track has 0 and
  `totalExplodedTrackCount="1"`. Track types vary by project: some Premiere exports type every track `Mono`, a
  whole-project export typed every track `Stereo`, including many holding only mono clipitems.
- Shapes that imported from generators: `fcp7_builder`'s `premiereTrackType="Stereo"`, `currentExplodedTrackIndex="0"`,
  no total, one `stereo` clipitem with `trackindex` 1 per 2-channel file (every clip, observed on Premiere 26.5.2,
  2026); and a multicam generator's one `Mono` track per WAV ISO with a running `currentExplodedTrackIndex`,
  `premiereChannelType="mono"` (observed, Premiere 2026). Neither is exactly Premiere's shape; both import.
- The builder writes `premiereChannelType="mono"` for 1-channel sources, as Premiere's exports do (Premiere 2026).
- Audio-only clipitems use the sequence rate (`timecode.md`).

## Native shapes for multi-channel files

Read off Premiere exports (Premiere 2026, re-surveyed with `scripts/xmeml_survey.py`):

- Sony XAVC MXF: `<file>` `channelcount` 8 (one mono stream per channel); one `premiereChannelType="mono"` clipitem per
  channel used, `sourcetrack` 1..8, each on its own track.
- Sony/GoPro/phone MP4 and stereo WAV: `channelcount` 2 and TWO clipitems, both `premiereChannelType="stereo"`,
  `sourcetrack` 1 and 2, on the two exploded tracks.
- Mono WAV (lav, recorder ISO): `channelcount` 1, one `mono` clipitem.
- `fcp7_builder` hard-codes one stereo clipitem per file. For an 8-channel MXF that has never been import-tested:
  mirror the native shape (`xmeml_survey.py` prints it from any export) before shipping multi-channel camera audio.

## The `<file>` must describe the real audio

- Channels, sample rate and duration come from ffprobe of the file the XML points at, never from the clip that happens
  to use it first. Audio clipitems pointing at a file described as video-only made Premiere refuse the XML (its crash
  report: an abort in audio-fader setup; observed on Premiere 26.5.2, 2026). Muting decides only whether an audio
  clipitem exists.
- A file with no audio stream gets no audio clipitems (the builder does this). To give such a clip sound from
  another file (a soundless render whose camera sound exists elsewhere), clone a neighbouring audio clipitem, strip its
  filters and links, point it at the other file with a new file id and masterclipid, `trackindex` 1, and find the
  offset by cross-correlation against a reference (agreed with the timecode math within 6 ms; observed, 2026).
- Mismatches a review of a generated XML found but didn't prove harmful or fatal (unverified, 2026): a mono AAC
  `.m4a` declared 2-channel `stereo`; a file whose first of three mono AAC streams is 96 kHz declared 2 x 48 kHz; MOVs
  with extra `apple_apac` (iPhone spatial audio) streams. `.m4a` itself is fine (Premiere exports reference them).
- Write `<depth>24</depth>` for 24-bit PCM sources (the builder writes 16 for all).

## Clip volume: Audio Levels

- **Clip volume = an `Audio Levels` filter on the audio clipitem, LINEAR gain**, in exactly Premiere's export markup:
  `<filter><effect><name>Audio Levels</name><effectid>audiolevels</effectid><effectcategory>audiolevels</effectcategory>
  <effecttype>audiolevels</effecttype><mediatype>audio</mediatype><pproBypass>false</pproBypass><parameter
  authoringApp="PremierePro"><parameterid>level</parameterid><name>Level</name><valuemin>0</valuemin>
  <valuemax>3.98109</valuemax><value>LIN</value></parameter></effect></filter>`.
- **Premiere's export never writes more than +12 dB (`valuemax` 3.98109), but its import takes up to +15 dB**: +18.2 and
  +20.1 both read back +15; `valuemax` doesn't matter (measured on Premiere 26.5.2, 2026). Every level in a
  generated XML read back as written up to that cap. Resolve 21 applies any value (+20.1 in, +20.11 measured).
- **Nothing else carries gain.** Two Audio Levels filters don't stack in Premiere (the last wins); xmeml has no Audio
  Gain field; Premiere doesn't export Amplify. So write the WHOLE gain in the one filter (right for Resolve) and list
  the part over +15 dB for the editor to add as Audio Gain: `scripts/xmeml_fold_gain.py`. **Superseded:** an earlier
  pass capped levels at +12 dB as "the xmeml maximum".
- Premiere's internal Volume Level is not the xmeml value: internal = `10^((dB - 15) / 20)` (0 dB = 0.177828, +15 dB
  = 1.0); read back dB = `20 * log10(internal) + 15`.
- **Premiere's "FCP Translation Results" report misstates the clamp.** On import it writes a report to `~/Documents` and
  adds it to the project, saying levels "above +6db ... had to be clamped at +6db". The real clamp is +15 dB (an
  unfiltered clip reads 0.177828, flagged clips read 1.0, +12 dB clips are never flagged; Premiere 26.5.2, 2026).
  Remove the report item from a project you hand over (move it to a bin, `deleteBin()`).
- **Keyframed levels** carry a static `<value>` plus `<keyframe>`s (`when` in source frames). Anything that rescales
  levels must scale every keyframe value too, or refuse; `xmeml_fold_gain.py` refuses (code review, 2026).
- Resolve exposes no audio volume property through its API: measure gain from a render (RMS against the source where
  the clip plays alone).

## Fades: audio transitions

- A fade is a `<transitionitem>` at the clip edge: `<alignment>end-black</alignment>` (or `start-black`),
  `<cutPointTicks>` = the transition length in ticks for end-black (0 for start-black), effect `Cross Fade (+3dB)` /
  `KGAudioTransCrossFade3dB` / `audiotransition` / `audio`. It sits in the audio `<track>` right after (end) or before
  (start) its clipitem. A cross-fade between two clips is alignment `center` (or `end-black`/`start-black` pairs).
- **Premiere's exact markup** (Premiere exports, 2026): children `start end pproTicksIn pproTicksOut alignment
  cutPointTicks rate`, then `<effect>` with `name effectid effecttype mediatype wipecode wipeaccuracy startratio
  endratio reverse` and **no `<effectcategory>`**. `scripts/premiere_canon.py trans` rewrites to it.
- Both NLEs played them (Premiere 26.5.2, Resolve 21, 2026); Resolve lists them as media-less items.
- `<clipindex>` in links counts transitions too (below).

## Links: picture and sound as one clip

- **Links work when written in Premiere's own markup with source-point pproTicks**: linked A/V pairs imported linked
  and in sync, and nothing else linked (observed on Premiere 26.5.2, 2026). Without links every clip imports as
  separate picture and sound, and trimming a shot moves picture without sound (Premiere's own export of one timeline
  carries a link group for every A/V pair; measured on a real Premiere export, 2026).
- Markup (Premiere exports; a large export checked): each member clipitem gets a `<link>` for EVERY member,
  itself included, after filters and markers and before `<logginginfo>`: `<linkclipref>`, `<mediatype>`,
  `<trackindex>` (1-based), `<clipindex>` (1-based position on its track counting every clipitem, transitionitem and
  generatoritem), and `<groupindex>1</groupindex>` on audio entries. `scripts/xmeml_link.py` writes it for the
  builder's `X` / `X-audio` pairs, including sound matched back from another file (`--matched-back`).
- When merging XMLs, renumber `linkclipref`s with the clipitem ids (`structure.md`).
- **Never link multicam angles.** Angles stacked for Create Multi-Camera Source Sequence must stay independent or
  multicam creation misbehaves (earlier notes; claimed, never re-tested).
- **Superseded (2026):** "Do NOT ship camera A/V pairs from generated XML; `<link>` makes it WORSE" (earlier notes,
  2026). That failure (audio re-conformed, flagged out of sync by mirror-image offsets, striped out of range) was most
  likely the timeline-position pproTicks bug. A competing, untested explanation: the members were in different units
  (WAV at the sequence rate, video native); Stereo-typed tracks were also blamed. A pattern that imports clean without
  links: video-only camera clipitems, audio only as standalone WAV tracks, camera
  scratch reachable by match frame. Standalone WAV tracks are still right for recorder ISOs.

## The summed mix

- **xmeml has no master bus or limiter.** Gains carried from another NLE can sum far past 0 dBFS in Premiere: a CapCut
  mix that CapCut's limited master kept near 0 dBTP summed more than 10 dB above that (observed, Premiere 2026).
- `scripts/xmeml_mix_check.py` decodes each audio clipitem's exact range (pproTicksIn, Time Remap speed, sourcetrack),
  applies its levels and fades, sums the timeline and reports LUFS, true peak and stretches over a ceiling. Re-level by
  role if needed (a project decision; for example dialogue -19 LUFS, featured sound -20, beds 10 dB under speech, every
  clip capped at -2 dBTP). A master for social platforms (-14 to -16 LUFS) needs loudness normalization at export.
- **Any checker that decodes media must stop on a decoder error, never pad with silence or black.** A checker that
  reads pathurls with a regex and doesn't decode `&amp;` fails on every file with `&` in its name; padding those with
  silence makes the mix look fine.
- ffmpeg `atempo` accepts 0.5 to 100 per instance (0.25 is rejected outright); chain stages of 0.5-2 to simulate any
  speed (code review, 2026).
- Also check every audio clipitem's source has an audio stream; a second-by-second RMS comparison against a reference
  render finds silent gaps.

## Camera channels and phone audio

- **Sony multi-mono MXFs can carry the mic on channels 3/4 with 1/2 silent**, or other channels dead depending on the
  camera's audio setup. Resolve's renders take channels 1/2 by default, so a "camera only" render of such files comes
  out silent (observed, Resolve, 2026). Measure every channel (`volumedetect` per stream) before choosing a
  mapping; in ffmpeg map `0:a:N` explicitly.
- **Phone files' audio is offset from their video by up to ~140 ms** (VFR, late audio start). Never "refine" a picture
  sync with audio from a phone file; trust an editor's Premiere sync for picture (observed, 2026). Within about +-1
  frame is the floor between 24, 23.976 and 29.97 material.

## Checking a sync inside an existing XML

`scripts/xmeml_sync_check.py X.xml` measures whether recorder audio stacked under picture lines up (its own tests are
synthetic, 2026; not checked in Premiere). Audio sync proposes and a person confirms.

- **What it pairs.** Each video clipitem's own audio against every audio clipitem from a different file that overlaps it
  in time. The source second each clip plays at a timeline second comes from `pproTicksIn` (or `in` at the clipitem's
  own rate) plus the elapsed sequence time, so NTSC and mixed-rate clipitems follow `timecode.md`.
  Time Remap clips, clips whose source length differs from their timeline length (a speed change with no filter) and
  clip edges inside a transition (`-1` start or end) are reported unmeasurable, not guessed.
- **Several windows, whole overlap.** `--windows N` (default 3) windows of `--window-s` seconds, one centred in each
  of N equal slices of the overlap, correlated with the `audio_sync.py` correlator over +-`--search-s` seconds. A short
  check near the head can look fine while the rest of the overlap is off.
- **One sign.** Lag is positive when the recorder's sound plays LATER on the timeline than the same sound in the
  picture's audio, so the recorder clip must move earlier by the lag. A recorder placed 2 frames late reads +2 frames.
  The tool reports lag in milliseconds and in frames at the sequence rate.
- **A distant camera reads late, and the tool does not correct it.** A camera several metres from the talker hears
  everything 0.1-0.4 s after the recorder does, so such a pair reads negative by that much and fails. That is physics
  and an editor's choice, not a sync error: read the number, do not trust the verdict blindly.
- **Verdicts.** `pass`: every measured window within `--max-frames` (default 1 frame at the sequence rate) of zero.
  `fail`: a window further off, or windows that disagree with each other by more than that (drift, a speed change or
  one false peak). `unmeasurable`: missing media, no audio stream, silent audio, overlap under 2 s, a window without a
  clear correlation peak, or half the windows or fewer measurable. Unmeasurable is never a pass.
- **Window thresholds** are shared with `audio_sync.py`'s chunk check (`CHUNK_MIN_SCORE`, `MIN_NCC`,
  `MIN_SECOND_RATIO`, imported, so they cannot drift apart). On synthetic fixtures a true match scores 140+ and
  unrelated noise 4-5; other rooms may differ.
- **Exit codes.** 1 if any pair fails; otherwise 3 if any pair is unmeasurable or no stacked pair was found (nothing
  proven); otherwise 0. 2 is a usage error. An XML that is not readable, has no sequence or lacks a clip's start or end
  stops with a plain message and status 1. A pass where only some windows measured says so ("pass (2/3 windows)").
  `--json FILE` writes every pair and window.
- **How it fails.** A recorder more than `--search-s` off reads unmeasurable, not wrong. Loud shared events (PA, music)
  can hold a peak on unrelated audio; the multi-window agreement test catches most of that, not all. A phone camera's
  audio can sit ~140 ms off its own picture, so a phone pair may fail by that much with a correct edit.

## External recorders and sync

Generic lessons from syncing lavs and recorders to cameras (observed, 2026); the timeline rules are in `timecode.md`.

- **Clocks find candidates; only audio proves a sync.** Even jammed recorders sat 0.03-0.16 s off camera timecode,
  varying by take; an unjammed camera can be hours off and wander. Give every stacked track its final offset from
  audio correlation.
- BWF `time_reference` = samples since midnight / sample rate. Zoom F3 files carry `time_reference` 0 (no clock).
- A Zoom F3 writes its two inputs as separate 32-bit float mono files (`_Tr1`/`_Tr2`, sample-locked): stack every input
  that has sound with its sibling's sync. MixPre takes are poly WAVs with named tracks: one track per channel.
- Cross-correlation attractors: loud events heard on every mic "lock" unrelated clips, even with two mics agreeing.
  Reject a lock that lands in two sequential recordings or overlaps another clip from the same device; check with
  several long probes across the whole window, not a short +-3 s lag search (which can't see a bigger misplacement).
  Distant wides read 0.1-0.4 s late from sound travel; that isn't a sync error.
- An editor's own sync sequence is good evidence, and `scripts/hand_sync.py` reads it into the shared offset table as
  `hand` rows (details and failure modes: `prproj.md`, "Hand syncs"). A hand sync is authoritative for picture; audio
  confirms it. An ordinary edit (a music bed under a long clip) looks like a sync, so rows are `locked` only from
  sequences named with `--sequence`; otherwise they are `unsure`. It proposes and a person confirms.
- For multicam XML, stack every co-rolling angle and every recorder channel on its own track, all at frame 0 offset by
  their syncs; use lossless WAV ISOs, not the AAC in camera files. In Premiere, Create Multi-Camera Source Sequence
  with **Synchronize Point: In Points** so it doesn't re-sync by timecode (claimed, Premiere 2026).

### Finding offsets: `scripts/audio_sync.py`

`audio_sync.py --ref REC [REC ...] --take CLIP [CLIP ...] --out sync.json [--seed table.json] [--window 120] [--channel
auto|N] [--band 150:3000]` writes an offset table (`scripts/sync_table.py`; `ref_t = take_t + offset_s`, negative
allowed, files keyed by full path) with one row per take and recording. It proposes; a person confirms. A wrong `locked`
is worse than no answer, so `unsure` and `none` are normal answers and every row keeps its numbers (score, ncc,
second_ratio, halves_ms, drift_ppm, per-chunk offsets) so thresholds can be tuned. Exit 1 when any take has no `locked`
row.

What it does:

- Decodes with ffmpeg to band-passed mono, using each file's loudest channel (channels are numbered across all audio
  streams) and trying the next if nothing locks. Silent channels are skipped.
- Searches every lag, negative ones included, block by block, at a coarse rate (2 kHz) on the loudest 20 s of the take.
  The correlator is exact integer arithmetic on Python's C `decimal` (libmpdec multiplies huge numbers with an exact
  FFT-class transform), checked against a brute-force dot product. It fails plainly if the C `decimal` is missing. A 10
  minute take on a 60 minute stereo 48 kHz recording took about 16 s and 270 MB (one laptop, synthetic noise, 2026).
- Checks the best peak with probes spread over the whole overlap (halves, or chunks of at most 5 minutes; the first
  probe from the first half, the last from the last half), each at 16 kHz within 0.25 s of the coarse offset.
- `locked` needs all of: a coarse peak score of at least 10 (robust sigmas: median and MAD of the correlation over the
  searched lags), best peak at least 1.5 times the next distinct peak, every chunk confirming (local score at least 6
  inside the narrow window, normalized correlation at least 0.06), and chunk offsets within 40 ms of each other (about
  one frame at 24-25 fps: the tool claims frame-level agreement, not 10 ms; phone audio against a lav can legitimately
  disagree by tens of ms between chunks, wrong locks by hundreds). Anything with a real peak that fails a check is
  `unsure`; no peak is `none`.
- Drift is reported, never corrected: `drift_ppm` is the slope of the chunk offsets along the take. A clock 100 ppm off
  moves a 4 minute take by 24 ms end to end, so it comes back `unsure` with the disagreement in the note. Nothing is
  time-stretched.
- A seed (a table row, matching BWF `time_reference` / iXML timestamps or embedded timecode converted to real seconds,
  or creation times) only narrows the search to the seed plus or minus `--window`. Its score and second-peak ratio are
  still measured over seed plus or minus 5 windows, so a competing peak just outside the window counts against it. If
  the window does not lock, the full search runs and the note says so. Clock seeds are times of day without a date: a
  difference over 12 hours is read as the other side of midnight, so a recording that spans midnight needs a table seed.
- Across a run it rejects locks that cannot all be true. Always on: two recordings with a known relative offset (a
  `locked` seed row) must agree for one take. Only for files you declare as one device with `--device NAME=GLOB`
  (repeatable, fnmatch on the full path; `--same-device folder` is an opt-in shorthand that treats each folder as a
  device): one take locked into two recordings of one device more than 1 s apart (one recorder cannot be in two
  sequential files), and two clips of one device overlapping on one recording. Nothing is assumed by default, because
  real shoots put several recorders and cameras in one folder. A take and a recording that are the same file are
  skipped.
- Refuses online-only cloud files (macOS dataless flag) with a plain note instead of hanging. Run time grows as takes x
  recordings x recording length (about 16 s for one 10 minute take on one 60 minute recording); decoded audio is kept in
  temporary files (about 14 MB per channel-hour), each deleted as soon as no remaining pair needs it, and the rest
  removed when the run ends, including on Ctrl-C or SIGTERM. Large multi-stream camera files (tens of GB, 8 mono audio
  streams, on an external drive) interleave audio with picture, so each ffmpeg call that reads a channel reads most of
  the file: the tool reads each file in full twice (one pass measuring every channel, one pass decoding every channel it
  may try) and the chunk checks then seek to a 10 s span and skip picture.

How it fails:

- Loud shared events still look like a sync on short takes; the chunk probes and the checks above catch most, not all.
  Long takes are safer than short ones; a take under about 16 s has only two short probes.
- Distant mics read 0.1-0.4 s late from sound travel; the delay is in `offset_s` as measured. A phone file's audio can
  sit up to about 140 ms off its own picture, so an audio lock on a phone clip can differ from an editor's picture
  sync by up to about 0.1 s. That is expected: hand sync stays authoritative for picture, audio confirms.
- With these thresholds most phone-clip pairs still come back `unsure`. That is by design (a person confirms), not a
  failure.
- Only waveform correlation: very distant or reverberant mics, wind, or music that repeats can give `unsure`.
  Onset-envelope matching is not implemented.
- The thresholds were set from a private validation set of real recordings (phone clips and pro cameras against lav and
  recorder files), 2026, with no false locks on that set. Coarse rate 2 kHz, second-peak ratio 1.5 and probe length 10 s
  were tested and kept (4 kHz coarse was worse, 30 s probes no better); the 150:3000 Hz band was not varied. Other rooms
  may differ: treat every `locked` as a proposal.

  recorder files), 2026, with no false locks on it. Coarse rate 2 kHz, second-peak ratio 1.5 and probe length 10 s were
  tested and kept (4 kHz coarse was worse, 30 s probes no better); the 150:3000 Hz band was not varied. Other rooms may
  differ: treat every `locked` as a proposal.

### Stacking from an offset table: `scripts/sync_stack.py`

`sync_stack.py sync.json OUT.xml [--layout multicam|full] [--include-unsure] [--name NAME] [--tolerance-ms N]` reads
the table `sync_table.py` defines (`ref_t = take_t + offset_s`) and writes stacked sequences. Status: synthetic tests
only (2026). **Premiere's import of the output, and Create Multi-Camera Source Sequence from it with Synchronize Point
set to In Points, are unverified.** Audio sync proposes; a person confirms.

- **Which rows count.** `locked` rows (and `unsure` with `--include-unsure`) whose basis has `audio` or `hand`.
  `rejected`, `none` and clock- or seed-only rows are ignored: clocks are candidates, never proof. Files with no usable
  row are listed as unplaced.
- **Which row wins** for one pair of files: a locked `hand` row, then a locked `audio` row, then `unsure`. A lower row
  that disagrees with the winner by more than the tolerance (default 50 ms) is reported, not used. Two rows of the same
  class that disagree by more than the tolerance are a contradiction and refuse the group.
  A hand row that wins against an audio row more than the tolerance away is a **CONFLICT**: hand still places the
  clips (an editor's sync is authoritative for picture), but the report prints a CONFLICT line naming both offsets,
  the picture clips' log notes carry it, and the exit status is 1 (the XML is still written). A person decides.
  Clips placed through an `unsure` row (with `--include-unsure`) say "placed from an unsure row" in their log note and
  in the report.
- **Groups.** Files are nodes, usable rows are edges; each connected component is one overlap group and one sequence.
  Positions are resolved from one anchor (the first path in sorted order). A cycle that does not close within the
  tolerance refuses the group and names the pair; nothing is averaged. A group with no picture file is refused.
- **Output.** One sequence per file (SKILL.md rule 1): with several groups the files are `OUT-1.xml`, `OUT-2.xml`,
  numbered by group, so a refused group leaves a gap. Exit 1 if any group was refused; the others are still written.
- **Tracks.** Angles on V1, V2, ... (earliest start first). Every recorder channel, then every camera scratch channel,
  on its own audio track, each clipitem's `sourcetrack` set to its channel (the builder alone writes 1). Files of other
  than 2 channels get `mono` clipitems; the track shape is the builder's, not Premiere's own, so the multi-channel
  shapes are untested. No `<link>`, no `<multiclip>`, one full `<file>` per id.
- **`--layout multicam`** (default): timeline zero is the latest start of any file in the group, each clip's source in
  puts that instant at frame 0, the duration runs to the earliest end, and the common length is also capped by each
  file's frame count. Angles must share timebase, NTSC flag and frame size; otherwise the group is refused and the odd
  file is named. No overlap at all is refused (use `--layout full`).
- **`--layout full`**: every file at its own start frame relative to the earliest, source in 0, full length. Mixed
  rates and sizes are allowed here (the builder re-expresses the mixed rates); no fit scale is written, so a smaller
  angle will not fill the frame.
- **Accuracy is one frame, not a sample.** Starts and source ins round to the nearest frame at the sequence rate, for
  recorders too (an audio-only file takes the sequence's rate). The sub-frame residual is in each picture clip's log
  note and in the printed report. Distant-camera delay is not corrected; a hand offset is not refined with audio.
