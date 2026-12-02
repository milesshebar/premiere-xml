#!/usr/bin/env python3
"""Write constant speed changes into an xmeml as Time Remap, in the shape Premiere 26.5 itself exports (both Premiere
and Resolve 21 read it; see references/motion-speed.md).

SPEC.json is a list of rows {"track": V track (1-based), "start_s": timeline start in seconds, "dur_s": intended
timeline length in seconds, "path": the media path the clipitem's <file> points at, "speed": 0.5 = half speed};
rows with speed 1 are ignored. Each row must match exactly one video clipitem (same track, decoded media path and
start frame); its linked sound (through <link>) gets the same treatment with mediatype audio.

Per clipitem (sequence rate kept, start/end and pproTicksIn unchanged = real source time):
  - in/out/duration become speed-adjusted frames: duration = floor(D/s), out = in + T;
  - in is chosen so that ceil(in*s) is the original source frame: Premiere's import shows video from source frame
    ceil(in*s) (sound follows pproTicksIn). Premiere's own export writes ceil(I/s), a frame late. At 2x an odd I has
    no exact in (1/30 s late);
  - pproTicksOut = pproTicksIn + T*s frames of ticks;
  - a Time Remap filter (speed %, variablespeed 0, graphdict keyframes (0,0) (in,in*s) (out,out*s)
    (duration,duration*s)) inserted before <link>/<logginginfo>/<colorinfo>; keyframe values unrounded, because
    Premiere's import derives the speed from the out keyframe (--floor writes Premiere's own integer keyframes, which
    re-import 0.91 as 0.90);
  - a clipitem the builder cut short because it ran past its file at 100% gets its intended length back, as far as
    the file allows at speed s (and the sequence <duration> grows if that tail becomes the end).
Refused: NTSC sequences, speed <= 0 (reverse/freeze), clips starting under a transition (<start>-1</start>).
Verified in Premiere and Resolve on 30 fps sequences only; other non-NTSC timebases need --untested-rate.
Maintain Audio Pitch is not expressible in xmeml. Text edit: the rest of the file stays byte-identical.
"""
import argparse
import json
import math
import os
import re
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fcp7_builder import PPRO_TICKS_PER_SEC, pathurl_to_path  # noqa: E402



def refuse_same_file(src, *outs):
    """Post-processors never edit their input: refuse an output path that is (or links to) the input file."""
    import os
    for out in outs:
        if os.path.realpath(out) == os.path.realpath(src) or (os.path.exists(out) and os.path.samefile(src, out)):
            raise SystemExit(f'{out} is the same file as the input {src}: write to a new path')

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('src', help='input xmeml (read only)')
    ap.add_argument('spec', help='JSON list of {track, start_s, dur_s, path, speed}')
    ap.add_argument('dst', help='output xmeml')
    ap.add_argument('--floor', action='store_true', help="write Premiere's own floored integer keyframe values")
    ap.add_argument('--untested-rate', action='store_true', help='allow a non-NTSC sequence timebase other than 30')
    a = ap.parse_args()
    refuse_same_file(a.src, a.dst)
    floor = a.floor

    x = open(a.src, encoding='utf-8', newline='').read()
    edl = [r for r in json.load(open(a.spec)) if abs(r['speed'] - 1) > 1e-6]

    def num(v):
        return str(math.floor(v + 1e-9)) if floor else (
            str(int(round(v))) if abs(v - round(v)) < 1e-6 else f'{v:.6f}'.rstrip('0'))

    def filt(s, kfs, ind, media='video'):
        p = '\t' * ind
        k = ''.join(f'{p}\t\t\t<keyframe>\n{p}\t\t\t\t<when>{w}</when>\n{p}\t\t\t\t<value>{num(w * s)}</value>\n'
                    f'{p}\t\t\t\t<speedvirtualkf>TRUE</speedvirtualkf>\n{p}\t\t\t\t<{tag}>TRUE</{tag}>\n{p}\t\t\t</keyframe>\n'
                    for w, tag in kfs)

        def par(pid, body):
            return (f'{p}\t\t<parameter authoringApp="PremierePro">\n{p}\t\t\t<parameterid>{pid}</parameterid>\n'
                    f'{p}\t\t\t<name>{pid}</name>\n{body}{p}\t\t</parameter>\n')
        return (f'{p}<filter>\n{p}\t<effect>\n{p}\t\t<name>Time Remap</name>\n{p}\t\t<effectid>timeremap</effectid>\n'
                f'{p}\t\t<effectcategory>motion</effectcategory>\n{p}\t\t<effecttype>motion</effecttype>\n'
                f'{p}\t\t<mediatype>{media}</mediatype>\n'
                + par('variablespeed', f'{p}\t\t\t<valuemin>0</valuemin>\n{p}\t\t\t<valuemax>1</valuemax>\n'
                                       f'{p}\t\t\t<value>0</value>\n')
                + par('speed', f'{p}\t\t\t<valuemin>-100000</valuemin>\n{p}\t\t\t<valuemax>100000</valuemax>\n'
                               f'{p}\t\t\t<value>{num(s * 100) if not floor else ("%g" % (s * 100))}</value>\n')
                + par('reverse', f'{p}\t\t\t<value>FALSE</value>\n') + par('frameblending', f'{p}\t\t\t<value>FALSE</value>\n')
                + par('graphdict', f'{p}\t\t\t<valuemin>0</valuemin>\n{p}\t\t\t<valuemax>{num(kfs[-1][0] * s)}</valuemax>\n'
                                   f'{p}\t\t\t<value>0</value>\n{k}'
                                   f'{p}\t\t\t<interpolation>\n{p}\t\t\t\t<name>FCPCurve</name>\n{p}\t\t\t</interpolation>\n')
                + f'{p}\t</effect>\n{p}</filter>\n')

    def get(b, tag):
        return int(re.search(f'<{tag}>(-?\\d+)</{tag}>', b).group(1))

    def put(b, tag, v):
        b2, n = re.subn(f'<{tag}>-?\\d+</{tag}>', f'<{tag}>{v}</{tag}>', b, count=1)
        assert n == 1, tag
        return b2

    # Find each clip by parsing (track, decoded media path, start) and its sound through <link>; then edit the raw
    # text by clipitem id so the rest of the file stays byte-identical.
    root = ET.fromstring(x)
    seq = root.find('.//sequence')
    tb, ntsc = seq.findtext('rate/timebase'), seq.findtext('rate/ntsc')
    if ntsc != 'FALSE' or (tb != '30' and not a.untested_rate):
        sys.exit(f'xmeml_speed.py is verified on 30 fps non-drop sequences only (--untested-rate allows other '
                 f'non-NTSC timebases); this sequence is {tb} ntsc={ntsc}')
    fps = int(tb)
    tpf = PPRO_TICKS_PER_SEC // fps
    paths = {f.get('id'): pathurl_to_path(f.findtext('pathurl'))
             for f in root.iter('file') if f.find('pathurl') is not None}
    vtracks = seq.find('media/video').findall('track')
    ends = [int(c.findtext('end')) for c in seq.iter('clipitem') if int(c.findtext('end')) >= 0]
    seq_end = max(ends)

    def targets(r, st):
        """the video clipitem for a spec row, plus its linked sound clipitems"""
        tr = vtracks[r['track'] - 1]
        same = [c for c in tr.findall('clipitem') if paths.get(c.find('file').get('id')) == r['path']]
        hit = [c for c in same if int(c.findtext('start')) == st]
        if not hit and any(c.findtext('start') == '-1' for c in same):
            sys.exit(f"V{r['track']} {r['start_s']:.2f}s {r['path']}: the clip starts under a transition "
                     "(<start>-1</start>); not supported")
        if len(hit) != 1:
            sys.exit(f"V{r['track']} {r['start_s']:.2f}s {r['path']}: {len(hit)} clipitems match, need exactly 1")
        v = hit[0]
        return [v.get('id')] + [lk.findtext('linkclipref') for lk in v.findall('link')
                                if lk.findtext('mediatype') == 'audio' and lk.findtext('linkclipref') != v.get('id')]

    done = []
    for r in edl:
        st = round(r['start_s'] * fps)
        s = r['speed']
        want = round((r['start_s'] + r['dur_s']) * fps) - st
        if not isinstance(s, (int, float)) or not math.isfinite(s) or s <= 0:
            sys.exit(f"{r['start_s']:.2f}s: speed {s} is not supported (reverse, freeze and non-finite speeds are refused)")
        for cid in targets(r, st):
            i = x.index(f'<clipitem id="{cid}"')
            j = x.index('</clipitem>', i)
            b = x[i:j]
            if '<effectid>timeremap</effectid>' in b:
                print('already has Time Remap, skipped:', r['start_s'])
                continue
            I, T, D, ti = get(b, 'in'), get(b, 'end') - st, get(b, 'duration'), get(b, 'pproTicksIn')
            if T < want:   # cut short to fit the file at 100%; at speed s it may fit again
                T2 = min(want, math.floor((D - I) / s + 1e-9))
                if T2 > T:
                    b = put(b, 'end', st + T2)
                    T = T2
                    seq_end = max(seq_end, st + T2)
            nin = min(range(max(0, math.floor(I / s) - 2), math.ceil(I / s) + 3),
                      key=lambda c: (abs(math.ceil(c * s - 1e-9) - I), -c))
            nout, ndur = nin + T, math.floor(D / s + 1e-9)
            b = put(put(put(b, 'in', nin), 'out', nout), 'duration', ndur)
            b = put(b, 'pproTicksOut', ti + round(T * s * tpf))
            kfs = (([(0, 'speedkfstart'), (nin, 'speedkfin')] if nin else [(0, 'speedkfin')])
                   + [(nout, 'speedkfout'), (ndur, 'speedkfend')])
            ind = len(re.search(r'\n(\t*)<file', b).group(1))
            at = min([k for k in (b.find('\n' + '\t' * ind + '<link>'), b.find('\n' + '\t' * ind + '<logginginfo>'),
                                  b.find('\n' + '\t' * ind + '<colorinfo>')) if k > 0] or [len(b)])
            b = b[:at + 1] + filt(s, kfs, ind, 'audio' if '<sourcetrack>' in b else 'video') + b[at + 1:]
            x = x[:i] + b + x[j:]
            done.append((r['start_s'], s, b[b.index('<name>') + 6:b.index('</name>')][:40], T, nin, nout, ndur))
    m = re.search(r'(<sequence[^>]*>(?:(?!<media>).)*?<duration>)(\d+)(</duration>)', x, re.S)
    if m and int(m.group(2)) < seq_end:   # a restored tail ran past the old end
        x = x[:m.start(2)] + str(seq_end) + x[m.end(2):]
    with open(a.dst, 'w', encoding='utf-8', newline='') as fh:
        fh.write(x)
    for d in sorted(done):
        print('%7.2fs %4.2fx %-40s T=%d in=%d out=%d dur=%d' % d)


if __name__ == '__main__':
    main()
