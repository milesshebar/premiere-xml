#!/usr/bin/env python3
"""Simulate and measure the summed audio mix of an xmeml, no NLE needed (Python stdlib + ffmpeg).

xmeml has no master bus or limiter, so gains carried over from another NLE (CapCut clips its master) can sum far past
0 dBFS in Premiere. For every clipitem on the sequence's audio tracks this decodes the exact source range it plays
(pproTicksIn for the timeline length, times the Time Remap speed if any, chained atempo so pitch is kept; the
clipitem's sourcetrack/trackindex picks the audio stream), applies its Audio Levels value (+ optional extra dB from
--gains), applies start-black/end-black audio transitions next to it as linear ramps, and sums everything on a 48 kHz
stereo timeline (mono goes to both channels). Center (cross-fade) transitions are ignored: the clipitems' own
start/end are used as written. Reports per clip raw loudness / true peak / gain / resulting peak, and for the whole mix
integrated LUFS, true peak, sample peak and every stretch over --ceiling.
Any ffmpeg decode failure stops the run: a checker must never mix in silence for a file it could not read
(silence for an undecodable file hides exactly the failure the check exists to find).

Memory: about 8 bytes x 2 channels x 48000 x sequence seconds (a 10-minute sequence needs ~0.5 GB).
"""
import argparse
import json
import math
import operator
import os
import re
import subprocess
import sys
import wave
import xml.etree.ElementTree as ET
from array import array

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fcp7_builder import pathurl_to_path, refuse_overwrite  # noqa: E402

SR = 48000


def linspace(start, stop, n):
    """numpy.linspace(start, stop, n), value for value"""
    if n == 1:
        return [float(start)]
    step = (stop - start) / (n - 1)
    out = [i * step + start for i in range(n)]
    if n > 1:
        out[-1] = float(stop)
    return out


def r128(buf):
    """(integrated LUFS, true peak dBTP) of interleaved stereo float32 bytes, via ffmpeg ebur128"""
    p = subprocess.run(['ffmpeg', '-v', 'info', '-f', 'f32le', '-ar', str(SR), '-ac', '2', '-i', '-', '-af',
                        'ebur128=peak=true', '-f', 'null', '-'], input=buf, capture_output=True)
    t = p.stderr.decode(errors='replace').split('Summary:')[-1]
    I = re.search(r'I:\s+(-?[\d.inf]+) LUFS', t)
    TP = re.search(r'Peak:\s+(-?[\d.inf]+) dBFS', t)
    return float(I.group(1)) if I else None, float(TP.group(1)) if TP else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('xml', help='xmeml to simulate (read only; the media it points at must be readable)')
    ap.add_argument('--ceiling', type=float, default=-1.0, help='sample-peak ceiling in dBFS to report (default -1)')
    ap.add_argument('--gains', help='JSON {audio clipitem id: extra dB} applied on top of the Audio Levels value')
    ap.add_argument('--wav', help='write the simulated mix here (16-bit, clipped at 0 dBFS)')
    ap.add_argument('--json', help='write per-clip rows and the mix totals here')
    a = ap.parse_args()
    refuse_overwrite([a.xml, a.gains], [a.wav, a.json])

    root = ET.parse(a.xml).getroot()
    seq = root.find('.//sequence')
    tb = int(seq.findtext('rate/timebase'))
    fps = tb * 1000 / 1001 if seq.findtext('rate/ntsc') == 'TRUE' else tb
    seqdur = int(seq.findtext('duration'))
    files = {f.get('id'): pathurl_to_path(f.findtext('pathurl')) for f in root.iter('file')
             if f.find('pathurl') is not None}

    def param(ci, pid):
        for p in ci.iter('parameter'):
            if p.findtext('parameterid') == pid:
                return p.findtext('value')
        return None

    clips = []
    for t in seq.find('media/audio').findall('track'):
        items = [el for el in t if el.tag in ('clipitem', 'transitionitem', 'generatoritem')]
        for k, ci in enumerate(items):
            if ci.tag != 'clipitem':
                continue
            nxt = items[k + 1] if k + 1 < len(items) else None
            prv = items[k - 1] if k else None
            fout = (int(nxt.findtext('end')) - int(nxt.findtext('start'))
                    if nxt is not None and nxt.tag == 'transitionitem' and nxt.findtext('alignment') == 'end-black' else 0)
            fin = (int(prv.findtext('end')) - int(prv.findtext('start'))
                   if prv is not None and prv.tag == 'transitionitem' and prv.findtext('alignment') == 'start-black' else 0)
            lv, sp = param(ci, 'level'), param(ci, 'speed')
            clips.append(dict(id=ci.get('id'), name=ci.findtext('name'), start=int(ci.findtext('start')),
                              end=int(ci.findtext('end')), src=int(ci.findtext('pproTicksIn')) / 254016000000,
                              path=files[ci.find('file').get('id')],
                              stream=int(ci.findtext('sourcetrack/trackindex', '1')) - 1,
                              level=float(lv) if lv else 1.0, fout=fout, fin=fin,
                              speed=float(sp) / 100 if sp else 1.0))
    extra = json.load(open(a.gains)) if a.gains else {}
    for c in clips:   # validate before any decoding: atempo needs a finite positive speed, gains must be finite
        if not (math.isfinite(c['speed']) and c['speed'] > 0):
            sys.exit(f"{c['id']} ({c['name']}): unsupported speed {c['speed'] * 100:g}% (must be finite and above 0)")
        if not (math.isfinite(c['level']) and c['level'] >= 0):
            sys.exit(f"{c['id']} ({c['name']}): unsupported Audio Levels value {c['level']}")
    bad = {k: v for k, v in extra.items() if not isinstance(v, (int, float)) or not math.isfinite(v)}
    if bad:
        sys.exit(f'--gains must be finite numbers of dB; refused: {bad}')

    def decode(c):
        dur = (c['end'] - c['start']) / fps
        s = c['speed']
        st, r = [], s
        while r > 2:
            st.append(2.0)
            r /= 2
        while r < 0.5:
            st.append(0.5)
            r /= 0.5
        st.append(r)
        tempo = [] if abs(s - 1) < 1e-6 else ['-af', ','.join(f'atempo={v:.6f}' for v in st)]
        cmd = (['ffmpeg', '-v', 'error', '-ss', f"{c['src']:.6f}", '-t', f'{dur * s:.6f}', '-i', c['path'],
                '-map', f"0:a:{c['stream']}"] + tempo + ['-ac', '2', '-ar', str(SR), '-f', 'f32le', '-'])
        p = subprocess.run(cmd, capture_output=True)
        if p.returncode:
            sys.exit(f"ffmpeg failed on {c['id']} ({c['name']}): {p.stderr.decode(errors='replace')[-300:]}")
        buf = array('f')
        buf.frombytes(p.stdout)
        return buf

    total = math.ceil(seqdur / fps * SR) + SR
    mix = array('d', bytes(8 * 2 * total))
    rows = []
    for c in sorted(clips, key=lambda c: c['start']):
        a32 = decode(c)
        want = round((c['end'] - c['start']) / fps * SR)
        if len(a32) < 2 * want:
            a32.extend([0.0] * (2 * want - len(a32)))
        del a32[2 * want:]
        rawI, rawTP = r128(a32.tobytes()) if want > SR * 0.4 else (None, None)
        rawpk = 20 * math.log10(max(max(map(abs, a32), default=0.0), 1e-9))
        if c['level'] == 0:   # Audio Levels at 0 = silence (-inf dB); reported as -inf, mixed as nothing
            gain_db, g = float('-inf'), 0.0
        else:
            gain_db = 20 * math.log10(c['level']) + float(extra.get(c['id'], 0.0))
            g = 10 ** (gain_db / 20)
        b = [v * g for v in a32]
        if c['fin']:
            n = round(c['fin'] / fps * SR)
            for i, w in enumerate(linspace(0, 1, n)):
                b[2 * i] *= w
                b[2 * i + 1] *= w
        if c['fout']:
            n = round(c['fout'] / fps * SR)
            off = want - n
            for i, w in enumerate(linspace(1, 0, n)):
                b[2 * (off + i)] *= w
                b[2 * (off + i) + 1] *= w
        s0 = 2 * round(c['start'] / fps * SR)
        mix[s0:s0 + len(b)] = array('d', map(operator.add, mix[s0:s0 + len(b)], b))
        rows.append(dict(id=c['id'], name=c['name'], t=round(c['start'] / fps, 2), dur=round((c['end'] - c['start']) / fps, 2),
                         rawI=rawI, rawTP=rawTP, rawpk=round(rawpk, 1), gain=round(gain_db, 1) if g else None,
                         outpk=round(rawpk + gain_db, 1) if g else None,
                         outI=None if not g or rawI is None or rawI == float('-inf') else round(rawI + gain_db, 1)))
        print(f"{c['start'] / fps:7.2f}s {c['name'][:40]:40s} raw I {rawI} TP {rawTP} | gain {gain_db:+5.1f} -> peak {rawpk + gain_db:+5.1f} dBFS"
              + (f", I {rawI + gain_db:.1f}" if rawI not in (None, float('-inf')) else ''), flush=True)
    del mix[2 * round(seqdur / fps * SR):]
    I, TP = r128(array('f', mix).tobytes())
    pk = 20 * math.log10(max(max(map(abs, mix), default=0.0), 1e-9))
    print(f'\nMIX: integrated {I} LUFS, true peak {TP} dBTP, sample peak {pk:.1f} dBFS (ceiling {a.ceiling} dBFS)')
    thr = 10 ** (a.ceiling / 20)
    idx = [k for k in range(len(mix) // 2) if max(abs(mix[2 * k]), abs(mix[2 * k + 1])) > thr]
    if idx:
        starts = [idx[0]] + [y for x_, y in zip(idx, idx[1:]) if y - x_ > SR // 10]
        print(f'{len(idx) / SR:.2f}s of samples over the ceiling, in {len(starts)} stretches:')
        for s in starts[:40]:
            t = s / SR
            who = [r['name'][:30] for r in rows if r['t'] <= t < r['t'] + r['dur']]
            print(f'  {t:7.2f}s  {who}')
    if a.wav:
        w = wave.open(a.wav, 'wb')
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        pcm = array('h', (int(min(max(v, -1.0), 1.0) * 32767) for v in mix))
        if sys.byteorder != 'little':
            pcm.byteswap()
        w.writeframes(pcm.tobytes())
        w.close()
    if a.json:
        json.dump(dict(rows=rows, mix=dict(I=I, TP=TP, peak=pk)), open(a.json, 'w'), indent=1)


if __name__ == '__main__':
    main()
