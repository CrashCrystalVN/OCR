"""Book selection when two stations are visible on a single conveyor."""
import unittest
from unittest.mock import patch

import numpy as np

from booksort.ocr import core as core


class StationCropTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.full((640, 800, 3), (0, 170, 0), np.uint8)
        self.frame[50:210, 100:270] = (0, 0, 220)
        self.frame[435:605, 505:675] = (210, 0, 0)

    def test_opposite_entries(self):
        for side, channel in (("top", 2), ("left", 2), ("bottom", 0), ("right", 0)):
            with self.subTest(side=side):
                crop = core.extract_non_green_book_crop(self.frame, side, .5)
                self.assertIsNotNone(crop)
                self.assertGreater(crop[:, :, channel].mean(), 120)
                self.assertEqual(crop[:, :, 2-channel].max(), 0)

    def test_ignore_departing_book(self):
        self.frame[435:605, 505:675] = (0, 170, 0)
        self.assertIsNone(core.extract_non_green_book_crop(self.frame, "bottom", .5))
        self.assertIsNotNone(core.extract_non_green_book_crop(self.frame, "full"))

    def test_respect_custom_fraction(self):
        self.frame[50:210, 100:270] = (0, 170, 0)
        self.frame[435:605, 505:675] = (0, 170, 0)
        self.frame[180:350, 110:270] = (0, 0, 220)
        self.assertIsNone(core.extract_non_green_book_crop(self.frame, "top", .35))
        self.assertIsNotNone(core.extract_non_green_book_crop(self.frame, "top", .55))

    def test_visual_bank_does_not_retry_outside_station(self):
        with patch.object(core, "find_book_roi", side_effect=[None, (50, 40, 200, 180)]) as find:
            self.assertIsNone(core.VisualCoverBank.extract_tight_book_crop(self.frame, "bottom", .5))
            find.assert_called_once_with(self.frame, scan_zone="bottom", zone_frac=.5)
