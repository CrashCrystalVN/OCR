import unittest
from audit_trial import summarize


class TrialTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(
            file="a.jpg",
            scenario="original",
            cmd_ms="499.99",
            commands="1",
            decision="1R",
            before_badge="2R",
            badge="10",
            badge_ms="2",
            via="CoverCNN",
            grade="10",
            type="belt",
            expected="1R",
        )

    def test_fixed_and_boundary(self):
        second = dict(self.row, file="b.jpg", cmd_ms="500")
        r = summarize([self.row, second])
        self.assertEqual((r["fixed"], r["correct"], r["correct_under500"]), (2, 2, 1))

    def test_lost_and_excluded(self):
        bad = dict(self.row, grade="11", expected="2R")
        phone = dict(self.row, file="b.jpg", type="phone", expected="")
        r = summarize([bad, phone])
        self.assertEqual((r["lost"], r["labeled"], r["changed_other"]), (1, 1, 1))

    def test_no_read_preserves_original(self):
        r = summarize([dict(self.row, badge="", decision="2R")])
        self.assertEqual((r["checks"], r["correct"], r["lost"]), (1, 0, 0))

    def test_bad_measurements(self):
        for key, value in [
            ("commands", "0"),
            ("commands", "2"),
            ("cmd_ms", "nan"),
            ("cmd_ms", "-1"),
            ("badge_ms", ""),
            ("badge_ms", "700"),
            ("expected", "2R"),
            ("via", "Fast-Rule"),
            ("badge", "8"),
            ("decision", "2R"),
        ]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                summarize([dict(self.row, **{key: value})])

    def test_duplicate(self):
        with self.assertRaises(ValueError):
            summarize([self.row, self.row])


if __name__ == "__main__":
    unittest.main()
