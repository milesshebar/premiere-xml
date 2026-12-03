#!/usr/bin/env python3
"""Propose audio sync offsets between recordings (refs) and takes, and say plainly when it is not sure.

Audio sync proposes; a person confirms. A wrong "locked" is worse than no answer, so the thresholds below are
conservative and `unsure` is a normal answer. They are untested on real material (synthetic tests only, 2026).

Sign convention (shared offset table, scripts/sync_table.py): ref_t = take_t + offset_s. offset_s is the reference time
at which the take's first sample falls; negative means the take starts before the recording.

No numpy. The correlator is exact integer arithmetic on Python's C `decimal` module (see xcorr): ffmpeg decodes, the
rest is the standard library.
"""
import array
import decimal
import itertools
import math
import os
import re
import subprocess
import sys
from functools import lru_cache
from operator import sub

# ---- Tunable constants: every threshold, rate and default in one place (CLI flags override where sensible) ----
COARSE_SR = 2000           # Hz, whole-recording search rate (--coarse-sr)
REFINE_SR = 16000          # Hz, per-chunk refine rate (--refine-sr)
BAND = (150, 3000)         # Hz, band-pass before correlating (--band LO:HI); coarse clamps HI to 0.45 * rate
MIN_SCORE = 10.0           # robust sigmas: (peak - median) / (1.4826 * MAD) over the searched lags
MIN_SECOND_RATIO = 1.5     # best peak ncc / next best distinct peak ncc
MAX_HALVES_MS = 10.0       # chunk offsets (halves, or <= CHUNK_S chunks) must agree within this, max - min
MIN_NCC = 0.1              # normalized correlation floor, every chunk
CHUNK_S = 300.0            # longest chunk; the overlap is split in at least two (halves)
PROBE_S = 10.0             # seconds of the loudest part of each chunk that is correlated at REFINE_SR
COARSE_PROBE_S = 20.0      # seconds of the loudest part of the take correlated against the whole recording
MIN_OVERLAP_S = 8.0        # shorter overlaps are never proposed
REFINE_WINDOW_S = 0.25     # chunk refine searches the coarse offset +- this many seconds (room for drift)
SEED_WINDOW_S = 120.0      # clock/table seed narrows the search to seed +- this (--window)
EXCLUDE_S = 0.05           # peaks closer than this are one peak
NPEAKS = 6                 # coarse peaks kept
LEVEL_SPAN_S = 900.0       # seconds of each file measured to pick its loudest channel
SILENT_DB = -70.0          # channels below this are never tried
MAX_CHANNEL_TRIES = 3      # channel pairs tried per (ref, take) when nothing locks
BLOCK_LAGS = 1 << 19       # lags per correlation block: bounds memory
Q_SD, Q_MAX = 28, 127      # samples are scaled to this standard deviation and clipped to +-Q_MAX before correlating
SF_DATALESS = 0x40000000   # macOS st_flags: online-only (cloud) file, not on disk


class SyncError(RuntimeError):
    """A plain-language refusal (missing libmpdec, online-only file, unreadable audio)."""


# ---- exact correlation on libmpdec ----
def require_decimal():
    """Fail plainly (SyncError) unless Python's C `decimal` (libmpdec) is the one in use. The pure-Python fallback
    would take hours on real recordings."""
    try:
        import _decimal  # noqa: F401
    except ImportError:
        raise SyncError("audio_sync needs Python's C decimal module (libmpdec); this Python only has the slow "
                        "pure-Python one. Use a python3 built with it (python.org, Homebrew and most distros are).")
    if decimal.Decimal.__module__ != "decimal" or getattr(decimal, "__libmpdec_version__", None) is None:
        raise SyncError("audio_sync needs Python's C decimal module (libmpdec), which is not in use here.")


def xcorr(a, b, lags=None):
    """Exact full linear cross-correlation of integer sequences: c[k] = sum_i a[i+k] * b[i], terms outside either
    sequence count as 0. Returns (list of int, first_lag): c[j] is lag first_lag + j, running from -(len(b)-1) to
    len(a)-1, so first_lag = -(len(b)-1). A positive lag k means a lags b: b's start sits at a's index k.
    `lags=(lo, hi)` returns only those lags (inclusive), first_lag = lo.

    The trick (no FFT in the stdlib): write each sequence as the digits of one huge decimal number, W digits per
    sample, and multiply the two numbers once. A product of two such numbers is a convolution of the digit
    sequences, and libmpdec multiplies very large numbers with a number-theoretic transform (an exact FFT), so the
    cost is FFT-class and the answer has no rounding. Two details make it exact: (1) samples are shifted by OFF
    (the largest magnitude) so every digit group is non-negative; the shift is removed afterwards from running sums:
    sum (a+OFF)(b+OFF) = sum ab + OFF*sum a + OFF*sum b + OFF^2 * count, over the terms that overlap. (2) W is wide
    enough that no group carries into its neighbour: each group is at most (2*OFF)^2 * min(len) < 10^W.
    b is reversed so the convolution becomes a correlation."""
    require_decimal()
    la, lb = len(a), len(b)
    if la == 0 or lb == 0:
        raise ValueError("xcorr needs two non-empty sequences")
    j0, j1 = (0, la + lb - 2) if lags is None else (lags[0] + lb - 1, lags[1] + lb - 1)
    if j0 < 0 or j1 > la + lb - 2 or j0 > j1:
        raise ValueError("lags outside -(len(b)-1)..len(a)-1")
    off = max(max(a), -min(a), max(b), -min(b))
    if off == 0:
        return [0] * (j1 - j0 + 1), j0 - (lb - 1)
    width = len(str((2 * off) ** 2 * min(la, lb)))
    fmt = "%%0%dd" % width
    br = b[::-1]
    with decimal.localcontext() as ctx:
        ctx.prec, ctx.Emax, ctx.Emin = decimal.MAX_PREC, decimal.MAX_EMAX, decimal.MIN_EMIN
        # most significant group first, so the last sample is the lowest digit group
        da = decimal.Decimal("".join(map(fmt.__mod__, [v + off for v in reversed(a)])))
        db = decimal.Decimal("".join(map(fmt.__mod__, [v + off for v in reversed(br)])))
        text = str(da * db)
    m = la + lb - 1
    text = text.zfill(m * width)
    top = len(text)
    full = [int(text[top - (j + 1) * width: top - j * width]) for j in range(j0, j1 + 1)]
    pa = [0, *itertools.accumulate(a)]
    pb = [0, *itertools.accumulate(br)]
    o2 = off * off
    out = []
    mid0, mid1 = min(la, lb) - 1, max(la, lb) - 1       # in this range every j overlaps min(la, lb) terms
    for j in range(j0, j1 + 1):
        if mid0 <= j <= mid1:
            cnt = min(la, lb)
            if la >= lb:
                sa, sb = pa[j + 1] - pa[j + 1 - lb], pb[lb]
            else:
                sa, sb = pa[la], pb[j + 1] - pb[j + 1 - la]
        else:
            lo, hi = max(0, j - lb + 1), min(j, la - 1)
            cnt, sa, sb = hi - lo + 1, pa[hi + 1] - pa[lo], pb[j - lo + 1] - pb[j - hi]
        out.append(full[j - j0] - off * (sa + sb) - o2 * cnt)
    return out, j0 - (lb - 1)


# ---- ffmpeg: channels, levels, decode ----
def _check_local(path):
    st = os.stat(path)
    if getattr(st, "st_flags", 0) & SF_DATALESS:
        raise SyncError("%s is an online-only cloud file (not downloaded). Download it first, then run again." % path)


@lru_cache(maxsize=None)
def _streams(path):
    """Channel count of each audio stream, in stream order."""
    _check_local(path)
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=channels",
                        "-of", "csv=p=0", path], capture_output=True, text=True)
    if r.returncode:
        raise SyncError("ffprobe could not read %s: %s" % (path, r.stderr.strip()))
    return tuple(int(x) for x in r.stdout.split() if x.strip().isdigit())


def audio_channels(path):
    """Number of audio channels across all audio streams (a 4-stream mono MXF has 4)."""
    return sum(_streams(path))


def _locate(path, channel):
    """Global channel number (0.., across streams in stream order) -> (audio stream index, channel in that stream)."""
    for s, n in enumerate(_streams(path)):
        if channel < n:
            return s, channel
        channel -= n
    raise SyncError("%s has no channel %d" % (path, channel))


def channel_levels(path, start_s=0.0, dur_s=None):
    """RMS level in dB (-inf when silent) of every channel, numbered 0.. across all audio streams in stream order."""
    levels = []
    for s, n in enumerate(_streams(path)):
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-v", "info"]
        if start_s:
            cmd += ["-ss", repr(float(start_s))]
        cmd += ["-i", path]
        if dur_s is not None:
            cmd += ["-t", repr(float(dur_s))]
        cmd += ["-map", "0:a:%d" % s, "-af", "astats=metadata=0:reset=0", "-vn", "-f", "null", "-"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        got, ch = {}, None
        for line in r.stderr.splitlines():
            m = re.search(r"\] Channel: (\d+)", line)
            if m:
                ch = int(m.group(1)) - 1
            elif "] Overall" in line:
                ch = None
            m = re.search(r"\] RMS level dB: (\S+)", line)
            if m and ch is not None:
                got[ch] = float(m.group(1))
        levels += [got.get(c, float("-inf")) for c in range(n)]
    return levels


def loudest_channels(path, span_s=LEVEL_SPAN_S):
    """Channels worth trying, loudest first (silent ones left out)."""
    lv = channel_levels(path, dur_s=span_s)
    order = sorted((c for c, v in enumerate(lv) if v > SILENT_DB), key=lambda c: -lv[c])
    return order or [0]


def decode(path, sr, channel=None, start_s=0.0, dur_s=None, band=BAND):
    """Mono signed 16-bit samples (array('h')) at `sr` Hz of one channel (global numbering; None = the loudest),
    from start_s for dur_s seconds (None = to the end), band-passed to band=(lo_hz, hi_hz). hi is clamped to 0.45 * sr.
    Refuses an online-only (dataless) file."""
    _check_local(path)
    if channel is None:
        channel = loudest_channels(path)[0]
    s, c = _locate(path, channel)
    lo, hi = band
    hi = min(hi, 0.45 * sr)
    lo = min(lo, 0.5 * hi)
    af = "pan=mono|c0=c%d,highpass=f=%g,lowpass=f=%g" % (c, lo, hi)
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error"]
    if start_s:
        cmd += ["-ss", repr(float(start_s))]
    cmd += ["-i", path]
    if dur_s is not None:
        cmd += ["-t", repr(float(dur_s))]
    cmd += ["-map", "0:a:%d" % s, "-af", af, "-ar", str(int(sr)), "-ac", "1", "-f", "s16le", "-"]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode:
        raise SyncError("ffmpeg could not decode %s: %s" % (path, r.stderr.decode("utf-8", "replace").strip()))
    out = array.array("h")
    out.frombytes(r.stdout[:len(r.stdout) // 2 * 2])
    if sys.byteorder == "big":
        out.byteswap()
    return out


# ---- coarse search ----
def _scale(seq):
    step = max(1, len(seq) // 200000)
    s = seq[::step]
    sd = math.sqrt(sum(v * v for v in s) / len(s)) if len(s) else 0.0
    return Q_SD / sd if sd else 0.0


def _quant(seq, scale):
    return [max(-Q_MAX, min(Q_MAX, round(v * scale))) for v in seq]


def _top_peaks(vals, base, k, excl):
    """Up to k highest values with at least `excl` lags between them: [(value, lag)], best first."""
    work, out = list(vals), []
    for _ in range(k):
        if not work:
            break
        top = max(work)
        if top <= -2.0:
            break
        i = work.index(top)
        out.append((top, base + i))
        a, b = max(0, i - excl), min(len(work), i + excl + 1)
        work[a:b] = [-2.0] * (b - a)
    return out


def measure(ref, take, sr, guess_s=None, window_s=None, min_overlap_s=MIN_OVERLAP_S):
    """Where does `take` sit in `ref`? ref and take are int sample sequences at `sr` Hz. Searches every lag whose
    overlap is at least min_overlap_s (negative lags included: the take may start before ref), block by block so
    memory stays bounded; with guess_s and window_s only offsets within guess_s +- window_s seconds.

    Ranks lags by normalized cross-correlation (ncc: correlation over the overlap divided by the overlap's energies).
    Returns {"offset_s": ref_t = take_t + offset_s (table sign), "ncc": peak ncc, "score": (peak - median) /
    (1.4826 * MAD) of ncc over the searched lags, "second_ratio": peak ncc / best peak more than EXCLUDE_S away
    (999 when there is none), "overlap_s", "peaks": [(offset_s, ncc), ...] best first, "lags": lags searched}.
    offset_s is None when no lag has enough overlap."""
    require_decimal()
    lr, lt = len(ref), len(take)
    ov = int(max(1, min(min_overlap_s * sr, lt, lr)))
    lo, hi = -(lt - ov), lr - ov
    if guess_s is not None and window_s is not None:
        lo, hi = max(lo, math.ceil((guess_s - window_s) * sr)), min(hi, math.floor((guess_s + window_s) * sr))
    empty = {"offset_s": None, "ncc": 0.0, "score": 0.0, "second_ratio": 0.0, "overlap_s": 0.0, "peaks": [],
             "lags": 0}
    if lo > hi or lt == 0:
        return empty
    ts, rs = _scale(take), _scale(ref)
    if not ts or not rs:
        return empty                                      # silence
    tq = _quant(take, ts)
    pt = array.array("q", itertools.accumulate(itertools.chain([0], (v * v for v in tq))))
    n_lags = hi - lo + 1
    stride = 1 + n_lags // 300000
    sample, peaks = [], []
    excl = max(1, int(EXCLUDE_S * sr))
    for blo in range(lo, hi + 1, BLOCK_LAGS):
        bhi = min(blo + BLOCK_LAGS - 1, hi)
        n = bhi - blo + 1
        a0, a1 = max(0, blo), min(lr, bhi + lt)
        seg = [0] * max(0, -blo) + _quant(ref[a0:a1], rs) + [0] * max(0, bhi + lt - lr)
        raw, _ = xcorr(seg, tq, lags=(0, n - 1))
        ps = array.array("q", itertools.accumulate(itertools.chain([0], (v * v for v in seg))))
        er = list(map(sub, ps[lt:lt + n], ps[0:n]))       # reference energy under the take, per lag
        full0, full1 = max(blo, 0), min(bhi, lr - lt)     # lags where the whole take is inside the reference
        ncc = [None] * n                                  # None = partial overlap, done below
        if full0 <= full1:
            inv = 1.0 / math.sqrt(pt[lt]) if pt[lt] else 0.0
            i0, i1 = full0 - blo, full1 - blo + 1
            ncc[i0:i1] = [c * inv / math.sqrt(e) if e > 0 else 0.0 for c, e in zip(raw[i0:i1], er[i0:i1])]
        for i, c in enumerate(ncc):
            if c is None:                                 # partial overlap at either end
                k = blo + i
                et = pt[min(lt, lr - k)] - pt[max(0, -k)]
                e = er[i]
                ncc[i] = raw[i] / math.sqrt(e * et) if e > 0 and et > 0 else 0.0
        sample += ncc[::stride]
        peaks += _top_peaks(ncc, blo, NPEAKS, excl)
    sample.sort()
    med = sample[len(sample) // 2]
    mad = sorted(abs(v - med) for v in sample)[len(sample) // 2]
    peaks.sort(reverse=True)
    best, lag0 = peaks[0]
    second = next((v for v, lag in peaks[1:] if abs(lag - lag0) > excl), None)
    ratio = 999.0 if second is None or second <= 0 else min(999.0, best / second)
    kk = lag0
    return {"offset_s": lag0 / sr, "ncc": best, "score": (best - med) / (1.4826 * mad) if mad > 0 else 0.0,
            "second_ratio": ratio, "overlap_s": (min(lt, lr - kk) - max(0, -kk)) / sr,
            "peaks": [(lag / sr, v) for v, lag in peaks], "lags": n_lags}


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Propose audio sync offsets between recordings and takes.")
    ap.add_argument("--ref", nargs="+", required=True, help="recordings (the reference timeline)")
    ap.add_argument("--take", nargs="+", required=True, help="clips to place on the recordings")
    ap.add_argument("--out", required=True, help="offset table to write (JSON)")
    ap.parse_args(argv)
    sys.exit("audio_sync: the search pipeline is not built yet; the importable API is (xcorr, decode, measure)")


if __name__ == "__main__":
    main()
