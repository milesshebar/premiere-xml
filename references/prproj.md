# Reading Premiere projects (.prproj)

This skill doesn't edit `.prproj` files, but reading them answers questions an XML export can't (sequence lengths,
proxies, transcripts, Motion keyframes). Evidence words as in `structure.md`.

- **A .prproj is gzip-wrapped XML.** `gunzip -c` it, then grep or parse. Objects reference each other by
  `ObjectRef`/`ObjectURef` (and `ObjectUID`); walk the chain from a sequence or clip to its media.
- **Writing one back:** Premiere checks the gzip header's OS byte (offset 9 = 19); a naive re-gzip writes 255 and
  Premiere rejects the file. Read the original byte and patch offset 9 after writing (observed, Premiere 2026).
  Editing nodes by hand is fragile (string-swapping paths only works on proxies that are already attached); prefer
  Premiere's ExtendScript (`attachProxy()`, `importFiles`) to synthesizing nodes.
- **Sequence length** = the largest track-item `<End>` (in ticks, 254016000000 per second) on the sequence's video
  track group: `scripts/prproj_seqlen.py` (matched exported renders' frame counts exactly; a big project can need a few
  GB of RAM; measured, Premiere 2026). Use it to pair a render with the sequence it came from (compare frame
  counts first).
- **Proxies:** a master clip's `<VideoMediaSource><MediaSource><Content>` gets `<ProxyMedia ObjectURef="<uid>"/>`; the
  proxy is a separate `<Media ObjectUID="<uid>" ClassID="7a5c103e-..." Version="30">` node with `<FilePath>`,
  `<RelativePath>`, `<FileKey>` and its own stream refs; `<IsProxy>` tells proxy from master (observed, Premiere 2026).
- **Paths:** media nodes store absolute `<FilePath>` and `<RelativePath>`, so a project kept inside a package relinks
  on another machine when the structure is kept (`media.md`).
- **Transcripts:** Premiere's speech-to-text lives inside the project as `<ExternallyProvidedTranscriptDocument>` ->
  `<TranscriptData Encoding="base64">`, a FlatBuffer of segments (start, duration, speaker, language, words with
  start, duration, text, confidence; time in ticks). Each belongs to a TranscriptClip under a master clip
  (observed, Premiere 2026; decoded with a small FlatBuffer reader, not included here).
- **Motion keyframes** (observed, Premiere 2026, verified against an exported render at high correlation): the Motion
  component's MatchName is `AE.ADBE Motion`. `StartKeyframe` is the pre-animation value, not the first keyframe (using
  it made shots too tight). `Keyframes` is a list `ticks,value,...` with [2] in-type, [4] in-speed, [5] in-influence,
  [6] out-speed, [7] out-influence and [10:14] spatial tangents; times are media time; zero values are omitted.
  Interpolation is After Effects-style temporal-ease cubic bezier, and position moves along a bezier path eased over
  arc length.
- A project in a cloud-synced folder (Dropbox) can be online-only (`du -k` shows 0), and a local copy can fail with
  "Resource deadlock avoided": download it through Dropbox's web or API instead (observed, 2026).
  Open copies of someone's project, never the original.
- **Multicam** (observed, Premiere 2026): a multicam track item's `VideoClip/Clip` has `<IsMulticam>true` and
  `<SelectedTrackIndex>` (the active angle = video track index of the multicam source sequence); its `Source` is a
  `VideoSequenceSource` -> `SequenceSource/Sequence` (the multicam source sequence). Resolve the shot by taking the
  clip on that angle track at `Clip.InPoint + (t - TrackItem.Start)`. Speed is `Clip/PlaybackSpeed`, reverse
  `Clip/PlayBackwards`. This independent resolution matched Premiere's own Flatten on every segment checked (Premiere's
  `trackItem.inPoint` on a speed-changed clip reads source-in / speed). FCP XML export SKIPS every multicam item
  ("multicam sequences are not supported"), so flatten before exporting XML.
- **Multicam containers shift the picture:** flattening a cut whose multicam source sequences were an odd size
  (smaller than the camera media, in a wide-screen timeline) moved the picture ~1 px horizontally (x scale for
  scaled clips) with no scale change: the nest's half-pixel centring rounds. The flattened version is the true
  centred extraction. Verify a flatten by frame-diffing against the original with a +/-1 px shift allowed.
- **Hand syncs** (`scripts/hand_sync.py`): where one sequence puts a video item and an audio item from different files
  together, `offset_s = (a.source_in - a.start) - (v.source_in - v.start)` is where the take sits in the recorder
  (`ref_t = take_t + offset_s`; the video file is the take, the audio file the ref). It writes `hand` rows to the shared
  offset table, with the sequence names and total overlap, and reads `.prproj` or xmeml (below).
  - *Walk:* Sequence > TrackGroups > VideoTrackGroup/AudioTrackGroup > Track (ObjectURef) > ClipTrack > TrackItems >
    Video/AudioClipTrackItem (`TrackItem/Start`, `End`, disabled flag) > SubClip > Video/AudioClip (`Clip/InPoint`,
    `PlaybackSpeed`, `PlayBackwards`) > Video/AudioMediaSource > Media (`FilePath`), or Video/AudioSequenceSource >
    Sequence for a nest. The project is gunzipped and read with `iterparse`, keeping only these object types and
    clearing each object after it is read, so memory stays bounded on a big project.
  - *Which Premiere:* these shapes come from this repo's own notes and `prproj_seqlen.py` (projects saved by Premiere
    2026), not from a freshly saved project. The tags for a muted track (`IsMuted`) and a disabled item (`IsDisabled`)
    in particular are an assumption. Tested on hand-written fixtures only (synthetic tests only, 2026). Anything that
    doesn't fit (a missing reference, no `TrackItem/Start`, an unknown source type, a multicam clip on a media source)
    stops the run with a message; items that are plainly not media (titles) are skipped with a warning.
  - *Skipped:* muted tracks, disabled items, items not at 100% forward speed, and the audio of multicam items.
    A nest is flattened through its in/out window (nests inside nests too). A multicam video item is read through its
    selected angle. Duplicate leaves (an item split per channel) count once.
  - *Locking, the main caveat:* an ordinary edit looks like a sync (a music bed under a long video clip pairs the
    bed with that clip). So a row is `locked` only when it comes from sequences you named with `--sequence` (repeatable;
    fnmatch globs such as `"*sync*"`). With no `--sequence` every row is `unsure`, its note says "sequence not named:
    confirm with --sequence or audio_sync.py --seed", and a warning prints. Every note also counts the distinct
    placements the ref file has across the sequences read, counted by distinct offsets (a recorder razor-cut into
    pieces that keep one sync is one); many placements of one file is a bed, not a sync.
  - *Sequences:* with no `--sequence`, every sequence that no other sequence nests; a multicam source sequence is
    therefore never read on its own. With `--sequence`, only the named sequences and the nests below them are read
    (an odd unrelated sequence can't stop the run).
  - *Video-track visibility* (eye or output off) is not read: such a track counts as live picture. Only muted tracks
    and disabled items are skipped.
  - *Failing:* a truncated or corrupt gzip, unreadable XML, or an object missing something the reader needs ends with
    a one-line error naming the object type and id, exit 2, never a traceback. An object that is odd but not used by
    a sequence being read is ignored.
  - *xmeml:* the same formula on `start`/`in`, converted with the NTSC 1001/1000 factor; `pproTicksIn` is the source in
    when it agrees with `in` to within a frame. Timeline placement (`start`/`end`) is whole frames, so only the source
    in can be exact: two exports of the same sync can differ by up to a frame. `--tolerance` therefore defaults to one
    frame of the coarsest sequence read for xmeml (0.01 s for a `.prproj`); a smaller value can split one sync in
    two. Skipped: a disabled clipitem or track, a Time Remap filter, a clipitem
    whose in/out length differs from its timeline length (speed), and items with `start`/`end` -1. Premiere's FCP XML
    export SKIPS multicam items, so a sync built on a multicam has to be read from the `.prproj` or flattened first.
  - *Conflicts:* placements of one pair within `--tolerance` seconds are one placement. Each needs `--min-overlap`
    seconds of overlap (the union, per sequence) to count. Two or more that disagree give ONE `unsure` row: the table
    holds one row per (take, ref, basis), so a row each isn't possible. The note lists every candidate with its
    overlap, and `offset_s` is the longest one only because the table needs a number. A pair that never reaches
    `--min-overlap` is a `none` row. Not every sync sequence is a sync (a recorder bed laid under picture looks the
    same): a person confirms, and `audio_sync.py --seed` can add audio confirmation without replacing the number.
- **Text fonts:** an Essential Graphics text layer's Source Text is an `ArbVideoComponentParam` named `Source Text`
  whose `<StartKeyframeValue Encoding="base64">` blob holds the text and the PostScript font names as plain ASCII
  (e.g. `MyFont-Bold`). Base64-decode every Source Text value and pull printable runs to list
  the fonts a project needs; ExtendScript's `getValue()` on that property returns the binary blob, not the font
  (observed, Premiere 2026).
