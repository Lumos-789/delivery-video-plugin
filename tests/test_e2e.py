"""End-to-end render tests against one baseline build: the plan, the clips, the
assembly, the gate bindings and the generated note."""

import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from e2e_common import *  # noqa: E402,F401,F403


@unittest.skipUnless(FFMPEG and FFPROBE and have_dist("edge-tts") and have_dist("Pillow"),
                     "ffmpeg, ffprobe, edge-tts and Pillow are required")
class OfflineRenderTests(OfflineRenderBase):
    def test_renders_a_gated_artifact_from_cached_narration(self):
        self.assertEqual(self.code, 0, self.output)
        self.assertIn("COMPLETE", self.output)
        self.assertNotIn("Traceback", self.output)
        for name in ("screen_demo.mp4", "timeline.json", "cover.png", "quality_gate/report.json"):
            self.assertTrue((self.build / name).is_file(), name)
        report = json.loads((self.build / "quality_gate" / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "pass")
        self.assertEqual(report["hard_failures"], [])
        self.assertEqual(report["video_sha256"], sha256(self.build / "screen_demo.mp4"))

    def test_timeline_covers_every_segment_in_order(self):
        timeline = json.loads((self.build / "timeline.json").read_text(encoding="utf-8"))
        self.assertEqual([item["id"] for item in timeline], ["01-open", "02-readback"])
        self.assertEqual(timeline[0]["start"], 0)
        self.assertAlmostEqual(timeline[0]["end"], timeline[1]["start"], places=3)

    def test_render_refuses_a_browser_segment_without_evidence(self):
        build = self.copy("screen_demo-noevidence")
        episode = delivery_episode()
        episode["segments"][0]["source"] = "browser"
        write_episode(build, episode)
        (build / "screen_demo.mp4").unlink()

        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL:", output)
        self.assertIn("evidence", output)
        self.assertFalse((build / "screen_demo.mp4").exists())

    def test_render_rejects_a_segment_id_with_a_slash_as_a_fail_line(self):
        build = self.copy("screen_demo-slash")
        episode = delivery_episode()
        episode["segments"][0]["id"] = "a/b"
        seed_narration(build, episode["segments"][0])
        write_episode(build, episode)

        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL:", output)
        self.assertNotIn("Traceback", output)

    def test_timeline_records_playback_speed_and_the_take_fingerprint(self):
        for item in self.timeline(self.build):
            self.assertEqual(item["kind"], "shot")
            self.assertAlmostEqual(item["speed"], 1.0, delta=0.05)
            self.assertEqual(item["source_sha256"], sha256(self.build / "take.mp4"))

    def test_gate_report_binds_the_episode_and_the_timeline(self):
        report = self.report(self.build)
        self.assertEqual(report["episode"],
                         {"file": "episode.json", "sha256": dv_core.content_sha256(self.episode)})
        self.assertEqual(report["timeline"]["sha256"], sha256(self.build / "timeline.json"))

    def test_delivery_note_lists_every_segment_and_is_bound(self):
        note = self.build / "delivery.generated.md"
        text = note.read_text(encoding="utf-8")
        self.assertIn("`take.mp4`", text)
        self.assertIn("1.00x", text)
        self.assertIn("00:00.000-00:02.", text)
        self.assertIn(self.report(self.build)["video_sha256"], text)
        self.assertEqual(self.report(self.build)["delivery"],
                         {"file": "delivery.generated.md", "sha256": sha256(note)})

    def test_delivery_note_carries_the_version_evidence_block(self):
        build = self.copy("screen_demo-evidence")
        episode = delivery_episode()
        episode["evidence"] = {"git_sha": "abc1234", "environment": "staging"}
        write_episode(build, episode)
        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))
        self.assertEqual(code, 0, output)
        text = (build / "delivery.generated.md").read_text(encoding="utf-8")
        self.assertIn("git_sha: abc1234", text)
        self.assertIn("environment: staging", text)

    def test_render_calls_out_clearly_retimed_segments(self):
        build = self.copy("screen_demo-retimed")
        episode = delivery_episode()
        episode["segments"][0]["end"] = 6.6
        write_episode(build, episode)

        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))

        self.assertEqual(code, 0, output)
        self.assertIn("WARN 01-open: playback", output)
        self.assertIn("fast-forwarded", output)
        speed = self.timeline(build)[0]["speed"]
        self.assertTrue(2.0 < speed < 2.6, speed)
        self.assertIn(f"{speed:.2f}x", (build / "delivery.generated.md").read_text(encoding="utf-8"))

    def test_every_speed_problem_is_reported_before_any_segment_renders(self):
        build = self.copy("screen_demo-late-slow")
        episode = delivery_episode()
        episode["segments"][1]["start"], episode["segments"][1]["end"] = 4.0, 4.3
        write_episode(build, episode)
        for stale in (build / "tts").glob("02-readback.*"):
            stale.unlink()
        for stale in (build / "tts").glob("02-readback.*"):
            stale.unlink()
        for rendered in (build / "clips").glob("01-open.*"):
            rendered.unlink()
        calls = fake_tts.fake_edge_tts(self)
        out = io.StringIO()

        with redirect_stdout(out):
            with self.assertRaises(render.RenderError) as caught:
                render.cmd_render(build)

        message = str(caught.exception)
        self.assertIn("02-readback", message)
        self.assertIn("speed", message)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("RENDERED", out.getvalue())
        self.assertFalse((build / "clips" / "01-open.mp4").exists())

    def test_preflight_reports_legacy_cache_files_once(self):
        build = self.copy("screen_demo-legacy")
        mp3 = next((build / "tts").glob("01-open.*.mp3"))
        clock = mp3.with_suffix(".json")
        (build / "tts" / "legacy-01-open.mp3").write_bytes(b"x")
        (build / "tts" / "legacy-01-open.json").write_text("{}", encoding="utf-8")

        code, output = run(str(SCRIPTS / "preflight.py"), str(build))

        self.assertEqual(code, 0, output)
        self.assertEqual(output.count("legacy TTS cache"), 1, output)
        self.assertIn("legacy-01-open.mp3", output)
        self.assertNotIn(mp3.name, output.split("legacy TTS cache")[1])

    def test_a_corrupt_narration_cache_is_a_clean_fail(self):
        build = self.copy("screen_demo-corrupt-cache")
        mp3 = next((build / "tts").glob("01-open.*.mp3"))
        mp3.with_suffix(".json").write_text("{", encoding="utf-8")

        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL:", output)
        self.assertIn("corrupt TTS clock", output)
        self.assertNotIn("Traceback", output)

    def test_fullbleed_is_the_default_layout(self):
        build = self.copy("screen_demo-default-layout")
        episode = delivery_episode()
        episode.pop("layout")
        write_episode(build, episode)

        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))

        self.assertEqual(code, 0, output)
        from PIL import Image
        frame = build / "frame.png"
        ffmpeg("-ss", "1", "-i", str(build / "screen_demo.mp4"), "-frames:v", "1", str(frame))
        image = Image.open(frame).convert("RGB")
        for column in (8, image.width - 9):
            pixel = image.getpixel((column, 540))
            distance = sum(abs(a - b) for a, b in zip(pixel, (16, 24, 43)))
            self.assertGreater(distance, 60, (column, pixel))

    def test_a_take_smaller_than_the_canvas_is_called_out(self):
        build = self.copy("screen_demo-small-take")
        make_take(build / "take.mp4", size="1280x720")

        code, output = run(str(SCRIPTS / "preflight.py"), str(build))

        self.assertEqual(code, 0, output)
        self.assertIn("1280x720 is smaller than the 1920x1080 canvas", output)

    def test_a_video_track_of_exactly_two_seconds_still_gets_a_cover(self):
        """The loudnorm pass stretches the audio past the video's 2s, so the
        container duration alone once misrouted this take to the 2s seek. Segment
        lengths are frame-aligned, so 58/30s, 60/30s and 61/30s are the three
        video-track lengths straddling the boundary."""
        for audio_s, frames in ((1.32, 58), (1.38, 60), (1.41, 61)):
            with self.subTest(video_s=round(frames / 30, 3)):
                build = self.copy(f"screen_demo-cover-{frames}")
                segment = {"id": "01-open", "label": "打开", "shot": "take.mp4",
                           "start": 0.5, "end": 2.5, "text": "打开页面"}
                seed_narration(build, segment, seconds=audio_s)
                episode = delivery_episode()
                episode["segments"] = [segment]
                write_episode(build, episode)
                self.assertEqual(dv_tts.segment_seconds(audio_s), frames / 30)

                code, output = run(str(SCRIPTS / "render.py"), "render", str(build))

                self.assertEqual(code, 0, output)
                self.assertTrue((build / "cover.png").is_file())
                self.assertNotIn("Traceback", output)
                self.assertEqual(round(dv_core.video_duration(build / "screen_demo.mp4"), 3),
                                 round(frames / 30, 3))

    def test_a_segment_named_like_its_take_leaves_the_take_untouched(self):
        build = self.copy("screen_demo-samename")
        episode = delivery_episode()
        shutil.copy(build / "take.mp4", build / "01-open.mp4")
        for segment in episode["segments"]:
            segment["shot"] = "01-open.mp4"
        write_episode(build, episode)
        before = sha256(build / "01-open.mp4")

        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))

        self.assertEqual(code, 0, output)
        self.assertEqual(sha256(build / "01-open.mp4"), before)
        self.assertEqual(self.timeline(build)[0]["source_sha256"], before)
        self.assertTrue((build / "clips" / "01-open.mp4").is_file())

    def test_assembly_files_cannot_collide_with_segment_ids(self):
        build = self.copy("screen_demo-reserved-ids")
        episode = delivery_episode()
        for segment, new_id in zip(episode["segments"], ("picture", "voice")):
            for stale in (build / "tts").glob(f"{segment['id']}.*"):
                stale.unlink()
            segment["id"] = new_id
            seed_narration(build, segment)
        write_episode(build, episode)

        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))

        self.assertEqual(code, 0, output)
        self.assertIn("gate=pass", output)
        self.assertEqual([item["id"] for item in self.timeline(build)], ["picture", "voice"])

    def test_a_truncated_take_fails_with_the_real_reason(self):
        build = self.copy("screen_demo-truncated")
        make_take(build / "take.mp4", faststart=True)
        data = (build / "take.mp4").read_bytes()
        (build / "take.mp4").write_bytes(data[:len(data) // 2])
        episode = delivery_episode()
        first = episode["segments"][0]
        first["start"], first["end"] = 0.5, 7.5
        for stale in (build / "tts").glob("01-open.*"):
            stale.unlink()
        seed_narration(build, first, seconds=6)
        write_episode(build, episode)

        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))

        self.assertEqual(code, 1, output)
        self.assertNotIn("Traceback", output)
        self.assertIn("FAIL:", output)
        self.assertIn("01-open: recording ends after", output)
        self.assertNotIn("gate=pass", output)

    def test_no_temporary_or_per_segment_files_are_left_at_the_build_root(self):
        root = sorted(path.name for path in self.build.iterdir() if path.is_file())
        self.assertEqual(root, ["cover.png", "delivery.generated.md", "episode.json",
                                "screen_demo.mp4", "take.mp4", "timeline.json"])
        self.assertTrue((self.build / "clips" / "01-open.mp4").is_file())

    def test_every_speed_problem_is_listed_at_once(self):
        build = self.copy("screen_demo-two-slow")
        episode = delivery_episode()
        episode["segments"][0]["start"], episode["segments"][0]["end"] = 0.5, 0.8
        episode["segments"][1]["start"], episode["segments"][1]["end"] = 4.0, 4.3
        write_episode(build, episode)
        for stale in (build / "tts").glob("*"):
            stale.unlink()
        calls = fake_tts.fake_edge_tts(self)
        out = io.StringIO()

        with redirect_stdout(out):
            with self.assertRaises(render.RenderError) as caught:
                render.cmd_render(build)

        self.assertIn("01-open", str(caught.exception))
        self.assertIn("02-readback", str(caught.exception))
        self.assertEqual(len(calls), 2)
        self.assertNotIn("RENDERED", out.getvalue())

    def test_a_clean_render_and_preflight_produce_no_warnings(self):
        self.assertEqual(self.report(self.build)["warnings"], [])
        code, output = run(str(SCRIPTS / "preflight.py"), str(self.build))
        self.assertEqual(code, 0, output)
        self.assertIn("PREFLIGHT=PASS warnings=0", output)

    def test_a_narrated_card_checks_its_cached_narration_in_preflight(self):
        build = self.copy("screen_demo-card-cache")
        episode = card_episode()
        for segment in episode["segments"]:
            if segment.get("text"):
                seed_narration(build, segment, seconds=6 if segment.get("shot") else 2)
        write_episode(build, episode)
        card = episode["segments"][0]
        clock = dv_tts.cache_files(build, card["id"], card["text"], VOICE, "+5%")[1]
        clock.write_text("{", encoding="utf-8")

        code, output = run(str(SCRIPTS / "preflight.py"), str(build))

        self.assertEqual(code, 1, output)
        self.assertIn("corrupt TTS clock", output)

    def test_playback_speed_moves_the_footage_in_the_right_direction(self):
        build = self.copy("screen_demo-speed-direction")
        make_time_coded_take(build / "take.mp4")
        episode = delivery_episode()
        fast, slow = episode["segments"]
        fast["start"], fast["end"] = 0.0, 4.0
        slow["start"], slow["end"] = 0.0, 2.0
        for stale in (build / "tts").glob("02-readback.*"):
            stale.unlink()
        seed_narration(build, slow, seconds=4)
        write_episode(build, episode)

        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))

        self.assertEqual(code, 0, output)
        fast, slow = self.timeline(build)
        self.assertGreater(fast["speed"], 1.4)
        self.assertLess(slow["speed"], 0.5)
        self.assertEqual(center_color(build, 1.0), "green")
        self.assertEqual(center_color(build, fast["end"] - 0.2), "yellow")
        self.assertEqual(center_color(build, slow["start"] + 1.0), "red")
        self.assertEqual(center_color(build, slow["end"] - 0.2), "green")

    def test_no_staging_or_temp_files_survive_a_failed_or_successful_render(self):
        build = self.copy("screen_demo-leftovers")
        stray = [build / "screen_demo.rendering.mp4", build / "tts" / "stray.tmp"]
        for path in stray:
            path.write_bytes(b"stale")

        def explode(raw, final):
            final.write_bytes(b"half written")
            raise render.RenderError("loudness measurement failed:\nsimulated")
        original = render.loudnorm_finalize
        render.loudnorm_finalize = explode
        try:
            with redirect_stdout(io.StringIO()):
                with self.assertRaises(render.RenderError):
                    render.cmd_render(build)
        finally:
            render.loudnorm_finalize = original
        self.assertEqual([path.name for path in build.rglob("*.tmp")], [])
        self.assertFalse((build / "screen_demo.rendering.mp4").exists())

        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))
        self.assertEqual(code, 0, output)
        self.assertEqual([path.name for path in build.rglob("*.tmp")], [])
        self.assertFalse((build / "screen_demo.rendering.mp4").exists())

    def test_no_output_the_render_writes_may_be_a_take_however_it_is_spelled(self):
        build = self.copy("screen_demo-guard")
        (build / "clips" / "01-open.mp4").write_bytes(b"x")
        episode = delivery_episode()

        def source(path: Path) -> dv_episode.Source:
            return dv_episode.Source(path=path, width=1920, height=1080, duration=12.0,
                                     evidence=None)

        safe = {segment["id"]: source(build / "take.mp4") for segment in episode["segments"]}
        dv_plan.guard_outputs(build, episode["segments"], safe, VOICE, "+5%")
        sitting_on_clip = dict(safe, **{"01-open": source(build / "clips" / "01-open.mp4")})
        with self.assertRaisesRegex(dv_plan.RenderError,
                                    "refusing to render.*clips/01-open.mp4"):
            dv_plan.guard_outputs(build, episode["segments"], sitting_on_clip, VOICE, "+5%")
        other_case = dict(safe, **{"02-readback": source(build / "CLIPS" / "02-readback.mp4")})
        with self.assertRaisesRegex(dv_plan.RenderError, "refusing to render"):
            dv_plan.guard_outputs(build, episode["segments"], other_case, VOICE, "+5%")

    def test_a_short_video_keeps_its_narrated_opening_and_closing_card(self):
        build = self.copy("screen_demo-short-with-cards")
        episode = card_episode()
        for segment in episode["segments"]:
            if segment.get("text"):
                seed_narration(build, segment)
        write_episode(build, episode)

        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))

        self.assertEqual(code, 0, output)
        timeline = self.timeline(build)
        card_time = sum(item["end"] - item["start"] for item in timeline if item["kind"] == "card")
        self.assertGreater(card_time / timeline[-1]["end"], 0.25)

    def test_render_prints_the_plan_before_the_first_segment(self):
        self.assertRegex(self.output, r"PLAN 2 segment\(s\), 5\.\d+s in total "
                                     r"\(footage 5\.\d+s, cards 0\.00s\)")
        self.assertLess(self.output.index("PLAN 2 segment(s)"),
                        self.output.index("RENDERED 01-open"))

    def test_render_refuses_a_video_of_cards_before_rendering_anything(self):
        build = self.copy("screen_demo-slideshow")
        episode = delivery_episode()
        episode["segments"] = [{"id": "00-open", "kind": "card", "title": "只有卡片", "duration": 6}]
        write_episode(build, episode)

        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))

        self.assertEqual(code, 1, output)
        self.assertIn("nothing rendered yet", output)
        self.assertIn("C301", output)
        self.assertNotIn("RENDERED", output)
        self.assertFalse((build / "clips" / "00-open.mp4").exists())

    def test_the_chip_row_moves_to_the_top_right_corner_on_request(self):
        grey, backing = (128, 128, 128), dv_draw.BACKING
        corners = {}
        for name, chips in (("screen_demo-chips-left", None),
                            ("screen_demo-chips-right", "top-right")):
            build = self.copy(name)
            # testsrc2 keeps the gate's freeze scan happy; flat grey caps cover both
            # top corners so a chip box there is tellable from the untouched page.
            ffmpeg("-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=12", "-vf",
                   "drawbox=x=0:y=0:w=400:h=80:color=0x808080:t=fill,"
                   "drawbox=x=1520:y=0:w=400:h=80:color=0x808080:t=fill",
                   "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                   str(build / "take.mp4"))
            episode = delivery_episode()
            if chips:
                episode["chips"] = chips
            write_episode(build, episode)
            code, output = run(str(SCRIPTS / "render.py"), "render", str(build))
            self.assertEqual(code, 0, output)
            corners[chips] = self.corner_pixels(build)

        self.assertTrue(self.nearer(corners[None][0], backing, grey), corners[None])
        self.assertTrue(self.nearer(corners[None][1], grey, backing), corners[None])
        self.assertTrue(self.nearer(corners["top-right"][0], grey, backing), corners["top-right"])
        self.assertTrue(self.nearer(corners["top-right"][1], backing, grey), corners["top-right"])


if __name__ == "__main__":
    unittest.main()
