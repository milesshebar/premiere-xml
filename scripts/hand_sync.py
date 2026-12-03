#!/usr/bin/env python3
"""Read an editor's hand syncs from a Premiere project (.prproj) or an xmeml export into the shared offset table.

Where a sequence puts a video item and an audio item from different files at the same time, the editor has said the two
files belong together at one offset. For each overlapping pair (sources in ticks, 254016000000 per second):

    offset_s = (a.source_in - a.start) - (v.source_in - v.start)        take = the video item's file, ref = the audio's

so ref_t = take_t + offset_s, the table's sign (scripts/sync_table.py). Rows carry basis ["hand"]. Offsets within
--tolerance seconds are one placement; a pair needs --min-overlap seconds of overlap in total (the union of the
overlapping stretches, per sequence) to count. A pair whose placements disagree gets ONE row with status `unsure`: its
note lists every candidate and offset_s holds the longest-overlap one only because the table needs a number. A pair
with one qualifying placement is `locked`; a pair that never reaches --min-overlap is `none`.

Skipped: muted tracks, disabled items, items not at 100% speed (or playing backwards), items that are not media (titles,
graphics), audio of multicam items. Nested sequences are flattened through the nest's in/out window; a multicam video
item is read through its selected angle (.prproj only: Premiere's FCP XML export skips multicam items, so read the
.prproj or flatten first). With no --sequence, every sequence that no other sequence nests is read.

.prproj shapes (Sequence > TrackGroups > VideoTrackGroup/AudioTrackGroup > *ClipTrack > *ClipTrackItem > SubClip >
*Clip > *MediaSource or *SequenceSource > Media) come from this repo's own prproj notes and prproj_seqlen.py (projects
saved by the Premiere 26.x line). The reader was written and tested against hand-written fixtures only; it has not been
checked against a freshly saved project. Where a shape is not what it expects it stops with an error rather than guessing. The project is
streamed (gunzip + iterparse, only the needed object types kept), never loaded whole.

This reads an editor's work as evidence: not every "sync" sequence is a sync (a recorder bed laid under picture looks the
same). Audio sync proposes and a person confirms: audio_sync.py --seed can add audio confirmation.
"""
import argparse
import bisect
import gzip
import os
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sync_table  # noqa: E402
from fcp7_builder import frames_to_ppro_ticks, pathurl_to_path, refuse_overwrite  # noqa: E402

TPS = 254016000000


class ShapeError(Exception):
    """The project or XML is not shaped the way this reader knows."""


def _warn(warns, msg):
    if msg not in warns:
        warns.append(msg)


def _abs(path, base):
    p = path if os.path.isabs(path) else os.path.join(base, path)
    return os.path.normpath(p)


def place(leaves, s, e, i):
    """Leaves in a nested sequence's time -> the outer sequence, for a nest item at [s, e) showing nested time from i."""
    out = []
    for lf in leaves:
        a, b = max(lf["start"], i), min(lf["end"], i + (e - s))
        if b <= a:
            continue
        out.append(dict(lf, start=s + (a - i), end=s + (b - i), sin=lf["sin"] + (a - lf["start"])))
    return out


# ---------------------------------------------------------------- .prproj

KEEP = {"Sequence", "VideoTrackGroup", "AudioTrackGroup", "VideoClipTrack", "AudioClipTrack", "VideoClipTrackItem",
        "AudioClipTrackItem", "SubClip", "VideoClip", "AudioClip", "VideoMediaSource", "AudioMediaSource",
        "VideoSequenceSource", "AudioSequenceSource", "Media"}


def _ref(n):
    return None if n is None else (n.get("ObjectRef") or n.get("ObjectURef"))


def _text(el, path):
    n = el.find(path)
    return n.text.strip() if n is not None and n.text and n.text.strip() else None


def _true(el, path):
    return (_text(el, path) or "").lower() == "true"


def _record(el):
    """The few fields we need from one top-level object, as a plain dict (the element is cleared right after)."""
    tag = el.tag
    r = {"tag": tag}
    if tag == "Sequence":
        r["name"] = _text(el, "Name")
        tgs = el.find("TrackGroups")
        r["groups"] = [] if tgs is None else [_ref(tg.find("Second")) for tg in tgs]
    elif tag in ("VideoTrackGroup", "AudioTrackGroup"):
        r["tracks"] = [(int(t.get("Index", n)), _ref(t)) for n, t in enumerate(el.iter("Track")) if _ref(t)]
    elif tag in ("VideoClipTrack", "AudioClipTrack"):
        r["muted"] = _true(el, ".//IsMuted")
        r["items"] = [_ref(t) for t in el.iter("TrackItem") if _ref(t)]
    elif tag in ("VideoClipTrackItem", "AudioClipTrackItem"):
        start, end = _text(el, ".//TrackItem/Start"), _text(el, ".//TrackItem/End")
        if start is None or end is None:
            raise ShapeError("%s has no TrackItem/Start and End (unknown track item shape)" % tag)
        r.update(start=int(start), end=int(end), disabled=_true(el, ".//IsDisabled"), subclip=_ref(el.find(".//SubClip")))
    elif tag == "SubClip":
        r["clip"] = _ref(el.find("Clip"))
    elif tag in ("VideoClip", "AudioClip"):
        src = _ref(el.find(".//Clip/Source"))
        inp = _text(el, ".//Clip/InPoint")
        if src is None or inp is None:
            raise ShapeError("%s has no Clip/Source and InPoint (unknown clip shape)" % tag)
        r.update(source=src, inp=int(inp), speed=float(_text(el, ".//Clip/PlaybackSpeed") or 1),
                 backwards=_true(el, ".//Clip/PlayBackwards"), multicam=_true(el, ".//Clip/IsMulticam"),
                 angle=_text(el, ".//Clip/SelectedTrackIndex"))
    elif tag in ("VideoMediaSource", "AudioMediaSource"):
        r["media"] = _ref(el.find(".//Media"))
    elif tag in ("VideoSequenceSource", "AudioSequenceSource"):
        r["sequence"] = _ref(el.find(".//Sequence"))
    elif tag == "Media":
        r["path"] = _text(el, ".//FilePath")
    return r


def load_prproj(path):
    """Stream the project: {object id: record} for the needed types, {object id: tag} for everything else."""
    objs, other = {}, {}
    with open(path, "rb") as fh:
        magic = fh.read(2)
        fh.seek(0)
        f = gzip.GzipFile(fileobj=fh) if magic == b"\x1f\x8b" else fh
        depth, root = 0, None
        for ev, el in ET.iterparse(f, events=("start", "end")):
            if ev == "start":
                depth += 1
                if root is None:
                    root = el
                continue
            depth -= 1
            if depth != 1:
                continue
            oid = el.get("ObjectID") or el.get("ObjectUID")
            if oid:
                if el.tag in KEEP:
                    objs[oid] = _record(el)
                else:
                    other[oid] = el.tag
            root.clear()
    return objs, other


class Project:
    def __init__(self, objs, other, base, warns):
        self.o, self.other, self.base, self.warns = objs, other, base, warns

    def get(self, oid, what, want=None):
        if oid is None:
            raise ShapeError("missing %s reference" % what)
        r = self.o.get(oid)
        if r is None:
            raise ShapeError("%s %s: no such object kept (it is %s)" % (what, oid, self.other.get(oid, "absent")))
        if want and r["tag"] not in want:
            raise ShapeError("%s %s is a %s, expected %s" % (what, oid, r["tag"], "/".join(want)))
        return r

    def tracks(self, seq, kind):
        want = "VideoTrackGroup" if kind == "v" else "AudioTrackGroup"
        out = []
        for gid in seq["groups"]:
            g = self.o.get(gid)
            if g is None and gid is not None and gid not in self.other:
                raise ShapeError("sequence %r: track group %s not found" % (seq["name"], gid))
            if g is not None and g["tag"] == want:
                out.extend(sorted(g["tracks"]))
        return [self.get(t, "track", ("VideoClipTrack", "AudioClipTrack")) for _, t in out]

    def flatten(self, sid, kind, stack=(), angle=None):
        """Leaves {kind, file, start, end, sin} of sequence sid (ticks, in that sequence's own time)."""
        if sid in stack:
            raise ShapeError("sequence nests itself (%s)" % sid)
        seq = self.get(sid, "sequence", ("Sequence",))
        tracks = self.tracks(seq, kind)
        if angle is not None:
            if not 0 <= angle < len(tracks):
                raise ShapeError("multicam angle %d but sequence %r has %d video tracks" % (angle, seq["name"], len(tracks)))
            tracks = [tracks[angle]]
        leaves = []
        for trk in tracks:
            if trk["muted"]:
                continue
            for iid in trk["items"]:
                leaves.extend(self.item(iid, kind, stack + (sid,), seq["name"]))
        return leaves

    def item(self, iid, kind, stack, where):
        it = self.get(iid, "track item", ("VideoClipTrackItem", "AudioClipTrackItem"))
        if it["disabled"]:
            return []
        clip = self.get(self.get(it["subclip"], "subclip for item %s" % iid, ("SubClip",))["clip"],
                        "clip for item %s" % iid, ("VideoClip", "AudioClip"))
        if clip["speed"] != 1 or clip["backwards"]:
            _warn(self.warns, "skipped an item in %r that is not at 100%% forward speed" % where)
            return []
        sid = clip["source"]
        src = self.o.get(sid)
        if src is None:
            if sid in self.other:
                _warn(self.warns, "skipped a %s item in %r (not media)" % (self.other[sid], where))
                return []
            raise ShapeError("item %s: source %s not found" % (iid, sid))
        s, e = it["start"], it["end"]
        if src["tag"].endswith("MediaSource"):
            if clip["multicam"]:
                raise ShapeError("multicam clip %s has a media source (unknown multicam shape)" % iid)
            m = self.get(src["media"], "media", ("Media",))
            if not m["path"]:
                _warn(self.warns, "skipped an item in %r whose media has no FilePath" % where)
                return []
            return [{"kind": kind, "file": _abs(m["path"], self.base), "start": s, "end": e, "sin": clip["inp"]}]
        if not src["tag"].endswith("SequenceSource"):
            raise ShapeError("item %s: unknown source type %s" % (iid, src["tag"]))
        if clip["multicam"]:
            if kind == "a":
                _warn(self.warns, "skipped the audio of a multicam item in %r (not read)" % where)
                return []
            try:
                angle = int(clip["angle"])
            except (TypeError, ValueError):
                raise ShapeError("multicam clip %s has no SelectedTrackIndex" % iid)
            inner = self.flatten(src["sequence"], "v", stack, angle)
        else:
            inner = self.flatten(src["sequence"], kind, stack)
        return place(inner, s, e, clip["inp"])

    def roots(self):
        nested = set()
        for sid, seq in self.o.items():
            if seq["tag"] != "Sequence":
                continue
            for kind in ("v", "a"):
                for trk in self.tracks(seq, kind):
                    for iid in trk["items"]:
                        it = self.o.get(iid)
                        c = it and self.o.get(self.o.get(it["subclip"], {}).get("clip"))
                        s = c and self.o.get(c["source"])
                        if s and s["tag"].endswith("SequenceSource"):
                            nested.add(s["sequence"])
        return [(sid, s["name"] or sid) for sid, s in self.o.items() if s["tag"] == "Sequence" and sid not in nested]


def prproj_sequences(path, only, warns):
    objs, other = load_prproj(path)
    pr = Project(objs, other, os.path.dirname(os.path.abspath(path)), warns)
    roots = pr.roots()
    if only:
        roots = [(i, s["name"]) for i, s in objs.items() if s["tag"] == "Sequence" and s["name"] == only]
        if not roots:
            raise ShapeError("no sequence named %r" % only)
    return [(name, pr.flatten(sid, "v"), pr.flatten(sid, "a")) for sid, name in roots]


# ---------------------------------------------------------------- xmeml

def _x(el, path, default=None):
    n = el.find(path)
    return n.text.strip() if n is not None and n.text and n.text.strip() else default


def _rate(el):
    r = el.find("rate")
    if r is None or _x(r, "timebase") is None:
        raise ShapeError("<%s> has no <rate><timebase>" % el.tag)
    return int(_x(r, "timebase")), (_x(r, "ntsc", "FALSE").upper() == "TRUE")


def _frame(tb, ntsc):
    """One frame in ticks."""
    return TPS * (1001 if ntsc else 1000) // (tb * 1000)


class Xmeml:
    def __init__(self, root, warns):
        self.warns = warns
        self.files, self.seqs = {}, {}
        for f in root.iter("file"):
            if f.get("id") and _x(f, "pathurl"):
                self.files.setdefault(f.get("id"), pathurl_to_path(_x(f, "pathurl")))
        for s in root.iter("sequence"):
            if s.get("id") and s.find("media") is not None:
                self.seqs.setdefault(s.get("id"), s)
        self.top = []
        self._tops(root)

    def _tops(self, el):
        for c in el:
            if c.tag == "sequence":
                if c.find("media") is not None or c.get("id") in self.seqs:
                    self.top.append(self.seqs.get(c.get("id"), c))
            else:
                self._tops(c)

    def roots(self):
        nested = set()
        for s in self.seqs.values():
            for ci in s.iter("clipitem"):
                n = ci.find("sequence")
                if n is not None and n.get("id"):
                    nested.add(n.get("id"))
        seen, out = set(), []
        for s in self.top:
            if s.get("id") not in nested and id(s) not in seen:
                seen.add(id(s))
                out.append(s)
        return out

    def flatten(self, seq, kind, stack=()):
        tb, ntsc = _rate(seq)
        where = _x(seq, "name", seq.get("id"))
        if seq.get("id") in stack:
            raise ShapeError("sequence nests itself (%s)" % seq.get("id"))
        leaves = []
        for track in seq.findall("media/%s/track" % ("video" if kind == "v" else "audio")):
            if _x(track, "enabled", "TRUE").upper() == "FALSE":
                continue
            for ci in track.findall("clipitem"):
                leaves.extend(self.item(ci, kind, tb, ntsc, stack + (seq.get("id"),), where))
        return leaves

    def item(self, ci, kind, tb, ntsc, stack, where):
        if _x(ci, "enabled", "TRUE").upper() == "FALSE":
            return []
        if any(_x(e, "effectid") == "timeremap" for e in ci.findall("filter/effect")):
            _warn(self.warns, "skipped a Time Remap item in %r" % where)
            return []
        vals = [_x(ci, k) for k in ("start", "end", "in", "out")]
        if None in vals:
            raise ShapeError("clipitem in %r lacks start/end/in/out" % where)
        st, en, i, o = (int(v) for v in vals)
        if st < 0 or en < 0:
            _warn(self.warns, "skipped an item in %r with start/end -1 (next to a transition)" % where)
            return []
        ctb, cntsc = _rate(ci) if ci.find("rate") is not None else (tb, ntsc)
        s, e = (frames_to_ppro_ticks(st, tb, ntsc), frames_to_ppro_ticks(en, tb, ntsc))
        sin = frames_to_ppro_ticks(i, ctb, cntsc)
        if abs((e - s) - (frames_to_ppro_ticks(o, ctb, cntsc) - sin)) > _frame(tb, ntsc):
            _warn(self.warns, "skipped an item in %r whose in/out length differs from its timeline length (speed)" % where)
            return []
        pt = _x(ci, "pproTicksIn")
        if pt is not None and abs(int(pt) - sin) <= _frame(ctb, cntsc):
            sin = int(pt)   # exact source in; the frame count only has to agree to within a frame
        nest = ci.find("sequence")
        if nest is not None:
            inner = self.seqs.get(nest.get("id"), nest)
            if inner.find("media") is None:
                _warn(self.warns, "skipped a nest with no content in %r" % where)
                return []
            return place(self.flatten(inner, kind, stack), s, e, sin)
        f = ci.find("file")
        if f is None:
            raise ShapeError("clipitem in %r has neither file nor sequence" % where)
        path = self.files.get(f.get("id")) or (pathurl_to_path(_x(f, "pathurl")) if _x(f, "pathurl") else None)
        if not path:
            raise ShapeError("file %s has no pathurl definition" % f.get("id"))
        return [{"kind": kind, "file": path, "start": s, "end": e, "sin": sin}]


def xmeml_sequences(path, only, warns):
    x = Xmeml(ET.parse(path).getroot(), warns)
    seqs = x.roots()
    if only:
        seqs = [s for s in x.top if _x(s, "name") == only] or [s for s in x.seqs.values() if _x(s, "name") == only]
        if not seqs:
            raise ShapeError("no sequence named %r" % only)
    return [(_x(s, "name", s.get("id")), x.flatten(s, "v"), x.flatten(s, "a")) for s in seqs]


# ---------------------------------------------------------------- offsets -> table

def collect(sequences):
    """{(take, ref): [(offset ticks, sequence name, start, end)]} over every overlapping video/audio pair."""
    found = {}
    for name, vids, auds in sequences:
        def uniq(ls):
            return sorted({(l["file"], l["start"], l["end"], l["sin"]) for l in ls}, key=lambda t: t[1:])
        vids, auds = uniq(vids), uniq(auds)
        starts = [a[1] for a in auds]
        for vf, vs, ve, vin in vids:
            for af, as_, ae, ain in auds[:bisect.bisect_left(starts, ve)]:
                lo, hi = max(vs, as_), min(ve, ae)
                if hi <= lo or af == vf:
                    continue
                found.setdefault((vf, af), []).append(((ain - as_) - (vin - vs), name, lo, hi))
    return found


def _union(spans):
    total, end = 0, None
    for lo, hi in sorted(spans):
        lo = lo if end is None else max(lo, end)
        if hi > lo:
            total += hi - lo
        end = hi if end is None else max(end, hi)
    return total


def clusters(entries, tol_ticks):
    entries = sorted(entries)
    groups, cur = [], []
    for en in entries:
        if cur and en[0] - cur[0][0] > tol_ticks:
            groups.append(cur)
            cur = []
        cur.append(en)
    groups.append(cur)
    out = []
    for g in groups:
        per = {}
        for _, name, lo, hi in g:
            per.setdefault(name, []).append((lo, hi))
        weights = [hi - lo for _, _, lo, hi in g]
        off = sum(en[0] * w for en, w in zip(g, weights)) / sum(weights) / TPS
        out.append({"offset": off, "overlap": sum(_union(v) for v in per.values()) / TPS, "seqs": sorted(per)})
    return out


def _fmt(c):
    return "%+.3f s (%.1f s overlap; %s)" % (c["offset"], c["overlap"], ", ".join(c["seqs"]))


def build_table(sequences, min_overlap, tolerance):
    rows = []
    for (take, ref), entries in sorted(collect(sequences).items()):
        cl = clusters(entries, tolerance * TPS)
        good = sorted((c for c in cl if c["overlap"] >= min_overlap), key=lambda c: -c["overlap"])
        short = [c for c in cl if c["overlap"] < min_overlap]
        if not good:
            best = max(short, key=lambda c: c["overlap"])
            rows.append(sync_table.new_pair(take, ref, None, "none", ["hand"], overlap_s=round(best["overlap"], 3),
                        note="hand sync under --min-overlap %g s: %s" % (min_overlap, "; ".join(_fmt(c) for c in short))))
            continue
        top = good[0]
        note = "sequences: " + ", ".join(top["seqs"])
        status = "locked"
        if len(good) > 1:
            status = "unsure"
            note = ("conflicting placements, not chosen: " + "; ".join(_fmt(c) for c in good) +
                    ". offset_s is the longest-overlap candidate, listed only because the table needs a number")
        if short:
            note += ". under --min-overlap, ignored: " + "; ".join(_fmt(c) for c in short)
        rows.append(sync_table.new_pair(take, ref, round(top["offset"], 6), status, ["hand"],
                                        overlap_s=round(top["overlap"], 3), note=note))
    return {"version": sync_table.VERSION, "pairs": rows}


def sniff(path):
    with open(path, "rb") as fh:
        head = fh.read(4096)
        if head[:2] == b"\x1f\x8b":
            fh.seek(0)
            head = gzip.GzipFile(fileobj=fh).read(4096)
    if b"<xmeml" in head:
        return "xmeml"
    if b"<PremiereData" in head:
        return "prproj"
    raise ShapeError("%s is neither a Premiere project nor an xmeml export" % path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", help=".prproj (preferred) or an xmeml export; read only")
    ap.add_argument("--sequence", help="read only the sequence with this exact name (default: every sequence not nested)")
    ap.add_argument("--out", required=True, help="offset table JSON to write (never one of the inputs)")
    ap.add_argument("--min-overlap", type=float, default=8.0, help="seconds of overlap a placement needs (default 8)")
    ap.add_argument("--tolerance", type=float, default=0.01, help="seconds within which offsets are one placement")
    a = ap.parse_args(argv)
    refuse_overwrite([a.project], [a.out])
    warns = []
    try:
        kind = sniff(a.project)
        seqs = (prproj_sequences if kind == "prproj" else xmeml_sequences)(a.project, a.sequence, warns)
        table = build_table(seqs, a.min_overlap, a.tolerance)
        sync_table.dump(table, a.out)
    except (ShapeError, ET.ParseError, OSError, ValueError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    for w in warns:
        print("warning: " + w, file=sys.stderr)
    rows = table["pairs"]
    print("%d pair(s): %s; sequences read: %s" % (len(rows), ", ".join(
        "%s %d" % (s, sum(r["status"] == s for r in rows)) for s in sync_table.STATUSES),
        ", ".join(n for n, _, _ in seqs) or "none"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
