# -*- coding: utf-8 -*-
"""Đo đạc và tổng hợp hiệu năng phân tầng AI (T0 pHash / T1 Local / T2 Cloud)."""

import math

VALID_TIERS = ("T0_PHASH", "T1_LOCAL", "T2_CLOUD", "RULE", "UNKNOWN")


def infer_tier_hit(via: str) -> str:
    """Suy diễn tầng AI xử lý từ chuỗi `via`."""
    v = str(via or "").strip()
    if not v:
        return "UNKNOWN"
    low = v.lower()
    if "phash" in low or "nhớ nhanh" in low:
        return "T0_PHASH"
    if (
        "openrouter" in low
        or "gemini" in low
        or "cloud" in low
        or "hybrid→" in low
        or "hybrid->" in low
    ):
        return "T2_CLOUD"
    if (
        "fast-rule" in low
        or "easyocr" in low
        or "rapidocr" in low
        or "bìa cục bộ" in low
        or "local llm" in low
        or "learnstore" in low
        or "tf-idf" in low
        or "offline cv" in low
        or "ai cục bộ" in low
        or "không có chữ" in low
        or "khong co chu" in low
    ):
        return "T1_LOCAL"
    if (
        "mode 1" in low
        or "mode 3" in low
        or "mode 5" in low
        or "mode 6" in low
        or "quy tắc" in low
        or "mặc định" in low
        or "mac dinh" in low
        or low == "default"
    ):
        return "RULE"
    return "UNKNOWN"


def _to_nonneg_int(val) -> int:
    try:
        return max(0, int(val or 0))
    except (ValueError, TypeError):
        return 0


def build_scan_telemetry(scan: dict) -> dict:
    """Chuẩn hóa thông số telemetry (`tier_hit`, `t0_ms`, `t1_ms`, `t2_ms`) cho một lượt quét."""
    raw_tier = str(scan.get("tier_hit") or "").strip().upper()
    tier = raw_tier if raw_tier in VALID_TIERS else infer_tier_hit(scan.get("via", ""))

    t0_ms = _to_nonneg_int(scan.get("t0_ms"))
    t1_ms = _to_nonneg_int(scan.get("t1_ms"))
    t2_ms = _to_nonneg_int(scan.get("t2_ms"))
    lat_ms = _to_nonneg_int(scan.get("latency_ms", scan.get("t_cmd_ms", scan.get("t_cmd", 0))))

    if t0_ms == 0 and t1_ms == 0 and t2_ms == 0 and lat_ms > 0:
        if tier == "T0_PHASH":
            t0_ms = lat_ms
        elif tier == "T1_LOCAL":
            t1_ms = lat_ms
        elif tier == "T2_CLOUD":
            t2_ms = lat_ms

    return {
        "tier_hit": tier,
        "t0_ms": t0_ms,
        "t1_ms": t1_ms,
        "t2_ms": t2_ms,
    }


def _percentile(sorted_vals: list, pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    idx = max(0, min(len(sorted_vals) - 1, math.ceil((pct / 100.0) * len(sorted_vals)) - 1))
    return float(sorted_vals[idx])


def summarize_telemetry(rows: list) -> dict:
    """Tổng hợp số liệu benchmark từ danh sách bản ghi `scans`."""
    tier_counts = dict.fromkeys(VALID_TIERS, 0)
    latencies_all = []
    latencies_by_tier = {t: [] for t in VALID_TIERS}

    for r in rows or []:
        row = dict(r) if not isinstance(r, dict) else r
        tel = build_scan_telemetry(row)
        tier = tel["tier_hit"]
        tier_counts[tier] = tier_counts.get(tier, 0) + 1

        lat = _to_nonneg_int(row.get("latency_ms", 0))
        if lat <= 0:
            lat = tel["t0_ms"] + tel["t1_ms"] + tel["t2_ms"]
        if lat > 0:
            latencies_all.append(lat)
            latencies_by_tier.setdefault(tier, []).append(lat)

    total = len(rows or [])
    tier_rates_pct = {
        t: round((cnt * 100.0 / total), 1) if total > 0 else 0.0
        for t, cnt in tier_counts.items()
    }

    sorted_all = sorted(latencies_all)
    avg_ms = round(sum(sorted_all) / len(sorted_all), 1) if sorted_all else 0.0
    p50_ms = round(_percentile(sorted_all, 50.0), 1)
    p95_ms = round(_percentile(sorted_all, 95.0), 1)

    by_tier = {}
    for t in VALID_TIERS:
        vals = sorted(latencies_by_tier.get(t, []))
        cnt = tier_counts.get(t, 0)
        if cnt > 0 or vals:
            by_tier[t] = {
                "count": cnt,
                "avg_ms": round(sum(vals) / len(vals), 1) if vals else 0.0,
                "p95_ms": round(_percentile(vals, 95.0), 1) if vals else 0.0,
            }

    est_bpm = round(60000.0 / avg_ms, 1) if avg_ms > 0 else 0.0
    return {
        "total_scans": total,
        "tier_counts": tier_counts,
        "tier_rates_pct": tier_rates_pct,
        "avg_latency_ms": avg_ms,
        "p50_latency_ms": p50_ms,
        "p95_latency_ms": p95_ms,
        "by_tier": by_tier,
        "estimated_books_per_min": est_bpm,
    }
