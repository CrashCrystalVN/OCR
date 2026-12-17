"""Offline sanity checks for the evaluation metrics. Run with python scripts/mode1_replay/check_metrics.py."""

import unittest

import numpy as np

from audit import audit
from belt_check import green_fraction


class Metrics(unittest.TestCase):
    def setUp(self):
        self.row = dict(decision="PASS", shadow_decision="1R", expected="1R", type="belt", cmd_ms="495", shadow_ms="5")

    def test_500_is_not_under_500(self):
        result = audit(self.row, 0.4, 0.1)
        self.assertEqual((result["fixed"], result["harmed"], result["correct_under_500"]), (1, 0, 0))

    def test_lost_correct_route(self):
        result = audit(dict(self.row, expected="PASS"), 0.5, 0.1)
        self.assertEqual((result["fixed"], result["harmed"]), (0, 1))

    def test_unlabeled_exclusion(self):
        for sample in (dict(self.row, type="phone"), dict(self.row, expected="")):
            result = audit(sample, 0.01, 0.1)
            self.assertEqual(result["weak_background"], 1)
            self.assertEqual(sum(result[x] for x in ("fixed", "harmed", "correct", "labeled")), 0)

    def test_disconnected_green_regions(self):
        image = np.zeros((100, 100, 3), np.uint8)
        image[:20, :, 1] = 150
        image[50:60, :, 1] = 150
        self.assertAlmostEqual(green_fraction(image), 0.2)


if __name__ == "__main__":
    unittest.main()
