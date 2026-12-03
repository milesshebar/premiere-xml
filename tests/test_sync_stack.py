"""sync_stack.py: row selection, overlap groups, both layouts' frame math, refusals, and the XML rules.

Most tests use hand-made probe metadata (no ffmpeg); one builds real tiny media and is skipped without ffmpeg."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import sync_stack as ss  # noqa: E402
import sync_table as st  # noqa: E402


def vid(path, secs=10.0, tb=24, ntsc=False, w=640, h=360, ch=2):
    fps = tb * 1000 / 1001 if ntsc else tb
    return {"path": path, "name": os.path.basename(path), "is_still": False, "is_audio_only": False,
            "duration_seconds": secs, "duration_frames": round(secs * fps), "timebase": tb, "ntsc": ntsc, "width": w,
            "height": h, "sample_rate": 48000, "audio_channels": ch, "timecode": None}


def wav(path, secs=10.0, ch=1):
    return {"path": path, "name": os.path.basename(path), "is_still": False, "is_audio_only": True,
            "duration_seconds": secs, "duration_frames": round(secs * 30000 / 1001), "timebase": 30, "ntsc": True,
            "width": 0, "height": 0, "sample_rate": 48000, "audio_channels": ch, "timecode": None}


def row(take, ref, off, status="locked", basis=("audio",)):
    return st.new_pair(take, ref, off, status, basis, note="x" if status == "rejected" else "")


def table(*rows):
    return {"version": 1, "pairs": list(rows)}


def run(rows, metas, **kw):
    groups, unplaced = ss.plan(table(*rows), lambda p: metas[p], **kw)
    return groups, unplaced


def parse(xml):
    return ET.fromstring(xml.split("<!DOCTYPE xmeml>\n", 1)[1])


def clipitems(root, kind):
    return [ci for t in root.find("sequence/media/" + kind).iter("track") for ci in t.findall("clipitem")]


A, B, R = "/media/camA.mov", "/media/camB.mov", "/media/rec1.wav"


class Layouts(unittest.TestCase):
    metas = {A: vid(A, 10), B: vid(B, 10), R: wav(R, 30, ch=2)}

    def multicam(self, **kw):
        # ref_t = take_t + offset: A begins at 5.0 on the recorder, B at 2.0 (negative against A), recorder at 0
        groups, _ = run([row(A, R, 5.0), row(B, R, 2.0)], self.metas, layout="multicam", **kw)
        self.assertEqual(len(groups), 1)
        self.assertIsNone(groups[0]["error"], groups[0]["error"])
        return groups[0], parse(groups[0]["xml"])

    def test_multicam_math_negative_offset_and_residual(self):
        # a take that starts BEFORE the recorder: offset -1.5; and a sub-frame offset on the other angle
        metas = {A: vid(A, 10), B: vid(B, 10), R: wav(R, 30)}
        groups, _ = run([row(A, R, -1.5), row(B, R, 0.51)], metas)
        g = groups[0]
        self.assertIsNone(g["error"], g["error"])
        root = parse(g["xml"])
        # positions: R 0, A -1.5, B 0.51 -> zero is 0.51 (B's start); A in = 2.01 s = 48.24 frames -> 48
        v = {ci.findtext("name"): ci for ci in clipitems(root, "video")}
        self.assertEqual(v["camB.mov"].findtext("in"), "0")
        self.assertEqual(v["camA.mov"].findtext("in"), "48")
        self.assertEqual(v["camA.mov"].findtext("start"), "0")
        note = v["camA.mov"].findtext("logginginfo/lognote")
        self.assertIn("residual +0.240 frame", note)
        self.assertIn("exact 48.240", note)
        # earliest end: A ends at 8.5, B 10.51, R 30 -> 8.5 - 0.51 = 7.99 s = 191.76 -> 191 frames
        self.assertEqual({ci.findtext("end") for ci in clipitems(root, "video")}, {"191"})
        # recorder in = 0.51 s = 12.24 -> 12 at the sequence rate, same instant as frame 0
        a = {ci.get("id"): ci for ci in clipitems(root, "audio")}
        rec = [ci for ci in a.values() if ci.findtext("name") == "rec1.wav"]
        self.assertEqual({ci.findtext("in") for ci in rec}, {"12"})

    def test_multicam_tracks_channels_and_one_definition_per_id(self):
        g, root = self.multicam()
        xml = g["xml"]
        self.assertNotIn("<link>", xml)
        self.assertNotIn("multiclip", xml)
        self.assertTrue(xml.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>'))
        vtracks = root.find("sequence/media/video").findall("track")
        self.assertEqual([[ci.findtext("name") for ci in t.findall("clipitem")] for t in vtracks],
                         [["camB.mov"], ["camA.mov"]])        # earliest start on V1
        atracks = root.find("sequence/media/audio").findall("track")
        self.assertEqual(len(atracks), 2 + 2 + 2)              # 2 recorder channels, then 2 per camera
        names = [[ci.findtext("name") for ci in t.findall("clipitem")] for t in atracks]
        self.assertEqual([n[0] for n in names],
                         ["rec1.wav", "rec1.wav", "camB.mov", "camB.mov", "camA.mov", "camA.mov"])
        self.assertTrue(all(len(n) == 1 for n in names))
        chans = [t.find("clipitem/sourcetrack/trackindex").text for t in atracks]
        self.assertEqual(chans, ["1", "2"] * 3)
        ids = [f.get("id") for f in root.iter("file") if f.find("pathurl") is not None]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), 3)

    def test_poly_recorder_channels_are_mono_clipitems(self):
        metas = dict(self.metas, **{R: wav(R, 30, ch=4)})
        groups, _ = run([row(A, R, 5.0)], metas)
        root = parse(groups[0]["xml"])
        rec = [ci for ci in clipitems(root, "audio") if ci.findtext("name") == "rec1.wav"]
        self.assertEqual([ci.findtext("sourcetrack/trackindex") for ci in rec], ["1", "2", "3", "4"])
        self.assertEqual({ci.get("premiereChannelType") for ci in rec}, {"mono"})

    def test_full_layout_starts_and_residual(self):
        groups, _ = run([row(A, R, 5.0), row(B, R, 2.02)], self.metas, layout="full")
        root = parse(groups[0]["xml"])
        # R at 0 is earliest; B at 2.02 s = 48.48 -> 48; A at 5.0 s = 120
        start = {ci.findtext("name"): ci.findtext("start") for ci in clipitems(root, "video")}
        self.assertEqual(start, {"camA.mov": "120", "camB.mov": "48"})
        self.assertEqual({ci.findtext("in") for ci in clipitems(root, "video")}, {"0"})
        note = [ci for ci in clipitems(root, "video") if ci.findtext("name") == "camB.mov"][0].findtext(
            "logginginfo/lognote")
        self.assertIn("residual +0.480 frame", note)
        # nothing lost: full lengths
        self.assertEqual({ci.findtext("end") for ci in clipitems(root, "video")}, {"288", "360"})

    def test_full_layout_negative_offset(self):
        groups, _ = run([row(A, R, -2.0)], {A: vid(A, 10), R: wav(R, 30)}, layout="full")
        root = parse(groups[0]["xml"])
        both = clipitems(root, "video") + clipitems(root, "audio")
        start = {ci.findtext("name"): ci.findtext("start") for ci in both}
        self.assertEqual(start, {"camA.mov": "0", "rec1.wav": "48"})

    def test_ntsc_sequence_rate(self):
        metas = {A: vid(A, 10, tb=30, ntsc=True), R: wav(R, 30)}
        groups, _ = run([row(A, R, 3.0)], metas, layout="full")
        root = parse(groups[0]["xml"])
        self.assertEqual(root.find("sequence/rate/ntsc").text, "TRUE")
        # 3.0 s at 29.97 = 89.91 -> 90
        self.assertEqual([ci.findtext("start") for ci in clipitems(root, "video")], ["90"])


class Refusals(unittest.TestCase):
    def test_mixed_rate_names_the_odd_file(self):
        metas = {A: vid(A), B: vid(B, tb=30, ntsc=True), R: wav(R, 30)}
        groups, _ = run([row(A, R, 1.0), row(B, R, 2.0)], metas)
        self.assertIn(B, groups[0]["error"])
        self.assertIsNone(groups[0]["xml"])
        # the full layout takes the same set
        g2, _ = run([row(A, R, 1.0), row(B, R, 2.0)], metas, layout="full")
        self.assertIsNone(g2[0]["error"])

    def test_mixed_size_and_ntsc_refused(self):
        for odd in (vid(B, w=1280, h=720), vid(B, ntsc=True)):
            groups, _ = run([row(A, R, 1.0), row(B, R, 2.0)], {A: vid(A), B: odd, R: wav(R, 30)})
            self.assertIn(B, groups[0]["error"])

    def test_no_common_overlap(self):
        groups, _ = run([row(A, R, 0.0), row(B, R, 20.0)], {A: vid(A, 5), B: vid(B, 5), R: wav(R, 40)})
        self.assertIn("no common overlap", groups[0]["error"])

    def test_contradictory_rows_refuse_the_group(self):
        groups, _ = run([row(A, R, 1.0), row(A, R, 2.0, basis=("audio", "seed"))], {A: vid(A), R: wav(R)})
        self.assertIn("contradictory", groups[0]["error"])

    def test_inconsistent_cycle_refused_not_averaged(self):
        rows = [row(A, R, 1.0), row(B, R, 2.0), row(B, A, 5.0)]    # B-A should be 1.0
        groups, _ = run(rows, {A: vid(A), B: vid(B), R: wav(R, 30)})
        self.assertIn("inconsistent cycle", groups[0]["error"])

    def test_consistent_cycle_ok(self):
        rows = [row(A, R, 1.0), row(B, R, 2.0), row(B, A, 1.01)]
        groups, _ = run(rows, {A: vid(A), B: vid(B), R: wav(R, 30)})
        self.assertIsNone(groups[0]["error"], groups[0]["error"])

    def test_group_without_picture_is_refused(self):
        r2 = "/media/rec2.wav"
        groups, _ = run([row(r2, R, 1.0)], {R: wav(R), r2: wav(r2)})
        self.assertIn("no picture", groups[0]["error"])


class Selection(unittest.TestCase):
    metas = {A: vid(A), R: wav(R, 30)}

    def start_of_a(self, rows, **kw):
        groups, _ = run(rows, self.metas, layout="full", **kw)
        self.assertIsNone(groups[0]["error"], groups[0]["error"])
        return int(clipitems(parse(groups[0]["xml"]), "video")[0].findtext("start"))

    def test_hand_beats_audio_and_the_disagreement_is_reported(self):
        rows = [row(A, R, 3.0, basis=("audio",)), row(A, R, 2.0, basis=("hand",))]
        groups, _ = run(rows, self.metas, layout="full")
        self.assertEqual(int(clipitems(parse(groups[0]["xml"]), "video")[0].findtext("start")), 48)
        self.assertTrue(any("CONFLICT" in line for line in groups[0]["report"]))

    def test_unsure_needs_the_flag(self):
        rows = [row(A, R, 3.0, status="unsure")]
        groups, _ = run(rows, self.metas)
        self.assertEqual(groups, [])
        self.assertEqual(self.start_of_a(rows, include_unsure=True), 72)

    def test_locked_beats_unsure(self):
        rows = [row(A, R, 3.0, status="unsure"), row(A, R, 2.0, basis=("audio", "seed"))]
        self.assertEqual(self.start_of_a(rows, include_unsure=True), 48)

    def test_rejected_none_and_clock_only_are_ignored(self):
        rows = [row(A, R, 3.0, status="rejected"), row(A, R, None, status="none"),
                row(A, R, 3.0, basis=("clock",))]
        groups, unplaced = run(rows, self.metas)
        self.assertEqual(groups, [])
        self.assertEqual(unplaced, [A, R])

    def test_two_groups_and_unplaced(self):
        r2, c, d = "/media/rec2.wav", "/media/camC.mov", "/media/camD.mov"
        metas = dict(self.metas, **{r2: wav(r2, 30), c: vid(c), d: vid(d)})
        rows = [row(A, R, 1.0), row(c, r2, 1.0), row(d, r2, None, status="none")]
        groups, unplaced = run(rows, metas)
        self.assertEqual([g["files"] for g in groups], [[A, R], [c, r2]])
        self.assertEqual(unplaced, [d])
        self.assertEqual(ss.out_paths("/o/x.xml", 2), ["/o/x-1.xml", "/o/x-2.xml"])
        self.assertEqual(ss.out_paths("/o/x.xml", 1), ["/o/x.xml"])


class GroupRank(unittest.TestCase):
    def positions(self, rows, include_unsure=False):
        files = sorted({f for r in rows for f in (r["take"], r["ref"])})
        edges, bad, _, _ = ss.select_edges(table(*rows), include_unsure, 0.05)
        return ss.resolve_positions(files, edges, bad, 0.05)

    def test_a_hand_chain_beats_an_audio_row_across_the_group(self):
        c = "/media/camC.mov"
        rows = [row(B, A, 0.0, basis=("hand",)), row(c, A, 10.0), row(c, B, 10.045, basis=("hand",))]
        pos, _ = self.positions(rows)
        self.assertEqual(float(pos[c]), 10.045)


class Marking(unittest.TestCase):
    metas = {A: vid(A), R: wav(R, 30)}

    def note(self, root, name="camA.mov"):
        return [c for c in clipitems(root, "video") if c.findtext("name") == name][0].findtext("logginginfo/lognote")

    def test_unsure_placement_is_marked(self):
        groups, _ = run([row(A, R, 3.0, status="unsure")], self.metas, include_unsure=True)
        self.assertIn("placed from an unsure row", self.note(parse(groups[0]["xml"])))
        self.assertTrue(any("placed from an unsure row" in line for line in groups[0]["report"]))
        groups, _ = run([row(A, R, 3.0)], self.metas)
        self.assertNotIn("unsure", self.note(parse(groups[0]["xml"])))

    def test_hand_audio_conflict_is_loud_and_hand_still_wins(self):
        rows = [row(A, R, 3.0), row(A, R, 2.0, basis=("hand",))]
        groups, _ = run(rows, self.metas, layout="full")
        g = groups[0]
        self.assertIsNone(g["error"])
        self.assertEqual(len(g["conflicts"]), 1)
        self.assertIn("hand row (offset 2.0 s) and audio row (offset 3.0 s)", g["conflicts"][0])
        root = parse(g["xml"])
        self.assertIn("CONFLICT", self.note(root))
        self.assertEqual([c.findtext("start") for c in clipitems(root, "video")], ["48"])
        self.assertTrue(any(line.lstrip().startswith("CONFLICT") for line in g["report"]))
        # within the tolerance there is no conflict
        groups, _ = run([row(A, R, 3.0), row(A, R, 3.02, basis=("hand",))], self.metas)
        self.assertEqual(groups[0]["conflicts"], [])

    def test_conflict_exits_1_but_writes_the_xml(self):
        with tempfile.TemporaryDirectory() as d:
            t, out = os.path.join(d, "s.json"), os.path.join(d, "o.xml")
            st.dump(table(row(A, R, 3.0), row(A, R, 2.0, basis=("hand",))), t)
            import media_probe
            real = media_probe.probe
            media_probe.probe = lambda p: self.metas[p]
            try:
                self.assertEqual(ss.main([t, out]), 1)
            finally:
                media_probe.probe = real
            self.assertTrue(os.path.exists(out))

    def test_probe_failure_gives_the_reason(self):
        groups, _ = ss.plan(table(row(A, R, 3.0)), lambda p: probe_missing(p))
        self.assertIn("cannot probe", groups[0]["error"])
        self.assertTrue(groups[0]["error"].endswith("file not found"))
        self.assertNotIn(A + ": " + A, groups[0]["error"])


def probe_missing(path):
    raise FileNotFoundError(path)


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPTS / "sync_stack.py"), *map(str, args)],
                              capture_output=True, text=True)

    def test_help_and_refuses_input_as_output(self):
        r = self.run_cli("--help")
        self.assertEqual(r.returncode, 0)
        self.assertIn("usage", r.stdout.lower())
        t = self.d / "sync.json"
        st.dump(table(row(A, R, 1.0)), str(t))
        r = self.run_cli(t, t)
        self.assertEqual(r.returncode, 1)
        self.assertIn("same file", r.stderr)

    def test_bad_table(self):
        t = self.d / "bad.json"
        t.write_text("{}")
        r = self.run_cli(t, self.d / "o.xml")
        self.assertEqual(r.returncode, 1)
        self.assertIn("version", r.stderr)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe not on PATH")
class WithMedia(unittest.TestCase):
    def test_end_to_end_passes_xmeml_check(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            cam, rec = d / "camA.mov", d / "rec1.wav"
            ff = ["ffmpeg", "-v", "error", "-y"]
            subprocess.run(ff + ["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24", "-f", "lavfi", "-i",
                                 "sine=frequency=440:sample_rate=48000", "-t", "3", "-c:v", "mpeg4",
                                 "-c:a", "pcm_s16le", str(cam)], check=True)
            subprocess.run(ff + ["-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000:duration=5", "-ac", "2",
                                 str(rec)], check=True)
            t = d / "sync.json"
            st.dump(table(row(str(cam), str(rec), 1.0)), str(t))
            for layout in ("multicam", "full"):
                out = d / (layout + ".xml")
                r = subprocess.run([sys.executable, str(SCRIPTS / "sync_stack.py"), str(t), str(out), "--layout",
                                    layout], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                c = subprocess.run([sys.executable, str(SCRIPTS / "xmeml_check.py"), str(out)], capture_output=True,
                                   text=True)
                self.assertEqual(c.returncode, 0, c.stdout + c.stderr)
                self.assertNotIn("<link>", out.read_text())


if __name__ == "__main__":
    unittest.main()
