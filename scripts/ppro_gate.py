#!/usr/bin/env python3
"""Codec-gate a media tree for Premiere BEFORE generating XML that links to it.

Scan pass (default): ffprobe every video container under ROOT, report files whose
video/audio codecs Premiere can't import (AV1, MPEG-4 Part 2, VP8/9, Opus, 10-bit
H.264, animated GIF...). Fix pass (--fix): move each original into z_source/<subdir>/
(mirroring the tree; an existing backup is never overwritten: the new one gets " (2)"...)
and repair IN PLACE at the ORIGINAL filename so existing XML pathurls stay valid. A repair is
written to a temporary file, checked, and only then swapped in; on any failure the original
stays where it was and the run exits 1. Nothing existing is overwritten:
  - .gif        -> poster-frame .png (original tucked away; refused if that .png exists)
  - .webm       -> tucked away only (delete the reference or re-source; no fake mp4)
  - everything else -> libx264 -crf 18 -pix_fmt yuv420p + AAC 192k, +faststart

Usage:
    python ppro_gate.py ROOT                 # scan, write ROOT/.ppro_bad.json
    python ppro_gate.py ROOT --fix           # repair everything found by the scan
    python ppro_gate.py ROOT --skip-prefix z_ --workers 4

Run as a script file, not a heredoc (multiprocessing needs a real __main__ module).
"""
import sys, os, glob, json, argparse, subprocess, shutil, tempfile
from multiprocessing import Pool

OKV = {"h264", "hevc", "prores", "mjpeg", "png", "dvvideo", "dnxhd"}
OKA = {"aac", "mp3", "pcm_s16le", "pcm_s24le", None}
BADPIX = ("10le", "10be", "12le", "12be")  # 10/12-bit variants Premiere chokes on in H.264
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".gif", ".avi")

ROOT = ""  # set per-process via Pool initializer (macOS spawn re-imports this module)


def _init_worker(root):
    global ROOT
    ROOT = root


def codecs(p):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "stream=codec_type,codec_name,pix_fmt", "-of", "json", p],
                           capture_output=True, text=True, timeout=60)
        st = json.loads(r.stdout).get("streams", [])
        v = [s for s in st if s.get("codec_type") == "video"]
        a = [s for s in st if s.get("codec_type") == "audio"]
        return (p, v[0].get("codec_name") if v else None,
                (v[0].get("pix_fmt") or "") if v else "",
                a[0].get("codec_name") if a else None)
    except Exception as e:
        return (p, "ERR", "", str(e))


def is_bad(v, pix, a):
    if v == "ERR":
        return True
    if v not in OKV or a not in OKA:
        return True
    if v == "h264" and any(t in pix for t in BADPIX):
        return True
    return False


def unique_path(path):
    """path itself, or path with " (2)", " (3)"... before the extension: never an existing file."""
    if not os.path.lexists(path):
        return path
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.lexists(f"{stem} ({n}){ext}"):
        n += 1
    return f"{stem} ({n}){ext}"


def fix(item):
    """Repair one file. The original is never overwritten or lost: it stays in place until a validated replacement
    exists, then moves to a backup name no earlier backup uses; any failure leaves it where it was."""
    rel, v, pix, a = item
    src = os.path.join(ROOT, rel)
    sub, base = os.path.dirname(rel), os.path.basename(rel)
    stem, ext = os.path.splitext(base)
    zdir = os.path.join(ROOT, "z_source", sub)
    is_gif = ext.lower() == ".gif"
    tmp = None   # an exclusive temp file this call created (mkstemp), the only thing it ever deletes
    zpath = None
    try:
        if not os.path.isfile(src):
            return ("FAIL", rel, "not found (already repaired? re-run the scan)")
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(src), prefix=f".{stem}.ppro_gate-",
                                   suffix=".png" if is_gif else ext)
        os.close(fd)
        if is_gif:
            png = os.path.join(os.path.dirname(src), stem + ".png")
            if os.path.lexists(png):
                return ("FAIL", rel, f"{stem}.png already exists; not overwriting it")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-frames:v", "1", tmp],   # -y: our own temp
                           check=True, timeout=120)
            if not os.path.getsize(tmp):
                raise RuntimeError("empty poster frame")
            os.link(tmp, png)   # fails rather than overwrite a PNG that appeared meanwhile
            os.makedirs(zdir, exist_ok=True)
            zpath = unique_path(os.path.join(zdir, base))
            shutil.move(src, zpath)
            return ("OK-gif->png", rel)
        if ext.lower() == ".webm":
            os.makedirs(zdir, exist_ok=True)
            zpath = unique_path(os.path.join(zdir, base))
            shutil.move(src, zpath)
            return ("OK-webm-tucked", rel)
        mov = ["-movflags", "+faststart"] if ext.lower() in (".mp4", ".mov", ".m4v") else []
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src,   # -y overwrites only our own temp
                        "-c:v", "libx264", "-preset", "fast", "-crf", "18",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k"] + mov + [tmp],
                       check=True, timeout=7200)
        _, v2, pix2, a2 = codecs(tmp)
        if is_bad(v2, pix2, a2):
            raise RuntimeError(f"transcode did not validate: {v2} {pix2} {a2}")
        os.makedirs(zdir, exist_ok=True)
        zpath = unique_path(os.path.join(zdir, base))
        shutil.move(src, zpath)          # the original, kept under a name no earlier backup uses
        os.replace(tmp, src)             # the validated repair, at the original filename
        return ("OK-transcoded", rel)
    except Exception as e:
        if zpath and os.path.exists(zpath) and not os.path.exists(src):
            shutil.move(zpath, src)      # put the original back
        return ("FAIL", rel, str(e)[:160])
    finally:
        if tmp and os.path.lexists(tmp):
            os.unlink(tmp)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--fix", action="store_true")
    ap.add_argument("--skip-prefix", action="append", default=None)
    ap.add_argument("--workers", type=int, default=None)
    a = ap.parse_args()
    ROOT = os.path.abspath(a.root)
    skips = a.skip_prefix if a.skip_prefix else ["z_"]
    bad_json = os.path.join(ROOT, ".ppro_bad.json")

    if a.fix:
        bad = json.load(open(bad_json))
        failed = 0
        with Pool(a.workers or 4, initializer=_init_worker, initargs=(ROOT,)) as pool:
            for r in pool.imap_unordered(fix, bad):
                print(*r, flush=True)
                failed += r[0] == "FAIL"
        print(f"GATE FIX DONE ({len(bad)} items, {failed} failed) — re-run scan to verify")
        sys.exit(1 if failed else 0)
    else:
        files = []
        for p in sorted(glob.glob(os.path.join(ROOT, "**", "*"), recursive=True)):
            if not os.path.isfile(p) or not p.lower().endswith(VIDEO_EXT):
                continue
            rel = os.path.relpath(p, ROOT)
            if any(seg.startswith(pref) for seg in rel.split(os.sep)[:-1] for pref in skips):
                continue
            files.append(p)
        with Pool(a.workers or 10) as pool:
            out = pool.map(codecs, files)
        from collections import Counter
        cv, ca, bad = Counter(), Counter(), []
        for p, v, pix, aud in out:
            cv[v] += 1
            ca[aud] += 1
            if is_bad(v, pix, aud):
                bad.append((os.path.relpath(p, ROOT), v, pix, aud))
        print("video codecs:", dict(cv))
        print("audio codecs:", dict(ca))
        print(f"needs repair: {len(bad)}")
        for b in bad[:30]:
            print("  ", b)
        json.dump(bad, open(bad_json, "w"))
        print(f"wrote {bad_json}" + ("  -> run again with --fix" if bad else ""))
