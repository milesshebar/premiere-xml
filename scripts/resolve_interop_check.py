#!/usr/bin/env python3
"""Import an xmeml into a scratch DaVinci Resolve project, read every clip back to JSON, and optionally render it.

Needs Resolve running (Studio or free with scripting enabled) and its scripting module importable, e.g.
  PYTHONPATH="/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules" \\
    python3 resolve_interop_check.py X.xml out.json --project "XML check"
The project must already exist; it is EMPTIED (all timelines and media-pool clips deleted) before the import, so use
a scratch project. Timeline settings (--fps, --width, --height) are set before the import, plus
timelineInputResMismatchBehavior = centerCrop (so Basic Motion scale is % of the source's native pixels, as in
Premiere). --mismatch sets "Mixed frame rate format" (fcp7 | fcpx | resolve; only settable with no timelines; it did
not change how mixed-rate in points are read, Resolve 21, 2026).
Per clip: kind, track, record start/end (frames), source start/end (seconds; GetSourceStartTime/EndTime include the
file's embedded start TC and read 0.1% off on Time Remap clips, so trust a render over them), derived speed, file path,
number of linked items, and for video Pan/Tilt/ZoomX/ZoomY/RotationAngle/FlipX/FlipY. Resolve exposes no audio volume
property: measure gain from a render. With RENDER_DIR NAME it renders a 640x360 H.264 + audio check file.
"""
import argparse
import json
import os
import time


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('xml', help='xmeml to import (made absolute: Resolve returns None for a relative path)')
    ap.add_argument('out', help='JSON read-back to write')
    ap.add_argument('render_dir', nargs='?', help='render a check file into this folder')
    ap.add_argument('render_name', nargs='?', help='render file name (without extension)')
    ap.add_argument('--project', required=True, help='existing scratch Resolve project to empty and use')
    ap.add_argument('--fps', default='30', help="timelineFrameRate / playback rate (default '30')")
    ap.add_argument('--width', default='1920')
    ap.add_argument('--height', default='1080')
    ap.add_argument('--timeline-name', default='interop')
    ap.add_argument('--mismatch', choices=['fcp7', 'fcpx', 'resolve'], help='timelineFrameRateMismatchBehavior')
    a = ap.parse_args()
    if bool(a.render_dir) != bool(a.render_name):
        ap.error('give both RENDER_DIR and RENDER_NAME, or neither')

    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from fcp7_builder import refuse_overwrite
    refuse_overwrite([a.xml], [a.out])
    import DaVinciResolveScript as d   # imported here so --help works without Resolve
    xml = os.path.abspath(a.xml)
    r = d.scriptapp('Resolve')
    pm = r.GetProjectManager()
    p = pm.LoadProject(a.project)
    assert p, f'no Resolve project named {a.project!r}'
    for k, v in {'timelineFrameRate': a.fps, 'timelineResolutionWidth': a.width, 'timelineResolutionHeight': a.height,
                 'timelinePlaybackFrameRate': a.fps}.items():
        p.SetSetting(k, v)
    p.SetSetting('timelineInputResMismatchBehavior', 'centerCrop')
    mp = p.GetMediaPool()
    tls = [p.GetTimelineByIndex(i) for i in range(1, p.GetTimelineCount() + 1)]
    if tls:
        mp.DeleteTimelines(tls)
    old = mp.GetRootFolder().GetClipList() or []
    if old:
        mp.DeleteClips(old)
    if a.mismatch:
        assert p.SetSetting('timelineFrameRateMismatchBehavior', a.mismatch), a.mismatch
    print('mixed frame rate format:', p.GetSetting('timelineFrameRateMismatchBehavior'))
    r.OpenPage('edit')
    tl = mp.ImportTimelineFromFile(xml, {'timelineName': a.timeline_name, 'importSourceClips': True})
    assert tl, 'import failed'
    p.SetCurrentTimeline(tl)
    fps = float(tl.GetSetting('timelineFrameRate'))
    rows = []
    for kind in ('video', 'audio'):
        for ti in range(1, tl.GetTrackCount(kind) + 1):
            for it in tl.GetItemListInTrack(kind, ti) or []:
                mpi = it.GetMediaPoolItem()
                ss, se = it.GetSourceStartTime(), it.GetSourceEndTime()
                dur = (it.GetEnd() - it.GetStart()) / fps
                row = dict(kind=kind, track=ti, name=it.GetName(), start=it.GetStart(), end=it.GetEnd(), src_start=ss,
                           src_end=se,
                           speed=round((se - ss) / dur, 4) if dur and ss is not None and se is not None else None,
                           path=mpi.GetClipProperty('File Path') if mpi else None,
                           linked=len(it.GetLinkedItems() or []), uid=it.GetUniqueId())
                if kind == 'video':
                    row.update({k: v for k, v in it.GetProperty().items()
                                if k in ('Pan', 'Tilt', 'ZoomX', 'ZoomY', 'RotationAngle', 'FlipX', 'FlipY')})
                rows.append(row)
    json.dump(dict(start=tl.GetStartFrame(), end=tl.GetEndFrame(), items=rows), open(a.out, 'w'), indent=1)
    print('timeline', tl.GetStartFrame(), tl.GetEndFrame(), '| video', sum(x['kind'] == 'video' for x in rows),
          '| audio', sum(x['kind'] == 'audio' for x in rows), '| no media', sum(not x['path'] for x in rows),
          '| linked', sum(x['linked'] > 0 for x in rows))
    if a.render_dir:
        r.OpenPage('deliver')
        p.DeleteAllRenderJobs()
        p.SetCurrentRenderFormatAndCodec('mp4', 'H264')
        p.SetRenderSettings({'SelectAllFrames': True, 'TargetDir': a.render_dir, 'CustomName': a.render_name,
                             'FormatWidth': 640, 'FormatHeight': 360, 'ExportVideo': True, 'ExportAudio': True})
        job = p.AddRenderJob()
        p.StartRendering(job)
        t0 = time.time()
        while p.IsRenderingInProgress():
            time.sleep(5)
        print('render', p.GetRenderJobStatus(job).get('JobStatus'), round(time.time() - t0), 's')
    pm.SaveProject()


if __name__ == '__main__':
    main()
