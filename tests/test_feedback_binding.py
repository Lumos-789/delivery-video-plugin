import contextlib
import io
import json
import shutil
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
import dv_core  # noqa: E402
import dv_evidence  # noqa: E402
import dv_notes  # noqa: E402
import verify_delivery as verify  # noqa: E402

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")

ISSUE = {
    "id": "BUG-123",
    "title": "Save keeps the old total",
    "severity": "major",
    "environment": "staging",
    "expected": "The new total appears after saving.",
    "actual": "The list still shows the old total.",
    "repro": ["Open the order", "Change the amount", "Save"],
}
SEGMENTS = [
    {"id": "01-repro", "phase": "repro", "shot": "screen_demo.mp4",
     "start": 0.1, "end": 0.8},
    {"id": "02-actual", "phase": "actual", "shot": "screen_demo.mp4",
     "start": 1.0, "end": 1.8},
]
TIMELINE = [
    {"id": "01-repro", "kind": "shot", "start": 0.0, "end": 1.0, "speed": 0.7,
     "source": "screen_demo.mp4", "source_start": 0.1, "source_end": 0.8},
    {"id": "02-actual", "kind": "shot", "start": 1.0, "end": 2.0, "speed": 0.7,
     "source": "screen_demo.mp4", "source_start": 1.0, "source_end": 1.8},
]


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg and ffprobe are required")
class FeedbackReportBindingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.TemporaryDirectory(prefix="dv-feedback-binding-")
        cls.base = Path(cls.work.name) / "build"
        cls.base.mkdir()
        video = cls.base / "screen_demo.mp4"
        subprocess.run(
            [
                FFMPEG,
                "-y",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:s=1920x1080:r=30:d=2",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=2",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                str(video),
            ],
            check=True,
        )
        digest = verify.sha256(video)
        (cls.base / "quality_gate").mkdir()
        episode_path = cls.base / "episode.json"
        episode_path.write_text(
            json.dumps(
                {
                    "voice": "zh-CN-YunxiNeural",
                    "intent": "feedback",
                    "issue": ISSUE,
                    "segments": SEGMENTS,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        timeline_path = cls.base / "timeline.json"
        timeline_path.write_text(
            json.dumps([dict(item, kind="shot", speed=0.7, source_sha256=digest)
                        for item in TIMELINE]),
            encoding="utf-8",
        )
        report = {
            "profile": "delivery-v1",
            "status": "pass",
            "video": "screen_demo.mp4",
            "video_sha256": digest,
            "duration_s": 2.0,
            "hard_failures": [],
            "warnings": [],
            "notices": [],
            "score": {"total": 100},
            "checks": {"loudness_lufs": -15.0},
            "episode": {"file": "episode.json",
                        "sha256": dv_core.content_sha256(json.loads(episode_path.read_text(
                            encoding="utf-8")))},
            "timeline": {"file": "timeline.json", "sha256": verify.sha256(timeline_path)},
        }
        report_path = cls.base / "quality_gate" / "report.json"
        report_path.write_text(json.dumps(report), encoding="utf-8")
        (cls.base / "visual-critic.json").write_text(json.dumps({
            "status": "pass", "critical": [], "reviewer": "fixture reviewer",
            "dimensions": {name: 0.9 for name in dv_core.DIMENSIONS},
            "reviewed_frames": [{"time_s": 0.5}, {"time_s": 1.5}, {"time_s": 1.6}],
            "video_sha256": digest,
        }), encoding="utf-8")
        feedback_path = dv_notes.write_feedback_report(cls.base, ISSUE, SEGMENTS, report)
        markdown_path = dv_notes.write_feedback_markdown(
            cls.base, ISSUE, SEGMENTS, TIMELINE, report
        )
        dv_notes.bind_feedback_evidence(report_path, report, feedback_path, markdown_path)

    @classmethod
    def tearDownClass(cls):
        cls.work.cleanup()

    def copy_build(self, name: str) -> Path:
        target = Path(self.work.name) / name
        shutil.copytree(self.base, target)
        return target

    def run_verify(self, build: Path) -> tuple[int, str]:
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "verify_delivery.py"), str(build)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return result.returncode, result.stdout + result.stderr

    def edit_feedback(self, build: Path, key: str, value: str) -> None:
        path = build / "feedback.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["issue"][key] = value
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def test_clean_feedback_episode_passes(self):
        code, output = self.run_verify(self.copy_build("clean"))
        self.assertEqual(code, 0, output)
        self.assertIn("DELIVERY=PASS", output)

    def test_edited_title_fails(self):
        build = self.copy_build("edited-title")
        self.edit_feedback(build, "title", "TAMPERED: already fixed")
        code, output = self.run_verify(build)
        self.assertEqual(code, 1, output)
        self.assertIn("feedback report content was edited after rendering", output)
        self.assertIn("feedback.json sha256 mismatch", output)

    def test_edited_actual_fails(self):
        build = self.copy_build("edited-actual")
        self.edit_feedback(build, "actual", "TAMPERED: the new total appears")
        code, output = self.run_verify(build)
        self.assertEqual(code, 1, output)
        self.assertIn("feedback report content was edited after rendering", output)
        self.assertIn("feedback.json sha256 mismatch", output)

    def test_edited_markdown_fails(self):
        build = self.copy_build("edited-markdown")
        markdown = build / "feedback.generated.md"
        markdown.write_text(
            markdown.read_text(encoding="utf-8") + "\nTAMPERED: already fixed.\n",
            encoding="utf-8",
        )
        code, output = self.run_verify(build)
        self.assertEqual(code, 1, output)
        self.assertIn("feedback markdown was edited after rendering", output)
        self.assertIn("feedback.generated.md sha256 mismatch", output)

    def test_deleted_markdown_fails(self):
        build = self.copy_build("deleted-markdown")
        (build / "feedback.generated.md").unlink()
        code, output = self.run_verify(build)
        self.assertEqual(code, 1, output)
        self.assertIn("feedback markdown is missing: feedback.generated.md", output)

    def test_intent_removed_and_markdown_edited_still_fails(self):
        build = self.copy_build("intent-removed")
        episode_path = build / "episode.json"
        episode = json.loads(episode_path.read_text(encoding="utf-8"))
        episode.pop("intent", None)
        episode.pop("issue", None)
        episode_path.write_text(json.dumps(episode, ensure_ascii=False), encoding="utf-8")
        markdown = build / "feedback.generated.md"
        markdown.write_text(
            markdown.read_text(encoding="utf-8") + "\nTAMPERED: already fixed.\n",
            encoding="utf-8",
        )
        code, output = self.run_verify(build)
        self.assertEqual(code, 1, output)
        self.assertIn("feedback markdown was edited after rendering", output)
        self.assertIn("feedback.generated.md sha256 mismatch", output)

    def test_a_feedback_report_with_a_wrongly_typed_block_fails_without_a_traceback(self):
        cases = (
            ("artifact", ["screen_demo.mp4"],
             "feedback report is not bound to this artifact (sha256 mismatch)"),
            ("artifact", "screen_demo.mp4",
             "feedback report is not bound to this artifact (sha256 mismatch)"),
            ("gate", ["pass"], "feedback report gate status is not 'pass'"),
            ("segments", 5, "feedback report has no 'actual' segment"),
        )
        for index, (key, value, message) in enumerate(cases):
            with self.subTest(key=key, value=value):
                build = self.copy_build(f"malformed-{index}")
                path = build / "feedback.json"
                payload = json.loads(path.read_text(encoding="utf-8"))
                payload[key] = value
                path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

                code, output = self.run_verify(build)

                self.assertEqual(code, 1, output)
                self.assertIn(f"FAIL: {message}", output)
                self.assertIn("DELIVERY=FAIL", output)
                self.assertNotIn("Traceback", output)

    @staticmethod
    def write_with_a_lone_surrogate(path: Path, edit) -> None:
        """Write JSON the way a lone surrogate reaches a file: as a `\\ud800` escape."""
        payload = json.loads(path.read_text(encoding="utf-8"))
        edit(payload)
        path.write_text(json.dumps(payload, ensure_ascii=True), encoding="utf-8")

    def edit_json(self, path: Path, change) -> None:
        payload = json.loads(path.read_text(encoding="utf-8"))
        change(payload)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    def test_an_episode_that_is_not_valid_utf8_is_a_fail_line(self):
        build = self.copy_build("episode-invalid-utf8")
        (build / "episode.json").write_bytes(b'{"voice": "\xff\xfe"}')

        code, output = self.run_verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: episode.json is not valid UTF-8", output)
        self.assertIn("DELIVERY=FAIL", output)
        self.assertNotIn("Traceback", output)

    def test_a_feedback_report_that_is_not_valid_utf8_is_a_fail_line(self):
        build = self.copy_build("feedback-invalid-utf8")
        (build / "feedback.json").write_bytes(b'{"artifact": "\xff"}')

        code, output = self.run_verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: feedback.json is not valid UTF-8", output)
        self.assertIn("DELIVERY=FAIL", output)
        self.assertNotIn("Traceback", output)

    def test_an_evidence_file_that_is_not_valid_utf8_is_a_fail_line(self):
        build = self.copy_build("evidence-invalid-utf8")
        (build / "screen_demo.evidence.json").write_bytes(
            b'{"kind": "demo-stage-recording", "x": "\xff"}')

        code, output = self.run_verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: 01-repro: screen_demo.evidence.json is not valid UTF-8", output)
        self.assertIn("DELIVERY=FAIL", output)
        self.assertNotIn("Traceback", output)

    def test_a_deeply_nested_episode_is_a_fail_line_not_a_traceback(self):
        build = self.copy_build("deeply-nested-episode")
        deep = '{"voice": "v", "segments": ' + '[' * 60000 + ']' * 60000 + '}'
        (build / "episode.json").write_text(deep, encoding="utf-8")

        code, output = self.run_verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: episode.json is nested too deep", output)
        self.assertIn("DELIVERY=FAIL", output)
        self.assertNotIn("Traceback", output)

    def test_a_lone_surrogate_segment_id_is_a_fail_line_not_a_traceback(self):
        """A lone surrogate in the id used to kill the second FAIL line's print."""
        build = self.copy_build("lone-surrogate-id")
        self.write_with_a_lone_surrogate(
            build / "episode.json",
            lambda episode: episode["segments"][0].__setitem__("id", "01\ud800repro"))

        code, output = self.run_verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: episode.json contains a lone surrogate escape "
                      "(segments[0].id)", output)
        self.assertIn("DELIVERY=FAIL", output)
        self.assertNotIn("Traceback", output)

    def test_a_fail_line_carrying_a_lone_surrogate_still_prints(self):
        build = self.copy_build("lone-surrogate-fail-line")
        (build / "screen_demo.evidence.json").write_text(json.dumps({
            "kind": "demo-stage-recording", "status": "passed",
            "checks": [{"id": "stage\ud800", "passed": False}],
            "capture": {"headless": True, "window_visible": False},
            "video": {"sha256": verify.sha256(build / "screen_demo.mp4"),
                      "fps": 30, "frames": 60, "duration_s": 2.0},
        }, ensure_ascii=True), encoding="utf-8")

        code, output = self.run_verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: 01-repro: demo-stage self-checks failed: stage\\ud800", output)
        self.assertIn("DELIVERY=FAIL", output)
        self.assertNotIn("Traceback", output)

    def test_a_nul_in_a_bound_path_is_a_fail_line_not_a_traceback(self):
        def change_take(build: Path) -> None:
            path = build / "timeline.json"
            self.edit_json(path, lambda timeline: timeline[0].__setitem__(
                "source", "screen_demo\x00.mp4"))
            self.edit_json(build / "quality_gate" / "report.json",
                           lambda report: report["timeline"].__setitem__(
                               "sha256", verify.sha256(path)))

        cases = (
            ("timeline", lambda build: self.edit_json(
                build / "quality_gate" / "report.json",
                lambda report: report["timeline"].__setitem__("file", "timeline\x00.json")),
             "FAIL: timeline path contains a control character or lone surrogate: "
             "'timeline\\x00.json'"),
            ("take", change_take,
             "FAIL: take path contains a control character or lone surrogate: "
             "'screen_demo\\x00.mp4'"),
            ("reviewed-frame", lambda build: self.edit_json(
                build / "visual-critic.json",
                lambda critic: critic["reviewed_frames"].append(
                    {"time_s": 0.5, "frame": "review/frames/x\x00.png"})),
             "FAIL: reviewed frame path contains a control character or lone surrogate: "
             "'review/frames/x\\x00.png'"),
            ("feedback-markdown", lambda build: self.edit_json(
                build / "quality_gate" / "report.json",
                lambda report: report["feedback"].__setitem__("markdown", "feedback\x00.md")),
             "FAIL: feedback markdown path contains a control character or lone surrogate: "
             "'feedback\\x00.md'"),
        )
        for name, change, message in cases:
            with self.subTest(path=name):
                build = self.copy_build(f"nul-path-{name}")
                change(build)

                code, output = self.run_verify(build)

                self.assertEqual(code, 1, output)
                self.assertIn(message, output)
                self.assertIn("DELIVERY=FAIL", output)
                self.assertNotIn("Traceback", output)

    def test_a_lone_surrogate_in_the_feedback_report_is_a_fail_line_not_a_traceback(self):
        build = self.copy_build("lone-surrogate-feedback")
        self.write_with_a_lone_surrogate(
            build / "feedback.json",
            lambda payload: payload["issue"].__setitem__("title", "仍是\ud800旧总额"),
        )

        code, output = self.run_verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: feedback.json contains a lone surrogate escape (issue.title)",
                      output)
        self.assertIn("DELIVERY=FAIL", output)
        self.assertNotIn("Traceback", output)

    def test_a_lone_surrogate_elsewhere_in_the_episode_is_a_fail_line_not_a_traceback(self):
        build = self.copy_build("lone-surrogate-episode")
        self.write_with_a_lone_surrogate(
            build / "episode.json",
            lambda episode: episode["issue"].__setitem__("title", "仍是\ud800旧总额"),
        )

        code, output = self.run_verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: episode.json contains a lone surrogate escape (issue.title)",
                      output)
        self.assertIn("DELIVERY=FAIL", output)
        self.assertNotIn("Traceback", output)

    def test_an_artifact_replaced_after_rendering_is_told_to_re_render(self):
        build = self.copy_build("replaced-artifact")
        video = build / "screen_demo.mp4"
        replacement = build / "replacement.mp4"
        subprocess.run(
            [FFMPEG, "-nostdin", "-y", "-v", "error", "-i", str(video), "-c:v", "libx264",
             "-crf", "23", "-c:a", "aac", str(replacement)],
            check=True, stdin=subprocess.DEVNULL,
        )
        replacement.replace(video)

        code, output = self.run_verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("quality report is not bound to this artifact", output)
        self.assertIn("(video_sha256 missing or mismatched); re-render with render.py", output)
        self.assertNotIn("rerun the gate", output)
        self.assertNotIn("render.py gate", output)

    def test_a_report_from_another_profile_is_told_to_re_render(self):
        build = self.copy_build("foreign-profile")
        report_path = build / "quality_gate" / "report.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        report["profile"] = "delivery-v0"
        report_path.write_text(json.dumps(report), encoding="utf-8")

        code, output = self.run_verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("quality report profile is 'delivery-v0'; re-render with render.py", output)
        self.assertNotIn("rerun the gate", output)
        self.assertNotIn("render.py gate", output)

    def test_a_self_check_that_is_not_an_object_is_a_fail_line_for_every_shot(self):
        build = self.copy_build("stage-checks-not-objects")
        (build / "screen_demo.evidence.json").write_text(json.dumps({
            "kind": "demo-stage-recording", "status": "passed", "checks": ["not-an-object"],
            "capture": {"headless": True, "window_visible": False},
            "video": {"sha256": verify.sha256(build / "screen_demo.mp4"),
                      "fps": 30, "frames": 60, "duration_s": 2.0},
        }), encoding="utf-8")

        code, output = self.run_verify(build)

        self.assertEqual(code, 1, output)
        for segment in ("01-repro", "02-actual"):
            self.assertIn(f"FAIL: {segment}: demo-stage self-checks failed: "
                          "checks[0] is not an object", output)
        self.assertIn("DELIVERY=FAIL", output)
        self.assertNotIn("Traceback", output)

    def test_a_report_field_of_the_wrong_shape_fails_without_a_traceback(self):
        cases = (
            ("checks", "bad",
             "quality report checks must be an object, got a string"),
            ("warnings", {"code": "E301"},
             "quality report warnings must be an array of objects, got an object"),
            ("notices", [1],
             "quality report notices[0] must be an object, got a number"),
            ("hard_failures", True,
             "quality report hard_failures must be an array, got a boolean"),
            ("score", "x",
             "quality report score.total must be a number, got a string"),
        )
        for index, (key, value, message) in enumerate(cases):
            with self.subTest(field=key):
                build = self.copy_build(f"report-shape-{index}")
                self.edit_json(build / "quality_gate" / "report.json",
                               lambda report: report.__setitem__(key, value))

                code, output = self.run_verify(build)

                self.assertEqual(code, 1, output)
                self.assertIn(f"FAIL: {message}", output)
                self.assertIn("DELIVERY=FAIL", output)
                self.assertNotIn("Traceback", output)

    def test_a_report_that_never_measured_loudness_does_not_pass(self):
        for index, loudness in enumerate(("missing", None, "loud")):
            with self.subTest(loudness_lufs=loudness):
                build = self.copy_build(f"report-no-loudness-{index}")

                def drop(report: dict) -> None:
                    if loudness == "missing":
                        report["checks"].pop("loudness_lufs")
                    else:
                        report["checks"]["loudness_lufs"] = loudness
                self.edit_json(build / "quality_gate" / "report.json", drop)

                code, output = self.run_verify(build)

                state = "missing" if loudness == "missing" else verify.json_kind(loudness)
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL: loudness was never measured for this artifact "
                              f"(loudness_lufs is {state})", output)
                self.assertIn("DELIVERY=FAIL", output)
                self.assertNotIn("DELIVERY=PASS", output)

    def test_a_critic_whose_critical_is_not_an_array_fails_without_a_traceback(self):
        build = self.copy_build("critic-critical-flag")
        self.edit_json(build / "visual-critic.json",
                       lambda critic: critic.__setitem__("critical", True))

        code, output = self.run_verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: visual critic critical must be an array, got a boolean", output)
        self.assertIn("DELIVERY=FAIL", output)
        self.assertNotIn("Traceback", output)

    def test_a_take_shared_by_shots_is_hashed_probed_and_read_once(self):
        """Both segments use the same take: its bytes, its duration and its evidence
        file are each read once per verification, however many segments name it."""
        build = self.copy_build("shared-take-once")
        (build / "screen_demo.evidence.json").write_text(json.dumps({
            "kind": "demo-stage-recording", "status": "passed",
            "checks": [{"id": "stage", "passed": True}],
            "capture": {"headless": True, "window_visible": False},
            "video": {"sha256": verify.sha256(build / "screen_demo.mp4"),
                      "fps": 30, "frames": 60, "duration_s": 2.0},
        }), encoding="utf-8")
        # the timeline a render writes binds the take's evidence file as well
        timeline_path = build / "timeline.json"
        self.edit_json(timeline_path, lambda timeline: [item.__setitem__(
            "source_evidence_sha256", verify.sha256(build / "screen_demo.evidence.json"))
            for item in timeline])
        self.edit_json(build / "quality_gate" / "report.json",
                       lambda report: report["timeline"].__setitem__(
                           "sha256", verify.sha256(timeline_path)))
        output = io.StringIO()
        with mock.patch.object(sys, "argv", ["verify_delivery.py", str(build)]), \
                mock.patch.object(dv_evidence, "sha256", wraps=dv_evidence.sha256) as hasher, \
                mock.patch.object(dv_evidence, "duration", wraps=dv_evidence.duration) as probed, \
                mock.patch.object(verify, "load_evidence", wraps=verify.load_evidence) as loader, \
                contextlib.redirect_stdout(output):
            code = verify.main()
        names = [call.args[0].name for call in hasher.call_args_list]

        self.assertEqual(code, 0, output.getvalue())
        self.assertIn("evidence_checked=2", output.getvalue())
        self.assertEqual(names.count("screen_demo.mp4"), 1, names)
        self.assertEqual(names.count("screen_demo.evidence.json"), 1, names)
        self.assertEqual(names.count("timeline.json"), 1, names)
        self.assertEqual([call.args[0].name for call in probed.call_args_list],
                         ["screen_demo.mp4"])
        self.assertEqual(loader.call_count, 2)


class UnparsableFrameRateTests(unittest.TestCase):
    """A tampered artifact reporting avg_frame_rate 0/0 fails with a FAIL line."""

    def test_zero_denominator_reports_fail_line_not_traceback(self):
        import io
        import subprocess
        import types
        from contextlib import redirect_stdout
        from unittest import mock

        with tempfile.TemporaryDirectory(prefix="dv-zerofps-") as tmp:
            build = Path(tmp)
            (build / "screen_demo.mp4").write_bytes(b"0" * 16)
            probe = {
                "streams": [
                    {"codec_type": "video", "codec_name": "h264",
                     "width": 1920, "height": 1080, "avg_frame_rate": "0/0"},
                    {"codec_type": "audio", "codec_name": "aac"},
                ],
                "format": {"duration": "12.0", "size": "1500000"},
            }
            stdout = io.StringIO()
            with mock.patch.object(sys, "argv", ["verify_delivery.py", str(build)]), \
                    mock.patch.object(verify.shutil, "which", return_value="/usr/bin/ffmpeg"), \
                    mock.patch.object(verify, "probe", return_value=probe), \
                    mock.patch.object(
                        subprocess, "run",
                        return_value=types.SimpleNamespace(returncode=0, stderr="")), \
                    redirect_stdout(stdout):
                code = verify.main()
            output = stdout.getvalue()
            self.assertEqual(code, 1, output)
            self.assertIn("FAIL: invalid frame rate: 0/0", output)
            self.assertIn("DELIVERY=FAIL", output)


if __name__ == "__main__":
    unittest.main()
