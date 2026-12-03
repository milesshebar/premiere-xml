#!/usr/bin/env python3
"""The offset table the sync tools share (audio_sync.py writes it, hand_sync.py and others read or add to it).

Sign convention: ref_t = take_t + offset_s. offset_s is the reference time at which the take's first sample falls.
Negative is allowed (the take starts before the recording does). Example: a take whose first sample lands 12.5 s into
the recorder file has offset_s = 12.5, so take time 3.0 s is reference time 15.5 s.

Files are keyed by their full path, never the basename. A row is (take, ref, basis); there is at most one per key.

    {"version": 1, "pairs": [{"take": "/media/camA.mov", "ref": "/media/rec1.wav", "offset_s": 12.5,
      "status": "locked", "basis": ["audio"], "score": 118.0, "ncc": 0.31, "second_ratio": 21.8, "halves_ms": 1.2,
      "overlap_s": 240.0, "ref_channel": 0, "take_channel": 2, "note": ""}]}

status: locked, unsure, rejected (note says why) or none. basis: a non-empty list of audio, hand, clock, seed.
Measurement fields (score .. drift_ppm, channels, chunks) are null when not measured, e.g. on hand rows. audio_sync
adds drift_ppm (offset change along the take, ppm) and chunks (per-probe t_s, offset_s, score, ncc).
Audio sync proposes; a person confirms.
"""
import argparse
import json
import math
import os
import sys

VERSION = 1
STATUSES = ("locked", "unsure", "rejected", "none")
BASES = ("audio", "hand", "clock", "seed")
NUMBERS = ("score", "ncc", "second_ratio", "halves_ms", "overlap_s", "drift_ppm")
CHANNELS = ("ref_channel", "take_channel")
FIELDS = ("take", "ref", "offset_s", "status", "basis") + NUMBERS + CHANNELS + ("chunks", "note")


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def new_pair(take, ref, offset_s, status, basis, **fields):
    """A row dict with every field present. Unmeasured fields are None, note is ''."""
    extra = set(fields) - set(FIELDS)
    if extra:
        raise ValueError("unknown pair field(s): " + ", ".join(sorted(extra)))
    row = {k: None for k in FIELDS}
    row["note"] = ""
    row.update(fields)
    row.update(take=take, ref=ref, offset_s=offset_s, status=status, basis=list(basis))
    return row


def _key(p):
    return (p["take"], p["ref"], tuple(sorted(p["basis"])))


def validate(table):
    """Raise ValueError with a plain message if the table breaks the schema. Returns the table."""
    if not isinstance(table, dict) or table.get("version") != VERSION:
        raise ValueError("offset table: version must be %d" % VERSION)
    pairs = table.get("pairs")
    if not isinstance(pairs, list):
        raise ValueError("offset table: pairs must be a list")
    seen = set()
    for i, p in enumerate(pairs):
        where = "pair %d" % i
        if not isinstance(p, dict):
            raise ValueError(where + ": not an object")
        extra = set(p) - set(FIELDS)
        if extra:
            raise ValueError("%s: unknown field(s): %s" % (where, ", ".join(sorted(extra))))
        for k in ("take", "ref"):
            if not isinstance(p.get(k), str) or not os.path.isabs(p[k]):
                raise ValueError("%s: %s must be an absolute path, got %r" % (where, k, p.get(k)))
        if p.get("status") not in STATUSES:
            raise ValueError("%s: unknown status %r (use %s)" % (where, p.get("status"), ", ".join(STATUSES)))
        b = p.get("basis")
        if not isinstance(b, list) or not b or any(x not in BASES for x in b):
            raise ValueError("%s: basis must be a non-empty list of %s, got %r" % (where, ", ".join(BASES), b))
        off = p.get("offset_s")
        if p["status"] in ("locked", "unsure") and not _num(off):
            raise ValueError("%s: offset_s must be a finite number for a %s row" % (where, p["status"]))
        if off is not None and not _num(off):
            raise ValueError("%s: offset_s must be a finite number or null" % where)
        for k in NUMBERS:
            if p.get(k) is not None and not _num(p[k]):
                raise ValueError("%s: %s must be a finite number or null" % (where, k))
        for k in CHANNELS:
            v = p.get(k)
            if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 0):
                raise ValueError("%s: %s must be a channel number or null" % (where, k))
        ch = p.get("chunks")
        if ch is not None and (not isinstance(ch, list) or not all(
                isinstance(c, dict) and all(_num(v) for v in c.values()) for c in ch)):
            raise ValueError("%s: chunks must be null or a list of {t_s, offset_s, score, ncc} numbers" % where)
        if not isinstance(p.get("note", ""), str):
            raise ValueError("%s: note must be text" % where)
        if p["status"] == "rejected" and not (p.get("note") or "").strip():
            raise ValueError("%s: a rejected row must say why in note" % where)
        if _key(p) in seen:
            raise ValueError("%s: duplicate row for take %s, ref %s, basis %s" % (where, p["take"], p["ref"], b))
        seen.add(_key(p))
    return table


def load(path):
    with open(path, encoding="utf-8") as f:
        return validate(json.load(f))


def dump(table, path):
    """Validate, then write sorted, stable JSON. Refuses to overwrite a take or ref file the table lists."""
    validate(table)
    here = os.path.realpath(path)
    for p in table["pairs"]:
        if here in (os.path.realpath(p["take"]), os.path.realpath(p["ref"])):
            raise ValueError("refusing to write the table over %s, which it lists as media" % path)
    out = {"version": VERSION, "pairs": sorted(table["pairs"], key=_key)}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, sort_keys=True)
        f.write("\n")


def merge(*tables):
    """One table from several. A later table's row replaces an earlier one with the same (take, ref, basis)."""
    rows = {}
    for t in tables:
        for p in validate(t)["pairs"]:
            rows[_key(p)] = p
    return validate({"version": VERSION, "pairs": list(rows.values())})


def pairs_for(table, take=None, ref=None, status=None):
    """Rows matching every given filter. status may be one status or a tuple of them."""
    want = (status,) if isinstance(status, str) else status
    return [p for p in table["pairs"] if (take is None or p["take"] == take) and (ref is None or p["ref"] == ref)
            and (want is None or p["status"] in want)]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check an offset table (the file the sync tools share).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="validate TABLE and print how many rows have each status")
    c.add_argument("table")
    a = ap.parse_args(argv)
    try:
        t = load(a.table)
    except (OSError, ValueError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    print(", ".join("%s %d" % (s, len(pairs_for(t, status=s))) for s in STATUSES))
    return 0


if __name__ == "__main__":
    sys.exit(main())
