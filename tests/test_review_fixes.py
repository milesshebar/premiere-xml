"""Regression tests for the pre-release review findings: python3 -m unittest discover -s tests -v

Standard library only; tests that need ffmpeg/ffprobe skip themselves without them.
"""
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
BRIDGE = ROOT / "bridge"
sys.path.insert(0, str(SCRIPTS))

import fcp7_builder  # noqa: E402
import media_probe  # noqa: E402
from fcp7_builder import FCP7Sequence, frames_to_ppro_ticks, pathurl_to_path  # noqa: E402

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def run(*args, timeout=180):
    return subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True, timeout=timeout)


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


def meta(path, frames, timebase=30, ntsc=True, channels=2, width=1920, tc="00:00:00:00", audio_only=False):
    fps = timebase * 1000 / 1001 if ntsc else timebase
    return {"path": str(path), "name": Path(path).name, "is_still": False, "is_audio_only": audio_only,
            "duration_seconds": frames / fps, "duration_frames": frames, "timebase": timebase, "ntsc": ntsc,
            "width": 0 if audio_only else width, "height": 0 if audio_only else 1080, "sample_rate": 48000,
            "audio_channels": channels, "timecode": tc}


LEVEL_FILTER = ("<filter><effect><name>Audio Levels</name><effectid>audiolevels</effectid>"
                "<effectcategory>audiolevels</effectcategory><effecttype>audiolevels</effecttype>"
                "<mediatype>audio</mediatype><parameter authoringApp=\"PremierePro\"><parameterid>level</parameterid>"
                "<name>Level</name><valuemin>0</valuemin><valuemax>3.98109</valuemax><value>{level}</value>"
                "</parameter>{extra}</effect></filter>")
SPEED_PARAM = "<parameter><parameterid>speed</parameterid><name>speed</name><value>{speed}</value></parameter>"


def with_audio_filter(xml_text, level="1", speed=None):
    """Insert an Audio Levels filter (and optionally a speed parameter) into the first audio clipitem."""
    i = xml_text.index('-audio"')
    j = xml_text.index("</clipitem>", i)
    extra = SPEED_PARAM.format(speed=speed) if speed is not None else ""
    return xml_text[:j] + LEVEL_FILTER.format(level=level, extra=extra) + xml_text[j:]


class TestRates(unittest.TestCase):
    def test_integer_and_ntsc_rates_are_distinct(self):
        cases = {"24/1": (24, False), "24000/1001": (24, True), "25/1": (25, False), "30/1": (30, False),
                 "30000/1001": (30, True), "48/1": (48, False), "48000/1001": (48, True), "50/1": (50, False),
                 "60/1": (60, False), "60000/1001": (60, True), "2997/100": (30, True), "11/1": (11, False)}
        for r, want in cases.items():
            with self.subTest(rate=r):
                self.assertEqual(media_probe._classify_rate(r), want)

    def test_media_probe_help(self):
        for cli in ("media_probe.py", "fcp7_builder.py"):
            r = run(SCRIPTS / cli, "--help")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("usage", r.stdout.lower())


class TestTicks(unittest.TestCase):
    def test_integer_tick_math(self):
        big = 10 ** 15 + 7
        self.assertEqual(frames_to_ppro_ticks(big, 30, True), big * 254016000000 * 1001 // 30000)
        self.assertEqual(frames_to_ppro_ticks(big, 24, True), big * 10594584000)
        self.assertEqual(frames_to_ppro_ticks(big, 25, False), big * 10160640000)
        self.assertIsInstance(frames_to_ppro_ticks(3, 7, False), int)


class TestTimecode(unittest.TestCase):
    def build(self, m):
        seq = FCP7Sequence(name="tc", timebase=m["timebase"], ntsc=m["ntsc"])
        seq.add_clip(m, start_frame=0, duration_frames=10)
        return ET.fromstring(seq.to_xml_string().split("\n", 2)[2])

    def test_drop_frame_start_timecode(self):
        root = self.build(meta("/m/df.mov", 100, tc="01:00:00;00"))
        tc = root.find(".//file/timecode")
        self.assertEqual(tc.findtext("frame"), "107892")
        self.assertEqual(tc.findtext("displayformat"), "DF")
        self.assertEqual(tc.findtext("string"), "01:00:00;00")
        root = self.build(meta("/m/df60.mov", 100, timebase=60, tc="00:10:00;00"))
        self.assertEqual(root.find(".//file/timecode/frame").text, "35964")  # 36000 nominal - 4 x 9 dropped minutes
        root = self.build(meta("/m/df60b.mov", 100, timebase=60, tc="00:01:00;04"))
        self.assertEqual(root.find(".//file/timecode/frame").text, "3600")

    def test_drop_frame_rejected_where_undefined(self):
        with self.assertRaises(ValueError):
            self.build(meta("/m/df25.mov", 100, timebase=25, ntsc=False, tc="01:00:00;00"))
        with self.assertRaises(ValueError):
            self.build(meta("/m/bad.mov", 100, tc="00:01:00;00"))  # ;00 at a minute not divisible by 10 doesn't exist

    def test_ndf_unchanged(self):
        root = self.build(meta("/m/ndf.mov", 100, tc="01:00:00:00"))
        tc = root.find(".//file/timecode")
        self.assertEqual((tc.findtext("frame"), tc.findtext("displayformat")), ("108000", "NDF"))


class TestMixedRateClamp(unittest.TestCase):
    def test_lengths_agree(self):
        seq = FCP7Sequence(name="mixed", timebase=24, ntsc=False)
        seq.add_clip(meta("/m/a25.mov", 37, timebase=25, ntsc=False), start_frame=0)
        seq.add_clip(meta("/m/b25.mov", 37, timebase=25, ntsc=False), start_frame=100, source_in_frame=1)
        root = ET.fromstring(seq.to_xml_string().split("\n", 2)[2])
        ends = []
        for ci in root.iter("clipitem"):
            start, end = int(ci.findtext("start")), int(ci.findtext("end"))
            i, o, d = int(ci.findtext("in")), int(ci.findtext("out")), int(ci.findtext("duration"))
            self.assertEqual(end - start, o - i, ci.get("id"))
            self.assertLessEqual(o, d, ci.get("id"))
            ends.append(end)
        self.assertEqual(int(root.find("sequence/duration").text), max(ends))


class TestAudioOnlyMarkers(unittest.TestCase):
    def test_builder_keeps_markers_without_video(self):
        seq = FCP7Sequence(name="aud")
        c = seq.add_clip(meta("/m/a.wav", 300, channels=1, audio_only=True), start_frame=0)
        c.add_marker(frame=30, name="quote", comment="hello")
        root = ET.fromstring(seq.to_xml_string().split("\n", 2)[2])
        self.assertEqual([m.findtext("name") for m in root.iter("marker")], ["quote"])

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not on PATH")
    def test_srt_on_wav(self):
        with tempfile.TemporaryDirectory() as d:
            wav, srt, out = Path(d, "a.wav"), Path(d, "a.srt"), Path(d, "a.xml")
            ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "3", wav)
            srt.write_text("1\n00:00:00,500 --> 00:00:01,000\nOne.\n\n2\n00:00:01,500 --> 00:00:02,000\nTwo.\n")
            r = run(SCRIPTS / "srt_to_premiere.py", wav, srt, "--out", out)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(len(list(ET.parse(out).getroot().iter("marker"))), 2)


class TestPaths(unittest.TestCase):
    def test_file_url_forms(self):
        self.assertEqual(pathurl_to_path("file:///Volumes/A%20B/x+y&z.mov"), "/Volumes/A B/x+y&z.mov")
        self.assertEqual(pathurl_to_path("file://localhost/Volumes/A%20B/x.mov"), "/Volumes/A B/x.mov")
        self.assertEqual(pathurl_to_path("file:/Volumes/x.mov"), "/Volumes/x.mov")
        self.assertEqual(pathurl_to_path("/plain/path.mov"), "/plain/path.mov")

    def test_repath_respects_directory_boundaries_and_does_not_cascade(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d).resolve()
            for sub in ("shoot", "shoot2", "moved", "final"):
                (d / sub).mkdir()
                (d / sub / "c.mov").write_bytes(b"")
            seq = FCP7Sequence(name="r")
            seq.add_clip(meta(d / "shoot" / "c.mov", 60), start_frame=0)
            seq.add_clip(meta(d / "shoot2" / "c.mov", 60), start_frame=60)
            seq.add_clip(meta(d / "moved" / "c.mov", 60), start_frame=120)
            src, dst = seq.write(d / "in.xml"), d / "out.xml"
            r = run(SCRIPTS / "xmeml_repath.py", src, dst, f"{d}/shoot={d}/moved", f"{d}/moved/={d}/final/")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            paths = sorted({pathurl_to_path(u.text) for u in ET.parse(dst).getroot().iter("pathurl")})
            self.assertEqual(paths, sorted({f"{d}/moved/c.mov", f"{d}/shoot2/c.mov", f"{d}/final/c.mov"}))


class TestAliasedOutput(unittest.TestCase):
    def test_post_processors_refuse_to_overwrite_input(self):
        with tempfile.TemporaryDirectory() as d:
            seq = FCP7Sequence(name="alias")
            seq.add_clip(meta(Path(d, "c.mov"), 60), start_frame=0)
            x = seq.write(Path(d, "x.xml"))
            os.symlink(x, Path(d, "alias.xml"))
            before = x.read_bytes()
            spec = Path(d, "spec.json")
            spec.write_text("{}")
            cases = [("premiere_canon.py", x, x, "dedup"), ("xmeml_link.py", x, Path(d, "alias.xml")),
                     ("xmeml_for_resolve.py", x, x), ("xmeml_repath.py", x, x, "/a=/b"),
                     ("xmeml_fold_gain.py", x, spec, x, Path(d, "res.json")), ("xmeml_speed.py", x, Path(d, "e.json"), x)]
            Path(d, "e.json").write_text("[]")
            for script, *args in cases:
                with self.subTest(script=script):
                    r = run(SCRIPTS / script, *args)
                    self.assertNotEqual(r.returncode, 0, r.stdout)
                    self.assertIn("same file", (r.stdout + r.stderr).lower())
                    self.assertEqual(x.read_bytes(), before)


class TestGainAndSpeed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def xml(self, level="1", speed=None, media=None):
        seq = FCP7Sequence(name="g", timebase=30, ntsc=False)
        m = meta(media or self.d / "a.wav", 90, timebase=30, ntsc=False, channels=1, audio_only=True)
        seq.add_clip(m, start_frame=0, duration_frames=60)
        p = self.d / "g.xml"
        p.write_text(with_audio_filter(seq.to_xml_string(), level=level, speed=speed), encoding="utf-8")
        return p

    def test_fold_gain_zero_level_is_silence(self):
        x = self.xml(level="0")
        cid = ET.parse(x).getroot().find(".//audio//clipitem").get("id")
        gains = self.d / "gains.json"
        gains.write_text(json.dumps({cid: 6}))
        r = run(SCRIPTS / "xmeml_fold_gain.py", x, gains, self.d / "out.xml", self.d / "res.json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads((self.d / "res.json").read_text()), {})

    def test_fold_gain_rejects_non_finite_gain(self):
        x = self.xml()
        cid = ET.parse(x).getroot().find(".//audio//clipitem").get("id")
        gains = self.d / "gains.json"
        gains.write_text('{"%s": Infinity}' % cid)
        r = run(SCRIPTS / "xmeml_fold_gain.py", x, gains, self.d / "out.xml", self.d / "res.json")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.d / "out.xml").exists())

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not on PATH")
    def test_mix_check_zero_level_and_bad_speeds(self):
        ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "3", self.d / "a.wav")
        r = run(SCRIPTS / "xmeml_mix_check.py", self.xml(level="0"), "--json", self.d / "rows.json", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        for speed in ("0", "-50", "inf", "nan"):
            with self.subTest(speed=speed):
                r = run(SCRIPTS / "xmeml_mix_check.py", self.xml(speed=speed), timeout=30)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("speed", r.stderr.lower())


class TestStringoutRoot(unittest.TestCase):
    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not on PATH")
    def test_flat_folder(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for n in ("one.mp4", "two.mp4"):
                ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x240:rate=24", "-t", "1", "-pix_fmt", "yuv420p", d / n)
            self.assertEqual(run(SCRIPTS / "probe_tree.py", d).returncode, 0)
            r = run(SCRIPTS / "build_stringout.py", d, "--out", d / "s.xml")
            self.assertEqual(r.returncode, 0, r.stderr)
            names = {ci.findtext("name") for ci in ET.parse(d / "s.xml").getroot().iter("clipitem")}
            self.assertTrue({"one.mp4", "two.mp4"} <= names, names)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not on PATH")
class TestGateNeverLosesOriginals(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "sub").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def gate(self, *extra):
        return run(SCRIPTS / "ppro_gate.py", self.root, "--workers", "1", *extra, timeout=300)

    def test_existing_backup_is_kept(self):
        src = self.root / "sub" / "clip.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x240:rate=25", "-t", "1", "-c:v", "mpeg4", src)
        original = src.read_bytes()
        z = self.root / "z_source" / "sub"
        z.mkdir(parents=True)
        (z / "clip.mp4").write_bytes(b"EARLIER BACKUP")
        self.assertEqual(self.gate().returncode, 0)
        r = self.gate("--fix")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((z / "clip.mp4").read_bytes(), b"EARLIER BACKUP")
        backups = [p for p in z.iterdir() if p.name != "clip.mp4"]
        self.assertEqual([p.read_bytes() for p in backups], [original])
        self.assertEqual(media_probe._ffprobe(str(src))["streams"][0]["codec_name"], "h264")

    def test_gif_never_overwrites_png(self):
        gif, png = self.root / "sub" / "anim.gif", self.root / "sub" / "anim.png"
        ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x64:rate=5", "-t", "1", gif)
        png.write_bytes(b"MY PNG")
        self.gate()
        r = self.gate("--fix")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertEqual(png.read_bytes(), b"MY PNG")
        self.assertTrue(gif.exists())

    def test_failed_transcode_leaves_original(self):
        bad = self.root / "sub" / "broken.mp4"
        bad.write_bytes(b"not really a video" * 100)
        self.gate()
        r = self.gate("--fix")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertEqual(bad.read_bytes(), b"not really a video" * 100)
        leftovers = [p.name for p in (self.root / "sub").iterdir() if p.name != "broken.mp4"]
        self.assertEqual(leftovers, [])


class TestBridgeContract(unittest.TestCase):
    def test_lib_has_no_openfcpxml_helper(self):
        lib = (BRIDGE / "jsx" / "lib.jsx").read_text()
        self.assertNotIn("app.openFCPXML(", lib)
        self.assertIn("pb.importXml", lib)

    def test_readme_says_timeout_is_not_cancellation(self):
        text = (BRIDGE / "README.md").read_text().lower()
        self.assertIn("not cancellation", text)
        self.assertIn("per user", text)


if __name__ == "__main__":
    unittest.main()
