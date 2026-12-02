#!/usr/bin/env python3
"""Build a grouped selects/stringout timeline from a probed media tree.

Every file appears once, full length, grouped by subdirectory, with a gap between
groups and a distinct label color + log note per group — the "everything in the pool
on one timeline" deliverable an editor scrubs to make selects.

Usage:
    python build_stringout.py ROOT --out SEQ.xml
        [--probe-cache PATH]        default ROOT/.probe_cache.json (from probe_tree.py)
        [--path-map LOCAL=DELIVERY] rewrite clip paths (media was copied to a share
                                    mounted elsewhere on the editor's machine)
        [--order d1,d2,...]         explicit group order (default: sorted subdirs);
                                    subdirs not listed are appended sorted
        [--titles PATH.json]        {"subdir": "DISPLAY TITLE", ...}
        [--split-on-prefix DIR]     also split DIR into one group per filename prefix
                                    before the first "__" (collections named
                                    <concept>__<source>__<time>.mp4) (repeatable)
        [--gap-min 3] [--still-sec 10] [--timebase 24] [--ntsc]
        [--width 1920] [--height 1080] [--name SEQNAME]

Files directly under ROOT form the first group (titled after ROOT; key "." in --titles/--order).
Skips z_* dirs, audio-only files, and probe errors. Requires a probe cache — run
probe_tree.py first (and codec-gate with ppro_gate.py BEFORE building: the XML will
import fine and still show per-clip "unsupported format" if media isn't Premiere-safe).
"""
import sys, os, json, re, argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fcp7_builder import FCP7Sequence, refuse_overwrite

COLORS = ["Rose", "Mango", "Yellow", "Lavender", "Caribbean",
          "Forest", "Iris", "Violet", "Cerulean", "Magenta"]

ap = argparse.ArgumentParser()
ap.add_argument("root")
ap.add_argument("--out", required=True)
ap.add_argument("--probe-cache", default=None)
ap.add_argument("--path-map", default=None, help="LOCALPREFIX=DELIVERYPREFIX")
ap.add_argument("--order", default=None, help="comma-separated subdir order")
ap.add_argument("--titles", default=None, help="json file: subdir -> display title")
ap.add_argument("--split-on-prefix", action="append", default=[])
ap.add_argument("--exclude", action="append", default=[], help="subdir to leave off the timeline (repeatable)")
ap.add_argument("--gap-min", type=float, default=3.0)
ap.add_argument("--still-sec", type=float, default=10.0)
ap.add_argument("--timebase", type=int, default=24)
ap.add_argument("--ntsc", action="store_true")
ap.add_argument("--width", type=int, default=1920)
ap.add_argument("--height", type=int, default=1080)
ap.add_argument("--name", default=None)
a = ap.parse_args()

root = os.path.abspath(a.root)
cache = a.probe_cache or os.path.join(root, ".probe_cache.json")
refuse_overwrite([cache, a.titles], [a.out])
probe = json.load(open(cache))
titles = json.load(open(a.titles)) if a.titles else {}
pmap = a.path_map.split("=", 1) if a.path_map else None
seq_name = a.name or os.path.splitext(os.path.basename(a.out))[0]
GAP = int(a.gap_min * 60 * a.timebase)
STILL = int(a.still_sec * a.timebase)

# bucket usable clips by immediate subdir
by_sec = {}
for p, m in probe.items():
    if "error" in m or m.get("is_audio_only"):
        continue
    sec = os.path.relpath(os.path.dirname(p), root)   # "." = files directly under ROOT: their own first group
    if any(seg.startswith("z_") for seg in sec.split(os.sep)):
        continue
    if sec in a.exclude:
        continue
    by_sec.setdefault(sec, []).append(m)

order = [s.strip() for s in a.order.split(",")] if a.order else []
order += [s for s in sorted(by_sec, key=lambda s: (s != ".", s)) if s not in order]

groups = []
for sec in order:
    items = by_sec.get(sec)
    if not items:
        continue
    if sec in a.split_on_prefix:
        concepts = {}
        for m in items:
            concepts.setdefault(m["name"].split("__", 1)[0], []).append(m)
        base = titles.get(sec, sec.upper())
        for c in sorted(concepts):
            groups.append((f"{base} — {c.replace('_', ' ').upper()}",
                           sorted(concepts[c], key=lambda m: m["name"].lower())))
    else:
        default = os.path.basename(root.rstrip(os.sep)) if sec == "." else sec
        groups.append((titles.get(sec, default.replace("_", " ").upper()),
                       sorted(items, key=lambda m: m["name"].lower())))

seq = FCP7Sequence(name=seq_name, timebase=a.timebase, ntsc=a.ntsc,
                   width=a.width, height=a.height)
name2group = {}
t = 0
for gi, (title, items) in enumerate(groups):
    for m in items:
        m = dict(m)
        if pmap and m["path"].startswith(pmap[0]):
            m["path"] = pmap[1] + m["path"][len(pmap[0]):]
        dur = STILL if m["is_still"] else None
        clip = seq.add_clip(m, start_frame=t, duration_frames=dur,
                            audio_track=0 if m.get("audio_channels", 0) == 0 else 1,
                            log_note=title)
        t = clip.seq_end   # the builder may shorten a mixed-rate clip to what the file allows: abut the next one
        name2group[m["name"]] = gi
    t += GAP

xml = seq.to_xml_string()

# inject a label color per group (label2 is the color Premiere displays)
def inject(mo):
    block, name = mo.group(0), mo.group(1)
    gi = name2group.get(name)
    if gi is None or "<labels>" in block:
        return block
    col = COLORS[gi % len(COLORS)]
    return block.replace(f"<name>{name}</name>",
                         f"<name>{name}</name><labels><label2>{col}</label2></labels>", 1)

xml = re.sub(r"<clipitem[^>]*>.*?<name>([^<]+)</name>", inject, xml, flags=re.S)

os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
open(a.out, "w").write(xml)
n = sum(len(i) for _, i in groups)
print(f"groups={len(groups)} clips={n} timeline={t / a.timebase / 3600:.1f}h -> {a.out}")
