#!/usr/bin/env python3
"""Probe every media file under a root directory (parallel) into a JSON cache.

Usage:
    python probe_tree.py ROOT [--out CACHE.json] [--skip-prefix z_] [--workers 10]

The cache maps absolute path -> media_probe.probe() dict (or {"error": ...}).
Downstream consumers: build_stringout.py, ppro_gate.py.
Run as a script file, not a heredoc (multiprocessing needs a real __main__ module).
"""
import sys, os, glob, json, argparse
from multiprocessing import Pool

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from media_probe import probe
from fcp7_builder import refuse_overwrite  # noqa: E402

EXT = {".mp4", ".mov", ".mxf", ".m4v", ".webm", ".jpg", ".jpeg", ".png", ".gif", ".tif", ".tiff", ".wav", ".m4a", ".mp3"}


def collect(root, skip_prefixes):
    files = []
    for p in sorted(glob.glob(os.path.join(root, "**", "*"), recursive=True)):
        if not os.path.isfile(p) or os.path.splitext(p)[1].lower() not in EXT:
            continue
        rel = os.path.relpath(p, root)
        parts = rel.split(os.sep)
        if any(seg.startswith(pref) for seg in parts[:-1] for pref in skip_prefixes):
            continue
        if "/.thumbs/" in p or parts[-1].startswith("."):
            continue
        files.append(p)
    return files


def do(p):
    try:
        return (p, probe(p))
    except Exception as e:
        return (p, {"error": str(e)})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--out", default=None, help="cache path (default ROOT/.probe_cache.json)")
    ap.add_argument("--skip-prefix", action="append", default=None,
                    help="skip dirs whose name starts with this (repeatable; default z_)")
    ap.add_argument("--workers", type=int, default=10)
    a = ap.parse_args()
    root = os.path.abspath(a.root)
    out_path = a.out or os.path.join(root, ".probe_cache.json")
    skips = a.skip_prefix if a.skip_prefix else ["z_"]

    files = collect(root, skips)
    refuse_overwrite(files, [out_path])   # the cache must never land on a media file
    with Pool(a.workers) as pool:
        out = dict(pool.map(do, files))
    json.dump(out, open(out_path, "w"))
    errs = [p for p, m in out.items() if "error" in m]
    print(f"probed {len(out)} files -> {out_path} ({len(errs)} errors)")
    for p in errs[:10]:
        print("ERR", os.path.relpath(p, root), out[p]["error"][:80])
