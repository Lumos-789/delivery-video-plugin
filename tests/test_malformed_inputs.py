"""Malformed episode bytes: every entry point reports one FAIL line, renders
nothing and leaves no half-written output behind."""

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
from contextlib import redirect_stderr, redirect_stdout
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
import dv_tts  # noqa: E402
import render  # noqa: E402


def have_dist(name: str) -> bool:
    try:
        importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return False
    return True


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_entry(*command: str, env: dict = None) -> tuple[int, str]:
    result = subprocess.run(
        [sys.executable, "-B", str(SCRIPTS / command[0]), *command[1:]],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, stdin=subprocess.DEVNULL)
    return result.returncode, result.stdout + result.stderr


def stub_env(root: Path) -> dict:
    """An edge_tts stand-in that refuses every synthesis, so no entry point in
    these tests can reach the real narration service. A voice outside ASCII is
    echoed back in the error, the way the real service reports bad voices."""
    stub = root / "edge-tts-stub"
    stub.mkdir(exist_ok=True)
    (stub / "edge_tts.py").write_text(
        "class Communicate:\n"
        "    def __init__(self, text, voice, rate='+5%', boundary='WordBoundary'):\n"
        "        if any(ord(char) > 127 for char in voice):\n"
        "            raise ValueError(f\"Invalid voice '{voice}'\")\n"
        "        raise ValueError('refused by the test stub')\n",
        encoding="utf-8")
    return dict(os.environ, PYTHONPATH=os.pathsep.join(
        [str(stub)] + ([os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else [])))


def write_stage_take(build: Path) -> None:
    shot = build / "stage.mp4"
    subprocess.run(
        [FFMPEG, "-nostdin", "-y", "-v", "error", "-f", "lavfi",
         "-i", "color=c=steelblue:s=1280x720:r=30:d=2",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(shot)],
        check=True, stdin=subprocess.DEVNULL,
    )
    (build / "stage.evidence.json").write_text(
        json.dumps({
            "kind": "demo-stage-recording", "status": "passed",
            "checks": [{"id": "stage", "passed": True}],
            "capture": {"headless": True, "window_visible": False},
            "scene": {"id": "save-flow"},
            "video": {"sha256": sha256(shot), "fps": 30, "frames": 60, "duration_s": 2.0},
        }),
        encoding="utf-8",
    )


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg and ffprobe are required")
class MalformedEpisodeTests(unittest.TestCase):
    """episode.json bytes that no legitimate render can produce; the refusal must
    come from the episode check, before any synthesis or encoding."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="dv-malformed-")
        self.root = Path(self._tmp.name)
        self.build = self.root / "screen_demo-bad"
        self.build.mkdir()
        write_stage_take(self.build)

    def tearDown(self):
        self._tmp.cleanup()

    def write_episode(self, change) -> None:
        episode = {"voice": "zh-CN-YunxiNeural", "rate": "+5%",
                   "segments": [{"id": "s1", "label": "save", "text": "保存成功",
                                 "shot": "stage.mp4", "source": "demo-stage",
                                 "start": 0.0, "end": 1.9}]}
        change(episode)
        (self.build / "episode.json").write_text(
            json.dumps(episode, ensure_ascii=True), encoding="utf-8")

    def test_an_episode_that_is_not_valid_utf8_is_a_fail_line_for_every_entry(self):
        (self.build / "episode.json").write_bytes(b'{"voice": "\xff\xfe"}')

        for command in (["preflight.py", str(self.build)],
                        ["render.py", "render", str(self.build)]):
            with self.subTest(entry=command[0]):
                code, output = run_entry(*command)

                self.assertEqual(code, 1, output)
                self.assertIn("episode.json is not valid UTF-8", output)
                self.assertNotIn("Traceback", output)
        self.assertFalse((self.build / "screen_demo.mp4").exists())
        self.assertFalse((self.build / "timeline.json.tmp").exists())

    def test_a_lone_surrogate_label_is_rejected_before_anything_renders(self):
        self.write_episode(lambda episode: episode["segments"][0].__setitem__(
            "label", "save\ud800"))

        code, output = run_entry("render.py", "render", str(self.build),
                                 env=stub_env(self.root))

        self.assertEqual(code, 1, output)
        self.assertIn("episode.json contains a lone surrogate escape (segments[0].label)",
                      output)
        self.assertNotIn("Traceback", output)
        self.assertNotIn("RENDERED", output)
        self.assertFalse((self.build / "screen_demo.mp4").exists())
        self.assertFalse((self.build / "timeline.json.tmp").exists())

    def test_preflight_rejects_a_lone_surrogate_label_instead_of_passing(self):
        self.write_episode(lambda episode: episode["segments"][0].__setitem__(
            "label", "save\ud800"))

        code, output = run_entry("preflight.py", str(self.build),
                                 env=stub_env(self.root))

        self.assertEqual(code, 1, output)
        self.assertIn("FAIL: episode.json contains a lone surrogate escape "
                      "(segments[0].label)", output)
        self.assertIn("PREFLIGHT=FAIL", output)
        self.assertNotIn("PREFLIGHT=PASS", output)
        self.assertNotIn("Traceback", output)

    def test_an_evidence_file_that_is_not_valid_utf8_is_a_fail_line_for_every_entry(self):
        self.write_episode(lambda episode: None)
        (self.build / "stage.evidence.json").write_bytes(
            b'{"kind": "demo-stage-recording", "x": "\xff\xfe"}')

        for command in (["preflight.py", str(self.build)],
                        ["render.py", "render", str(self.build)]):
            with self.subTest(entry=command[0]):
                code, output = run_entry(*command, env=stub_env(self.root))

                self.assertEqual(code, 1, output)
                self.assertIn("stage.evidence.json is not valid UTF-8", output)
                self.assertNotIn("Traceback", output)
        self.assertFalse((self.build / "screen_demo.mp4").exists())

    def test_a_deeply_nested_episode_is_a_fail_line_not_a_traceback(self):
        deep = '{"voice": "v", "segments": ' + '[' * 60000 + ']' * 60000 + '}'
        (self.build / "episode.json").write_text(deep, encoding="utf-8")

        for command in (["preflight.py", str(self.build)],
                        ["render.py", "render", str(self.build)]):
            with self.subTest(entry=command[0]):
                code, output = run_entry(*command, env=stub_env(self.root))

                self.assertEqual(code, 1, output)
                self.assertIn("episode.json is nested too deep", output)
                self.assertNotIn("Traceback", output)
        self.assertFalse((self.build / "screen_demo.mp4").exists())

    def test_a_timeline_that_is_not_valid_utf8_is_a_fail_line_for_the_gate(self):
        (self.build / "timeline.json").write_bytes(b"not \xff utf8")

        code, output = run_entry("render.py", "gate", "--video",
                                 str(self.build / "stage.mp4"),
                                 "--timeline", str(self.build / "timeline.json"),
                                 "--work", str(self.root / "gate-work"))

        self.assertEqual(code, 1, output)
        self.assertIn("timeline.json is not valid UTF-8", output)
        self.assertNotIn("Traceback", output)

    def test_a_self_check_that_is_not_an_object_is_a_fail_line_for_every_entry(self):
        self.write_episode(lambda episode: None)
        path = self.build / "stage.evidence.json"
        evidence = json.loads(path.read_text(encoding="utf-8"))
        evidence["checks"] = ["not-an-object"]
        path.write_text(json.dumps(evidence), encoding="utf-8")
        problem = "s1: demo-stage self-checks failed: checks[0] is not an object"

        for command, line in ((["preflight.py", str(self.build)], f"FAIL: {problem}"),
                              (["render.py", "render", str(self.build)], f"  - {problem}")):
            with self.subTest(entry=command[0]):
                code, output = run_entry(*command, env=stub_env(self.root))

                self.assertEqual(code, 1, output)
                self.assertIn(line, output)
                self.assertNotIn("Traceback", output)
        self.assertFalse((self.build / "screen_demo.mp4").exists())

    @unittest.skipUnless(have_dist("edge-tts") and have_dist("Pillow"),
                         "the clock cache is read only after the dependency checks pass")
    def test_a_damaged_clock_cache_is_a_fail_line_for_preflight_and_render(self):
        """The stub behind `stub_env` refuses every synthesis, so a FAIL that is not
        the cache error would mean the damaged file was not the one being read."""
        self.write_episode(lambda episode: None)
        mp3, clock = dv_tts.cache_files(self.build, "s1", "保存成功", "zh-CN-YunxiNeural", "+5%")
        mp3.parent.mkdir()
        subprocess.run(
            [FFMPEG, "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i",
             "sine=frequency=440:duration=2", "-c:a", "libmp3lame", "-b:a", "64k", str(mp3)],
            check=True, stdin=subprocess.DEVNULL,
        )
        for words, detail in ((["保存成功"], "words[0] is not an object"),
                              ([{"char": "保存成功", "start_ms": "abc", "end_ms": 200}],
                               "words[0] needs start_ms <= end_ms as non-negative milliseconds")):
            with self.subTest(words=words):
                clock.write_text(json.dumps({"text": "保存成功", "words": words}), encoding="utf-8")
                for command in (["preflight.py", str(self.build)],
                                ["render.py", "render", str(self.build)]):
                    code, output = run_entry(*command, env=stub_env(self.root))

                    self.assertEqual(code, 1, output)
                    self.assertIn(f"FAIL: corrupt TTS clock cache {clock.name}: {detail}; "
                                  "delete it to re-synthesize", output)
                    self.assertNotIn("Traceback", output)
                    self.assertNotIn("narration synthesis failed", output)
        self.assertFalse((self.build / "screen_demo.mp4").exists())


@unittest.skipUnless(FFMPEG and FFPROBE and have_dist("edge-tts") and have_dist("Pillow"),
                     "ffmpeg, ffprobe, edge-tts and Pillow are required")
class LoneSurrogateRenderTests(unittest.TestCase):
    """The full render path with an offline stand-in for the narration service."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="dv-bad-render-")
        self.root = Path(self._tmp.name)
        self.build = self.root / "screen_demo-bad"
        self.build.mkdir()
        write_stage_take(self.build)

    def tearDown(self):
        self._tmp.cleanup()

    def write_episode(self, change) -> None:
        episode = {"voice": "zh-CN-YunxiNeural", "rate": "+5%",
                   "segments": [{"id": "s1", "label": "save", "text": "保存成功",
                                 "shot": "stage.mp4", "source": "demo-stage",
                                 "start": 0.0, "end": 1.9}]}
        change(episode)
        (self.build / "episode.json").write_text(
            json.dumps(episode, ensure_ascii=True), encoding="utf-8")

    def test_preflight_and_render_reject_a_lone_surrogate_voice_as_a_fail_line(self):
        self.write_episode(lambda episode: episode.__setitem__("voice", "zh-CN-\ud800"))

        for command in (["preflight.py", str(self.build)],
                        ["render.py", "render", str(self.build)]):
            with self.subTest(entry=command[0]):
                code, output = run_entry(*command, env=stub_env(self.root))

                self.assertEqual(code, 1, output)
                self.assertIn("episode.json contains a lone surrogate escape (voice)",
                              output)
                self.assertNotIn("Traceback", output)
                self.assertNotIn("narration synthesis failed", output)
        self.assertFalse((self.build / "tts").exists())

    def test_a_lone_surrogate_label_no_longer_reaches_the_timeline_write(self):
        """The label used to survive validation and kill the timeline.json write
        after every clip had rendered and the artifact had been replaced."""
        self.write_episode(lambda episode: episode["segments"][0].__setitem__(
            "label", "save\ud800"))
        calls = fake_tts.fake_edge_tts(self)
        out, err = io.StringIO(), io.StringIO()

        with mock.patch.object(sys, "argv", ["render.py", "render", str(self.build)]), \
                redirect_stdout(out), redirect_stderr(err):
            code = render.main()

        output = out.getvalue() + err.getvalue()
        self.assertEqual(code, 1, output)
        self.assertIn("episode.json contains a lone surrogate escape (segments[0].label)",
                      output)
        self.assertEqual(calls, [])
        self.assertNotIn("RENDERED", output)
        self.assertFalse((self.build / "screen_demo.mp4").exists())
        self.assertFalse((self.build / "timeline.json.tmp").exists())


if __name__ == "__main__":
    unittest.main()
