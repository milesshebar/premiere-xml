#!/usr/bin/env python3
"""Stack synced angles and recorders into xmeml sequences, from an offset table (scripts/sync_table.py).

    sync_stack.py sync.json OUT.xml [--layout multicam|full] [--include-unsure] [--name NAME] [--tolerance-ms N]

Which rows count. Only `locked` rows (plus `unsure` with --include-unsure) whose basis includes `audio` or `hand`;
clock- or seed-only rows are candidates, never proof, and are ignored. Rejected and none rows are ignored. For one pair
of files the best class wins: hand beats audio beats unsure (an editor's hand sync is authoritative for picture and
audio confirms). Two usable rows of the SAME class that differ by more than the tolerance (default 50 ms) are a
contradiction and refuse the group; a lower class that disagrees with the winner is only reported. A hand row that
disagrees with an audio row beyond the tolerance still places the clips but prints a CONFLICT line naming both
offsets, notes it in the log notes and exits 1. Clips placed through an unsure row are marked in the log note and
report.

Groups. Files are nodes and usable rows are edges (ref_t = take_t + offset_s). Each connected component is one
overlap group and becomes one stacked sequence. Positions are resolved from one anchor (the first path in sorted order).
A cycle whose offsets do not close within the tolerance refuses that group; nothing is averaged. Files with no usable
row are listed as unplaced. A group with no picture file is skipped.

Layouts. multicam: timeline zero is the latest common start, every clip's source in puts that instant at frame 0, and
the duration runs to the earliest end; angles must share timebase, NTSC flag and frame size or the group is refused and
the odd file named. full: every file sits at its own start frame relative to the earliest, so nothing is lost.

Tracks. Angles on V1, V2, ... (earliest start first). Every recorder channel, then every camera scratch channel, on its
own audio track. No <link>, no <multiclip>, one full <file> per id. One sequence per output file: with several
groups the files are OUT-1.xml, OUT-2.xml, ... (numbered by group, so a refused group leaves a gap).

Accuracy. Frame accuracy only: every start and source in is rounded to the nearest frame (audio too), and the
sub-frame residual goes in each picture clip's log note and the printed report. Exit 1 if any group was refused or
skipped. Whether Premiere imports the result and builds a Multi-Camera Source Sequence from it is unverified.
Audio sync proposes; a person confirms.
"""
import argparse
import heapq
import os
import subprocess
import sys
from fractions import Fraction

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sync_table  # noqa: E402
from fcp7_builder import FCP7Sequence, refuse_overwrite  # noqa: E402

PROOF = ("hand", "audio")          # a row needs one of these in its basis to count
CLASS_ORDER = {"hand": 0, "audio": 1, "unsure": 2}   # lower wins


class GroupError(Exception):
    """A group that cannot be stacked; the message names the files."""


def _fps(tb, ntsc):
    return Fraction(tb * 1000, 1001) if ntsc else Fraction(tb)


def _row_class(p):
    if p["status"] != "locked":
        return "unsure"
    return "hand" if "hand" in p["basis"] else "audio"


def _dataless(path):
    """True for a macOS online-only cloud file (SF_DATALESS): probing it would start a download or hang."""
    try:
        return bool(getattr(os.stat(path), "st_flags", 0) & 0x40000000)
    except OSError:
        return False                                # the probe reports a missing file itself


def select_edges(table, include_unsure, tol_s):
    """-> (edges, bad, warn, conflicts). edges: {(a, b): (d, class, row)} with d = pos_b - pos_a, a < b by path.
    bad: dict (a, b) -> message for pairs whose same-class rows contradict. warn: list of (pair, text).
    conflicts: list of (pair, text) where a hand row won against an audio row more than the tolerance away."""
    ok = ("locked", "unsure") if include_unsure else ("locked",)
    by_pair = {}
    for p in table["pairs"]:
        if p["status"] not in ok or not any(b in PROOF for b in p["basis"]) or p["take"] == p["ref"]:
            continue
        a, b = sorted((p["ref"], p["take"]))
        d = Fraction(str(p["offset_s"]))                      # pos_take - pos_ref
        d = d if p["take"] == b else -d
        by_pair.setdefault((a, b), []).append((_row_class(p), d, p))
    edges, bad, warn, conflicts = {}, {}, [], []
    for key, rows in by_pair.items():
        best = min(CLASS_ORDER[c] for c, _, _ in rows)
        top = [r for r in rows if CLASS_ORDER[r[0]] == best]
        lo, hi = min(r[1] for r in top), max(r[1] for r in top)
        if hi - lo > Fraction(str(tol_s)):
            bad[key] = "contradictory %s rows for %s and %s: offsets differ by %.3f s" % (
                top[0][0], key[0], key[1], float(hi - lo))
            continue
        win = sorted(top, key=lambda r: r[1])[len(top) // 2]
        for c, d, p in rows:
            if CLASS_ORDER[c] > best and abs(d - win[1]) > Fraction(str(tol_s)):
                if win[0] == "hand" and c == "audio":
                    conflicts.append((key, "CONFLICT: hand row (offset %s s) and audio row (offset %s s) for take %s, "
                                      "ref %s differ by %.3f s; hand used" % (
                                          win[2]["offset_s"], p["offset_s"], win[2]["take"], win[2]["ref"],
                                          float(abs(d - win[1])))))
                    continue
                warn.append((key, "%s row for %s and %s disagrees with the %s row by %.3f s; using %s" % (
                    c, key[0], key[1], win[0], float(abs(d - win[1])), win[0])))
        edges[key] = (win[1], win[0], win[2])
    return edges, bad, warn, conflicts


def components(edges, bad):
    """Connected components of files through usable edges, deterministic. Pairs in `bad` still connect their files so
    the refusal lands on the group they would have joined."""
    adj = {}
    for (a, b) in list(edges) + list(bad):
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
    seen, out = set(), []
    for start in sorted(adj):
        if start in seen:
            continue
        comp, stack = [], [start]
        seen.add(start)
        while stack:
            n = stack.pop()
            comp.append(n)
            for m in adj[n]:
                if m not in seen:
                    seen.add(m)
                    stack.append(m)
        out.append(sorted(comp))
    return out


def resolve_positions(files, edges, bad, tol_s):
    """-> (positions, unsure files). Position (Fraction seconds) of every file relative to the anchor (first sorted
    path). Raises GroupError for a contradictory pair or a cycle that does not close within the tolerance."""
    inside = set(files)
    for key, msg in bad.items():
        if key[0] in inside:
            raise GroupError(msg)
    adj = {f: [] for f in files}
    for (a, b), (d, cls, _) in edges.items():
        if a in inside:
            adj[a].append((b, d, CLASS_ORDER[cls]))
            adj[b].append((a, -d, CLASS_ORDER[cls]))
    # Place files through the best rows first (hand, then audio, then unsure) across the whole group, not just per
    # pair: a file reachable through a chain of hand rows is placed by that chain even when an audio row reaches it
    # first in walk order. Ties break by path, so the result is deterministic.
    pos = {files[0]: Fraction(0)}
    unsure = set()                                  # files whose position came through an unsure row
    heap = [(rank, n, m, d) for m, d, rank in adj[files[0]] for n in (files[0],)]
    heapq.heapify(heap)
    while heap:
        rank, n, m, d = heapq.heappop(heap)
        if m in pos:
            continue
        pos[m] = pos[n] + d
        if n in unsure or rank == CLASS_ORDER["unsure"]:
            unsure.update((n, m))                   # both ends of an unsure row are only as sure as the row
        for m2, d2, rank2 in adj[m]:
            if m2 not in pos:
                heapq.heappush(heap, (rank2, m, m2, d2))
    tol = Fraction(str(tol_s))
    for (a, b), (d, _, _) in sorted(edges.items()):
        if a in inside and abs((pos[b] - pos[a]) - d) > tol:
            raise GroupError("inconsistent cycle: %s to %s is %.3f s directly but %.3f s through the other rows" % (
                a, b, float(d), float(pos[b] - pos[a])))
    return pos, unsure


def _residual_note(what, exact, used, fps):
    r = exact - used
    return "sync %s: exact %.3f frames, used %d, residual %+.3f frame (%+.1f ms)" % (
        what, float(exact), used, float(r), float(r / fps * 1000))


def build_group(files, pos, metas, layout, name, flags=None):
    """-> (FCP7Sequence, report lines). metas: path -> probe dict. flags: path -> text added to
    that picture clip's log note and to the report. Raises GroupError."""
    flags = flags or {}
    angles = sorted((f for f in files if not metas[f]["is_audio_only"]), key=lambda f: (pos[f], f))
    audios = sorted((f for f in files if metas[f]["is_audio_only"]), key=lambda f: (pos[f], f))
    for f in angles:
        if metas[f]["is_still"]:
            raise GroupError("%s is a still image, not an angle" % f)
    if not angles:
        raise GroupError("no picture file in this group (%s)" % ", ".join(files))
    lead = metas[angles[0]]
    key = lambda m: (m["timebase"], bool(m["ntsc"]), m["width"], m["height"])  # noqa: E731
    report, mixed = [], [f for f in angles if key(metas[f]) != key(lead)]
    if mixed and layout == "multicam":
        def desc(m):
            return "%s fps%s %dx%d" % (m["timebase"], " NTSC" if m["ntsc"] else "", m["width"], m["height"])
        raise GroupError("multicam needs one timebase, NTSC flag and frame size; %s is %s but %s is %s" % (
            mixed[0], desc(metas[mixed[0]]), angles[0], desc(lead)))
    if mixed:
        report.append("note: mixed rates or sizes in the full layout (%s); no fit scale is written, so differently "
                      "sized angles will not fill the frame" % ", ".join(mixed))
    tb, ntsc = lead["timebase"], bool(lead["ntsc"])
    fps = _fps(tb, ntsc)
    sample_rate = next((metas[f]["sample_rate"] for f in audios + angles if metas[f].get("sample_rate")), 48000)
    seq = FCP7Sequence(name, timebase=tb, ntsc=ntsc, width=lead["width"] or 1920, height=lead["height"] or 1080,
                       sample_rate=sample_rate)

    def seq_rate_meta(f):
        """An audio-only file has no frame rate; give it the sequence's so its frames are sequence frames."""
        m = dict(metas[f])
        m.update(timebase=tb, ntsc=ntsc, duration_frames=int(Fraction(str(m["duration_seconds"])) * fps))
        return m

    dur = {f: Fraction(str(metas[f]["duration_seconds"])) for f in files}
    if layout == "multicam":
        t0 = max(pos[f] for f in files)
        t1 = min(pos[f] + dur[f] for f in files)
        if t1 <= t0:
            late = max(files, key=lambda f: pos[f])
            early = min(files, key=lambda f: pos[f] + dur[f])
            raise GroupError("no common overlap: %s starts after %s ends (use --layout full)" % (late, early))
        placed = {}
        for f in files:
            m = seq_rate_meta(f) if f in audios else metas[f]
            exact = (t0 - pos[f]) * fps
            placed[f] = (m, 0, int(round(exact)), exact)
        n = min(int((t1 - t0) * fps), *(placed[f][0]["duration_frames"] - placed[f][2] for f in files))
        if n < 1:
            raise GroupError("the common overlap is shorter than one frame")
        n_by_file = {f: n for f in files}
        report.append("multicam: %d frames (%.3f s) from the latest common start" % (n, float(n / fps)))
    else:
        t0 = min(pos[f] for f in files)
        placed = {}
        for f in files:
            m = seq_rate_meta(f) if f in audios else metas[f]
            exact = (pos[f] - t0) * fps
            placed[f] = (m, int(round(exact)), 0, exact)
        n_by_file = {f: None for f in files}
        report.append("full: every file at its own start, relative to the earliest")

    def put(f, track_kw, note):
        m, start, src_in, _ = placed[f]
        return seq.add_clip(m, start_frame=start, duration_frames=n_by_file[f], source_in_frame=src_in,
                            log_note=note, **track_kw)

    channels = {}                               # clip_id -> (channel, file channel count)
    track = 0
    for f in audios:                            # recorders first, one track per channel
        m = placed[f][0]
        for ch in range(1, max(1, m["audio_channels"]) + 1):
            track += 1
            c = put(f, {"video_track": 0, "audio_track": track}, "")
            channels[c.clip_id] = (ch, m["audio_channels"])
    for v, f in enumerate(angles, 1):
        m, _, _, exact = placed[f]
        what = "source in" if layout == "multicam" else "start"
        note = _residual_note(what, exact, placed[f][2] if layout == "multicam" else placed[f][1], fps)
        put(f, {"video_track": v, "audio_track": 0}, "; ".join([note] + flags.get(f, [])))
        for ch in range(1, m["audio_channels"] + 1):          # camera scratch, one track per channel
            track += 1
            c = put(f, {"video_track": 0, "audio_track": track}, "")
            channels[c.clip_id] = (ch, m["audio_channels"])
    for f in audios + angles:
        report.extend("  %s: %s" % (f, t) for t in flags.get(f, []))
        m, start, src_in, exact = placed[f]
        used = src_in if layout == "multicam" else start
        report.append("  %s: %s" % (f, _residual_note("source in" if layout == "multicam" else "start", exact, used,
                                                    fps)))
    seq._channels = channels                    # applied by to_element below
    return seq, report


def to_xml(seq):
    """seq.to_xml_string() with each audio clipitem's sourcetrack and channel type set to its own channel (the builder
    writes trackindex 1 and a stereo type for every audio clipitem)."""
    from xml.dom import minidom
    import xml.etree.ElementTree as ET
    root = seq.to_element()
    for ci in root.iter("clipitem"):
        cid = ci.get("id", "")
        if not cid.endswith("-audio") or cid[:-6] not in seq._channels:
            continue
        ch, nch = seq._channels[cid[:-6]]
        ci.find("sourcetrack/trackindex").text = str(ch)
        if nch != 2:
            ci.set("premiereChannelType", "mono")
    rough = ET.tostring(root, encoding="unicode")
    body = [l for l in minidom.parseString(rough).toprettyxml(indent="\t").splitlines()
            if l.strip() and not l.startswith("<?xml")]
    return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + "\n".join(body) + "\n"


def _why(e):
    """A short reason for a probe failure."""
    if isinstance(e, FileNotFoundError):
        return "file not found"
    text = (getattr(e, "stderr", None) or getattr(e, "strerror", None) or str(e) or "").strip()
    return (text.splitlines() or [type(e).__name__])[-1][:200]


def plan(table, probe, layout="multicam", include_unsure=False, name="Sync stack", tol_ms=50):
    """-> (groups, unplaced). groups: list of dicts {index, files, xml, report, error}. xml is None when refused."""
    tol_s = tol_ms / 1000
    edges, bad, warn, conflicts = select_edges(table, include_unsure, tol_s)
    comps = components(edges, bad)
    used = {f for c in comps for f in c}
    unplaced = sorted({p[k] for p in table["pairs"] for k in ("take", "ref")} - used)
    groups = []
    for i, files in enumerate(comps, 1):
        g = {"index": i, "files": files, "xml": None, "report": [w for k, w in warn if k[0] in files],
             "error": None, "conflicts": [t for k, t in conflicts if k[0] in files]}
        try:
            pos, unsure = resolve_positions(files, edges, bad, tol_s)
            flags = {f: ["placed from an unsure row"] for f in unsure}
            for k, t in conflicts:
                if k[0] in files:
                    for f in k:
                        flags.setdefault(f, []).append(t)
            metas = {}
            for f in files:
                try:
                    if _dataless(f):
                        raise GroupError("%s is an online-only cloud file (not downloaded). Download it first, "
                                         "then run again." % f)
                    metas[f] = probe(f)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
                    raise GroupError("cannot probe %s: %s" % (f, _why(e)))
            seq, rep = build_group(files, pos, metas, layout,
                                    name if len(comps) == 1 else "%s %d" % (name, i), flags)
            g["xml"] = to_xml(seq)
            g["report"] += g["conflicts"]
            g["report"] += rep
        except GroupError as e:
            g["error"] = str(e)
        groups.append(g)
    return groups, unplaced


def out_paths(out, n):
    if n == 1:
        return [out]
    root, ext = os.path.splitext(out)
    return ["%s-%d%s" % (root, i, ext) for i in range(1, n + 1)]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("table", help="offset table (sync.json)")
    ap.add_argument("out", help="output xmeml; with several overlap groups OUT-1.xml, OUT-2.xml, ...")
    ap.add_argument("--layout", choices=("multicam", "full"), default="multicam")
    ap.add_argument("--include-unsure", action="store_true", help="also use rows whose status is unsure")
    ap.add_argument("--name", default="Sync stack", help="sequence name (a group number is added when there "
                    "are several)")
    ap.add_argument("--tolerance-ms", type=float, default=50.0,
                    help="how far two rows may disagree before they contradict (default 50)")
    a = ap.parse_args(argv)
    try:
        table = sync_table.load(a.table)
    except (OSError, ValueError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    from media_probe import probe
    groups, unplaced = plan(table, probe, a.layout, a.include_unsure, a.name, a.tolerance_ms)
    if not groups:
        print("no usable rows: nothing to stack (locked rows with audio or hand basis%s)" %
              ("" if a.include_unsure else "; try --include-unsure"), file=sys.stderr)
        return 1
    paths = out_paths(a.out, len(groups))
    refuse_overwrite([a.table] + [f for g in groups for f in g["files"]] + unplaced, paths)
    failed = sum(1 for g in groups if g["conflicts"])
    for g, path in zip(groups, paths):
        print("group %d (%d files)" % (g["index"], len(g["files"])))
        for line in g["report"]:
            print("  " + line)
        if g["error"]:
            failed += 1
            print("  REFUSED: " + g["error"], file=sys.stderr)
            continue
        with open(path, "w", encoding="utf-8") as f:
            f.write(g["xml"])
        print("  wrote %s" % path)
    for f in unplaced:
        print("unplaced (no usable row): %s" % f)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
