"""Offset table schema: round trip, every validation error, sign convention, merge, CLI."""
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPT))

import sync_table as st  # noqa: E402


def row(take="/media/camA.mov", ref="/media/rec1.wav", offset=12.5, status="locked", basis=("audio",), **kw):
    return st.new_pair(take, ref, offset, status, basis, **kw)


def table(*pairs):
    return {"version": 1, "pairs": list(pairs)}


class SyncTableTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "sync.json")

    def bad(self, t, text):
        with self.assertRaisesRegex(ValueError, text):
            st.validate(t)

    def test_round_trip_sorted_and_stable(self):
        a = row(score=118.0, ncc=0.31, ref_channel=0, take_channel=2)
        b = row(take="/media/camB.mov", status="none", offset=None)
        st.dump(table(b, a), self.path)
        first = Path(self.path).read_text()
        self.assertEqual(st.load(self.path)["pairs"], [a, b])
        st.dump(st.load(self.path), self.path)
        self.assertEqual(Path(self.path).read_text(), first)
        self.assertIn('\n "pairs"', first)  # indent=1

    def test_sign_convention(self):
        # ref_t = take_t + offset_s: a take whose first sample lands 12.5 s into the recorder.
        p = row(offset=12.5)
        self.assertEqual(3.0 + p["offset_s"], 15.5)
        early = row(offset=-4.0)  # take starts 4 s before the recording
        st.validate(table(early))
        self.assertEqual(0.0 + early["offset_s"], -4.0)

    def test_validation_errors(self):
        self.bad({"version": 2, "pairs": []}, "version")
        self.bad({"version": 1}, "pairs")
        self.bad(table(row(status="maybe")), "unknown status")
        self.bad(table(row(basis=[])), "basis")
        self.bad(table(row(basis=["magic"])), "basis")
        self.bad(table(row(basis="audio")), "basis")
        self.bad(table(row(take="camA.mov")), "absolute path")
        self.bad(table(row(ref="rec1.wav")), "absolute path")
        self.bad(table(row(offset=None)), "finite number")
        self.bad(table(row(offset=float("nan"))), "finite number")
        self.bad(table(row(offset=float("inf"), status="unsure")), "finite number")
        self.bad(table(row(offset=None, status="rejected")), "say why")
        self.bad(table(row(offset=None, status="rejected", note="  ")), "say why")
        self.bad(table(row(), row(offset=99.0)), "duplicate")
        self.bad(table(row(score="high")), "score")
        self.bad(table(row(ref_channel=-1)), "ref_channel")
        self.bad(table(row(chunks=[{"t_s": 1.0, "offset_s": "x"}])), "chunks")
        self.bad(table(row(chunks=5)), "chunks")
        self.bad(table(row(drift_ppm=float("nan"))), "drift_ppm")
        st.validate(table(row(drift_ppm=12.5, chunks=[{"t_s": 1.0, "offset_s": 2.0, "score": 30.0, "ncc": 0.4}])))
        bad = row()
        bad["extra"] = 1
        self.bad(table(bad), "unknown field")
        with self.assertRaises(ValueError):
            row(bogus=1)
        st.validate(table(row(offset=None, status="rejected", note="same event in two files")))
        st.validate(table(row(), row(basis=["hand"])))  # same files, different basis: allowed

    def test_dump_refuses_to_overwrite_media(self):
        media = os.path.join(self.tmp.name, "rec1.wav")
        Path(media).write_bytes(b"x")
        with self.assertRaisesRegex(ValueError, "refusing"):
            st.dump(table(row(ref=media)), media)
        self.assertEqual(Path(media).read_bytes(), b"x")
        self.assertFalse(os.path.exists(self.path))
        with self.assertRaises(ValueError):  # invalid tables are never written
            st.dump(table(row(status="maybe")), self.path)
        self.assertFalse(os.path.exists(self.path))

    def test_merge_and_pairs_for(self):
        a = row()
        h = row(basis=["hand"], offset=12.4, score=None)
        a2 = row(offset=12.6)
        m = st.merge(table(a), table(h, a2))
        self.assertEqual(len(m["pairs"]), 2)
        self.assertEqual(st.pairs_for(m, take="/media/camA.mov", status="locked")[0]["offset_s"], 12.6)
        self.assertEqual(len(st.pairs_for(m)), 2)
        self.assertEqual(st.pairs_for(m, ref="/media/other.wav"), [])
        self.assertEqual(len(st.pairs_for(m, status=("locked", "unsure"))), 2)
        self.assertEqual(copy.deepcopy(a)["offset_s"], 12.5)  # inputs untouched

    def test_cli(self):
        st.dump(table(row(), row(take="/media/camB.mov", status="unsure"),
                      row(take="/media/camC.mov", status="none", offset=None)), self.path)
        r = subprocess.run([sys.executable, str(SCRIPT / "sync_table.py"), "check", self.path],
                           capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "locked 1, unsure 1, rejected 0, none 1"))
        Path(self.path).write_text(json.dumps({"version": 9, "pairs": []}))
        r = subprocess.run([sys.executable, str(SCRIPT / "sync_table.py"), "check", self.path],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("version", r.stderr)
        r = subprocess.run([sys.executable, str(SCRIPT / "sync_table.py"), "--help"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertIn("check", r.stdout)


if __name__ == "__main__":
    unittest.main()
