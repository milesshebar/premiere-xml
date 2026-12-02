# Premiere/xmeml lessons log

An index of what was learned (2025-2026) by topic, and what superseded what. The facts themselves, with their evidence
grades, are in the topic files (`structure.md`, `timecode.md`, `audio.md`, `motion-speed.md`, `media.md`,
`import-verify.md`, `resolve.md`, `prproj.md`, `capcut-to-xmeml.md`, `captions-srt.md`). Add new lessons to the topic
file, then one line here.

## Superseded claims (newest finding wins)

| Old claim | Held by | Replaced by | Where now |
|---|---|---|---|
| Don't ship camera A/V pairs; `<link>` makes it worse | earlier sync notes | Links in Premiere's markup with source-point pproTicks import linked and in sync (Premiere 26.5.2, 2026) | `audio.md` Links |
| pproTicksIn/Out = timeline start/end | the builder and earlier generators | = SOURCE in/out | `timecode.md` |
| Basic Motion `center` normalized to the sequence frame | earlier notes | normalized to the SOURCE display frame (measured, Premiere 26.5.2, 2026) | `motion-speed.md` |
| Resolve's Basic Motion import differs from Premiere's on big reframes | earlier notes | same in both once `center` is source-normalized and Resolve uses centerCrop | `resolve.md` |
| Rotation flags: "+90 for everything" | earlier notes | correction = minus the display-matrix rotation; project-state dependent; CapCut cuts need none | `motion-speed.md` |
| Clipitem `<duration>`/`<in>`/`<out>` in the clip's native frames | the builder, earlier | mixed-rate clipitems at the SEQUENCE rate, real time | `timecode.md` |
| `pathurl` = `quote(path, safe="/:@")` | earlier generators and this skill | encode only space, `%`, controls, non-ASCII | `structure.md` |
| Duplicate full `<file>` definitions are harmless | the builder, earlier | one definition per id per document | `structure.md` |
| Stills: no `<timecode>`, 300-frame `<duration>` | earlier generators and this skill | Premiere's shape: `<timecode>`, no `<duration>` (both import) | `structure.md` Stills |
| Clip gain caps at +12 dB in xmeml ("above +6 dB use Audio Gain") | earlier notes | Premiere's import caps at +15 dB; Resolve uncapped | `audio.md` |
| `<uuid>` dedupes re-imports | earlier notes | exports mostly omit it on nests; never a key | `structure.md` |
| Multiple sequences per file are fine | earlier notes (one counter-example) | mixed results; ship one per file | `structure.md` |
| `importSourceClips=False` never links in Resolve | earlier notes | links when `sourceClipsFolders` names the pool folder | `resolve.md` |
| Premiere's exports always have `<sequence>` at top level | an importer's note was the only source | whole-project exports wrap in `<project><children><bin>` (read on a real project export) | `structure.md` Reading |
| Running `currentExplodedTrackIndex` on Mono tracks is Premiere's shape | earlier generators | Premiere writes exploded index + `totalExplodedTrackCount`; the generator shapes import anyway | `audio.md` |

## Lessons by topic

- **Structure** (`structure.md`): one full `<file>` definition per id per document; definitions describe the real
  media, never the first (muted) use; Premiere's pathurl encoding (`%26` goes to Link Media) and raw `&` in names;
  ElementTree drops BOM/DOCTYPE and a DOCTYPE-less XML imports blank; ship one sequence per file (a file of many
  top-level sequences imported blank); bins are dropped, so loader reels are sequences; Premiere's child orders and
  export shapes (project/bin wrapper, sequence markers, BOM, generatoritem, `alphatype straight`, label colors, nests,
  dedupe by uuid or name+duration+rate); stills carry a `<timecode>` and no `<duration>`; regex readers must decode
  `&amp;`; post-processors open files with `newline=''` because Premiere writes a bare CR (`\r`) between the lines of a
  text graphic's `<name>`, and should be checked with a diff that ignores the edited fields.
- **Timing** (`timecode.md`): pproTicks are the SOURCE in/out (timeline values gave zebra audio); mixed-rate and
  audio-only clipitems at the sequence rate, floor-then-clamp cross-rate durations; `-1` sentinel; displayed TC adds the
  sequence `<timecode>`; PAL ticks; 23.976 real time = TC x 1.001 and transcript offsets keep a ~0.1% residual drift;
  BWF vs NDF drift 3.6 s/h; Sony M01.XML counts formatFps; rebasing onto trimmed files (a Premiere export of a 10% Time
  Remap clip re-imported several source frames late, while the same clip rebased onto a trimmed file, in/out and
  keyframes shifted by k/s with k a multiple of the speed's numerator, imported on the right frame).
- **Audio** (`audio.md`): Premiere-only routing attributes and native multi-channel shapes; Audio Levels and fade
  markup; the +15 dB import cap and the wrong "+6 dB" report; links in Premiere's markup with source-point ticks import
  linked (the old no-links rule is superseded); Sony MXF mic on ch3/4 while Resolve renders 1/2; phone audio up to
  ~140 ms off video; recorder sync rules; checkers must stop on decode errors; atempo stages.
- **Picture and speed** (`motion-speed.md`): Basic Motion/Opacity shapes; `center` normalized to the SOURCE frame; no
  Scale to Frame Size (confirmed lost on a real export); rotation flags are project-state dependent; Auto Tone Map for
  iPhone HDR; Time Remap shape and rounding fixes; QE `setSpeed` unreliable, swap a longer revision with
  `changeMediaPath` + `outPoint` + `end`; non-uniform scale = FCP7 Distort (`deformation`, `aspect`); text graphics =
  `GraphicAndType` with no pathurl and no font; the XML export drops Warp Stabilizer and drop shadow.
- **Media** (`media.md`): the codec gate (AV1 via yt-dlp, MPEG-4 Part 2, VP9/Opus, 10-bit, GIF) and the
  rewrap/transcode/replace policy (`ppro_gate.py`); Premiere ignores `clap` boxes; Canon proxies are LOG; tmcd survives
  a remux only with `-timecode`; duplicate basenames, lowercase extensions; Consolidate & Transcode trimmed-instance trap
  and video-only definitions for trimmed media; open-GOP seeks drop leading frames; `-fps_mode passthrough` and
  seek-by-pts; ALEXA MXF `gbr` tags break swscale; MXF input seek lands a frame late (false OFFSET +1); Mainconcept AAC
  priming 1024 untrimmed; ffmpeg can't trim ARRI MXF without losing ARRI's metadata (its MXF muxer refuses the data
  track), ARRI Reference Tool CMD `copy --start --duration` keeps it; `xmeml_frame_check.py` handles embedded graphics,
  MXF colorspace and file-edge index.
- **Importing and verifying** (`import-verify.md`): Premiere's two failure modes; `xmeml_compare`/`bisect`; the `prrun`
  import recipe and dialog limits; `pb.frame` timecode is sequence-relative and renders from attached proxies even with
  proxies off; System Events menu clicks drive Clip > Multi-Camera > Flatten; `remove()` is a no-op on locked tracks and
  hangs loops; `openDocument` doesn't bypass Link Media; `changeMediaPath` drops the Input LUT (restore via
  `setFootageInterpretation`) and, onto a trimmed copy, is TC-aligned but leaves the old proxy attached
  (`detachProxy()`); the scratch-project XML round trip; the exportAsProject hand-off recipe; exportAsMediaDirect
  renders to the audio end; missing fonts substitute silently and Adobe Fonts need Core Sync running.
- **Resolve** (`resolve.md`): a twin for NTSC media on non-NTSC sequences (mixed-rate in points read as nominal TC);
  real file timecode; digits in still names; per-frame keyframes from xmeml; Pan/Tilt mapping under scaleToFit and
  centerCrop; `sourceClipsFolders`; `AppendToTimeline` exclusive end, exact-case `ImportMedia`; API quirks; Premiere
  OTIO doesn't import into Resolve 20.3.1; review timelines can be built straight in Resolve.
- **Projects** (`prproj.md`): gzip OS byte; proxy node schema; Premiere transcripts; reading Motion keyframes;
  multicam (`IsMulticam`, `SelectedTrackIndex`; FCP XML export skips multicam; odd-sized multicam containers shift the
  flattened picture ~1 px); fonts in the Source Text blob.
- **CapCut** (`capcut-to-xmeml.md`): draft rules (two saves, repoint, ceil in points, fit scale).

## Still open (unverified)

- Multi-channel (8-mono MXF) audio written by the builder; never import-tested (`audio.md`).
- Whether sequence-level markers, bins and `<enabled>FALSE</enabled>` import (`structure.md`).
- Maintain Audio Pitch on sped sound after import; reverse/variable speed (`motion-speed.md`).
- Why a file of many top-level sequences imported blank (`structure.md`).
- CapCut flips, opacity, crops, keyframes, loudness normalization, speed ramps (`capcut-to-xmeml.md`).
- An unexplained offset of several frames on an XAVC-S MP4 against its sequence (probably timecode or an edit list;
  observed, Premiere 2026).
- FCPXML 1.8 exports into Resolve (`resolve.md`).
