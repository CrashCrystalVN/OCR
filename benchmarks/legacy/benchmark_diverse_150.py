#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
benchmark_diverse_150.py - Stress-test hệ thống mới nhất trên 150 cuốn sách đa dạng:
  1. 10 ảnh webcam thật của dự án (`scans/`): SGK Toán/Văn/Lý, Văn học nước ngoài, Sách CNTT.
  2. 100 ảnh chụp camera thật nhiều góc độ ngoài đời (`real_books_test_100/`).
  3. 40 ảnh bìa sách xoay đa góc 0°, ±15°, ±30°, 90°, 180°, 270°, phối cảnh (`benchmark_dataset/`).

Đo bằng đúng pipeline sau tối ưu:
  - EasyOCR GPU (`batch_size=8`, `max_sec=1.8`) + luật mới `mode1` & `mode3` (NXB/SGK) trên toàn bộ 150 ảnh.
  - Pre-warm TLS + Hybrid -> Gemini (`gemini-flash-lite-latest` + fallback `gemini-3.5-flash-lite`, ảnh `768px`)
    trên 15 ca đại diện (10 ảnh webcam thật + 5 ca EasyOCR rỗng 0%).
  - Xuất bảng chi tiết `benchmark_diverse_150_results.csv`.
"""

import csv
import glob
import json
import os
import statistics
import time
from collections import Counter

import cv2
import numpy as np

from booksort.ocr import core as core
from booksort.core import debug_logger as dbglog
from booksort.vision import gemini_vision as gv

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT_CSV = os.path.join(BASE_DIR, "benchmark_diverse_150_results.csv")

SCANS_META = {
    "20261122_144024_001.jpg": ("Webcam_ThucTe", "PASS", "Đơn xin phép"),
    "20261122_144324_002.jpg": ("SGK_VN", "1R", "Ngữ văn 10 Tập 1"),
    "20261122_174922_001.jpg": ("VanHoc_NuocNgoai", "PASS", "The Master and Margarita"),
    "20261122_174947_002.jpg": ("VanHoc_NuocNgoai", "PASS", "The Master and Margarita"),
    "20261122_175032_003.jpg": ("VanHoc_NuocNgoai", "PASS", "The Master and Margarita"),
    "20261123_224434_001.jpg": ("Sach_CNTT", "PASS", "Lập trình AI cho người mới bắt đầu"),
    "20261123_224443_002.jpg": ("Sach_CNTT", "PASS", "Lập trình AI cho người mới bắt đầu"),
    "20261123_232526_001.jpg": ("Sach_CNTT", "PASS", "Lập trình AI cho người mới bắt đầu"),
    "20261124_090144_001.jpg": ("SGK_VN", "1R", "Toán 10"),
    "20261124_093503_001.jpg": ("SGK_VN", "1R", "Chuyên đề học tập Toán 10"),
    "20261124_214046_001.jpg": ("SGK_VN", "1R", "Chuyên đề học tập Vật Lí 10"),
}


def collect_150_books():
    items = []
    # 1. Ảnh webcam thật trong scans/ (tối đa 10 ảnh mới nhất, bỏ ảnh ghép compare_loan_*)
    scan_files = sorted(
        [p for p in glob.glob(os.path.join(BASE_DIR, "scans", "*.jpg")) if not os.path.basename(p).startswith("compare_")],
        reverse=True,
    )[:10]
    for p in sorted(scan_files):
        fn = os.path.basename(p)
        cat, exp_bin, exp_title = SCANS_META.get(fn, ("Webcam_ThucTe", "", ""))
        items.append({"path": p, "group": "webcam_scans", "category": cat, "expected_bin": exp_bin, "expected_title": exp_title})

    # 2. 100 ảnh chụp thật nhiều góc độ từ real_books_test_100/
    for p in sorted(glob.glob(os.path.join(BASE_DIR, "real_books_test_100", "*.jpg")))[:100]:
        items.append({"path": p, "group": "real_world_multi_angle", "category": "TieuThuyet_NgoaiVan_ThucTe", "expected_bin": "PASS", "expected_title": ""})

    # 3. 40 ảnh bìa sách xoay đa góc từ benchmark_dataset/
    manifest_p = os.path.join(BASE_DIR, "benchmark_dataset", "manifest.json")
    manifest_map = {}
    if os.path.exists(manifest_p):
        for entry in json.load(open(manifest_p, encoding="utf-8")):
            manifest_map[entry["file"]] = entry
    for p in sorted(glob.glob(os.path.join(BASE_DIR, "benchmark_dataset", "*.jpg")))[:40]:
        fn = os.path.basename(p)
        meta = manifest_map.get(fn, {})
        items.append({
            "path": p,
            "group": "multi_angle_covers",
            "category": f"BiaXoay_{meta.get('condition', 'rot')}",
            "expected_bin": meta.get("expected_bin", "PASS"),
            "expected_title": meta.get("expected_label", ""),
        })
    return items[:150]


def main():
    import easyocr
    import torch

    cfg = gv.load_app_config()
    cr = cfg.get("custom_rules") or {}
    core.MODES["mode3"]["bins"] = {
        "1R": (cr.get("bin1_name", "NXB Giáo Dục"), cr.get("bin1_desc", "")),
        "2R": (cr.get("bin2_name", "NXB Kim Đồng & Trẻ"), cr.get("bin2_desc", "")),
        "PASS": (cr.get("bin3_name", "NXB Khác"), cr.get("bin3_desc", "")),
    }

    items = collect_150_books()
    n = len(items)
    gpu = torch.cuda.is_available()
    print(f"[Benchmark 150] Số lượng ảnh: {n} | GPU={gpu} | CUDA={torch.cuda.get_device_name(0) if gpu else 'CPU'}")

    # Pre-warm TLS song song trong lúc nạp EasyOCR
    gv.prewarm_gemini_connection()
    reader = easyocr.Reader(["vi", "en"], gpu=gpu)
    warm = cv2.imread(items[0]["path"])
    if warm is not None:
        core.ocr_book_crop(reader, warm, mode_key="mode1", max_sec=1.8)

    rows = []
    latencies = []
    angles_used = Counter()
    quality_hints = Counter()
    debug_codes = Counter()

    for idx, it in enumerate(items, 1):
        frame = cv2.imread(it["path"])
        if frame is None:
            continue
        H, W = frame.shape[:2]
        qm = dbglog.image_quality_metrics(frame)
        quality_hints[qm["hint"]] += 1

        t0 = time.time()
        box, used, crop = core.locate_book(frame, roi_mode="auto")
        roi_found = int(box is not None)
        ocr_res = core.ocr_book_crop(reader, crop, mode_key="mode1", full_frame=frame, max_sec=1.8)
        t_ms = int((time.time() - t0) * 1000)

        text = ocr_res["text"]
        conf = round(float(ocr_res["conf"]), 3)
        ang = ocr_res["angle_used"]
        dcode = ocr_res["debug_code"]
        rule_m1 = core.fast_rule_2servo(text, "mode1") if text else None
        rule_m3 = core.fast_rule_2servo(text, "mode3") if text else None
        pred_bin = rule_m1[0] if rule_m1 else "PASS"

        latencies.append(t_ms)
        angles_used[ang] += 1
        debug_codes[dcode] += 1

        rows.append({
            "id": idx,
            "file": os.path.basename(it["path"]),
            "group": it["group"],
            "category": it["category"],
            "expected_bin": it["expected_bin"],
            "expected_title": it["expected_title"][:80],
            "resolution": f"{W}x{H}",
            "quality_hint": qm["hint"],
            "roi_found": roi_found,
            "angle_used": ang,
            "ocr_text": text[:120],
            "ocr_conf": conf,
            "mode1_bin": pred_bin,
            "mode1_rule": rule_m1[1] if rule_m1 else ("Không có chữ" if not text else "Mặc định"),
            "mode3_bin": rule_m3[0] if rule_m3 else "PASS",
            "mode3_rule": rule_m3[1] if rule_m3 else "Chưa khớp NXB",
            "debug_code": dcode,
            "latency_ms": t_ms,
            "gemini_via": "",
            "gemini_title": "",
            "gemini_bin": "",
            "gemini_ms": "",
            "gemini_error": "",
        })

    # ---- ĐỐI CHIẾU HYBRID -> GEMINI (PRE-WARM + 768px + AUTO-FALLBACK) TRÊN 15 CA ----
    key = (cfg.get("gemini_api_key") or "").strip()
    model = cfg.get("gemini_model") or gv.DEFAULT_GEMINI_MODEL
    webcam_rows = [r for r in rows if r["group"] == "webcam_scans"]
    empty_hard = [r for r in rows if r["group"] != "webcam_scans" and not r["ocr_text"]][:5]
    sample_15 = webcam_rows + empty_hard
    if key and sample_15:
        print(f"\n[Hybrid Cloud Rescue] Chạy {model} (768px + pre-warm TLS) trên {len(sample_15)} ca (10 webcam + 5 ca EasyOCR 0%)...")
        for r in sample_15:
            full_p = next(it["path"] for it in items if os.path.basename(it["path"]) == r["file"])
            frame = cv2.imread(full_p)
            gres = gv.classify_image_with_gemini(
                frame, key, mode_key="mode3", custom_rules=cr, model_name=model, timeout=10.0, roi_mode="full"
            )
            r["gemini_via"] = gres.get("via", "")
            r["gemini_ms"] = gres.get("t_api_ms", 0)
            if gres.get("ok"):
                r["gemini_title"] = (gres.get("title") or gres.get("category") or "")[:120]
                r["gemini_bin"] = gres.get("bin", "")
            else:
                r["gemini_error"] = str(gres.get("error") or "")[:80]
            print(
                f"  #{r['id']:>3} [{r['category']:20s}] Local='{r['ocr_text'][:20]:20s}' ({r['ocr_conf']:.0%}, {r['latency_ms']}ms) "
                f"==> Gemini='{r['gemini_title'][:30]:30s}' [{r['gemini_bin']}] ({r['gemini_ms']}ms) {r['gemini_error'][:25]}"
            )
            time.sleep(2.0)

    with open(OUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    total = len(rows)
    non_empty = sum(1 for r in rows if r["ocr_text"])
    high_conf = sum(1 for r in rows if r["ocr_text"] and r["ocr_conf"] >= 0.60)
    mid_conf = sum(1 for r in rows if r["ocr_text"] and 0.40 <= r["ocr_conf"] < 0.60)
    low_conf = sum(1 for r in rows if r["ocr_text"] and r["ocr_conf"] < 0.40)
    empty = total - non_empty

    print(f"\n================ TỔNG KẾT TEST {total} CUỐN SÁCH ĐA DẠNG ================")
    print(f"File chi tiết:            {OUT_CSV}")
    print(f"EasyOCR GPU đọc được chữ: {non_empty}/{total} ({non_empty/total*100:.1f}%)")
    print(f"  - Độ rõ cao (>= 60%):   {high_conf}/{total} ({high_conf/total*100:.1f}%)")
    print(f"  - Trung bình (40-59%):  {mid_conf}/{total} ({mid_conf/total*100:.1f}%)")
    print(f"  - Yếu (< 40%):          {low_conf}/{total} ({low_conf/total*100:.1f}%)")
    print(f"  - Rỗng (không ra chữ):  {empty}/{total} ({empty/total*100:.1f}%)")
    print(f"Độ trễ EasyOCR TB/P50/P95:{int(statistics.mean(latencies))}ms / {int(statistics.median(latencies))}ms / {int(np.percentile(latencies, 95))}ms")
    print(f"Góc xoay tự động chọn:    {dict(angles_used)}")
    print(f"Chất lượng ảnh:           {dict(quality_hints)}")
    print(f"Mã debug:                 {dict(debug_codes)}")

    for g in ("webcam_scans", "real_world_multi_angle", "multi_angle_covers"):
        sub = [r for r in rows if r["group"] == g]
        if sub:
            ne = sum(1 for r in sub if r["ocr_text"])
            hc = sum(1 for r in sub if r["ocr_text"] and r["ocr_conf"] >= 0.60)
            avg_ms = int(statistics.mean(r["latency_ms"] for r in sub))
            print(f"  [{g:23s}] n={len(sub):3d} | Đọc được={ne}/{len(sub)} ({ne/len(sub)*100:.1f}%) | Rõ>=60%={hc}/{len(sub)} ({hc/len(sub)*100:.1f}%) | TB={avg_ms}ms")

    sgk_rows = [r for r in rows if r["category"] == "SGK_VN"]
    if sgk_rows:
        m3_local_ok = sum(1 for r in sgk_rows if r["mode3_bin"] == "1R")
        print(f"  [Luật mode3 NXB cục bộ trên SGK] Khớp ngay không cần Cloud: {m3_local_ok}/{len(sgk_rows)}")

    gem_ok = [r for r in sample_15 if not r["gemini_error"] and r["gemini_title"]]
    if sample_15:
        g_lat = [int(r["gemini_ms"]) for r in gem_ok if str(r["gemini_ms"]).isdigit()]
        print(f"Hybrid -> Gemini (mẫu {len(sample_15)} ca): thành công={len(gem_ok)}/{len(sample_15)} | TB={int(statistics.mean(g_lat)) if g_lat else 0}ms")


if __name__ == "__main__":
    main()
