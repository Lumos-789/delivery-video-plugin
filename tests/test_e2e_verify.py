"""End-to-end verification tests against the baseline build: the visual review
record, the bindings in the gate report and the per-shot evidence rules."""

import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from e2e_common import *  # noqa: E402,F401,F403


@unittest.skipUnless(FFMPEG and FFPROBE and have_dist("edge-tts") and have_dist("Pillow"),
                     "ffmpeg, ffprobe, edge-tts and Pillow are required")
class VerifyDeliveryTests(OfflineRenderBase):
    def test_review_packet_covers_every_segment_with_three_frames(self):
        review = self.build / "review"
        self.assertEqual(sorted(path.name for path in (review / "frames").glob("*.png")),
                         ["01-open-end.png", "01-open-mid.png", "01-open-start.png",
                          "02-readback-end.png", "02-readback-mid.png", "02-readback-start.png"])
        self.assertTrue((review / "sheet_01.png").is_file())
        self.assertEqual(list(self.build.glob("preview_*.png")), [])
        draft = json.loads((review / "critic.draft.json").read_text(encoding="utf-8"))
        self.assertEqual(draft["status"], "pending")
        self.assertEqual(draft["video_sha256"], self.report(self.build)["video_sha256"])
        self.assertEqual([frame["segment"] for frame in draft["reviewed_frames"]],
                         ["01-open"] * 3 + ["02-readback"] * 3)
        for frame in draft["reviewed_frames"]:
            self.assertTrue((self.build / frame["frame"]).is_file(), frame["frame"])

    def test_verify_requires_a_completed_visual_review(self):
        code, output = self.verify(self.build)
        self.assertEqual(code, 1, output)
        self.assertIn("missing visual review", output)

    def test_verify_accepts_a_completed_visual_review(self):
        build = self.copy("screen_demo-reviewed")
        self.complete_review(build)

        code, output = self.verify(build)

        self.assertEqual(code, 0, output)
        self.assertIn("DELIVERY=PASS", output)

    def test_verify_rejects_a_review_that_skips_a_segment(self):
        build = self.copy("screen_demo-partial-review")
        self.complete_review(build, keep=lambda frame: frame["segment"] != "02-readback")

        code, output = self.verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("reviewed no frame inside segment 02-readback", output)

    def test_verify_rejects_a_review_that_skips_the_ending(self):
        build = self.copy("screen_demo-no-ending")
        self.complete_review(build, keep=lambda frame: not frame["frame"].endswith("-end.png"))

        code, output = self.verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("last second", output)

    def test_verify_rejects_a_review_left_pending_or_unscored(self):
        build = self.copy("screen_demo-pending-review")
        self.complete_review(build, status="pending", dimensions={}, reviewer="")
        code, output = self.verify(build)
        self.assertEqual(code, 1, output)
        self.assertIn("visual critic status is 'pending'", output)
        self.assertIn("subtitle_legibility is not scored", output)
        self.assertIn("names no reviewer", output)

    def test_verify_fails_when_the_narration_was_edited_after_rendering(self):
        build = self.copy("screen_demo-stale-text")
        self.edit_json(build / "episode.json",
                       lambda episode: episode["segments"][1].__setitem__("text", "改掉后的旁白"))

        code, output = run(str(SCRIPTS / "verify_delivery.py"), str(build))

        self.assertEqual(code, 1, output)
        self.assertIn("episode.json was edited after rendering", output)

    def test_verify_fails_when_a_take_was_replaced_after_rendering(self):
        build = self.copy("screen_demo-swapped-take")
        make_take(build / "take.mp4", seconds=6, pattern="smptebars")

        code, output = run(str(SCRIPTS / "verify_delivery.py"), str(build))

        self.assertEqual(code, 1, output)
        self.assertIn("take.mp4: take changed after rendering", output)

    def test_verify_fails_when_the_timeline_was_edited_after_rendering(self):
        build = self.copy("screen_demo-stale-timeline")
        self.edit_json(build / "timeline.json",
                       lambda timeline: timeline[0].__setitem__("speed", 1.0) or
                       timeline[0].__setitem__("source_start", 9.0))

        code, output = run(str(SCRIPTS / "verify_delivery.py"), str(build))

        self.assertEqual(code, 1, output)
        self.assertIn("timeline.json was edited after rendering", output)

    def test_verify_fails_when_the_delivery_note_was_edited_after_rendering(self):
        build = self.copy("screen_demo-edited-note")
        note = build / "delivery.generated.md"
        note.write_text(note.read_text(encoding="utf-8") + "\nEDITED\n", encoding="utf-8")

        code, output = run(str(SCRIPTS / "verify_delivery.py"), str(build))

        self.assertEqual(code, 1, output)
        self.assertIn("delivery.generated.md was edited after rendering", output)

    def test_verify_fails_when_the_report_has_no_episode_binding(self):
        build = self.copy("screen_demo-unbound")

        def unbind(report_path: Path):
            def change(report: dict) -> None:
                report.pop("episode")
            self.edit_json(report_path, change)
        unbind(build / "quality_gate" / "report.json")

        code, output = run(str(SCRIPTS / "verify_delivery.py"), str(build))

        self.assertEqual(code, 1, output)
        self.assertIn("no episode binding", output)

    def test_verify_requires_the_delivery_note_binding(self):
        build = self.copy("screen_demo-no-note-binding")
        self.complete_review(build)
        self.edit_json(build / "quality_gate" / "report.json",
                       lambda report: report.pop("delivery"))
        (build / "delivery.generated.md").unlink()

        code, output = self.verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("no delivery note binding", output)

    def test_verify_rejects_an_evidence_file_whose_kind_is_not_a_string_as_a_fail_line(self):
        build = self.copy("screen_demo-evidence-kind")
        self.complete_review(build)
        (build / "take.evidence.json").write_text(json.dumps({"kind": ["cdp-screencast"]}),
                                                  encoding="utf-8")

        code, output = self.verify(build)

        self.assertEqual(code, 1, output)
        for segment in ("01-open", "02-readback"):
            self.assertIn(f"FAIL: {segment}: evidence kind ['cdp-screencast'] is not a browser "
                          "recording", output)
        self.assertIn("DELIVERY=FAIL", output)
        self.assertNotIn("Traceback", output)

    def test_verify_rejects_a_shot_path_with_a_control_character_as_a_fail_line(self):
        build = self.copy("screen_demo-nul-shot")
        self.complete_review(build)
        self.edit_json(build / "episode.json", lambda episode: episode["segments"][0].__setitem__(
            "shot", "take\x00.mp4"))

        code, output = self.verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: 01-open: shot must be a relative path", output)
        self.assertIn("DELIVERY=FAIL", output)
        self.assertNotIn("Traceback", output)

    def test_verify_rejects_a_shot_path_with_a_lone_surrogate_as_a_fail_line(self):
        """A `\\ud800` escape used to raise in the hash of the whole episode; the
        episode is now rejected when it is read."""
        for index, shot in enumerate(("take\ud800.mp4", "take\udfff.mp4")):
            with self.subTest(shot=ascii(shot)):
                build = self.copy(f"screen_demo-surrogate-shot-{index}")
                self.complete_review(build)
                self.edit_json(build / "episode.json", lambda episode: episode["segments"][0].__setitem__(
                    "shot", shot), ensure_ascii=True)

                code, output = self.verify(build)

                self.assertEqual(code, 1, output)
                self.assertIn("FAIL: episode.json contains a lone surrogate escape "
                              "(segments[0].shot)", output)
                self.assertIn("DELIVERY=FAIL", output)
                self.assertNotIn("Traceback", output)

    def test_verify_rechecks_take_evidence_with_the_render_rules(self):
        build = self.copy("screen_demo-demo-stage")
        make_take(build / "take.mp4", size="1280x720")
        evidence = write_demo_stage_evidence(build, build / "take.mp4")
        write_episode(build, demo_stage_episode())
        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))
        self.assertEqual(code, 0, output)
        self.complete_review(build)
        code, output = self.verify(build)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.timeline(build)[0]["source_evidence_sha256"], sha256(evidence))

        def window_visible(data: dict) -> None:
            data["capture"]["window_visible"] = True
        self.edit_json(evidence, window_visible)
        code, output = self.verify(build)
        self.assertEqual(code, 1, output)
        self.assertIn("window was visible", output)

        self.edit_json(evidence, lambda data: data["capture"].__setitem__("window_visible", False))
        self.edit_json(evidence, lambda data: data["video"].__setitem__("frames", "many"))
        code, output = self.verify(build)
        self.assertEqual(code, 1, output)
        self.assertNotIn("Traceback", output)
        self.assertIn("FAIL:", output)

    def test_the_visual_review_needs_passing_scores_and_real_frames(self):
        build = self.copy("screen_demo-zero-scores")
        zeros = dict.fromkeys(dv_core.DIMENSIONS, 0.0)
        self.complete_review(build, dimensions=zeros)
        code, output = self.verify(build)
        self.assertEqual(code, 1, output)
        self.assertIn("below the 0.8 pass floor", output)

        build = self.copy("screen_demo-phantom-frame")
        draft = json.loads((build / "review" / "critic.draft.json").read_text(encoding="utf-8"))
        frames = [dict(draft["reviewed_frames"][0], frame="review/frames/not-there.png")]
        self.complete_review(build, reviewed_frames=frames + draft["reviewed_frames"][1:])
        code, output = self.verify(build)
        self.assertEqual(code, 1, output)
        self.assertIn("not-there.png", output)

    def test_verify_rejects_a_report_whose_loudness_was_never_measured(self):
        build = self.copy("screen_demo-no-loudness")
        self.complete_review(build)
        self.edit_json(build / "quality_gate" / "report.json",
                       lambda report: report["checks"].__setitem__("loudness_lufs", None))

        code, output = self.verify(build)

        self.assertEqual(code, 1, output)
        self.assertIn("loudness", output)

    def test_cards_open_and_close_the_video_and_pass_the_gate(self):
        build, code, output = self.render_cards("screen_demo-cards")

        self.assertEqual(code, 0, output)
        self.assertIn("gate=pass", output)
        timeline = self.timeline(build)
        self.assertEqual([item["kind"] for item in timeline], ["card", "shot", "shot", "card"])
        self.assertEqual(timeline[0]["title"], "订单任务名单 2.0")
        self.assertAlmostEqual(timeline[-1]["end"] - timeline[-1]["start"], 1.5, places=3)
        report = self.report(build)
        self.assertEqual([(item["start"], item["end"]) for item in report["exempt"]["intervals"]],
                         [(timeline[0]["start"], timeline[0]["end"]),
                          (timeline[-1]["start"], timeline[-1]["end"])])
        note = (build / "delivery.generated.md").read_text(encoding="utf-8")
        self.assertIn("card: 两个用例全部通过，等待验收", note)
        self.assertIn("card: 订单任务名单 2.0", note)
        self.complete_review(build)
        code, output = self.verify(build)
        self.assertEqual(code, 0, output)

    def test_attachment_gate_needs_the_timeline_to_accept_static_cards(self):
        build, code, output = self.render_cards("screen_demo-cards-gate")
        self.assertEqual(code, 0, output)
        video = build / "screen_demo.mp4"

        code, output = run(str(SCRIPTS / "render.py"), "gate", "--video", str(video),
                           "--work", str(build / "attach-plain"))
        self.assertEqual(code, 1, output)
        self.assertIn("T301", output)
        self.assertIn("--timeline", output)

        code, output = run(str(SCRIPTS / "render.py"), "gate", "--video", str(video),
                           "--work", str(build / "attach-timeline"),
                           "--timeline", str(build / "timeline.json"))
        self.assertEqual(code, 0, output)
        self.assertIn("GATE=PASS", output)

    def test_feedback_videos_disclose_retimed_segments_and_cards(self):
        build = self.copy("screen_demo-feedback")
        (build / "delivery.generated.md").unlink()
        episode = feedback_episode()
        for segment in episode["segments"]:
            if segment.get("text"):
                seed_narration(build, segment)
        write_episode(build, episode)

        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))

        self.assertEqual(code, 0, output)
        self.assertIn("disclosed in feedback.generated.md", output)
        self.assertNotIn("delivery.generated.md", output)
        note = (build / "feedback.generated.md").read_text(encoding="utf-8")
        speed = self.timeline(build)[0]["speed"]
        self.assertIn(f"| REPRO | 00:00.000-00:02.", note)
        self.assertIn(f"| {speed:.2f}x |", note)
        self.assertIn("01-repro plays at", note)
        self.assertIn("fast-forwarded", note)
        self.assertIn("card: 对账金额与实际不一致", note)
        self.assertNotIn("Every segment is a continuous take", note)
        self.assertFalse((build / "delivery.generated.md").exists())
        self.complete_review(build)
        code, output = self.verify(build)
        self.assertEqual(code, 0, output)

    def test_the_attachment_gate_reports_next_to_the_video_unless_told_otherwise(self):
        build, code, output = self.render_cards("screen_demo-gate-default")
        self.assertEqual(code, 0, output)
        video = build / "screen_demo.mp4"

        code, output = run(str(SCRIPTS / "render.py"), "gate", "--video", str(video),
                           "--timeline", str(build / "timeline.json"))

        self.assertEqual(code, 0, output)
        self.assertIn("GATE=PASS", output)
        self.assertTrue((build / "quality_gate-attachment" / "report.json").is_file())
        self.assertIn(str(build / "quality_gate-attachment" / "report.json"), output)
        self.assertIn("episode", self.report(build))


if __name__ == "__main__":
    unittest.main()
