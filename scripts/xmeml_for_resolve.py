#!/usr/bin/env python3
"""Write the DaVinci Resolve twin of a Premiere-ready xmeml.

The only change: <in>/<out> of mixed-rate clipitems whose media is NTSC (23.976, 29.97) on a NON-NTSC sequence
(e.g. 30.000, CapCut's rate) become in = round(in / 1.001), out moved by the same amount. Premiere reads such an <in>
as real time (in / timebase seconds); Resolve 21 reads it as timecode, which for NTSC media runs 0.1% slow (a shot cut
1,440 s into a 23.976 file lands 1.4 s off). No Resolve setting changes this ("Mixed frame rate format"
fcp7/fcpx/resolve all behave the same). Left alone: Time Remap clips (both NLEs read them in real time), non-NTSC
media, clipitems not at a non-NTSC rate, negative in points, and every clipitem on an NTSC sequence (where the two
readings agree). Everything else stays byte-identical. Measured on Resolve 21, 2026 (Resolve vs the CapCut
export); see references/resolve.md.
"""
import argparse
import re



def refuse_same_file(src, *outs):
    """Post-processors never edit their input: refuse an output path that is (or links to) the input file."""
    import os
    for out in outs:
        if os.path.realpath(out) == os.path.realpath(src) or (os.path.exists(out) and os.path.samefile(src, out)):
            raise SystemExit(f'{out} is the same file as the input {src}: write to a new path')

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('src', help='Premiere-ready xmeml (read only)')
    ap.add_argument('dst', help='Resolve copy to write')
    a = ap.parse_args()
    refuse_same_file(a.src, a.dst)

    x = open(a.src, encoding='utf-8', newline='').read()
    seq_ntsc = re.search(r'<sequence[^>]*>.*?<rate>\s*<timebase>\d+</timebase>\s*<ntsc>(\w+)</ntsc>', x,
                         re.S).group(1) == 'TRUE'
    ntsc = set()
    for m in re.finditer(r'<file id="([^"]+)">(.*?)</file>', x, re.S):
        r = re.search(r'<rate>\s*<timebase>\d+</timebase>\s*<ntsc>(\w+)</ntsc>', m.group(2))
        if r and r.group(1) == 'TRUE':
            ntsc.add(m.group(1))
    n = 0

    def fix(m):
        nonlocal n
        b = m.group(0)
        f = re.search(r'<file id="([^"]+)"', b)
        if seq_ntsc or not f or f.group(1) not in ntsc or '<effectid>timeremap</effectid>' in b:
            return b
        if not re.search(r'<rate>\s*<timebase>\d+</timebase>\s*<ntsc>FALSE</ntsc>', b):
            return b
        i = int(re.search(r'<in>(-?\d+)</in>', b).group(1))
        o = int(re.search(r'<out>(-?\d+)</out>', b).group(1))
        if i < 0:
            return b
        ni = round(i / 1.001)
        b = re.sub(r'<in>-?\d+</in>', f'<in>{ni}</in>', b, count=1)
        b = re.sub(r'<out>-?\d+</out>', f'<out>{ni + o - i}</out>', b, count=1)
        n += 1
        return b

    x = re.sub(r'<clipitem id=.*?</clipitem>', fix, x, flags=re.S)
    with open(a.dst, 'w', encoding='utf-8', newline='') as fh:
        fh.write(x)
    print(f'{n} clipitems retimed for Resolve ({len(ntsc)} NTSC files on a {"NTSC" if seq_ntsc else "non-NTSC"} sequence)')


if __name__ == '__main__':
    main()
