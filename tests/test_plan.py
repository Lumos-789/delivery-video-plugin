from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "delivery-video" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import dv_episode  # noqa: E402
import dv_plan  # noqa: E402
import dv_tts  # noqa: E402


def item(seconds: float, kind: str = "shot", speed: float | None = None,
         **segment) -> dv_plan.Planned:
    return dv_plan.Planned(dict(segment, id="s1", kind=kind), seconds, speed=speed)


class SpeedErrorTests(unittest.TestCase):
    def error(self, start: float, end: float, seconds: float) -> str | None:
        return dv_episode.speed_error({"id": "s1", "start": start, "end": end}, seconds)

    def test_a_real_time_speed_is_accepted(self):
        self.assertIsNone(self.error(0.5, 4.5, 3.0))

    def test_a_fast_segment_is_told_the_footage_and_narration_that_would_fit(self):
        message = self.error(0.5, 8.7, 2.0)
        self.assertIn("4.10x outside 0.3x..3x", message)
        self.assertIn("footage 8.20s, narration 2.00s", message)
        self.assertIn("near real time (0.7x-1.5x) it needs about 1.4-3.0s of footage "
                      "or 5.5-11.7s of narration", message)

    def test_a_slow_segment_is_told_how_to_shorten_the_narration(self):
        message = self.error(0.0, 0.5, 4.0)
        self.assertIn("0.12x outside", message)
        self.assertIn("2.8-6.0s of footage or 0.6-0.7s of narration", message)

    def test_the_narration_hint_never_goes_below_the_lead_in_and_tail(self):
        self.assertIn("0.6s of narration", self.error(0.0, 0.4, 6.0))


class PlanRuleTests(unittest.TestCase):
    def test_problems_list_every_bad_segment_and_the_card_overrun(self):
        bad = dv_plan.Planned({"id": "s2"}, 2.0, speed=4.0,
                              problem="s2: recording speed 4.00x outside 0.3x..3x")
        planned = [item(5.0, kind="card"), item(2.0, speed=1.0), bad]

        problems = dv_plan.problems(planned)

        self.assertEqual(problems[0], "s2: recording speed 4.00x outside 0.3x..3x")
        self.assertTrue(problems[1].startswith("C301: static cards take 5.0s of a 9.0s video"))

    def test_cards_within_the_allowance_raise_no_problem(self):
        self.assertEqual(dv_plan.problems([item(3.0, kind="card"), item(9.0, speed=1.0)]), [])

    def test_the_notice_names_segments_played_away_from_real_time(self):
        self.assertIsNone(dv_plan.retime_notice(item(2.0, speed=1.0)))
        self.assertIsNone(dv_plan.retime_notice(item(3.0, kind="card")))
        self.assertIn("s1: playback 1.60x -- the footage is fast-forwarded",
                      dv_plan.retime_notice(item(2.0, speed=1.6)))
        self.assertIn("s1: playback 0.60x -- the footage is slowed down",
                      dv_plan.retime_notice(item(2.0, speed=0.6)))

    def test_the_plan_lines_show_how_each_narration_fits_its_footage(self):
        shot = item(2.6, speed=1.15, start=0.5, end=3.5)
        self.assertEqual(dv_plan.describe(shot),
                         "s1: narration 2.60s, footage 3.00s, speed 1.15x")
        narrated = dv_plan.Planned({"id": "s1", "kind": "card"}, 2.6,
                                   narration=dv_tts.Narration(Path("s1.mp3"), 2.6, []))
        self.assertEqual(dv_plan.describe(narrated), "s1: card, narration 2.60s")
        self.assertEqual(dv_plan.describe(item(2.5, kind="card")), "s1: card, 2.50s")

    def test_the_summary_splits_the_total_into_footage_and_cards(self):
        planned = [item(2.5, kind="card"), item(4.0, speed=1.0), item(1.5, kind="card")]
        self.assertEqual(dv_plan.summary(planned),
                         "3 segment(s), 8.00s in total (footage 4.00s, cards 4.00s)")


class PlanSegmentsTests(unittest.TestCase):
    """plan_segments against a stub narration service: no network, no rendering."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="dv-plan-")
        self.build = Path(self._tmp.name).resolve()
        (self.build / "take.mp4").write_bytes(b"take")
        self.calls: list[str] = []

    def tearDown(self):
        self._tmp.cleanup()

    def plan(self, segments: list, seconds: float = 2.6) -> list:
        source = dv_episode.Source(self.build / "take.mp4", 1920, 1080, 12.0, None)
        sources = {segment["id"]: source for segment in segments}

        async def synth(segment: dict, voice: str, rate: str, build: Path) -> dv_tts.Narration:
            self.calls.append(segment["id"])
            return dv_tts.Narration(build / f"{segment['id']}.mp3", seconds, [])

        with mock.patch.object(dv_plan, "synth", synth):
            return dv_plan.plan_segments(self.build, segments, sources, "v", "+5%")

    def test_every_segment_is_timed_and_a_bad_speed_stays_on_its_segment(self):
        planned = self.plan([
            {"id": "01-open", "label": "打开", "shot": "take.mp4", "start": 0.5, "end": 3.1,
             "text": "打开页面"},
            {"id": "02-save", "label": "保存", "shot": "take.mp4", "start": 4.0, "end": 14.0,
             "text": "保存"},
        ])

        self.assertEqual([entry.problem for entry in planned][0], None)
        self.assertIn("02-save: recording speed 3.85x", planned[1].problem)
        self.assertEqual(planned[0].take_digest, planned[1].take_digest)
        self.assertEqual(self.calls, ["01-open", "02-save"])

    def test_a_silent_card_is_planned_from_its_duration_without_narration(self):
        planned = self.plan([{"id": "99-close", "kind": "card", "title": "通过", "duration": 2.5},
                             {"id": "00-open", "kind": "card", "title": "开场", "text": "这次演示"}])

        self.assertEqual([entry.seconds for entry in planned], [2.5, 2.6])
        self.assertEqual(self.calls, ["00-open"])
        self.assertTrue(dv_plan.problems(planned)[0].startswith("C301"))


if __name__ == "__main__":
    unittest.main()
