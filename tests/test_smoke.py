"""Offline smoke tests: python3 -m unittest discover -s tests -v

Standard library only. Tests that need ffmpeg/ffprobe or node skip themselves when those are not on PATH.
Nothing here touches Premiere, Resolve, the network or anything outside a temporary directory.
"""
import json
import os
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

import fcp7_builder  # noqa: E402
from fcp7_builder import FCP7Sequence, frames_to_ppro_ticks, make_pathurl, pathurl_to_path  # noqa: E402

LIBRARIES = {"fcp7_builder.py", "media_probe.py"}  # smoke-test entry points that take a media file, no --help


def run(*args, env=None, timeout=120):
    return subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True, env=env,
                          timeout=timeout)


def video_meta(path, frames=300, channels=2):
    """A media_probe.probe()-shaped dict for a 29.97 fps 1080p clip, without ffprobe."""
    return {"path": str(path), "name": Path(path).name, "is_still": False, "is_audio_only": False,
            "duration_seconds": frames / (30000 / 1001), "duration_frames": frames, "timebase": 30, "ntsc": True,
            "width": 1920, "height": 1080, "sample_rate": 48000, "audio_channels": channels,
            "timecode": "00:00:00:00"}


def wav_meta(path, seconds=10):
    return {"path": str(path), "name": Path(path).name, "is_still": False, "is_audio_only": True,
            "duration_seconds": float(seconds), "duration_frames": round(seconds * 30000 / 1001), "timebase": 30,
            "ntsc": True, "width": 0, "height": 0, "sample_rate": 48000, "audio_channels": 1, "timecode": None}


class TestHelp(unittest.TestCase):
    def test_every_cli_answers_help(self):
        clis = sorted(p for p in SCRIPTS.glob("*.py") if p.name not in LIBRARIES)
        self.assertGreater(len(clis), 10)
        for p in clis:
            with self.subTest(script=p.name):
                r = run(p, "--help")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("usage", r.stdout.lower())


class TestBuilder(unittest.TestCase):
    def test_pathurl_encodes_like_premiere_and_round_trips(self):
        path = "/media/Salt & Pepper (v2) it's+1 café 100%.mp4"
        url = make_pathurl(path)
        self.assertTrue(url.startswith("file://localhost/"))
        self.assertIn("Salt%20&%20Pepper%20(v2)%20it's+1%20caf%C3%A9%20100%25.mp4", url)
        self.assertEqual(pathurl_to_path(url), str(Path(path).resolve()))
        self.assertEqual(pathurl_to_path(url.replace("&", "&amp;"), xml_escaped=True), str(Path(path).resolve()))

    def test_ppro_ticks(self):
        self.assertEqual(frames_to_ppro_ticks(30, 30, False), 254016000000)
        self.assertEqual(frames_to_ppro_ticks(30000, 30, True), 254016000000 * 1001)  # 30000 frames at 29.97 = 1001 s
        self.assertEqual(frames_to_ppro_ticks(524, 24, True), 524 * 10594584000)  # 23.976, as in Premiere's exports

    def test_sequence_shape(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d, "A & B (take 1).mov"), Path(d, "room tone.wav")
            seq = FCP7Sequence(name="Smoke", timebase=30, ntsc=True)
            c1 = seq.add_clip(video_meta(a), start_frame=0, duration_frames=90)
            seq.add_clip(video_meta(a), start_frame=90, duration_frames=60, source_in_frame=120)
            seq.add_clip(wav_meta(b), start_frame=0, duration_frames=150, audio_track=2)
            c1.add_marker(frame=30, name="intro", comment="starts here")
            out = seq.write(Path(d, "smoke.xml"))
            text = out.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("<?xml"))
            self.assertIn("<!DOCTYPE xmeml>", text)
            root = ET.fromstring(text)
            self.assertEqual(root.tag, "xmeml")
            self.assertEqual(root.get("version"), "4")
            self.assertEqual([c.tag for c in root], ["sequence"])
            full = [f.get("id") for f in root.iter("file") if f.find("pathurl") is not None]
            self.assertEqual(sorted(full), sorted(set(full)), "a <file id> is defined in full more than once")
            self.assertEqual(len(full), 2)
            urls = [u.text for u in root.iter("pathurl")]
            self.assertTrue(all(u.startswith("file://localhost/") for u in urls))
            self.assertTrue(any("A%20&%20B%20(take%201).mov" in u for u in urls), urls)
            for ci in root.iter("clipitem"):
                self.assertIsNotNone(ci.find("pproTicksIn"), ci.get("id"))
            self.assertEqual(len(list(root.iter("marker"))), 1)


class TestPostProcessors(unittest.TestCase):
    """Build a small XML with real (empty) media files, then run the checkers and post-processors on it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.media = self.d / "media"
        self.media.mkdir()
        self.a = self.media / "Cafe & Bar (1).mov"
        self.b = self.media / "b roll.mov"
        for p in (self.a, self.b):
            p.write_bytes(b"")
        seq = FCP7Sequence(name="Post", timebase=30, ntsc=True)
        seq.add_clip(video_meta(self.a), start_frame=0, duration_frames=90)
        seq.add_clip(video_meta(self.b), start_frame=90, duration_frames=90)
        seq.add_clip(video_meta(self.a), start_frame=180, duration_frames=60, source_in_frame=150)
        self.xml = seq.write(self.d / "post.xml")

    def tearDown(self):
        self.tmp.cleanup()

    def parse(self, p):
        return ET.parse(p).getroot()

    def test_check_passes(self):
        r = run(SCRIPTS / "xmeml_check.py", self.xml)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_check_flags_missing_media(self):
        self.b.unlink()
        r = run(SCRIPTS / "xmeml_check.py", self.xml)
        self.assertNotEqual(r.returncode, 0, r.stdout)

    def test_check_flags_duplicate_definition(self):
        text = self.xml.read_text(encoding="utf-8")
        root = ET.fromstring(text)
        full = next(f for f in root.iter("file") if f.find("pathurl") is not None)
        bare = next(f for f in root.iter("file") if f.get("id") == full.get("id") and f.find("pathurl") is None)
        frag = ET.tostring(full, encoding="unicode").strip()
        dup = self.d / "dup.xml"
        dup.write_text(text.replace(f'<file id="{bare.get("id")}" />', frag, 1)
                       .replace(f'<file id="{bare.get("id")}"/>', frag, 1), encoding="utf-8")
        self.assertGreater(dup.read_text().count("<pathurl>"), text.count("<pathurl>"))
        r = run(SCRIPTS / "xmeml_check.py", dup)
        self.assertNotEqual(r.returncode, 0, r.stdout)

    def test_link(self):
        out = self.d / "linked.xml"
        r = run(SCRIPTS / "xmeml_link.py", self.xml, out)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        root = self.parse(out)
        self.assertGreater(len(list(root.iter("link"))), 0)

    def test_canon_and_resolve_twin_parse(self):
        canon = self.d / "canon.xml"
        r = run(SCRIPTS / "premiere_canon.py", self.xml, canon, "dedup", "trans", "order")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.parse(canon)
        twin = self.d / "resolve.xml"
        r = run(SCRIPTS / "xmeml_for_resolve.py", self.xml, twin)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.parse(twin)

    def test_repath(self):
        moved = self.d / "moved"
        shutil.copytree(self.media, moved)
        out = self.d / "repathed.xml"
        r = run(SCRIPTS / "xmeml_repath.py", self.xml, out, f"{self.media.resolve()}={moved.resolve()}")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        urls = [u.text for u in self.parse(out).iter("pathurl")]
        self.assertTrue(urls and all("/moved/" in u for u in urls), urls)
        r = run(SCRIPTS / "xmeml_check.py", out)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_survey_compare_bisect(self):
        self.assertEqual(run(SCRIPTS / "xmeml_survey.py", self.xml).returncode, 0)
        r = run(SCRIPTS / "xmeml_compare.py", self.xml, "--ref", self.xml)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = run(SCRIPTS / "xmeml_bisect.py", self.xml, self.d / "bisect")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        variants = list((self.d / "bisect").glob("*.xml"))
        self.assertGreater(len(variants), 0)
        for v in variants:
            self.parse(v)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe not on PATH")
class TestWithFFmpeg(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.d = Path(cls.tmp.name)
        cls.clip = cls.d / "test clip.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30000/1001",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "3",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(cls.clip)], check=True)
        cls.srt = cls.d / "t.srt"
        cls.srt.write_text("1\n00:00:00,500 --> 00:00:01,200\nHello there.\n\n"
                           "2\n00:00:01,500 --> 00:00:02,500\nSecond line.\n", encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_probe(self):
        from media_probe import probe
        m = probe(self.clip)
        self.assertEqual((m["timebase"], m["ntsc"]), (30, True))
        self.assertEqual((m["width"], m["height"]), (640, 360))
        self.assertGreater(m["audio_channels"], 0)
        self.assertAlmostEqual(m["duration_seconds"], 3.0, delta=0.1)

    def test_srt_markers(self):
        out = self.d / "markers.xml"
        r = run(SCRIPTS / "srt_to_premiere.py", self.clip, self.srt, "--out", out, "--mode", "markers")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        root = ET.parse(out).getroot()
        self.assertEqual(len(list(root.iter("marker"))), 2)
        self.assertEqual(run(SCRIPTS / "xmeml_check.py", out).returncode, 0)

    def test_gate_scan(self):
        folder = self.d / "gate"
        folder.mkdir()
        shutil.copy(self.clip, folder / "ok.mp4")
        r = run(SCRIPTS / "ppro_gate.py", folder)  # scan only, never --fix here
        self.assertIn(r.returncode, (0, 1), r.stdout + r.stderr)
        self.assertTrue((folder / "ok.mp4").exists())


NODE_HARNESS = r"""
// Load the real panel/main.js under node with a fake CEP window whose evalScript runs the script as plain JS
// (prrun's wrapper and jsx/lib.jsx are ES3, so they run unchanged).
const vm = require("vm"), fs = require("fs");
// A tiny stand-in for Premiere's DOM: importFiles adds one sequence named after the file and counts its calls.
// File/Folder follow ExtendScript: File(path) called as a function returns a Folder for an existing folder.
let importCalls = 0;
function Folder(p) { this.fsName = p; this.exists = fs.existsSync(p) && fs.statSync(p).isDirectory(); }
function File(p) {
  if (!(this instanceof File)) return (fs.existsSync(p) && fs.statSync(p).isDirectory()) ? new Folder(p) : new File(p);
  this.fsName = p; this.exists = fs.existsSync(p);   // as in ExtendScript: true for a folder too
  this.length = (this.exists && fs.statSync(p).isFile()) ? fs.statSync(p).size : -1;
}
function fakeHost() {
  const seqs = { numSequences: 0 };
  const project = { rootItem: {}, sequences: seqs, importFiles: (paths) => {
    importCalls += 1;
    const name = paths[0].split("/").pop().replace(/\.xml$/, "");
    seqs[seqs.numSequences] = { name: name, sequenceID: "s" + seqs.numSequences }; seqs.numSequences += 1;
    return true; } };
  return { app: { project: project }, $: { sleep: () => {} }, File: File, Folder: Folder,
           importCalls: () => importCalls };
}
global.document = { getElementById: () => ({ set textContent(t) { console.log("status:", t); } }) };
// A script containing __HANG__ never returns, like evalScript behind a modal dialog.
global.window = { __adobe_cep__: { evalScript: (code, cb) => {
  if (code.indexOf("__HANG__") >= 0) return;
  let r; try { r = vm.runInNewContext(code, fakeHost()); } catch (e) { r = "EvalScript error: " + e; }
  setTimeout(() => cb(String(r)), 0);
} } };
require(process.argv[2]);
"""


@unittest.skipUnless(shutil.which("node"), "node not on PATH")
class TestBridgeProtocol(unittest.TestCase):
    """prrun against the real panel code, with HOME pointed at a temporary directory."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = {**os.environ, "HOME": str(self.home)}
        harness = self.home / "harness.js"
        harness.write_text(NODE_HARNESS)
        self.panel = subprocess.Popen(["node", str(harness), str(BRIDGE / "panel" / "main.js")], env=self.env,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(0.5)

    def tearDown(self):
        if self.panel.returncode is None:
            self.panel.kill()
            self.panel.communicate()
        self.tmp.cleanup()

    def prrun(self, *args):
        return run(BRIDGE / "bin" / "prrun", *args, env=self.env, timeout=60)

    def test_eval_round_trip(self):
        r = self.prrun("eval", "1 + 1", "--timeout", "10")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "2")
        r = self.prrun("eval", '{a: [1, "x\\"y"], b: null}', "--timeout", "10")
        self.assertEqual(json.loads(r.stdout), {"a": [1, 'x"y'], "b": None})

    def test_import_xml_helper(self):
        xml = self.home / "My Seq.xml"
        xml.write_text("<xmeml/>")
        r = self.prrun("eval", f'pb.importXml("{xml}", 0)', "--timeout", "10")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), {"returned": True, "sequences": ["My Seq"]})

    def test_import_xml_refuses_missing_file_and_folder(self):
        # importFiles on a missing path opens a modal in Premiere that blocks the bridge: refuse before calling it
        (self.home / "linked").symlink_to(self.home)           # a symlinked folder: File() does not see a Folder
        for target in (self.home / "nope.xml", self.home, self.home / "linked"):
            r = self.prrun("run", self.script(f'pb.importXml("{target}", 0); return importCalls();'), "--timeout", "10")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("no such file, or a folder", r.stderr)
        r = self.prrun("eval", "importCalls()", "--timeout", "10")
        self.assertEqual(r.stdout.strip(), "0", "importFiles was called for a path that cannot import")

    def script(self, body):
        f = self.home / "s.jsx"
        f.write_text(body)
        return f

    def test_timeout_says_premiere_has_not_returned(self):
        r = self.prrun("eval", '"__HANG__"', "--timeout", "2")
        self.assertEqual(r.returncode, 2)
        self.assertIn("accepted this script", r.stderr)
        self.assertIn("modal dialog", r.stderr)
        d = self.prrun("doctor")                      # sends nothing, so the hung script can't block it
        self.assertEqual(d.returncode, 2)
        self.assertIn("accepted a script", d.stdout)
        q = self.prrun("eval", "1", "--timeout", "2")  # queued behind the hung one: not run, and removed
        self.assertEqual(q.returncode, 2)
        self.assertIn("an earlier script", q.stderr)
        self.assertIn("removed from the inbox", q.stderr)
        self.assertEqual(list((self.home / ".local/state/premiere-bridge/inbox").glob("*.jsx")), [])

    def test_doctor_idle_panel(self):
        self.assertEqual(self.prrun("eval", "1", "--timeout", "10").returncode, 0)
        d = self.prrun("doctor")
        self.assertIn("alive and idle", d.stdout)

    def test_refuses_replaceable_ancestor(self):
        local = self.home / ".local"
        self.assertEqual(self.prrun("eval", "1", "--timeout", "10").returncode, 0)
        os.chmod(local, 0o777)
        try:
            r = self.prrun("eval", "1", "--timeout", "2")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("writable by others", r.stderr)
            self.assertEqual(list((local / "state/premiere-bridge/inbox").glob("*.jsx")), [])
            time.sleep(0.5)
            os.chmod(local, 0o1777)                   # sticky: entries can't be renamed away by others
            self.assertEqual(self.prrun("eval", "1", "--timeout", "10").returncode, 0)
        finally:
            os.chmod(local, 0o755)

    def test_panel_refuses_replaceable_ancestor(self):
        local = self.home / ".local"
        self.assertEqual(self.prrun("eval", "1", "--timeout", "10").returncode, 0)
        os.chmod(local, 0o777)
        time.sleep(0.5)
        self.panel.kill()
        out, _ = self.panel.communicate()
        os.chmod(local, 0o755)
        self.assertIn("refusing to run:", out)
        self.assertIn("writable by others", out)

    @unittest.skipUnless(sys.platform == "darwin", "macOS ACLs")
    def test_refuses_acl_on_state_dir(self):
        inbox = self.home / ".local" / "state" / "premiere-bridge" / "inbox"
        self.assertEqual(self.prrun("eval", "1", "--timeout", "5").returncode, 0)
        subprocess.run(["chmod", "+a", "everyone allow list,add_file", str(inbox)], check=True)
        r = self.prrun("eval", "1", "--timeout", "2")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("ACL", r.stderr)
        self.assertEqual(list(inbox.glob("*.jsx")), [])
        subprocess.run(["chmod", "-N", str(inbox)], check=True)

    def test_script_error(self):
        r = self.prrun("eval", "nosuchname.foo", "--timeout", "10")
        self.assertEqual(r.returncode, 1)
        self.assertIn("ERR:", r.stderr)

    def test_run_file(self):
        script = self.home / "s.jsx"
        script.write_text("var x = pb.TPS; return x / 1000;")
        r = self.prrun("run", script, "--timeout", "10")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "254016000")

    def test_refuses_symlinked_state_dir(self):
        state = self.home / ".local" / "state"
        shutil.rmtree(state / "premiere-bridge", ignore_errors=True)
        state.mkdir(parents=True, exist_ok=True)
        elsewhere = self.home / "elsewhere"
        elsewhere.mkdir()
        (state / "premiere-bridge").symlink_to(elsewhere)
        r = self.prrun("eval", "1", "--timeout", "2")
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("symlink", r.stderr)
        self.assertFalse((elsewhere / "inbox").exists(), "prrun wrote through a symlinked state directory")

    def test_install_copies_panel(self):
        r = self.prrun("install")
        self.assertEqual(r.returncode, 0, r.stderr)
        dest = self.home / "Library" / "Application Support" / "Adobe" / "CEP" / "extensions" / "premiere-bridge"
        self.assertTrue((dest / "CSXS" / "manifest.xml").exists())



class TestBridgeDiagnosis(unittest.TestCase):
    """prrun's diagnose() on hand-made liveness files (no panel, no Premiere)."""

    def setUp(self):
        from importlib.machinery import SourceFileLoader
        import types
        loader = SourceFileLoader("prrun_mod", str(BRIDGE / "bin" / "prrun"))
        self.m = types.ModuleType(loader.name); self.m.__file__ = loader.path; loader.exec_module(self.m)
        self.tmp = tempfile.TemporaryDirectory()
        self.m.STATE = Path(self.tmp.name)
        self.m.premiere_uptime = lambda: None

    def tearDown(self):
        self.tmp.cleanup()

    def files(self, inst, busy_id=None, busy_age=0, alive_age=0):
        now = time.time()
        a = self.m.STATE / f"alive-{inst}"
        a.write_text("1"); os.utime(a, (now - alive_age, now - alive_age))
        if busy_id: (self.m.STATE / f"busy-{inst}").write_text(json.dumps({"id": busy_id, "since": (now - busy_age) * 1000}))

    def test_script_taken_by_second_instance_is_not_called_unrun(self):
        self.files("aaa", "S1", busy_age=100)     # headless entry stuck behind a dialog
        self.files("bbb", "S2", busy_age=3)       # visible entry took S2; it waits inside Premiere
        msg = self.m.diagnose("S2", claimed=True)
        self.assertIn("accepted this script", msg)
        self.assertNotIn("not run", msg)
        self.files("bbb")                          # (no busy for S2 at all, but the panel took it)
        (self.m.STATE / "busy-bbb").unlink()
        msg = self.m.diagnose("S2", claimed=True)
        self.assertIn("an earlier script", msg)
        self.assertIn("do not re-send", msg)
        self.assertIn("not run (removed", self.m.diagnose("S2", claimed=False))

    def test_leftover_busy_marker_of_a_dead_premiere_is_ignored(self):
        self.files("zzz", "S1", busy_age=5000, alive_age=4900)
        self.assertIn("Premiere is not running", self.m.diagnose())
        self.m.premiere_uptime = lambda: 60       # a newer Premiere whose panel never loaded
        msg = self.m.diagnose()
        self.assertNotIn("accepted", msg)
        self.assertIn("heartbeat is stale", msg)
        self.m.premiere_uptime = lambda: 9000     # the same Premiere, frozen: the marker counts
        self.assertIn("accepted a script", self.m.diagnose())

if __name__ == "__main__":
    unittest.main()
