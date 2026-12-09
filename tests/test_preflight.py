import contextlib
import hashlib
import importlib.metadata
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


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "delivery-video" / "scripts"
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")

sys.dont_write_bytecode = True
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_tts  # noqa: E402
import preflight  # noqa: E402


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def have_dist(name: str) -> bool:
    try:
        importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return False
    return True


@unittest.skipUnless(FFMPEG and FFPROBE and have_dist("edge-tts") and have_dist("Pillow"),
                     "ffmpeg, ffprobe, edge-tts and Pillow are required")
class PreflightBuildTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="dv-preflight-")
        self.root = Path(self._tmp.name)
        self.tts_calls: list = []

    def tearDown(self):
        self._tmp.cleanup()

    def make_build(self, name: str, resolution: str = "1280x720",
                   seconds: float = 2.0, static: bool = False) -> Path:
        build = self.root / name
        build.mkdir()
        shot = build / "stage.mp4"
        source_gen = (f"color=c=steelblue:s={resolution}:r=30:d={seconds}" if static
                      else f"testsrc2=s={resolution}:r=30:d={seconds}")
        subprocess.run(
            [FFMPEG, "-nostdin", "-y", "-v", "error", "-f", "lavfi",
             "-i", source_gen,
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(shot)],
            check=True, stdin=subprocess.DEVNULL,
        )
        (build / "stage.evidence.json").write_text(
            json.dumps({
                "kind": "demo-stage-recording",
                "status": "passed",
                "checks": [{"id": "stage", "passed": True}],
                "capture": {"headless": True, "window_visible": False},
                "scene": {"id": "save-flow"},
                "video": {
                    "sha256": sha256(shot),
                    "fps": 30,
                    "frames": int(seconds * 30),
                    "duration_s": seconds,
                },
            }),
            encoding="utf-8",
        )
        (build / "episode.json").write_text(
            json.dumps(
                {
                    "voice": "zh-CN-YunxiNeural",
                    "rate": "+5%",
                    "segments": [{
                        "id": "s1",
                        "label": "save",
                        "text": "保存成功",
                        "shot": "stage.mp4",
                        "source": "demo-stage",
                        "start": 0.0,
                        "end": round(seconds - 0.1, 2),
                    }],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return build

    def edit_episode(self, build: Path, change) -> None:
        path = build / "episode.json"
        episode = json.loads(path.read_text(encoding="utf-8"))
        change(episode)
        path.write_text(json.dumps(episode, ensure_ascii=False), encoding="utf-8")

    def run_preflight(self, build: Path, error: BaseException = None) -> tuple[int, str]:
        """preflight.py main() in this process, the narration service stubbed."""
        self.tts_calls = fake_tts.fake_edge_tts(self, error=error)
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["preflight.py", str(build)]), \
                contextlib.redirect_stdout(out):
            code = preflight.main()
        return code, out.getvalue()

    def test_demo_stage_evidence_has_no_size_requirement(self):
        code, output = self.run_preflight(self.make_build("screen_demo"))
        self.assertEqual(code, 0, output)
        self.assertIn("PREFLIGHT=PASS", output)
        self.assertNotIn("must be 1920x1080", output)
        self.assertNotIn("evidence size", output)

    def test_rejected_build_name_names_preflight_as_the_rejector(self):
        code, output = self.run_preflight(self.make_build("demo-videos"))
        self.assertEqual(code, 1, output)
        self.assertIn(
            "'demo-videos' is rejected by preflight (render.py itself accepts "
            "any directory name)",
            output,
        )
        self.assertNotIn("accepted by render.py", output)
        self.assertEqual(self.tts_calls, [])
        self.assertIn("use screen_demo or screen_demo-<slug> (ASCII letters, digits, _ and -)",
                      output)

    def test_preflight_synthesizes_the_narration_and_prints_the_timing_plan(self):
        build = self.make_build("screen_demo-plan", resolution="1920x1080")

        code, output = self.run_preflight(build)

        self.assertEqual(code, 0, output)
        self.assertRegex(output, r"PLAN s1: narration 2\.\d+s, footage 1\.90s, speed 0\.\d+x")
        self.assertRegex(output, r"PLAN 1 segment\(s\), 2\.\d+s in total "
                                 r"\(footage 2\.\d+s, cards 0\.00s\)")
        self.assertIn("PREFLIGHT=PASS warnings=0", output)
        self.assertNotIn("speed range not checked", output)
        self.assertEqual([call["text"] for call in self.tts_calls], ["保存成功"])

        code, output = self.run_preflight(build)

        self.assertEqual(code, 0, output)
        self.assertEqual(self.tts_calls, [])

    def test_a_speed_out_of_range_fails_with_the_ranges_that_would_fit(self):
        build = self.make_build("screen_demo-slow")
        self.edit_episode(build, lambda episode: episode["segments"][0].update(end=0.3))

        code, output = self.run_preflight(build)

        self.assertEqual(code, 1, output)
        self.assertRegex(output, r"FAIL: s1: recording speed 0\.1\dx outside 0\.3x\.\.3x")
        self.assertIn("near real time (0.7x-1.5x) it needs about", output)
        self.assertIn("PREFLIGHT=FAIL issues=1", output)

    def test_a_segment_played_away_from_real_time_is_warned_about(self):
        build = self.make_build("screen_demo-fast", resolution="1920x1080", seconds=12)
        self.edit_episode(build, lambda episode: episode["segments"][0].update(end=6.0))

        code, output = self.run_preflight(build)

        self.assertEqual(code, 0, output)
        self.assertRegex(output, r"WARN: s1: playback 2\.\d\dx -- the footage is fast-forwarded")
        self.assertIn("PREFLIGHT=PASS warnings=1", output)

    def test_cards_over_their_allowance_fail_before_any_rendering(self):
        build = self.make_build("screen_demo-slideshow")
        card = {"id": "00-open", "kind": "card", "title": "开场", "duration": 8}
        self.edit_episode(build, lambda episode: episode["segments"].insert(0, card))

        code, output = self.run_preflight(build)

        self.assertEqual(code, 1, output)
        self.assertRegex(output, r"FAIL: C301: static cards take 8\.0s of a 10\.\ds video")
        self.assertIn("PREFLIGHT=FAIL issues=1", output)

    def test_a_narration_service_failure_is_a_clean_fail(self):
        build = self.make_build("screen_demo-tts-down")

        code, output = self.run_preflight(
            build, error=RuntimeError("service down"))

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: narration synthesis failed for s1", output)
        self.assertIn("PREFLIGHT=FAIL issues=1", output)
        self.assertNotIn("Traceback", output)

    def test_an_unwritable_narration_cache_is_a_clean_fail(self):
        build = self.make_build("screen_demo-tts-file")
        (build / "tts").write_bytes(b"not a directory")

        code, output = self.run_preflight(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: cannot write the narration cache", output)
        self.assertIn("PREFLIGHT=FAIL issues=1", output)
        self.assertNotIn("Traceback", output)

    def test_an_edge_tts_that_cannot_be_imported_is_a_clean_fail(self):
        build = self.make_build("screen_demo-tts-import")
        stub = self.root / "broken-edge-tts"
        stub.mkdir()
        (stub / "edge_tts.py").write_text(
            'raise ImportError("simulated: edge-tts cannot be imported")\n', encoding="utf-8")
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(
            [str(stub)] + ([os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else [])))

        for command in (["preflight.py", str(build)], ["render.py", "render", str(build)]):
            with self.subTest(entry=command[0]):
                result = subprocess.run(
                    [sys.executable, "-B", str(SCRIPTS / command[0]), *command[1:]],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    env=env, stdin=subprocess.DEVNULL)
                output = result.stdout + result.stderr

                self.assertEqual(result.returncode, 1, output)
                self.assertIn("FAIL: narration synthesis failed for s1: ImportError: "
                              "simulated: edge-tts cannot be imported", output)
                self.assertIn("reinstall it: pip install --force-reinstall "
                              '"edge-tts>=7.3.1"', output)
                self.assertNotIn("Traceback", output)
                self.assertNotIn("RENDERED", output)
                self.assertFalse((build / "tts").exists())

    def test_a_take_the_render_would_write_over_is_refused_before_narration(self):
        build = self.make_build("screen_demo-take-under-outputs")
        for suffix in (".mp4", ".evidence.json"):
            (build / f"stage{suffix}").rename(build / f"s1{suffix}")
        self.edit_episode(build, lambda episode: episode["segments"][0].update(shot="s1.mp4"))
        os.symlink(".", build / "clips")

        code, output = self.run_preflight(build)

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: refusing to render: these outputs would overwrite a take:", output)
        self.assertEqual(self.tts_calls, [])


class MissingToolTests(unittest.TestCase):
    """No dependency needed: a missing ffmpeg or ffprobe is named with its install
    step and stops the preflight before the episode is read."""

    def test_a_missing_tool_is_named_with_its_install_step_and_stops_the_preflight(self):
        real_which = shutil.which
        with tempfile.TemporaryDirectory(prefix="dv-preflight-tools-") as tmp:
            build = Path(tmp) / "screen_demo"
            build.mkdir()
            (build / "episode.json").write_text("{", encoding="utf-8")
            for tool in ("ffmpeg", "ffprobe"):
                with self.subTest(tool=tool):
                    out = io.StringIO()
                    with mock.patch.object(shutil, "which", side_effect=lambda name, tool=tool:
                                           None if name == tool else real_which(name)), \
                            mock.patch.object(sys, "argv", ["preflight.py", str(build)]), \
                            contextlib.redirect_stdout(out):
                        code = preflight.main()
                    self.assertEqual(code, 1, out.getvalue())
                    self.assertIn(f"FAIL: {tool} is not on PATH; install ffmpeg and make sure "
                                  "both binaries are on PATH", out.getvalue())
                    self.assertNotIn("episode.json", out.getvalue())


if __name__ == "__main__":
    unittest.main()
