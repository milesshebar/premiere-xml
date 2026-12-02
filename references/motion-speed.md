# Picture: Basic Motion, rotation, opacity, look, and speed (Time Remap)

How reframes, rotation, opacity and constant speed are written in xmeml so Premiere (and Resolve) import them, plus the
picture settings xmeml can't carry. Evidence words as in `structure.md`.

## Contents

- Basic Motion markup
- `center`: normalized to the SOURCE frame
- `scale`: percent of native pixels; no Scale to Frame Size
- Rotation and rotation flags
- Opacity, crop and other effects
- Look: HDR tone mapping
- Reading Motion back
- Time Remap (constant speed)

## Basic Motion markup

Premiere writes the full parameter set with `authoringApp="PremierePro"`; mirror it (Premiere export, 2026):

```xml
<filter><effect>
  <name>Basic Motion</name><effectid>basic</effectid><effectcategory>motion</effectcategory>
  <effecttype>motion</effecttype><mediatype>video</mediatype><pproBypass>false</pproBypass>
  <parameter authoringApp="PremierePro"><parameterid>scale</parameterid><name>Scale</name>
    <valuemin>0</valuemin><valuemax>1000</valuemax><value>149.4047</value></parameter>
  <parameter authoringApp="PremierePro"><parameterid>rotation</parameterid><name>Rotation</name>
    <valuemin>-8640</valuemin><valuemax>8640</valuemax><value>0</value></parameter>
  <parameter authoringApp="PremierePro"><parameterid>center</parameterid><name>Center</name>
    <value><horiz>0.049098</horiz><vert>0.225910</vert></value></parameter>
  <parameter authoringApp="PremierePro"><parameterid>centerOffset</parameterid><name>Anchor Point</name>
    <value><horiz>0</horiz><vert>0</vert></value></parameter>
  <parameter authoringApp="PremierePro"><parameterid>antiflicker</parameterid><name>Anti-flicker Filter</name>
    <valuemin>0.0</valuemin><valuemax>1.0</valuemax><value>0</value></parameter>
  <!-- leftcrop/topcrop/rightcrop/bottomcrop: Left/Top/Right/Bottom, valuemin 0.0, valuemax 100.0, value 0 -->
</effect></filter>
```

Insert it right after `<file>` (before links). Keyframes (`<keyframe><when/><value/></keyframe>` after `<value>`) take
`when` in SOURCE frames.

## `center`: normalized to the SOURCE frame

**Premiere Position (px) = sequence centre + center x source px, per axis**, where source px is the source's
unscaled DISPLAY size (after a +-90 rotation flag). `centerOffset` (Anchor Point) uses the same units; keep it 0,0.

- Measured on Premiere 26.5.2, 2026: Position offset / center = 1.00 (1920x1080 source in 1920x1080), 1.78
  (1080x1920), 1.19 and 0.375 (720x1280: vertical, horizontal). Premiere's own export agrees: a 2048x1536 clip's center
  is exactly (-281, -11) px at source scale. Confirmed by a code review (image registration of misplaced clips:
  their errors predicted to the pixel) and an outside parser
  (https://gist.github.com/backhausmartin/b35fdfa926a717edc823df72c702b069).
- The offset is not multiplied by Scale or rotated by Rotation: it places the anchor in sequence space (an
  inference, consistent with every measurement).
- To place a clip at a desired sequence position P: `horiz = (P.x - seq_w/2) / src_w`, `vert = (P.y - seq_h/2) / src_h`.
- **Superseded (2026):** an earlier note (and a builder that followed it) normalized `center` to the SEQUENCE frame,
  read off an export where source size happened to equal sequence size (vert 0.203704 x 2160 = 440 px). It is wrong
  for any source whose size differs, and composites placed with it come in wrong.
- Nested-sequence clipitems are an exception: Premiere writes -0.5,-0.5 there.

## `scale`: percent of native pixels; no Scale to Frame Size

- `scale` is % of the source's native pixel size (a 960-wide file at 400 fills a 3840 sequence).
- **Scale to Frame Size / Set to Frame Size / Default Media Scaling are not in xmeml, and Premiere did not apply any of
  them on import** (Premiere 26.5.2, 2026): every clip whose display size differs from the sequence needs an explicit
  scale. Fit: `100 * min(seq_w / dw, seq_h / dh)`, fill: `max(...)`, with `dw, dh` the display size.
- Confirmed on a real Premiere 26.5 export (2026): clips with `ScaleToFramePolicy` 1 in the .prproj export their Motion
  scale only, and re-import at that % of native (clips smaller than the sequence came back undersized). Bake
  `scale x fit` into the XML (a clip with no Basic Motion filter gets one), using the display width (NTSC-601 PAR 10/11
  for DV); framing then matched within resampling noise.
- Resolve needs `timelineInputResMismatchBehavior = centerCrop` to treat scale as % of native like Premiere
  (`resolve.md`).

## Rotation and rotation flags

Keep three things apart (code review, 2026): the XML file dimensions describe the coded raster (not swapped for a
flag; `structure.md`); fit math uses the display size (swapped for +-90); Motion Rotation is whatever extra rotation the
edit wants.

- **When Premiere honors a file's display-matrix flag, write the edit's rotation as is**: CapCut and Premiere 26.5.2
  both applied +-90 flags on iPhone clips (both show a -90-flagged 1920x1080 clip as 1080x1920; 2026).
- **But flags on xmeml import were project-state dependent** (measured on Premiere 26.5.2, 2026, no-filter test of
  Sony vertical-rig clips): flag -90 MP4s and unflagged MXFs arrived tipped CCW, most flag +90 MP4s tipped CW, a few
  flag +90 MP4s arrived correct, likely because they were already master clips where Premiere had read the flag.
  `ffmpeg -noautorotate` confirms the coded pixels follow the flag (correction = minus the ffprobe display-matrix
  rotation). **Superseded:** an earlier "+90 for everything" note was wrong.
- If Premiere ignores a flag, Motion Rotation = edit rotation - flag rotation; if it honors it, = edit rotation. A
  universal `rotation -= flag` is unsafe. **The deterministic fix is to bake the rotation into a transcode** (ffmpeg's
  default autorotate) and drop the flag; deleting the flag without rotating pixels is not equivalent.
- Unflagged vertical-rig footage (camera on its side) needs an explicit Rotation; Resolve's sign is the opposite of
  Premiere's (Premiere -90 = Resolve +90; `resolve.md`).
- Check orientation on rendered frames before handing anything over.

## Opacity, crop and other effects

- **Opacity**: `<filter>` effect `Opacity` / effectid `opacity`, category and type `motion`, parameter `opacity`
  0-100. Keyframes are `<keyframe><when/><value/></keyframe>` after `<value>`, and `when` is in SOURCE frames (a
  Premiere audio-level keyframe reads `when` 31813 on a clip with `in` 31xxx), so start stills at `in` 0 when you
  keyframe them (Premiere export, 2026; import not verified).
- Crop: the Basic Motion crop parameters (0-100), or Premiere's separate Crop effect (seen in exports with Basic
  Motion, Opacity and Lumetri). Not import-tested.
- **Non-uniform scale exports as FCP7 Distort**: a Premiere clip with Uniform Scale off (Scale Width) exports a
  separate `<effect>` named `Distort`, effectid `deformation`, category/type `motion`, with parameter `aspect` (the
  width stretch, e.g. `10` for +10%) and corner parameters `ulcorner`/`urcorner`/`lrcorner`/`llcorner`. It is native
  motion, not a plugin: list it as a resize (observed in an export, Premiere 2026; import not tested).
- **Essential Graphics text** exports as a clipitem whose `<file>` has `<mediaSource>GraphicAndType</mediaSource>` and
  no `pathurl`, with a filter effectid `GraphicAndType` whose `<name>` is the text itself (lines joined by CR) and,
  when the graphic has its own transform, a `GraphicGroup` filter named `Vector Motion`. No font, size or style
  travels: titles have to be delivered as rendered elements (observed, Premiere 2026).
- Basic Motion has no flip; a CapCut/other-NLE flip needs a separate effect (untested).
- **Premiere's FCP XML export drops Warp Stabilizer and drop shadow** (observed, Premiere 2026): an export is not a
  complete record of effects.
- Per-frame keyframes carry eased/bezier moves: one Basic Motion keyframe per frame (`when` = `in` + k, written only
  when the value changes) reproduced Premiere's eased moves in Resolve 21 (31-43 dB PSNR over 24 frames, measured,
  2026). xmeml is the way to get keyframes into Resolve; its API can't write them.

## Look: HDR tone mapping

- **iPhone HDR (HLG / Dolby Vision, bt2020 10-bit) needs the sequence's Auto Tone Map Media.** Without it Premiere shows
  blown highlights and a different look (CapCut tone-maps them). Turning it on took the HDR shots from SSIM 0.68-0.78 to
  0.87-0.93 against the CapCut export (Premiere 26.5.2, 2026). xmeml can't set it; in ExtendScript:
  `st = seq.getSettings(); st.autoToneMapEnabled = true; seq.setSettings(st)`. Find such sources with ffprobe
  `color_transfer` (arib-std-b67 = HLG, smpte2084 = PQ).
- When frames look geometrically right but differ in brightness, suspect tone mapping, not Motion (code review).

## Reading Motion back

- In Premiere, `scripts/jsx/read_motion.jsx` dumps every clip's Motion component; Position comes back as a 0-1 fraction
  of the sequence frame, not pixels. Calibrate against an exported frame before trusting units.
- Without Premiere, `scripts/xmeml_frame_check.py` redraws each clip from the XML with these rules and correlates it
  with a reference render.
- Reading Motion out of a `.prproj`: `prproj.md`.

## Time Remap (constant speed)

Constant speed travels in xmeml as a Time Remap filter, and Premiere 26.5.2 and Resolve 21 both read it (measured
2026: speeds from 0.68x to 2x read back exact in Premiere; all within a frame of the reference in Resolve).
`scripts/xmeml_speed.py` writes it.

Shape, from Premiere's own export (apply the speed in a scratch project with QE `trackItem.setSpeed(s, "", false,
maintainPitch, false)`, which keeps the clip's place and length, then `seq.exportAsFinalCutProXML`), also for a 23.976
clip on a 30p sequence:

- the clipitem keeps the sequence `<rate>`; `start`/`end` and `pproTicksIn` are unchanged (real source time);
- `in`/`out`/`duration` become speed-adjusted sequence frames: `duration = floor(D / s)`, `out = in + length`;
- `pproTicksOut = pproTicksIn + length * s` (frames of ticks);
- after any other filters, before the links: `<filter><effect><name>Time Remap</name><effectid>timeremap</effectid>
  <effectcategory>motion</effectcategory><effecttype>motion</effecttype><mediatype>video|audio</mediatype>` with
  parameters `variablespeed` 0 (valuemin 0, valuemax 1), `speed` = percent (valuemin -100000, valuemax 100000),
  `reverse` FALSE, `frameblending` FALSE, and `graphdict` (valuemin 0, valuemax = last keyframe value, value 0,
  interpolation `FCPCurve`) with `speedvirtualkf` keyframes `(0, 0) speedkfstart`, `(in, in*s) speedkfin`,
  `(out, out*s) speedkfout`, `(duration, duration*s) speedkfend` (when `in` is 0 the first is `(0,0) speedkfin` and
  there is no separate in keyframe);
- linked sound gets the identical filter with `mediatype` audio.

Rules beyond Premiere's own export:

- **Write the keyframe values unrounded.** Premiere's import takes the speed from the out keyframe (value / when), not
  from `speed`. Its own export floors the values, so its own XML re-imports 0.91x as 0.90x and 0.68x as 0.6797x.
  Written as decimals (`70.98`), every speed reads back exact.
- **Pick `in` so that `ceil(in * s)` is the wanted source frame.** Premiere's import shows video from source frame
  `ceil(in * s)` (sound follows `pproTicksIn`). Premiere's own export writes `in = ceil(I / s)`, which lands one frame
  late. At 2x an odd source frame has no exact `in` (1/30 s late, under one 23.976 frame).
- **Maintain Audio Pitch is not in the markup.** What a sped sound clip imports with is unchecked: look at
  Speed/Duration > Maintain Audio Pitch after import.
- Not handled (refused by `xmeml_speed.py`): reverse and freeze (speed <= 0), clips starting under a transition
  (`<start>-1`), NTSC sequences (verified on 30p only; other non-NTSC rates need `--untested-rate`), variable speed
  (`variablespeed` 1, ramps).
- Match each speed row to exactly one video clipitem by parsed track + decoded media path + start frame, and find its
  sound through `<link>`, never by basename or regex (code review, 2026).
- When a builder cut a clip short to fit its file at 100%, restore its intended length once sped, and grow the
  sequence `<duration>` if that tail becomes the end (code review, 2026).
- **Resolve reads Time Remap clips in real time** (all within a frame of the reference); its API's
  `GetSourceStartTime` on those clips is 0.1% off while the render is right.
- Reading speed from any xmeml: the Time Remap filter's `speed` parameter (percent) and `reverse` (an importer's
  rule, checked against a Premiere export with one Time Remap clip).

### Swapping in a longer revision of a sped clip by script (Premiere 2026)

- **QE `setSpeed` is unreliable:** on a freshly overwritten clip `setSpeed(2.5, "", false, false, false)` gave
  245.5%, a second call 249.9%, `setSpeed(250, ...)` 11,592%, and `setSpeed(2.5, "00:00:00:00", ...)` exactly 250%
  but cut the clip to 8 frames. The second argument behaves like a duration, so read `getSpeed()` back every time.
- **What worked:** `projectItem.changeMediaPath(newFile, true)` on the clip's existing item. The track item keeps its
  in point, speed and frame sampling exactly. Then lengthen with the writable `trackItem.outPoint` (clip time, i.e.
  source seconds / speed) followed by `trackItem.end` (setting `end` alone doesn't move the out point). Rename both
  `projectItem.name` and `trackItem.name`, because the old name stays on the timeline. Every sequence using that item
  switches files, so check `projectItem` users first.
- A clip that Premiere shows with Set to Frame Size gets an explicit Motion scale (its fit percentage) from QE
  `setScaleToFrameSize(1)`; it renders the same.

