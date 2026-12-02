#!/usr/bin/env python3
"""List what an xmeml contains that genuine Premiere exports never do.

Walks OURS and every --ref XML and prints, for OURS only:
  - element paths (root to element) that appear in no reference;
  - attributes on an element tag that no reference puts on that tag;
  - child-order patterns (first occurrence of each child tag, in order) for key elements (clipitem, file,
    transitionitem, link, filter, effect, parameter, track, sequence, media, audio, video, timecode, rate,
    sourcetrack) that no reference has.
Use it when Premiere refuses an XML ("File Import Failure" with an empty message, or silent nothing): what is left
after this is what to bisect (xmeml_bisect.py). References should be Premiere's own File > Export > Final Cut Pro XML
output, ideally with the features you use (mixed rate, links, audio cross-fades, filters), plus any of your XMLs
already proven to import. Missing reference files are reported and skipped.
"""
import argparse
import collections
import os
import sys
import xml.etree.ElementTree as ET

KEY = ('clipitem', 'file', 'transitionitem', 'link', 'filter', 'effect', 'parameter', 'track', 'sequence', 'media',
       'audio', 'video', 'timecode', 'rate', 'sourcetrack')


def walk(path):
    paths, orders, attrs = collections.Counter(), collections.defaultdict(collections.Counter), collections.defaultdict(set)
    root = ET.parse(path).getroot()

    def rec(el, p):
        q = p + '/' + el.tag
        paths[q] += 1
        attrs[el.tag] |= set(el.attrib)
        kids = [c.tag for c in el]
        if kids:
            orders[el.tag][tuple(dict.fromkeys(kids))] += 1
        for c in el:
            rec(c, q)
    rec(root, '')
    return paths, orders, attrs


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('xml', help='the xmeml under test')
    ap.add_argument('--ref', action='append', required=True, metavar='XML',
                    help='a reference xmeml (repeat; Premiere exports and known-good imports)')
    a = ap.parse_args()

    ref_paths, ref_orders, ref_attrs = collections.Counter(), collections.defaultdict(set), collections.defaultdict(set)
    for p in a.ref:
        if not os.path.exists(p):
            print('missing ref', p)
            continue
        rp, ro, ra = walk(p)
        ref_paths.update(rp)
        for t, os_ in ro.items():
            ref_orders[t] |= set(os_)
        for t, s in ra.items():
            ref_attrs[t] |= s
    op, oo, oa = walk(a.xml)
    print('== element paths in ours that no reference has:')
    for q, n in sorted(op.items()):
        if q not in ref_paths:
            print(f'  {n:5d}  {q}')
    print('== attributes in ours not seen on that element in references:')
    for t, s in oa.items():
        extra = s - ref_attrs.get(t, set())
        if extra:
            print(f'  <{t}> {sorted(extra)}')
    print('== child-order patterns in ours not seen in references (for key elements):')
    for t in KEY:
        for order, n in oo.get(t, {}).items():
            if order not in ref_orders.get(t, set()):
                print(f'  <{t}> x{n}: {list(order)}')


if __name__ == '__main__':
    main()
