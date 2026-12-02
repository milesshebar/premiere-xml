# Importing into Premiere and proving it worked

How Premiere fails on an xmeml, what made it refuse one, how to check an XML before import, and how to import and read
it back by script (`prrun`, this repo's `bridge/bin/prrun`). Evidence words as in `structure.md`. Most of this was
settled on Premiere 26.5.2 in 2026.

## Contents

- How Premiere fails
- What made Premiere refuse an XML
- Before import: checks without an NLE
- Bisecting a refusal
- Importing by script (prrun)
- Reading it back
- The verification recipe
- After import
- Premiere's own XML export as a reference

## How Premiere fails

- **Two failure modes:** a "File Import Failure" dialog with an empty message, or **silent nothing** (`importFiles`
  returns true, no dialog, no sequence). "Not listed in the failure dialog" doesn't mean "imported": check the sequence
  exists (code review, 2026).
- Missing media (or media not on this Mac) raises the Link Media dialog; a test XML needs local media.
- Well-formed or even DTD-valid XML can still fail to import (Apple's FCP XML docs say so; no validator matches
  Premiere's behavior).
- Media problems don't fail the import: unsupported codecs show up per clip afterwards (`media.md`).

## What made Premiere refuse an XML

Every one of these was found on a real generated XML (Premiere 26.5.2, 2026, unless noted):

| Cause | Symptom | Fix |
|---|---|---|
| The same `<file id>` defined in full twice | "File Import Failure" listed exactly the variants that still had it (strong evidence; the de-duplicated variants still failed silently, so not the only cause) | one definition per id per document (`premiere_canon.py dedup`) |
| A `<file>` described from its first (muted) use: audio clipitems pointing at a video-only definition | refused; Premiere's crash report aborted in audio-fader setup | describe the real media (`audio.md`) |
| `pathurl` percent-encoding `& ( ) ' +` | the `%26` file goes to Link Media with `&` dropped from its name | Premiere's encoding (`structure.md`) |
| A raw `&` in a `<name>` (malformed XML) | silent nothing | write with an XML library; check well-formedness |
| No `<!DOCTYPE xmeml>`, unprettified | blank project panel (Premiere 2026) | the builder's header |
| Many top-level sequences in one file | imported blank (Premiere 2026; cause not isolated, `structure.md`) | one sequence per file |
| `<project><bin>` wrapper around generated sequences | clips silently dropped | sequences at top level |

With the first three fixed, the XML imported with no dialog and read back clip for clip (Premiere 26.5.2,
2026).

## Before import: checks without an NLE

- `scripts/xmeml_check.py X.xml`: missing media, clipitems out of their file's range, `<file id>`s defined twice. Run
  it on every XML (Premiere or Resolve). One-liner for the duplicate check:
  `python3 -c "import collections,xml.etree.ElementTree as E,sys; c=collections.Counter(f.get('id') for f in E.parse(sys.argv[1]).iter('file') if f.find('pathurl') is not None); print({k:v for k,v in c.items() if v>1} or 'ok')" X.xml`
- `scripts/xmeml_compare.py X.xml --ref A.xml --ref B.xml ...`: every element path, attribute and child order no genuine
  Premiere export has. Use your own Premiere exports as references, covering what your XML uses: mixed rate, links,
  audio cross-fades, nests, Time Remap, and a whole-project export.
- Things a reviewer checked that did NOT explain a refusal (reviewed, 2026): unique clipitem ids, ticks = in/out x
  ticks-per-frame, timecode strings matching frames, sequence child order, missing track `enabled`/`locked`, one-frame
  span differences (Premiere's own exports have them).
- `scripts/xmeml_frame_check.py` (picture vs a reference render) and `scripts/xmeml_mix_check.py` (summed audio) check
  content without an NLE.

## Bisecting a refusal

- `scripts/xmeml_bisect.py X.xml OUTDIR` writes variants that each drop one feature (links, filters, transitions,
  tracks); `scripts/premiere_canon.py` applies the Premiere-shape fixes one switch at a time.
- **A reduced baseline beats subtractive sweeps** (code review, 2026): get ONE clip importing (its file
  definition, sequence format, header), then add features back. Subtractive variants can strand `<file id/>`
  references whose definition was in a removed item (such a variant fails for that reason alone, so its failure
  means nothing): run `xmeml_check.py` on every variant. Removing one file at a time can't find a defect that repeats
  across several files.
- "File Import Failure" lists every file that failed in one import call, so importing N variants at once bisects with
  one click (observed with the bridge). But batch results are confounded (a batch can return true with zero sequences),
  and a large batch crashed Premiere: confirm each verdict with a one-file import that leaves a sequence behind.

## Importing by script (prrun)

This repo's `bridge/` (`bridge/README.md`: install, the CEP panel, `prrun launch/run/eval/doctor/quit`). Lessons:

- Import with `app.newProject(path)` then `app.project.importFiles([xml], true, app.project.rootItem, false)`.
  `app.openFCPXML(xml, proj)` returned false and created an empty folder: its second argument is a folder prefix and it
  imports into a temp project, which becomes active.
- **Imports into a project that isn't the active one land nowhere**: close temp projects (`closeDocument(0, 0)`) first.
- **Import one file per call.** Wait a few seconds after `importFiles` before looking the sequence up (8 s was used);
  find it by name. The import makes its own bins; re-bin with `createBin`/`moveBin` and delete the empty ones.
- **Import only paths that exist.** `importFiles` on a missing path opens a modal; `pb.importXml` and
  `import_readback.jsx` refuse a missing path or a folder before calling it.
- **Modal dialogs block the bridge** (`evalScript` never returns; prrun times out, and its message, like `prrun doctor`,
  says when Premiere took the script and hasn't returned, the dialog case). Premiere exposes no accessibility
  windows, synthetic clicks are dropped without Accessibility permission, and with the screen locked nothing can be
  seen. With the screen unlocked, `screencapture -x -o -l <window id>` captures a dialog (ids from
  `Quartz.CGWindowListCopyWindowInfo`, dialogs are layer 8): capture it and ask a human to click.
- **Never kill Premiere** (a SIGTERM made AdobeCrashReport relaunch it): `prrun quit`. Premiere's AppleScript dictionary
  can't run scripts.
- Captions from an SRT: `captions-srt.md`. Auto Tone Map by script: `motion-speed.md`.

## Reading it back

`jsx/lib.jsx` in the bridge (prepended to every prrun script) and the skill's `scripts/jsx/`:

- `pb.describe(seq)`: every clip's track, start/end, in/out (seconds), media path (`projectItem.getMediaPath()`), link
  partners, Volume level. `getLinkedItems()` returns null for an unlinked clip. `projectItem.isOffline()` finds
  offline media.
- Volume: `pb.volume` returns Premiere's internal value; dB = `20 * log10(value) + 15` (`audio.md`).
- Motion: `scripts/jsx/read_motion.jsx`; Position comes back as a 0-1 fraction of the sequence (`motion-speed.md`).
- Frames: `pb.frame(timecode, base)` = QE `exportFramePNG`, which takes a timecode and a path without extension and
  leaves the playhead alone.
  The timecode counts from the sequence's first frame, NOT the displayed start timecode: on a sequence starting
  00:59:58:00, frame 1000 is `"00:00:41:16"`; passing `"01:00:39:16"` silently exported the first frame every time.
  Exports are deterministic (repeat exports identical bit for bit), so a frame diff between two sequences is real
  (observed, Premiere 2026).
- **Menu commands** (no `app.findMenuCommandId` in 26.5): System Events can click Premiere's menu bar even though its
  panels expose no accessibility tree: `tell application "System Events" to tell process "Adobe Premiere Pro 2026"
  to click menu item "Flatten" of menu 1 of menu item "Multi-Camera" of menu "Clip" of menu bar 1` flattened
  a large selection of multicam items (select by script with `trackItem.setSelected(true, true)`; slow, about a
  minute).
  Read `{name, enabled}` of the menu's items first (observed, Premiere 2026).
- `app.project.save()` works but `prrun eval` reports "EvalScript error" for it; check the file's mtime.
- **`trackItem.remove()` silently does nothing on a LOCKED track**, so a "remove until the track is empty" loop never
  ends and hangs Premiere (bridge dead, ~100% CPU; recovered only by force-quit). Unlock with QE
  `getAudioTrackAt(i).setLock(false)` first and bound every loop (observed, Premiere 2026).
- **`app.openDocument(path, true, true, true, true)` does NOT suppress Link Media** for missing files; a human must
  click Offline All. Plan the click, or relink before reopening.
- **`projectItem.changeMediaPath()` drops the clip's Input LUT** (Modify > Interpret Footage). Read it first with
  `getInputLUTID()` and restore it: `fi = item.getFootageInterpretation(); fi.inputLUTID = id;
  item.setFootageInterpretation(fi)` (verified against a reference render: the mean pixel difference dropped to near
  zero).
- **`pb.frame` / QE `exportFramePNG` renders from attached proxies even when `app.getEnableProxies()` is 0** (observed
  on Premiere 26.5.2, 2026: frames had half the detail of full res and carried the proxies' baked-in LUT, so a
  "bit-identical" check can silently compare proxy renders). Check `item.hasProxy()`; `item.detachProxy()` works by
  script. For a full-res comparison, detach first or compare two imports that have no proxies.
- **`changeMediaPath()` onto a trimmed copy with a later start TC keeps the cut on the same source frames** (it aligns
  by timecode; verified on ALEXA clips, full-res frames bit-identical to the rebased XML). The item's proxy
  stays attached and no longer matches the media: detach it.
- **Verify an exported XML by importing it into a scratch project:** `app.newProject(path)` opens a second project
  (`app.projects`), `importFiles([xml], true, proj.rootItem, false)` into it, then read both sequences back and
  frame-diff with `pb.frame` (open the right sequence via `proj.openSequence`). Expect color differences on log
  media (a new project lacks the source project's color management); compare framing/timing, not grade.
- `scripts/jsx/import_readback.jsx` does import, Auto Tone Map, report removal, describe and frames in one run.

## The verification recipe

1. `xmeml_check.py` (and `xmeml_compare.py` for a new kind of XML).
2. `prrun` import into a scratch project, one file per call; confirm the sequence exists.
3. `pb.describe` against the XML: track, start, end, source in, media path, links, level, for every clipitem.
4. `pb.frame` at risky moments (big reframes, speed clips, rotation-flagged and HDR sources), SSIM and a side-by-side
   against a reference render.
5. For Resolve, the same with `scripts/resolve_interop_check.py` (`resolve.md`).

Without Premiere: `xmeml_frame_check.py`, `xmeml_mix_check.py`, and `scripts/prproj_seqlen.py` on a saved project.

## After import

- **Premiere writes an "FCP Translation Results" report** to `~/Documents` and into the project. Its Volume message is
  wrong (`audio.md`); remove the report item before handing a project over.
- Turn on Sequence Settings > Auto Tone Map Media for iPhone HDR sources (`motion-speed.md`).
- Things xmeml can't carry, to do by hand or by script: Audio Gain over +15 dB, Maintain Audio Pitch on sped sound,
  caption styling, Auto Tone Map, effects Premiere's export drops.
- What survived an import (measured, Premiere 2026): `<reel><name>` and `<logginginfo><description>` stamps. Whether they
  survive a Premiere re-export is untested.
- Premiere Productions (shared projects): Media Cache must be local to each workstation; clock drift between machines
  and storage makes every editor re-conform audio on every open (diagnosis only, Premiere 2026). Let Premiere create
  the `.prodset`; keep scratch and previews on a local disk and turn Project Locking on (claimed, Premiere 2026).
- **A one-sequence project for hand-off**: `seq.exportAsProject(path)` writes a new .prproj with only that sequence and
  its media (no media copied), keeping source settings such as the Input LUT. The new project's sequence keeps the
  source sequence's name, so to ship a stripped clone under the master's name, rename master to a temp name, rename
  the clone, export, rename both back. Verify by `app.openDocument(copy, true, true, true, true)` (opens as a second
  project; with every picture file online no Link Media dialog appeared), `pb.describe` + `pb.frame` on it, then
  `project.closeDocument(0, 0)` (observed, Premiere 2026: every item, every checked frame bit-identical).
- **exportAsMediaDirect renders to the end of the longest track, audio included**: audio that runs past the picture's
  end renders as extra frames of black. Trim to the picture end (observed, Premiere 2026).
- **Missing fonts substitute silently**: Premiere renders Essential Graphics text in a fallback face with no warning
  in a scripted export. Read the font names from the .prproj before rendering titles (`prproj.md`). Adobe Fonts are
  only served while Creative Cloud (Core Sync) runs: an account-active font is missing until
  `open -g -a "/Applications/Adobe Creative Cloud/Adobe Creative Cloud"` starts it; it then appears system-wide within
  seconds and an already-open Premiere renders with it without a restart (observed, Premiere 2026).
- Batch renders from an XML of many sequences: import it, multi-select the sequences, Export Media, and turn on "Use
  Sequence name as output name" (claimed, Premiere 2026).

## Premiere's own XML export as a reference

- The fastest way to learn a shape is to make Premiere write it: apply the change in a scratch project by script and
  `seq.exportAsFinalCutProXML(path)` (the Time Remap shape was found this way, `motion-speed.md`).
- Premiere's export is not always the best input to re-import: it floors Time Remap keyframes and lands sped clips a
  frame late (`motion-speed.md`), drops Warp Stabilizer and drop shadow, never writes levels above +12 dB, and after
  Consolidate & Transcode can write in/out relative to a trimmed instance (`media.md`).
- Exports can be very large (tens of MB for one project) and wrap everything in `<project>`/`<bin>`s (`structure.md`).
- Reading `.prproj` files directly: `prproj.md`.
