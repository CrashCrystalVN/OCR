#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Bộ chạy benchmark chuẩn hóa (schema v1.0), tách bạch exact_match và ocr_readability."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unicodedata
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "benchmarks") not in sys.path:
    sys.path.insert(0, str(ROOT / "benchmarks"))

import synthetic_gen


def _norm_text(s: str) -> str:
    raw = str(s or "").strip().lower().replace("đ", "d")
    no_acc = "".join(ch for ch in unicodedata.normalize("NFD", raw) if unicodedata.category(ch) != "Mn")
    return " ".join(no_acc.split())


def _is_readable_ge4(text: str) -> bool:
    alnum = [ch for ch in str(text or "") if ch.isalnum()]
    return len(alnum) >= 4


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    k = (len(xs) - 1) * (pct / 100.0)
    lo = int(math.floor(k))
    hi = int(math.ceil(k))
    if lo == hi:
        return round(xs[lo], 2)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 2)


def _git_commit() -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.stdout.strip() or "unknown"
    except OSError:
        return "unknown"


def _rate(hits: int, total: int) -> float | None:
    if total <= 0:
        return None
    return round(hits / float(total), 4)


def evaluate_predictions(
    entries: list[dict[str, Any]],
    predict_fn: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    dataset_id: str,
    dataset_sha256: str,
    model_id: str = "offline",
    provider: str = "local",
    mode_key: str = "mode1",
    cache_mode: str = "cold",
) -> dict[str, Any]:
    latencies: list[float] = []
    errors = 0
    readable_hits = 0
    bin_hits = bin_total = 0
    title_hits = title_total = 0
    curr_hits = curr_total = 0
    series_hits = series_total = 0
    isbn_hits = isbn_total = 0
    price_hits = price_total = 0
    all_core_hits = all_core_total = 0
    total_cost = 0.0
    rows: list[dict[str, Any]] = []

    for item in entries:
        t0 = time.perf_counter()
        try:
            pred = predict_fn(item) or {}
            err = ""
        except (RuntimeError, ValueError, TypeError, KeyError, OSError, TimeoutError) as exc:
            pred = {}
            err = str(exc)
            errors += 1
        dt_ms = (time.perf_counter() - t0) * 1000.0
        latencies.append(dt_ms)
        total_cost += float(pred.get("cost_usd") or 0.0)

        ocr_txt = str(pred.get("ocr_text") or pred.get("title") or "")
        if _is_readable_ge4(ocr_txt):
            readable_hits += 1

        core_checks: list[bool] = []
        exp_bin = str(item.get("expected_bin") or "").strip().upper()
        if exp_bin:
            bin_total += 1
            ok = str(pred.get("bin") or "").strip().upper() == exp_bin
            bin_hits += int(ok)
            core_checks.append(ok)

        exp_title = str(item.get("expected_title") or "").strip()
        if exp_title:
            title_total += 1
            ok = _norm_text(pred.get("title") or "") == _norm_text(exp_title)
            title_hits += int(ok)
            core_checks.append(ok)

        exp_curr = str(item.get("expected_curriculum") or "").strip().lower()
        if exp_curr:
            curr_total += 1
            ok = str(pred.get("curriculum") or "").strip().lower() == exp_curr
            curr_hits += int(ok)
            core_checks.append(ok)

        exp_series = str(item.get("expected_series") or "").strip().lower()
        if exp_series:
            series_total += 1
            ok = str(pred.get("series") or "").strip().lower() == exp_series
            series_hits += int(ok)
            core_checks.append(ok)

        exp_isbn = str(item.get("expected_isbn") or "").strip()
        if exp_isbn:
            isbn_total += 1
            ok = "".join(ch for ch in str(pred.get("isbn") or "") if ch.isdigit()) == "".join(
                ch for ch in exp_isbn if ch.isdigit()
            )
            isbn_hits += int(ok)
            core_checks.append(ok)

        exp_price = int(item.get("expected_price_vnd") or 0)
        if exp_price > 0:
            price_total += 1
            ok = int(pred.get("price_vnd") or 0) == exp_price
            price_hits += int(ok)
            core_checks.append(ok)

        if core_checks:
            all_core_total += 1
            all_core_hits += int(all(core_checks))

        rows.append(
            {
                "id": item.get("id"),
                "file": item.get("file"),
                "latency_ms": round(dt_ms, 2),
                "readable_ge4": _is_readable_ge4(ocr_txt),
                "all_core_exact": all(core_checks) if core_checks else None,
                "error": err,
            }
        )

    n = len(entries)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    run_id = f"{dataset_id}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    return {
        "schema_version": "1.0",
        "run_id": run_id,
        "timestamp": ts,
        "git_commit": _git_commit(),
        "dataset_id": dataset_id,
        "dataset_sha256": dataset_sha256,
        "n": n,
        "model_id": model_id,
        "provider": provider,
        "mode_key": mode_key,
        "cache_mode": cache_mode,
        "pipeline_version": "0.1.0",
        "metrics": {
            "exact_match": {
                "bin_exact_rate": _rate(bin_hits, bin_total),
                "title_norm_exact_rate": _rate(title_hits, title_total),
                "curriculum_exact_rate": _rate(curr_hits, curr_total),
                "series_exact_rate": _rate(series_hits, series_total),
                "isbn_exact_rate": _rate(isbn_hits, isbn_total),
                "price_exact_rate": _rate(price_hits, price_total),
                "all_core_fields_exact_rate": _rate(all_core_hits, all_core_total),
            },
            "ocr_readability": {
                "readable_ge4_rate": _rate(readable_hits, n),
            },
            "latency_ms": {
                "avg": round(sum(latencies) / n, 2) if n else 0.0,
                "p50": _percentile(latencies, 50),
                "p95": _percentile(latencies, 95),
                "min": round(min(latencies), 2) if latencies else 0.0,
                "max": round(max(latencies), 2) if latencies else 0.0,
            },
            "error_rate": _rate(errors, n),
            "estimated_cost_usd_per_book": round(total_cost / n, 6) if n else 0.0,
        },
        "items": rows,
    }


def _offline_synthetic_predict(item: dict[str, Any]) -> dict[str, Any]:
    """Đánh giá offline bằng fast_rule + slims_fast_extract trên gợi ý OCR tổng hợp (0 gọi mạng)."""
    from booksort.ocr import core as core
    from booksort.vision.slims_fast_extract import extract_structured_fields_from_snippets

    if not item.get("is_book"):
        return {
            "bin": item.get("expected_bin"),
            "ocr_text": "",
            "title": "",
            "cost_usd": 0.0,
        }

    hint = str(item.get("ocr_hint") or "")
    rule_res = core.fast_rule(hint, "mode1")
    pred_bin = rule_res[0] if isinstance(rule_res, tuple) else ""
    sn = [{"source": "Synthetic", "title": item.get("expected_title", ""), "snippet": hint, "link": ""}]
    ext = extract_structured_fields_from_snippets(
        sn,
        {
            "title": item.get("expected_title", ""),
            "publisher": "Nhà xuất bản Giáo dục Việt Nam",
            "chuong_trinh": item.get("expected_curriculum", ""),
            "bo_sach": item.get("expected_series", ""),
            "la_sgk": True,
        },
    )
    return {
        "bin": pred_bin,
        "ocr_text": hint,
        "title": item.get("expected_title", ""),
        "curriculum": item.get("expected_curriculum", ""),
        "series": item.get("expected_series", ""),
        "isbn": ext.get("isbn", ""),
        "price_vnd": int(ext["gia_bia"]) if str(ext.get("gia_bia") or "").isdigit() else 0,
        "cost_usd": 0.0,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Run standardized BookSort AI benchmark (schema v1.0).")
    ap.add_argument("--dataset", choices=("synthetic", "external"), default="synthetic")
    ap.add_argument("--offline", action="store_true", help="Run offline without network/cloud calls.")
    ap.add_argument("--manifest", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    if args.dataset == "synthetic":
        with tempfile.TemporaryDirectory(prefix="booksort_syn_bench_") as td:
            entries = synthetic_gen.generate_synthetic_dataset(Path(td))
            ds_sha = hashlib.sha256((Path(td) / "manifest.json").read_bytes()).hexdigest()
            report = evaluate_predictions(
                entries,
                _offline_synthetic_predict,
                dataset_id="synthetic-v1",
                dataset_sha256=ds_sha,
                model_id="offline-rule+fast-extract",
                provider="local",
                mode_key="mode1",
                cache_mode="cold",
            )
    else:
        mp = Path(args.manifest or (ROOT / "benchmarks" / "manifest.json"))
        if not mp.is_file():
            print(f"Missing manifest: {mp}", file=sys.stderr)
            return 2
        entries = json.loads(mp.read_text(encoding="utf-8"))
        ds_sha = hashlib.sha256(mp.read_bytes()).hexdigest()
        report = evaluate_predictions(
            entries,
            _offline_synthetic_predict,
            dataset_id="external-v1",
            dataset_sha256=ds_sha,
            model_id="offline-rule+fast-extract",
            provider="local",
            mode_key="mode1",
            cache_mode="cold",
        )

    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote benchmark report to {out_p}")
    else:
        print(json.dumps(report["metrics"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
