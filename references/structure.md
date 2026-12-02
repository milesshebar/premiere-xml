# FCP7 xmeml structure and markup

The element hierarchy Premiere Pro's File > Import reads, field by field, plus the shapes Premiere's own exports use
and how to read them. This is FCP7 xmeml version 4, not Adobe/Apple FCPXML 1.8+ (a different schema). Time and rate
fields are explained in `timecode.md`, audio tracks, levels, fades and links in `audio.md`, Basic Motion and Time
Remap filters in `motion-speed.md`.

Evidence words used throughout: **measured** (imported or rendered and checked), **Premiere export** (read off a file
Premiere wrote), **reviewed** (an outside code/analysis review), **unverified** (claimed, never tested).

## Contents

- Header and top level
- Rate blocks
- The `<media>` block
- `<clipitem>` and `<generatoritem>`
- `<file>`: one definition per source
- `pathurl` encoding
- Stills
- `<marker>`, `<logginginfo>`, `<labels>`
- Filters (the common shape)
- Nested sequences
- Reading xmeml (Premiere exports and others)
- Minimum viable sequence

## Header and top level

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE xmeml>
<xmeml version="4">
  <sequence id="sequence-1">
    <uuid>12345678-1234-1234-1234-123456789012</uuid>
    <duration>5400</duration>          <!-- frames at sequence rate -->
    <rate>
      <timebase>30</timebase>
      <ntsc>TRUE</ntsc>
    </rate>
    <name>My Sequence Name</name>
    <media>
      <video>...</video>
      <audio>...</audio>
    </media>
  </sequence>
</xmeml>
```

- **Write the header**: XML declaration, then a bare `<!DOCTYPE xmeml>` with no DTD URL (a DTD URL makes some readers
  fetch it). An xmeml without the DOCTYPE, unprettified, gave a blank project panel (measured, Premiere 2026).
  Premiere's own exports also start with a UTF-8 BOM (Premiere exports checked, 2026); import doesn't need it,
  but add it when matching an export byte for byte. ElementTree drops all of this: re-add it after `ET.tostring`.
- **`version="4"`**: version 5 works for some cases, 4 is the broadly compatible one.
- **Top level must be `<sequence>`, not `<project><bin><clip>`.** Premiere silently ignores project/bin wrappers on
  import and the clips never appear (measured, Premiere 2026; reels meant as bins have to be
  written as sequences, because FCP7 XML import drops bins). A master clip in a bin is written `<clip id
  explodedTracks="true">` with `<ismasterclip>TRUE</ismasterclip>` (an earlier builder); bin import stayed unverified.
- **One sequence per file is the safe default.** Results are mixed: a generated xmeml with many top-level `<sequence>`s
  (unique ids, offset file/clip ids) imported blank while each alone imported (measured, Premiere 2026, a build that
  also had the pproTicks bug), but generated files carrying several top-level sequences plus nests imported (measured,
  Premiere 2026), and Premiere's exports carry many sequences (nests). Generators that write many sequences per
  file have no import result recorded. Cause not isolated. Ship one per file and
  multi-select them in File > Import.
- **`<uuid>`** is optional. Premiere's exports often omit it on nested sequences (only a few nested sequences in one
  Premiere export carried one), so never use it as a key when reading.
- Premiere's exported `<sequence>` children run `uuid duration rate name media timecode [marker*] labels logginginfo`:
  `<timecode>` is the sequence start (conventionally 01:00:00:00). `fcp7_builder` omits timecode, labels and
  logginginfo; Premiere accepts that (measured on Premiere 26.5.2, 2026).
- **Sequence-level markers** are direct `<marker>` children of `<sequence>` in Premiere's exports (`<in>` in sequence
  frames, name/comment may be empty; far fewer than clip markers in the exports read). Whether
  Premiere's IMPORT honors them was never checked, so put markers on clipitems.

## Rate blocks

Every element with a time dimension (`<sequence>`, `<file>`, `<clipitem>`, `<timecode>`, `<transitionitem>`) carries:

```xml
<rate>
  <timebase>30</timebase>   <!-- integer: 24, 25, 30, 50, 60 -->
  <ntsc>TRUE</ntsc>         <!-- TRUE = 1001/1000 pulldown; FALSE = nominal -->
</rate>
```

`<timebase>` is always the nominal integer, never 29.97; NTSC is the flag. Full table and math: `timecode.md`.

## The `<media>` block

```xml
<media>
  <video>
    <format>
      <samplecharacteristics>
        <width>1920</width>
        <height>1080</height>
        <anamorphic>FALSE</anamorphic>
        <pixelaspectratio>square</pixelaspectratio>
        <fielddominance>none</fielddominance>
        <rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>
      </samplecharacteristics>
    </format>
    <track>
      <clipitem>...</clipitem>
    </track>
    <track><!-- V2: stacked track for multicam, composites, etc. --></track>
  </video>
  <audio>
    <numOutputChannels>2</numOutputChannels>
    <format>
      <samplecharacteristics>
        <depth>16</depth>
        <samplerate>48000</samplerate>
      </samplecharacteristics>
    </format>
    <outputs>
      <group><index>1</index><numchannels>1</numchannels><downmix>0</downmix><channel><index>1</index></channel></group>
      <group><index>2</index><numchannels>1</numchannels><downmix>0</downmix><channel><index>2</index></channel></group>
    </outputs>
    <track currentExplodedTrackIndex="0" premiereTrackType="Stereo">
      <clipitem premiereChannelType="stereo">...</clipitem>
    </track>
  </audio>
</media>
```

- Values that work: `anamorphic=FALSE`, `pixelaspectratio=square`, `fielddominance=none`, `depth=16`. The scripts
  don't handle anamorphic or interlaced footage. Some builders add `<colordepth>24</colordepth>` (unverified need).
- Premiere still wants at least one (empty) video track, even for an audio-only sequence (`fcp7_builder` writes one).
- `<outputs>` routing and the Premiere audio attributes (`premiereTrackType`, `currentExplodedTrackIndex`,
  `premiereChannelType`) are covered in `audio.md`.

## `<clipitem>` and `<generatoritem>`

```xml
<clipitem id="clipitem-1">
  <masterclipid>masterclip-1</masterclipid>
  <name>clip_name.mp4</name>
  <enabled>TRUE</enabled>
  <duration>300</duration>          <!-- the FILE's length, at this clipitem's <rate> -->
  <rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>
  <start>0</start>                  <!-- timeline in (sequence frames) -->
  <end>300</end>                    <!-- timeline out -->
  <in>0</in>                        <!-- source in, at this clipitem's <rate> -->
  <out>300</out>                    <!-- source out -->
  <pproTicksIn>0</pproTicksIn>      <!-- SOURCE in as ticks, NOT the timeline position -->
  <pproTicksOut>2542700160000</pproTicksOut>
  <alphatype>none</alphatype>
  <pixelaspectratio>square</pixelaspectratio>
  <anamorphic>FALSE</anamorphic>
  <file id="file-1">...</file>
  <marker>...</marker>
  <logginginfo><lognote>Editorial note</lognote></logginginfo>
</clipitem>
```

- `<start>`/`<end>` are timeline positions, `<in>`/`<out>` source positions (the EDL model). `-1` in start/end means
  "not set" (an edge under a transition), never frame 0 (`timecode.md`).
- `<duration>`, `<in>`, `<out>` and the pproTicks are counted in the clipitem's own `<rate>`. For a mixed-rate clip
  that rate is the SEQUENCE rate (Premiere's exports; `fcp7_builder` too). The rules: `timecode.md`.
- **Child order in Premiere's exports** (sample Premiere exports):
  `masterclipid name enabled duration rate start end in out pproTicksIn pproTicksOut [alphatype pixelaspectratio
  anamorphic] file sourcetrack filter* marker* link* logginginfo colorinfo labels`. `scripts/premiere_canon.py order`
  rewrites to it. Audio clipitems in a Premiere export: `file, sourcetrack, link, link, logginginfo`.
- `<alphatype>straight</alphatype>` for RGBA stills (Premiere export), else `none`.
- `<enabled>FALSE</enabled>` disables a clip (a guide layer); used by builders, unverified on import.
- `<masterclipid>`: the same id for every clipitem of one file groups them under one master clip. One id space per
  document: when several builders feed one file, remap file, masterclip AND `linkclipref` ids together, by path in
  document order (first full definition wins), or Premiere makes one master clip per definition. Gapped ids are
  tolerated (unverified).
- Video-only clipitems plus separate WAV clipitems of the same file give two master clips per file, so Consolidate
  Duplicates can't match them against a normal A/V import (unverified).
- **`<generatoritem>`** is a sibling of clipitem on a track (Premiere export: a Color matte, `<effect>` name `Color`,
  effectid `Color`, effectcategory `Matte`, effecttype `generator`, parameter `fillcolor` with alpha/red/green/blue).
  Count it when computing `<clipindex>` for links (`audio.md`).

## `<file>`: one definition per source

```xml
<file id="file-1">
  <name>clip.mp4</name>
  <pathurl>file://localhost/Volumes/Media/clip.mp4</pathurl>
  <rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>
  <duration>1800</duration>
  <timecode>
    <rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>
    <string>01:02:03:04</string>
    <frame>111694</frame>
    <displayformat>NDF</displayformat>
    <reel><name>A001</name></reel>
  </timecode>
  <media>
    <video>
      <samplecharacteristics>
        <rate>...</rate>
        <width>1920</width><height>1080</height>
        <anamorphic>FALSE</anamorphic><pixelaspectratio>square</pixelaspectratio><fielddominance>none</fielddominance>
      </samplecharacteristics>
    </video>
    <audio>
      <samplecharacteristics><depth>16</depth><samplerate>48000</samplerate></samplecharacteristics>
      <channelcount>2</channelcount>
    </audio>
  </media>
</file>
```

- **One full definition per file id per DOCUMENT**, across video and audio tracks alike: the first use anywhere gets the
  full `<file>`, every later use a bare `<file id="file-1"/>`. A second full definition of the same id: Premiere's "File
  Import Failure" listed exactly the variants that still had one (strong evidence, not proven alone; measured on
  Premiere 26.5.2, 2026). Premiere's own exports never do it; Resolve accepts it. Check with `scripts/xmeml_check.py`,
  repair with `scripts/premiere_canon.py dedup`. (`fcp7_builder` once kept separate seen-sets for video and audio.)
- **The definition describes the real media**, not the first clipitem that uses it: all its channels, sample rate,
  duration (ffprobe the file the XML points at). A file first used by a muted clip was written "no audio" while audio
  clipitems pointed at it; Premiere's crash report showed it aborting in its audio-fader setup (Premiere 26.5.2,
  2026). The converse: don't promise streams the recipient's copy lacks; declared audio on a video-only ProRes 4444
  copy made Premiere refuse the relink (observed, Premiere 2026).
- **Video `samplecharacteristics` = the visible raster, coded orientation**: 1080, not the codec's padded 1088, and
  NOT swapped for a rotation flag (a flagged portrait iPhone MP4 is still 1920x1080 here; Premiere export, 2026).
  ffprobe can report a container-cropped raster wrongly (it said 1920x1080 for proxies that decode 1620x1080;
  observed, 2026): decode a frame when it matters.
- **`<timecode>` = the file's real embedded start TC** (ffprobe `format_tags=timecode` or `stream_tags=timecode`;
  `media_probe` returns it, the builder writes it). Resolve links media by timecode extents and fails the import with
  00:00:00:00 on TC-bearing files (`resolve.md`). Use 00:00:00:00 only for media with no TC. `<frame>` is exact; the
  `<string>` is display. Premiere writes the tape name as `<reel><name>` inside it (Premiere export; it survived an
  import, measured, Premiere 2026). `displayformat`: the builder writes NDF, except that a source file's drop-frame
  start timecode keeps `DF` with its true frame number (`fcp7_builder.df_timecode_to_frames`; `timecode.md`).
- **Different ids for ONE path** do occur in Premiere exports after Consolidate & Transcode, and then in/out can count
  from a trimmed instance's hidden zero (the Consolidate & Transcode trap). After any rewrite, every referenced
  id must still have exactly one full definition somewhere (nested sequences reference master files too).

## `pathurl` encoding

`file://localhost` + the absolute path, encoded the way Premiere encodes it:

- Percent-encode ONLY spaces, `%`, control characters and non-ASCII (as UTF-8 bytes). Leave every other ASCII
  character raw and let the XML writer escape `&`. A survey of Premiere exports shows raw `_ . - * ' ? ( ) + [ ] "
  & |`, encoded only space and UTF-8.
- **Premiere does not decode `%26`**: "Salt %26 Pepper.mp4" came in as "Salt  Pepper.mp4" and went to Link Media
  (measured on Premiere 26.5.2, 2026). So `urllib.parse.quote(path, safe="/:@")` is WRONG for names with `& ( ) ' +`.
  **Superseded:** this file once said `quote(path, safe="/:@")`; it only works for paths whose specials are spaces
  (Resolve accepted that form, 2026).
- Write `file://localhost/...`, not `file:///` or `file://`: those forms went offline on import (claimed in early
  notes, not re-tested). `pathurl_to_path()` reads all three forms back.
- Use `fcp7_builder.make_pathurl()` / `premiere_url_path()`; read back with `pathurl_to_path()` (below).
- Premiere's XML lowercases some extensions (`.mxf` for `.MXF`, `.crm` for `.CRM`): compare paths case-insensitively
  when matching; Resolve's ImportMedia wants the exact on-disk case (`resolve.md`).

## Stills

- Premiere's own still shape: a `<file>` with a `<timecode>` block and NO `<duration>`; the clipitem's duration is
  arbitrary and the still isn't bound by it (Premiere export; `fcp7_builder` writes this).
  **Superseded:** this file used to say "omit the timecode block"; that older shape (300-frame duration, no timecode)
  also imported fine (measured, Premiere 2026). Mirror Premiere's shape.
- A still has no inherent length: default 300 frames (10 s at 29.97) on the timeline; the editor trims.
- Name stills without digits if the XML may go to Resolve (it reads digits as an image sequence, `resolve.md`).

## `<marker>`, `<logginginfo>`, `<labels>`

```xml
<marker>
  <name>Intro</name>
  <comment>Speaker introduces themselves</comment>
  <in>90</in>        <!-- source frame at the clip's rate, not timeline -->
  <out>-1</out>      <!-- -1 = point marker; otherwise the range end -->
</marker>
```

- Markers live inside `<clipitem>` and become clip markers on the timeline instance. FCP7 xmeml cannot set source-clip
  markers (visible in the Source monitor before the clip is placed): that takes ExtendScript.
- `<logginginfo>` (`description`, `scene`, `shottake`, `lognote`, `good`): all optional, shown in the metadata panel.
  `<lognote>` is the free-text field; `<description>` carried an identity stamp through an import (measured,
  Premiere 2026; whether it survives a Premiere re-export is untested).
- Label colors: `<labels><label2>Cerulean</label2></labels>` (also Iris, Rose, Mango, Yellow, Forest, Caribbean,
  Magenta); Premiere's exports put `<labels>` after `<colorinfo>`, last in the clipitem. `build_stringout.py` writes
  them.

## Filters (the common shape)

```xml
<filter>
  <effect>
    <name>Audio Levels</name>
    <effectid>audiolevels</effectid>
    <effectcategory>audiolevels</effectcategory>
    <effecttype>audiolevels</effecttype>
    <mediatype>audio</mediatype>
    <pproBypass>false</pproBypass>
    <parameter authoringApp="PremierePro">
      <parameterid>level</parameterid>
      <name>Level</name>
      <valuemin>0</valuemin>
      <valuemax>3.98109</valuemax>
      <value>1</value>
      <!-- optional <keyframe><when>source frame</when><value>...</value></keyframe> after <value> -->
    </parameter>
  </effect>
</filter>
```

- Filters go after `<file>`/`<sourcetrack>`, before markers and links. Keyframe `<when>` is in SOURCE frames.
- The effects that matter: Basic Motion, Opacity, Crop, Time Remap (`motion-speed.md`), Audio Levels (`audio.md`).
  Premiere's FCP XML export drops some effects entirely (Warp Stabilizer, drop shadow; observed on
  Premiere 26.5.2, 2026), so an export is not a complete record of a Premiere timeline.
- When reading a keyframed parameter, take the parameter's own `<value>` child, not `itertext()` over everything.

## Nested sequences

- A nest lives INSIDE the clipitem in place of `<file>`: the full `<sequence id>` on first use in document order, a
  bare `<sequence id="..."/>` after (Premiere export, 2026). The clipitem's `duration` is the nest's duration,
  `rate` the sequence rate, `masterclipid` its own id. Premiere writes Basic Motion `center` -0.5,-0.5 on nest
  clipitems; ignore it when reading.
- A multicam source sequence placed on a timeline is a nest too (`<multiclip>` also exists; don't write it).
- Reading: de-duplicate nests (a source sequence placed many times is one sequence; without it an export reads as
  many times its real number of events). Key by `<uuid>` when present, else name + duration + rate. A
  nested sequence with no clips is a placeholder Premiere writes for a nest it did not expand; skip it.

## Reading xmeml (Premiere exports and others)

- Parse with ElementTree (it decodes entities). With regexes, decode `pathurl` twice: XML entities, then percent
  (`fcp7_builder.pathurl_to_path(u, xml_escaped=True)`); a reader that skips `&amp;` silently loses every file
  with `&` in its name.
- A definition is a `<file>` with `<name>`/`<pathurl>`; a bare `<file id/>` is a reference. Index definitions by id
  first, then resolve references, nested sequences included.
- "Top level" means "no `<sequence>` ancestor", not "direct child of `<xmeml>`". A sequence export puts `<sequence>`
  right under `<xmeml>`, but a whole-project export wraps everything in `<project><name/><children><bin><name/>
  <labels/><children><sequence>...` (often many bins deep), so `root.findall("sequence")` finds nothing
  there. Premiere ignores that wrapper on IMPORT (above), so it's a reading rule only.
- A sequence that has `<media>` is the definition; later uses are bare `<sequence id/>`.
- Flattening a nest: keep the nested items inside the nesting clipitem's `[in, out)` window and offset them by
  `start - in`; trust a nested item's `pproTicksIn` only when it isn't windowed (an earlier xmeml extractor, reviewed).
- Nest and multicam clipitems also sit on the export's AUDIO tracks (stereo-exploded), so each placement can appear
  more than once: dedupe by (sequence id, start, end, in, out) (Premiere export, 2026).
- Premiere's exported `<track>`s carry UI attributes (`TL.SQTrackShy`, `TL.SQTrackExpandedHeight`,
  `MZ.TrackTargeted`...); ignore them. Disabling a clip is the `<enabled>` child element, not an attribute.
- Timeline positions are relative to the sequence start; the displayed timecode adds the sequence's
  `<timecode><frame>` (`timecode.md`).
- One-frame differences between `end - start` and `out - in` occur in Premiere's own exports and import fine
  (reviewed, 2026); don't treat them as an error.
- **A raw `&` in a `<name>` (malformed XML) made Premiere import nothing, silently** (observed on Premiere 26.5.2,
  2026). Write with an XML library, or check well-formedness before shipping.

## Minimum viable sequence

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE xmeml>
<xmeml version="4">
  <sequence id="seq-1">
    <duration>300</duration>
    <rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>
    <name>Minimal</name>
    <media>
      <video>
        <format>
          <samplecharacteristics>
            <width>1920</width>
            <height>1080</height>
            <rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>
          </samplecharacteristics>
        </format>
        <track>
          <clipitem id="ci-1">
            <name>clip.mp4</name>
            <duration>300</duration>
            <rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>
            <start>0</start>
            <end>300</end>
            <in>0</in>
            <out>300</out>
            <file id="f-1">
              <name>clip.mp4</name>
              <pathurl>file://localhost/path/to/clip.mp4</pathurl>
              <rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>
              <duration>300</duration>
            </file>
          </clipitem>
        </track>
      </video>
    </media>
  </sequence>
</xmeml>
```

This imports as a 1920x1080 29.97 sequence with one clip (no pproTicks, so only safe at a single rate). Resolve
accepts an equally minimal xmeml (no pproTicks, masterclipid, uuid or audio; observed, Resolve 2026). For anything
real, use `fcp7_builder`.
