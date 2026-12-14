import sys
import types
import unittest
import json
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "delivery-video" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import dv_gate  # noqa: E402


class DetectParsingTests(unittest.TestCase):
    def test_blackdetect_line_without_space_after_colon_parses(self):
        log = ("[Parsed_blackdetect_0 @ 0x763d018c00] "
               "black_start:6 black_end:11.966667 black_duration:5.966667")
        self.assertEqual(
            dv_gate.parse_detects(log, "start"),
            [{"start": 6.0, "end": 11.966667}],
        )

    def test_silence_and_freeze_lines_with_space_parse(self):
        log = (
            "[Parsed_silencedetect_0 @ 0x7a41010c00] silence_start: 2.5\n"
            "[Parsed_silencedetect_0 @ 0x7a41010c00] silence_end: 5 | silence_duration: 2.5\n"
            "[Parsed_freezedetect_0 @ 0x7cc7018c00] lavfi.freezedetect.freeze_start: 6\n"
        )
        spans = dv_gate.parse_detects(log, "start")
        self.assertEqual(spans[0], {"start": 2.5, "end": 5.0})
        self.assertEqual(spans[1], {"start": 6.0})

    def test_trailing_start_without_end_is_kept(self):
        self.assertEqual(
            dv_gate.parse_detects("freeze_start: 4", "start"),
            [{"start": 4.0}],
        )


class QualityGateDetectTests(unittest.TestCase):
    """Gate level: ffmpeg-format detect logs drive B101/T301/T304."""

    DURATION = 12.0
    # Passed as `duration` to run_gate when ffprobe reports no container duration at all.
    NO_DURATION = object()

    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory(prefix="dv-gate-detect-")
        root = Path(self._tmp.name)
        self.video = root / "screen_demo.mp4"
        self.video.write_bytes(b"0" * 16)
        self.work = root / "gate"

    def tearDown(self):
        self._tmp.cleanup()

    def run_gate(self, detect_logs: dict, frame_rate: str = "30/1",
                exempt=None, loudnorm_ok: bool = True, input_i: str = "-14.0",
                decode: tuple = (0, ""), scan_exit: dict = None, duration=None) -> dict:
        """`scan_exit` maps a scan's filter name to the (returncode, stderr) its ffmpeg
        returns instead of a log; `duration` replaces the probed container duration."""
        fmt = {"size": "1500000"}
        if duration is not self.NO_DURATION:
            fmt["duration"] = str(self.DURATION) if duration is None else duration
        probe = {
            "streams": [
                {"codec_type": "video", "codec_name": "h264",
                 "width": 1920, "height": 1080, "avg_frame_rate": frame_rate},
                {"codec_type": "audio", "codec_name": "aac"},
            ],
            "format": fmt,
        }
        loudnorm = f'[loudnorm @ 0x0] {{\n "input_i" : "{input_i}"\n}}\n'

        def fake_run(args, **_kwargs):
            if args[0] == "ffprobe":
                return types.SimpleNamespace(
                    returncode=0, stdout=json.dumps(probe), stderr="")
            if "-xerror" in args:
                return types.SimpleNamespace(returncode=decode[0], stdout="", stderr=decode[1])
            joined = " ".join(args)
            failed = [outcome for token, outcome in (scan_exit or {}).items() if token in joined]
            if failed:
                code, stderr = failed[0]
                return types.SimpleNamespace(returncode=code, stdout="", stderr=stderr)
            matched_logs = [log for token, log in detect_logs.items() if token in joined]
            if matched_logs:
                return types.SimpleNamespace(returncode=0, stdout="",
                                             stderr="\n".join(m for m in matched_logs if m))
            if "loudnorm" in joined:
                return types.SimpleNamespace(returncode=0 if loudnorm_ok else 1, stdout="",
                                             stderr=loudnorm if loudnorm_ok else "boom")
            raise AssertionError(f"unexpected command: {args}")

        with mock.patch.object(dv_gate.subprocess, "run", side_effect=fake_run):
            return dv_gate.quality_gate(self.video, self.work, exempt)

    def hard_codes(self, report: dict) -> list:
        return [item["code"] for item in report["hard_failures"]]

    def test_black_without_space_after_colon_triggers_b101(self):
        report = self.run_gate({
            "blackdetect": ("[Parsed_blackdetect_0 @ 0x763d018c00] "
                            "black_start:6 black_end:11.966667 black_duration:5.966667"),
            "freezedetect": "",
            "silencedetect": "",
        })
        codes = [item["code"] for item in report["hard_failures"]]
        self.assertIn("B101", codes)
        self.assertEqual(report["checks"]["black_spans"], [{"start": 6.0, "end": 11.97}])
        self.assertEqual(report["status"], "fail")

    def test_freeze_to_eof_closes_at_total_duration(self):
        report = self.run_gate({
            "blackdetect": "",
            "freezedetect": ("[Parsed_freezedetect_0 @ 0x7cc7018c00] "
                             "lavfi.freezedetect.freeze_start: 6"),
            "silencedetect": "",
        })
        codes = [item["code"] for item in report["hard_failures"]]
        self.assertIn("T301", codes)
        self.assertIn("T304", codes)
        self.assertEqual(report["checks"]["freeze_spans"], [{"start": 6.0, "end": 12.0}])
        self.assertEqual(report["status"], "fail")

    def test_unparsable_frame_rate_fails_as_m102_not_traceback(self):
        report = self.run_gate({
            "blackdetect": "",
            "freezedetect": "",
            "silencedetect": "",
        }, frame_rate="0/0")
        codes = [item["code"] for item in report["hard_failures"]]
        self.assertIn("M102", codes)
        self.assertEqual(report["status"], "fail")


    def test_exempt_intervals_hide_freeze_and_silence_inside_them(self):
        logs = {
            "blackdetect": "",
            "freezedetect": "[Parsed_freezedetect_0 @ 0x7cc7018c00] "
                            "lavfi.freezedetect.freeze_start: 0.2\n"
                            "lavfi.freezedetect.freeze_end: 2.8\n",
            "silencedetect": "[Parsed_silencedetect_0 @ 0x7a41010c00] silence_start: 0.1\n"
                             "[Parsed_silencedetect_0 @ 0x7a41010c00] silence_end: 2.9\n",
        }
        card = [{"start": 0.0, "end": 3.0}]

        plain = self.run_gate(logs)
        exempt = self.run_gate(logs, exempt=card)

        self.assertIn("T301", [item["code"] for item in plain["hard_failures"]])
        self.assertEqual(exempt["status"], "pass")
        self.assertEqual(exempt["checks"]["freeze_spans"], [])
        self.assertEqual(exempt["checks"]["silence_spans"], [])
        self.assertEqual(exempt["exempt"]["seconds"], 3.0)

    def test_only_the_part_of_a_span_outside_the_card_counts(self):
        logs = {
            "blackdetect": "",
            "freezedetect": "[Parsed_freezedetect_0 @ 0x7cc7018c00] "
                            "lavfi.freezedetect.freeze_start: 2.0\n"
                            "lavfi.freezedetect.freeze_end: 4.0\n",
            "silencedetect": "",
        }
        report = self.run_gate(logs, exempt=[{"start": 0.0, "end": 2.5}])
        self.assertEqual(report["checks"]["freeze_spans"], [{"start": 2.5, "end": 4.0}])
        self.assertEqual(report["status"], "pass")

    def test_cards_may_not_cover_more_than_a_quarter_of_the_video(self):
        report = self.run_gate({"blackdetect": "", "freezedetect": "", "silencedetect": ""},
                               exempt=[{"start": 0.0, "end": 4.0}, {"start": 6.0, "end": 11.0}])
        self.assertIn("C301", [item["code"] for item in report["hard_failures"]])
        self.assertEqual(report["status"], "fail")


    def test_frozen_share_is_measured_against_footage_not_the_whole_video(self):
        logs = {
            "blackdetect": "",
            "freezedetect": "[Parsed_freezedetect_0 @ 0x7cc7018c00] "
                            "lavfi.freezedetect.freeze_start: 4\n"
                            "lavfi.freezedetect.freeze_end: 4.9\n"
                            "lavfi.freezedetect.freeze_start: 6\n"
                            "lavfi.freezedetect.freeze_end: 6.9\n",
            "silencedetect": "",
        }
        report = self.run_gate(logs, exempt=[{"start": 0.0, "end": 3.0}])
        self.assertEqual([item["code"] for item in report["hard_failures"]], ["T304"])
        self.assertIn("20% of the footage", report["hard_failures"][0]["message"])
        self.assertEqual(report["hard_failures"][0]["message"],
                         "frozen frames are 20% of the footage; cut waiting segments")

    def test_a_failed_loudness_measurement_is_a_hard_failure(self):
        report = self.run_gate({"blackdetect": "", "freezedetect": "", "silencedetect": ""},
                               loudnorm_ok=False)
        self.assertIn("L102", [item["code"] for item in report["hard_failures"]])
        self.assertEqual(report["status"], "fail")

    def test_a_video_ffmpeg_cannot_decode_to_the_end_fails_as_m104(self):
        quiet = {"blackdetect": "", "freezedetect": "", "silencedetect": ""}
        errors = "[h264 @ 0x1] Invalid NAL unit size (31535 > 16961).\n" \
                 "[in#0/mov @ 0x2] partial file"

        clean = self.run_gate(quiet)
        failing = self.run_gate(quiet, decode=(183, errors))
        logged = self.run_gate(quiet, decode=(0, errors))

        self.assertNotIn("M104", [item["code"] for item in clean["hard_failures"]])
        self.assertEqual(clean["status"], "pass")
        for report in (failing, logged):
            self.assertEqual([item["code"] for item in report["hard_failures"]], ["M104"])
            self.assertEqual(report["status"], "fail")
            self.assertIn("whole-file decode is not clean", report["hard_failures"][0]["message"])
            self.assertIn("Invalid NAL unit size", report["hard_failures"][0]["message"])
            self.assertIn("partial file", report["hard_failures"][0]["message"])
        self.assertIn("ffmpeg exit 183", failing["hard_failures"][0]["message"])

    def test_repeated_timestamps_are_not_a_decode_failure(self):
        quiet = {"blackdetect": "", "freezedetect": "", "silencedetect": ""}
        recording = ("[null @ 0x1] Application provided invalid, non monotonically increasing "
                     "dts to muxer in stream 0: 3 >= 3\n"
                     "   Last message repeated 4 times\n")

        report = self.run_gate(quiet, decode=(0, recording))

        self.assertEqual(report["hard_failures"], [])
        self.assertEqual(report["status"], "pass")

    def test_a_timestamp_note_does_not_hide_a_real_decode_error(self):
        quiet = {"blackdetect": "", "freezedetect": "", "silencedetect": ""}
        mixed = ("[null @ 0x1] Application provided invalid, non monotonically increasing "
                 "dts to muxer in stream 0: 3 >= 3\n"
                 "   Last message repeated 4 times\n"
                 "[h264 @ 0x3] Error splitting the input into NAL units.\n"
                 "   Last message repeated 2 times\n")

        report = self.run_gate(quiet, decode=(0, mixed))

        self.assertEqual([item["code"] for item in report["hard_failures"]], ["M104"])
        message = report["hard_failures"][0]["message"]
        self.assertIn("Error splitting the input into NAL units", message)
        self.assertNotIn("non monotonically", message)

    def test_a_report_path_that_cannot_be_created_is_a_clean_fail(self):
        self.work = self.video.parent / "gate"
        self.work.write_bytes(b"not a directory")
        with self.assertRaisesRegex(dv_gate.RenderError,
                                    "cannot create the gate report directory"):
            self.run_gate({"blackdetect": "", "freezedetect": "", "silencedetect": ""})
    def test_a_short_video_may_carry_a_normal_opening_and_closing_card(self):
        cards = [{"start": 0.0, "end": 4.0}, {"start": 10.0, "end": 12.0}]

        report = self.run_gate({"blackdetect": "", "freezedetect": "", "silencedetect": ""},
                               exempt=cards)

        self.assertEqual(report["status"], "pass")
        self.assertEqual(report["exempt"]["seconds"], 6.0)

    def test_cards_may_not_outlast_the_footage_even_in_a_short_video(self):
        report = self.run_gate({"blackdetect": "", "freezedetect": "", "silencedetect": ""},
                               exempt=[{"start": 0.0, "end": 7.5}])
        self.assertEqual([item["code"] for item in report["hard_failures"]], ["C301"])

    def test_the_short_video_allowance_is_capped_at_eight_seconds(self):
        self.DURATION = 30.0
        quiet = {"blackdetect": "", "freezedetect": "", "silencedetect": ""}
        within = [{"start": 0.0, "end": 5.0}, {"start": 27.1, "end": 30.0}]
        over = [{"start": 0.0, "end": 5.0}, {"start": 26.5, "end": 30.0}]

        self.assertEqual(self.run_gate(quiet, exempt=within)["status"], "pass")
        failing = self.run_gate(quiet, exempt=over)

        self.assertEqual([item["code"] for item in failing["hard_failures"]], ["C301"])
        self.assertIn("8s", failing["hard_failures"][0]["message"])

    def test_a_loudness_outside_the_band_is_a_hard_failure(self):
        quiet = {"blackdetect": "", "freezedetect": "", "silencedetect": ""}
        for loudness in ("-31.8", "-3.0"):
            with self.subTest(loudness=loudness):
                report = self.run_gate(quiet, input_i=loudness)
                self.assertEqual([item["code"] for item in report["hard_failures"]], ["L101"])
                self.assertIn(f"integrated loudness {loudness} LUFS outside [-30,-5]",
                              report["hard_failures"][0]["message"])
                self.assertEqual(report["checks"]["loudness_lufs"], float(loudness))

    def test_loudness_inside_the_band_including_its_edges_passes(self):
        quiet = {"blackdetect": "", "freezedetect": "", "silencedetect": ""}
        for loudness in ("-14.0", "-30", "-5"):
            with self.subTest(loudness=loudness):
                report = self.run_gate(quiet, input_i=loudness)
                self.assertEqual(report["hard_failures"], [])
                self.assertEqual(report["status"], "pass")

    def test_a_silence_of_five_seconds_or_more_is_a_hard_failure(self):
        for length in (5.0, 6.2):
            with self.subTest(length=length):
                report = self.run_gate({
                    "blackdetect": "", "freezedetect": "",
                    "silencedetect": "[Parsed_silencedetect_0 @ 0x1] silence_start: 2.1\n"
                                     f"[Parsed_silencedetect_0 @ 0x1] silence_end: {2.1 + length} | "
                                     f"silence_duration: {length}\n",
                })
                self.assertEqual([item["code"] for item in report["hard_failures"]], ["E301"])
                self.assertIn(f"longest silence span {length:.1f}s >= 5.0s",
                              report["hard_failures"][0]["message"])

    def test_a_silence_between_two_and_five_seconds_only_warns(self):
        for length in (2.0, 4.9):
            with self.subTest(length=length):
                report = self.run_gate({
                    "blackdetect": "", "freezedetect": "",
                    "silencedetect": "[Parsed_silencedetect_0 @ 0x1] silence_start: 3\n"
                                     "[Parsed_silencedetect_0 @ 0x1] silence_end: "
                                     f"{3 + length} | silence_duration: {length}\n",
                })
                self.assertEqual(report["hard_failures"], [])
                self.assertEqual([item["code"] for item in report["warnings"]], ["E301"])
                self.assertEqual(report["status"], "pass")

    def test_a_silence_shorter_than_two_seconds_is_not_reported(self):
        report = self.run_gate({
            "blackdetect": "", "freezedetect": "",
            "silencedetect": "[Parsed_silencedetect_0 @ 0x1] silence_start: 3\n"
                             "[Parsed_silencedetect_0 @ 0x1] silence_end: 4.5 | "
                             "silence_duration: 1.5\n",
        })
        self.assertEqual(report["hard_failures"], [])
        self.assertEqual(report["warnings"], [])

    def test_a_scan_ffmpeg_could_not_run_is_a_hard_failure(self):
        quiet = {"blackdetect": "", "freezedetect": "", "silencedetect": ""}
        error = "No such filter: 'freezedetect'"
        for token, code, unevaluated, span_keys in (
            ("blackdetect", "M106", "B101, T301 and T304 were",
             ("black_spans", "freeze_spans")),
            ("silencedetect", "E103", "E301 was", ("silence_spans",)),
        ):
            with self.subTest(scan=token):
                report = self.run_gate(quiet, scan_exit={token: (234, error)})

                self.assertEqual(self.hard_codes(report), [code])
                self.assertEqual(report["status"], "fail")
                message = report["hard_failures"][0]["message"]
                self.assertIn(f"scan did not complete (ffmpeg exit 234), so {unevaluated} "
                              "not evaluated", message)
                self.assertIn(error, message)
                self.assertEqual(report["checks"]["loudness_lufs"], -14.0)
                for key in span_keys:
                    self.assertNotIn(key, report["checks"])

    def test_failed_scans_cannot_leave_the_gate_passing_or_be_read_as_detections(self):
        report = self.run_gate(
            {"blackdetect": "black_start:1 black_end:9", "freezedetect": "",
             "silencedetect": "silence_start: 0\n"},
            scan_exit={"blackdetect": (234, "stopped midway"), "silencedetect": (234, "boom")},
        )

        self.assertEqual(self.hard_codes(report), ["M106", "E103"])
        self.assertEqual(report["status"], "fail")
        self.assertEqual(report["score"], {"total": 80})
        self.assertNotIn("black_spans", report["checks"])
        self.assertNotIn("silence_spans", report["checks"])
        self.assertEqual(report["warnings"], [])

    def test_an_unreadable_container_duration_fails_as_m105_instead_of_crashing(self):
        open_black = {"blackdetect": "[Parsed_blackdetect_0 @ 0x0] black_start:4\n",
                      "freezedetect": "", "silencedetect": ""}
        for duration in (self.NO_DURATION, "N/A", "nan", "inf", "0", "-3"):
            with self.subTest(duration=duration):
                report = self.run_gate(open_black, duration=duration)

                self.assertEqual(self.hard_codes(report), ["M105"])
                self.assertEqual(report["status"], "fail")
                self.assertIsNone(report["duration_s"])
                self.assertIn("cannot be judged", report["hard_failures"][0]["message"])
                self.assertEqual(report["checks"]["loudness_lufs"], -14.0)
                for key in ("bitrate_kbps", "black_spans", "freeze_spans", "silence_spans"):
                    self.assertNotIn(key, report["checks"])
                raw = (self.work / "report.json").read_text(encoding="utf-8")
                self.assertNotIn("Infinity", raw)
                self.assertNotIn("NaN", raw)

    def test_the_duration_reported_by_the_container_is_named_in_m105(self):
        unreadable = self.run_gate({"blackdetect": "", "freezedetect": "", "silencedetect": ""},
                                   duration="N/A")
        absent = self.run_gate({"blackdetect": "", "freezedetect": "", "silencedetect": ""},
                               duration=self.NO_DURATION)

        self.assertIn("container duration 'N/A' is not a positive number of seconds",
                      unreadable["hard_failures"][0]["message"])
        self.assertIn("the container reports no duration",
                      absent["hard_failures"][0]["message"])

    def test_cards_are_not_waved_through_when_the_duration_is_unreadable(self):
        cards = [{"start": 0.0, "end": 7.5}]
        report = self.run_gate({"blackdetect": "", "freezedetect": "", "silencedetect": ""},
                               exempt=cards, duration="N/A")

        self.assertEqual(self.hard_codes(report), ["M105"])
        self.assertEqual(report["status"], "fail")
        self.assertEqual(report["exempt"],
                         {"intervals": [{"start": 0.0, "end": 7.5}], "seconds": None})

if __name__ == "__main__":
    unittest.main()
