# DaVinci Resolve and xmeml

Resolve imports FCP7 xmeml too, and it is a good second check: Claude can drive it by script, read every clip back and
render low-res frames without a human. But it reads a few fields differently from Premiere, so one XML doesn't always
serve both, and a Resolve render is not proof of Premiere timing. Measured on Resolve 21.0.1 unless noted. Evidence
words as in `structure.md`.

## Contents

- Same in both
- Different: build a Resolve twin
- Picture: scale, position, rotation
- Media linking and names
- Scripting API notes
- Other interchange formats

## Same in both

Verified in 2026 by importing one XML into Premiere 26.5.2 and Resolve 21.0.1 and comparing renders with a reference
export: cuts, links (`GetLinkedItems`), Basic Motion with source-normalized `center`, Time Remap (both real time), Audio
Levels (Resolve uncapped, Premiere to +15 dB), audio cross-fades (Resolve lists them as media-less items). Ordinary fit
scale, small moves and 90/180 rotation matched even before the `center` fix. Resolve also accepts things Premiere
refuses: a `<file id>` defined twice (Resolve 21.0.1, 2026), and a minimal xmeml with no pproTicks, masterclipid, uuid
or audio (Resolve, 2026). So "Resolve imported it" never proves Premiere will.

## Different: build a Resolve twin

- **Mixed-rate in points: Resolve reads `<in>` as nominal timecode, Premiere as real time.** For a clipitem without Time
  Remap whose media is NTSC (23.976, 29.97) on a non-NTSC sequence (CapCut's 30.000), they land 0.1% apart (1.4 s at a
  1,440 s in point; every such clip was off in Resolve, observed on Resolve 21.0.1, 2026). No Resolve setting
  helps: Project Settings "Mixed frame rate format" (`timelineFrameRateMismatchBehavior` fcp7 | fcpx | resolve;
  settable only with no timelines) changed nothing. Fix: a Resolve copy with `in = round(in_premiere / 1.001)` (out
  moved with it), everything else byte-identical: `scripts/xmeml_for_resolve.py` (one-shot: don't feed it its own
  output). The twin matched the reference export.
- On an NTSC sequence (29.97, 23.976) both readings agree for NTSC media, but then true-30 media drifts instead (up to
  several frames for a late in point), so changing the sequence rate only moves the problem.
- Consequence: **a Resolve render can't prove Premiere timing for NTSC sources on a non-NTSC sequence.** Check
  everything else with it.
- **Superseded (2026):** written with native-rate clipitems (before the sequence-rate rule, `timecode.md`),
  Resolve placed many clips at ~80% of their source time.

## Picture: scale, position, rotation

- Set `timelineInputResMismatchBehavior = centerCrop` before importing, so Basic Motion `scale` means % of native
  pixels as in Premiere; with it, Resolve 21 placed every reframe like Premiere, a 180% vertical included (2026).
  **Superseded:** an earlier note that "Resolve's Basic Motion import differs from Premiere's on large zoom + offset"
  came from the old sequence-normalized `center`.
- Under centerCrop, Zoom 1.0 = native pixels and Pan/Tilt move `Pan x src_w / 1920` and `Tilt x src_h / 1080` px, so
  Inspector numbers are per-clip units (observed, Resolve 2026).
- Under scaleToFit (1920x1080 timeline): Zoom = scale/100 of Resolve's fit size, Pan = horiz x 1920, Tilt = -vert x
  1080; Pan moves the image `Pan x fit_width / timeline_width` px (954 -> 804 px for a 1620-wide fit), so write
  `horiz x 1920 / fit_width` (observed, Resolve 2026).
- **Rotation sign is flipped:** Premiere -90 = Resolve +90. Resolve 21 honors display-matrix flags on import, so only
  unflagged vertical-rig footage needs `RotationAngle` (-90 for a Premiere +90 rig) plus Zoom 16/9 in a 2160x3840
  timeline (9/16 in UHD) under the default scale-to-fit (observed, Resolve 2026).
- Keyframes: per-frame Basic Motion keyframes in xmeml import into Resolve 21 and reproduce eased moves
  (`motion-speed.md`); Resolve's API can neither read nor write keyframes, so xmeml is the way in.

## Media linking and names

- **Resolve links media by timecode extents: write each file's real embedded start TC** in `<file><timecode>`. With
  00:00:00:00 on TC-bearing files, `ImportTimelineFromFile(..., importSourceClips=True)` returned None ("Operation
  canceled") (Resolve 21.0.1, 2026).
- `importSourceClips=False` alone never linked, even with the media pre-imported (2026); with
  `sourceClipsFolders: [the media-pool folder holding the clips]` it linked to the pool, nothing offline
  (observed, Resolve 2026). Pass `sourceClipsFolders` or clips import offline.
- **Resolve reads digits in a still's name as an image sequence**: `black_1920x1080.png` became
  `black_1920x[1080-1379].png` and the render failed "Full resolution media not found". Name stills without digits.
- `ImportMedia` wants the exact on-disk case (`.CRM`, not the `.crm` Premiere's XML writes); import one file per call;
  it returns items out of order, so match by `GetName()` (observed, Resolve 2026).
- Resolve renders channels 1/2 of a multi-mono file by default: Sony MXFs with the mic on 3/4 rendered silent
  (`audio.md`).

## Scripting API notes

- `ImportTimelineFromFile` is a MediaPool method, not Project; it needs an absolute path (a relative one returns None);
  parentheses in the file name are fine.
- `GetSourceStartTime/EndTime` include the file's embedded start TC, and read 0.1% off on Time Remap clips while the
  render is right. `GetSourceStartFrame/EndFrame` can be 1-2 frames off; prefer `GetLeftOffset()` and
  `GetSourceStartTime/EndTime` (observed, Resolve 2026).
- Audio items expose no volume property: measure gain from a render.
- `AppendToTimeline` `endFrame` is EXCLUSIVE. `AddMarker` frames are relative to the timeline start.
  `GetIsTrackEnabled` reads False for any timeline that isn't open. Rendered "individual clips" get a suffix = the
  absolute start TC in frames.
- Scratch projects: names must be unique per run; close the current project before deleting/creating one; delete it
  afterwards. `scripts/resolve_interop_check.py` empties a scratch project, sets the timeline, imports, reads every clip
  back and can render a 640x360 check.

## Other interchange formats

- **Premiere's OTIO export doesn't import into Resolve 20.3.1** (Clip.2 / media_references / TC-anchored RationalTimes;
  even the unmodified file failed, 2026). It is also many times the XML's size, expands nested sequences (a clip is
  repeated for every nest instance) and loses Black Video (observed, Premiere 2026). FCP7 xmeml is the reliable
  Premiere -> Resolve path.
- `.drt` is Resolve's binary timeline format; not parseable.
- FCPXML 1.8 (rational-time strings like `"1001/30000s"`, assets/formats as first-use resources, extra video tracks
  as `lane`-tagged spine siblings) is another route into Resolve; its Resolve import is unverified here.
- For review and selects timelines, building straight in Resolve via its scripting API (with LUTs, scale-to-fit,
  rotation checked on rendered frames) was much cleaner than a Premiere XML round trip (observed, 2026).
