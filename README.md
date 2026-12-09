# premiere-xml

How Adobe Premiere Pro's FCP7 XML importer really behaves, written down, with the tools to build, check and verify
timelines it will accept.

Premiere imports FCP7 `xmeml` reliably, but its importer is undocumented and fails in two unhelpful ways: an empty
"File Import Failure" dialog, or a sequence that imports silently wrong (clips offline, audio out of sync, reframes in
the wrong place, gain clipped). This repo is what was learned by generating XML and watching Premiere import it,
in three parts:

1. **An evidence-graded catalog** (`references/`, eleven topic files). Each rule says how it was established, and on
   which version: *measured* (imported and read back in Premiere), *observed*, *claimed* (reported but not reproduced)
   or *unverified*. `references/premiere-quirks.md` is the lessons log, including a table of claims that turned out to
   be wrong and what replaced them. Topics: element structure and child orders, `<file>` definitions, `pathurl`
   encoding, NTSC and mixed-rate timing, `pproTicks`, audio shapes, links, levels and the +15 dB import cap, Basic
   Motion and Time Remap, codec-gating media, `.prproj` internals, captions, CapCut drafts as a source, and DaVinci
   Resolve's different reading of the same XML.
2. **Python tools** (`scripts/`, standard library only, plus `ffmpeg`/`ffprobe`): a sequence builder, a codec gate, a
   stringout builder, SRT to markers or captions, post-processors (links, speed, gain, a Resolve twin, re-pathing) and
   checkers (structure, comparison against real Premiere exports, bisecting a refused XML, a simulated audio mix, a
   frame-by-frame comparison against a reference render), and `sync_stack.py`, which stacks synced angles and recorders
   from an offset table into sequences (its Premiere import is not yet verified; audio sync proposes and a person
   confirms).
   `scripts/audio_sync.py` proposes where takes sit on external recordings by audio cross-correlation (no numpy; it says
   `unsure` or `none` rather than guess, and a person confirms; thresholds set from a private validation set of real
   recordings, 2026).
   `hand_sync.py` reads an editor's hand syncs out of a `.prproj` or xmeml export into a shared offset table.
3. **An optional bridge** (`bridge/`): `prrun` runs ExtendScript in a running Premiere through a file inbox, with no
   network listener, so a script can import an XML and read every clip back. See `bridge/README.md`.

`scripts/xmeml_sync_check.py` measures whether recorder audio stacked under picture in an existing XML actually lines up
(lag per window across the overlap; it says `unmeasurable` rather than pass when it cannot tell; a person confirms).

It is also packaged as a [Claude Code](https://docs.anthropic.com/en/docs/claude-code) skill: `SKILL.md` is the
agent-facing entry point and routes to the reference files.

Not affiliated with, endorsed by or sponsored by Adobe. Adobe and Premiere Pro are trademarks of Adobe; DaVinci Resolve
is a trademark of Blackmagic Design; CapCut is a trademark of its owner. Everything here was learned from Premiere's
own exports and from importing generated files.

## Install

Requirements: Python 3.9+ (tested on 3.14), `ffmpeg` and `ffprobe` on `PATH` for anything that reads media. The
bridge needs macOS and Premiere Pro 2022 or later (tested on 26.x and 27.0).

As a Claude Code skill (the skill's paths assume this location):

```bash
git clone https://github.com/milesshebar/premiere-xml.git ~/.claude/skills/premiere-xml
```

As plain tools, clone anywhere and run the scripts with `python3`; there is nothing to install:

```bash
git clone https://github.com/milesshebar/premiere-xml.git
cd premiere-xml
python3 scripts/xmeml_check.py --help
```

## Use

Put a transcript on a clip as markers:

```bash
python3 scripts/srt_to_premiere.py /path/to/interview.mp4 /path/to/interview.srt \
  --out /path/to/interview.xml --mode markers
python3 scripts/xmeml_check.py /path/to/interview.xml
```

Build a sequence in Python:

```python
import sys
sys.path.insert(0, "/path/to/premiere-xml/scripts")
from fcp7_builder import FCP7Sequence
from media_probe import probe

seq = FCP7Sequence(name="Selects", timebase=24, ntsc=True, width=1920, height=1080)
clip = seq.add_clip(probe("/path/to/clip.mov"), start_frame=0, source_in_frame=48, duration_frames=120)
clip.add_marker(frame=24, name="good take")
seq.write("/path/to/selects.xml")
```

Then `python3 scripts/xmeml_check.py /path/to/selects.xml` and Premiere > File > Import.

A stringout of a whole media folder, gated first:

```bash
python3 scripts/probe_tree.py /path/to/media
python3 scripts/ppro_gate.py /path/to/media          # scan; --fix repairs flagged files (originals kept in z_source/)
python3 scripts/build_stringout.py /path/to/media --out /path/to/stringout.xml
```

Files directly under the media folder form the stringout's first group; each subfolder is a group after that.

The codec gate is a conservative policy, not a compatibility detector: it passes only a short allowlist and flags
everything else, so it can flag files a given Premiere version would accept. H.264 (8-bit), HEVC, ProRes and MJPEG video
with AAC, MP3 or PCM audio imported cleanly (observed, Premiere 25.x, 2026); the gate also passes DNxHD, DV and PNG,
which are on its list without a recorded import here. `references/media.md` grades each codec claim.

Every CLI answers `--help`. `SKILL.md` lists them all with one line each, the load-bearing rules, and a table from
symptom ("Clip goes to Link Media though the file exists") to cause. Scripts don't write over the files they read:
post-processors write a new file, and every script refuses an output path that is (or links to) one of its inputs. The
one deliberate exception is `xmeml_repath.py --text FILE --do`, which rewrites that sidecar file in place after copying
it to `FILE.pre-repath` (or `FILE.pre-repath-2`, `-3`, ... when earlier backups exist; an existing backup is never
overwritten). Without `--do` it only counts.

### Verifying in Premiere

No validator matches Premiere, so the last step is always an import. With the bridge installed and a scratch project
open in Premiere:

```bash
bridge/bin/prrun launch
{ printf 'var XML = "%s";\nvar SEQNAME = "Selects";\n' /path/to/selects.xml; cat scripts/jsx/import_readback.jsx; } \
  > /tmp/ir.jsx && bridge/bin/prrun run /tmp/ir.jsx
```

prints every imported clip's track, timing, source in point, media path, links and level, to compare with the XML.
`references/import-verify.md` has the full recipe and what to do when Premiere refuses a file.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

Offline smoke tests: every CLI's `--help`, the builder's `pathurl` encoding and tick math, a built sequence's shape,
the checkers and post-processors on generated XML, `media_probe` and `srt_to_premiere` on a clip generated by `ffmpeg`
(skipped without it), and the bridge's inbox protocol against the real panel code running under Node with a fake
Premiere (skipped without `node`), plus regression tests for the codec gate never losing an original, rate
classification, drop-frame timecode, mixed-rate lengths, audio-only markers, path rewriting and URL forms, zero gain and
invalid speeds, outputs that alias inputs, temp-file hygiene, and the bridge's directory checks. Nothing touches
Premiere, Resolve or the network. `evals/` holds three scenarios for judging the skill by hand; there is no runner.

## Limits

- The catalog is what was observed on Premiere 26.x and Resolve 20-21 in 2025-2026. Adobe changes the importer without
  notice; that is why each claim names the version it was seen on.
- FCP7 xmeml only. Not FCPXML 1.8+, not Resolve `.drt`, not writing `.prproj` files (reading some of them is covered).
- `resolve_interop_check.py` needs DaVinci Resolve running with scripting enabled and empties the scratch project it
  is given.
- The bridge is macOS-only and needs CEP's unsigned-extension debug mode, which for your user account applies to every
  unsigned CEP extension, not only this one; read its trust model before installing it.

## License

MIT, see `LICENSE`. Written by Miles Shebar.
