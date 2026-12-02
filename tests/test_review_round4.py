"""Regression tests for the fourth pre-release review: python3 -m unittest discover -s tests -v"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_review_round3 import build  # noqa: E402
from test_review_fixes import run  # noqa: E402

REPATH = SCRIPTS / "xmeml_repath.py"


class TestSidecarLeftBoundary(unittest.TestCase):
    def repath_text(self, d, content, name="side.txt"):
        side = d / name
        side.write_text(content)
        src = build(d, ["/media/c.mov"])
        r = run(REPATH, src, d / "out.xml", "/media=/archive", "--text", side, "--do")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return side.read_text()

    def test_json_plain_and_escaped(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            src = {"a": "/media/c.mov", "b": "/Volumes/x/media/d.mov", "c": "/media"}
            text = json.dumps(src) + "\n" + json.dumps(src).replace("/", "\\/")
            out = self.repath_text(d, text, "side.json").split("\n")
            want = {"a": "/archive/c.mov", "b": "/Volumes/x/media/d.mov", "c": "/archive"}
            self.assertEqual(json.loads(out[0]), want)
            self.assertEqual(json.loads(out[1]), want)
            self.assertIn("\\/archive\\/c.mov", out[1])

    def test_csv_and_urls(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            text = ("id,path,note\n1,/media/c.mov,ok\n2,/x/media/c.mov,keep\n"
                    "3,file://localhost/media/c.mov,url\n4,file:///media/c.mov,url\npath=/media/c.mov\n"
                    "/media/c.mov\n  /media/c.mov\n5,'/media/c.mov'\n")
            out = self.repath_text(d, text, "side.csv")
            self.assertEqual(out, ("id,path,note\n1,/archive/c.mov,ok\n2,/x/media/c.mov,keep\n"
                                   "3,file://localhost/archive/c.mov,url\n4,file:///archive/c.mov,url\n"
                                   "path=/archive/c.mov\n/archive/c.mov\n  /archive/c.mov\n5,'/archive/c.mov'\n"))


class TestSidecarSafety(unittest.TestCase):
    def test_dst_may_not_be_a_sidecar(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            side = d / "side.json"
            side.write_text(json.dumps({"a": "/media/c.mov"}))
            before = side.read_text()
            src = build(d, ["/media/c.mov"])
            r = run(REPATH, src, side, "/media=/archive", "--text", side, "--do")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("same file", (r.stdout + r.stderr).lower())
            self.assertEqual(side.read_text(), before)
            self.assertEqual(list(d.glob("*.pre-repath*")), [])

    def test_missing_src_touches_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            side = d / "side.json"
            side.write_text(json.dumps({"a": "/media/c.mov"}))
            before = side.read_text()
            r = run(REPATH, d / "missing.xml", d / "out.xml", "/media=/archive", "--text", side, "--do")
            self.assertNotEqual(r.returncode, 0)
            self.assertNotIn("Traceback", r.stderr)
            self.assertEqual(side.read_text(), before)
            self.assertEqual(list(d.glob("*.pre-repath*")), [])
            self.assertFalse((d / "out.xml").exists())


class TestDocsRound4(unittest.TestCase):
    def test_skill_states_sidecar_exception(self):
        self.assertIn("--text", (ROOT / "SKILL.md").read_text())

    def test_eval_cites_current_reason(self):
        evals = json.loads((ROOT / "evals" / "evals.json").read_text())
        text = " ".join(evals[2]["expected_behavior"])
        self.assertNotIn("flagged out of sync", text)
        self.assertIn("angles", text)

    def test_rate_table_names_source_types_not_suppliers(self):
        rows = [l for l in (ROOT / "references" / "timecode.md").read_text().splitlines() if "archive" in l.lower()
                and l.startswith("|")]
        self.assertEqual(len(rows), 2, rows)
        self.assertIn("US government archive film transfers", rows[0])
        self.assertIn("European news-agency archives", rows[1])


if __name__ == "__main__":
    unittest.main()
