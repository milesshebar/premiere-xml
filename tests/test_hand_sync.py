"""hand_sync.py: hand syncs out of a hand-written .prproj and a matching xmeml give the same offset table."""
import gzip
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import hand_sync as hs  # noqa: E402
import sync_table  # noqa: E402

F = 8475667200  # ticks per frame at 29.97 (254016000000 * 1001 / 30000)
SEC = 1001 / 30000  # seconds per frame


def secs(frames):
    return round(frames * SEC, 6)


class Prproj:
    """Writes the object shapes hand_sync reads: flat top-level objects that point at each other."""

    def __init__(self):
        self.parts, self.n, self.media = [], 0, {}

    def add(self, tag, body, uid=False):
        self.n += 1
        oid = "u%d" % self.n if uid else str(self.n)
        self.parts.append('<%s %s="%s">%s</%s>' % (tag, "ObjectUID" if uid else "ObjectID", oid, body, tag))
        return oid

    def item(self, kind, start, end, inp, file=None, seq=None, speed=1, disabled=False, multicam=None):
        V = "Video" if kind == "v" else "Audio"
        if file:
            if file not in self.media:
                self.media[file] = self.add("Media", "<Node><FilePath>%s</FilePath></Node>" % file, uid=True)
            src = self.add(V + "MediaSource", '<MediaSource><Media ObjectURef="%s"/></MediaSource>' % self.media[file])
        else:
            src = self.add(V + "SequenceSource", '<SequenceSource><Sequence ObjectURef="%s"/></SequenceSource>' % seq)
        mc = ""
        if multicam is not None:
            mc = "<IsMulticam>true</IsMulticam><SelectedTrackIndex>%d</SelectedTrackIndex>" % multicam
        clip = self.add(V + "Clip", '<Clip Version="18"><Source ObjectRef="%s"/><InPoint>%d</InPoint>'
                        "<OutPoint>0</OutPoint>"
                        "<PlaybackSpeed>%s</PlaybackSpeed><PlayBackwards>false</PlayBackwards>%s</Clip>"
                        % (src, inp * F, speed, mc), uid=True)
        sub = self.add("SubClip", '<Clip ObjectRef="%s"/><Name>x</Name>' % clip, uid=True)
        return self.add(V + "ClipTrackItem", '<ClipTrackItem><SubClip ObjectRef="%s"/><TrackItem><Start>%d</Start>'
                        "<End>%d</End></TrackItem><IsDisabled>%s</IsDisabled></ClipTrackItem>"
                        % (sub, start * F, end * F, "true" if disabled else "false"))

    def group(self, kind, tracks):
        V = "Video" if kind == "v" else "Audio"
        refs = ""
        for n, (items, muted) in enumerate(tracks):
            ti = "".join('<TrackItem Index="%d" ObjectRef="%s"/>' % (k, i) for k, i in enumerate(items))
            t = self.add(V + "ClipTrack", "<ClipTrack><Track><IsMuted>%s</IsMuted></Track><ClipItems><TrackItems>%s"
                         "</TrackItems></ClipItems></ClipTrack>" % ("true" if muted else "false", ti), uid=True)
            refs += '<Track Index="%d" ObjectURef="%s"/>' % (n, t)
        return self.add(V + "TrackGroup", "<TrackGroup><Tracks>%s</Tracks></TrackGroup>" % refs)

    def sequence(self, name, vtracks, atracks, uid=None):
        v, a = self.group("v", vtracks), self.group("a", atracks)
        body = ("<Name>%s</Name><TrackGroups><TrackGroup><First>0</First><Second ObjectRef=\"%s\"/></TrackGroup>"
                "<TrackGroup><First>1</First><Second ObjectRef=\"%s\"/></TrackGroup></TrackGroups>" % (name, v, a))
        return self.add("Sequence", body, uid=True)

    def write(self, path):
        xml = '<?xml version="1.0" encoding="UTF-8" ?><PremiereData Version="3">%s</PremiereData>' % "".join(self.parts)
        with gzip.open(path, "wb") as f:
            f.write(xml.encode())


def make_prproj(path):
    p = Prproj()
    cam = "/media/"
    # Inner sequence (nested twice): camB picture, rec2 sound.
    inner = p.sequence("Inner", [([p.item("v", 0, 900, 300, cam + "camB.mov")], False)],
                       [([p.item("a", 0, 900, 2000, cam + "rec2.wav")], False)])
    v1 = [p.item("v", 0, 600, 100, cam + "camA.mov"),                    # rec1 at +900 frames
          p.item("v", 1200, 1800, 60, seq=inner),                          # nest, window starts 60 frames in
          p.item("v", 2000, 2400, 700, cam + "camA.mov"),                  # conflicting placement for camA/rec1
          p.item("v", 3000, 3100, 0, cam + "camC.mov")]                    # too short
    v2 = [p.item("v", 600, 1200, 0, cam + "slow.mov", speed=0.5)]
    a1 = [p.item("a", 0, 600, 1000, cam + "rec1.wav"), p.item("a", 600, 1200, 1600, cam + "rec1.wav"),
          p.item("a", 1200, 1800, 60, seq=inner), p.item("a", 2000, 2400, 5000, cam + "rec1.wav"),
          p.item("a", 3000, 3100, 50, cam + "rec3.wav")]
    a2 = [p.item("a", 0, 600, 5000, cam + "rec2.wav")]                  # muted track
    a3 = [p.item("a", 0, 600, 7000, cam + "rec2.wav", disabled=True)]   # disabled item
    a4 = [p.item("a", 0, 600, 1000, cam + "rec1.wav")]                  # duplicate of a1's first item (stereo split)
    p.sequence("Main", [(v1, False), (v2, False)], [(a1, False), (a2, True), (a3, False), (a4, False)])
    p.write(path)


def make_multicam(path):
    p = Prproj()
    angles = p.sequence("Angles", [([p.item("v", 0, 900, 0, "/media/camX.mov")], False),
                                   ([p.item("v", 0, 900, 450, "/media/camY.mov")], False)], [])
    p.sequence("Cut", [([p.item("v", 0, 600, 30, seq=angles, multicam=1)], False)],
               [([p.item("a", 0, 600, 4000, "/media/rec9.wav")], False)])
    p.write(path)


CLIPITEM = ('<clipitem id="c%d"><name>x</name><enabled>%s</enabled><start>%d</start><end>%d</end><in>%d</in>'
            "<out>%d</out>"
            "<pproTicksIn>%d</pproTicksIn><rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>%s</clipitem>")
RATE = "<rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>"


class Xmeml:
    def __init__(self):
        self.n, self.files, self.nest_done = 0, set(), False

    def file(self, path):
        fid = "f-" + os.path.basename(path)
        if fid in self.files:
            return '<file id="%s"/>' % fid
        self.files.add(fid)
        return ('<file id="%s"><name>%s</name><pathurl>file://localhost%s</pathurl></file>'
                % (fid, os.path.basename(path), path))

    def item(self, start, end, inp, path=None, nest=None, length=None, enabled=True):
        self.n += 1
        out = inp + (end - start if length is None else length)
        body = self.file(path) if path else nest
        return CLIPITEM % (self.n, "TRUE" if enabled else "FALSE", start, end, inp, out, inp * F, body + "")

    @staticmethod
    def track(items, enabled=True):
        return "<track><enabled>%s</enabled>%s</track>" % ("TRUE" if enabled else "FALSE", "".join(items))

    @staticmethod
    def seq(sid, name, video, audio):
        return ('<sequence id="%s"><name>%s</name>%s<media><video>%s</video><audio>%s</audio></media></sequence>'
                % (sid, name, RATE, "".join(video), "".join(audio)))


def make_xmeml(path):
    x = Xmeml()
    m = "/media/"
    inner_v = [x.track([x.item(0, 900, 300, m + "camB.mov")])]
    inner_a = [x.track([x.item(0, 900, 2000, m + "rec2.wav")])]
    inner_full = x.seq("seq-inner", "Inner", inner_v, inner_a)
    v1 = [x.item(0, 600, 100, m + "camA.mov"), x.item(1200, 1800, 60, nest=inner_full),
          x.item(2000, 2400, 700, m + "camA.mov"), x.item(3000, 3100, 0, m + "camC.mov")]
    v2 = [x.item(600, 1200, 0, m + "slow.mov", length=300)]
    a1 = [x.item(0, 600, 1000, m + "rec1.wav"), x.item(600, 1200, 1600, m + "rec1.wav"),
          x.item(1200, 1800, 60, nest='<sequence id="seq-inner"/>'), x.item(2000, 2400, 5000, m + "rec1.wav"),
          x.item(3000, 3100, 50, m + "rec3.wav")]
    a2 = [x.item(0, 600, 5000, m + "rec2.wav")]
    a3 = [x.item(0, 600, 7000, m + "rec2.wav", enabled=False)]
    a4 = [x.item(0, 600, 1000, m + "rec1.wav")]
    main = x.seq("seq-main", "Main", [x.track(v1), x.track(v2)],
                 [x.track(a1), x.track(a2, enabled=False), x.track(a3), x.track(a4)])
    Path(path).write_text('<?xml version="1.0"?><!DOCTYPE xmeml><xmeml version="4"><project><children>%s</children>'
                          "</project></xmeml>" % main)


def run(*args):
    cmd = [sys.executable, str(SCRIPTS / "hand_sync.py"), *map(str, args)]
    return subprocess.run(cmd, capture_output=True, text=True)


class HandSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        self.prproj, self.xml = self.d / "p.prproj", self.d / "e.xml"
        make_prproj(self.prproj)
        make_xmeml(self.xml)

    def table(self, src, *extra):
        out = self.d / "out.json"
        r = run(src, "--out", out, *extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        return {(p["take"], p["ref"]): p for p in sync_table.load(out)["pairs"]}, r

    def check(self, rows):
        self.assertEqual(sorted(rows), [("/media/camA.mov", "/media/rec1.wav"), ("/media/camB.mov", "/media/rec2.wav"),
                                        ("/media/camC.mov", "/media/rec3.wav")])
        # Muted track, disabled item and the half-speed item add nothing: no rec2 against camA, no slow.mov row.
        locked = rows[("/media/camB.mov", "/media/rec2.wav")]
        self.assertEqual(locked["status"], "locked")
        self.assertEqual(locked["basis"], ["hand"])
        # rec2 in 2000, camB in 300; the nest window shifts both alike
        self.assertAlmostEqual(locked["offset_s"], secs(1700), places=6)
        self.assertAlmostEqual(locked["overlap_s"], 600 * SEC, places=3)
        self.assertIn("Main", locked["note"])
        self.assertIsNone(locked["score"])
        conflict = rows[("/media/camA.mov", "/media/rec1.wav")]
        self.assertEqual(conflict["status"], "unsure")
        self.assertAlmostEqual(conflict["offset_s"], secs(900), places=6)  # the longer placement, listed not chosen
        self.assertIn("%+.3f s" % secs(900), conflict["note"])
        self.assertIn("%+.3f s" % secs(4300), conflict["note"])
        self.assertAlmostEqual(conflict["overlap_s"], 600 * SEC, places=3)   # duplicate A4 item does not double it
        short = rows[("/media/camC.mov", "/media/rec3.wav")]
        self.assertEqual((short["status"], short["offset_s"]), ("none", None))

    def test_prproj(self):
        rows, r = self.table(self.prproj, "--sequence", "Main")
        self.check(rows)
        self.assertIn("Main", r.stdout)
        self.assertNotIn("Inner", r.stdout)   # nested, so not a root

    def test_xmeml_matches_prproj(self):
        a, _ = self.table(self.prproj, "--sequence", "Main")
        b, _ = self.table(self.xml, "--sequence", "Main")
        self.check(b)
        self.assertEqual(a, b)

    def test_sign_worked_example(self):
        # camA time 0 is source 100; rec1 at timeline 0 is source 1000. Timeline 0 is camA t=100 fr and rec1 t=1000 fr,
        # so the take's first sample (camA t=0) falls at timeline -100, which is rec1 t=900: ref_t = take_t + 900 fr.
        rows, _ = self.table(self.prproj, "--sequence", "Main", "--min-overlap", "30")
        # at --min-overlap 30 s nothing qualifies; the 20 s placement is reported as a short one, with its offset
        row = rows[("/media/camA.mov", "/media/rec1.wav")]
        self.assertEqual(row["status"], "none")
        self.assertIn("%+.3f s" % secs(900), row["note"])
        rows, _ = self.table(self.prproj, "--sequence", "Main")
        take_t = 3.0
        self.assertAlmostEqual(take_t + rows[("/media/camA.mov", "/media/rec1.wav")]["offset_s"], 3.0 + 30.03, places=6)

    def test_tolerance_merges_placements(self):
        # 143 s apart is now one placement
        rows, _ = self.table(self.prproj, "--sequence", "Main", "--tolerance", "200")
        row = rows[("/media/camA.mov", "/media/rec1.wav")]
        self.assertEqual(row["status"], "locked")
        self.assertAlmostEqual(row["overlap_s"], 1000 * SEC, places=3)

    def test_sequence_filter_and_unknown_name(self):
        rows, _ = self.table(self.prproj, "--sequence", "Inner")
        self.assertEqual(list(rows), [("/media/camB.mov", "/media/rec2.wav")])
        r = run(self.prproj, "--out", self.d / "o.json", "--sequence", "Nope")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no sequence matches", r.stderr)

    def test_multicam_reads_selected_angle(self):
        mc = self.d / "mc.prproj"
        make_multicam(mc)
        rows, _ = self.table(mc)
        self.assertEqual(list(rows), [("/media/camY.mov", "/media/rec9.wav")])
        self.assertAlmostEqual(rows[("/media/camY.mov", "/media/rec9.wav")]["offset_s"], secs(4000 - 480), places=6)

    def odd_project(self):
        """The Main project plus a sequence "Odd" whose one track item has no TrackItem/Start."""
        xml = gzip.decompress(self.prproj.read_bytes()).decode()
        odd = ('<VideoClipTrackItem ObjectID="9001"><ClipTrackItem><SubClip ObjectRef="1"/></ClipTrackItem>'
               '</VideoClipTrackItem><VideoClipTrack ObjectUID="t9"><ClipTrack><ClipItems><TrackItems>'
               '<TrackItem Index="0" ObjectRef="9001"/></TrackItems></ClipItems></ClipTrack></VideoClipTrack>'
               '<VideoTrackGroup ObjectID="9002"><TrackGroup><Tracks><Track Index="0" ObjectURef="t9"/></Tracks>'
               '</TrackGroup></VideoTrackGroup><Sequence ObjectUID="s9"><Name>Odd</Name><TrackGroups><TrackGroup>'
               '<First>0</First><Second ObjectRef="9002"/></TrackGroup></TrackGroups></Sequence>')
        path = self.d / "odd.prproj"
        path.write_bytes(gzip.compress(xml.replace("</PremiereData>", odd + "</PremiereData>").encode()))
        return path

    def test_unknown_shape_fails_loudly_with_type_and_id(self):
        r = run(self.odd_project(), "--out", self.d / "o.json")
        self.assertEqual(r.returncode, 2)
        self.assertIn("VideoClipTrackItem", r.stderr)
        self.assertIn("9001", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        junk = self.d / "junk.xml"
        junk.write_text("<hello/>")
        r = run(junk, "--out", self.d / "o.json")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr)

    def test_named_sequence_ignores_unrelated_odd_sequence(self):
        rows, _ = self.table(self.odd_project(), "--sequence", "Main")
        self.check(rows)

    def test_truncated_gzip_is_a_plain_error(self):
        cut = self.d / "cut.prproj"
        cut.write_bytes(self.prproj.read_bytes()[:-40])
        r = run(cut, "--out", self.d / "o.json", "--sequence", "Main")
        self.assertEqual(r.returncode, 2)
        self.assertIn("error:", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertFalse((self.d / "o.json").exists())

    def test_unnamed_rows_are_never_locked(self):
        rows, r = self.table(self.prproj)
        self.assertEqual({row["status"] for row in rows.values()}, {"unsure", "none"})
        b = rows[("/media/camB.mov", "/media/rec2.wav")]
        self.assertEqual(b["status"], "unsure")
        self.assertIn("sequence not named: confirm with --sequence or audio_sync.py --seed", b["note"])
        self.assertAlmostEqual(b["offset_s"], secs(1700), places=6)
        self.assertIn("warning: no --sequence", r.stderr)
        # rec1.wav has four items (0-600 twice, 600-1200, 2000-2400) but two distinct offsets: the first three keep
        # one shift (a razor-cut recorder), only the 2000-2400 piece is somewhere else.
        self.assertIn("rec1.wav has 2 distinct placements", rows[("/media/camA.mov", "/media/rec1.wav")]["note"])
        self.assertIn("rec2.wav has 1 distinct placement in", b["note"])
        named, r2 = self.table(self.prproj, "--sequence", "Main")
        self.assertNotIn("warning: no --sequence", r2.stderr)
        self.assertEqual(named[("/media/camB.mov", "/media/rec2.wav")]["status"], "locked")

    def test_sequence_globs_and_repeats(self):
        rows, _ = self.table(self.prproj, "--sequence", "Ma*")
        self.assertEqual(rows[("/media/camB.mov", "/media/rec2.wav")]["status"], "locked")
        rows, r = self.table(self.prproj, "--sequence", "Main", "--sequence", "Inner")
        self.assertIn("Main, Inner", r.stdout)
        self.assertEqual(r.stderr.count("no --sequence"), 0)
        r = run(self.prproj, "--out", self.d / "o.json", "--sequence", "Main", "--sequence", "Zz*")
        self.assertEqual(r.returncode, 2)

    def test_xmeml_tolerance_defaults_to_a_frame(self):
        _, r = self.table(self.xml, "--sequence", "Main")
        self.assertIn("tolerance 0.03337", r.stdout)   # one frame at 29.97
        _, r = self.table(self.prproj, "--sequence", "Main")
        self.assertIn("tolerance 0.01", r.stdout)

    def test_refuses_input_as_output_and_leaves_inputs(self):
        before = self.prproj.read_bytes()
        r = run(self.prproj, "--out", self.prproj)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.prproj.read_bytes(), before)

    def test_plain_gunzipped_project_reads_too(self):
        plain = self.d / "plain.prproj"
        plain.write_bytes(gzip.decompress(self.prproj.read_bytes()))
        a, _ = self.table(plain, "--sequence", "Main")
        self.check(a)

    def test_json_is_valid_table(self):
        self.table(self.prproj)
        t = json.loads((self.d / "out.json").read_text())
        self.assertEqual(t["version"], 1)
        self.assertTrue(all(p["basis"] == ["hand"] for p in t["pairs"]))

    def test_help(self):
        r = run("--help")
        self.assertEqual(r.returncode, 0)
        self.assertIn("--min-overlap", r.stdout)


if __name__ == "__main__":
    unittest.main()
