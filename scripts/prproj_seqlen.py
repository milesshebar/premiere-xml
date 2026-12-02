#!/usr/bin/env python3
"""Length of named sequences in a Premiere project (.prproj), read without Premiere.

A .prproj is gzip-wrapped XML (this reads it either gzipped or already gunzipped). Objects reference each other by
ObjectRef/ObjectURef; a sequence's video length is the largest <End> (in pproTicks, 254016000000 per second) among the
track items on its VideoTrackGroup. Prints item count, end in ticks, frames at --fps and seconds. Use it to check that
an imported or rebuilt sequence is as long as the XML it came from.
"""
import argparse
import gzip
import xml.etree.ElementTree as ET
from fractions import Fraction

TPS = 254016000000


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('project', help='.prproj (gzipped) or its gunzipped XML (read only)')
    ap.add_argument('names', nargs='+', help='sequence name(s), exact')
    ap.add_argument('--fps', default='24000/1001', help='frame rate for the frames column (default 24000/1001)')
    a = ap.parse_args()

    with open(a.project, 'rb') as fh:
        data = fh.read()
    if data[:2] == b'\x1f\x8b':
        data = gzip.decompress(data)
    root = ET.fromstring(data)
    byid = {}
    for el in root:
        oid = el.get('ObjectID') or el.get('ObjectUID')
        if oid:
            byid[oid] = el

    def ref(el):
        return byid.get(el.get('ObjectRef') or el.get('ObjectURef'))

    tpf = TPS / float(Fraction(a.fps))
    found = set()
    for seq in root.iter('Sequence'):
        name = seq.findtext('Name')
        if name not in a.names:
            continue
        found.add(name)
        for tg in seq.find('TrackGroups'):
            grp = ref(tg.find('Second'))
            if grp is None or grp.tag != 'VideoTrackGroup':
                continue
            ends = []
            n = 0
            for t in grp.iter('Track'):
                trk = ref(t)
                if trk is None:
                    continue
                for ti in trk.iter('TrackItem'):
                    item = ref(ti)
                    if item is None:
                        continue
                    e = item.find('.//End')
                    if e is not None and e.text:
                        ends.append(int(e.text))
                        n += 1
            mx = max(ends) if ends else 0
            print(f"{name} [{seq.get('ObjectUID')}]: {n} video track items, ends at {mx} ticks = {mx / tpf:.2f} frames "
                  f"= {mx / TPS:.3f} s")
    for name in a.names:
        if name not in found:
            print(f'{name}: no such sequence')


if __name__ == '__main__':
    main()
