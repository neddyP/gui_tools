"""Screenshot pixels, desktop positions and real pixels must convert into each other without drift."""

import io
import math
import random
import unittest

from PIL import Image, ImageDraw

from gui_tools import screen
from gui_tools.errors import ToolError

LAPTOP = screen.Monitor(0, "eDP-1", 0, 0, 1920, 1080, 1920, 1080, True)
ULTRAWIDE = screen.Monitor(0, "DP-1", 0, 0, 3440, 1440, 3440, 1440, True)
LAPTOP_150 = screen.Monitor(0, "eDP-1", 0, 0, 1280, 720, 1920, 1080, True)
SECOND = screen.Monitor(1, "HDMI-1", 1920, 200, 3440, 1440, 3440, 1440)


class Sizes(unittest.TestCase):
    def test_a_1080p_screen_is_sent_untouched(self):
        self.assertEqual(LAPTOP.shot, (1920, 1080))

    def test_an_ultrawide_is_shrunk_just_enough(self):
        w, h = ULTRAWIDE.shot
        self.assertLessEqual(max(w, h), 2576)
        self.assertLessEqual(math.ceil(w / 28) * math.ceil(h / 28), 2700)
        self.assertGreater(w, 2200, "shrunk more than needed: small text would become unreadable")
        self.assertAlmostEqual(w / h, 3440 / 1440, delta=0.01)

    def test_a_portrait_screen_works_too(self):
        w, h = screen.fit(1440, 3440)
        self.assertGreater(h, w)
        self.assertLessEqual(math.ceil(w / 28) * math.ceil(h / 28), 2700)


class Conversions(unittest.TestCase):
    def test_unscaled_is_one_to_one(self):
        self.assertEqual(LAPTOP.to_stream(500, 400), (500, 400))
        self.assertEqual(LAPTOP.from_logical(500, 400), (500, 400))

    def test_display_scaling(self):
        # At 150% the desktop thinks it is 1280x720. Measured: frame pixel 900,500 lands on desktop point 600,333.
        self.assertEqual(LAPTOP_150.to_stream(900, 500), (900, 500))
        self.assertEqual(LAPTOP_150.from_logical(600, 333), (900, 500))
        x, y = LAPTOP_150.to_logical(900, 500)
        self.assertAlmostEqual(x, 600, delta=1)
        self.assertAlmostEqual(y, 333, delta=1)

    def test_shrunk_screenshot_points_at_the_middle_of_the_real_pixels(self):
        w, h = ULTRAWIDE.shot
        x, y = ULTRAWIDE.to_stream(0, 0)
        self.assertLess(x, 1)
        x, y = ULTRAWIDE.to_stream(w - 1, h - 1)
        self.assertGreater(x, 3438)
        self.assertLess(x, 3440)
        self.assertGreater(y, 1438)
        self.assertLess(y, 1440)

    def test_second_monitor_starts_at_its_own_corner(self):
        self.assertEqual(SECOND.from_logical(1920, 200), (0, 0))
        self.assertTrue(SECOND.contains(1920, 200))
        self.assertFalse(SECOND.contains(1919, 200))
        self.assertFalse(SECOND.contains(1920, 199))

    def test_round_trip_never_drifts_more_than_a_pixel(self):
        for mon in (LAPTOP, ULTRAWIDE, LAPTOP_150, SECOND):
            w, h = mon.shot
            for x, y in ((0, 0), (w // 3, h // 2), (w - 1, h - 1), (17, h - 5)):
                back = mon.from_logical(*mon.to_logical(x, y))
                with self.subTest(mon=mon.connector, at=(x, y)):
                    self.assertLessEqual(max(abs(back[0] - x), abs(back[1] - y)), 1)

    def test_points_outside_are_refused_with_the_valid_range(self):
        with self.assertRaises(ToolError) as caught:
            LAPTOP.check(1920, 5)
        self.assertIn("1919", str(caught.exception))
        LAPTOP.check(1919, 1079)


class Pictures(unittest.TestCase):
    def frame(self, mon, dots=()):
        img = Image.new("RGB", (mon.px_w, mon.px_h), "#204060")
        draw = ImageDraw.Draw(img)
        for x, y in dots:
            draw.rectangle((x - 3, y - 3, x + 3, y + 3), fill="#ff0000")
        return img

    def red(self, img):
        """Centre of everything pure red."""
        mask = img.convert("RGB").split()
        box = Image.merge("RGB", mask).point(lambda v: v).getbbox()
        points = [(x, y) for y in range(box[3]) for x in range(0, box[2]) if img.getpixel((x, y)) == (255, 0, 0)]
        return sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points)

    def test_screenshot_has_the_promised_size(self):
        self.assertEqual(screen.shot(self.frame(ULTRAWIDE), ULTRAWIDE).size, ULTRAWIDE.shot)

    def test_zoom_keeps_positions_readable_from_its_rulers(self):
        # The dot sits at screenshot position 700,310. The ruler must put it there too.
        view = screen.zoom(self.frame(LAPTOP, [(700, 310)]), LAPTOP, [600, 250, 800, 350])
        x, y = self.red(view.image)
        self.assertAlmostEqual(600 + (x - view.left) / view.scale, 700, delta=1)
        self.assertAlmostEqual(250 + (y - view.top) / view.scale, 310, delta=1)
        self.assertGreaterEqual(view.scale, 3)

    def test_zoom_on_a_shrunk_screen_shows_the_real_pixels(self):
        w, h = ULTRAWIDE.shot
        view = screen.zoom(self.frame(ULTRAWIDE, [(1720, 720)]), ULTRAWIDE, [w // 2 - 100, h // 2 - 50, w // 2 + 100, h // 2 + 50])
        x, y = self.red(view.image)
        self.assertAlmostEqual(w // 2 - 100 + (x - view.left) / view.scale, w / 2, delta=1.5)
        self.assertAlmostEqual(h // 2 - 50 + (y - view.top) / view.scale, h / 2, delta=1.5)

    def test_zoom_region_is_tidied(self):
        frame = self.frame(LAPTOP)
        flipped = screen.zoom(frame, LAPTOP, [800, 350, 600, 250])
        self.assertEqual(flipped.region, (600, 250, 800, 350))
        self.assertEqual(screen.zoom(frame, LAPTOP, [1800, 1000, 2500, 1300]).region, (1800, 1000, 1920, 1080))
        with self.assertRaises(ToolError):
            screen.zoom(frame, LAPTOP, [2000, 1200, 2500, 1300])

    def test_zoom_never_exceeds_the_picture_budget(self):
        for region in ([0, 0, 1920, 1080], [0, 0, 1920, 40], [5, 5, 9, 9], [100, 0, 130, 1080]):
            img = screen.zoom(self.frame(LAPTOP), LAPTOP, region).image
            with self.subTest(region):
                self.assertLessEqual(math.ceil(img.width / 28) * math.ceil(img.height / 28), 2700)
                self.assertLessEqual(max(img.size), 2576)

    def test_simple_pictures_stay_lossless_and_huge_ones_shrink(self):
        data, mime = screen.encode(self.frame(LAPTOP))
        self.assertEqual(mime, "image/png")
        self.assertEqual(Image.open(io.BytesIO(data)).size, (1920, 1080))
        noise = Image.frombytes("RGB", (1920, 1080), random.Random(1).randbytes(1920 * 1080 * 3))
        data, mime = screen.encode(noise)
        self.assertEqual(mime, "image/jpeg")
        self.assertLess(len(data), 4_000_000)

    def test_pointer_is_drawn_with_its_tip_on_the_spot(self):
        img = screen.draw_pointer(Image.new("RGB", (200, 200), "#808080"), 50, 60)
        self.assertNotEqual(img.getpixel((51, 63)), (128, 128, 128))
        self.assertEqual(img.getpixel((48, 60)), (128, 128, 128))
        self.assertEqual(img.getpixel((50, 58)), (128, 128, 128))


class Changes(unittest.TestCase):
    def test_small_change_is_found_where_it_is(self):
        before = Image.new("RGB", (1920, 1080), "#204060")
        after = before.copy()
        ImageDraw.Draw(after).rectangle((400, 300, 411, 311), fill="#ffffff")
        x0, y0, x1, y1 = screen.changed(before, after, LAPTOP)
        self.assertTrue(392 <= x0 <= 400 and 292 <= y0 <= 300 and 411 <= x1 <= 420 and 311 <= y1 <= 320, (x0, y0, x1, y1))

    def test_identical_frames_and_invisible_noise_are_no_change(self):
        before = Image.new("RGB", (1920, 1080), "#204060")
        self.assertIsNone(screen.changed(before, before.copy(), LAPTOP))
        self.assertIsNone(screen.changed(before, Image.new("RGB", (1920, 1080), "#214161"), LAPTOP))


if __name__ == "__main__":
    unittest.main()
