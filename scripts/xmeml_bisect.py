#!/usr/bin/env python3
"""Write bisect variants of an xmeml, each with one feature removed, to find what makes an NLE refuse it.

Variants (OUTDIR/S_<tag>.xml; each sequence gets a fresh <uuid> and its name prefixed with the tag so they can all be
imported into one project): nolinks, noaudiofilters, novideofilters, notransitions, videoonly, audioonly, first1
(first item per track, no links), bare (no links, filters, transitions or logginginfo).
Import one variant per call, and check the sequence exists afterwards: Premiere can fail silently with no dialog.
Caveat: dropping tracks or items can strand <file id="x"/> references whose full definition was in a removed item;
run xmeml_check.py / compare refs against defs before trusting a result.
Only the first <sequence> is altered; the XML is rewritten by ElementTree (whitespace and comments change).
"""
import argparse
import os
import sys
import uuid
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fcp7_builder import refuse_overwrite  # noqa: E402


def drop(root, pred):
    for parent in root.iter():
        for ch in list(parent):
            if pred(parent, ch):
                parent.remove(ch)


def keep_first_n_per_track(n, kinds=('video', 'audio')):
    def f(root, seq):
        for k in kinds:
            for t in seq.find('media/' + k).findall('track'):
                items = [c for c in t if c.tag in ('clipitem', 'transitionitem')]
                for c in items[n:]:
                    t.remove(c)
    return f


def only(kind):
    def f(root, seq):
        other = 'audio' if kind == 'video' else 'video'
        for t in seq.find('media/' + other).findall('track'):
            seq.find('media/' + other).remove(t)
        drop(root, lambda p, c: c.tag == 'link')
    return f


VARIANTS = [
    ('nolinks', lambda r, s: drop(r, lambda p, c: c.tag == 'link')),
    ('noaudiofilters', lambda r, s: drop(s.find('media/audio'), lambda p, c: c.tag == 'filter')),
    ('novideofilters', lambda r, s: drop(s.find('media/video'), lambda p, c: c.tag == 'filter')),
    ('notransitions', lambda r, s: drop(r, lambda p, c: c.tag == 'transitionitem')),
    ('videoonly', only('video')),
    ('audioonly', only('audio')),
    ('first1', lambda r, s: (keep_first_n_per_track(1)(r, s), drop(r, lambda p, c: c.tag == 'link'))),
    ('bare', lambda r, s: (drop(r, lambda p, c: c.tag in ('link', 'filter', 'transitionitem', 'logginginfo')))),
]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('xml', help='source xmeml (read only)')
    ap.add_argument('outdir', help='folder for the S_<tag>.xml variants (created if missing)')
    ap.add_argument('--only', action='append', metavar='TAG', choices=[t for t, _ in VARIANTS],
                    help='write just this variant (repeatable)')
    a = ap.parse_args()
    refuse_overwrite([a.xml], [f'{a.outdir}/S_{tag}.xml' for tag, _ in VARIANTS if not a.only or tag in a.only])
    os.makedirs(a.outdir, exist_ok=True)
    for tag, fn in VARIANTS:
        if a.only and tag not in a.only:
            continue
        tree = ET.parse(a.xml)
        root = tree.getroot()
        seq = root.find('sequence')
        seq.find('uuid').text = str(uuid.uuid4())
        seq.find('name').text = tag + ' ' + (seq.find('name').text or '')
        fn(root, seq)
        path = f'{a.outdir}/S_{tag}.xml'
        with open(path, 'w', encoding='utf-8', newline='') as fh:
            fh.write('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + ET.tostring(root, encoding='unicode'))
        print(path)


if __name__ == '__main__':
    main()
