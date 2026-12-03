#!/usr/bin/env python3
"""Measure whether the stacked picture and recorder audio in an xmeml actually line up (Python stdlib + ffmpeg).

For every video clipitem, take its own audio (the camera file's loudest channel) and every recorder audio clipitem
from a DIFFERENT file that overlaps it in time. For each pair, cut --windows windows spread evenly across the whole
overlap (not one stretch near the head), work out from the XML which source time each clip plays at each timeline
time, decode both, cross-correlate (audio_sync.py's correlator), and report the residual lag, a score and a verdict.

SIGN: lag is positive when the recorder's sound plays LATER on the timeline than the same sound in the picture's own
audio, so the recorder clip must move EARLIER by the lag to line up. Negative means the recorder plays it earlier.
A recorder placed 2 frames late reads +2 frames. Lags are in milliseconds and frames at the sequence rate.

A camera far from the sound source hears everything late (sound travels ~0.3 m per ms), so against a recorder next
to the talker the pair reads NEGATIVE by 0.1-0.4 s. That is reported as measured, never corrected: it is physics, not
a sync error, and the verdict will say fail. Judge it against what the camera was doing.

Verdicts per pair:
  pass          every measured window is within --max-frames of 0 (default 1 frame at the sequence rate).
  fail          a measured window is further off than that, or the windows disagree with each other by more than
                that (drift, or one false peak): both are listed as such. Exit 1.
  unmeasurable  no proof either way: missing media, no audio, silent audio, too little overlap, a speed change the
                tool does not model, a clip edge inside a transition, or windows too weak or too few to trust (a
                window needs a clear correlation peak; more than half of the windows must measure). Never a pass.
Exit codes: 1 if any pair fails; else 3 if any pair is unmeasurable or no pair was found (nothing was proven);
else 0. An unmeasurable pair therefore never makes the run look green. 2 is a usage error (argparse); an XML that
cannot be read exits with a message (status 1, no traceback).
Audio sync proposes and a person confirms. Phone files' audio can sit up to ~140 ms off their own picture, so a
phone camera pair that fails by that much may be the phone, not the edit.
Needs ffmpeg/ffprobe and scripts/audio_sync.py. Reads the XML and media; writes only --json, if given.
"""
import argparse
import json
import math
import os
import statistics
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fcp7_builder import pathurl_to_path, refuse_overwrite  # noqa: E402

TICKS = 254016000000  # Premiere ticks per second
SR = 16000            # decode rate: 62 us per sample, far finer than a frame
# A window is the same kind of local measurement as audio_sync.py's chunk check (a narrow search around the as-placed
# offset), so its thresholds are audio_sync's, imported where they are used, so the two tools cannot drift apart:
# audio_sync.CHUNK_MIN_SCORE, audio_sync.MIN_NCC and audio_sync.MIN_SECOND_RATIO.
MIN_OVERLAP_S = 2.0   # overlap shorter than this is not measured


def fps_of(rate):
    tb = int(rate.findtext('timebase'))
    return tb * 1000 / 1001 if rate.findtext('ntsc') == 'TRUE' else float(tb)


def parse_pairs(root):
    """-> (seq_fps, [pair dicts]); a pair is one video clipitem and one overlapping recorder audio clipitem."""
    seq = root.find('.//sequence')
    sfps = fps_of(seq.find('rate'))
    paths = {}
    for f in root.iter('file'):
        if f.find('pathurl') is not None:
            paths[f.get('id')] = pathurl_to_path(f.findtext('pathurl'))

    def item(ci, track, kind):
        fid = ci.find('file').get('id') if ci.find('file') is not None else None
        crate = fps_of(ci.find('rate')) if ci.find('rate') is not None else sfps
        if ci.findtext('pproTicksIn'):
            src0 = int(ci.findtext('pproTicksIn')) / TICKS
        else:
            src0 = int(ci.findtext('in', '0')) / crate
        st = ci.findtext('sourcetrack/trackindex')
        if ci.findtext('pproTicksOut') and ci.findtext('pproTicksIn'):
            src_len = (int(ci.findtext('pproTicksOut')) - int(ci.findtext('pproTicksIn'))) / TICKS
        else:
            src_len = (int(ci.findtext('out', '0')) - int(ci.findtext('in', '0'))) / crate
        return dict(kind=kind, track=track, id=ci.get('id'), name=ci.findtext('name', ''), file=fid,
                    path=paths.get(fid), start=int(ci.findtext('start')), end=int(ci.findtext('end')),
                    src0=src0, src_len=src_len,
                    remap=ci.find(".//effect[effectid='timeremap']") is not None,
                    channel=int(st) - 1 if st else None, enabled=ci.findtext('enabled', 'TRUE') != 'FALSE')

    vids, auds = [], []
    for kind, bucket in (('video', vids), ('audio', auds)):
        for ti, tr in enumerate(seq.findall(f'media/{kind}/track'), 1):
            if tr.findtext('enabled', 'TRUE') == 'FALSE':
                continue
            for ci in tr.findall('clipitem'):
                it = item(ci, ti, kind)
                if it['enabled']:
                    bucket.append(it)
    pairs = []
    for v in vids:
        for a in auds:
            if v['file'] == a['file'] or (v['path'] and v['path'] == a['path']):
                continue  # the picture's own audio, not a second recorder
            lo, hi = max(v['start'], a['start']), min(v['end'], a['end'])
            if hi > lo:
                pairs.append(dict(cam=v, rec=a, lo=lo, hi=hi))
    return sfps, pairs


def window_starts(lo_s, hi_s, n, win_s):
    """n windows of at most win_s, one centred in each of n equal slices of [lo_s, hi_s]: spread across the overlap."""
    seg = (hi_s - lo_s) / n
    w = min(win_s, seg)
    return w, [lo_s + seg * (i + 0.5) - w / 2 for i in range(n)]


def verdict(lags_s, n_windows, tol_s):
    """(verdict, why) from the measured windows' lags (None = window not measurable). tol_s: allowed |lag|."""
    got = [x for x in lags_s if x is not None]
    if len(got) * 2 <= n_windows:
        return 'unmeasurable', f'only {len(got)} of {n_windows} windows measurable'
    spread = max(got) - min(got)
    med = statistics.median(got)
    if all(abs(x) <= tol_s for x in got):
        return 'pass', ''
    if spread > tol_s:
        return 'fail', (f'windows disagree by {spread * 1000:.0f} ms (drift, a speed change or one false peak); '
                        f'median {med * 1000:+.0f} ms')
    side = 'later' if med > 0 else 'earlier'
    return 'fail', f'recorder plays {side} than the picture audio by {abs(med) * 1000:.0f} ms'


def measure_window(audio_sync, cam, rec, cam_t, rec_t, win_s, margin_s):
    """One window. cam_t/rec_t: source seconds in each file at the window start. -> (lag_s | None, detail dict).
    lag_s has the sign defined in the module docstring. The correlator is audio_sync.measure (one correlator, one
    set of stats): it is handed the picture audio's window as the take and a window of the recorder wider by
    margin_s each side as the ref, with the search narrowed to the as-placed offset +- margin_s."""
    d = {}
    try:
        if cam_t < 0:
            return None, dict(d, why='window starts before the picture file does')
        take = audio_sync.decode(cam['path'], SR, None, cam_t, win_s)
        rs = max(0.0, rec_t - margin_s)
        ch = rec['channel']
        ch = ch if ch is not None and ch < audio_sync.audio_channels(rec['path']) else None
        ref = audio_sync.decode(rec['path'], SR, ch, rs, win_s + 2 * margin_s)
    except audio_sync.SyncError as e:
        return None, dict(d, why=str(e))
    if len(take) < SR or len(ref) < SR:
        return None, dict(d, why='no audio in the window (past the end of a file, or no audio stream)')
    # measure: ref_t = take_t + offset_s. Placed correctly, the take's start falls at rec_t in the recorder, i.e.
    # rec_t - rs into this ref window, so that is the guess; the lag is how far the measured offset is from it.
    m = audio_sync.measure(ref, take, SR, guess_s=rec_t - rs, window_s=margin_s, min_overlap_s=0.9 * win_s)
    d.update(score=round(m['score'], 1), ncc=round(m['ncc'], 3), second_ratio=round(m['second_ratio'], 2))
    if m['offset_s'] is None:
        return None, dict(d, why='silent audio or too little to correlate')
    if (m['score'] < audio_sync.CHUNK_MIN_SCORE or m['ncc'] < audio_sync.MIN_NCC
            or m['second_ratio'] < audio_sync.MIN_SECOND_RATIO):
        return None, dict(d, why='no clear correlation peak')
    return m['offset_s'] - (rec_t - rs), d


def check_pair(audio_sync, sfps, p, windows, win_s, margin_s, tol_s):
    cam, rec = p['cam'], p['rec']
    out = dict(cam=cam['path'], rec=rec['path'], cam_clip=cam['name'], rec_clip=rec['name'],
               cam_track=f"V{cam['track']}", rec_track=f"A{rec['track']}", windows=[])

    def unmeasurable(why):
        out.update(verdict='unmeasurable', why=why)
        return out
    if cam['start'] < 0 or cam['end'] < 0 or rec['start'] < 0 or rec['end'] < 0:
        return unmeasurable('a clip edge is inside a transition (start/end -1)')
    if cam['remap'] or rec['remap']:
        return unmeasurable('Time Remap (speed change) is not modeled')
    for c in (cam, rec):  # a speed change without a filter: the source plays longer or shorter than its timeline slot
        if abs(c['src_len'] - (c['end'] - c['start']) / sfps) > 1.5 / sfps:
            return unmeasurable(f"{c['name']}: source length {c['src_len']:.2f} s differs from its timeline length "
                                f"{(c['end'] - c['start']) / sfps:.2f} s (a speed change is not modeled)")
    for c in (cam, rec):
        if not c['path'] or not os.path.exists(c['path']):
            return unmeasurable(f"missing media: {c['path'] or c['name']}")
    lo, hi = p['lo'] / sfps, p['hi'] / sfps
    out.update(overlap_s=round(hi - lo, 3))
    if hi - lo < MIN_OVERLAP_S:
        return unmeasurable(f'overlap {hi - lo:.2f} s is under {MIN_OVERLAP_S:g} s')
    w, starts = window_starts(lo, hi, windows, win_s)
    lags = []
    for T in starts:
        c_t = cam['src0'] + (T - cam['start'] / sfps)
        r_t = rec['src0'] + (T - rec['start'] / sfps)
        lag, d = measure_window(audio_sync, cam, rec, c_t, r_t, w, margin_s)
        d['t'] = round(T, 3)
        if lag is not None:
            d['lag_ms'] = round(lag * 1000, 2)
            d['lag_frames'] = round(lag * sfps, 2)
        out['windows'].append(d)
        lags.append(lag)
    v, why = verdict(lags, windows, tol_s)
    if v == 'unmeasurable':
        why += ' (' + '; '.join(sorted({d['why'] for d in out['windows'] if 'why' in d})) + ')'
    out.update(verdict=v, why=why, windows_measured=sum(x is not None for x in lags))
    got = [x for x in lags if x is not None]
    if got:
        med = statistics.median(got)
        out.update(lag_ms=round(med * 1000, 2), lag_frames=round(med * sfps, 2))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('xml', help='xmeml to check (read only; the media it points at must be readable)')
    ap.add_argument('--windows', type=int, default=3, help='windows per pair, spread across the overlap (default 3)')
    ap.add_argument('--max-frames', type=float, default=1.0,
                    help='allowed |lag| in frames at the sequence rate (default 1)')
    ap.add_argument('--window-s', type=float, default=20.0, help='length of each window in seconds (default 20)')
    ap.add_argument('--search-s', type=float, default=1.0,
                    help='search +-this many seconds for the lag; a recorder further off than this reads '
                         'unmeasurable, not wrong (default 1)')
    ap.add_argument('--json', help='also write every pair, window and verdict to this file')
    a = ap.parse_args()
    if a.windows < 1:
        ap.error('--windows must be at least 1')
    refuse_overwrite([a.xml], [a.json])
    try:
        sfps, pairs = parse_pairs(ET.parse(a.xml).getroot())
    except (OSError, ET.ParseError, AttributeError, TypeError, ValueError, KeyError) as e:
        sys.exit(f'{a.xml}: cannot read it as an xmeml sequence with timed clipitems ({type(e).__name__}: {e})')
    import audio_sync
    tol = a.max_frames / sfps
    res = [check_pair(audio_sync, sfps, p, a.windows, a.window_s, a.search_s, tol) for p in pairs]
    for r in res:
        lag = f"lag {r['lag_ms']:+8.1f} ms ({r['lag_frames']:+.2f} f)" if 'lag_ms' in r else 'lag        n/a'
        got = sum('lag_ms' in w for w in r['windows'])
        v = r['verdict'] + (f" ({got}/{len(r['windows'])} windows)" if r['windows'] and got < len(r['windows']) else '')
        why = f"  [{r['why']}]" if r['why'] else ''
        print(f"{v:12} {lag}  {r['cam_track']} {os.path.basename(r['cam'] or r['cam_clip'])} vs "
              f"{r['rec_track']} {os.path.basename(r['rec'] or r['rec_clip'])}{why}")
    if a.json:
        json.dump(dict(version=1, seq_fps=sfps, max_frames=a.max_frames, pairs=res), open(a.json, 'w'), indent=1)
    bad = sum(r['verdict'] == 'fail' for r in res)
    unk = sum(r['verdict'] == 'unmeasurable' for r in res)
    print(f"{len(res)} pair(s): {len(res) - bad - unk} pass, {bad} fail, {unk} unmeasurable")
    if not res:
        print('no picture clip has a recorder audio clipitem from another file overlapping it: nothing was checked')
    sys.exit(1 if bad else 3 if unk or not res else 0)


if __name__ == '__main__':
    main()
