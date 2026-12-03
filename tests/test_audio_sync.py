"""audio_sync: correlator, decoding and the offset finder, on short synthetic audio. ffmpeg tests skip without it."""
import array
import contextlib
import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import audio_sync as A  # noqa: E402
import sync_table  # noqa: E402

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
FILE_SR = 4000


def noise(seconds, seed, sr=FILE_SR, amp=12):
    """White noise in bursts (a speech-like on/off envelope), array('h')."""
    rng = random.Random(seed)
    raw = rng.randbytes(int(seconds * sr))
    out = array.array("h", [0]) * len(raw)
    step = sr // 8
    for i in range(0, len(raw), step):
        g = amp * (rng.random() ** 2 * 2 + 0.2) if rng.random() > 0.15 else 0
        out[i:i + step] = array.array("h", [int((b - 128) * g) for b in raw[i:i + step]])
    return out


def read_wav(path):
    with wave.open(str(path), "rb") as w:
        out = array.array("h")
        out.frombytes(w.readframes(w.getnframes()))
        return out


def write_wav(path, channels, sr=FILE_SR):
    """channels: list of array('h') of equal length."""
    n = len(channels[0])
    inter = array.array("h", [0]) * (n * len(channels))
    for c, ch in enumerate(channels):
        inter[c::len(channels)] = ch
    with wave.open(str(path), "wb") as w:
        w.setnchannels(len(channels))
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(inter.tobytes())


class TestXcorr(unittest.TestCase):
    def brute(self, a, b):
        return [sum(a[i + k] * b[i] for i in range(len(b)) if 0 <= i + k < len(a))
                for k in range(-(len(b) - 1), len(a))]

    def test_matches_brute_force_including_negative_lags_and_odd_lengths(self):
        rng = random.Random(5)
        for la, lb in [(1, 1), (7, 3), (3, 7), (10, 10), (9, 4), (4, 9), (31, 17)]:
            a = [rng.randint(-127, 127) for _ in range(la)]
            b = [rng.randint(-127, 127) for _ in range(lb)]
            out, first = A.xcorr(a, b)
            self.assertEqual((out, first), (self.brute(a, b), -(lb - 1)), (la, lb))
            part, f2 = A.xcorr(a, b, lags=(-(lb - 1) // 2, la // 2))
            self.assertEqual(part, self.brute(a, b)[f2 + lb - 1:f2 + lb - 1 + len(part)])

    def test_large_values_and_zeros(self):
        a, b = [32767, -32768, 5, 0, 7], [-32768, 32767, 1]
        self.assertEqual(A.xcorr(a, b)[0], self.brute(a, b))
        self.assertEqual(A.xcorr([0, 0, 0], [0, 0])[0], [0] * 4)

    def test_sign_positive_lag_means_a_lags_b(self):
        out, first = A.xcorr([0, 0, 0, 5, 9], [5, 9])
        self.assertEqual(first + out.index(max(out)), 3)


class TestMeasure(unittest.TestCase):
    def test_offsets_with_the_table_sign(self):
        sr = 1000
        ref = list(noise(60, 1, sr))
        for true in (12.345, -3.0, 52.0):
            start = round(true * sr)
            take = [(ref[i + start] // 2 if 0 <= i + start < len(ref) else 0) for i in range(15 * sr)]
            m = A.measure(ref, take, sr, min_overlap_s=8)
            self.assertAlmostEqual(m["offset_s"], true, delta=0.0005)
            self.assertGreater(m["score"], 20)
            self.assertGreater(m["ncc"], 0.9)
        w = A.measure(ref, take, sr, guess_s=51.0, window_s=2.0, min_overlap_s=8)
        self.assertAlmostEqual(w["offset_s"], 52.0, delta=0.0005)
        far = A.measure(ref, take, sr, guess_s=10.0, window_s=2.0, min_overlap_s=8)
        self.assertLess(far["score"], 10)


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class TestFfmpeg(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    def test_channels_levels_decode(self):
        n = FILE_SR * 3
        quiet, loud = array.array("h", [0]) * n, noise(3, 3)
        wav = self.d / "four.wav"
        write_wav(wav, [quiet, quiet, loud, quiet])
        self.assertEqual(A.audio_channels(str(wav)), 4)
        lv = A.channel_levels(str(wav))
        self.assertEqual(len(lv), 4)
        self.assertGreater(lv[2], -40)
        self.assertLess(lv[0], -80)
        got = A.decode(str(wav), 2000)            # loudest channel
        self.assertAlmostEqual(len(got), 3 * 2000, delta=40)
        self.assertGreater(max(map(abs, got)), 100)
        self.assertLess(max(map(abs, A.decode(str(wav), 2000, channel=0))), 5)
        part = A.decode(str(wav), 2000, channel=2, start_s=1.0, dur_s=1.0)
        self.assertAlmostEqual(len(part), 2000, delta=40)

    def test_channels_across_streams(self):
        mk = self.d / "two.mkv"
        a, b = self.d / "a.wav", self.d / "b.wav"
        write_wav(a, [noise(2, 1)])
        write_wav(b, [array.array("h", [0]) * (FILE_SR * 2)])
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(a), "-i", str(b), "-map", "0:a", "-map", "1:a",
                        "-c", "pcm_s16le", str(mk)], check=True)
        self.assertEqual(A.audio_channels(str(mk)), 2)
        lv = A.channel_levels(str(mk))
        self.assertGreater(lv[0], lv[1] + 40)

    def test_one_pass_over_a_multi_stream_file(self):
        """Large camera files interleave audio with picture: every ffmpeg call that reads a channel reads most of
        the file, so levels and the coarse decode of all candidate channels must each be one call."""
        import glob
        import tempfile
        n = 30 * FILE_SR
        quiet = array.array("h", [0]) * n
        loud = noise(30, 4)
        ins = []
        for i, ch in enumerate((quiet, quiet, loud, noise(30, 5))):
            write_wav(self.d / ("s%d.wav" % i), [ch])
            ins += ["-i", str(self.d / ("s%d.wav" % i))]
        take = self.d / "four.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-y", *ins, "-map", "0:a", "-map", "1:a", "-map", "2:a", "-map",
                        "3:a", "-c", "pcm_s16le", str(take)], check=True)
        calls = []
        real = subprocess.run

        def spy(cmd, *a, **k):
            if cmd and cmd[0] == "ffmpeg":
                calls.append(cmd)
            return real(cmd, *a, **k)

        with mock.patch.object(A.subprocess, "run", spy):
            lv = A.channel_levels(str(take))
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(lv), 4)
            self.assertTrue(lv[2] > -60 and lv[3] > -60 and lv[0] < -80, lv)
            del calls[:]
            got = A.decode_many(str(take), 1000, [3, 2, 0])
            self.assertEqual(len(calls), 1)
            self.assertEqual(sorted(got), [0, 2, 3])
            self.assertGreater(max(map(abs, got[2])), 50)
            self.assertLess(max(map(abs, got[0])), 5)
            for c in calls:
                self.assertIn("-vn", c)
                self.assertIn("-sn", c)
            # a whole run: one levels pass and one coarse pass read the take; the chunk checks read a span only (-t)
            ref = self.d / "ref_one_pass.wav"
            write_wav(ref, [loud])
            del calls[:]
            root = self.d / "tmproot"                       # this test's own temp root: other runs cannot disturb it
            root.mkdir()
            with mock.patch.object(tempfile, "tempdir", str(root)):
                A.run([str(ref)], [str(take)], None, fast())
            on_take = [c for c in calls if str(take) in c]
            levels = [c for c in on_take if "-filter_complex" in c]
            coarse = [c for c in on_take if any(x.endswith(".raw") for x in c)]
            probes = [c for c in on_take if c not in levels and c not in coarse]
            self.assertEqual((len(levels), len(coarse)), (1, 1), on_take)
            self.assertGreaterEqual(len(probes), 2)
            for c in probes:
                self.assertIn("-t", c)
                self.assertEqual(c.count("-map"), 1)
            self.assertEqual(glob.glob(os.path.join(str(root), "audio_sync_*")), [])

    def test_raw_decodes_are_deleted_when_no_pair_needs_them(self):
        wav = self.d / "x.wav"
        write_wav(wav, [noise(2, 1)])
        coarse = A.Coarse(fast())
        try:
            coarse.get(str(wav), 0)
            raw = [os.path.join(dp, f) for dp, _, fs in os.walk(coarse.tmp.name) for f in fs]
            self.assertEqual(len(raw), 1)
            coarse.release(str(wav))
            self.assertFalse(os.path.exists(raw[0]))
            self.assertEqual(coarse.files, {})
        finally:
            coarse.close()
        self.assertFalse(os.path.exists(coarse.tmp.name))

    def test_sigterm_removes_the_temporary_decodes(self):
        import glob
        import signal
        import time
        root = self.d / "tmproot2"
        root.mkdir()
        ref, take = self.d / "r.wav", self.d / "t.wav"
        write_wav(ref, [noise(60, 1)])
        write_wav(take, [noise(30, 2)])
        env = dict(os.environ, TMPDIR=str(root))
        p = subprocess.Popen([sys.executable, str(SCRIPTS / "audio_sync.py"), "--ref", str(ref), "--take", str(take),
                              "--out", str(self.d / "o.json"), "--coarse-sr", "1000", "--refine-sr", str(FILE_SR)],
                             env=env, stderr=subprocess.PIPE)
        try:
            for _ in range(2000):                       # wait for the run's temp dir to exist
                if glob.glob(os.path.join(str(root), "audio_sync_*")) or p.poll() is not None:
                    break
                time.sleep(0.005)
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
            p.wait(timeout=60)
        finally:
            p.stderr.close()
            if p.poll() is None:
                p.kill()
        self.assertEqual(glob.glob(os.path.join(str(root), "audio_sync_*")), [])

    def test_refuses_online_only_file(self):
        wav = self.d / "x.wav"
        write_wav(wav, [noise(1, 1)])

        class Fake:
            st_flags = A.SF_DATALESS

        with mock.patch("audio_sync.os.stat", return_value=Fake()):
            with self.assertRaisesRegex(A.SyncError, "online-only"):
                A.decode(str(wav), 2000, channel=0)

    def test_require_decimal_names_the_problem(self):
        with mock.patch.dict(sys.modules, {"_decimal": None}):
            with self.assertRaisesRegex(A.SyncError, "libmpdec"):
                A.require_decimal()


def fast(**kw):
    """Cheap rates for tests: files at 4 kHz, search at 1 kHz."""
    return A.Opts(coarse_sr=1000, refine_sr=FILE_SR, band=(100, 1400), quiet=True, **kw)


def mix(parts, n):
    """Sum of (start_sample, gain, array) parts into n samples."""
    out = [0] * n
    for start, gain, arr in parts:
        for i in range(max(0, -start), min(len(arr), n - start)):
            out[start + i] += int(arr[i] * gain)
    return array.array("h", [max(-32768, min(32767, v)) for v in out])


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class TestFinder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = cls.d = Path(cls.tmp.name)
        sr = FILE_SR
        cls.room = noise(80, 11)                              # what the recorder hears
        write_wav(d / "rec1.wav", [cls.room])

        def take(name, start_s, secs, gain=0.5, mic=21, delay=0.0, echo=0.0):
            n = int(secs * sr)
            at = round(start_s * sr)
            seg = array.array("h", cls.room[max(0, at):max(0, at) + n])
            parts = [(max(0, -at), gain, seg)]
            if delay:
                parts = [(p[0] + round(delay * sr), p[1], p[2]) for p in parts]
            if echo:
                parts.append((parts[0][0] + int(0.06 * sr), echo, seg))
            parts.append((0, 1.0, noise(secs, mic, amp=6)))
            write_wav(d / name, [mix(parts, n)])
            return str(d / name)

        cls.paths = {
            "plain": take("a.wav", 30.1235, 30),
            "early": take("b.wav", -5.0, 30, mic=22),          # starts 5 s before the recording
            "distant": take("c.wav", 41.0, 30, gain=0.25, mic=23, delay=0.2, echo=0.1),
            "unrelated": str(d / "u.wav"),
        }
        write_wav(d / "u.wav", [noise(30, 99)])
        four = d / "quad.wav"
        quiet = array.array("h", [0]) * (30 * sr)
        mono = array.array("h", read_wav(take("tmp.wav", 12.0, 30, mic=24)))
        write_wav(four, [quiet, quiet, mono, quiet])
        cls.paths["ch3"] = str(four)
        cls.table = A.run([str(d / "rec1.wav")], list(cls.paths.values()), None, fast(same_device="none"))
        cls.rows = {k: sync_table.pairs_for(cls.table, take=v)[0] for k, v in cls.paths.items()}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_exact_offsets_within_1ms_including_before_the_recording(self):
        self.assertEqual(self.rows["plain"]["status"], "locked", self.rows["plain"])
        self.assertAlmostEqual(self.rows["plain"]["offset_s"], 30.1235, delta=0.001)
        self.assertEqual(self.rows["early"]["status"], "locked", self.rows["early"])
        self.assertAlmostEqual(self.rows["early"]["offset_s"], -5.0, delta=0.001)

    def test_noisy_echoey_delayed_distant_mic_locks_and_reports_the_delay(self):
        r = self.rows["distant"]
        self.assertEqual(r["status"], "locked", r)
        self.assertAlmostEqual(r["offset_s"], 41.0 - 0.2, delta=0.001)    # the 0.2 s sound delay is kept, not fixed

    def test_unrelated_take_is_none_and_stats_are_still_written(self):
        r = self.rows["unrelated"]
        self.assertEqual(r["status"], "none", r)
        self.assertIsNone(r["offset_s"])
        self.assertIsNotNone(r["score"])
        self.assertTrue(r["note"])

    def test_audio_on_channel_3_with_silent_first_channels(self):
        r = self.rows["ch3"]
        self.assertEqual(r["status"], "locked", r)
        self.assertEqual(r["take_channel"], 2)
        self.assertAlmostEqual(r["offset_s"], 12.0, delta=0.001)

    def test_row_carries_the_measured_stats(self):
        r = self.rows["plain"]
        for k in ("score", "ncc", "second_ratio", "halves_ms", "overlap_s", "drift_ppm", "chunks"):
            self.assertIsNotNone(r[k], k)
        self.assertGreaterEqual(len(r["chunks"]), 2)
        self.assertEqual(r["basis"], ["audio"])
        sync_table.validate(self.table)

    def test_wrong_seed_falls_back_to_the_full_search_and_says_so(self):
        take, ref = self.paths["plain"], str(self.d / "rec1.wav")
        wrong = {"version": 1, "pairs": [sync_table.new_pair(take, ref, 70.0, "unsure", ["clock"])]}
        t = A.run([ref], [take], wrong, fast(window_s=5.0))
        r = t["pairs"][0]
        self.assertEqual(r["status"], "locked", r)
        self.assertAlmostEqual(r["offset_s"], 30.1235, delta=0.001)
        self.assertIn("full search used", r["note"])
        right = {"version": 1, "pairs": [sync_table.new_pair(take, ref, 30.0, "unsure", ["clock"])]}
        r = A.run([ref], [take], right, fast(window_s=5.0))["pairs"][0]
        self.assertEqual(r["status"], "locked", r)
        self.assertIn("narrowed", r["note"])

    def test_same_device_clips_overlapping_on_one_recording_are_both_rejected(self):
        sub = self.d / "camA"
        sub.mkdir(exist_ok=True)
        ref = str(self.d / "rec1.wav")
        for name, at in (("1.wav", 10.0), ("2.wav", 30.0)):
            n = 30 * FILE_SR
            at_s = round(at * FILE_SR)
            write_wav(sub / name, [array.array("h", [v // 2 for v in self.room[at_s:at_s + n]])])
        takes = [str(sub / "1.wav"), str(sub / "2.wav")]
        t = A.run([ref], takes, None, fast(same_device="folder"))
        self.assertEqual([p["status"] for p in t["pairs"]], ["rejected", "rejected"], t["pairs"])
        self.assertIn("one device", t["pairs"][0]["note"])
        t = A.run([ref], takes, None, fast(devices=[("camA", "*/camA/*.wav")]))      # declared by glob
        self.assertEqual([p["status"] for p in t["pairs"]], ["rejected", "rejected"])
        t = A.run([ref], takes, None, fast())                                        # nothing declared: no guess
        self.assertEqual([p["status"] for p in t["pairs"]], ["locked", "locked"])

    def test_two_recorders_in_one_folder_both_lock_a_clip_by_default(self):
        sr = FILE_SR
        lav = self.d / "lavs"
        lav.mkdir(exist_ok=True)
        write_wav(lav / "lavA.wav", [self.room[:60 * sr]])
        write_wav(lav / "lavB.wav", [self.room[5 * sr:65 * sr]])        # started 5 s later
        at = round(12.5 * sr)
        clip = array.array("h", [v // 2 for v in self.room[at:at + 30 * sr]])
        write_wav(self.d / "phone.wav", [clip])
        refs = [str(lav / "lavA.wav"), str(lav / "lavB.wav")]
        t = A.run(refs, [str(self.d / "phone.wav")], None, fast())
        self.assertEqual([p["status"] for p in t["pairs"]], ["locked", "locked"], t["pairs"])
        self.assertAlmostEqual(t["pairs"][0]["offset_s"], 12.5, delta=0.001)
        self.assertAlmostEqual(t["pairs"][1]["offset_s"], 7.5, delta=0.001)
        t = A.run(refs, [str(self.d / "phone.wav")], None, fast(devices=[("lav", "*/lavs/*")]))
        self.assertEqual([p["status"] for p in t["pairs"]], ["rejected", "rejected"])    # only when declared

    def test_a_file_is_never_matched_against_itself(self):
        ref = str(self.d / "rec1.wav")
        self.assertEqual(A.run([ref], [ref], None, fast())["pairs"], [])
        link = self.d / "rec1_link.wav"
        if not link.exists():
            os.symlink(ref, link)
        self.assertEqual(A.run([ref], [str(link)], None, fast())["pairs"], [])

    def test_seeded_lock_looks_for_a_competing_peak_outside_its_window(self):
        take, ref = self.paths["plain"], str(self.d / "rec1.wav")
        seed = {"version": 1, "pairs": [sync_table.new_pair(take, ref, 30.0, "unsure", ["clock"])]}
        r = A.run([ref], [take], seed, fast(window_s=2.0))["pairs"][0]
        self.assertEqual(r["status"], "locked", r)
        self.assertIn("narrowed", r["note"])
        self.assertLess(r["second_ratio"], 999)         # measured over seed +- 5 windows, not 0 competitors

    def test_seeded_search_does_not_lock_a_weaker_peak_when_a_stronger_one_sits_outside_the_window(self):
        sr = FILE_SR
        take = self.paths["plain"]
        at = round(30.1235 * sr)
        seg = self.room[at:at + 30 * sr]
        sub = self.d / "decoy"
        sub.mkdir(exist_ok=True)
        ref = str(sub / "rec_decoy.wav")
        write_wav(ref, [mix([(0, 1, self.room), (70 * sr, 0.3, seg), (70 * sr, 1, noise(30, 77))], 100 * sr)])
        # (a weak, noisy copy of the take's audio at 70 s)
        seed = {"version": 1, "pairs": [sync_table.new_pair(take, ref, 70.0, "unsure", ["clock"])]}
        r = A.run([ref], [take], seed, fast(window_s=10.0))["pairs"][0]
        # inside the window only the weak copy is visible; the wider look sees the real peak at ~30 s and refuses it,
        # so the lock comes from the full search instead
        self.assertAlmostEqual(r["offset_s"], 30.1235, delta=0.001)
        self.assertIn("full search used", r["note"])

    def test_cli_exit_codes_and_refusals(self):
        out = self.d / "out.json"
        args = ["--ref", str(self.d / "rec1.wav"), "--out", str(out), "--coarse-sr", "1000",
                "--refine-sr", str(FILE_SR), "--band", "100:1400"]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(A.main(args + ["--take", self.paths["plain"]]), 0)
            self.assertEqual(A.main(args + ["--take", self.paths["plain"], self.paths["unrelated"]]), 1)
        self.assertEqual(sync_table.load(str(out))["pairs"][0]["status"], "locked")
        self.assertIn("a person confirms", err.getvalue())
        with self.assertRaises(SystemExit) as cm:
            with contextlib.redirect_stderr(err):
                A.main(["--ref", str(self.d / "rec1.wav"), "--take", self.paths["plain"],
                        "--out", self.paths["plain"]])
        self.assertIn("same file", str(cm.exception))


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class TestSequentialAndDrift(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    def test_same_loud_event_in_two_sequential_recordings_is_rejected(self):
        sr = FILE_SR
        event = noise(14, 5, amp=30)
        rec1 = mix([(0, 1, noise(60, 6)), (40 * sr, 1, event)], 60 * sr)
        rec2 = mix([(0, 1, noise(50, 7)), (20 * sr, 1, event)], 50 * sr)
        (self.d / "rec").mkdir()
        write_wav(self.d / "rec" / "rec1.wav", [rec1])
        write_wav(self.d / "rec" / "rec2.wav", [rec2])
        write_wav(self.d / "take.wav", [mix([(0, 0.5, event), (0, 1, noise(14, 8, amp=5))], 14 * sr)])
        t = A.run([str(self.d / "rec" / "rec1.wav"), str(self.d / "rec" / "rec2.wav")],
                  [str(self.d / "take.wav")], None, fast(same_device="folder"))
        self.assertEqual([p["status"] for p in t["pairs"]], ["rejected", "rejected"], t["pairs"])
        self.assertIn("sequential", t["pairs"][0]["note"])

    def test_100_ppm_resample_is_flagged_by_chunk_disagreement(self):
        sr = 4000
        room = noise(250, 31, sr)
        write_wav(self.d / "rec.wav", [room])
        k = 1 + 100e-6                                     # the take's clock is 100 ppm off
        n = 230 * sr
        take = array.array("h", [room[int(i * k) + 5 * sr] // 2 for i in range(n)])
        write_wav(self.d / "take.wav", [take])
        r = A.run([str(self.d / "rec.wav")], [str(self.d / "take.wav")], None,
                  fast(max_halves_ms=10.0))["pairs"][0]
        # The default limit is 40 ms (a frame), and this 230 s take drifts about 18 ms, so the test passes the
        # old 10 ms limit explicitly instead of making the take 400 s long.
        self.assertNotEqual(r["status"], "locked", r)
        self.assertIn("disagree", r["note"])
        self.assertAlmostEqual(r["drift_ppm"], 100, delta=30)
        self.assertGreater(r["halves_ms"], 10)
        default = A.run([str(self.d / "rec.wav")], [str(self.d / "take.wav")], None, fast())["pairs"][0]
        self.assertAlmostEqual(default["drift_ppm"], 100, delta=30)           # drift is reported either way


class TestRunChecks(unittest.TestCase):
    def test_known_relative_offset_between_two_refs_must_agree(self):
        row = lambda ref, off: sync_table.new_pair("/m/t.mov", ref, off, "locked", ["audio"], note="")
        a, b = row("/m/a.wav", 100.0), row("/m/b.wav", 95.0)
        known = [sync_table.new_pair("/m/b.wav", "/m/a.wav", 5.0, "locked", ["hand"])]    # a_t = b_t + 5
        A.check_run([a, b], {}, known)
        self.assertEqual((a["status"], b["status"]), ("locked", "locked"))
        a, b = row("/m/a.wav", 100.0), row("/m/b.wav", 90.0)
        A.check_run([a, b], {}, known)
        self.assertEqual((a["status"], b["status"]), ("rejected", "rejected"))
        self.assertIn("known offset", a["note"])
        a, b = row("/m/a.wav", 100.0), row("/m/b.wav", 90.0)                    # an unsure seed row is not "known"
        A.check_run([a, b], {}, [dict(known[0], status="unsure")])
        self.assertEqual((a["status"], b["status"]), ("locked", "locked"))


class TestRefusals(unittest.TestCase):
    def test_online_only_files_are_rejected_with_a_plain_note_not_hung_on(self):
        class Fake:
            st_flags = A.SF_DATALESS

        with mock.patch("audio_sync.os.stat", return_value=Fake()):
            t = A.run(["/media/rec1.wav"], ["/media/camA.mov"], None, A.Opts(quiet=True))
        r = t["pairs"][0]
        self.assertEqual(r["status"], "rejected")
        self.assertIn("online-only", r["note"])
        sync_table.validate(t)


class TestClocks(unittest.TestCase):
    def test_riff_bext_ixml_and_rf64(self):
        import struct
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bext = bytearray(602)
        bext[338:346] = struct.pack("<II", 48000 * 3600 & 0xFFFFFFFF, 48000 * 3600 >> 32)
        ixml = b"<BWFXML><TIMESTAMP_SAMPLES_SINCE_MIDNIGHT_HI>0</TIMESTAMP_SAMPLES_SINCE_MIDNIGHT_HI>" \
               b"<TIMESTAMP_SAMPLES_SINCE_MIDNIGHT_LO>96000</TIMESTAMP_SAMPLES_SINCE_MIDNIGHT_LO>" \
               b"<TIMESTAMP_SAMPLE_RATE>48000</TIMESTAMP_SAMPLE_RATE></BWFXML>"
        fmt = struct.pack("<HHIIHH", 1, 1, 48000, 96000, 2, 16)

        def chunk(cid, body):
            return cid + struct.pack("<I", len(body)) + body + (b"\0" if len(body) & 1 else b"")

        def build(magic, extra=b"", data_size=None):
            body = b"WAVE" + extra + chunk(b"fmt ", fmt) + chunk(b"bext", bytes(bext)) + chunk(b"iXML", ixml)
            data = b"\0" * 8
            body += b"data" + struct.pack("<I", len(data) if data_size is None else data_size) + data
            return magic + struct.pack("<I", len(body)) + body

        p1, p2, p3 = (os.path.join(tmp.name, n) for n in ("a.wav", "b.wav", "c.wav"))
        open(p1, "wb").write(build(b"RIFF"))
        ds64 = chunk(b"ds64", struct.pack("<QQQI", 0, 8, 4, 0))
        open(p2, "wb").write(build(b"RF64", ds64, 0xFFFFFFFF))
        open(p3, "wb").write(b"not a wav at all")
        for p in (p1, p2):
            meta = A.read_riff(p)
            self.assertEqual((meta["sample_rate"], meta["time_reference"]), (48000, 48000 * 3600))
            self.assertEqual(A._ixml_start(meta["ixml"], 48000), 2.0)
        self.assertEqual(A.read_riff(p3), {})

    def test_timecode_is_converted_to_real_seconds(self):
        from fractions import Fraction as F
        self.assertEqual(A.timecode_seconds("00:00:01:12", F(24)), 1.5)
        self.assertAlmostEqual(A.timecode_seconds("01:00:00:00", F(30000, 1001)), 3603.6, places=3)
        self.assertAlmostEqual(A.timecode_seconds("01:00:00;00", F(30000, 1001)), 3600.0, delta=0.01)
        self.assertIsNone(A.timecode_seconds("garbage", F(24)))


if __name__ == "__main__":
    unittest.main()
