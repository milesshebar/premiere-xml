"""xmeml_sync_check.py: XML pairing and window math, verdict logic, and (with ffmpeg) end-to-end sign and verdicts."""
import json
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from array import array
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import xmeml_sync_check as sc  # noqa: E402
from fcp7_builder import FCP7Sequence  # noqa: E402
from test_smoke import run, video_meta, wav_meta  # noqa: E402

FPS = 30000 / 1001
SECONDS = 12
SR = 16000


def write_noise(path, seed, seconds=SECONDS, silent=False):
    """Speech-like noise: bursts of noise at random levels, 16 kHz mono 16-bit."""
    rnd = random.Random(seed)
    buf = array("h")
    while len(buf) < seconds * SR:
        n = int(rnd.uniform(0.05, 0.3) * SR)
        amp = 0 if silent else rnd.choice((0, 3000, 9000, 16000))
        buf.extend(int(rnd.uniform(-1, 1) * amp) for _ in range(n))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(buf[:seconds * SR].tobytes())


class TestLogic(unittest.TestCase):
    def test_verdicts(self):
        tol = 1 / FPS
        self.assertEqual(sc.verdict([0.001, -0.01, 0.0], 3, tol)[0], "pass")
        v, why = sc.verdict([0.067, 0.066, 0.068], 3, tol)
        self.assertEqual(v, "fail")
        self.assertIn("later", why)
        self.assertIn("earlier", sc.verdict([-0.2, -0.2, -0.2], 3, tol)[1])
        v, why = sc.verdict([0.0, 0.2, 0.0], 3, tol)
        self.assertEqual((v, "disagree" in why), ("fail", True))

    def test_unmeasurable_is_never_a_pass(self):
        tol = 1 / FPS
        self.assertEqual(sc.verdict([None, None, None], 3, tol)[0], "unmeasurable")
        self.assertEqual(sc.verdict([0.0, None, None], 3, tol)[0], "unmeasurable")
        self.assertEqual(sc.verdict([0.0, 0.0, None], 3, tol)[0], "pass")  # a majority measured

    def test_windows_span_the_overlap(self):
        w, starts = sc.window_starts(10.0, 70.0, 3, 20.0)
        self.assertEqual((w, starts), (20.0, [10.0, 30.0, 50.0]))
        w, starts = sc.window_starts(0.0, 6.0, 3, 20.0)  # short overlap: windows shrink, still spread
        self.assertEqual(w, 2.0)
        self.assertAlmostEqual(starts[-1] + w, 6.0)

    def test_pairs_and_source_time(self):
        with tempfile.TemporaryDirectory() as d:
            cam, rec = Path(d, "camA.mov"), Path(d, "rec1.wav")
            seq = FCP7Sequence(name="T", timebase=30, ntsc=True)
            seq.add_clip(video_meta(cam, 300), start_frame=30, duration_frames=240, source_in_frame=60)
            seq.add_clip(wav_meta(rec, 20), start_frame=0, duration_frames=300, audio_track=2)
            out = seq.write(Path(d, "t.xml"))
            import xml.etree.ElementTree as ET
            fps, pairs = sc.parse_pairs(ET.parse(out).getroot())
            self.assertAlmostEqual(fps, FPS)
            self.assertEqual(len(pairs), 1)  # the camera's own audio is not a recorder
            p = pairs[0]
            self.assertEqual((p["lo"], p["hi"]), (30, 270))
            self.assertAlmostEqual(p["cam"]["src0"], 60 / FPS, places=6)  # source second at the clip's start
            self.assertEqual(p["rec"]["src0"], 0.0)
            self.assertEqual(p["rec"]["path"], str(rec.resolve()))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe not on PATH")
class TestEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (SCRIPTS / "audio_sync.py").exists():
            raise unittest.SkipTest("audio_sync.py (issue 1) is not on this branch yet")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.d = Path(cls.tmp.name)
        cls.rec = cls.d / "rec1.wav"
        cls.other = cls.d / "rec2.wav"
        cls.quiet = cls.d / "rec3.wav"
        cls.cam = cls.d / "camA.mov"
        write_noise(cls.rec, 1)
        write_noise(cls.other, 2)
        write_noise(cls.quiet, 3, silent=True)
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=c=gray:s=64x48:r=30000/1001:d={SECONDS}",
                        "-i", str(cls.rec), "-c:v", "mpeg4", "-c:a", "pcm_s16le", "-shortest", "-y", str(cls.cam)],
                       check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def xml(self, rec, start=0, source_in=0, name="t.xml", timebase=30, ntsc=True, cam_in=0, dur=300):
        seq = FCP7Sequence(name="T", timebase=timebase, ntsc=ntsc)
        seq.add_clip(video_meta(self.cam, SECONDS * 30), start_frame=0, duration_frames=dur, source_in_frame=cam_in)
        seq.add_clip(wav_meta(rec, SECONDS), start_frame=start, duration_frames=dur - start,
                     source_in_frame=source_in, audio_track=2)
        return seq.write(self.d / name)

    def check(self, xml, *extra):
        out = self.d / "out.json"
        out.unlink(missing_ok=True)
        r = run(SCRIPTS / "xmeml_sync_check.py", xml, "--window-s", "3", "--json", out, *extra, timeout=300)
        return r, (json.loads(out.read_text())["pairs"][0] if out.exists() else None)

    def test_correct_passes(self):
        r, p = self.check(self.xml(self.rec))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(p["verdict"], "pass")
        self.assertEqual(len(p["windows"]), 3)

    def test_two_frames_late_fails_and_pins_the_sign(self):
        r, p = self.check(self.xml(self.rec, start=2, name="late.xml"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(p["verdict"], "fail")
        self.assertAlmostEqual(p["lag_frames"], 2.0, delta=0.3)  # recorder placed later: positive

    def test_two_frames_early_is_negative(self):
        r, p = self.check(self.xml(self.rec, source_in=2, name="early.xml"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertAlmostEqual(p["lag_frames"], -2.0, delta=0.3)

    def test_mixed_rate_25fps_sequence_with_29_97_sources(self):
        # sources are 29.97 (wav entered as 30 NTSC); the sequence is 25. In points land on whole 25 fps frames
        # (rounded up, as the builder writes them): 30 native frames -> 26, 33 native frames -> 28 sequence frames
        r, p = self.check(self.xml(self.rec, timebase=25, ntsc=False, cam_in=30, source_in=30, dur=250, name="m1.xml"))
        self.assertEqual((r.returncode, p["verdict"]), (0, "pass"), r.stdout + r.stderr)
        r, p = self.check(self.xml(self.rec, timebase=25, ntsc=False, cam_in=30, source_in=33, dur=250, name="m2.xml"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertAlmostEqual(p["lag_frames"], -2.0, delta=0.3)  # recorder 2 sequence frames ahead: negative

    def test_unrelated_and_silent_audio_are_unmeasurable_not_pass(self):
        for rec in (self.other, self.quiet):
            r, p = self.check(self.xml(rec, name="u.xml"))
            self.assertEqual(p["verdict"], "unmeasurable", r.stdout)
            self.assertEqual(r.returncode, 3)

    def test_missing_media_is_unmeasurable(self):
        x = self.xml(self.rec, name="m.xml")
        self.rec.rename(self.d / "gone.wav")
        try:
            r, p = self.check(x)
        finally:
            (self.d / "gone.wav").rename(self.rec)
        self.assertEqual((p["verdict"], r.returncode), ("unmeasurable", 3))
        self.assertIn("missing media", p["why"])

    def test_bad_xml_is_a_message_not_a_traceback(self):
        bad = self.d / "bad.xml"
        for text in ("<xmeml", "<xmeml version='4'/>", "<xmeml><sequence><rate><timebase>30</timebase></rate>"
                     "<media><video><track><clipitem><file id='f'/></clipitem></track></video></media></sequence>"
                     "</xmeml>"):
            bad.write_text(text)
            r = run(SCRIPTS / "xmeml_sync_check.py", bad)
            self.assertEqual(r.returncode, 1, text)
            self.assertNotIn("Traceback", r.stderr)
            self.assertIn("cannot read", r.stderr)

    def test_speed_change_without_a_filter_is_unmeasurable(self):
        x = self.xml(self.rec, name="sp.xml")
        text = x.read_text().replace("<end>300</end>", "<end>450</end>", 1)  # picture stretched to 1.5x its source
        sp = self.d / "sp2.xml"
        sp.write_text(text)
        r, p = self.check(sp)
        self.assertEqual((p["verdict"], r.returncode), ("unmeasurable", 3), r.stdout)
        self.assertIn("speed change", p["why"])

    def test_refuses_output_over_input(self):
        x = self.xml(self.rec, name="same.xml")
        r = run(SCRIPTS / "xmeml_sync_check.py", x, "--json", x)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("same file", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
