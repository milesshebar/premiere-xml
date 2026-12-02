# Source media: probe, codec gate, repair, packages

An xmeml links media by path. Premiere imports the sequence fine and then shows a clip "unsupported format" or
offline when the file is the problem; the XML never fails, the media does. Check the media BEFORE generating the XML.
Evidence words as in `structure.md`.

## Contents

- Probe everything
- The codec gate
- Repair policy
- Other media traps
- Names and paths
- Trimmed and consolidated packages
- Checking renders frame by frame

## Probe everything

`scripts/media_probe.py` (one file) or `scripts/probe_tree.py` (a tree, parallel, into `.probe_cache.json`): duration,
rate as `(timebase, ntsc)`, coded size, rotation flag, sample rate, channels, embedded start timecode. The `<file>`
definition is built from this, never from the edit that uses the file (`structure.md`).

## The codec gate

The gate is a **conservative policy, not a compatibility detector**: it passes only a short allowlist (below) and flags
everything else, so it will flag some files a given Premiere version imports fine. It was learned on a large stringout
of mixed downloaded and archive media (observed on Premiere 25.x, macOS, 2026). That stringout is the evidence
for which kinds of file failed or misbehaved; the per-codec reasons below are as recorded then, not re-tested on 26.x
or Windows, unless a bullet says otherwise. `scripts/ppro_gate.py` implements it (scan -> `--fix` -> scan again until
zero):

- **AV1 in .mp4 is the big trap.** yt-dlp's `ext=mp4` format filter grabs YouTube's AV1 (`av01`) streams: a share of
  pulls came down AV1 (observed, 2026). Premiere 25.x didn't reliably decode AV1 (observed): ffprobe
  `codec_name=av1` -> transcode.
  Prevention: prefer `[vcodec^=avc1]` in yt-dlp format strings; accept AV1 only when nothing else exists.
- **MPEG-4 Part 2 (`mpeg4`, XviD era)**, common in archive.org mirrors: imported flakily (green frames, audio
  drift; observed, Premiere 25.x).
- **WebM/VP9/VP8, Opus and Vorbis**: not supported by that Premiere; Opus inside mp4 also failed (observed,
  Premiere 25.x, 2026; support differs by version and platform).
- **10-bit H.264** (`yuv420p10le` etc.): Premiere handled it badly (observed, 25.x); that neither NLE decodes it on a
  hardware fast path is claimed, not measured.
- **GIF / AVIF / WebP**: single-frame GIFs import as stills, but handling varies by version; convert stills to PNG,
  animated GIF to mp4. Animated WebP is not decodable (claimed, not re-tested).
- Allowlist, no touch needed: h264 (8-bit), hevc, prores, mjpeg video and aac, mp3, pcm audio imported cleanly in that
  stringout (observed); dnxhd/dnxhr, dv, alac and flac are on another tool's safe list (claimed). `ppro_gate.py` passes
  h264, hevc, prores, mjpeg, png, dv, dnxhd and aac, mp3, 16/24-bit pcm.
- Canon Cinema RAW Light (`.crm`): ffmpeg can't decode the video; go through Resolve (observed, 2026).

## Repair policy

- **Rewrap vs transcode:** rewrap (`-c copy` into .mov/.mp4) ONLY when the inner codecs are already safe and just the
  container is wrong (mkv holding h264/aac). Otherwise transcode: `libx264 -preset fast -crf 18 -pix_fmt yuv420p -c:a
  aac -b:a 192k -movflags +faststart`. Force `yuv420p`, or 10-bit sources produce 10-bit H.264 again.
- **Transcode to the ORIGINAL filename/path** so existing XML pathurls stay valid, and tuck the untouched originals into
  `z_source/<same subfolders>` beside the delivery. Extension swaps (gif -> png) DO need those clipitems regenerated.
- Keep timecode through any transcode or remux: ffmpeg `-timecode HH:MM:SS:FF` on the mov/mp4 muxer writes a stream tag
  and a tmcd track; a `-c copy` remux with default stream selection silently drops tmcd, so pass `-timecode` there
  too; pass drop-frame `;` timecodes through verbatim; never invent a zero TC. Matching TC is what makes relink and
  multicam sync work (observed on proxies, 2026; tmcd checked with ffprobe).
- When a color/rotation-flagged or HDR file must keep its look and timing exactly, copy it whole instead of
  transcoding (observed, 2026).

## Other media traps

- **Premiere ignores the clean-aperture (`clap`) box.** Proxies encoded at a fixed 1920x1080 with the picture padded
  inside and a `clap` box marking it look right in QuickTime/Finder and pillarboxed in Premiere (observed, Premiere
  2026). Encode proxies at a ratio of the source size instead (square pixels, no `clap`).
- Premiere's own proxies can be LOG: Canon CRM `_Proxy.mov` files don't bake the source-settings transform; use them
  for framing only, never as a color reference (observed, Premiere 2026).
- Rotation flags and display size: `motion-speed.md`. Visible vs padded raster (1080 vs 1088), container crops:
  `structure.md`.
- iPhone HLG / Dolby Vision needs Auto Tone Map in Premiere (`motion-speed.md`).
- VFR phone media: conform by time (`timecode.md`); its audio can sit up to ~140 ms off its video (`audio.md`).

## Names and paths

- Paths with `& ( ) ' +` need Premiere's pathurl encoding (`structure.md`). After any folder rename or restructure,
  re-check that every pathurl resolves (`scripts/xmeml_repath.py` rewrites prefixes and lists the missing; a
  leftover folder level in a path is easy to miss by eye).
- **Basenames repeat across cards and days** (cameras restart their numbering, so two can both write
  `..._A0001.MXF`): key media by full path, and by path + source timecode when only a name is known. Premiere stores
  some extensions lowercase (`.mxf` for `.MXF`), so compare case-insensitively (observed, Premiere 2026).
- Name stills without digits when Resolve may read the XML (`resolve.md`).
- Missing media in an XML raises Premiere's Link Media dialog. Writing an offline placeholder at the original path and
  name lets Premiere relink by name later (claimed, Premiere 2026). `mdls -raw -name
  kMDItemDurationSeconds` gives an online-only (cloud-synced) file's duration without downloading it (claimed).

## Trimmed and consolidated packages

Delivering only the used ranges (a package for another artist, an editor's self-contained package):

- Cut each source to its used ranges plus handles (48 frames, or 2 s), name segments in SOURCE order (and say so: a
  human grabs `_S01` and thinks the timeline starts there), stamp each with timecode = source TC + its start, and
  rebase the XML (`timecode.md`, "Moving a clip's source"). Each segment is its own `<file>` id and masterclipid.
- Keep the delivered `<file>` definitions honest about streams: video-only copies get video-only definitions, or
  Premiere refuses the relink. Re-inject any master `<file>` definitions the rewrite orphaned (nested sequences still
  reference them) (observed, Premiere 2026).
- **A Premiere project that went through Consolidate & Transcode can export in/out relative to a trimmed instance's
  hidden zero**, not the media: the fingerprint is several `<file id>`s for one path and `in` around the handle width.
  Never trust literal in/outs there; solve the true ranges from the merged-clip audio instead.
- **Seeking ffmpeg straight to frame k of an open-GOP source** (HEVC CRA, long-GOP H.264) dropped the leading frames,
  so trims began a few frames late. Seek earlier than the source's longest GOP (measure it; long-GOP camera files can
  exceed 10 s), cut in the filter, assert the packet count (observed, 2026). Only trim a source when the trims come out
  well under its size (ProRes HQ trims vs a long-GOP source); copy the rest whole.
- Online relink matches by filename (Premiere ignored the extension when relinking proxies to masters; claimed,
  Premiere 2026), so keep original stems on proxies and transcodes, with their timecode.
- A Premiere project stores relative paths too, so a project handed over inside a package relinks on another machine
  as long as the folder structure is kept (observed, Premiere 2026).

## Checking renders frame by frame

- `ffmpeg -ss t` returns the first frame with pts >= t: seek to t - 1/4 frame, or an apparent one-frame lag appears
  (observed, 2026).
- ffmpeg's default CFR output duplicates frames in rawvideo checks: use `-fps_mode passthrough` (observed, 2026).
- Every frame comparison needs a control that must score clearly lower (frame j vs j+1, or +36 frames): on a static
  shot a check without one proves nothing. For sound, skip the first 100 ms after a seek; a pass was a residual under
  2% at lag 0 that grows at least 5x at +-1 ms (observed, 2026).
- ffmpeg's `ssim` filter pairs a seeked input's last frame against advancing frames (fake last-frame drops): use
  `ssim=shortest=1` (observed, 2026).
- Expect 1-2 frame offsets mid-shot when comparing a 30p render of 23.976 material with another NLE's render: frame
  repeat cadences differ; cuts should still land exactly (observed, 2026).
- **ALEXA 35 ProRes MXF is tagged colorspace `gbr` with reserved primaries**; swscale refuses any scale/overlay
  ("Unsupported input ... csp:gbr"), and a raw-frame check silently gets no frames. Reset the tags first:
  `setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709` (`xmeml_frame_check.py` does; observed, 2026).
- **Input `-ss` into an ALEXA MXF sometimes lands one frame late**: `xmeml_frame_check.py` reported some ALEXA
  clips as OFFSET +1 while decoding the XML's source frame by index (`-vf select=eq(n\,N)`, no seek) matched
  Premiere's render best at offset 0 on every one re-checked (corr 0.97-0.99 vs 0.89-0.92 at +-1). Re-check any
  +1 OFFSET on MXF by index before believing it (observed, Premiere 2026).
- `xmeml_frame_check.py` limits seen on a real export: clipitems with a `-1` start/end (edges inside a
  transition) get a wrong midpoint and read MISMATCH; Basic Motion crop, V8-over-V7 alpha and VFR phone clips aren't
  modeled; embedded Graphic text is skipped and counted (2026).
- **Premiere's H.264 exports (Mainconcept AAC) carry 1024 samples of encoder priming with an audio edit list of media
  time 0**, so ffmpeg decodes the sound ~0.53 frame late at 24 fps (a 2-pop at frame 0 starts at sample 1053). Trim
  1024 samples before lining the track up with picture. The video track's edit list (media time 2000/24000 = the
  B-frame delay) is honored (observed on a Premiere render, 2026).
