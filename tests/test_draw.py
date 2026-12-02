import importlib.metadata
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "delivery-video" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import dv_draw  # noqa: E402


def have_dist(name: str) -> bool:
    try:
        importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return False
    return True


class MonospaceStub:
    """One unit of width per character, so tests need no font."""

    def getlength(self, text: str) -> float:
        return float(len(text))


def wrap(text: str, width: int = 10) -> list[str]:
    return dv_draw.wrap_text(text, MonospaceStub(), width)


class WrapTextTests(unittest.TestCase):
    def test_lines_break_at_the_width_and_lose_nothing(self):
        self.assertEqual(wrap("一二三四五六七八九十十一十二"), ["一二三四五六七八九十", "十一十二"])
        self.assertEqual(wrap("短"), ["短"])

    def test_punctuation_never_opens_a_line(self):
        self.assertEqual(wrap("一二三四五六七八九十、十一"), ["一二三四五六七八九十、", "十一"])
        self.assertEqual(wrap("一二三四五六七八九十。"), ["一二三四五六七八九十。"])

    def test_an_opening_bracket_never_ends_a_line(self):
        self.assertEqual(wrap("一二三四五六七八九（十一）"), ["一二三四五六七八九", "（十一）"])

    def test_latin_words_stay_whole(self):
        self.assertEqual(wrap("订单 OrderDetail 页面", 8), ["订单", "OrderDetail", "页面"])

    def test_a_word_wider_than_a_line_overflows_instead_of_vanishing(self):
        self.assertEqual(wrap("OrderDetail 页面", 6), ["OrderDetail", "页面"])


SPOKEN = (255, 255, 255)
UNSAID = (150, 166, 190)


@unittest.skipUnless(have_dist("Pillow"), "Pillow is required")
class SubtitleHighlightTests(unittest.TestCase):
    def render(self, text: str, spoken: int) -> "Image.Image":
        from PIL import Image, ImageDraw
        image = Image.new("RGB", (dv_draw.W, dv_draw.H), (16, 24, 43))
        line = [{"char": char, "start_ms": index * 100, "end_ms": index * 100 + 90}
                for index, char in enumerate(text)]
        dv_draw.subtitle(ImageDraw.Draw(image), dv_draw.load_fonts(), line, "fullbleed", spoken)
        return image

    def column(self, image, color: tuple) -> list[int]:
        """Columns whose middle-of-line pixel is exactly `color` (a glyph core, not an edge)."""
        return [x for x in range(image.width)
                if image.getpixel((x, dv_draw.SUBTITLE_Y)) == color]

    def test_spoken_chars_are_lit_and_the_rest_wait_in_grey(self):
        image = self.render("打开页面点击保存", spoken=4)

        lit, unsaid = self.column(image, SPOKEN), self.column(image, UNSAID)
        self.assertTrue(lit and unsaid)
        self.assertLess(max(lit), min(unsaid))

    def test_nothing_is_lit_before_the_first_char_and_everything_after_the_last(self):
        self.assertEqual(self.column(self.render("打开页面", spoken=0), SPOKEN), [])
        self.assertEqual(self.column(self.render("打开页面", spoken=4), UNSAID), [])


    def test_repro_steps_are_cut_to_the_panel_width(self):
        from PIL import Image, ImageDraw
        image = Image.new("RGB", (dv_draw.W, dv_draw.H), (0, 0, 0))
        draw = ImageDraw.Draw(image)
        panel_fill = (16, 26, 46)
        dv_draw.repro_panel(draw, dv_draw.load_fonts(), ["这一步的说明特别长，需要被截断" * 4])
        right = dv_draw.W - 56
        outside = [image.getpixel((x, y)) for y in range(92, 330) for x in range(right + 1, dv_draw.W)]
        self.assertEqual(set(outside), {(0, 0, 0)})
        margin = [image.getpixel((x, y)) for y in range(144, 186) for x in range(right - 18, right)]
        self.assertEqual(set(margin), {panel_fill})


@unittest.skipUnless(have_dist("Pillow"), "Pillow is required")
class HeaderChipTests(unittest.TestCase):
    WHITE = (255, 255, 255)
    MAJOR = (217, 119, 6)
    EDGE = dv_draw.CHIP_EDGE

    def render(self, severity=("", None), case: str = "", label: str = "入口",
               position: str = "top-left"):
        from PIL import Image, ImageDraw
        image = Image.new("RGB", (dv_draw.W, dv_draw.H), self.WHITE)
        draw = ImageDraw.Draw(image)
        dv_draw.header(draw, dv_draw.load_fonts(), severity, case, label, position)
        return image

    def span(self, image, color: tuple) -> tuple[int, int]:
        """Leftmost and rightmost pixel of `color` on the chip row's centre line."""
        row = [x for x in range(image.width) if image.getpixel((x, 34)) == color]
        return min(row), max(row)

    def padding(self, image, color: tuple, left: int, right: int) -> set:
        """Colours in the strip between two columns: a chip's padding holds its fill only."""
        return {image.getpixel((x, 34)) for x in range(left, right + 1)}

    def test_the_label_sits_on_a_backing_box_over_a_light_page(self):
        image = self.render()
        self.assertEqual(self.span(image, dv_draw.BACKING)[0], self.EDGE)
        self.assertEqual(image.getpixel((self.EDGE - 4, 34)), self.WHITE)
        self.assertEqual(self.padding(image, dv_draw.BACKING, self.EDGE, self.EDGE + 12),
                         {dv_draw.BACKING})

    def test_the_default_row_reads_severity_case_label_from_the_left_edge(self):
        image = self.render(("P2 MAJOR", self.MAJOR), "REPRO", "复现")
        severity, case, label = (self.span(image, color) for color in
                                 (self.MAJOR, dv_draw.CASE_CHIP, dv_draw.BACKING))
        self.assertEqual(severity[0], self.EDGE)
        self.assertLess(severity[1], case[0])
        self.assertLess(case[1], label[0])
        self.assertEqual(self.padding(image, self.MAJOR, self.EDGE, self.EDGE + 12),
                         {self.MAJOR})
        self.assertEqual(image.getpixel((image.width - self.EDGE + 4, 34)), self.WHITE)

    def test_top_right_mirrors_the_row_and_leaves_the_left_header_alone(self):
        image = self.render(("P2 MAJOR", self.MAJOR), "REPRO", "复现", "top-right")
        severity, case, label = (self.span(image, color) for color in
                                 (self.MAJOR, dv_draw.CASE_CHIP, dv_draw.BACKING))
        self.assertEqual(severity[1], image.width - self.EDGE)
        self.assertLess(case[1], severity[0])
        self.assertLess(label[1], case[0])
        self.assertEqual(self.padding(image, self.MAJOR, image.width - self.EDGE - 12,
                                      image.width - self.EDGE), {self.MAJOR})
        self.assertEqual(image.getpixel((self.EDGE + 4, 34)), self.WHITE)
        self.assertEqual(image.getpixel((image.width - self.EDGE + 4, 34)), self.WHITE)

    def test_a_card_keeps_its_chips_in_the_configured_corner(self):
        image = dv_draw.card_frame(dv_draw.load_fonts(), "两个用例全部通过", ("", None), "F-01",
                                   "回读", "top-right")
        self.assertEqual(self.span(image, dv_draw.CASE_CHIP)[1], image.width - self.EDGE)
        self.assertGreater(self.span(image, dv_draw.CASE_CHIP)[0], image.width // 2)


if __name__ == "__main__":
    unittest.main()
