from __future__ import annotations

import contextlib
import io
import json
import os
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
sys.path.insert(0, str(Path(__file__).resolve().parent))
import render  # noqa: E402
import e2e_common as e2e  # noqa: E402

FFMPEG, FFPROBE = e2e.FFMPEG, e2e.FFPROBE
CHIP_ROW = 34
BAND = range(e2e.dv_draw.SUBTITLE_Y - 24, e2e.dv_draw.SUBTITLE_Y + 25)


def make_page_take(path: Path) -> None:
    """A flat grey page with light temporal noise: motion for the freeze scan, while
    the chip row and the subtitle band keep their uniform colours."""
    e2e.ffmpeg("-f", "lavfi", "-i", "color=c=0x505050:s=1920x1080:r=30:d=12",
               "-vf", "noise=alls=8:allf=t",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
               str(path))


def frame(build: Path, when: float):
    from PIL import Image
    path = build / "probe-frame.png"
    e2e.ffmpeg("-ss", f"{when:.3f}", "-i", str(build / "screen_demo.mp4"), "-frames:v", "1",
               str(path))
    with Image.open(path) as image:
        extracted = image.convert("RGB")
    path.unlink()
    return extracted


def near(pixel: tuple, color: tuple, tolerance: int) -> bool:
    return max(abs(a - b) for a, b in zip(pixel, color)) <= tolerance


def span(image, color: tuple, tolerance: int) -> tuple[int, int]:
    """Leftmost and rightmost chip-row pixel within `tolerance` of `color`."""
    row = [x for x in range(image.width)
           if near(image.getpixel((x, CHIP_ROW)), color, tolerance)]
    return min(row), max(row)


def band_pixels(image) -> tuple[list[int], list[int]]:
    """Columns holding lit glyph pixels and columns holding any other subtitle ink."""
    lit, ink = set(), set()
    for y in BAND:
        for x in range(image.width):
            pixel = image.getpixel((x, y))
            if min(pixel) >= 220:
                lit.add(x)
            elif 100 <= sum(pixel) / 3 <= 215:
                ink.add(x)
    return sorted(lit), sorted(ink)


def lit_chars_at(text: str, milliseconds: float) -> int:
    """How many characters the seeded clock has spoken `milliseconds` into the narration."""
    starts = []
    for index in range(0, len(text), 2):
        token = text[index:index + 2]
        start, end = 250 + index // 2 * 500, 600 + index // 2 * 500
        starts += [round(start + (end - start) * offset / len(token))
                   for offset in range(len(token))]
    return sum(1 for value in starts if value <= milliseconds)


def loudness(video: Path) -> float:
    result = subprocess.run(
        [FFMPEG, "-nostdin", "-i", str(video), "-af",
         "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL)
    return float(json.loads(result.stderr[result.stderr.rindex("{"):result.stderr.rindex("}") + 1])
                 ["input_i"])


NEEDS = "ffmpeg, ffprobe, edge-tts and Pillow are required"


@unittest.skipUnless(FFMPEG and FFPROBE and e2e.have_dist("edge-tts") and e2e.have_dist("Pillow"),
                     NEEDS)
class RenderedOutputTests(unittest.TestCase):
    """What the rendered artifact itself shows: the subtitle clock, the normalized
    loudness, the duration check, the review packet and the chip row."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="dv-render-output-")
        cls.root = Path(cls._tmp.name)
        cls.build = cls.root / "screen_demo-output"
        (cls.build / "tts").mkdir(parents=True)
        make_page_take(cls.build / "take.mp4")
        cls.episode = e2e.delivery_episode()
        cls.episode["segments"][0].update(case="F-01", label="签" * 24)
        cls.episode["segments"][1]["case"] = "F-01"
        for segment in cls.episode["segments"]:
            e2e.seed_narration(cls.build, segment)
        e2e.write_episode(cls.build, cls.episode)
        cls.code, cls.output = e2e.run(str(SCRIPTS / "render.py"), "render", str(cls.build))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        self.assertEqual(self.code, 0, self.output)
        self.report = json.loads((self.build / "quality_gate" / "report.json")
                                 .read_text(encoding="utf-8"))

    def copy(self, name: str) -> Path:
        target = self.root / name
        shutil.copytree(self.build, target)
        return target

    def test_the_subtitle_lights_up_exactly_as_far_as_the_narration_has_gone(self):
        texts = {segment["id"]: segment["text"] for segment in self.episode["segments"]}
        for item in json.loads((self.build / "timeline.json").read_text(encoding="utf-8")):
            with self.subTest(segment=item["id"]):
                when = (item["start"] + item["end"]) / 2
                frame_index = round(when * render.FPS)
                spoken_ms = frame_index / render.FPS * 1000 - item["start"] * 1000 - render.LEAD * 1000
                lit, ink = band_pixels(frame(self.build, when))

                expected = lit_chars_at(texts[item["id"]], spoken_ms)
                self.assertGreater(expected, 0)
                self.assertLess(expected, len(texts[item["id"]]))
                self.assertAlmostEqual(lit[-1] - lit[0], expected * 48, delta=18)
                self.assertGreater(len([x for x in ink if x > lit[-1] + 4]), 100)

    def test_no_subtitle_is_lit_before_the_narration_starts(self):
        for when in (0.033, 0.1):
            with self.subTest(when=when):
                self.assertEqual(band_pixels(frame(self.build, when)), ([], []))

    def test_the_artifact_is_normalized_to_fourteen_lufs(self):
        measured = loudness(self.build / "screen_demo.mp4")
        self.assertTrue(-15 <= measured <= -13, measured)
        self.assertAlmostEqual(self.report["checks"]["loudness_lufs"], measured, delta=0.5)

    def test_assemble_refuses_a_duration_off_from_the_plan_and_keeps_the_old_artifact(self):
        build = self.copy("screen_demo-wrong-duration")
        before = e2e.sha256(build / "screen_demo.mp4")
        clips = [build / "clips" / "01-open.mp4", build / "clips" / "02-readback.mp4"]
        planned = json.loads((build / "timeline.json").read_text(encoding="utf-8"))[-1]["end"]

        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(render.RenderError, "final duration"):
                render.assemble(build, clips, planned + 1.0)

        self.assertFalse((build / render.STAGING_ARTIFACT).exists())
        self.assertEqual(e2e.sha256(build / "screen_demo.mp4"), before)

    def test_a_rerender_with_fewer_segments_drops_the_old_review_frames(self):
        build = self.copy("screen_demo-one-segment")
        episode = e2e.delivery_episode()
        episode["segments"] = episode["segments"][:1]
        episode["segments"][0].update(case="F-01", label="签" * 24)
        e2e.write_episode(build, episode)

        code, output = e2e.run(str(SCRIPTS / "render.py"), "render", str(build))

        self.assertEqual(code, 0, output)
        frames = sorted(path.name for path in (build / "review" / "frames").glob("*.png"))
        self.assertEqual(frames, ["01-open-end.png", "01-open-mid.png", "01-open-start.png"])
        draft = json.loads((build / "review" / "critic.draft.json").read_text(encoding="utf-8"))
        self.assertEqual([item["segment"] for item in draft["reviewed_frames"]], ["01-open"] * 3)

    def test_a_case_id_renders_with_a_full_width_label_inside_the_frame(self):
        image = frame(self.build, 1.0)
        case = span(image, e2e.dv_draw.CASE_CHIP, 45)
        label = span(image, e2e.dv_draw.BACKING, 40)

        self.assertGreaterEqual(min(case), 0)
        self.assertLess(case[1], label[0])
        self.assertLessEqual(max(label), e2e.dv_draw.W - e2e.dv_draw.CHIP_EDGE)
        self.assertGreater(label[1] - label[0], 700)

    def test_an_oversized_case_fails_preflight_and_render_without_a_traceback(self):
        build = self.copy("screen_demo-long-case")
        episode = json.loads(json.dumps(self.episode))
        episode["segments"][0]["case"] = "标" * 60
        e2e.write_episode(build, episode)
        message = "01-open: case is too long for the chip row (60.0 units, max 24"

        code, output = e2e.run(str(SCRIPTS / "preflight.py"), str(build))
        self.assertEqual(code, 1, output)
        self.assertIn(f"FAIL: {message}", output)
        self.assertIn("PREFLIGHT=FAIL", output)
        self.assertNotIn("Traceback", output)

        code, output = e2e.run(str(SCRIPTS / "render.py"), "render", str(build))
        self.assertEqual(code, 1, output)
        self.assertIn(f"  - {message}", output)
        self.assertNotIn("Traceback", output)
        self.assertNotIn("RENDERED", output)

    def assert_clean_fail(self, code: int, output: str) -> str:
        self.assertEqual(code, 1, output)
        self.assertNotIn("Traceback", output)
        fails = [line for line in output.splitlines() if line.startswith("FAIL: ")]
        self.assertEqual(len(fails), 1, output)
        self.assertIn("Permission denied", fails[0])
        return fails[0]

    @unittest.skipIf(getattr(os, "geteuid", lambda: -1)() == 0,
                     "root writes into read-only directories")
    def test_a_directory_render_cannot_write_into_is_a_fail_line_not_a_traceback(self):
        readonly = self.copy("screen_demo-readonly-gate")
        gate = readonly / "quality_gate"
        report = (gate / "report.json").read_bytes()
        ro_attach = readonly / "readonly_attach"
        ro_attach.mkdir()
        gate.chmod(0o555)
        ro_attach.chmod(0o555)
        try:
            code, output = e2e.run(str(SCRIPTS / "render.py"), "gate", "--video",
                                   str(readonly / "screen_demo.mp4"), "--work", str(ro_attach))
            self.assertEqual(output.strip(), self.assert_clean_fail(code, output))

            code, output = e2e.run(str(SCRIPTS / "render.py"), "render", str(readonly))
            self.assert_clean_fail(code, output)
            self.assertEqual((gate / "report.json").read_bytes(), report)
        finally:
            gate.chmod(0o755)
            ro_attach.chmod(0o755)

        fresh = self.copy("screen_demo-readonly-root")
        for folder in ("clips", "review", "quality_gate"):
            shutil.rmtree(fresh / folder)
        for stale in ("screen_demo.mp4", "timeline.json", "cover.png", "delivery.generated.md"):
            (fresh / stale).unlink()
        fresh.chmod(0o555)
        try:
            code, output = e2e.run(str(SCRIPTS / "render.py"), "render", str(fresh))
        finally:
            fresh.chmod(0o755)
        self.assert_clean_fail(code, output)
        self.assertNotIn("RENDERED", output)
        self.assertFalse((fresh / "clips").exists())

    def test_the_cover_is_the_frame_at_two_seconds(self):
        reference = self.root / "cover-at-2s.png"
        e2e.ffmpeg("-nostdin", "-y", "-v", "error", "-ss", "2",
                   "-i", str(self.build / "screen_demo.mp4"), "-frames:v", "1", str(reference))
        self.assertEqual((self.build / "cover.png").read_bytes(), reference.read_bytes())

    def test_a_video_of_two_seconds_or_less_still_gets_its_cover(self):
        build = self.copy("screen_demo-tiny")
        episode = e2e.delivery_episode()
        episode["segments"] = episode["segments"][:1]
        episode["segments"][0].update(start=1.0, end=2.0)
        e2e.seed_narration(build, episode["segments"][0], seconds=1.0)
        e2e.write_episode(build, episode)

        code, output = e2e.run(str(SCRIPTS / "render.py"), "render", str(build))

        self.assertEqual(code, 0, output)
        self.assertRegex(output, r"COMPLETE .*duration=1\.\d+s gate=pass")
        # the copied build still holds the cover of the 5.2s video rendered in setUpClass
        final = build / "screen_demo.mp4"
        near_end = self.root / "cover-near-the-end.png"
        e2e.ffmpeg("-nostdin", "-y", "-v", "error",
                   "-ss", f"{render.video_duration(final) - 0.1:.3f}", "-i", str(final),
                   "-frames:v", "1", str(near_end))
        from PIL import Image
        with Image.open(build / "cover.png") as cover:
            self.assertEqual(cover.size, (render.W, render.H))
            cover.load()
        self.assertEqual((build / "cover.png").read_bytes(), near_end.read_bytes())

    def test_a_cover_ffmpeg_does_not_write_fails_the_render(self):
        build = self.copy("screen_demo-no-cover")
        short = self.root / "short.mp4"
        e2e.ffmpeg("-nostdin", "-y", "-v", "error", "-i", str(build / "screen_demo.mp4"),
                   "-t", "1.4", "-an", "-c:v", "copy", str(short))
        self.assertTrue((build / "cover.png").is_file())

        with mock.patch.object(render, "video_duration", return_value=2.0):
            with self.assertRaisesRegex(render.RenderError, "no cover frame"):
                render.write_cover(build, short)

        self.assertFalse((build / "cover.png").exists())


if __name__ == "__main__":
    unittest.main()
