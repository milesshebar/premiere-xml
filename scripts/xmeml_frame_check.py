#!/usr/bin/env python3
"""Check an xmeml's picture against a reference render, frame by frame, without opening an NLE.

For every visible video clipitem (the topmost clip at its midpoint), recreate what Premiere should draw there from the
XML alone, and correlate it (grayscale, 320 px wide) against the reference render's frame at the same time, within +-3
source frames:
  - source frame: Time Remap clips at their speed (Premiere shows source frame ceil(in*s) + elapsed*s); mixed-rate
    clipitems written at the sequence rate read <in> as sequence frames of real time; others in the file's own frames;
  - Basic Motion: scale (% of the source's native pixels), rotation, and center normalized to the SOURCE frame as
    displayed (after a +-90 rotation flag; ffmpeg auto-rotates, as Premiere does):
    position = sequence centre + center x displayed source px.
Statuses: ok, OFFSET (best match is 1-3 frames off), MISMATCH (nothing matches), covered by Vn, source not synced
(media missing), no frames, and with --edl 'speed clip (not in XML)' for a clip the EDL says is sped but the XML
has no Time Remap. Writes OUTDIR/verify_xml.json and prints the non-ok rows.
Needs: the reference render (same sequence size/aspect and timing as the XML), the media, ffmpeg/ffprobe.
Not modeled: crops, flips, opacity, transitions, nests, filters other than Basic Motion and Time Remap.
"""
import argparse
import collections
import json
import math
import os
import subprocess
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fcp7_builder import pathurl_to_path, refuse_overwrite  # noqa: E402

STILL = ('.png', '.jpg', '.jpeg', '.tif', '.tiff', '.bmp', '.psd')
K = 3


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('export', help='reference render of the same timeline (e.g. the source NLE export)')
    ap.add_argument('xml', help='xmeml to check (read only)')
    ap.add_argument('outdir', help='folder for verify_xml.json')
    ap.add_argument('--edl', help='optional JSON list of {track, start_s, speed}: labels sped clips missing Time Remap')
    ap.add_argument('--width', type=int, default=320, help='comparison width in px (default 320)')
    a = ap.parse_args()
    refuse_overwrite([a.export, a.xml, a.edl], [os.path.join(a.outdir, 'verify_xml.json')])
    os.makedirs(a.outdir, exist_ok=True)

    r = ET.parse(a.xml).getroot()
    seq = r.find('.//sequence')
    seq_tb, seq_ntsc = int(seq.findtext('rate/timebase')), seq.findtext('rate/ntsc') == 'TRUE'
    sfps = seq_tb * 1000 / 1001 if seq_ntsc else seq_tb
    sc = seq.find('media/video/format/samplecharacteristics')
    SW, SH = int(sc.findtext('width')), int(sc.findtext('height'))
    W = a.width
    H = int(round(W * SH / SW / 2)) * 2
    files = {}
    for f in r.iter('file'):
        if f.find('pathurl') is not None:
            rate = f.find('rate')
            tb = int(rate.findtext('timebase'))
            ntsc = rate.findtext('ntsc') == 'TRUE'
            files[f.get('id')] = dict(path=pathurl_to_path(f.findtext('pathurl')), fps=tb * 1000 / 1001 if ntsc else tb)
    speed = {}
    if a.edl:
        speed = {(c['track'], round(c['start_s'] * sfps)): c['speed'] for c in json.load(open(a.edl))}
    items = []
    skipped = []
    vid = seq.find('media/video')
    for ti, tr in enumerate(vid.findall('track'), 1):
        for ci in tr.findall('clipitem'):
            fi = files.get(ci.find('file').get('id'))
            if fi is None:  # no pathurl: embedded Graphic/text, generator-like; nothing to redraw
                skipped.append(dict(track=ti, start=int(ci.findtext('start')), name=ci.findtext('name')))
                continue
            mo = dict(scale=100.0, rot=0.0, h=0.0, v=0.0)
            for e in ci.iter('effect'):
                if e.findtext('effectid') == 'basic':
                    for p in e.findall('parameter'):
                        pid = p.findtext('parameterid')
                        if pid == 'scale':
                            mo['scale'] = float(p.findtext('value'))
                        elif pid == 'rotation':
                            mo['rot'] = float(p.findtext('value'))
                        elif pid == 'center':
                            mo['h'] = float(p.findtext('value/horiz'))
                            mo['v'] = float(p.findtext('value/vert'))
            crate = (int(ci.findtext('rate/timebase')), ci.findtext('rate/ntsc') == 'TRUE')
            tre = ci.find(".//effect[effectid='timeremap']")
            remap = float(tre.find("parameter[parameterid='speed']/value").text) / 100 if tre is not None else None
            items.append(dict(track=ti, start=int(ci.findtext('start')), end=int(ci.findtext('end')),
                              inn=int(ci.findtext('in')), file=fi, mo=mo, seqrate=(crate == (seq_tb, seq_ntsc)),
                              name=ci.findtext('name'), speed=speed.get((ti, int(ci.findtext('start'))), 1.0),
                              remap=remap))
    disp_cache = {}

    def disp(path):
        """displayed size of a source (coded size swapped for a +-90 rotation flag)"""
        if path not in disp_cache:
            st = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                                            'stream=width,height:stream_side_data=rotation', '-of', 'json', path],
                                           capture_output=True, text=True).stdout)['streams'][0]
            rot = next((int(sd['rotation']) for sd in st.get('side_data_list', []) if 'rotation' in sd), 0)
            disp_cache[path] = (st['height'], st['width']) if abs(rot) == 90 else (st['width'], st['height'])
        return disp_cache[path]

    def raw(args, n):
        b = subprocess.run(['ffmpeg', '-v', 'error'] + args + ['-f', 'rawvideo', '-pix_fmt', 'gray', '-'],
                           capture_output=True).stdout
        return [b[i * W * H:(i + 1) * W * H] for i in range(len(b) // (W * H))][:n]

    def corr(x, y):
        n = len(x)
        mx = sum(x) / n
        my = sum(y) / n
        vx = sum((p - mx) ** 2 for p in x)
        vy = sum((q - my) ** 2 for q in y)
        if vx < 1e-6 or vy < 1e-6:
            return 1.0 if abs(mx - my) < 8 else 0.0
        return sum((p - mx) * (q - my) for p, q in zip(x, y)) / math.sqrt(vx * vy)

    res = []
    for it in items:
        n = (it['start'] + it['end']) // 2
        top = max(x['track'] for x in items if x['start'] <= n < x['end'])
        out = dict(track=it['track'], t=round(n / sfps, 3), name=it['name'], speed=it['speed'])
        if top != it['track']:
            out['status'] = f'covered by V{top}'
            res.append(out)
            continue
        fi = it['file']
        still = fi['path'].lower().endswith(STILL)
        if not os.path.exists(fi['path']):
            out['status'] = 'source not synced'
            res.append(out)
            continue
        if it['remap']:
            s = it['remap']
            m = int(math.floor((math.ceil(it['inn'] * s - 1e-9) + (n - it['start']) * s) / sfps * fi['fps'] + 1e-6))
        elif it['seqrate'] and abs(fi['fps'] - sfps) > 1e-3:
            m = int(math.floor((it['inn'] + n - it['start']) / sfps * fi['fps'] + 1e-6))
        else:
            m = it['inn'] + int(math.floor((n - it['start']) * fi['fps'] / sfps + 1e-6))
        dw, dh = disp(fi['path'])
        s = it['mo']['scale'] / 100 * W / SW
        rot = it['mo']['rot']
        cx = W / 2 + it['mo']['h'] * dw * W / SW
        cy = H / 2 + it['mo']['v'] * dh * H / SH
        rotf = f",rotate={rot}*PI/180:ow=rotw({rot}*PI/180):oh=roth({rot}*PI/180):c=black" if abs(rot) > 1e-6 else ''
        seek = [] if still else ['-ss', f'{max(0, (m - K - 0.25) / fi["fps"]):.5f}']
        # setparams: ALEXA 35 ProRes MXF is tagged csp gbr / reserved primaries and swscale refuses it
        fc = (f"[0:v]setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709,scale=iw*{s}:ih*{s}{rotf}[c];color=black:s={W}x{H}[bg];"
              f"[bg][c]overlay=x={cx}-overlay_w/2:y={cy}-overlay_h/2:shortest=1,format=gray[o]")
        frs = raw(seek + ['-i', fi['path'], '-frames:v', str(2 * K + 1), '-filter_complex', fc, '-map', '[o]'], 2 * K + 1)
        if still:
            frs = frs * (2 * K + 1)
        ex = raw(['-ss', f'{(n - 0.25) / sfps:.5f}', '-i', a.export, '-frames:v', '1', '-vf', f'scale={W}:{H},format=gray'], 1)
        if not frs or not ex:
            out['status'] = 'no frames'
            res.append(out)
            continue
        sc_ = [corr(f, ex[0]) for f in frs]
        k0 = max(0, min(K, m, len(sc_) - 1)) if seek else 0  # fewer frames near a file end; m < 0 at a file start
        bi = max(range(len(sc_)), key=lambda i: sc_[i])
        out.update(score=round(sc_[bi], 3), offset=bi - k0, at0=round(sc_[k0], 3), spread=round(max(sc_) - min(sc_), 3))
        good = sc_[bi] >= 0.6 and (bi == k0 or sc_[k0] >= sc_[bi] - 0.03)
        out['status'] = 'ok' if good else ('speed clip (not in XML)' if abs(it['speed'] - 1) > 1e-6 and not it['remap']
                                           else 'OFFSET' if sc_[bi] >= 0.6 else 'MISMATCH')
        res.append(out)
    json.dump(res, open(os.path.join(a.outdir, 'verify_xml.json'), 'w'), indent=1)
    print(collections.Counter(x['status'] for x in res))
    if skipped:
        print(f'not redrawn (no media path: embedded Graphic/text): {len(skipped)}')
    for x in res:
        if x['status'] in ('OFFSET', 'MISMATCH', 'no frames', 'speed clip (not in XML)'):
            print(f"  {x['status']:24} score {x.get('score')} off {x.get('offset')} at0 {x.get('at0')} "
                  f"spread {x.get('spread')}  V{x['track']} {x['t']:7.2f}s {x['name'][:55]}")


if __name__ == '__main__':
    main()
