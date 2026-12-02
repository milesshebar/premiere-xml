# CapCut as a source: draft JSON to xmeml

How a CapCut project stores an edit, and how each part maps to Premiere/Resolve xmeml. Learned on CapCut 9.5.0 (macOS)
converting a CapCut edit to xmeml for Premiere 26.5.2 and Resolve 21 (2026), checked frame by frame against CapCut's
own export. The draft-to-xmeml builder and audio-mix step are not included; everything after the
build is a generic script in `scripts/`. "Verified" below means checked against the CapCut export or by importing the
XML; anything else says so.

## Contents

- Where CapCut keeps projects
- The draft JSON
- Timing
- Picture: scale, position, rotation, HDR
- Speed
- Sound: volume, fades, loudness, the mix
- Titles
- What doesn't carry (or isn't handled yet)
- Pipeline and checks
- Remote helpers (a Mac without ffprobe)

## Where CapCut keeps projects

- Drafts live in `~/Movies/CapCut/User Data/Projects/com.lveditor.draft/` unless `currentCustomDraftPath` in
  `~/Movies/CapCut/User Data/Config/globalSetting` points elsewhere (a Dropbox folder works).
- **Moving drafts needs a repoint** (CapCut 9.5, 2026). Each project's `draft_meta_info.json` stores absolute
  `draft_fold_path`/`draft_root_path`, and the root `root_meta_info.json` stores `draft_cover`, `draft_fold_path`,
  `draft_json_file`, `draft_root_path`. After a move CapCut kept writing its index to the old root until those were
  rewritten: replace the exact old-root prefix where it is followed by `"` or `/`. Nested
  `subdraft/*/draft_content.json` can carry the old root too. Back up every file you change; quit CapCut first.
- **Validate CapCut JSON with JXA `JSON.parse`, not `plutil -lint`**: plutil rejects `null`, which CapCut writes.
- **CapCut 9.5 keeps two saves, `draft_info.json` and `draft_content.json`, and they can disagree** (measured
  on CapCut 9.5, 2026: `draft_content.json` was the newer save and extended some segment tails; CapCut's export
  followed the newer save to the frame). Build from the newest save, and refuse to build when the two time any
  segment differently without saying which one wins.

## The draft JSON

All times are **microseconds** (integers). Top level: `fps` (the timeline rate, 30.0 by default: a non-NTSC 30.000
timeline), `canvas_config` (`width`, `height`, `ratio`), `duration`, `is_drop_frame_timecode`, `tracks`, `materials`,
`keyframes`.

- `tracks[]`: `type` is `video`, `audio` or `text`; each has `segments[]`. Video tracks in list order map to V1, V2...
  bottom to top (the builder did this and the frame check matched the export).
- A segment: `material_id`; `target_timerange` {`start`, `duration`} = the timeline range; `source_timerange` = the
  range in the file; `speed`; `volume`; `clip` {`scale` {x, y}, `transform` {x, y}, `rotation`, `flip` {horizontal,
  vertical}, `alpha`}; `extra_material_refs` (ids into `materials.speeds`, `audio_fades`, `loudnesses`, `canvases`,
  `sound_channel_mappings`, `vocal_separations`...); `is_tone_modify`; `reverse`; `common_keyframes`.
- `materials.videos[]`: `type` (`video` or `photo`), `path`, `duration`, `width`, `height`, `has_audio`, `crop`,
  `crop_scale`. `materials.audios[]`: `type` (e.g. `extract_music`), `path`, `duration`. `materials.texts[]`: `type`
  (`subtitle` for captions), `content` (a JSON string: `{"styles": [...], "text": "..."}`), `font_size`.
- **Materials repeat per import with durations microseconds apart.** Use one duration per file (the minimum), or out
  points overrun the file by a frame.
- **Compound clips** are `materials.drafts[].draft` (a nested draft) plus folders in `subdraft/`. Unused compound clips
  stay in `subdraft/`: check the main timeline references one before chasing its media. An inventory has to walk the
  main draft, every nested draft and every `subdraft/*/draft_content.json`.
- **CapCut stock media** sits in its container (`onlineMaterial/*.image`; the built-in black card is a `photo` material
  named 黑 with a 3-hour duration). Replace it with a generated still (name it without digits: see `resolve.md`).

## Timing

- Timeline frame = `round(us * fps / 1e6)`.
- **Video in points round UP: `ceil(t * fps - 1e-3)`.** CapCut shows the first source frame at or after the requested
  time (verified on moving shots, CapCut 9.5, 2026). With that, every cut landed exactly. Mid-clip, 23.976 material
  on a 30p timeline still differs from Premiere by one source frame in a few places (the frame-repeat cadences
  differ); nothing fixes that in the XML.
- Audio-only clips: `round(start * fps)` is fine (sound follows pproTicks anyway).
- **CapCut holds the last frame** when a segment runs past the end of its file. Premiere doesn't: trim the clipitem to
  the file (and log it), or add a freeze frame by hand.
- CapCut's 30.000 timeline is non-NTSC, so NTSC (23.976, 29.97) sources need the Resolve twin (`resolve.md`).
- Then write mixed-rate clipitems the Premiere way (`timecode.md`); `fcp7_builder` does it from native-frame inputs.

## Picture: scale, position, rotation, HDR

CapCut fits every clip to the canvas; **Premiere does not fit on xmeml import** (Scale to Frame Size isn't in xmeml),
so every clip whose display size differs from the sequence needs a Basic Motion filter (`motion-speed.md`). Measured
and verified in Premiere 26.5.2 and Resolve 21, 2026:

```
dw, dh = the source's DISPLAY size (coded width/height swapped for a +-90 rotation flag; visible 1080, not padded 1088)
scale  = 100 * min(seq_w / dw, seq_h / dh) * clip.scale.x
center.horiz =  clip.transform.x * (seq_w / 2) / dw      # CapCut transform is in half-canvas units, y up
center.vert  = -clip.transform.y * (seq_h / 2) / dh
rotation     =  clip.rotation                            # both clockwise-positive
```

- **Superseded (2026):** an earlier builder wrote `center = (x/2, -y/2)` (sequence-normalized). That is right only
  when the source is the sequence size; vertical and other non-1920x1080 sources landed 1.2-1.8x too far.
- Rotation flags need no compensation for CapCut cuts: CapCut and Premiere 26.5.2 both apply +-90 display matrices, so
  CapCut's own Rotation goes in as is. If a flagged file misbehaves anyway, bake the rotation into a transcode.
- **iPhone HDR (HLG / Dolby Vision) clips:** CapCut tone-maps them; Premiere needs the sequence's Auto Tone Map Media,
  which xmeml can't set (`motion-speed.md`, "Look").
- `scale.x` and `scale.y` were equal on every clip tested (uniform scale); a non-uniform CapCut scale has no tested
  mapping.

## Speed

- `segment.speed` (also `materials.speeds[].speed`, `mode` 0 = constant) equals `source_timerange.duration /
  target_timerange.duration`. Constant speeds go into the XML as Time Remap with `scripts/xmeml_speed.py`
  (`motion-speed.md`); constant speeds from 0.68x to 2x read back exact in Premiere and within a frame in Resolve
  (2026).
- `is_tone_modify` false means CapCut keeps pitch. xmeml can't say Maintain Audio Pitch: check it by hand on sped sound.
- Not handled: `curve_speed` (speed ramps) and `reverse`; `xmeml_speed.py` refuses reverse/freeze.
- A clip a builder cut short to fit its file at 100% gets its full length back once the speed is applied
  (`xmeml_speed.py` does this).

## Sound: volume, fades, loudness, the mix

- **Volume** is a linear factor on each segment (`volume`; 0 = muted; up to 10 = +20 dB). Write it as an Audio Levels
  filter (linear, `audio.md`). Premiere's import caps a clip at +15 dB, Resolve doesn't: write the whole value, then
  `scripts/xmeml_fold_gain.py` lists the remainder for Premiere's Audio Gain. (Superseded: an earlier version capped
  levels at +12 dB, and the builder's log said "above +6 dB use Audio Gain"; the real cap is +15, measured on Premiere
  26.5.2, 2026.)
- A muted segment gets no audio clipitem, but its `<file>` must still describe the file's real audio (`audio.md`).
- **Fades:** `materials.audio_fades[]` (`fade_in_duration`, `fade_out_duration`, microseconds), reached through
  `extra_material_refs`. Write them as `Cross Fade (+3dB)` audio transitions, `start-black` / `end-black`
  (`audio.md`). Imported and played correctly in both NLEs (Premiere 26.5.2, Resolve 21, 2026).
- **Loudness normalization:** `materials.loudnesses[]` (`enable`, `target_loudness`). Not tested (no draft tested
  had it enabled), so how it maps is unverified; measure such clips rather than trusting their `volume`.
- **CapCut limits its master, xmeml has no master bus.** Gains that sound fine in a CapCut export can sum well past
  0 dBTP in Premiere, while CapCut's own export of the same timeline stays near 0 dBTP (observed, 2026). Run
  `scripts/xmeml_mix_check.py` before delivering, and re-level if needed (a project decision).
- Match XML audio clipitems back to CapCut segments by record position (start and length within a frame); assert every
  clipitem matches exactly one segment and every gain/fade segment found a clipitem.

## Titles

- CapCut captions are `texts` with `type: "subtitle"`; the words are in `json.loads(content)["text"]`, timing in the
  segment's `target_timerange`, position in `clip.transform` (y -0.73 = lower third). xmeml can't carry captions:
  write an SRT (sorted by start, `HH:MM:SS,mmm`) and import it into Premiere's Captions (`captions-srt.md`). Style
  (font, size, stroke) is lost; set the caption track style once by hand.

## What doesn't carry (or isn't handled yet)

Unverified or not attempted, because no draft tested used them: flips (`clip.flip`; Basic Motion has no flip),
opacity (`clip.alpha`), crops (`crop`, `crop_scale`), keyframes (`keyframes`, `common_keyframes`), speed ramps, reverse,
canvas backgrounds and blur (`materials.canvases`), CapCut effects, filters, transitions between video clips, text
animations. Log each in the clip's `<logginginfo>` so the editor sees it.

## Pipeline and checks

Order that worked (each step a separate script; the generic ones are in `scripts/`): build (draft JSON -> builder ->
xmeml + SRT + clip log + an EDL json of the CapCut timing) -> `xmeml_repath.py` if media moved -> carry volume and fades
-> `xmeml_mix_check.py` -> re-level -> `xmeml_link.py` -> `premiere_canon.py trans order` -> `xmeml_fold_gain.py` ->
`xmeml_speed.py` -> `xmeml_for_resolve.py` (Resolve twin) -> `xmeml_check.py`. Then import and read back
(`import-verify.md`).

Check against a CapCut export of the same timeline (render one at the canvas size):
- **Cut points:** for each XML cut, find the frame where the picture changes in the export (largest grayscale frame
  difference within +-3 frames, ambiguous if the jump isn't 2.5x the next one); every cut landed at offset 0.
- **Per clip:** `scripts/xmeml_frame_check.py` redraws each visible clip from the XML (source frame, Basic Motion, Time
  Remap) and correlates it with the export (most clips ok, a few within 1-2 frames, no mismatch). A clip-midpoint
  comparison of two renders (export vs an NLE render, best of +-3 frames, 0.85 bar) checks a whole NLE render.
- **Drift:** where a render comparison is low, search +-45 frames for the best match to tell timing from framing.
- **Edit lists:** an MP4's `elst` media_time and `ctts` box move where frame 0 is; a small `elst` reader (not included)
  helps when a source is consistently a frame off (no general rule was established).

## Remote helpers (a Mac without ffprobe)

- Media metadata over SSH with only stock macOS: JXA with
  `$.NSBundle.bundleWithPath('/System/Library/Frameworks/AVFoundation.framework').load` then
  `$.NSClassFromString('AVURLAsset')` (`ObjC.import('AVFoundation')` alone leaves `$.AVURLAsset` undefined): duration,
  track counts, `nominalFrameRate`, `naturalSize`, `preferredTransform` (rotation), codec.
- `avconvert --preset PresetPassthrough --start S --duration D` trims without re-encoding and is on every Mac.
