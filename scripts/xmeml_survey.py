#!/usr/bin/env python3
"""Survey the audio shapes and file definitions in an xmeml, typically a genuine Premiere export, to copy its shape.

Prints, most common first:
  - one line per distinct audio clipitem shape: (file extension, file channelcount, file timebase, file ntsc,
    track premiereTrackType, clipitem premiereChannelType, clipitem rate timebase, sourcetrack trackindex), with a
    count and one example (sequence name, clipitem id, in, out, start, end, pproTicksIn, file name, sequence rate);
  - file definitions grouped by (extension, channels, sample rate, width, height, timebase, ntsc).
This is how the native multi-channel shapes in references/audio.md were read: Sony XAVC MXF =
8 mono clipitems, phone/GoPro MP4 = 2 stereo clipitems, etc. Mirror what Premiere writes before shipping a new kind of
camera file.
"""
import argparse
import collections
import xml.etree.ElementTree as ET


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('xml', help='xmeml to survey (read only)')
    a = ap.parse_args()
    root = ET.parse(a.xml).getroot()
    files = {}
    for f in root.iter('file'):
        if f.find('pathurl') is not None:
            m = f.find('media')
            au = m.find('audio') if m is not None else None
            v = m.find('video') if m is not None else None
            files[f.get('id')] = dict(
                p=f.find('pathurl').text, tb=f.findtext('rate/timebase'), nt=f.findtext('rate/ntsc'),
                dur=f.findtext('duration'),
                ch=au.findtext('channelcount') if au is not None else None,
                sr=au.findtext('samplecharacteristics/samplerate') if au is not None else None,
                w=v.findtext('samplecharacteristics/width') if v is not None else None,
                h=v.findtext('samplecharacteristics/height') if v is not None else None,
                tc=f.findtext('timecode/string'))
    ex = collections.defaultdict(list)
    for seq in root.iter('sequence'):
        stb = seq.findtext('rate/timebase')
        snt = seq.findtext('rate/ntsc')
        aud = seq.find('media/audio')
        if aud is None:
            continue
        for tr in aud.findall('track'):
            for ci in tr.findall('clipitem'):
                fe = ci.find('file')
                if fe is None:
                    continue
                fi = files.get(fe.get('id'))
                if not fi:
                    continue
                ext = fi['p'].rsplit('.', 1)[-1].lower()
                key = (ext, fi['ch'], fi['tb'], fi['nt'], tr.get('premiereTrackType'), ci.get('premiereChannelType'),
                       ci.findtext('rate/timebase'), ci.findtext('sourcetrack/trackindex'))
                ex[key].append((seq.findtext('name'), ci.get('id'), ci.findtext('in'), ci.findtext('out'),
                                ci.findtext('start'), ci.findtext('end'), ci.findtext('pproTicksIn'),
                                fi['p'].rsplit('/', 1)[-1], stb, snt))
    for k, v in sorted(ex.items(), key=lambda x: -len(x[1])):
        print(len(v), k, v[0])
    print('--- files by ext/ch/w/h/tb')
    c = collections.Counter((f['p'].rsplit('.', 1)[-1].lower(), f['ch'], f['sr'], f['w'], f['h'], f['tb'], f['nt'])
                            for f in files.values())
    for k, n in c.most_common():
        print(n, k)


if __name__ == '__main__':
    main()
