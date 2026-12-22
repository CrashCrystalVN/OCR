# -*- coding: utf-8 -*-
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BENCH_DIR = os.path.join(ROOT, "benchmarks")
if BENCH_DIR not in sys.path:
    sys.path.insert(0, BENCH_DIR)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import evaluate_conveyor_experiment as ev


class TestConveyorExperimentEvaluator(unittest.TestCase):
    def test_confusion_matrix_f1_and_error_split(self):
        # Dữ liệu giả lập trong bộ nhớ chỉ phục vụ unit test toán học
        rows = [
            {"expected_bin": "1R", "pred_bin": "1R", "mechanical_ok": "1", "t_cmd_ms": "210"},
            {"expected_bin": "1R", "pred_bin": "1R", "mechanical_ok": "0", "t_cmd_ms": "230"},  # lỗi cơ khí
            {"expected_bin": "2R", "pred_bin": "2R", "mechanical_ok": "1", "t_cmd_ms": "250"},
            {"expected_bin": "2R", "pred_bin": "PASS", "mechanical_ok": "1", "t_cmd_ms": "600"},  # lỗi AI
            {"expected_bin": "PASS", "pred_bin": "PASS", "mechanical_ok": "1", "t_cmd_ms": "190"},
        ]
        res = ev.evaluate_rows(rows)
        self.assertEqual(res["total"], 5)
        self.assertEqual(res["cm"]["1R"]["1R"], 2)
        self.assertEqual(res["cm"]["2R"]["PASS"], 1)
        self.assertEqual(res["ai_accuracy"], 80.0)
        self.assertEqual(res["ai_error_rate"], 20.0)
        self.assertEqual(res["mech_success_rate"], 80.0)
        self.assertEqual(res["mech_error_rate"], 20.0)
        self.assertEqual(res["e2e_accuracy"], 60.0)

        try:
            import matplotlib  # noqa: F401
            has_matplotlib = True
        except ImportError:
            has_matplotlib = False
        if has_matplotlib:
            with tempfile.TemporaryDirectory() as td:
                out_png = os.path.join(td, "cm.png")
                ev.save_confusion_matrix_png(res["cm"], out_png)
                self.assertTrue(os.path.isfile(out_png))
                self.assertGreater(os.path.getsize(out_png), 5000)

    def test_reject_rows_remain_in_denominator_and_unverified_mechanical(self):
        rows = [{"expected_bin": "1R", "pred_bin": "1R"}] * 90
        rows += [{"expected_bin": "1R", "pred_bin": "REJECT"}] * 10
        res = ev.evaluate_rows(rows)
        self.assertEqual(res["total"], 100)
        self.assertEqual(res["ai_accuracy"], 90.0)
        self.assertEqual(res["classified_accuracy"], 100.0)
        self.assertEqual(res["rejected"], 10)
        self.assertEqual(res["reject_rate"], 10.0)
        self.assertIsNone(res["mech_success_rate"])
        self.assertEqual(res["mech_unverified"], 100)
        # Hỗ trợ cột tiếng Việt từ export_scans_csv
        res_vi = ev.evaluate_rows([{"Ngăn xác nhận": "2R", "Ngăn dự đoán": "2R", "Độ trễ (ms)": "120"}])
        self.assertEqual(res_vi["total"], 1)
        self.assertEqual(res_vi["lat_p95_ms"], 120)

    def test_e2e_denominator_only_mechanically_verified(self):
        rows = [
            {"expected_bin": "1R", "pred_bin": "1R", "mechanical_ok": "1"},
            {"expected_bin": "1R", "pred_bin": "1R", "mechanical_ok": "0"},
            {"expected_bin": "2R", "pred_bin": "2R", "mechanical_ok": ""},
            {"expected_bin": "2R", "pred_bin": "2R"},
        ]
        res = ev.evaluate_rows(rows)
        self.assertEqual(res["total"], 4)
        self.assertEqual(res["mech_verified"], 2)
        self.assertEqual(res["mech_unverified"], 2)
        self.assertEqual(res["e2e_accuracy"], 50.0)
        self.assertEqual(res["e2e_verified"], 2)
        self.assertEqual(ev.format_optional_percent(res["e2e_accuracy"]), "50.0%")

        unverified = ev.evaluate_rows([{"expected_bin": "1R", "pred_bin": "1R"}])
        self.assertIsNone(unverified["e2e_accuracy"])
        self.assertEqual(ev.format_optional_percent(unverified["e2e_accuracy"]), "chưa xác minh")

    def test_realtime_constraint_math(self):
        # 5 lần đo 100 cm mất 10.0 s => v = 10 cm/s => S1 (20 cm) = 2.0 s, S2 (50.5 cm) = 5.05 s
        rt = ev.evaluate_realtime_constraint([10.0, 10.0, 10.0, 10.0, 10.0], distance_cm=100.0, capture_delay_ms=180, lat_p95_ms=700)
        self.assertEqual(rt["v_cm_s"], 10.0)
        self.assertEqual(rt["tmax_s1_s"], 2.0)
        self.assertEqual(rt["tmax_s2_s"], 5.05)
        self.assertTrue(rt["s1_margin_ok"])
        self.assertTrue(rt["s2_margin_ok"])


if __name__ == "__main__":
    unittest.main()
