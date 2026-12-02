#!/usr/bin/env python3
"""Rewrite an xmeml into the shape Premiere's own exports have. Each fix is a switch, so it doubles as a bisect tool.

  dedup    every <file id> defined in full more than once -> one full definition (the first in document order, its
           <media> merged with the later ones' so video and audio are both described); later uses become
           <file id="x"/>. Premiere exports never define a file twice, and an XML that does is refused.
  trans    audio <transitionitem>s get Premiere's exact markup: start end pproTicksIn pproTicksOut alignment
           cutPointTicks rate, then effect name/effectid/effecttype/mediatype/wipecode/wipeaccuracy/startratio/endratio/
           reverse and NO <effectcategory>. The effect is always written as Cross Fade (+3dB).
  order    clipitem children in Premiere's order: ... file, sourcetrack, filter, marker, link, logginginfo, colorinfo,
           labels (stable within a tag).
  notrans  drop audio transitions entirely (bisect only; wins over trans).
Comments are removed; output is tab-indented with the <!DOCTYPE xmeml> header Premiere writes.
"""
import argparse
import copy
import xml.etree.ElementTree as ET

TPS = 254016000000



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
    ap.add_argument('fixes', nargs='*', choices=['dedup', 'trans', 'order', 'notrans'], help='fixes to apply')
    a = ap.parse_args()
    refuse_same_file(a.src, a.dst)
    opts = set(a.fixes)
    tree = ET.parse(a.src)
    root = tree.getroot()

    if 'dedup' in opts:
        first, merged = {}, 0
        for f in root.iter('file'):
            if f.find('pathurl') is None:
                continue
            fid = f.get('id')
            if fid not in first:
                first[fid] = f
                continue
            keep = first[fid]
            km = keep.find('media')
            fm = f.find('media')
            if fm is not None:
                if km is None:
                    km = ET.SubElement(keep, 'media')
                for kind in fm:
                    if km.find(kind.tag) is None:
                        km.append(copy.deepcopy(kind))
            for ch in list(f):
                f.remove(ch)
            f.text = None
            merged += 1
        print('dedup: emptied', merged, 'repeat definitions')

    audio = root.find('.//sequence/media/audio')
    if 'notrans' in opts:
        n = 0
        for t in audio.findall('track'):
            for ti in t.findall('transitionitem'):
                t.remove(ti)
                n += 1
        print('notrans: removed', n)
    elif 'trans' in opts:
        n = 0
        for t in audio.findall('track'):
            for ti in t.findall('transitionitem'):
                st, en = int(ti.findtext('start')), int(ti.findtext('end'))
                tb = int(ti.findtext('rate/timebase'))
                ntsc = ti.findtext('rate/ntsc') == 'TRUE'
                tpf = TPS * (1001 if ntsc else 1000) // (tb * 1000)
                align, cut = ti.findtext('alignment'), ti.findtext('cutPointTicks') or '0'
                rate = copy.deepcopy(ti.find('rate'))
                for ch in list(ti):
                    ti.remove(ch)
                for tag, val in (('start', st), ('end', en), ('pproTicksIn', st * tpf), ('pproTicksOut', en * tpf),
                                 ('alignment', align), ('cutPointTicks', cut)):
                    ET.SubElement(ti, tag).text = str(val)
                ti.append(rate)
                e = ET.SubElement(ti, 'effect')
                for tag, val in (('name', 'Cross Fade (+3dB)'), ('effectid', 'KGAudioTransCrossFade3dB'),
                                 ('effecttype', 'transition'), ('mediatype', 'audio'), ('wipecode', '0'),
                                 ('wipeaccuracy', '100'), ('startratio', '0'), ('endratio', '1'), ('reverse', 'FALSE')):
                    ET.SubElement(e, tag).text = val
                n += 1
        print('trans: rewrote', n)

    if 'order' in opts:
        tail_tags = ['file', 'sourcetrack', 'filter', 'marker', 'link', 'logginginfo', 'colorinfo', 'labels']
        n = 0
        for c in root.iter('clipitem'):
            kids = list(c)
            head = [k for k in kids if k.tag not in tail_tags]
            tail = sorted([k for k in kids if k.tag in tail_tags], key=lambda k: tail_tags.index(k.tag))
            if head + tail != kids:
                for k in kids:
                    c.remove(k)
                for k in head + tail:
                    c.append(k)
                n += 1
        print('order: reordered', n, 'clipitems')

    ET.indent(tree, space='\t')
    body = ET.tostring(root, encoding='unicode')
    with open(a.dst, 'w', encoding='utf-8', newline='') as fh:
        fh.write('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + body + '\n')
    print('wrote', a.dst)


if __name__ == '__main__':
    main()
