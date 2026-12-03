#!/usr/bin/env python3
"""Propose audio sync offsets between recordings (refs) and takes, and say plainly when it is not sure.

Audio sync proposes; a person confirms. A wrong "locked" is worse than no answer, so the thresholds below are
conservative and `unsure` is a normal answer. They were set from a private validation set of real recordings
(2026) and are not a guarantee.

Sign convention (shared offset table, scripts/sync_table.py): ref_t = take_t + offset_s. offset_s is the reference time
at which the take's first sample falls; negative means the take starts before the recording.

No numpy. The correlator is exact integer arithmetic on Python's C `decimal` module (see xcorr): ffmpeg decodes, the
rest is the standard library.
"""
import array
import decimal
import fnmatch
import itertools
import json
import math
import os
import re
import struct
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from fractions import Fraction
from functools import lru_cache
from operator import mul, sub

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sync_table  # noqa: E402

# ---- Tunable constants: every threshold, rate and default in one place (CLI flags override where sensible) ----
# Evidence: a private validation set of real recordings (phone clips and pro cameras against lav and recorder files),
# 2026. No false locks on that set. "Unchanged" means kept after being tested, not just assumed.
COARSE_SR = 2000           # Hz, whole-recording search rate; a higher rate was tested and was worse
REFINE_SR = 16000          # Hz, per-chunk check rate; finer than the 1 ms the table is good for
BAND = (150, 3000)         # Hz, band-pass; speech band, not varied in validation. Coarse clamps HI to 0.45 * rate
MIN_SCORE = 10.0           # coarse robust sigmas (peak - median) / (1.4826 * MAD); just above unrelated pairs
CHUNK_MIN_SCORE = 6.0      # the same score in the narrow chunk window: just above chunks at wrong offsets
MIN_SECOND_RATIO = 1.5     # best peak ncc / next distinct peak ncc; validated unchanged
MAX_HALVES_MS = 40.0       # chunk offsets agree within this (about a frame): phone audio against a lav can
#                            disagree by tens of ms between chunks, wrong locks by hundreds
MIN_NCC = 0.06             # per-chunk normalized correlation floor: just above wrong-offset chunks; true phone-to-lav
#                            chunks can be low
CHUNK_S = 300.0            # longest chunk; the overlap is split in at least two (halves)
PROBE_S = 10.0             # seconds of the loudest part of each chunk checked; longer probes were no better
COARSE_PROBE_S = 20.0      # seconds of the loudest part of the take correlated against the whole recording
MIN_OVERLAP_S = 8.0        # shorter overlaps are never proposed (two probes of 4 s are the least that can disagree)
REFINE_WINDOW_S = 0.25     # chunk check searches the coarse offset +- this (room for drift and coarse error)
SEED_WINDOW_S = 120.0      # clock/table seed narrows the search to seed +- this (--window): clocks sit seconds off
EXCLUDE_S = 0.05           # peaks closer than this are one peak (an echo within 50 ms belongs to the main peak)
NPEAKS = 6                 # coarse peaks kept (only the best is verified; the rest set the second-peak ratio)
LEVEL_SPAN_S = 900.0       # seconds of each file measured to pick its loudest channel (bounds ffmpeg time)
SILENT_DB = -70.0          # channels below this are never tried
MAX_CHANNEL_TRIES = 3      # channel pairs tried per (ref, take) when nothing locks (bounds run time)
BLOCK_LAGS = 1 << 19       # lags per correlation block: bounds memory (about 270 MB on a 60 minute recording)
Q_SD, Q_MAX = 28, 127      # samples are scaled to this std and clipped to +-Q_MAX: small digit groups, fast multiply
COARSE_PROBES = 2          # loudest-first parts of the take tried against the whole recording when nothing shows
REL_TOL_S = 0.1            # two refs with a known relative offset: a take's two locks must agree within this
SAME_RECORDER_TOL_S = 1.0  # locks in two refs of one device further apart than this are "sequential files"
CLASH_TOL_S = 1.0          # clips of one device overlapping more than this on one ref conflict
SEED_WIDE_FACTOR = 5       # a seeded lock's second peak is looked for within seed +- this many windows
REF_CACHE_ENTRIES = 3      # decoded coarse recordings kept in memory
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
    """RMS level in dB (-inf when silent) of every channel, numbered 0.. across all audio streams in stream order.
    One ffmpeg pass over the file measures every stream (large camera files interleave audio with picture, so each
    extra pass reads most of the file again)."""
    streams = _streams(path)
    if not streams:
        return []
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-v", "info"]
    if start_s:
        cmd += ["-ss", repr(float(start_s))]
    if dur_s is not None:
        cmd += ["-t", repr(float(dur_s))]
    cmd += ["-i", path, "-filter_complex",
            ";".join("[0:a:%d]astats=metadata=0:reset=0[o%d]" % (s, s) for s in range(len(streams)))]
    for s in range(len(streams)):
        cmd += ["-map", "[o%d]" % s, "-vn", "-dn", "-sn", "-f", "null", "-"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    got, stream, ch = {}, None, None
    for line in r.stderr.splitlines():
        m = re.search(r"Parsed_astats_(\d+) @ \S+\] (.*)", line)     # the instance number is the stream's
        if not m:
            continue
        stream, text = int(m.group(1)), m.group(2)
        if text.startswith("Channel: "):
            ch = int(text.split()[1]) - 1
        elif text.startswith("Overall"):
            ch = None
        elif text.startswith("RMS level dB: ") and ch is not None:
            got[(stream, ch)] = float(text.split()[-1])
    return [got.get((s, c), float("-inf")) for s, n in enumerate(streams) for c in range(n)]


@lru_cache(maxsize=None)
def loudest_channels(path, span_s=LEVEL_SPAN_S):
    """Channels worth trying, loudest first (silent ones left out)."""
    lv = channel_levels(path, dur_s=span_s)
    order = sorted((c for c, v in enumerate(lv) if v > SILENT_DB), key=lambda c: -lv[c])
    return order or [0]


def _output_args(channel_c, stream, sr, band):
    """ffmpeg options for one mono band-passed s16le output of channel `channel_c` of audio stream `stream`."""
    lo, hi = band
    hi = min(hi, 0.45 * sr)
    lo = min(lo, 0.5 * hi)
    af = "pan=mono|c0=c%d,highpass=f=%g,lowpass=f=%g" % (channel_c, lo, hi)
    return ["-map", "0:a:%d" % stream, "-vn", "-dn", "-sn", "-af", af, "-ar", str(int(sr)), "-ac", "1",
            "-f", "s16le"]


def _input_args(path, start_s, dur_s):
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error"]
    if start_s:
        cmd += ["-ss", repr(float(start_s))]                # input seeking: jump, don't read up to it
    if dur_s is not None:
        cmd += ["-t", repr(float(dur_s))]
    return cmd + ["-i", path]


def _from_bytes(raw):
    out = array.array("h")
    out.frombytes(raw[:len(raw) // 2 * 2])
    if sys.byteorder == "big":
        out.byteswap()
    return out


def decode(path, sr, channel=None, start_s=0.0, dur_s=None, band=BAND):
    """Mono signed 16-bit samples (array('h')) at `sr` Hz of one channel (global numbering; None = the loudest),
    from start_s for dur_s seconds (None = to the end), band-passed to band=(lo_hz, hi_hz). hi is clamped to 0.45 * sr.
    Reads only that span (input seeking) and skips picture. Refuses an online-only (dataless) file."""
    _check_local(path)
    if channel is None:
        channel = loudest_channels(path)[0]
    s, c = _locate(path, channel)
    r = subprocess.run(_input_args(path, start_s, dur_s) + _output_args(c, s, sr, band) + ["-"], capture_output=True)
    if r.returncode:
        raise SyncError("ffmpeg could not decode %s: %s" % (path, r.stderr.decode("utf-8", "replace").strip()))
    return _from_bytes(r.stdout)


def decode_files(path, sr, channels, out_dir, start_s=0.0, dur_s=None, band=BAND):
    """Decode several channels in ONE ffmpeg pass (a large camera file is read once, not once per channel), each to
    its own raw s16le file in out_dir. Returns {channel: file path}."""
    _check_local(path)
    cmd = _input_args(path, start_s, dur_s)
    files = {}
    for ch in channels:
        s, c = _locate(path, ch)
        files[ch] = os.path.join(out_dir, "ch%d.raw" % ch)
        cmd += _output_args(c, s, sr, band) + ["-y", files[ch]]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode:
        raise SyncError("ffmpeg could not decode %s: %s" % (path, r.stderr.decode("utf-8", "replace").strip()))
    return files


def decode_many(path, sr, channels, start_s=0.0, dur_s=None, band=BAND):
    """{channel: array('h')} for several channels from one ffmpeg pass (see decode_files)."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="audio_sync_") as d:
        files = decode_files(path, sr, channels, d, start_s, dur_s, band)
        return {ch: _read_raw(f) for ch, f in files.items()}


def _read_raw(path):
    with open(path, "rb") as f:
        return _from_bytes(f.read())


class Coarse:
    """The run's coarse decodes. Every file is decoded once, all the channels that may be tried in one ffmpeg pass,
    into raw files in a temporary directory that close() always removes; a few arrays are kept in memory."""

    def __init__(self, opt):
        import tempfile
        self.opt = opt
        self.tmp = tempfile.TemporaryDirectory(prefix="audio_sync_")
        self.files, self.mem, self.n = {}, {}, 0

    def close(self):
        self.tmp.cleanup()

    def release(self, path):
        """Forget a file whose last pair is done: delete its raw files now (about 14 MB per channel-hour)."""
        for key in [k for k in self.files if k[0] == path]:
            self.mem.pop(key, None)
            try:
                os.remove(self.files.pop(key))
            except OSError:
                pass

    def get(self, path, ch, wanted=()):
        """Coarse samples of channel `ch`; the first touch of a file decodes `wanted` too, in the same pass."""
        if (path, ch) not in self.files:
            todo = [c for c in dict.fromkeys([ch, *wanted]) if (path, c) not in self.files]
            self.n += 1
            d = os.path.join(self.tmp.name, str(self.n))
            os.mkdir(d)
            for c, f in decode_files(path, self.opt.coarse_sr, todo, d, band=self.opt.band).items():
                self.files[(path, c)] = f
        if (path, ch) in self.mem:
            self.mem[(path, ch)] = self.mem.pop((path, ch))          # most recently used last
        else:
            self.mem[(path, ch)] = _read_raw(self.files[(path, ch)])
            while len(self.mem) > REF_CACHE_ENTRIES:
                self.mem.pop(next(iter(self.mem)))
        return self.mem[(path, ch)]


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


# ---- clocks: BWF bext / iXML (RIFF, RF64, BW64), embedded timecode, creation time ----
def read_riff(path):
    """Small RIFF/RF64/BW64 walker (never reads the audio): {"sample_rate", "time_reference" (samples, from bext),
    "ixml" (text or None)}. Keys are None when absent; {} when the file is not a RIFF/WAVE file."""
    out = {"sample_rate": None, "time_reference": None, "ixml": None}
    with open(path, "rb") as f:
        head = f.read(12)
        if len(head) < 12 or head[:4] not in (b"RIFF", b"RF64", b"BW64") or head[8:12] != b"WAVE":
            return {}
        size = os.fstat(f.fileno()).st_size
        big = {}                                            # RF64 ds64: real sizes of chunks marked 0xFFFFFFFF
        pos = 12
        while pos + 8 <= size:
            f.seek(pos)
            cid, n = struct.unpack("<4sI", f.read(8))
            if n == 0xFFFFFFFF:
                n = big.get(cid, 0)
            body = pos + 8
            if cid == b"ds64":
                d = f.read(min(n, 28))
                if len(d) >= 28:
                    riff_sz, data_sz, _cnt, table = struct.unpack("<QQQI", d[:28])
                    big[b"data"] = data_sz
                    for i in range(table):
                        e = f.read(12)
                        if len(e) == 12:
                            big[e[:4]] = struct.unpack("<Q", e[4:])[0]
            elif cid == b"fmt ":
                d = f.read(min(n, 16))
                if len(d) >= 8:
                    out["sample_rate"] = struct.unpack("<I", d[4:8])[0]
            elif cid == b"bext":
                d = f.read(min(n, 346))
                if len(d) >= 346:
                    lo, hi = struct.unpack("<II", d[338:346])
                    out["time_reference"] = (hi << 32) | lo
            elif cid.lower() == b"ixml":
                out["ixml"] = f.read(min(n, 1 << 20)).decode("utf-8", "replace").strip("\x00 \r\n\t")
            pos = body + n + (n & 1)
    return out


def _ixml_start(ixml, rate):
    """Seconds since midnight from iXML TIMESTAMP_* or BWF_TIME_REFERENCE_* tags, or None."""
    try:
        root = ET.fromstring(ixml)
    except ET.ParseError:
        return None

    def num(tag):
        e = root.find(".//" + tag)
        return int(e.text) if e is not None and e.text and e.text.strip().isdigit() else None

    for hi, lo in (("TIMESTAMP_SAMPLES_SINCE_MIDNIGHT_HI", "TIMESTAMP_SAMPLES_SINCE_MIDNIGHT_LO"),
                   ("BWF_TIME_REFERENCE_HIGH", "BWF_TIME_REFERENCE_LOW")):
        h, lw = num(hi), num(lo)
        if lw is not None:
            sr = num("TIMESTAMP_SAMPLE_RATE") or rate
            if sr and ((h or 0) << 32 | lw) > 0:
                return ((h or 0) << 32 | lw) / sr
    return None


def timecode_seconds(tc, rate):
    """Real seconds since midnight of an HH:MM:SS:FF (or HH:MM:SS;FF drop-frame) timecode at frame rate `rate`
    (a Fraction such as 30000/1001). Frames are counted, then divided by the true rate, so 29.97 timecode comes out
    in real seconds, not in label seconds."""
    m = re.fullmatch(r"(\d+):(\d+):(\d+)([:;.,])(\d+)", tc.strip())
    if not m or not rate:
        return None
    h, mi, sec, sep, fr = int(m[1]), int(m[2]), int(m[3]), m[4], int(m[5])
    nominal = round(rate)
    frames = (h * 3600 + mi * 60 + sec) * nominal + fr
    if sep in ";,":                                         # drop frame: 2 labels per minute (4 at 60), not every 10th
        total_min = h * 60 + mi
        frames -= (2 if nominal <= 30 else 4) * (total_min - total_min // 10)
    return float(frames / rate)


@lru_cache(maxsize=None)
def clock_info(path):
    """{"start": seconds since midnight on the file's own clock or None, "kind": "bwf"/"ixml"/"timecode",
    "created": epoch seconds or None}."""
    _check_local(path)                              # before any header read or ffprobe can start a download
    info = {"start": None, "kind": None, "created": None}
    try:
        riff = read_riff(path)
    except OSError:
        riff = {}
    if riff.get("time_reference") and riff.get("sample_rate"):
        info["start"], info["kind"] = riff["time_reference"] / riff["sample_rate"], "bwf"
    elif riff.get("ixml"):
        t = _ixml_start(riff["ixml"], riff.get("sample_rate"))
        if t:
            info["start"], info["kind"] = t, "ixml"
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format_tags=creation_time,timecode:stream_tags=timecode:stream=codec_type,r_frame_rate",
                        "-of", "json", path], capture_output=True, text=True)
    try:
        j = json.loads(r.stdout or "{}")
    except ValueError:
        j = {}
    tags = j.get("format", {}).get("tags", {})
    ct = tags.get("creation_time")
    if ct:
        try:
            import datetime
            info["created"] = datetime.datetime.fromisoformat(ct.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    if info["start"] is None:
        tc = tags.get("timecode") or next((s["tags"]["timecode"] for s in j.get("streams", [])
                                           if s.get("tags", {}).get("timecode")), None)
        rate = None
        for s in j.get("streams", []):
            if s.get("codec_type") == "video" and s.get("r_frame_rate", "0/0") not in ("0/0", "0"):
                try:
                    rate = Fraction(s["r_frame_rate"])
                except (ValueError, ZeroDivisionError):
                    pass
                break
        t = timecode_seconds(tc, rate) if tc and rate else None
        if t is not None:
            info["start"], info["kind"] = t, "timecode"
    return info


def seed_guesses(take, ref, seed_rows):
    """[(offset_s, label)] best first: the seed table's row for this pair, then clocks (timecode / BWF), then
    creation time. A seed only narrows the search. Clock seeds are times of day without a date: a difference of more
    than 12 hours is read as the other side of midnight, so a recording spanning midnight needs a table seed."""
    out = []
    for p in seed_rows:
        if os.path.realpath(p["take"]) == os.path.realpath(take) and os.path.realpath(p["ref"]) == \
                os.path.realpath(ref) and p["status"] in ("locked", "unsure") and p["offset_s"] is not None:
            out.append((p["offset_s"], "table"))
    try:
        ct, cr = clock_info(take), clock_info(ref)
    except OSError:
        return out
    if ct["start"] is not None and cr["start"] is not None:
        d = ct["start"] - cr["start"]
        d = (d + 43200) % 86400 - 43200      # clocks are times of day: take the nearer side of midnight
        out.append((d, "%s/%s clock" % (ct["kind"], cr["kind"])))
    if ct["created"] is not None and cr["created"] is not None:
        out.append((ct["created"] - cr["created"], "creation time"))
    return out


# ---- finding one pair ----
class Opts:
    """Run settings; defaults are the module constants (so tests and callers can override one at a time)."""
    def __init__(self, **kw):
        self.__dict__.update(
            coarse_sr=COARSE_SR, refine_sr=REFINE_SR, band=BAND, min_score=MIN_SCORE,
            chunk_min_score=CHUNK_MIN_SCORE, min_second_ratio=MIN_SECOND_RATIO,
            max_halves_ms=MAX_HALVES_MS, min_ncc=MIN_NCC, chunk_s=CHUNK_S, probe_s=PROBE_S,
            coarse_probe_s=COARSE_PROBE_S, min_overlap_s=MIN_OVERLAP_S, refine_window_s=REFINE_WINDOW_S,
            window_s=SEED_WINDOW_S, take_channel=None, ref_channel=None, same_device="none", devices=(), quiet=False)
        for k in kw:
            if k not in self.__dict__:
                raise TypeError("unknown option %s" % k)
        self.__dict__.update(kw)


def _log(opt, msg):
    if not opt.quiet:
        print(msg, file=sys.stderr, flush=True)


def _energy(samples, sr):
    """Energy of each whole second."""
    return [sum(map(mul, s, s)) for s in (samples[i:i + sr] for i in range(0, len(samples) - sr + 1, sr))]


def _loudest_window(bins, lo, hi, n, skip=()):
    """Start second of the n-second window with the most energy inside [lo, hi), avoiding `skip` seconds."""
    if hi - lo <= n:
        return lo
    best, best_i = -1.0, lo
    for i in range(lo, hi - n + 1):
        e = sum(bins[i + j] for j in range(n) if (i + j) not in skip) if skip else sum(bins[i:i + n])
        if e > best:
            best, best_i = e, i
    return best_i


def _median(v):
    v = sorted(v)
    return v[len(v) // 2] if len(v) % 2 else (v[len(v) // 2 - 1] + v[len(v) // 2]) / 2


def _blank(note):
    return {"status": "none", "offset_s": None, "score": None, "ncc": None, "second_ratio": None, "halves_ms": None,
            "overlap_s": None, "drift_ppm": None, "chunks": None, "note": note}


def _verify(opt, ref_path, ref_ch, take_path, take_ch, off, tbins, take_dur, ref_dur):
    """Check a coarse offset with probes spread over the whole overlap, at the refine rate. Returns
    (chunks, overlap_s, problems)."""
    a, b = max(0.0, -off), min(take_dur, ref_dur - off)
    overlap = b - a
    if overlap < opt.min_overlap_s:
        return [], max(0.0, overlap), ["overlap %.1f s is shorter than %.1f s" % (max(0.0, overlap), opt.min_overlap_s)]
    n = max(2, math.ceil(overlap / opt.chunk_s))
    L = overlap / n
    chunks, problems = [], []
    w = opt.refine_window_s
    for i in range(n):
        c0, c1 = a + i * L, a + (i + 1) * L
        p = max(1, int(min(opt.probe_s, c1 - c0)))
        # The first chunk's probe is taken from its first half and the last chunk's from its last half, so the
        # probes are far apart and drift shows.
        r0, r1 = c0, c1
        if n > 1 and i == 0:
            r1 = c0 + (c1 - c0) / 2
        elif n > 1 and i == n - 1:
            r0 = c0 + (c1 - c0) / 2
        lo, hi = math.ceil(r0), min(len(tbins), math.floor(r1))
        if hi - lo < p:
            lo, hi = math.ceil(c0), min(len(tbins), math.floor(c1))
            t0 = float(_loudest_window(tbins, lo, hi, p)) if (hi - lo >= p and n == 1) else (
                c1 - p if i == n - 1 and n > 1 else c0)
        else:
            t0 = float(_loudest_window(tbins, lo, hi, p))
        probe = decode(take_path, opt.refine_sr, take_ch, t0, p, opt.band)
        rs = max(0.0, t0 + off - w - 0.1)
        seg = decode(ref_path, opt.refine_sr, ref_ch, rs, t0 + off + p + w + 0.1 - rs, opt.band)
        m = measure(seg, probe, opt.refine_sr, guess_s=t0 + off - rs, window_s=w, min_overlap_s=0.8 * p)
        if m["offset_s"] is None:
            problems.append("chunk %d/%d has no overlap to measure" % (i + 1, n))
            continue
        chunks.append({"t_s": round(t0 + p / 2, 3), "offset_s": round(rs + m["offset_s"] - t0, 6),
                       "score": round(m["score"], 1), "ncc": round(m["ncc"], 3)})
        if m["score"] < opt.chunk_min_score or m["ncc"] < opt.min_ncc:
            problems.append("chunk %d/%d (take %.0f s) does not confirm: score %.1f, ncc %.2f"
                            % (i + 1, n, t0, m["score"], m["ncc"]))
    return chunks, overlap, problems


def _judge(opt, coarse, off, chunks, overlap, problems):
    """Row stats and status from a coarse result and its chunk checks."""
    row = _blank("")
    row.update(score=round(coarse["score"], 1), ncc=round(coarse["ncc"], 3),
               second_ratio=round(coarse["second_ratio"], 1), overlap_s=round(overlap, 1), chunks=chunks or None)
    probs = list(problems)
    if chunks:
        offs = [c["offset_s"] for c in chunks]
        row["offset_s"] = round(_median(offs), 4)
        row["halves_ms"] = round((max(offs) - min(offs)) * 1000, 2)
        row["ncc"] = min(c["ncc"] for c in chunks)
        if len(chunks) > 1:
            ts = [c["t_s"] for c in chunks]
            tm, om = sum(ts) / len(ts), sum(offs) / len(offs)
            den = sum((t - tm) ** 2 for t in ts)
            row["drift_ppm"] = round(sum((t - tm) * (o - om) for t, o in zip(ts, offs)) / den * 1e6, 1) if den else 0.0
        if row["halves_ms"] > opt.max_halves_ms:
            probs.append("chunk offsets disagree by %.1f ms (limit %.0f); drift about %+.0f ppm"
                         % (row["halves_ms"], opt.max_halves_ms, row["drift_ppm"] or 0))
    else:
        row["offset_s"] = round(off, 4)
    if coarse["second_ratio"] < opt.min_second_ratio:
        probs.append("second peak too close (ratio %.2f, need %.1f)" % (coarse["second_ratio"], opt.min_second_ratio))
    row["status"] = "locked" if not probs and chunks else "unsure"
    row["note"] = "; ".join(probs)
    return row


def _widen(opt, ref_c, probe, sr, guess, m, min_ov):
    """A seeded search sees only its window, so its score and second peak would be flattering. Look for competing
    peaks over seed +- SEED_WIDE_FACTOR windows: the same peak takes the wider score and ratio; a better peak
    elsewhere makes the ratio below 1 (so the lock fails)."""
    wide = measure(ref_c, probe, sr, guess, SEED_WIDE_FACTOR * opt.window_s, min_ov)
    if wide["offset_s"] is None:
        return
    if abs(wide["offset_s"] - m["offset_s"]) <= EXCLUDE_S:
        m["score"], m["second_ratio"] = wide["score"], wide["second_ratio"]
    elif wide["ncc"] > 0:
        m["second_ratio"] = min(m["second_ratio"], m["ncc"] / wide["ncc"])


def _coarse_attempt(opt, ref_c, take_c, tbins, ref_path, ref_ch, take_path, take_ch, guess):
    """One coarse search (guess = seed offset or None for every lag) plus verification of its best peak."""
    sr = opt.coarse_sr
    take_dur, ref_dur = len(take_c) / sr, len(ref_c) / sr
    n = max(1, int(min(opt.coarse_probe_s, take_dur)))
    used, best = set(), None
    for _ in range(COARSE_PROBES):
        ps = _loudest_window(tbins, 0, len(tbins), n, used)
        if ps in used:
            break
        used.update(range(ps, ps + n))
        probe = take_c[ps * sr:(ps + n) * sr]
        m = measure(ref_c, probe, sr, None if guess is None else guess + ps,
                    None if guess is None else opt.window_s, min(opt.min_overlap_s, n))
        if m["offset_s"] is None:
            continue
        m["probe_start"] = ps
        if guess is not None:
            _widen(opt, ref_c, probe, sr, guess + ps, m, min(opt.min_overlap_s, n))
        if best is None or m["score"] > best["score"]:
            best = m
        if m["score"] >= opt.min_score:
            break
    if best is None:
        return _blank("no lag with %.0f s of overlap" % opt.min_overlap_s)
    off = best["offset_s"] - best["probe_start"]
    if best["score"] < opt.min_score:
        row = _blank("no clear peak (score %.1f, need %.0f)" % (best["score"], opt.min_score))
        row.update(score=round(best["score"], 1), ncc=round(best["ncc"], 3),
                   second_ratio=round(best["second_ratio"], 1), overlap_s=round(best["overlap_s"], 1))
        return row
    chunks, overlap, problems = _verify(opt, ref_path, ref_ch, take_path, take_ch, off, tbins, take_dur, ref_dur)
    return _judge(opt, best, off, chunks, overlap, problems)


def find_offset(ref_path, take_path, opt, seed_rows=(), cache=None):
    """Offset row fields (status, offset_s, stats, note, channels) for one take on one ref. Tries the loudest channel
    of each file, then the next ones if nothing locks; tries seeds (table, clocks) first, then every lag."""
    if cache is None:                                       # a standalone call owns its temporary files
        cache = Coarse(opt)
        try:
            return find_offset(ref_path, take_path, opt, seed_rows, cache)
        finally:
            cache.close()
    ref_chs = [opt.ref_channel] if opt.ref_channel is not None else loudest_channels(ref_path)
    take_chs = [opt.take_channel] if opt.take_channel is not None else loudest_channels(take_path)
    combos = [(r, t) for r, t in sorted(itertools.product(ref_chs, take_chs),
                                        key=lambda rt: (ref_chs.index(rt[0]) + take_chs.index(rt[1]), rt))]
    seeds = seed_guesses(take_path, ref_path, seed_rows)
    best = None
    for rc, tc in combos[:MAX_CHANNEL_TRIES]:
        ref_c = cache.get(ref_path, rc, ref_chs[:MAX_CHANNEL_TRIES])
        take_c = cache.get(take_path, tc, take_chs[:MAX_CHANNEL_TRIES])
        tbins = _energy(take_c, opt.coarse_sr)
        if len(take_c) / opt.coarse_sr < opt.min_overlap_s:
            row = _blank("take is shorter than %.0f s" % opt.min_overlap_s)
        else:
            row, tried = None, []
            for guess, label in seeds:
                r = _coarse_attempt(opt, ref_c, take_c, tbins, ref_path, rc, take_path, tc, guess)
                if r["status"] == "locked":
                    gap = abs(r["offset_s"] - guess)
                    r["note"] = ("%s seed narrowed the search (seed %+.3f s from the audio offset)"
                                 % (label, guess - r["offset_s"])) if gap else "%s seed narrowed the search" % label
                    row = r
                    break
                tried.append(label)
            if row is None:
                row = _coarse_attempt(opt, ref_c, take_c, tbins, ref_path, rc, take_path, tc, None)
                if tried:
                    row["note"] = ("%s seed window did not lock; full search used. " % ", ".join(tried)
                                   + row["note"]).strip()
        row.update(ref_channel=rc, take_channel=tc, _take_dur=len(take_c) / opt.coarse_sr)
        if best is None or (row["status"] == "locked") or (best["status"] != "locked" and
                                                           (row["score"] or 0) > (best["score"] or 0)):
            best = row
        if row["status"] == "locked":
            break
    if best["status"] != "locked" and len(combos) > 1:
        best["note"] = (best["note"] + " [channel pairs ref/take tried: %s]" % ", ".join(
            "%d/%d" % c for c in combos[:MAX_CHANNEL_TRIES])).strip()
    return best


# ---- a whole run ----
def _reject(row, why):
    row["status"] = "rejected"
    row["note"] = (row["note"] + "; " if row["note"] else "") + why


def _locked(rows):
    return [r for r in rows if r["status"] == "locked"]


def _device(path, devices, same_device):
    """Device name for a file: the first --device NAME=GLOB (fnmatch on the full path) that matches, else the
    folder when same_device is "folder", else None (nothing is assumed about unnamed files)."""
    for name, pat in devices:
        if fnmatch.fnmatchcase(path, pat):
            return name
    return "folder:" + os.path.dirname(path) if same_device == "folder" else None


def check_run(rows, durations, seed_rows, devices=(), same_device="none"):
    """Physical consistency across a run; rejects locks (in place) that cannot all be true.
    1. Two refs with a known relative offset (a locked seed row take=B, ref=A) must agree: a take locked to both
       must sit at the same place on each.
    The next two run only for files declared as one device (--device NAME=GLOB, or --same-device folder):
    2. One recorder cannot be in two sequential recordings: a take locked into two refs of one device at offsets more
       than SAME_RECORDER_TOL_S apart is rejected.
    3. Two clips of one device cannot overlap: takes of one device that lock onto the same ref overlapping by more
       than CLASH_TOL_S conflict (both are rejected: a wrong lock is worse than none)."""
    by_take, by_ref = {}, {}
    for r in _locked(rows):
        by_take.setdefault(r["take"], []).append(r)
        by_ref.setdefault(r["ref"], []).append(r)
    real = os.path.realpath
    rel = {(real(p["take"]), real(p["ref"])): p["offset_s"] for p in seed_rows
           if p["status"] == "locked" and p["offset_s"] is not None}
    for rs in by_take.values():
        for x, y in itertools.permutations(rs, 2):
            r = rel.get((real(y["ref"]), real(x["ref"])))       # x.ref_t = y.ref_t + r
            if r is not None and x["status"] == y["status"] == "locked" \
                    and abs(x["offset_s"] - (y["offset_s"] + r)) > REL_TOL_S:
                why = ("disagrees with the known offset between %s and %s by %.3f s"
                       % (os.path.basename(x["ref"]), os.path.basename(y["ref"]),
                          x["offset_s"] - (y["offset_s"] + r)))
                _reject(x, why)
                _reject(y, why)

    def dev(path):
        return _device(path, devices, same_device)

    for rs in by_take.values():
        for x, y in itertools.combinations(_locked(rs), 2):
            if dev(x["ref"]) is not None and dev(x["ref"]) == dev(y["ref"]) and \
                    abs(x["offset_s"] - y["offset_s"]) > SAME_RECORDER_TOL_S:
                why = ("locks into both %s and %s, declared as one device (%s), which look like sequential "
                       "recordings; a take cannot be in both" % (os.path.basename(x["ref"]),
                                                                os.path.basename(y["ref"]), dev(x["ref"])))
                _reject(x, why)
                _reject(y, why)
    for rs in by_ref.values():
        for x, y in itertools.combinations(_locked(rs), 2):
            if x["take"] == y["take"] or dev(x["take"]) is None or dev(x["take"]) != dev(y["take"]):
                continue
            lo = max(x["offset_s"], y["offset_s"])
            hi = min(x["offset_s"] + durations.get(x["take"], 0), y["offset_s"] + durations.get(y["take"], 0))
            if hi - lo > CLASH_TOL_S:
                for u, v in ((x, y), (y, x)):
                    _reject(u, "overlaps %s by %.1f s on the recording, but both are clips of one device (%s)"
                            % (os.path.basename(v["take"]), hi - lo, dev(x["take"])))
    return rows


def run(refs, takes, seed=None, opt=None):
    """Offset table (sync_table format) for every take on every ref. `seed` is a loaded table or None."""
    require_decimal()
    opt = opt or Opts()
    refs, takes = [os.path.abspath(p) for p in refs], [os.path.abspath(p) for p in takes]
    seed_rows = seed["pairs"] if seed else []
    rows, durations, cache, k = [], {}, Coarse(opt), 0
    left = {}
    for t in takes:
        left[t] = left.get(t, 0) + len(refs)
    total = len(refs) * len(takes)
    try:
        for ref in refs:                          # refs outer: each recording is decoded once, not once per take
            for take in takes:
                k += 1
                try:
                    if os.path.realpath(take) == os.path.realpath(ref):
                        _log(opt, "[%d/%d] skipped: %s is both a take and a recording" % (k, total, take))
                        continue
                    t0 = time.time()
                    try:
                        res = find_offset(ref, take, opt, seed_rows, cache)
                    except (SyncError, OSError) as e:
                        res = _blank(str(e))
                        res["status"] = "rejected"
                    durations[take] = res.pop("_take_dur", durations.get(take, 0.0))
                    fields = {k2: res.get(k2) for k2 in ("score", "ncc", "second_ratio", "halves_ms", "overlap_s",
                                                         "drift_ppm", "chunks", "ref_channel", "take_channel", "note")}
                    rows.append(sync_table.new_pair(take, ref, res["offset_s"], res["status"], ["audio"], **fields))
                    _log(opt, "[%d/%d] %s on %s: %s%s (%.0f s)" % (
                        k, total, os.path.basename(take), os.path.basename(ref), res["status"],
                        "" if res["offset_s"] is None else " %+.3f s" % res["offset_s"], time.time() - t0))
                finally:
                    left[take] -= 1
                    if not left[take]:
                        cache.release(take)       # no remaining pair needs this take's decodes
            cache.release(ref)
    finally:
        cache.close()                             # temporary decodes are always removed
    check_run(rows, durations, seed_rows, opt.devices, opt.same_device)
    order = {p: i for i, p in enumerate(dict.fromkeys(takes))}
    rank = {p: i for i, p in enumerate(dict.fromkeys(refs))}
    rows.sort(key=lambda r: (order[r["take"]], rank[r["ref"]]))          # output order: takes, then refs, as given
    return {"version": sync_table.VERSION, "pairs": rows}


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(
        description="Propose where each take sits on each recording by audio cross-correlation. Writes an offset "
                    "table (ref_t = take_t + offset_s). Audio sync proposes; a person confirms. Exit 1 if any take "
                    "is not locked.")
    ap.add_argument("--ref", nargs="+", required=True, metavar="REC", help="recordings (the reference timeline)")
    ap.add_argument("--take", nargs="+", required=True, metavar="CLIP", help="clips to place on the recordings")
    ap.add_argument("--out", required=True, help="offset table to write (JSON, scripts/sync_table.py format)")
    ap.add_argument("--seed", help="offset table whose rows (or the files' clocks) narrow the search; a seed that "
                                   "fails falls back to the full search and the row's note says so")
    ap.add_argument("--window", type=float, default=SEED_WINDOW_S, help="seed window in seconds (default %(default)s)")
    ap.add_argument("--channel", default="auto", help="take channel: auto (loudest first, then the next) or N, "
                    "counted across all audio streams from 0")
    ap.add_argument("--ref-channel", default="auto", help="same, for the recordings")
    ap.add_argument("--band", default="%d:%d" % BAND, help="band-pass LO:HI Hz (default %(default)s)")
    ap.add_argument("--coarse-sr", type=int, default=COARSE_SR, help="search rate in Hz (default %(default)s)")
    ap.add_argument("--refine-sr", type=int, default=REFINE_SR, help="chunk check rate in Hz (default %(default)s)")
    ap.add_argument("--min-score", type=float, default=MIN_SCORE,
                    help="robust peak score to lock (default %(default)s)")
    ap.add_argument("--chunk-min-score", type=float, default=CHUNK_MIN_SCORE,
                    help="robust score each chunk check needs (default %(default)s)")
    ap.add_argument("--min-second-ratio", type=float, default=MIN_SECOND_RATIO,
                    help="best peak over second peak (default %(default)s)")
    ap.add_argument("--max-halves-ms", type=float, default=MAX_HALVES_MS,
                    help="chunk offsets must agree within this (default %(default)s)")
    ap.add_argument("--min-ncc", type=float, default=MIN_NCC, help="normalized correlation floor (default %(default)s)")
    ap.add_argument("--device", action="append", default=[], metavar="NAME=GLOB",
                    help="declare files (fnmatch on the full path) as one device; repeatable. The attractor checks "
                         "(one recorder cannot be in two sequential files; two clips of one device cannot overlap) "
                         "run only for declared devices")
    ap.add_argument("--same-device", choices=("folder", "none"), default="none",
                    help="shorthand: treat each folder as one device (default none; wrong when several recorders "
                         "or cameras share a folder)")
    a = ap.parse_args(argv)
    try:
        lo, hi = (float(x) for x in a.band.split(":"))
        chans = [None if c == "auto" else int(c) for c in (a.channel, a.ref_channel)]
        devices = [tuple(d.split("=", 1)) for d in a.device]
        if any(len(d) != 2 or not d[0] or not d[1] for d in devices):
            raise ValueError
    except ValueError:
        ap.error("--band is LO:HI in Hz; --channel and --ref-channel are auto or a number; --device is NAME=GLOB")
    from fcp7_builder import refuse_overwrite
    refuse_overwrite(a.ref + a.take + [a.seed], [a.out])
    import signal
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))      # so `finally` removes the temporary decodes
    try:
        require_decimal()
        seed = sync_table.load(a.seed) if a.seed else None
        opt = Opts(coarse_sr=a.coarse_sr, refine_sr=a.refine_sr, band=(lo, hi), min_score=a.min_score,
                   chunk_min_score=a.chunk_min_score,
                   min_second_ratio=a.min_second_ratio, max_halves_ms=a.max_halves_ms, min_ncc=a.min_ncc,
                   window_s=a.window, take_channel=chans[0], ref_channel=chans[1], same_device=a.same_device,
                   devices=devices)
        table = run(a.ref, a.take, seed, opt)
        sync_table.dump(table, a.out)
    except (SyncError, ValueError, OSError) as e:
        sys.exit("audio_sync: %s" % e)
    unlocked = [t for t in dict.fromkeys(os.path.abspath(t) for t in a.take)
                if not sync_table.pairs_for(table, take=t, status="locked")]
    for st in sync_table.STATUSES:
        n = len(sync_table.pairs_for(table, status=st))
        if n:
            print("%s: %d" % (st, n), file=sys.stderr)
    for t in unlocked:
        print("not locked: %s" % t, file=sys.stderr)
    print("wrote %s; audio sync proposes, a person confirms" % a.out, file=sys.stderr)
    return 1 if unlocked else 0


if __name__ == "__main__":
    sys.exit(main())
