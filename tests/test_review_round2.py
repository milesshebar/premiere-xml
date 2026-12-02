"""Regression tests for the second pre-release review: python3 -m unittest discover -s tests -v"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
BRIDGE = ROOT / "bridge"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fcp7_builder import FCP7Sequence, pathurl_to_path  # noqa: E402
from test_review_fixes import HAVE_FFMPEG, ffmpeg, meta, run  # noqa: E402
from test_smoke import NODE_HARNESS  # noqa: E402


class TestGateTempFiles(unittest.TestCase):
    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not on PATH")
    def test_never_deletes_a_file_it_did_not_create(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            bad = d / "broken.mp4"
            bad.write_bytes(b"junk" * 100)
            self.assertEqual(run(SCRIPTS / "ppro_gate.py", d, "--workers", "1").returncode, 0)
            # Files that look like any temp name the gate might pick, made before the run.
            decoys = [d / ".broken.ppro_gate-decoy.mp4", d / ".broken.ppro_gate.mp4"]
            for p in decoys:
                p.write_bytes(b"MINE")
            r = run(SCRIPTS / "ppro_gate.py", d, "--fix", "--workers", "1")
            self.assertNotEqual(r.returncode, 0)
            for p in decoys:
                self.assertEqual(p.read_bytes(), b"MINE", p.name)
            extra = {p.name for p in d.iterdir()} - {"broken.mp4", ".ppro_bad.json"} - {p.name for p in decoys}
            self.assertEqual(extra, set())

    def test_temp_name_is_exclusive(self):
        src = (SCRIPTS / "ppro_gate.py").read_text()
        self.assertIn("mkstemp", src)
        self.assertNotRegex(src, r"ppro_gate-\{os\.getpid\(\)\}")


class TestStringoutContiguous(unittest.TestCase):
    def test_mixed_rate_clips_abut(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            cache = {}
            for n in ("a.mov", "b.mov"):
                m = meta(d / "grp" / n, 37, timebase=25, ntsc=False)
                cache[m["path"]] = m
            (d / "grp").mkdir()
            (d / "cache.json").write_text(json.dumps(cache))
            r = run(SCRIPTS / "build_stringout.py", d, "--out", d / "s.xml", "--probe-cache", d / "cache.json",
                    "--gap-min", "0", "--timebase", "24")
            self.assertEqual(r.returncode, 0, r.stderr)
            v = ET.parse(d / "s.xml").getroot().find(".//video/track")
            spans = [(int(c.findtext("start")), int(c.findtext("end"))) for c in v.iter("clipitem")]
            self.assertEqual(len(spans), 2, spans)
            self.assertEqual(spans[0][1], spans[1][0], spans)


class TestNoScriptOverwritesItsInput(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        seq = FCP7Sequence(name="x")
        seq.add_clip(meta(self.d / "c.mov", 60), start_frame=0)
        self.xml = seq.write(self.d / "S_nolinks.xml")
        self.before = self.xml.read_bytes()

    def tearDown(self):
        self.tmp.cleanup()

    def assertRefused(self, *args):
        r = run(*args)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("same file", (r.stdout + r.stderr).lower())
        self.assertEqual(self.xml.read_bytes(), self.before)

    def test_bisect(self):
        self.assertRefused(SCRIPTS / "xmeml_bisect.py", self.xml, self.d, "--only", "nolinks")

    def test_resolve_interop_json(self):
        self.assertRefused(SCRIPTS / "resolve_interop_check.py", self.xml, self.xml, "--project", "p")

    def test_mix_check_outputs(self):
        self.assertRefused(SCRIPTS / "xmeml_mix_check.py", self.xml, "--json", self.xml)

    def test_srt_to_premiere(self):
        srt = self.d / "x.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHi\n")
        media = self.d / "c.mov"
        media.write_bytes(b"media")
        r = run(SCRIPTS / "srt_to_premiere.py", media, srt, "--out", srt)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("same file", (r.stdout + r.stderr).lower())
        self.assertEqual(srt.read_text(), "1\n00:00:00,000 --> 00:00:01,000\nHi\n")

    def test_stringout_cache(self):
        (self.d / "cache.json").write_text("{}")
        r = run(SCRIPTS / "build_stringout.py", self.d, "--out", self.d / "cache.json",
                "--probe-cache", self.d / "cache.json")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual((self.d / "cache.json").read_text(), "{}")

    def test_probe_tree_cache_is_not_media(self):
        media = self.d / "clip.mp4"
        media.write_bytes(b"media")
        r = run(SCRIPTS / "probe_tree.py", self.d, "--out", media)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(media.read_bytes(), b"media")


class TestRepathPunctuation(unittest.TestCase):
    def test_names_with_quotes_and_commas_are_not_boundaries(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d).resolve()
            dirs = ["shoot", "shoot's", "shoot,old", "shoot (2)", "shoot&co", "shoot+1", "moved"]
            seq = FCP7Sequence(name="p")
            for i, sub in enumerate(dirs):
                (d / sub).mkdir()
                (d / sub / "c, it's.mov").write_bytes(b"")
                seq.add_clip(meta(d / sub / "c, it's.mov", 30), start_frame=30 * i)
            (d / "shoot").joinpath("x").mkdir()
            src, dst = seq.write(d / "in.xml"), d / "out.xml"
            r = run(SCRIPTS / "xmeml_repath.py", src, dst, f"{d}/shoot={d}/moved")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            got = sorted(pathurl_to_path(u.text) for u in ET.parse(dst).getroot().iter("pathurl"))
            want = sorted(f"{d}/{s}/c, it's.mov" for s in dirs[1:] + ["moved"])
            self.assertEqual(got, want)

    def test_whole_file_prefix_and_sidecar(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d).resolve()
            side = d / "edl.json"
            side.write_text(json.dumps({"a": f"{d}/shoot/x.mov", "b": f"{d}/shoot's/x.mov", "c": f"{d}/shoot"}))
            seq = FCP7Sequence(name="p")
            seq.add_clip(meta(d / "shoot" / "x.mov", 30), start_frame=0)
            src = seq.write(d / "in.xml")
            r = run(SCRIPTS / "xmeml_repath.py", src, d / "out.xml", f"{d}/shoot={d}/moved", "--text", side, "--do")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(json.loads(side.read_text()),
                             {"a": f"{d}/moved/x.mov", "b": f"{d}/shoot's/x.mov", "c": f"{d}/moved"})


@unittest.skipUnless(shutil.which("node"), "node not on PATH")
class TestBridgeRefusesUnsafeDirs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = {**os.environ, "HOME": str(self.home)}
        self.state = self.home / ".local" / "state" / "premiere-bridge"

    def tearDown(self):
        self.tmp.cleanup()

    def prrun(self, *args):
        return subprocess.run([sys.executable, str(BRIDGE / "bin" / "prrun"), *args], capture_output=True, text=True,
                              env=self.env, timeout=60)

    def test_world_writable_inbox_is_refused_not_repaired(self):
        (self.state / "inbox").mkdir(parents=True)
        (self.state / "outbox").mkdir()
        os.chmod(self.state, 0o700)
        os.chmod(self.state / "outbox", 0o700)
        os.chmod(self.state / "inbox", 0o777)
        planted = self.state / "inbox" / "planted.jsx"
        planted.write_text("1")
        r = self.prrun("eval", "1", "--timeout", "2")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("refusing", r.stderr)
        self.assertEqual(os.stat(self.state / "inbox").st_mode & 0o777, 0o777, "prrun silently chmodded the inbox")

    def test_panel_skips_files_not_owned_by_user(self):
        src = (BRIDGE / "panel" / "main.js").read_text()
        self.assertIn("st.uid === process.getuid()", src)   # the claimed file itself must be the user's
        self.assertIn("!mine", src)


class TestDocsMatchCode(unittest.TestCase):
    def test_timecode_doc_describes_df_support(self):
        text = (ROOT / "references" / "timecode.md").read_text()
        self.assertNotRegex(text, r"(?i)(written|converted|relabell?ed) as NDF|DF (is|gets) (converted|written) as NDF")
        self.assertIn("df_timecode_to_frames", text)

    def test_bridge_readme_has_no_cancellation_promise(self):
        text = (BRIDGE / "README.md").read_text()
        self.assertNotRegex(text, r"(?i)can'?t run later|never (runs|run) later")

    def test_readme_codec_grouping_matches_media_md(self):
        text = (ROOT / "README.md").read_text()
        self.assertNotIn("DNxHD, DV, MJPEG/PNG, with AAC, MP3 or PCM audio), so", text)


class TestNoIncidentStories(unittest.TestCase):
    # Story-shaped phrases that tie a note to one production; the specific counts removed in review stay out of here
    # on purpose, so this file doesn't re-publish them.
    PATTERNS = [r"(?i)\b(for|lost|cost) a day\b", r"(?i)silent deliver", r"(?i)\bshipped\b", r"::PostProcess",
                r"(?i)\b\d+ (trims|basenames) (fixed|on one)", r"(?i)a batch of \d+ XMLs"]

    def test_tree_has_no_listed_incident_details(self):
        hits = []
        try:   # the release's own files only (a checkout may hold untracked notes)
            listed = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True, check=True)
            candidates = [ROOT / f for f in listed.stdout.splitlines()]
        except (OSError, subprocess.CalledProcessError):
            candidates = list(ROOT.rglob("*"))
        for p in candidates:
            if ".git" in p.parts or "tests" in p.parts or not p.is_file():
                continue
            try:
                text = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for pat in self.PATTERNS:
                for m in re.finditer(pat, text):
                    hits.append(f"{p.relative_to(ROOT)}: {pat}")
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
