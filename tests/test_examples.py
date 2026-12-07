from __future__ import annotations

import contextlib
import importlib.metadata
import io
import json
import re
import shutil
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
import dv_core  # noqa: E402
import fake_tts  # noqa: E402
import preflight  # noqa: E402
import e2e_common as e2e  # noqa: E402

FFMPEG, FFPROBE = e2e.FFMPEG, e2e.FFPROBE
SKILL = ROOT / "skills" / "delivery-video" / "SKILL.md"
# Narration lengths the shipped recipes must survive: speech a fifth faster and a
# third slower than nominal both stay inside the 0.7x-1.5x band and the card allowance.
TEMPO = {"brisk": 0.8, "nominal": 1.0, "slow": 1.3}
# Measured English lines come out about a quarter longer than Latin characters suggest.
LATIN_SPEECH_UNITS_PER_SECOND = 3.4


def have_dist(name: str) -> bool:
    try:
        importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return False
    return True


def recipes() -> dict[str, dict]:
    found = {}
    for path in sorted((ROOT / "examples").glob("*.json")):
        found[f"examples/{path.name}"] = json.loads(path.read_text(encoding="utf-8"))
    blocks = re.findall(r"```json\n(.*?)\n```", SKILL.read_text(encoding="utf-8"), re.S)
    for index, block in enumerate(blocks, 1):
        data = json.loads(block)
        if isinstance(data, dict) and isinstance(data.get("segments"), list):
            found[f"SKILL.md json block {index}"] = data
    return found


def speech_seconds(text: str) -> float:
    """Nominal narration length from the plugin's own speech-rate constant."""
    wide = sum(1 for char in text if char.isalnum() and ord(char) > 0x2E7F)
    latin = sum(1 for char in text if char.isalnum() and char.isascii())
    if latin > wide:
        return latin * dv_core.LATIN_WEIGHT / LATIN_SPEECH_UNITS_PER_SECOND
    return (wide + latin * dv_core.LATIN_WEIGHT) / dv_core.SPEECH_UNITS_PER_SECOND


@unittest.skipUnless(FFMPEG and FFPROBE and have_dist("edge-tts"), "ffmpeg, ffprobe and edge-tts are required")
class ExampleRecipeTests(unittest.TestCase):
    """The shipped recipes pass preflight as written, without touching the TTS service."""

    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.recipes = recipes()
        cls._takes = tempfile.TemporaryDirectory(prefix="dv-example-takes-")
        cls.takes = Path(cls._takes.name)

    @classmethod
    def tearDownClass(cls):
        cls._takes.cleanup()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="dv-example-")
        self.root = Path(self._tmp.name)
        fake_tts.fake_edge_tts(self, error=RuntimeError("the narration cache was missed"))

    def tearDown(self):
        self._tmp.cleanup()

    def take(self, name: str, seconds: int) -> Path:
        path = self.takes / f"{Path(name).stem}-{seconds}.mp4"
        if not path.is_file():
            e2e.ffmpeg("-f", "lavfi", "-i", f"color=c=steelblue:s=1920x1080:r=30:d={seconds}",
                       "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path))
        return path

    def build_for(self, recipe: dict, name: str, tempo: float) -> Path:
        build = self.root / name
        (build / "tts").mkdir(parents=True)
        shots = {segment["shot"] for segment in recipe["segments"] if segment.get("shot")}
        for shot in sorted(shots):
            longest = max(float(segment["end"]) for segment in recipe["segments"]
                          if segment.get("shot") == shot)
            shutil.copy(self.take(shot, int(longest) + 2), build / shot)
        for segment in recipe["segments"]:
            if segment.get("text"):
                seeded = dict(segment, _voice=recipe["voice"], _rate=recipe.get("rate", "+5%"))
                e2e.seed_narration(build, seeded, seconds=speech_seconds(segment["text"]) * tempo)
        (build / "episode.json").write_text(json.dumps(recipe, ensure_ascii=False, indent=1),
                                            encoding="utf-8")
        return build

    def preflight(self, build: Path) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["preflight.py", str(build)]), \
                contextlib.redirect_stdout(out):
            code = preflight.main()
        return code, out.getvalue()

    def test_both_example_files_and_both_skill_recipes_are_covered(self):
        self.assertIn("examples/episode.example.json", self.recipes)
        self.assertIn("examples/feedback-episode.example.json", self.recipes)
        self.assertGreaterEqual(sum(name.startswith("SKILL.md") for name in self.recipes), 2)

    def test_every_recipe_clears_preflight_at_three_speech_tempos(self):
        for number, (name, recipe) in enumerate(self.recipes.items()):
            for tempo_name, tempo in TEMPO.items():
                with self.subTest(recipe=name, tempo=tempo_name):
                    build = self.build_for(recipe, f"screen_demo-r{number}-{tempo_name}", tempo)

                    code, output = self.preflight(build)

                    self.assertEqual(code, 0, output)
                    self.assertIn("PREFLIGHT=PASS warnings=0", output)
                    self.assertNotIn("WARN:", output)
                    self.assertNotIn("FAIL:", output)


if __name__ == "__main__":
    unittest.main()
