"""Regression tests for the 1.6.x fixes, first-pass gate readiness, and safety guards."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import math
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "delivery-video" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import dv_core  # noqa: E402
import dv_episode  # noqa: E402
import dv_gate  # noqa: E402
import dv_lint  # noqa: E402
import dv_plan  # noqa: E402
import dv_tts  # noqa: E402
import e2e_common as e2e  # noqa: E402
import preflight  # noqa: E402
import render  # noqa: E402
import verify_delivery as verify  # noqa: E402

FFMPEG, FFPROBE = e2e.FFMPEG, e2e.FFPROBE


def passing_verify_build(root: Path, edit_report=None, edit_critic=None) -> Path:
    """A build `verify_delivery.py` passes once its ffprobe and decode calls are mocked;
    `edit_report` and `edit_critic` damage one field each."""
    build = root / "screen_demo-shape"
    (build / "quality_gate").mkdir(parents=True)
    (build / "screen_demo.mp4").write_bytes(b"0" * 16)
    digest = dv_core.sha256(build / "screen_demo.mp4")
    timeline = [{"id": "c1", "kind": "card", "start": 0.0, "end": 10.0}]
    episode = {"voice": "v", "segments": [{"id": "c1", "kind": "card", "title": "t", "duration": 10}]}
    (build / "timeline.json").write_text(json.dumps(timeline), encoding="utf-8")
    (build / "episode.json").write_text(json.dumps(episode), encoding="utf-8")
    (build / "delivery.generated.md").write_text("note", encoding="utf-8")
    report = {
        "profile": dv_core.PROFILE, "status": "pass", "hard_failures": [], "warnings": [],
        "notices": [], "score": {"total": 100}, "checks": {"loudness_lufs": -15.0},
        "video_sha256": digest,
        "episode": {"file": "episode.json", "sha256": dv_core.content_sha256(episode)},
        "timeline": {"file": "timeline.json", "sha256": dv_core.sha256(build / "timeline.json")},
        "delivery": {"file": "delivery.generated.md",
                     "sha256": dv_core.sha256(build / "delivery.generated.md")},
    }
    if edit_report:
        edit_report(report)
    (build / "quality_gate" / "report.json").write_text(json.dumps(report), encoding="utf-8")
    critic = {
        "status": "pass", "critical": [], "reviewer": "r", "video_sha256": digest,
        "dimensions": {name: 0.9 for name in dv_core.DIMENSIONS},
        "reviewed_frames": [{"time_s": 0.5}, {"time_s": 9.5}],
    }
    if edit_critic:
        edit_critic(critic)
    (build / "visual-critic.json").write_text(json.dumps(critic), encoding="utf-8")
    return build


class CorrectnessTests(unittest.TestCase):
    def test_delivery_episode_rejects_issue_block(self):
        errors = dv_core.feedback_errors(
            {"intent": "delivery", "issue": {"title": "oops"}, "segments": []}, []
        )
        self.assertTrue(any("issue is only valid when intent is 'feedback'" in e for e in errors))

    def test_evidence_rejects_booleans_and_non_finite_numbers(self):
        self.assertFalse(dv_episode.valid_evidence({"flag": True}))
        self.assertFalse(dv_episode.valid_evidence({"flags": [False]}))
        self.assertFalse(dv_episode.valid_evidence({"score": float("nan")}))
        self.assertFalse(dv_episode.valid_evidence({"score": float("inf")}))
        self.assertTrue(dv_episode.valid_evidence({"count": 3, "ratio": 0.5, "tags": ["a", 1]}))

    def test_card_shot_and_critic_reject_non_finite_numbers(self):
        card_err = dv_episode.card_errors({"id": "c1", "title": "ok", "duration": math.nan}, False)
        self.assertTrue(any("card duration" in e for e in card_err), card_err)
        card_inf = dv_episode.card_errors({"id": "c1", "title": "ok", "duration": math.inf}, False)
        self.assertTrue(any("card duration" in e for e in card_inf), card_inf)

        with tempfile.TemporaryDirectory(prefix="dv-nonfinite-") as tmp:
            build = Path(tmp)
            take = build / "take.mp4"
            take.write_bytes(b"not-empty")
            report = dv_episode.Validation()
            dv_episode.validate_episode(build, {
                "voice": "v",
                "segments": [{
                    "id": "s1", "label": "ok", "text": "保存成功",
                    "shot": "take.mp4", "start": math.nan, "end": math.inf,
                }],
            }, report)
            self.assertTrue(any("start and end must be numbers" in e for e in report.errors), report.errors)

            (build / "visual-critic.json").write_text(json.dumps({
                "status": "pass", "critical": [], "reviewer": "r", "video_sha256": "abc",
                "dimensions": {name: (math.nan if name == "composition" else 0.9) for name in dv_core.DIMENSIONS},
                "reviewed_frames": [{"time_s": 0.5}, {"time_s": 1.5}],
            }), encoding="utf-8")
            critic_errors: list[str] = []
            verify.check_critic(build, "abc", None, 2.0, critic_errors)
            self.assertTrue(any("composition is not scored" in e for e in critic_errors), critic_errors)

    def test_corrupt_take_still_reports_evidence_and_interval_errors(self):
        with tempfile.TemporaryDirectory(prefix="dv-order-") as tmp:
            build = Path(tmp)
            (build / "bad.mp4").write_bytes(b"corrupt")
            report = dv_episode.Validation()
            dv_episode.validate_episode(build, {
                "voice": "v",
                "segments": [{
                    "id": "s1", "label": "ok", "text": "保存成功",
                    "shot": "bad.mp4", "source": "browser", "start": 5, "end": 2,
                }],
            }, report)
            joined = "\n".join(report.errors)
            self.assertIn("browser shot needs bad.evidence.json", joined)
            self.assertIn("require 0 <= start < end", joined)

    def test_internal_ascii_terms_match_word_boundaries_only(self):
        report = dv_episode.Validation()
        dv_lint.check_redline(
            ["Deploy the build and check the database before calling the API."], report
        )
        warned = "\n".join(report.warnings)
        for term in ("deploy", "build", "database", "api"):
            self.assertIn(f"'{term}'", warned)

        clean = dv_episode.Validation()
        dv_lint.check_redline(["The rapid capital building handles capabilities cleanly."], clean)
        self.assertEqual(clean.warnings, [])

        # Python's \b treats Han characters as word characters: a term glued to Chinese
        # text is still the jargon SKILL.md promises to warn about.
        glued = dv_episode.Validation()
        dv_lint.check_redline(["点击保存后调用api接口返回结果", "先build再deploy，最后查database。"], glued)
        warned = "\n".join(glued.warnings)
        for term in ("api", "build", "deploy", "database"):
            self.assertIn(f"'{term}'", warned)

        inside_a_word = dv_episode.Validation()
        dv_lint.check_redline(["apidocs和builder都不是术语"], inside_a_word)
        self.assertEqual(inside_a_word.warnings, [])

    def test_interleaved_black_and_freeze_logs_do_not_interfere(self):
        log = (
            "[Parsed_blackdetect_0 @ 0x0] black_start:1.0\n"
            "[Parsed_freezedetect_1 @ 0x0] lavfi.freezedetect.freeze_start: 1.5\n"
            "[Parsed_blackdetect_0 @ 0x0] black_end:2.2\n"
            "[Parsed_freezedetect_1 @ 0x0] lavfi.freezedetect.freeze_end: 4.5\n"
        )
        self.assertEqual(dv_gate.parse_detects(log, "black"), [{"start": 1.0, "end": 2.2}])
        self.assertEqual(dv_gate.parse_detects(log, "freeze"), [{"start": 1.5, "end": 4.5}])

    def test_segment_attribution_uses_overlap_and_ignores_cards(self):
        timeline = [
            {"id": "00-card", "kind": "card", "start": 0.0, "end": 2.0},
            {"id": "01-open", "kind": "shot", "start": 2.0, "end": 5.0},
            {"id": "02-action", "kind": "shot", "start": 5.0, "end": 9.0},
        ]
        # Span right after a card must map to 01-open, not 00-card.
        self.assertEqual(
            dv_gate._segments_for_spans([{"start": 2.0, "end": 4.5}], timeline),
            ["01-open"],
        )
        # Span starting at boundary 5.03 must map to 02-action, not 01-open.
        self.assertEqual(
            dv_gate._segments_for_spans([{"start": 5.03, "end": 8.0}], timeline),
            ["02-action"],
        )
        # Span straddling both shots maps to both.
        self.assertEqual(
            dv_gate._segments_for_spans([{"start": 4.0, "end": 6.5}], timeline),
            ["01-open", "02-action"],
        )

    def test_audio_less_video_still_runs_black_and_freeze_scans(self):
        with tempfile.TemporaryDirectory(prefix="dv-no-audio-") as tmp:
            root = Path(tmp)
            video = root / "silent.mp4"
            video.write_bytes(b"0" * 16)
            probe = {
                "streams": [
                    {"codec_type": "video", "codec_name": "h264",
                     "width": 1920, "height": 1080, "avg_frame_rate": "30/1"},
                ],
                "format": {"duration": "10.0", "size": "1500000"},
            }

            def fake_run(args, **_kwargs):
                if args[0] == "ffprobe":
                    return types.SimpleNamespace(returncode=0, stdout=json.dumps(probe), stderr="")
                if "-xerror" in args:
                    return types.SimpleNamespace(returncode=0, stdout="", stderr="")
                if "blackdetect" in " ".join(args):
                    log = (
                        "[Parsed_blackdetect_0 @ 0x0] black_start:1.0 black_end:3.0\n"
                        "[Parsed_freezedetect_1 @ 0x0] lavfi.freezedetect.freeze_start: 5.02\n"
                        "[Parsed_freezedetect_1 @ 0x0] lavfi.freezedetect.freeze_end: 8.0\n"
                    )
                    return types.SimpleNamespace(returncode=0, stdout="", stderr=log)
                raise AssertionError(f"unexpected command: {args}")

            with mock.patch.object(dv_gate.subprocess, "run", side_effect=fake_run):
                report = dv_gate.quality_gate(
                    video, root / "gate",
                    timeline=[{"id": "01-seg", "kind": "shot", "start": 0.0, "end": 5.0},
                              {"id": "02-seg", "kind": "shot", "start": 5.0, "end": 10.0}],
                )
            codes = {item["code"]: item["message"] for item in report["hard_failures"]}
            self.assertIn("E101", codes)
            self.assertIn("B101", codes)
            self.assertIn("T301", codes)
            self.assertIn("segment 01-seg", codes["B101"])
            self.assertIn("segment 02-seg", codes["T301"])

    def test_gate_treats_negative_infinity_loudness_as_l102_valid_json(self):
        with tempfile.TemporaryDirectory(prefix="dv-inf-lufs-") as tmp:
            root = Path(tmp)
            video = root / "silent-audio.mp4"
            video.write_bytes(b"0" * 16)
            probe = {
                "streams": [
                    {"codec_type": "video", "codec_name": "h264",
                     "width": 1920, "height": 1080, "avg_frame_rate": "30/1"},
                    {"codec_type": "audio", "codec_name": "aac"},
                ],
                "format": {"duration": "6.0", "size": "1500000"},
            }

            def fake_run(args, **_kwargs):
                if args[0] == "ffprobe":
                    return types.SimpleNamespace(returncode=0, stdout=json.dumps(probe), stderr="")
                joined = " ".join(args)
                if "loudnorm" in joined:
                    return types.SimpleNamespace(
                        returncode=0, stdout="",
                        stderr='[loudnorm @ 0x0] {"input_i": "-inf", "input_tp": "-inf"}',
                    )
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")

            with mock.patch.object(dv_gate.subprocess, "run", side_effect=fake_run):
                report = dv_gate.quality_gate(video, root / "gate")
            codes = [item["code"] for item in report["hard_failures"]]
            self.assertIn("L102", codes)
            self.assertIsNone(report["checks"]["loudness_lufs"])
            raw = (root / "gate" / "report.json").read_text(encoding="utf-8")
            self.assertNotIn("Infinity", raw)

    def test_corrupt_utf8_and_deep_tts_clock_cache_raise_render_error(self):
        with tempfile.TemporaryDirectory(prefix="dv-clock-bad-") as tmp:
            root = Path(tmp)
            bad_utf8 = root / "s1.0000000000000000.json"
            bad_utf8.write_bytes(b'{"words": "\xff\xfe"}')
            with self.assertRaisesRegex(dv_core.RenderError, "corrupt TTS clock.*not valid UTF-8"):
                dv_tts.read_clock(bad_utf8, "保存成功")

            deep = root / "s1.1111111111111111.json"
            deep.write_text('{"words": ' + "[" * 60000 + "]" * 60000 + "}", encoding="utf-8")
            with self.assertRaisesRegex(dv_core.RenderError, "corrupt TTS clock.*nested too deep"):
                dv_tts.read_clock(deep, "保存成功")

    def test_loudnorm_finalize_raises_render_error_on_missing_or_infinite_json(self):
        with tempfile.TemporaryDirectory(prefix="dv-loudnorm-") as tmp:
            root = Path(tmp)
            raw = root / "raw.mp4"
            raw.write_bytes(b"0")
            for stderr in (
                "no json here",
                '{"input_i": "-inf", "input_tp": "-inf", "input_lra": "0", "input_thresh": "-70"}',
            ):
                with mock.patch.object(
                    render.subprocess, "run",
                    return_value=types.SimpleNamespace(returncode=0, stdout="", stderr=stderr),
                ):
                    with self.assertRaisesRegex(dv_core.RenderError, "unusable JSON"):
                        render.loudnorm_finalize(raw, root / "final.mp4")

    def test_predict_gate_risks_warns_when_slice_scan_fails(self):
        item = dv_plan.Planned(
            {"id": "s1", "kind": "shot", "start": 0.0, "end": 3.0},
            seconds=3.0,
            source=dv_episode.Source(Path("bad.mp4"), 1920, 1080, 3.0, None),
            speed=1.0,
        )
        with mock.patch.object(dv_plan, "scan_video_slice", return_value=([], [], "ffmpeg exit 1: bad")):
            warnings = dv_plan.predict_gate_risks([item])
        self.assertEqual(len(warnings), 1)
        self.assertIn("could not inspect this slice", warnings[0])

    @unittest.skipUnless(e2e.have_dist("edge-tts"), "edge-tts is required")
    def test_tts_retry_policy_retries_transient_and_skips_non_retryable(self):
        attempts = {"count": 0}

        async def flaky_once(text: str, voice: str, rate: str):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise TimeoutError("transient hiccup")
            return b"fake-mp3", [{"char": text, "start_ms": 0, "end_ms": 500}]

        with mock.patch.object(dv_tts, "_synthesize_once", side_effect=flaky_once), \
                mock.patch.object(dv_tts, "TTS_RETRY_DELAY_S", 0.0):
            audio, words = asyncio.run(dv_tts.synthesize("s1", "保存成功", "v", "+5%"))
        self.assertEqual(attempts["count"], 2)
        self.assertEqual(audio, b"fake-mp3")
        self.assertEqual(len(words), 1)

        # ValueError is not retried.
        val_attempts = {"count": 0}

        async def bad_value(text: str, voice: str, rate: str):
            val_attempts["count"] += 1
            raise ValueError("invalid voice")

        with mock.patch.object(dv_tts, "_synthesize_once", side_effect=bad_value), \
                mock.patch.object(dv_tts, "TTS_RETRY_DELAY_S", 0.0):
            with self.assertRaisesRegex(dv_core.RenderError, "ValueError: invalid voice"):
                asyncio.run(dv_tts.synthesize("s1", "保存成功", "v", "+5%"))
        self.assertEqual(val_attempts["count"], 1)

        # Empty response retries once then fails cleanly.
        empty_attempts = {"count": 0}

        async def empty_once(text: str, voice: str, rate: str):
            empty_attempts["count"] += 1
            return b"", []

        with mock.patch.object(dv_tts, "_synthesize_once", side_effect=empty_once), \
                mock.patch.object(dv_tts, "TTS_RETRY_DELAY_S", 0.0):
            with self.assertRaisesRegex(dv_core.RenderError, "no audio or word boundaries"):
                asyncio.run(dv_tts.synthesize("s1", "保存成功", "v", "+5%"))
        self.assertEqual(empty_attempts["count"], 2)

    def test_verify_handles_non_numeric_duration_without_traceback(self):
        with tempfile.TemporaryDirectory(prefix="dv-baddur-") as tmp:
            build = Path(tmp)
            (build / "screen_demo.mp4").write_bytes(b"0" * 16)
            probe = {
                "streams": [
                    {"codec_type": "video", "codec_name": "h264",
                     "width": 1920, "height": 1080, "avg_frame_rate": "30/1"},
                    {"codec_type": "audio", "codec_name": "aac"},
                ],
                "format": {"duration": "not-a-number", "size": "1500000"},
            }
            stdout = io.StringIO()
            with mock.patch.object(sys, "argv", ["verify_delivery.py", str(build)]), \
                    mock.patch.object(verify.shutil, "which", return_value="/usr/bin/ffmpeg"), \
                    mock.patch.object(verify, "probe", return_value=probe), \
                    mock.patch.object(verify, "decode_failure", return_value=None), \
                    contextlib.redirect_stdout(stdout):
                code = verify.main()
            self.assertEqual(code, 1)
            self.assertIn("FAIL: invalid duration: not-a-number", stdout.getvalue())
            self.assertNotIn("Traceback", stdout.getvalue())

    def verify_fixture(self, build: Path) -> tuple[int, str]:
        probe = {
            "streams": [
                {"codec_type": "video", "codec_name": "h264",
                 "width": 1920, "height": 1080, "avg_frame_rate": "30/1"},
                {"codec_type": "audio", "codec_name": "aac"},
            ],
            "format": {"duration": "10.0", "size": "1500000"},
        }
        stdout = io.StringIO()
        with mock.patch.object(sys, "argv", ["verify_delivery.py", str(build)]), \
                mock.patch.object(verify.shutil, "which", return_value="/usr/bin/ffmpeg"), \
                mock.patch.object(verify, "probe", return_value=probe), \
                mock.patch.object(verify, "decode_failure", return_value=None), \
                contextlib.redirect_stdout(stdout):
            code = verify.main()
        return code, stdout.getvalue()

    def test_verify_passes_a_well_formed_report_and_relays_its_warnings(self):
        def relay(report: dict) -> None:
            report["warnings"] = [{"code": "E301", "message": "longest silence span 3.0s"}]
            report["notices"] = [{"code": "M111", "message": "bitrate density is low"}]
        with tempfile.TemporaryDirectory(prefix="dv-shape-") as tmp:
            code, plain = self.verify_fixture(passing_verify_build(Path(tmp)))
        with tempfile.TemporaryDirectory(prefix="dv-shape-") as tmp:
            relayed_code, relayed = self.verify_fixture(passing_verify_build(Path(tmp), relay))
        self.assertEqual(code, 0, plain)
        self.assertIn("DELIVERY=PASS", plain)
        self.assertIn("score=100 profile=delivery-v1", plain)
        self.assertEqual(relayed_code, 0, relayed)
        self.assertIn("WARN: quality warning E301: longest silence span 3.0s", relayed)
        self.assertIn("NOTE: M111: bitrate density is low", relayed)

    def test_a_report_or_critic_field_of_the_wrong_shape_is_a_fail_line(self):
        """Legitimate JSON with a wrong field type used to be a traceback, and a report
        without any loudness measurement used to pass."""
        cases = (
            ("checks is a string", lambda r: r.__setitem__("checks", "bad"), None,
             "quality report checks must be an object, got a string"),
            ("no loudness measurement", lambda r: r["checks"].pop("loudness_lufs"), None,
             "loudness was never measured for this artifact (loudness_lufs is missing)"),
            ("loudness is text", lambda r: r["checks"].__setitem__("loudness_lufs", "loud"), None,
             "loudness was never measured for this artifact (loudness_lufs is a string)"),
            ("loudness is a boolean",
             lambda r: r["checks"].__setitem__("loudness_lufs", True), None,
             "loudness was never measured for this artifact (loudness_lufs is a boolean)"),
            ("loudness is null", lambda r: r["checks"].__setitem__("loudness_lufs", None), None,
             "loudness was never measured for this artifact (loudness_lufs is null)"),
            ("warnings is an object", lambda r: r.__setitem__("warnings", {"code": "E301"}), None,
             "quality report warnings must be an array of objects, got an object"),
            ("notices is a string", lambda r: r.__setitem__("notices", "x"), None,
             "quality report notices must be an array of objects, got a string"),
            ("a notice is not an object",
             lambda r: r.__setitem__("notices", [{"code": "M111", "message": "m"}, 5]), None,
             "quality report notices[1] must be an object, got a number"),
            ("hard failures is a boolean", lambda r: r.__setitem__("hard_failures", True), None,
             "quality report hard_failures must be an array, got a boolean"),
            ("score is a string", lambda r: r.__setitem__("score", "x"), None,
             "quality report score.total must be a number, got a string"),
            ("score total is text", lambda r: r.__setitem__("score", {"total": "100"}), None,
             "quality report score.total must be a number, got a string"),
            ("score is missing", lambda r: r.pop("score"), None,
             "quality report score.total must be a number, got null"),
            ("critical is a boolean", None, lambda c: c.__setitem__("critical", True),
             "visual critic critical must be an array, got a boolean"),
            ("critical is a number", None, lambda c: c.__setitem__("critical", 3),
             "visual critic critical must be an array, got a number"),
            ("critical is missing", None, lambda c: c.pop("critical"),
             "visual critic critical must be an array, got null"),
        )
        for name, edit_report, edit_critic, problem in cases:
            with self.subTest(field=name):
                with tempfile.TemporaryDirectory(prefix="dv-shape-") as tmp:
                    code, output = self.verify_fixture(
                        passing_verify_build(Path(tmp), edit_report, edit_critic))
                self.assertEqual(code, 1, output)
                self.assertIn(f"FAIL: {problem}", output)
                self.assertIn("DELIVERY=FAIL", output)
                self.assertNotIn("Traceback", output)
                self.assertNotIn("DELIVERY=PASS", output)

    def test_a_report_that_is_not_an_object_is_one_fail_line_for_its_shape(self):
        with tempfile.TemporaryDirectory(prefix="dv-shape-") as tmp:
            build = passing_verify_build(Path(tmp))
            (build / "quality_gate" / "report.json").write_text("[]", encoding="utf-8")
            code, output = self.verify_fixture(build)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: quality report must be an object:", output)
        self.assertNotIn("Traceback", output)


@unittest.skipUnless(FFMPEG and FFPROBE and e2e.have_dist("edge-tts") and e2e.have_dist("Pillow"),
                     "ffmpeg, ffprobe, edge-tts and Pillow are required")
class FirstPassAndGateProtectionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="dv-firstpass-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_preflight_warns_early_on_static_and_black_slices_and_suggests_moving_range(self):
        build = self.root / "screen_demo-static-risk"
        build.mkdir()
        # 2s moving testsrc2 followed by 4s static frozen tail
        mix = build / "mix.mp4"
        e2e.ffmpeg(
            "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=2",
            "-vf", "tpad=stop_mode=clone:stop_duration=4",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(mix)
        )
        # 2s pure black take for B101 pre-scan
        black = build / "black.mp4"
        e2e.ffmpeg(
            "-f", "lavfi", "-i", "color=c=black:s=1920x1080:r=30:d=3",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(black)
        )
        episode = {
            "voice": e2e.VOICE, "rate": "+5%",
            "segments": [
                {"id": "01-mix", "label": "结果", "shot": "mix.mp4",
                 "start": 0.0, "end": 5.8, "text": "打开页面保存并查看结果"},
                {"id": "02-black", "label": "黑屏", "shot": "black.mp4",
                 "start": 0.0, "end": 2.5, "text": "这里有一段黑屏"},
            ],
        }
        e2e.seed_narration(build, episode["segments"][0], seconds=5.2)
        e2e.seed_narration(build, episode["segments"][1], seconds=2.0)
        e2e.write_episode(build, episode)

        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["preflight.py", str(build)]), \
                contextlib.redirect_stdout(out):
            code = preflight.main()
        output = out.getvalue()
        self.assertEqual(code, 0, output)
        self.assertIn("01-mix: gate risk T301", output)
        self.assertIn("try trimming to moving range", output)
        self.assertIn("02-black: gate risk B101", output)
        self.assertIn("gate risk T304", output)

        out2 = io.StringIO()
        with mock.patch.object(sys, "argv", ["preflight.py", "--no-motion-check", str(build)]), \
                contextlib.redirect_stdout(out2):
            code2 = preflight.main()
        self.assertEqual(code2, 0, out2.getvalue())
        self.assertNotIn("gate risk", out2.getvalue())

    def test_attachment_gate_refuses_to_overwrite_render_bound_report(self):
        shared = e2e.baseline()
        build = self.root / "screen_demo-protect-gate"
        shutil.copytree(shared["build"], build)
        gate_dir = build / "quality_gate"
        before = (gate_dir / "report.json").read_bytes()

        code, output = e2e.run(
            str(SCRIPTS / "render.py"), "gate",
            "--video", str(build / "screen_demo.mp4"),
            "--work", str(gate_dir),
        )
        self.assertEqual(code, 1, output)
        self.assertIn("refusing to overwrite render-bound report", output)
        self.assertEqual((gate_dir / "report.json").read_bytes(), before)

    def test_verify_pass_line_reports_segments_and_evidence_checked(self):
        shared = e2e.baseline()
        build = self.root / "screen_demo-verify-labels"
        shutil.copytree(shared["build"], build)
        draft = json.loads((build / "review" / "critic.draft.json").read_text(encoding="utf-8"))
        review = dict(draft, status="pass", reviewer="reviewer",
                      dimensions={name: 0.9 for name in draft["dimensions"]})
        (build / "visual-critic.json").write_text(json.dumps(review), encoding="utf-8")

        code, output = e2e.run(str(SCRIPTS / "verify_delivery.py"), str(build))
        self.assertEqual(code, 0, output)
        self.assertIn("DELIVERY=PASS", output)
        self.assertIn("segments=2 evidence_checked=0", output)
        self.assertNotIn("shots=0", output)


if __name__ == "__main__":
    unittest.main()
