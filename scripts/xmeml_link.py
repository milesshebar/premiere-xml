#!/usr/bin/env python3
"""Link picture/sound pairs in an xmeml so Premiere imports them as linked clips, in Premiere's own link markup.

Pairs follow fcp7_builder's id convention: video clipitem "X" and audio clipitem "X-audio" (--audio-suffix to change
it). A pair is linked only if both cover the same timeline frames (start/end) and either
  - point at the same <file id> with the same in/out (true sync), or
  - point at different files and the video id was passed with --matched-back (sound matched back from another file).
Any other pair is a problem: the run stops (or, with --skip-problems, leaves those pairs unlinked).
Markup, as in Premiere's own exports (checked on a large Premiere export): each member clipitem gets a
<link> for EVERY member, itself included, appended at the end of the clipitem: linkclipref, mediatype, trackindex
(1-based), clipindex (1-based position on the track counting every clipitem, transitionitem and generatoritem), and
<groupindex>1</groupindex> on audio entries. Premiere 26.5.2 imported such pairs linked (2026).
Refuses an XML that already has links. Text edit: the rest of the file stays byte-identical.
"""
import argparse
import re
import sys
import xml.etree.ElementTree as ET



def refuse_same_file(src, *outs):
    """Post-processors never edit their input: refuse an output path that is (or links to) the input file."""
    import os
    for out in outs:
        if os.path.realpath(out) == os.path.realpath(src) or (os.path.exists(out) and os.path.samefile(src, out)):
            raise SystemExit(f'{out} is the same file as the input {src}: write to a new path')

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('src', help='input xmeml (read only)')
    ap.add_argument('dst', help='output xmeml')
    ap.add_argument('--audio-suffix', default='-audio', help='audio clipitem id = video id + this (default -audio)')
    ap.add_argument('--matched-back', action='append', default=[], metavar='VIDEO_ID',
                    help='video clipitem whose sound is allowed to come from a different file (repeatable)')
    ap.add_argument('--skip-problems', action='store_true', help='link the good pairs and leave problem pairs unlinked')
    a = ap.parse_args()
    refuse_same_file(a.src, a.dst)
    matched = set(a.matched_back)

    x = open(a.src, encoding='utf-8', newline='').read()
    if '<linkclipref>' in x:
        sys.exit('already linked')

    seq = ET.fromstring(x.encode('utf-8')).find('.//sequence')
    pos, info = {}, {}
    for kind in ('video', 'audio'):
        for ti, t in enumerate(seq.find('media/' + kind).findall('track')):
            idx = 0
            for el in t:
                if el.tag not in ('clipitem', 'transitionitem', 'generatoritem'):
                    continue
                idx += 1
                if el.tag == 'clipitem':
                    f = el.find('file')
                    pos[el.get('id')] = (kind, ti + 1, idx)
                    info[el.get('id')] = dict(start=el.findtext('start'), end=el.findtext('end'), inn=el.findtext('in'),
                                              out=el.findtext('out'), file=f.get('id') if f is not None else None)

    groups, problems = [], []
    suffix = re.escape(a.audio_suffix) + '$'
    for aid in [k for k, v in pos.items() if v[0] == 'audio']:
        vid = re.sub(suffix, '', aid)
        if vid == aid or vid not in pos or pos[vid][0] != 'video':
            continue
        au, v = info[aid], info[vid]
        if (au['start'], au['end']) != (v['start'], v['end']):
            problems.append((vid, aid, 'timeline frames differ'))
            continue
        if au['file'] != v['file'] and vid not in matched:
            problems.append((vid, aid, 'different file, not a known match-back'))
            continue
        if au['file'] == v['file'] and (au['inn'], au['out']) != (v['inn'], v['out']):
            problems.append((vid, aid, 'same file, source range differs'))
            continue
        groups.append((vid, aid, 'matched-back' if vid in matched else 'sync'))
    for p in problems:
        print('NOT LINKED', p)
    if problems and not a.skip_problems:
        sys.exit('fix the pairs above first (or --skip-problems)')

    def links(members):
        out = ''
        for cid in members:
            kind, tr, ci = pos[cid]
            out += (f'<link>\n<linkclipref>{cid}</linkclipref>\n<mediatype>{kind}</mediatype>\n<trackindex>{tr}</trackindex>\n'
                    f'<clipindex>{ci}</clipindex>\n' + ('<groupindex>1</groupindex>\n' if kind == 'audio' else '') + '</link>\n')
        return out

    edits = []
    for vid, aid, _ in groups:
        lk = links([vid, aid])
        for cid in (vid, aid):
            m = re.search(r'<clipitem id="' + re.escape(cid) + r'"[^>]*>.*?(</clipitem>)', x, re.S)
            edits.append((m.start(1), lk))
    for p, t in sorted(edits, key=lambda e: -e[0]):
        x = x[:p] + t + x[p:]
    n_sync = sum(1 for g in groups if g[2] == 'sync')
    print(f'{len(groups)} linked pairs: {n_sync} sync (same file, same frames), {len(groups) - n_sync} matched-back '
          f'({", ".join(g[0] for g in groups if g[2] != "sync")})')
    ET.fromstring(x.encode('utf-8'))   # still well-formed
    with open(a.dst, 'w', encoding='utf-8', newline='') as fh:
        fh.write(x)
    print('written', a.dst)


if __name__ == '__main__':
    main()
