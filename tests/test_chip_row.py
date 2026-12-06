import importlib.metadata
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "delivery-video" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import dv_core  # noqa: E402
import dv_draw  # noqa: E402


def have_dist(name: str) -> bool:
    try:
        importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return False
    return True


@unittest.skipUnless(have_dist("Pillow"), "Pillow is required")
class ChipRowLimitTests(unittest.TestCase):
    """Case and label share one width limit, so a full-width pair still fits the frame."""

    WHITE = (255, 255, 255)

    def frame(self, case: str, label: str, position: str):
        from PIL import Image, ImageDraw
        image = Image.new("RGB", (dv_draw.W, dv_draw.H), self.WHITE)
        dv_draw.header(ImageDraw.Draw(image), dv_draw.load_fonts(), ("", None), case, label,
                       position)
        return image

    def span(self, image, color: tuple) -> tuple[int, int]:
        """Leftmost and rightmost pixel of `color` on the chip row's centre line."""
        row = [x for x in range(image.width) if image.getpixel((x, 34)) == color]
        return min(row), max(row)

    def test_a_case_and_a_label_at_their_limit_stay_inside_the_frame(self):
        limit = dv_core.LABEL_MAX
        for position in ("top-left", "top-right"):
            with self.subTest(position=position):
                image = self.frame("标" * limit, "签" * limit, position)
                case = self.span(image, dv_draw.CASE_CHIP)
                label = self.span(image, dv_draw.BACKING)

                self.assertGreaterEqual(min(case + label), dv_draw.CHIP_EDGE)
                self.assertLessEqual(max(case + label), dv_draw.W - dv_draw.CHIP_EDGE)
                self.assertEqual(image.getpixel((dv_draw.W - 4, 34)), self.WHITE)
                self.assertEqual(image.getpixel((4, 34)), self.WHITE)
                if position == "top-left":
                    self.assertLess(case[1], label[0])
                else:
                    self.assertLess(label[1], case[0])


if __name__ == "__main__":
    unittest.main()
