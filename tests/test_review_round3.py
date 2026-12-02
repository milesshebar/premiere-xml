"""Regression tests for the third pre-release review: python3 -m unittest discover -s tests -v"""
import json
import re
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fcp7_builder import FCP7Sequence, pathurl_to_path  # noqa: E402
from test_review_fixes import meta, run  # noqa: E402


def build(d, paths):
    seq = FCP7Sequence(name="r")
    for i, p in enumerate(paths):
        seq.add_clip(meta(p, 30), start_frame=30 * i)
    return seq.write(Path(d) / "in.xml")


def paths_in(xml):
    return sorted(pathurl_to_path(u.text) for u in ET.parse(xml).getroot().iter("pathurl"))


class TestRepathMappings(unittest.TestCase):
    def test_root_mapping(self):
        with tempfile.TemporaryDirectory() as d:
            src = build(d, ["/media/c.mov", "/other/x y.mov"])
            out = Path(d) / "out.xml"
            r = run(SCRIPTS / "xmeml_repath.py", src, out, "/=/archive")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(paths_in(out), ["/archive/media/c.mov", "/archive/other/x y.mov"])

    def test_map_onto_root(self):
        with tempfile.TemporaryDirectory() as d:
            src = build(d, ["/archive/media/c.mov"])
            out = Path(d) / "out.xml"
            r = run(SCRIPTS / "xmeml_repath.py", src, out, "/archive=/")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(paths_in(out), ["/media/c.mov"])

    def test_trailing_slashes(self):
        for pair in ("/media/shoot/=/media/moved", "/media/shoot=/media/moved/", "/media/shoot/=/media/moved/"):
            with self.subTest(pair=pair), tempfile.TemporaryDirectory() as d:
                src = build(d, ["/media/shoot/c.mov", "/media/shoot2/c.mov"])
                out = Path(d) / "out.xml"
                r = run(SCRIPTS / "xmeml_repath.py", src, out, pair)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(paths_in(out), ["/media/moved/c.mov", "/media/shoot2/c.mov"])

    def test_root_mapping_in_sidecar(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            side = d / "edl.json"
            side.write_text(json.dumps({"a": "/media/c.mov"}))
            src = build(d, ["/media/c.mov"])
            r = run(SCRIPTS / "xmeml_repath.py", src, d / "out.xml", "/=/archive", "--text", side, "--do")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(json.loads(side.read_text()), {"a": "/archive/media/c.mov"})


    def test_onto_root_in_sidecar(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            side = d / "edl.json"
            side.write_text(json.dumps({"a": "/archive/media/c.mov", "b": "/archive2/x.mov"}))
            src = build(d, ["/archive/media/c.mov"])
            r = run(SCRIPTS / "xmeml_repath.py", src, d / "out.xml", "/archive=/", "--text", side, "--do")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(json.loads(side.read_text()), {"a": "/media/c.mov", "b": "/archive2/x.mov"})


class TestSidecarBackups(unittest.TestCase):
    def test_existing_backup_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            side = d / "edl.json"
            side.write_text(json.dumps({"a": "/media/shoot/c.mov"}))
            (d / "edl.json.pre-repath").write_text("EARLIER BACKUP")
            src = build(d, ["/media/shoot/c.mov"])
            for n in (1, 2):
                side.write_text(json.dumps({"a": "/media/shoot/c.mov"}))
                r = run(SCRIPTS / "xmeml_repath.py", src, d / f"out{n}.xml", "/media/shoot=/media/moved",
                        "--text", side, "--do")
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual((d / "edl.json.pre-repath").read_text(), "EARLIER BACKUP")
            backups = sorted(p.name for p in d.glob("edl.json.pre-repath*"))
            self.assertEqual(len(backups), 3, backups)
            contents = {p.read_text() for p in d.glob("edl.json.pre-repath-*")}
            self.assertIn(json.dumps({"a": "/media/shoot/c.mov"}), contents)
            self.assertEqual(json.loads(side.read_text()), {"a": "/media/moved/c.mov"})


class TestDocs(unittest.TestCase):
    def test_structure_md_matches_df_support(self):
        text = (ROOT / "references" / "structure.md").read_text()
        self.assertNotRegex(text, r"(?i)scripts write no drop-frame")

    def test_readme_states_sidecar_exception(self):
        text = (ROOT / "README.md").read_text()
        self.assertIn(".pre-repath", text)


class TestNoStoryCounts(unittest.TestCase):
    """Counts of a job's material (e.g. "12 cuts", "3 of 40 clips") read as a production history; technical numbers
    (rates, limits, tick values, table rows) are fine."""
    UNITS = r"(?:clips?|cuts|shots|files|trims|basenames|takes|segments|sequences|items|links|pairs|places|projects|" \
            r"exports|frames checked|VFX shots|interviews|cameras|cards|reels|minutes? long)"
    STORY = [re.compile(rf"(?i)(?<![\d.])\b\d[\d,]*\s+(?:of\s+\d[\d,]*\s+)?(?:visible\s+|moving\s+|matched\s+)?{UNITS}\b"),
             re.compile(r"(?i)\b\d+[- ]minute,? \d+[- ]cut\b"),
             re.compile(r"(?i)\b\d+/\d+ (?:clips|items|frames)\b"),
             re.compile(r"(?i)\b\d+ min(?:utes)? (?:newer|older|later|earlier)\b"),
             re.compile(r"(?i)\b(?:the next day|next morning|we saved|after \d+ tries)\b")]
    ALLOW = [re.compile(p) for p in (r"^\s*\|",)]   # markdown table rows hold reference values

    def test_no_story_counts(self):
        hits = []
        files = [ROOT / "SKILL.md", ROOT / "README.md", *sorted((ROOT / "references").glob("*.md")),
                 ROOT / "bridge" / "README.md", *sorted(SCRIPTS.glob("*.py")), *sorted(SCRIPTS.glob("jsx/*.jsx"))]
        for f in files:
            for n, line in enumerate(f.read_text().splitlines(), 1):
                if any(a.search(line) for a in self.ALLOW):
                    continue
                for rx in self.STORY:
                    for m in rx.finditer(line):
                        hits.append(f"{f.relative_to(ROOT)}:{n}: {m.group(0)}")
        self.assertEqual(hits, [], "\n".join(hits))


if __name__ == "__main__":
    unittest.main()
