from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "delivery-video" / "scripts"
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def sample(path: Path, seconds: int = 8, audio: str = "sine=frequency=440:duration=8",
           af: str | None = None) -> None:
    subprocess.run(
        [FFMPEG, "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i",
         f"testsrc2=s=1920x1080:r=30:d={seconds}", "-f", "lavfi", "-i", audio,
         *(["-af", af] if af else []),
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-movflags", "+faststart", str(path)],
        check=True, stdin=subprocess.DEVNULL,
    )


def header_duration(path: Path) -> float:
    return float(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
         str(path)], capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
    ).stdout.strip())


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg and ffprobe are required")
class RealFFmpegGateTests(unittest.TestCase):
    """The gate against real ffmpeg output: decode integrity, loudness and silence."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="dv-gate-real-")
        cls.root = Path(cls._tmp.name)
        cls.clean = cls.root / "clean.mp4"
        sample(cls.clean)
        data = cls.clean.read_bytes()
        cls.cut = {}
        for keep in (55, 97):
            path = cls.root / f"cut{keep}.mp4"
            path.write_bytes(data[:len(data) * keep // 100])
            cls.cut[keep] = path
        cls.quiet = cls.root / "quiet.mp4"
        sample(cls.quiet, af="volume=-10dB")
        cls.silent_tail = cls.root / "silent-tail.mp4"
        sample(cls.silent_tail, seconds=10, audio="sine=frequency=440:duration=4",
               af="apad=whole_dur=10")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def gate(self, video: Path) -> tuple[int, str, dict]:
        work = Path(tempfile.mkdtemp(dir=self.root, prefix="gate-"))
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "render.py"), "gate", "--video", str(video),
             "--work", str(work)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL,
        )
        report = json.loads((work / "report.json").read_text(encoding="utf-8"))
        return result.returncode, result.stdout + result.stderr, report

    def codes(self, report: dict, key: str = "hard_failures") -> list[str]:
        return [item["code"] for item in report[key]]

    def test_a_file_cut_short_of_its_promised_length_fails_the_gate(self):
        for keep, path in self.cut.items():
            with self.subTest(keep=keep):
                self.assertAlmostEqual(header_duration(path), 8.0, places=2)

                code, output, report = self.gate(path)

                self.assertEqual(code, 1, output)
                self.assertIn("GATE=FAIL", output)
                self.assertIn("M104", self.codes(report))
                self.assertEqual(report["status"], "fail")
                message = [item["message"] for item in report["hard_failures"]
                           if item["code"] == "M104"][0]
                self.assertIn("whole-file decode is not clean", message)

    def test_an_intact_file_still_passes_with_full_score(self):
        code, output, report = self.gate(self.clean)

        self.assertEqual(code, 0, output)
        self.assertIn("GATE=PASS", output)
        self.assertEqual(report["hard_failures"], [])
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["score"], {"total": 100})
        self.assertTrue(-30 <= report["checks"]["loudness_lufs"] <= -5, report["checks"])

    def test_verify_reports_a_truncated_artifact_as_a_decode_failure(self):
        build = self.root / "truncated-build"
        build.mkdir(exist_ok=True)
        shutil.copy(self.cut[55], build / "screen_demo.mp4")
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "verify_delivery.py"), str(build)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL,
        )
        output = result.stdout + result.stderr

        self.assertEqual(result.returncode, 1, output)
        self.assertIn("DELIVERY=FAIL", output)
        self.assertIn("FAIL: decode integrity: whole-file decode is not clean", output)

    def test_too_quiet_audio_fails_as_l101(self):
        code, output, report = self.gate(self.quiet)

        self.assertEqual(code, 1, output)
        self.assertIn("HARD FAIL L101", output)
        self.assertEqual(self.codes(report), ["L101"])
        self.assertLess(report["checks"]["loudness_lufs"], -30)
        self.assertIn("LUFS outside [-30,-5]", report["hard_failures"][0]["message"])

    def test_a_silence_of_five_seconds_at_the_end_fails_as_e301(self):
        code, output, report = self.gate(self.silent_tail)

        self.assertEqual(code, 1, output)
        self.assertIn("HARD FAIL E301", output)
        self.assertEqual(self.codes(report), ["E301"])
        self.assertIn("longest silence span", report["hard_failures"][0]["message"])
        spans = report["checks"]["silence_spans"]
        self.assertEqual(len(spans), 1)
        self.assertGreaterEqual(spans[0]["end"] - spans[0]["start"], 5.0)

    def test_a_container_without_a_duration_is_refused_as_m105(self):
        """A raw h264 file carries no container duration; the gate used to crash on it."""
        raw = self.root / "raw.h264"
        subprocess.run(
            [FFMPEG, "-nostdin", "-y", "-v", "error", "-i", str(self.clean), "-map", "0:v:0",
             "-c", "copy", "-f", "h264", str(raw)],
            check=True, stdin=subprocess.DEVNULL,
        )
        probed = json.loads(subprocess.run(
            [FFPROBE, "-v", "error", "-show_format", "-of", "json", str(raw)],
            capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
        ).stdout)
        self.assertNotIn("duration", probed["format"])

        code, output, report = self.gate(raw)

        self.assertEqual(code, 1, output)
        self.assertIn("GATE=FAIL", output)
        self.assertIn("HARD FAIL M105: the container reports no duration", output)
        self.assertIn("E101", self.codes(report))
        self.assertNotIn("M104", self.codes(report))
        self.assertIsNone(report["duration_s"])
        self.assertNotIn("black_spans", report["checks"])
        self.assertNotIn("Traceback", output)

    def test_a_scan_ffmpeg_cannot_run_fails_under_its_own_code(self):
        """A filter ffmpeg rejects makes the scan exit non-zero; that used to read as
        "nothing detected" and the gate passed."""
        sys.path.insert(0, str(SCRIPTS))
        import contextlib
        import io
        from unittest import mock
        import dv_gate
        import render

        work = Path(tempfile.mkdtemp(dir=self.root, prefix="gate-"))
        output = io.StringIO()
        with mock.patch.object(dv_gate, "FREEZE_FILTER", "nosuchfilter=1"), \
                mock.patch.object(dv_gate, "SILENCE_FILTER", "nosuchoption=1"), \
                contextlib.redirect_stdout(output):
            code = render.cmd_gate(self.clean, work)
        report = json.loads((work / "report.json").read_text(encoding="utf-8"))
        messages = {item["code"]: item["message"] for item in report["hard_failures"]}

        self.assertEqual(code, 1, output.getvalue())
        self.assertEqual(sorted(messages), ["E103", "M106"])
        self.assertIn("GATE=FAIL", output.getvalue())
        self.assertIn("HARD FAIL M106", output.getvalue())
        self.assertIn("HARD FAIL E103", output.getvalue())
        self.assertIn("so B101, T301 and T304 were not evaluated", messages["M106"])
        self.assertIn("so E301 was not evaluated", messages["E103"])
        self.assertIn("ffmpeg exit", messages["M106"])
        self.assertTrue(-30 <= report["checks"]["loudness_lufs"] <= -5, report["checks"])
        self.assertNotIn("black_spans", report["checks"])
        self.assertNotIn("silence_spans", report["checks"])


if __name__ == "__main__":
    unittest.main()
