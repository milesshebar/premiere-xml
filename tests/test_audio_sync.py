"""audio_sync: correlator, decoding and the offset finder, on short synthetic audio. ffmpeg tests skip without it."""
import array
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

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
FILE_SR = 8000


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


if __name__ == "__main__":
    unittest.main()
