"""Shared fixtures for the offline e2e test modules: synthetic takes, cached
narration, episode factories and one baseline render shared per process."""

import atexit
import hashlib
import importlib.metadata
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "delivery-video" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dv_core  # noqa: E402
import dv_draw  # noqa: E402
import dv_episode  # noqa: E402
import dv_plan  # noqa: E402
import dv_tts  # noqa: E402
import fake_tts  # noqa: E402
import render  # noqa: E402

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
VOICE = "zh-CN-YunxiNeural"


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


def run(*cmd: str) -> tuple[int, str]:
    result = subprocess.run([sys.executable, "-B", *cmd], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    return result.returncode, result.stdout + result.stderr


def ffmpeg(*args: str) -> None:
    result = subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", *args],
                            capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert result.returncode == 0, result.stderr


def make_take(path: Path, seconds: int = 12, pattern: str = "testsrc2",
              size: str = "1920x1080", faststart: bool = False) -> None:
    ffmpeg("-f", "lavfi", "-i", f"{pattern}=s={size}:r=30:d={seconds}",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
           *(["-movflags", "+faststart"] if faststart else []), str(path))


TIME_COLORS = {"red": (255, 0, 0), "green": (0, 255, 0), "blue": (0, 0, 255),
               "yellow": (255, 255, 0), "magenta": (255, 0, 255), "cyan": (0, 255, 255)}


def make_time_coded_take(path: Path) -> None:
    """Six one-second color blocks plus two moving bars (so the gate sees motion): the
    color at the frame center tells which source second is on screen."""
    args = []
    for red, green, blue in TIME_COLORS.values():
        args += ["-f", "lavfi", "-i",
                 f"color=c=0x{red:02X}{green:02X}{blue:02X}:s=1920x1080:r=30:d=1"]
    chain = "".join(f"[{index}:v]" for index in range(len(TIME_COLORS)))
    ffmpeg(*args, "-filter_complex",
           f"{chain}concat=n={len(TIME_COLORS)}:v=1:a=0,"
           "drawbox=x='mod(100+t*280,1400)':y=120:w=500:h=300:color=0x808080:t=fill,"
           "drawbox=x='1300-mod(100+t*280,1400)':y=720:w=500:h=300:color=0x808080:t=fill,"
           "noise=alls=8:allf=t",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
           str(path))


def center_color(build: Path, when: float) -> str:
    """Which color block sits at the center of the frame at `when` seconds."""
    from PIL import Image
    frame = build / f"probe-{when:.3f}.png"
    ffmpeg("-ss", f"{when:.3f}", "-i", str(build / "screen_demo.mp4"),
           "-frames:v", "1", str(frame))
    pixel = Image.open(frame).convert("RGB").getpixel((960, 540))
    frame.unlink()
    return min(TIME_COLORS, key=lambda name: sum((a - b) ** 2
                                                 for a, b in zip(pixel, TIME_COLORS[name])))


def seed_narration(build: Path, segment: dict, seconds: float = 2.0) -> None:
    """Pre-populate the narration cache so rendering needs no network."""
    mp3, clock = dv_tts.cache_files(build, segment["id"], segment["text"],
                                    segment.get("_voice", VOICE), segment.get("_rate", "+5%"))
    mp3.parent.mkdir(exist_ok=True)
    ffmpeg("-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "libmp3lame",
           "-b:a", "64k", str(mp3))
    tokens = [segment["text"][index:index + 2] for index in range(0, len(segment["text"]), 2)]
    words = [{"char": token, "start_ms": 250 + index * 500, "end_ms": 600 + index * 500}
             for index, token in enumerate(tokens)]
    clock.write_text(json.dumps({"text": segment["text"], "voice": segment.get("_voice", VOICE),
                                 "rate": segment.get("_rate", "+5%"), "words": words},
                                ensure_ascii=False), encoding="utf-8")


def write_episode(build: Path, episode: dict) -> None:
    cleaned = json.loads(json.dumps(episode, ensure_ascii=False))
    for segment in cleaned.get("segments", []):
        for key in ("_voice", "_rate"):
            segment.pop(key, None)
    (build / "episode.json").write_text(json.dumps(cleaned, ensure_ascii=False, indent=1),
                                        encoding="utf-8")


SEGMENTS = [
    {"id": "01-open", "label": "打开", "shot": "take.mp4", "start": 0.5, "end": 3.1,
     "text": "打开页面点击保存"},
    {"id": "02-readback", "label": "回读", "shot": "take.mp4", "start": 4.0, "end": 6.6,
     "text": "刷新页面结果仍然生效"},
]


def card_episode() -> dict:
    episode = delivery_episode()
    episode["segments"] = [
        {"id": "00-open", "kind": "card", "label": "交付演示", "title": "订单任务名单 2.0",
         "text": "这次交付覆盖负责人转派和空选校验。"},
        {"id": "01-open", "label": "打开", "shot": "take.mp4", "start": 0.5, "end": 7.5,
         "text": "打开页面点击保存"},
        {"id": "02-readback", "label": "回读", "shot": "take.mp4", "start": 4.0, "end": 11.0,
         "text": "刷新页面结果仍然生效"},
        {"id": "99-close", "kind": "card", "title": "两个用例全部通过，等待验收", "duration": 1.5},
    ]
    return episode


def feedback_episode() -> dict:
    return {
        "intent": "feedback", "voice": VOICE, "rate": "+5%",
        "issue": {"id": "BUG-7", "title": "保存后列表仍显示旧总额", "severity": "major",
                  "environment": "staging", "expected": "保存后立即显示新总额",
                  "actual": "列表仍是旧总额，要整页刷新才更新",
                  "repro": ["打开订单详情", "把金额改为 1200", "保存并返回列表"]},
        "segments": [
            {"id": "01-repro", "phase": "repro", "label": "复现", "shot": "take.mp4",
             "start": 0.5, "end": 7.5, "text": "照着三个步骤操作，保存后回到列表。"},
            {"id": "02-actual", "phase": "actual", "label": "现象", "shot": "take.mp4",
             "start": 4.0, "end": 6.6, "text": "列表这里仍然是旧总额。"},
            {"id": "99-impact", "phase": "impact", "kind": "card", "duration": 1.5,
             "title": "对账金额与实际不一致"},
        ],
    }


def demo_stage_episode() -> dict:
    episode = delivery_episode()
    for segment in episode["segments"]:
        segment["source"] = "demo-stage"
    return episode


def write_demo_stage_evidence(build: Path, take: Path) -> Path:
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=nb_frames:format=duration", "-of", "json", str(take)],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout
    info = json.loads(probe)
    path = take.with_suffix(".evidence.json")
    path.write_text(json.dumps({
        "kind": "demo-stage-recording", "status": "passed",
        "checks": [{"id": "stage", "passed": True}],
        "capture": {"headless": True, "window_visible": False}, "scene": {"id": "save-flow"},
        "video": {"fps": 30, "frames": int(info["streams"][0]["nb_frames"]),
                  "duration_s": float(info["format"]["duration"]),
                  "sha256": sha256(take)},
    }), encoding="utf-8")
    return path


def delivery_episode() -> dict:
    return {"voice": VOICE, "rate": "+5%", "layout": "fullbleed", "segments": [dict(s) for s in SEGMENTS]}


_BASELINE: dict = {}


def baseline() -> dict:
    """The baseline render, run once per process and shared by every test module."""
    if not _BASELINE:
        tmp = tempfile.TemporaryDirectory(prefix="dv-e2e-")
        root = Path(tmp.name)
        build = root / "screen_demo-e2e"
        (build / "tts").mkdir(parents=True)
        make_take(build / "take.mp4")
        episode = delivery_episode()
        for segment in episode["segments"]:
            seed_narration(build, segment)
        write_episode(build, episode)
        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))
        _BASELINE.update(tmp=tmp, root=root, build=build, code=code, output=output,
                         episode=episode)
        atexit.register(tmp.cleanup)
    return _BASELINE


@unittest.skipUnless(FFMPEG and FFPROBE and have_dist("edge-tts") and have_dist("Pillow"),
                     "ffmpeg, ffprobe, edge-tts and Pillow are required")
class OfflineRenderBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shared = baseline()
        cls.root = shared["root"]
        cls.build = shared["build"]
        cls.code = shared["code"]
        cls.output = shared["output"]
        cls.episode = shared["episode"]

    def copy(self, name: str) -> Path:
        target = self.root / name
        shutil.copytree(self.build, target)
        return target

    def complete_review(self, build: Path, keep=None, **overrides) -> Path:
        draft = json.loads((build / "review" / "critic.draft.json").read_text(encoding="utf-8"))
        frames = [frame for frame in draft["reviewed_frames"] if keep is None or keep(frame)]
        review = dict(draft, status="pass", reviewer="second-window reviewer",
                      dimensions={name: 0.9 for name in draft["dimensions"]},
                      reviewed_frames=frames)
        review.update(overrides)
        path = build / "visual-critic.json"
        path.write_text(json.dumps(review, ensure_ascii=False, indent=1), encoding="utf-8")
        return path

    def verify(self, build: Path) -> tuple[int, str]:
        return run(str(SCRIPTS / "verify_delivery.py"), str(build))

    def edit_json(self, path: Path, change, ensure_ascii: bool = False) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        change(data)
        path.write_text(json.dumps(data, ensure_ascii=ensure_ascii, indent=1), encoding="utf-8")

    def report(self, build: Path) -> dict:
        return json.loads((build / "quality_gate" / "report.json").read_text(encoding="utf-8"))

    def timeline(self, build: Path) -> list:
        return json.loads((build / "timeline.json").read_text(encoding="utf-8"))

    def render_cards(self, name: str) -> tuple[Path, int, str]:
        build = self.copy(name)
        episode = card_episode()
        for segment in episode["segments"]:
            if segment.get("text"):
                seed_narration(build, segment, seconds=6 if segment.get("shot") else 2)
        write_episode(build, episode)
        code, output = run(str(SCRIPTS / "render.py"), "render", str(build))
        return build, code, output

    def corner_pixels(self, build: Path) -> list:
        from PIL import Image
        frame = build / "corner-frame.png"
        ffmpeg("-ss", "1", "-i", str(build / "screen_demo.mp4"), "-frames:v", "1", str(frame))
        image = Image.open(frame).convert("RGB")
        frame.unlink()
        return [image.getpixel((62, 34)), image.getpixel((image.width - 62, 34))]

    def nearer(self, pixel: tuple, color: tuple, other: tuple) -> bool:
        """The sample lies near `color` and clearly closer to it than to `other`
        (the renderer darkens the page slightly, so grey is not exact)."""
        return (sum(abs(a - b) for a, b in zip(pixel, color)) < 60
                < sum(abs(a - b) for a, b in zip(pixel, other)))
