# -*- coding: utf-8 -*-
"""Tests for standardized reproducible benchmark runner (schema v1.0)."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "benchmarks") not in sys.path:
    sys.path.insert(0, str(ROOT / "benchmarks"))

import runner as bench_runner
import synthetic_gen


class TestBenchmarkRunner(unittest.TestCase):
    def test_synthetic_generator_creates_16_covers_with_sha256(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            manifest = synthetic_gen.generate_synthetic_dataset(out_dir)
            self.assertEqual(len(manifest), 16)
            for item in manifest:
                p = out_dir / item["file"]
                self.assertTrue(p.is_file())
                self.assertEqual(len(item["sha256"]), 64)
            self.assertTrue((out_dir / "manifest.json").is_file())

    def test_metrics_strictly_separate_exact_match_and_ocr_readability(self):
        entries = [
            {
                "id": 1,
                "file": "a.png",
                "expected_bin": "1R",
                "expected_title": "Toán 10",
                "expected_curriculum": "ct2018",
                "expected_isbn": "9786040310118",
                "expected_price_vnd": 19000,
            }
        ]
        # Reads >=4 chars, yet gets title/bin/price WRONG -> readable=1.0, exact_match=0.0
        report = bench_runner.evaluate_predictions(
            entries,
            lambda it: {
                "ocr_text": "Sách gì đó không rõ",
                "title": "Sách khác",
                "bin": "PASS",
                "curriculum": "ct2006",
                "isbn": "9786040310927",
                "price_vnd": 50000,
                "cost_usd": 0.0,
            },
            dataset_id="unit-test",
            dataset_sha256="0" * 64,
        )
        self.assertEqual(report["schema_version"], "1.0")
        self.assertEqual(report["metrics"]["ocr_readability"]["readable_ge4_rate"], 1.0)
        em = report["metrics"]["exact_match"]
        self.assertEqual(em["bin_exact_rate"], 0.0)
        self.assertEqual(em["title_norm_exact_rate"], 0.0)
        self.assertEqual(em["curriculum_exact_rate"], 0.0)
        self.assertEqual(em["isbn_exact_rate"], 0.0)
        self.assertEqual(em["price_exact_rate"], 0.0)
        self.assertEqual(em["all_core_fields_exact_rate"], 0.0)

    def test_offline_synthetic_benchmark_passes(self):
        with tempfile.TemporaryDirectory() as td:
            entries = synthetic_gen.generate_synthetic_dataset(Path(td))
            report = bench_runner.evaluate_predictions(
                entries,
                bench_runner._offline_synthetic_predict,
                dataset_id="synthetic-v1",
                dataset_sha256="a" * 64,
            )
            self.assertEqual(report["n"], 16)
            self.assertEqual(report["metrics"]["error_rate"], 0.0)
            self.assertGreaterEqual(report["metrics"]["exact_match"]["bin_exact_rate"], 0.9)
            self.assertEqual(report["metrics"]["exact_match"]["isbn_exact_rate"], 1.0)
            self.assertEqual(report["metrics"]["exact_match"]["price_exact_rate"], 1.0)


if __name__ == "__main__":
    unittest.main()
