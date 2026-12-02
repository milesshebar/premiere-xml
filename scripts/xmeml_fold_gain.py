#!/usr/bin/env python3
"""Fold extra gain into audio clipitems' Audio Levels filters, so the XML carries the whole mix, and list what
Premiere still needs by hand as Audio Gain.

Input GAINS.json maps audio clipitem id -> extra dB on top of the level already in its Audio Levels filter
(e.g. {"clipitem-22-audio": 8.3}). Each listed clipitem must already have an un-keyframed Audio Levels filter
(<parameterid>level</parameterid>); its <value> becomes the full linear gain and <valuemax> 31.6228 (+30 dB).
Why (measured on Premiere 26.5.2 and Resolve 21, 2026; see references/audio.md):
  - Resolve 21 applies an Audio Levels value of any size (valuemax is ignored);
  - Premiere's import caps a clip's Volume at +15 dB, and xmeml has no Audio Gain field (Premiere doesn't export
    Amplify either), so anything over +15 dB is written to RESIDUAL.json ({id: {name, at, level_db,
    premiere_audio_gain_db}}) for the editor to add as Audio Gain.
A level already above +12 dB (3.9811) is treated as folded by an earlier run: kept, and only the residual listed.
Text edit: the rest of the file stays byte-identical.
"""
import argparse
import json
import math
import re
import sys

PREMIERE_MAX_DB = 15.0



def refuse_same_file(src, *outs):
    """Post-processors never edit their input: refuse an output path that is (or links to) the input file."""
    import os
    for out in outs:
        if os.path.realpath(out) == os.path.realpath(src) or (os.path.exists(out) and os.path.samefile(src, out)):
            raise SystemExit(f'{out} is the same file as the input {src}: write to a new path')

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('src', help='input xmeml (read only)')
    ap.add_argument('gains', help='JSON {audio clipitem id: extra dB}')
    ap.add_argument('dst', help='output xmeml')
    ap.add_argument('residual', help='JSON to write: what Premiere needs as Audio Gain beyond +15 dB')
    a = ap.parse_args()
    refuse_same_file(a.src, a.dst, a.residual)

    x = open(a.src, encoding='utf-8', newline='').read()
    extra = json.load(open(a.gains))
    bad = {k: v for k, v in extra.items() if not isinstance(v, (int, float)) or not math.isfinite(v)}
    if bad:
        sys.exit(f'gains must be finite numbers of dB; refused: {bad}')
    resid = {}
    m = re.search(r'<sequence[^>]*>.*?<rate>\s*<timebase>(\d+)</timebase>\s*<ntsc>(\w+)</ntsc>', x, re.S)
    fps = int(m.group(1)) * (1000 / 1001 if m.group(2) == 'TRUE' else 1)
    for cid, add in extra.items():
        i = x.index(f'<clipitem id="{cid}"')
        j = x.index('</clipitem>', i)
        b = x[i:j]
        m = re.search(r'(<parameterid>level</parameterid>.*?<valuemax>)([^<]*)(</valuemax>\s*<value>)([^<]*)(</value>)',
                      b, re.S)
        if not m:
            sys.exit(f'{cid}: no Audio Levels filter to fold into')
        par = b[b.rfind('<parameter', 0, m.start(1) + 1):b.find('</parameter>', m.end())]
        if '<keyframe>' in par:
            sys.exit(f'{cid}: keyframed Audio Levels are not supported (fold the gain by hand)')
        if float(m.group(4)) <= 0:   # a zero level is silence: no gain changes that, and nothing is left for Premiere
            print(f'{cid}: level is 0 (silent), left as is')
            continue
        if float(m.group(4)) > 3.9811:   # already folded: keep the level, still list the Premiere remainder
            full_db = 20 * math.log10(float(m.group(4)))
            print(f'{cid}: already folded, level kept')
        else:
            full_db = 20 * math.log10(float(m.group(4))) + add
            b = b[:m.start()] + m.group(1) + '31.6228' + m.group(3) + f'{10 ** (full_db / 20):.5f}' + m.group(5) + b[m.end():]
            x = x[:i] + b + x[j:]
        start = int(re.search(r'<start>(-?\d+)</start>', b).group(1)) / fps
        name = re.search(r'<name>([^<]*)</name>', b).group(1)
        if full_db > PREMIERE_MAX_DB + 0.05:
            resid[cid] = dict(name=name, at=f'{int(start // 60)}:{start % 60:04.1f}', level_db=round(full_db, 1),
                              premiere_audio_gain_db=round(full_db - PREMIERE_MAX_DB, 1))
        print(f'{cid:20} {name[:32]:32} at {start:6.2f}s  level {full_db:+.1f} dB'
              + (f'  Premiere: +15 + Audio Gain {full_db - PREMIERE_MAX_DB:+.1f}' if cid in resid else ''))
    with open(a.dst, 'w', encoding='utf-8', newline='') as fh:
        fh.write(x)
    json.dump(resid, open(a.residual, 'w'), indent=1)


if __name__ == '__main__':
    main()
