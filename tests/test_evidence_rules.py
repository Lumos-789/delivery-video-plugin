import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "delivery-video" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dv_episode  # noqa: E402
import preflight  # noqa: E402
import test_preflight as base  # noqa: E402
import verify_delivery as verify  # noqa: E402

FFMPEG, FFPROBE = base.FFMPEG, base.FFPROBE
sha256 = base.sha256
BROWSER_EVIDENCE = {
    "kind": "cdp-screencast", "port": 9222, "video": "take.mp4", "size": [1920, 1080],
    "frames": 60, "video_s": 2.0, "sha256": None,
}


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg and ffprobe are required")
class EvidenceRuleTests(unittest.TestCase):
    """The three evidence rules preflight and verify share: the fingerprint, the
    recorded duration and the interval against the real take."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="dv-evidence-rules-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def browser_build(self, name: str = "screen_demo-browser") -> Path:
        build = self.root / name
        build.mkdir()
        take = build / "take.mp4"
        subprocess.run(
            [FFMPEG, "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i",
             "color=c=steelblue:s=1920x1080:r=30:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             str(take)], check=True, stdin=subprocess.DEVNULL)
        evidence = dict(BROWSER_EVIDENCE, sha256=sha256(take))
        take.with_suffix(".evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
        (build / "episode.json").write_text(json.dumps({
            "voice": "zh-CN-YunxiNeural", "rate": "+5%",
            "segments": [{"id": "s1", "label": "save", "text": "保存成功", "shot": "take.mp4",
                          "source": "browser", "start": 0.0, "end": 1.5}],
        }, ensure_ascii=False), encoding="utf-8")
        return build

    def demo_stage_build(self, name: str = "screen_demo-stage") -> Path:
        return base.PreflightBuildTests.make_build(self, name, resolution="1920x1080")

    @staticmethod
    def edit(path: Path, change) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        change(data)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def preflight(self, build: Path) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["preflight.py", str(build)]), \
                contextlib.redirect_stdout(out):
            code = preflight.main()
        return code, out.getvalue()

    def test_browser_evidence_with_another_videos_sha256_fails_preflight(self):
        build = self.browser_build("screen_demo-browser-sha")
        evidence = build / "take.evidence.json"
        self.edit(evidence, lambda data: data.__setitem__("sha256", "0" * 64))

        code, output = self.preflight(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: s1: evidence sha256 does not match take.mp4", output)

    def test_matching_browser_evidence_raises_no_evidence_error(self):
        build = self.browser_build()

        errors = dv_episode.validate(build).errors

        self.assertFalse(any("evidence" in error for error in errors), errors)

    def test_browser_evidence_duration_off_by_more_than_02s_fails_preflight(self):
        build = self.browser_build("screen_demo-browser-duration")
        evidence = build / "take.evidence.json"
        self.edit(evidence, lambda data: data.__setitem__("video_s", 2.21))

        code, output = self.preflight(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: s1: evidence duration 2.21s != source 2.00s", output)

    def test_browser_evidence_duration_within_02s_is_accepted(self):
        build = self.browser_build()
        self.edit(build / "take.evidence.json", lambda data: data.__setitem__("video_s", 2.19))

        errors = dv_episode.validate(build).errors

        self.assertFalse(any("evidence duration" in error for error in errors), errors)

    def render_build(self, build: Path) -> tuple[int, str]:
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "render.py"), "render", str(build)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL)
        return result.returncode, result.stdout + result.stderr

    def test_an_evidence_kind_that_is_not_a_string_fails_preflight_and_render(self):
        build = self.browser_build("screen_demo-browser-kind")
        self.edit(build / "take.evidence.json",
                  lambda data: data.__setitem__("kind", ["cdp-screencast"]))
        problem = "s1: evidence kind ['cdp-screencast'] is not a browser recording"

        code, output = self.preflight(build)

        self.assertEqual(code, 1, output)
        self.assertIn(f"FAIL: {problem}", output)
        self.assertIn("PREFLIGHT=FAIL", output)
        code, output = self.render_build(build)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: preflight failed; fix the material, not the thresholds:", output)
        self.assertIn(f"  - {problem}", output)
        self.assertNotIn("Traceback", output)
        self.assertFalse((build / "screen_demo.mp4").exists())

    def test_an_evidence_kind_that_is_not_a_string_fails_verify(self):
        build = self.browser_build("screen_demo-browser-kind-verify")
        errors: list[str] = []
        verify.check_shot_evidence(build.resolve(), errors, [])
        self.assertEqual(errors, [])

        self.edit(build / "take.evidence.json",
                  lambda data: data.__setitem__("kind", ["cdp-screencast"]))
        errors = []
        verify.check_shot_evidence(build.resolve(), errors, [])

        self.assertEqual(errors,
                         ["s1: evidence kind ['cdp-screencast'] is not a browser recording"])

    def test_demo_stage_evidence_with_another_videos_sha256_fails_preflight(self):
        build = self.demo_stage_build("screen_demo-stage-sha")
        evidence = build / "stage.evidence.json"
        self.edit(evidence, lambda data: data["video"].__setitem__("sha256", "0" * 64))

        code, output = self.preflight(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: s1: evidence sha256 does not match stage.mp4", output)

    def test_demo_stage_evidence_with_another_videos_sha256_fails_verify(self):
        build = self.demo_stage_build("screen_demo-stage-sha-verify")
        errors: list[str] = []
        verify.check_shot_evidence(build.resolve(), errors, [])
        self.assertEqual(errors, [])

        self.edit(build / "stage.evidence.json",
                  lambda data: data["video"].__setitem__("sha256", "0" * 64))
        errors = []
        verify.check_shot_evidence(build.resolve(), errors, [])

        self.assertEqual(errors, ["s1: evidence sha256 does not match stage.mp4"])

    def test_demo_stage_evidence_duration_off_by_more_than_02s_fails(self):
        build = self.demo_stage_build("screen_demo-stage-duration")
        self.edit(build / "stage.evidence.json",
                  lambda data: data["video"].__setitem__("duration_s", 2.5))

        code, output = self.preflight(build)
        errors: list[str] = []
        verify.check_shot_evidence(build.resolve(), errors, [])

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: s1: evidence duration 2.50s != source 2.00s", output)
        self.assertEqual(errors, ["s1: evidence duration 2.50s != source 2.00s"])

    def test_a_self_check_that_is_not_an_object_fails_preflight_and_verify(self):
        """`checks` used to be read with .get() before the type test, a traceback on
        every entry; a damaged entry is a failed self-check like any other."""
        build = self.demo_stage_build("screen_demo-stage-checks-shape")
        self.edit(build / "stage.evidence.json", lambda data: data.__setitem__(
            "checks", ["not-an-object", {"id": "stage", "passed": True}, {"passed": False}]))

        problem = "s1: demo-stage self-checks failed: checks[0] is not an object, None"
        code, output = self.preflight(build)
        self.assertEqual(code, 1, output)
        self.assertIn(f"FAIL: {problem}", output)
        self.assertNotIn("Traceback", output)
        errors = []
        verify.check_shot_evidence(build.resolve(), errors, [])
        self.assertEqual(errors, [problem])

        self.edit(build / "stage.evidence.json",
                  lambda data: data.__setitem__("checks", [{"id": "stage", "passed": True}]))
        errors = dv_episode.validate(build).errors
        self.assertFalse(any("self-checks" in error for error in errors), errors)
        errors = []
        verify.check_shot_evidence(build.resolve(), errors, [])
        self.assertEqual(errors, [])

    def test_an_interval_ending_beyond_the_take_fails_preflight(self):
        build = self.demo_stage_build("screen_demo-stage-interval")
        self.edit(build / "episode.json",
                  lambda data: data["segments"][0].__setitem__("end", 2.5))

        code, output = self.preflight(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: s1: interval ends at 2.50s beyond source duration 2.00s", output)
        self.assertIn("PREFLIGHT=FAIL", output)

    def test_an_interval_ending_within_the_rounding_tolerance_is_accepted(self):
        build = self.demo_stage_build()
        self.edit(build / "episode.json",
                  lambda data: data["segments"][0].__setitem__("end", 2.1))

        errors = dv_episode.validate(build).errors

        self.assertFalse(any("interval ends at" in error for error in errors), errors)


if __name__ == "__main__":
    unittest.main()
