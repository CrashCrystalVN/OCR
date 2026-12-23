#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
evaluate_conveyor_experiment.py - Công cụ xử lý số liệu thực nghiệm băng tải thật (Mục 5 Báo cáo KHKT).

Tính tự động từ dữ liệu đo thực tế (KHÔNG tự sinh số liệu):
  - Ma trận nhầm lẫn 3x3 (1R / 2R / PASS)
  - Accuracy, Precision, Recall, F1-score (từng ngăn và Macro-average)
  - Tách biệt tỷ lệ lỗi do AI vs lỗi do cơ khí/cảm biến, và tỷ lệ thành công đầu-cuối (End-to-End)
  - Kiểm tra ràng buộc thời gian thực t_AI + t_delay < d / v từ số lần bấm giờ đo vận tốc băng tải
  - Xuất hình Ma trận nhầm lẫn 300 DPI (diagrams/confusion_matrix_thuc_nghiem.png) và bảng Markdown

Cách chạy sau khi nhóm tự đo thực tế:
  python evaluate_conveyor_experiment.py --csv real_conveyor_template.csv --speed-trials 11.8 12.1 11.9 12.0 12.2
"""

import argparse
import csv
import os
import statistics

import logging

_LOG = logging.getLogger(__name__)
import numpy as np

CLASSES = ("1R", "2R", "PASS")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _pick(r: dict, *names):
    for n in names:
        if n in r and r.get(n) not in (None, ""):
            return r.get(n)
    return ""


def evaluate_rows(rows: list) -> dict:
    """Tính ma trận nhầm lẫn, accuracy toàn bộ/từng lớp, tỷ lệ từ chối và cơ khí (chưa xác minh nếu thiếu quan sát)."""
    cm = {t: {p: 0 for p in CLASSES} for t in CLASSES}
    total = 0
    invalid = 0
    classified = 0
    rejected = 0
    ai_ok = 0
    mech_known = 0
    mech_ok = 0
    e2e_ok = 0
    expected_count = {c: 0 for c in CLASSES}
    latencies = []
    reject_labels = ("REJECT", "STOP", "EMPTY", "REJECT_REV", "CANCEL", "NONE")

    for r in rows:
        exp = str(_pick(r, "expected_bin", "expected", "label", "Ngăn xác nhận", "Ngan xac nhan") or "").strip().upper()
        pred = str(_pick(r, "pred_bin", "bin", "predicted_bin", "prediction", "Ngăn dự đoán", "Ngan du doan") or "").strip().upper()
        if exp not in CLASSES:
            invalid += 1
            continue
        total += 1
        expected_count[exp] += 1
        if pred in CLASSES:
            classified += 1
            cm[exp][pred] += 1
        elif pred in reject_labels or not pred:
            rejected += 1
        is_ai_ok = (exp == pred)
        m_raw = _pick(r, "mechanical_ok", "mech_ok", "mechanical", "Cơ khí", "Co khi")
        is_mech_known = str(m_raw).strip() != ""
        is_mech_ok = str(m_raw).strip().lower() in ("1", "true", "yes", "ok", "co", "có")
        ai_ok += int(is_ai_ok)
        if is_mech_known:
            mech_known += 1
            mech_ok += int(is_mech_ok)
            e2e_ok += int(is_ai_ok and is_mech_ok)
        try:
            ms = int(float(_pick(r, "t_cmd_ms", "t_ocr_ms", "latency_ms", "Độ trễ (ms)", "Do tre (ms)") or 0))
            if ms > 0:
                latencies.append(ms)
        except (ValueError, TypeError, OverflowError):
            _LOG.debug("Bỏ qua lỗi đọc thời gian (%s:61)", __name__, exc_info=True)

    per_class = {}
    precs, recs, f1s = [], [], []
    for c in CLASSES:
        tp = cm[c][c]
        fp = sum(cm[t][c] for t in CLASSES if t != c)
        support = expected_count[c]
        # Mọi lượt có nhãn c nhưng bị dự đoán sang ngăn khác hoặc bị từ chối đều là FN
        fn = max(0, support - tp)
        prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        rec = tp / support if support > 0 else 0.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        per_class[c] = {
            "tp": tp, "fp": fp, "fn": fn,
            "precision": round(prec * 100, 1),
            "recall": round(rec * 100, 1),
            "f1": round(f1 * 100, 1),
            "support": support,
        }
        if support > 0:
            precs.append(prec)
            recs.append(rec)
            f1s.append(f1)

    return {
        "total": total,
        "invalid_rows": invalid,
        "classified": classified,
        "rejected": rejected,
        "reject_rate": round(rejected / total * 100, 1) if total else 0.0,
        "cm": cm,
        "ai_accuracy": round(ai_ok / total * 100, 1) if total else 0.0,
        "classified_accuracy": round(ai_ok / classified * 100, 1) if classified else 0.0,
        "ai_error_rate": round((total - ai_ok) / total * 100, 1) if total else 0.0,
        "mech_verified": mech_known,
        "mech_unverified": total - mech_known,
        "mech_success_rate": round(mech_ok / mech_known * 100, 1) if mech_known else None,
        "mech_error_rate": round((mech_known - mech_ok) / mech_known * 100, 1) if mech_known else None,
        "e2e_accuracy": round(e2e_ok / mech_known * 100, 1) if mech_known > 0 else None,
        "e2e_verified": mech_known,
        "macro_precision": round(statistics.mean(precs) * 100, 1) if precs else 0.0,
        "macro_recall": round(statistics.mean(recs) * 100, 1) if recs else 0.0,
        "macro_f1": round(statistics.mean(f1s) * 100, 1) if f1s else 0.0,
        "per_class": per_class,
        "lat_avg_ms": int(statistics.mean(latencies)) if latencies else 0,
        "lat_p50_ms": int(statistics.median(latencies)) if latencies else 0,
        "lat_p95_ms": int(np.percentile(latencies, 95)) if latencies else 0,
    }


def format_optional_percent(value) -> str:
    return "chưa xác minh" if value is None else f"{value}%"


def evaluate_realtime_constraint(
    speed_trials_s: list,
    distance_cm: float = 100.0,
    d_s1_cm: float = 20.0,
    d_s2_cm: float = 50.5,
    capture_delay_ms: int = 0,
    settle_delay_ms: int = 0,
    lat_p95_ms: int = 0,
) -> dict:
    """Tính vận tốc băng tải thực đo từ các lần bấm giờ và kiểm tra điều kiện t_total < d / v."""
    valid = [float(t) for t in speed_trials_s if float(t) > 0]
    if not valid or distance_cm <= 0:
        return {}
    t_mean = statistics.mean(valid)
    t_std = statistics.stdev(valid) if len(valid) >= 2 else 0.0
    v_cm_s = distance_cm / t_mean
    tmax_s1 = d_s1_cm / v_cm_s
    tmax_s2 = d_s2_cm / v_cm_s
    t_sys_s = (capture_delay_ms + settle_delay_ms + lat_p95_ms) / 1000.0
    return {
        "trials": len(valid),
        "distance_cm": distance_cm,
        "t_mean_s": round(t_mean, 2),
        "t_std_s": round(t_std, 2),
        "v_cm_s": round(v_cm_s, 2),
        "tmax_s1_s": round(tmax_s1, 2),
        "tmax_s2_s": round(tmax_s2, 2),
        "t_sys_p95_s": round(t_sys_s, 2),
        "s1_margin_ok": t_sys_s < tmax_s1,
        "s2_margin_ok": t_sys_s < tmax_s2,
    }


def save_confusion_matrix_png(cm: dict, out_path: str):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as exc:
        raise RuntimeError("Cần cài matplotlib để xuất ảnh ma trận nhầm lẫn (pip install matplotlib)") from exc
    mat = np.array([[cm[t][p] for p in CLASSES] for t in CLASSES], dtype=int)
    fig, ax = plt.subplots(figsize=(5.6, 4.8), dpi=300)
    im = ax.imshow(mat, cmap="Blues")
    ax.set_xticks(range(len(CLASSES)))
    ax.set_yticks(range(len(CLASSES)))
    ax.set_xticklabels(CLASSES, fontsize=10, fontweight="bold")
    ax.set_yticklabels(CLASSES, fontsize=10, fontweight="bold")
    ax.set_xlabel("Ngăn hệ thống dự đoán", fontsize=10, fontweight="bold", labelpad=8)
    ax.set_ylabel("Ngăn nhãn chuẩn (Thực tế)", fontsize=10, fontweight="bold", labelpad=8)
    ax.set_title("Ma trận nhầm lẫn phân loại 3 ngăn (1R / 2R / PASS)", fontsize=11, fontweight="bold", pad=12)

    vmax = max(1, int(mat.max()))
    for i in range(len(CLASSES)):
        for j in range(len(CLASSES)):
            val = mat[i, j]
            col = "white" if val > vmax * 0.55 else "#0F172A"
            ax.text(j, i, str(val), ha="center", va="center", fontsize=13, fontweight="bold", color=col)

    fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    fig.text(0.5, 0.01, "Đồ thị do nhóm học sinh tự tạo bằng phần mềm Python (Matplotlib) từ dữ liệu thực nghiệm.",
             ha="center", fontsize=7.8, style="italic", color="#475569")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    plt.tight_layout(rect=[0, 0.04, 1, 1])
    plt.savefig(out_path, dpi=300, facecolor="white")
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser(description="Chấm thực nghiệm băng tải thật (Confusion Matrix + F1 + Ràng buộc thời gian)")
    ap.add_argument("--csv", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "real_conveyor_template.csv"), help="File CSV kết quả chạy thật đã điền cột expected_bin")
    ap.add_argument("--speed-trials", nargs="*", type=float, default=[], help="Các lần bấm giờ (giây) cho đoạn băng distance-cm")
    ap.add_argument("--distance-cm", type=float, default=100.0, help="Đoạn đường đo vận tốc (cm, mặc định 100)")
    ap.add_argument("--capture-delay-ms", type=int, default=0)
    ap.add_argument("--settle-delay-ms", type=int, default=0)
    ap.add_argument("--out-img", default=os.path.join(BASE_DIR, "diagrams", "confusion_matrix_thuc_nghiem.png"))
    args = ap.parse_args()

    if not os.path.exists(args.csv):
        print(f"[ERR] Không tìm thấy file: {args.csv}")
        return

    with open(args.csv, "r", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))

    res = evaluate_rows(rows)
    if res["total"] == 0:
        print("[THÔNG BÁO] Chưa có dòng dữ liệu thực nghiệm nào có đủ `expected_bin` và `pred_bin` (1R/2R/PASS).")
        print(f"Tổng dòng: {len(rows)}, dòng thiếu/nhãn không hợp lệ: {res['invalid_rows']}.")
        print("Cột hỗ trợ: expected_bin/Ngăn xác nhận, pred_bin/Ngăn dự đoán, t_cmd_ms/Độ trễ (ms), mechanical_ok.")
        return

    save_confusion_matrix_png(res["cm"], args.out_img)
    print(f"\n=== KẾT QUẢ THỰC NGHIỆM BĂNG TẢI THẬT (n = {res['total']} lượt) ===")
    print(f"- Độ chính xác AI (AI Accuracy):        {res['ai_accuracy']}% (Lỗi AI: {res['ai_error_rate']}%)")
    mech_txt = "chưa xác minh" if res["mech_success_rate"] is None else f"{res['mech_success_rate']}% (Lỗi cơ khí: {res['mech_error_rate']}%)"
    print(f"- Độ tin cậy cơ khí/cảm biến:           {mech_txt} (đã xác minh {res['mech_verified']}/{res['total']})")
    print(f"- Tỷ lệ từ chối/không phân ngăn:          {res['reject_rate']}% ({res['rejected']} lượt)")
    print(f"- Tỷ lệ phân loại đúng đầu-cuối (E2E):  {format_optional_percent(res['e2e_accuracy'])} (đã xác minh cơ khí {res['e2e_verified']}/{res['total']})")
    print(f"- Macro Precision / Recall / F1:        {res['macro_precision']}% / {res['macro_recall']}% / {res['macro_f1']}%")
    print(f"- Độ trễ TB / P50 / P95:                {res['lat_avg_ms']}ms / {res['lat_p50_ms']}ms / {res['lat_p95_ms']}ms")
    print("\n| Thực tế \\ Dự đoán | 1R | 2R | PASS | Precision | Recall | F1 |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for c in CLASSES:
        pc = res["per_class"][c]
        print(f"| **{c}** | {res['cm'][c]['1R']} | {res['cm'][c]['2R']} | {res['cm'][c]['PASS']} | {pc['precision']}% | {pc['recall']}% | {pc['f1']}% |")
    print(f"\nĐã xuất biểu đồ Ma trận nhầm lẫn: {args.out_img}")

    if args.speed_trials:
        rt = evaluate_realtime_constraint(
            args.speed_trials,
            distance_cm=args.distance_cm,
            capture_delay_ms=args.capture_delay_ms,
            settle_delay_ms=args.settle_delay_ms,
            lat_p95_ms=res["lat_p95_ms"],
        )
        print(f"\n=== KIỂM TRA RÀNG BUỘC THỜI GIAN THỰC ({rt['trials']} lần đo trên {rt['distance_cm']} cm) ===")
        print(f"- Thời gian TB ± độ lệch chuẩn: {rt['t_mean_s']} ± {rt['t_std_s']} s  =>  v = {rt['v_cm_s']} cm/s")
        print(f"- Thời gian cho phép tới S1 (20 cm):   {rt['tmax_s1_s']} s | Hệ thống P95+trễ: {rt['t_sys_p95_s']} s -> {'ĐẠT' if rt['s1_margin_ok'] else 'KHÔNG ĐẠT (cần giảm PWM)'}")
        print(f"- Thời gian cho phép tới S2 (50,5 cm): {rt['tmax_s2_s']} s | Hệ thống P95+trễ: {rt['t_sys_p95_s']} s -> {'ĐẠT' if rt['s2_margin_ok'] else 'KHÔNG ĐẠT (cần giảm PWM)'}")


if __name__ == "__main__":
    main()
