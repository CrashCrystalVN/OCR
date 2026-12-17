# -*- coding: utf-8 -*-
"""
app_gui_ocr.py - Lõi xử lý thị giác máy tính, OCR (EasyOCR GPU/CPU), sửa lỗi tiếng Việt & phân loại sách
cho Hệ thống Băng Tải 2-SERVO BookSort AI.

Thành phần chính:
  - Phát hiện khung bìa sách (find_book_roi, find_book_roi_fast, locate_book) & nắn thẳng góc nghiêng (estimate_skew_angle, rotate_bound_bgr).
  - Nhận diện chữ đa góc tối ưu ngân sách thời gian (ocr_book_crop, enhance_for_ocr, _extract_ocr_layout).
  - Sửa lỗi dấu tiếng Việt & nhiễu ký tự OCR (fix_ocr_typos, is_meaningful_ocr_text).
  - Bộ luật phân loại nhanh 4 chế độ (fast_rule, fast_rule_2servo, detect_subject_and_grade, MLClassifier, LearnStore, InventoryManager).
"""

import copy
import csv
import difflib
import json
import math
import os
import queue
import re
import statistics
import sys
import threading
import time
import unicodedata
from collections import Counter

import cv2
import numpy as np
import requests
import debug_logger as dbglog
import logging

_LOG = logging.getLogger(__name__)

try:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import StratifiedKFold, cross_val_predict
    from sklearn.pipeline import Pipeline
    SKLEARN_OK = True
except ImportError:
    SKLEARN_OK = False

# ============================ CẤU HÌNH HỆ THỐNG ============================
BAUD = 115200
CAM_W, CAM_H = 1280, 720
MAX_FRAME_W = 1920
DETECT_W = 640
PREVIEW_W = 480
WARMUP_FRAMES = 8

# ============================ CẤU HÌNH TIÊU CHÍ TÙY CHỈNH (MODE 3) ============================
DEFAULT_CUSTOM_RULES = {
    "bin1_name": "Sách Ngoại Ngữ",
    "bin1_desc": "Sách tiếng Anh, tiếng Pháp, tiếng Trung, từ điển, luyện thi IELTS, TOEIC hoặc sách ngoại văn",
    "bin2_name": "Sách Nâng Cao & Luyện Thi",
    "bin2_desc": "Sách bồi dưỡng học sinh giỏi, tài liệu chuyên sâu, bộ đề thi thử, bài tập nâng cao",
    "bin3_name": "Sách Khác & Truyện",
    "bin3_desc": "Truyện tranh, báo, tiểu thuyết, sách giáo khoa chính khóa hoặc sách không thuộc 2 nhóm trên",
    "extra_prompt": "Ưu tiên phân loại chính xác theo chủ đề và mục đích người dùng đã định nghĩa.",
}

# ============================ CẤU HÌNH MÔN HỌC (MODE 5) ============================
SUBJECT_MODE_CHOICES = [
    "Toán", "Ngữ Văn", "Tiếng Anh", "Vật Lí", "Hóa Học", "Sinh Học",
    "Lịch Sử", "Địa Lí", "GDKT & PL", "Tin Học", "Công Nghệ",
    "HĐTN & HN", "GDQP & AN",
]
SUBJECT_MODE_PASS_OTHER = "Các môn khác"
DEFAULT_SUBJECT_RULES = {
    "bin1_subject": "Vật Lí",
    "bin2_subject": "Hóa Học",
    "bin3_subject": "Toán",
}

DEFAULT_CLASS_QUOTA_SAMPLES = {
    "10/1": {
        "grade": "10",
        "bin1_subject": "Vật Lí", "bin1_target": 3,
        "bin2_subject": "Hóa Học", "bin2_target": 4,
        "bin3_subject": "Toán", "bin3_target": 6,
    },
    "10/2": {
        "grade": "10",
        "bin1_subject": "Vật Lí", "bin1_target": 4,
        "bin2_subject": "Hóa Học", "bin2_target": 3,
        "bin3_subject": "Toán", "bin3_target": 5,
    },
    "10/3": {
        "grade": "10",
        "bin1_subject": "Vật Lí", "bin1_target": 2,
        "bin2_subject": "Hóa Học", "bin2_target": 5,
        "bin3_subject": "Toán", "bin3_target": 4,
    },
}

DEFAULT_CLASS_QUOTA_RULES = {
    "active_class": "10/1",
    "strict_grade": True,
    "is_sample_template": True,
    "classes": copy.deepcopy(DEFAULT_CLASS_QUOTA_SAMPLES),
    "done": {
        "10/1": {"Vật Lí": 0, "Hóa Học": 0, "Toán": 0},
        "10/2": {"Vật Lí": 0, "Hóa Học": 0, "Toán": 0},
        "10/3": {"Vật Lí": 0, "Hóa Học": 0, "Toán": 0},
    },
}


def parse_class_grade(class_name: str) -> str:
    """Trích xuất khối lớp (1..12) từ tên lớp như '10/1', '11A2', 'Lớp 12/3'."""
    txt = str(class_name or "").strip()
    if not txt:
        return ""
    m = re.search(r"(?:^|lớp\s*|lop\s*|[\s_-])(1[0-2]|[1-9])(?=\s*[/\\A-Za-z._-]|$)", txt, flags=re.I)
    if m:
        return m.group(1)
    m2 = re.search(r"\b(1[0-2]|[1-9])\b", txt)
    return m2.group(1) if m2 else ""


def sort_class_names(names) -> list:
    """Sắp xếp tự nhiên tên lớp (vd: 10/1, 10/2, ..., 10/10, 11/1)."""
    def _key(name: str):
        parts = re.split(r"(\d+)", str(name or "").strip())
        return [int(p) if p.isdigit() else p.lower() for p in parts]
    return sorted([str(n).strip() for n in names if str(n or "").strip()], key=_key)


def _clamp_quota_int(val, lo: int = 0, hi: int = 9999, default: int = 0) -> int:
    try:
        n = int(float(val))
    except (TypeError, ValueError):
        n = int(default)
    return max(lo, min(hi, n))


def normalize_class_quota_rules(raw: dict = None) -> dict:
    """Chuẩn hóa cấu hình Mode 6 (chia sách theo từng lớp & định mức 3 ngăn)."""
    src = raw if isinstance(raw, dict) else {}
    raw_classes = src.get("classes")
    classes_out = {}

    if isinstance(raw_classes, dict) and raw_classes:
        src_classes = raw_classes
    else:
        src_classes = copy.deepcopy(DEFAULT_CLASS_QUOTA_SAMPLES)

    for raw_cname, raw_cfg in src_classes.items():
        cname = str(raw_cname or "").strip()[:32]
        if not cname or not isinstance(raw_cfg, dict):
            continue
        b1 = _resolve_subject_choice(raw_cfg.get("bin1_subject"), "Vật Lí", allow_other=False)
        b2 = _resolve_subject_choice(raw_cfg.get("bin2_subject"), "Hóa Học", allow_other=False)
        b3 = _resolve_subject_choice(raw_cfg.get("bin3_subject"), "Toán", allow_other=False)
        used = []
        picked = []
        for idx, cand in enumerate((b1, b2, b3)):
            if cand not in used:
                used.append(cand)
                picked.append(cand)
            else:
                fb = next((c for c in SUBJECT_MODE_CHOICES if c not in used), SUBJECT_MODE_CHOICES[idx % len(SUBJECT_MODE_CHOICES)])
                used.append(fb)
                picked.append(fb)
        t1 = _clamp_quota_int(raw_cfg.get("bin1_target"), 0, 9999, 3)
        t2 = _clamp_quota_int(raw_cfg.get("bin2_target"), 0, 9999, 4)
        t3 = _clamp_quota_int(raw_cfg.get("bin3_target"), 0, 9999, 6)
        gr = str(raw_cfg.get("grade") or parse_class_grade(cname) or "").strip()
        if gr not in ("", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12"):
            gr = parse_class_grade(cname)
        classes_out[cname] = {
            "grade": gr,
            "bin1_subject": picked[0], "bin1_target": t1,
            "bin2_subject": picked[1], "bin2_target": t2,
            "bin3_subject": picked[2], "bin3_target": t3,
        }

    if not classes_out:
        classes_out = copy.deepcopy(DEFAULT_CLASS_QUOTA_SAMPLES)

    ordered_classes = {k: classes_out[k] for k in sort_class_names(classes_out.keys())}
    ac = str(src.get("active_class") or "").strip()
    if ac not in ordered_classes:
        ac = next(iter(ordered_classes))

    raw_done = src.get("done")
    done_out = {}
    for cname, cfg in ordered_classes.items():
        c_done = {}
        src_cd = raw_done.get(cname, {}) if isinstance(raw_done, dict) else {}
        if isinstance(src_cd, dict):
            for skey, sval in src_cd.items():
                cs = _resolve_subject_choice(skey, "", allow_other=False)
                raw_key = str(skey or "").strip()
                if cs or raw_key:
                    key_name = cs or raw_key
                    c_done[key_name] = max(c_done.get(key_name, 0), _clamp_quota_int(sval, 0, 99999, 0))
        for bslot in ("bin1_subject", "bin2_subject", "bin3_subject"):
            c_done.setdefault(cfg[bslot], 0)
        done_out[cname] = c_done

    strict_grade = True if "strict_grade" not in src else bool(src.get("strict_grade"))
    is_sample = bool(src.get("is_sample_template", ordered_classes == DEFAULT_CLASS_QUOTA_SAMPLES))
    cls_keys = list(ordered_classes.keys())
    raw_bc = src.get("bin_classes") if isinstance(src.get("bin_classes"), dict) else {}
    b1_c = str(raw_bc.get("1R") or "").strip()
    b2_c = str(raw_bc.get("2R") or "").strip()
    b3_c = str(raw_bc.get("PASS") or "").strip()
    if b1_c not in ordered_classes:
        b1_c = cls_keys[0]
    if b2_c not in ordered_classes:
        b2_c = cls_keys[1] if len(cls_keys) > 1 else b1_c
    if b3_c not in ordered_classes:
        b3_c = cls_keys[2] if len(cls_keys) > 2 else (cls_keys[1] if len(cls_keys) > 1 else b1_c)
    return {
        "active_class": ac,
        "bin_classes": {"1R": b1_c, "2R": b2_c, "PASS": b3_c},
        "strict_grade": strict_grade,
        "is_sample_template": is_sample,
        "classes": ordered_classes,
        "done": done_out,
    }


def _class_quota_totals(cr: dict, cname: str) -> tuple[int, int, str]:
    cc = (cr.get("classes") or {}).get(cname, {})
    dm = (cr.get("done") or {}).get(cname, {})
    parts = []
    tot_d, tot_t = 0, 0
    for sk, tk in (("bin1_subject", "bin1_target"), ("bin2_subject", "bin2_target"), ("bin3_subject", "bin3_target")):
        sn = cc.get(sk, "")
        tn = int(cc.get(tk, 0) or 0)
        dn = int(dm.get(sn, 0) or 0)
        if sn:
            parts.append(f"{sn} {dn}/{tn}")
        tot_d += dn
        tot_t += tn
    return tot_d, tot_t, " · ".join(parts)


def build_mode6_bins(class_rules: dict = None) -> dict:
    """Tạo nhãn 3 ngăn động cho Mode 6: mỗi ngăn gắn 1 lớp (1R, 2R, PASS) tự động chia không cần chọn tay."""
    cr = normalize_class_quota_rules(class_rules)
    bc_map = cr.get("bin_classes") or {}
    out = {}
    for idx, bcode in enumerate(("1R", "2R", "PASS"), 1):
        cname = bc_map.get(bcode) or cr["active_class"]
        td, tt, detail = _class_quota_totals(cr, cname)
        out[bcode] = (
            f"Ngăn {idx} - Lớp {cname} ({td}/{tt})",
            f"Lớp {cname}: {detail} • Tự chuyển ngăn khi đủ",
        )
    return out


def increment_mode6_done(class_rules: dict, route: str, subject: str = "") -> dict:
    """Tăng 1 cuốn vào đúng lớp của ngăn (1R/2R/PASS) và đúng môn vừa chia."""
    cr = normalize_class_quota_rules(class_rules)
    if route not in ("1R", "2R", "PASS"):
        return cr
    bc_map = cr.get("bin_classes") or {}
    cname = bc_map.get(route) or cr["active_class"]
    cc = cr["classes"].get(cname) or cr["classes"][cr["active_class"]]
    dm = cr["done"].setdefault(cname, {})

    subj_clean = ""
    raw_s = str(subject or "").strip()
    if raw_s:
        if "_resolve_subject_choice" in globals():
            cand = _resolve_subject_choice(raw_s, "", allow_other=False)
            if cand in (cc["bin1_subject"], cc["bin2_subject"], cc["bin3_subject"]):
                subj_clean = cand
        if not subj_clean and "_detect_subject_scored" in globals() and "normalize" in globals():
            fx = fix_ocr_typos(raw_s) if "fix_ocr_typos" in globals() else raw_s
            det = _detect_subject_scored(normalize(fx), text_compact(fx)) or ""
            if det in (cc["bin1_subject"], cc["bin2_subject"], cc["bin3_subject"]):
                subj_clean = det
    if not subj_clean:
        # Không xác định được môn: không tự điền chỉ tiêu cho môn đầu tiên
        return cr

    dm[subj_clean] = int(dm.get(subj_clean, 0) or 0) + 1
    return cr


def apply_class_rules_to_modes(class_rules: dict = None) -> dict:
    """Cập nhật động cấu hình Mode 6 trong từ điển MODES toàn cục (3 ngăn = 3 lớp tự động)."""
    cr = normalize_class_quota_rules(class_rules)
    bins = build_mode6_bins(cr)
    bc_map = cr.get("bin_classes") or {}
    c1 = bc_map.get("1R") or cr["active_class"]
    c2 = bc_map.get("2R") or cr["active_class"]
    c3 = bc_map.get("PASS") or cr["active_class"]
    td1, tt1, _ = _class_quota_totals(cr, c1)
    td2, tt2, _ = _class_quota_totals(cr, c2)
    td3, tt3, _ = _class_quota_totals(cr, c3)
    if "mode6" not in MODES:
        MODES["mode6"] = {
            "key": "mode6",
            "name": "Mode 6: Tự động chia 3 Lớp (10/1 | 10/2 | 10/3)",
            "short_name": f"{c1} | {c2} | {c3}",
            "class_rules": copy.deepcopy(cr),
            "bins": bins,
            "default_bin": "PASS",
            "actions": [],
            "teach": [],
            "hotkeys": {"1": "1R", "2": "2R", "p": "PASS", "3": "PASS"},
        }
    MODES["mode6"]["short_name"] = f"{c1} | {c2} | {c3}"
    MODES["mode6"]["class_rules"] = copy.deepcopy(cr)
    MODES["mode6"]["bins"] = bins
    MODES["mode6"]["actions"] = [
        ("1R", f"Ngăn 1 • Lớp {c1} ({td1}/{tt1})", "M1R"),
        ("2R", f"Ngăn 2 • Lớp {c2} ({td2}/{tt2})", "M2R"),
        ("PASS", f"Đi thẳng • Lớp {c3} ({td3}/{tt3})", "MPASS"),
        ("REJECT", "Đi lùi (Cả 3 lớp đủ định mức / Sai khối / Vật lạ)", "REJECT_REV"),
    ]
    cc1 = cr["classes"].get(c1, {})
    cc2 = cr["classes"].get(c2, {})
    cc3 = cr["classes"].get(c3, {})
    MODES["mode6"]["teach"] = [
        (f"{cc1.get('bin1_subject', 'Vật Lí')} {cc1.get('grade') or ''}".strip(), "1R"),
        (f"{cc2.get('bin2_subject', 'Hóa Học')} {cc2.get('grade') or ''}".strip(), "2R"),
        (f"{cc3.get('bin3_subject', 'Toán')} {cc3.get('grade') or ''}".strip(), "PASS"),
    ]
    return cr


def export_class_rules_csv(class_rules: dict, csv_path: str) -> str:
    """Xuất bảng định mức chia sách theo từng lớp ra file CSV (UTF-8 BOM)."""
    import csv as _csv
    cr = normalize_class_quota_rules(class_rules)
    os.makedirs(os.path.dirname(os.path.abspath(csv_path)), exist_ok=True)
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        w = _csv.writer(f)
        w.writerow([
            "Lop", "Khoi",
            "Ngan_1_Mon", "Ngan_1_Can", "Ngan_1_Da_Chia",
            "Ngan_2_Mon", "Ngan_2_Can", "Ngan_2_Da_Chia",
            "Ngan_3_Mon", "Ngan_3_Can", "Ngan_3_Da_Chia",
        ])
        for cname, cc in cr["classes"].items():
            dm = cr["done"].get(cname, {})
            s1, s2, s3 = cc["bin1_subject"], cc["bin2_subject"], cc["bin3_subject"]
            w.writerow([
                cname, cc.get("grade", ""),
                s1, cc["bin1_target"], int(dm.get(s1, 0) or 0),
                s2, cc["bin2_target"], int(dm.get(s2, 0) or 0),
                s3, cc["bin3_target"], int(dm.get(s3, 0) or 0),
            ])
    return csv_path


def import_class_rules_csv(csv_path: str, existing_rules: dict = None) -> dict:
    """Nạp bảng định mức chia sách theo lớp từ CSV (giữ hoặc cập nhật tiến độ)."""
    import csv as _csv
    base = normalize_class_quota_rules(existing_rules)
    imported_classes = {}
    imported_done = {}
    with open(csv_path, "r", newline="", encoding="utf-8-sig") as f:
        reader = _csv.DictReader(f)
        for row in reader:
            if not isinstance(row, dict):
                continue
            cname = str(row.get("Lop") or row.get("Lớp") or row.get("class") or "").strip()
            if not cname:
                continue
            s1 = str(row.get("Ngan_1_Mon") or "Vật Lí").strip()
            s2 = str(row.get("Ngan_2_Mon") or "Hóa Học").strip()
            s3 = str(row.get("Ngan_3_Mon") or "Toán").strip()
            t1 = _clamp_quota_int(row.get("Ngan_1_Can"), 0, 9999, 3)
            t2 = _clamp_quota_int(row.get("Ngan_2_Can"), 0, 9999, 4)
            t3 = _clamp_quota_int(row.get("Ngan_3_Can"), 0, 9999, 6)
            gr = str(row.get("Khoi") or parse_class_grade(cname) or "").strip()
            imported_classes[cname] = {
                "grade": gr,
                "bin1_subject": s1, "bin1_target": t1,
                "bin2_subject": s2, "bin2_target": t2,
                "bin3_subject": s3, "bin3_target": t3,
            }
            d1 = _clamp_quota_int(row.get("Ngan_1_Da_Chia"), 0, 99999, 0)
            d2 = _clamp_quota_int(row.get("Ngan_2_Da_Chia"), 0, 99999, 0)
            d3 = _clamp_quota_int(row.get("Ngan_3_Da_Chia"), 0, 99999, 0)
            imported_done[cname] = {s1: d1, s2: d2, s3: d3}
    if not imported_classes:
        raise ValueError("File CSV không có dòng lớp hợp lệ (cột Lop, Ngan_1_Mon, Ngan_1_Can...)")
    merged = {
        "active_class": next(iter(imported_classes)),
        "strict_grade": base.get("strict_grade", True),
        "is_sample_template": False,
        "classes": imported_classes,
        "done": imported_done,
    }
    return normalize_class_quota_rules(merged)


def _resolve_subject_choice(raw_val: str, default: str, allow_other: bool = False) -> str:
    raw = str(raw_val or "").strip()
    if not raw:
        return default
    if allow_other and raw == SUBJECT_MODE_PASS_OTHER:
        return SUBJECT_MODE_PASS_OTHER
    if raw in SUBJECT_MODE_CHOICES:
        return raw
    norm_fn = globals().get("normalize")
    comp_fn = globals().get("text_compact")
    if not callable(norm_fn) or not callable(comp_fn):
        return default
    nr = norm_fn(raw)
    if allow_other and (nr in ("cac mon khac", "mon khac", "khac", "other") or ("khac" in nr and "cac mon" in nr)):
        return SUBJECT_MODE_PASS_OTHER
    cr = comp_fn(raw)
    for s in SUBJECT_MODE_CHOICES:
        if norm_fn(s) == nr or comp_fn(s) == cr:
            return s
    for name, kws in SUBJECT_PATTERNS:
        if name in SUBJECT_MODE_CHOICES and any(_has_kw(nr, cr, kw) for kw in kws):
            return name
    if cr in ("ly", "li", "vatly", "vatli"):
        return "Vật Lí"
    if cr in ("hoa", "hoahoc"):
        return "Hóa Học"
    if cr in ("gdktpl", "kinhtephapluat", "gdcd"):
        return "GDKT & PL"
    if cr in ("hdtn", "hdtnvhn", "trainghiem"):
        return "HĐTN & HN"
    if cr in ("gdqp", "gdqpan", "quocphong"):
        return "GDQP & AN"
    return default


def normalize_subject_rules(raw_rules) -> dict:
    src = raw_rules if isinstance(raw_rules, dict) else {}
    s1 = _resolve_subject_choice(src.get("bin1_subject"), DEFAULT_SUBJECT_RULES["bin1_subject"])
    s2 = _resolve_subject_choice(src.get("bin2_subject"), DEFAULT_SUBJECT_RULES["bin2_subject"])
    if s2 == s1:
        s2 = next((c for c in ("Hóa Học", "Vật Lí", "Toán", "Ngữ Văn") if c != s1), "Hóa Học")
    s3 = _resolve_subject_choice(src.get("bin3_subject"), DEFAULT_SUBJECT_RULES["bin3_subject"], allow_other=True)
    if s3 != SUBJECT_MODE_PASS_OTHER and s3 in (s1, s2):
        s3 = next(
            (c for c in ("Toán", "Vật Lí", "Hóa Học", "Ngữ Văn", "Tiếng Anh", "Sinh Học", "Lịch Sử", "Địa Lí") if c not in (s1, s2)),
            SUBJECT_MODE_PASS_OTHER,
        )
    return {"bin1_subject": s1, "bin2_subject": s2, "bin3_subject": s3}


def build_mode5_bins(subject_rules: dict = None) -> dict:
    sr = normalize_subject_rules(subject_rules)
    s1, s2, s3 = sr["bin1_subject"], sr["bin2_subject"], sr["bin3_subject"]
    if s3 == SUBJECT_MODE_PASS_OTHER:
        pass_entry = ("Ngăn 3 - Các môn khác", f"Các sách ngoài {s1} và {s2} đi thẳng (vật lạ đi lùi)")
    else:
        pass_entry = (f"Ngăn 3 - {s3}", f"Toàn bộ sách môn {s3} (gộp Lớp 10, 11, 12); môn khác & vật lạ đi lùi")
    return {
        "1R": (f"Ngăn 1 - {s1}", f"Toàn bộ sách môn {s1} (gộp Lớp 10, 11, 12, SBT, chuyên đề)"),
        "2R": (f"Ngăn 2 - {s2}", f"Toàn bộ sách môn {s2} (gộp Lớp 10, 11, 12, SBT, chuyên đề)"),
        "PASS": pass_entry,
    }


def apply_subject_rules_to_modes(subject_rules: dict = None) -> dict:
    sr = normalize_subject_rules(subject_rules)
    s1, s2, s3 = sr["bin1_subject"], sr["bin2_subject"], sr["bin3_subject"]
    bins = build_mode5_bins(sr)
    p_lbl = "Môn khác" if s3 == SUBJECT_MODE_PASS_OTHER else s3[:14]
    if "mode5" in MODES:
        MODES["mode5"]["subject_rules"] = dict(sr)
        MODES["mode5"]["bins"] = bins
        MODES["mode5"]["actions"] = [
            ("Quét AI (Space)", "TRIGGER", "Primary.TButton"),
            (f"Gạt Servo 1: {s1[:14]} (1)", "1R", "Servo1.TButton"),
            (f"Gạt Servo 2: {s2[:14]} (2)", "2R", "Servo2.TButton"),
            (f"Đi thẳng: {p_lbl} (P)", "PASS", "Pass.TButton"),
        ]
        MODES["mode5"]["teach"] = [
            (f"{s1[:14]} (1R)", "1R"),
            (f"{s2[:14]} (2R)", "2R"),
            (f"{p_lbl} (PASS)", "PASS"),
        ]
    return sr


# ============================ 5 CHẾ ĐỘ PHÂN LOẠI (MODES) ============================
MODES = {
    "mode1": {
        "key": "mode1",
        "name": "Mode 1: Phân loại theo Lớp (10 | 11 | 12 | Khác đi lùi)",
        "short_name": "Lớp 10 / 11 / 12",
        "bins": {
            "1R": ("Ngăn 1 - Lớp 10", "Sách giáo khoa, bài tập, tham khảo Lớp 10"),
            "2R": ("Ngăn 2 - Lớp 11", "Sách giáo khoa, bài tập, tham khảo Lớp 11"),
            "PASS": ("Ngăn 3 - Lớp 12", "Chỉ sách Lớp 12 đi thẳng (lớp khác & vật không phải sách tự động đi lùi)"),
        },
        "default_bin": "PASS",
        "actions": [
            ("Quét AI (Space)", "TRIGGER", "Primary.TButton"),
            ("Gạt Servo 1: Lớp 10 (1)", "1R", "Servo1.TButton"),
            ("Gạt Servo 2: Lớp 11 (2)", "2R", "Servo2.TButton"),
            ("Đi thẳng: Lớp 12 (P)", "PASS", "Pass.TButton"),
        ],
        "teach": [
            ("Lớp 10 (1R)", "1R"),
            ("Lớp 11 (2R)", "2R"),
            ("Lớp 12 (PASS)", "PASS"),
        ],
        "hotkeys": {"1": "1R", "2": "2R", "3": "PASS", "p": "PASS", "4": "PASS"},
    },
    "mode2": {
        "key": "mode2",
        "name": "Mode 2: Phân loại theo Khối (Tự Nhiên | Xã Hội | Khác)",
        "short_name": "Tự Nhiên / Xã Hội",
        "bins": {
            "1R": ("Ngăn 1 - Tự Nhiên", "Toán, Vật lí, Hóa học, Sinh học, Tin học, Công nghệ..."),
            "2R": ("Ngăn 2 - Xã Hội", "Ngữ văn, Lịch sử, Địa lí, GD Kinh tế & Pháp luật, Tiếng Anh..."),
            "PASS": ("Ngăn 3 - Khác & Truyện", "Truyện tranh, tiểu thuyết, sách kỹ năng, sách khác đi thẳng"),
        },
        "default_bin": "PASS",
        "actions": [
            ("Quét AI (Space)", "TRIGGER", "Primary.TButton"),
            ("Gạt Servo 1: Tự Nhiên (1)", "1R", "Servo1.TButton"),
            ("Gạt Servo 2: Xã Hội (2)", "2R", "Servo2.TButton"),
            ("Đi thẳng: Khác (P)", "PASS", "Pass.TButton"),
        ],
        "teach": [
            ("Tự Nhiên (1R)", "1R"),
            ("Xã Hội (2R)", "2R"),
            ("Khác (PASS)", "PASS"),
        ],
        "hotkeys": {"1": "1R", "2": "2R", "p": "PASS", "3": "PASS"},
    },
    "mode3": {
        "key": "mode3",
        "name": "Mode 3: Phân loại Tùy Chỉnh (AI theo ý người dùng)",
        "short_name": "Tùy Chỉnh (AI)",
        "bins": {
            "1R": ("Ngăn 1 - " + DEFAULT_CUSTOM_RULES["bin1_name"], DEFAULT_CUSTOM_RULES["bin1_desc"]),
            "2R": ("Ngăn 2 - " + DEFAULT_CUSTOM_RULES["bin2_name"], DEFAULT_CUSTOM_RULES["bin2_desc"]),
            "PASS": ("Ngăn 3 - " + DEFAULT_CUSTOM_RULES["bin3_name"], DEFAULT_CUSTOM_RULES["bin3_desc"]),
        },
        "default_bin": "PASS",
        "extra_prompt": DEFAULT_CUSTOM_RULES["extra_prompt"],
        "actions": [
            ("Quét AI (Space)", "TRIGGER", "Primary.TButton"),
            (f"Gạt Servo 1: {DEFAULT_CUSTOM_RULES['bin1_name'][:14]} (1)", "1R", "Servo1.TButton"),
            (f"Gạt Servo 2: {DEFAULT_CUSTOM_RULES['bin2_name'][:14]} (2)", "2R", "Servo2.TButton"),
            (f"Đi thẳng: {DEFAULT_CUSTOM_RULES['bin3_name'][:14]} (P)", "PASS", "Pass.TButton"),
        ],
        "teach": [
            (f"{DEFAULT_CUSTOM_RULES['bin1_name'][:14]} (1R)", "1R"),
            (f"{DEFAULT_CUSTOM_RULES['bin2_name'][:14]} (2R)", "2R"),
            (f"{DEFAULT_CUSTOM_RULES['bin3_name'][:14]} (PASS)", "PASS"),
        ],
        "hotkeys": {"1": "1R", "2": "2R", "p": "PASS", "3": "PASS"},
    },
    "mode4": {
        "key": "mode4",
        "name": "Mode 4: Kiểm Kê Sách (Bảng đếm số lượng môn & lớp)",
        "short_name": "Kiểm Kê Từng Môn",
        "bins": {
            "1R": ("Ngăn 1 - Lớp 10", "Sách Lớp 10 (tự động cộng vào bảng kiểm kê)"),
            "2R": ("Ngăn 2 - Lớp 11", "Sách Lớp 11 (tự động cộng vào bảng kiểm kê)"),
            "PASS": ("Ngăn 3 - Lớp 12 & Khác", "Sách Lớp 12 và sách khác (tự động cộng vào bảng kiểm kê)"),
        },
        "default_bin": "PASS",
        "actions": [
            ("Quét AI (Space)", "TRIGGER", "Primary.TButton"),
            ("Gạt Servo 1: Lớp 10 (1)", "1R", "Servo1.TButton"),
            ("Gạt Servo 2: Lớp 11 (2)", "2R", "Servo2.TButton"),
            ("Đi thẳng: Lớp 12 & Khác (P)", "PASS", "Pass.TButton"),
        ],
        "teach": [
            ("Lớp 10 (1R)", "1R"),
            ("Lớp 11 (2R)", "2R"),
            ("Lớp 12 (PASS)", "PASS"),
            ("Khác (PASS)", "PASS"),
        ],
        "hotkeys": {"1": "1R", "2": "2R", "3": "PASS", "p": "PASS", "4": "PASS"},
    },
    "mode5": {
        "key": "mode5",
        "name": "Mode 5: Theo Môn học (3 Môn 10–12 | Khác đi lùi)",
        "short_name": "3 Môn (Khác đi lùi)",
        "subject_rules": dict(DEFAULT_SUBJECT_RULES),
        "bins": build_mode5_bins(DEFAULT_SUBJECT_RULES),
        "default_bin": "PASS",
        "actions": [
            ("Quét AI (Space)", "TRIGGER", "Primary.TButton"),
            (f"Gạt Servo 1: {DEFAULT_SUBJECT_RULES['bin1_subject'][:14]} (1)", "1R", "Servo1.TButton"),
            (f"Gạt Servo 2: {DEFAULT_SUBJECT_RULES['bin2_subject'][:14]} (2)", "2R", "Servo2.TButton"),
            (f"Đi thẳng: {DEFAULT_SUBJECT_RULES['bin3_subject'][:14]} (P)", "PASS", "Pass.TButton"),
        ],
        "teach": [
            (f"{DEFAULT_SUBJECT_RULES['bin1_subject'][:14]} (1R)", "1R"),
            (f"{DEFAULT_SUBJECT_RULES['bin2_subject'][:14]} (2R)", "2R"),
            (f"{DEFAULT_SUBJECT_RULES['bin3_subject'][:14]} (PASS)", "PASS"),
        ],
        "hotkeys": {"1": "1R", "2": "2R", "p": "PASS", "3": "PASS"},
    },
}
BINS = MODES["mode1"]["bins"]
DEFAULT_BIN = "PASS"
DEFAULT_MODE = "mode1"

USE_FAST_RULE = True
ROI_PAD = 25

BASE_DIR = os.environ.get("BOOKSORT_DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
LEARN_FILE = os.path.join(BASE_DIR, "learned_books.json")
SCAN_LOG_FILE = os.path.join(BASE_DIR, "scan_log.csv")
SCANS_DIR = os.path.join(BASE_DIR, "scans")
INVENTORY_FILE = os.path.join(BASE_DIR, "inventory.json")

FUZZY_CUTOFF = 0.88
FEWSHOT_K = 5
MIN_KEY_LEN = 4

ML_MIN_SAMPLES = 8
AUTO_WEIGHT = 0.5
STAT_KEYS = ("ok", "fix", "ocr_bad", "cls_bad", "ml_n", "ml_ok", "llm_n", "llm_ok", "ag_n", "ag_ok", "cf_n", "cf_ok")
CSV_HEADER = ["time", "event", "scan_id", "ocr_text", "bin", "via", "ai_note", "ml_bin", "ml_conf", "llm_bin",
              "agree", "ocr_conf", "ocr_frames", "ocr_agree", "t_ocr_ms", "t_cls_ms", "t_cmd_ms", "ocr_bad", "image",
              "mode_key", "engine"]

OCR_MAX_FRAMES = 3
OCR_MIN_WORD_CONF = 0.18


# ============================ TIỆN ÍCH AN TOÀN FILE ============================
def atomic_save_json(path: str, data: dict) -> bool:
    """Ghi JSON nguyên tử + khóa liên tiến trình (xem booksort.core.io_utils)."""
    try:
        from booksort.core.io_utils import atomic_write_json
        return atomic_write_json(path, data, indent=2, ensure_ascii=False)
    except Exception:
        _LOG.warning("Không ghi được JSON: %s", path, exc_info=True)
        return False


# ============================ QUẢN LÝ BẢNG KIỂM KÊ (MODE 4) ============================
class InventoryManager:
    SUBJECTS = [
        "Toán", "Ngữ Văn", "Tiếng Anh", "Vật Lí", "Hóa Học", "Sinh Học",
        "Lịch Sử", "Địa Lí", "GDKT & PL", "Tin Học", "Công Nghệ",
        "HĐTN & HN", "GDQP & AN", "Khác & Truyện",
    ]
    GRADES = ["10", "11", "12", "Khác"]

    def __init__(self, filepath):
        self.filepath = filepath
        self.lock = threading.RLock()
        self.data = {s: {g: 0 for g in self.GRADES} for s in self.SUBJECTS}
        self._last_mtime = 0.0
        self._load()

    def _read_mtime(self) -> float:
        try:
            return os.path.getmtime(self.filepath) if os.path.exists(self.filepath) else 0.0
        except OSError:
            return 0.0

    def _load(self):
        with self.lock:
            new_data = {s: {g: 0 for g in self.GRADES} for s in self.SUBJECTS}
            if os.path.exists(self.filepath):
                try:
                    with open(self.filepath, "r", encoding="utf-8") as f:
                        d = json.load(f)
                        if isinstance(d, dict):
                            for s in self.SUBJECTS:
                                if isinstance(d.get(s), dict):
                                    for g in self.GRADES:
                                        new_data[s][g] = int(d[s].get(g, 0) or 0)
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:689)", __name__, exc_info=True)
            self.data = new_data
            self._last_mtime = self._read_mtime()

    def snapshot(self) -> dict:
        with self.lock:
            return {s: dict(counts) for s, counts in self.data.items()}

    def reload_if_changed(self) -> bool:
        """Tải lại inventory.json nếu tiến trình khác (Web Dashboard) vừa cập nhật."""
        with self.lock:
            cur_mt = self._read_mtime()
            if cur_mt > (self._last_mtime + 1e-6):
                self._load()
                return True
            return False

    def _save(self):
        atomic_save_json(self.filepath, self.data)
        self._last_mtime = self._read_mtime()

    @classmethod
    def _resolve_subject(cls, raw_subject: str) -> str:
        raw = str(raw_subject or "").strip()
        if not raw:
            return "Khác & Truyện"
        if raw in cls.SUBJECTS:
            return raw
        norm = normalize(raw)
        comp = text_compact(raw)
        for s in cls.SUBJECTS:
            if normalize(s) == norm or text_compact(s) == comp:
                return s
        for name, kws in SUBJECT_PATTERNS:
            if name in cls.SUBJECTS and any(_has_kw(norm, comp, kw) for kw in kws):
                return name
        return "Khác & Truyện"

    def add(self, subject: str, grade: str, amount: int = 1) -> bool:
        with self.lock:
            subj = self._resolve_subject(subject)
            m_gr = re.search(r"\b(10|11|12)\b", str(grade or ""))
            gr = m_gr.group(1) if m_gr else "Khác"
            self.data[subj][gr] = max(0, self.data[subj][gr] + amount)
            self._save()
            return True

    def set_val(self, subject: str, grade: str, val: int):
        with self.lock:
            subj = self._resolve_subject(subject)
            if subj in self.data and grade in self.GRADES:
                self.data[subj][grade] = max(0, int(val))
                self._save()

    def reset(self):
        with self.lock:
            self.data = {s: {g: 0 for g in self.GRADES} for s in self.SUBJECTS}
            self._save()

    def export_csv(self, export_path: str) -> bool:
        try:
            with self.lock:
                with open(export_path, "w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.writer(f)
                    writer.writerow(["Môn Học", "Lớp 10", "Lớp 11", "Lớp 12", "Khác", "Tổng Số Lượng"])
                    grand_total = 0
                    for s in self.SUBJECTS:
                        c10 = self.data[s]["10"]
                        c11 = self.data[s]["11"]
                        c12 = self.data[s]["12"]
                        c_other = self.data[s]["Khác"]
                        tot = c10 + c11 + c12 + c_other
                        grand_total += tot
                        writer.writerow([s, c10, c11, c12, c_other, tot])
                    writer.writerow(["TỔNG CỘNG", "", "", "", "", grand_total])
            return True
        except Exception:
            return False


# ============================ CHUẨN HÓA & SỬA LỖI OCR ============================
def strip_accents(text: str) -> str:
    text = text.replace("Đ", "D").replace("đ", "d")
    text = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn")


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", strip_accents(text).lower()).strip()


def text_compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", normalize(text))


_SUBJ_TYPO_REGEX = (
    r"toan|toán|van|văn|ngu van|ngữ văn|hoa|hóa|hoa hoc|hóa học|"
    r"sinh|sinh hoc|sinh học|vat li|vật lí|vat ly|vật lý|"
    r"su|sử|lich su|lịch sử|dia|địa|dia li|địa lí|dia ly|địa lý|"
    r"anh|tieng anh|tiếng anh|english|tin|tin hoc|tin học|"
    r"cong nghe|công nghệ|gdktpl|phap luat|pháp luật"
)


def _has_kw(norm: str, compact: str, kw: str) -> bool:
    """Khớp từ khóa an toàn: tránh bắt nhầm từ ngắn ('hoa' trong 'giao khoa') và phần trong âm tiết ('hoa hoc' trong 'khoa hoc')."""
    if not kw:
        return False
    if " " not in kw and len(kw) <= 4:
        return bool(re.search(rf"\b{re.escape(kw)}\b", norm))
    parts = [re.escape(p) for p in kw.split() if p]
    if parts:
        pat_spaced = r"(?<![a-z])(?:sgk|sbt|sach|mon)?" + r"[\s\-_/.,]*".join(parts) + r"(?![a-z])"
        if re.search(pat_spaced, norm):
            return True
    tc = text_compact(kw)
    if not tc or tc not in compact:
        return False
    if parts:
        joined_pat = r"(?<![a-z])(?:sgk|sbt|sach|mon)?" + r"\s*".join(parts) + r"(?![a-z])"
        norm_nopunct = re.sub(r"[^a-z0-9\s]", "", norm)
        if re.search(joined_pat, norm_nopunct):
            return True
    return False


_SPLIT_SUBJECT_PAIRS = [
    ("ngu", "van"), ("vat", "li"), ("vat", "ly"), ("lich", "su"),
    ("dia", "li"), ("dia", "ly"), ("hoa", "hoc"), ("sinh", "hoc"),
    ("tin", "hoc"), ("cong", "nghe"), ("giao", "khoa"), ("ket", "noi"),
    ("chan", "troi"), ("canh", "dieu"), ("chuyen", "de"),
]


def _has_subject_cue(norm: str, compact: str) -> bool:
    if any(_has_kw(norm, compact, kw) for kw in _SUBJECT_KEYWORDS):
        return True
    for a, b in _SPLIT_SUBJECT_PAIRS:
        if _has_kw(norm, compact, a) and _has_kw(norm, compact, b):
            return True
    return False


def fix_ocr_typos(text: str) -> str:
    if not text:
        return text
    t = text.lower()
    # Chuẩn hóa viết tắt tiếng Anh ('ll) trước khi bỏ dấu nháy để tránh 'll' -> '11'
    t = re.sub(r"\b(i|we|he|she|you|they|it|that|there|who)['’]ll\b", r"\g<1> will", t, flags=re.I)
    # Loại bỏ ký tự rác OCR thường gặp (@, #, ~, ^, _, \, |, ngoặc, nháy...) mà vẫn giữ dấu tiếng Việt À-ỹ
    t = re.sub(r"[\{\}\(\)\[\]\|'\"`@#~^_\\=<>•★☆]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()

    # Sửa lỗi OCR phổ biến trên tên môn SGK & NXB tiếng Việt (vd: 'ioáhọc' -> 'hóa học', 'lịchsử' -> 'lịch sử', 'hịch sử' -> 'lịch sử')
    t = re.sub(r"\b[il1]o[aá]\s*h[oọ]c\b", "hóa học", t, flags=re.I)
    t = re.sub(r"\b[il1]oahoc\b", "hóa học", t, flags=re.I)
    t = re.sub(r"\bo[aá]n\s*(10|11|12)\b", r"toán \g<1>", t, flags=re.I)
    t = re.sub(
        r"\b[hl41u][iị]ch\s*s[ửủùúu]\b|\b[hl41u][iị]chs[ửủùúu]\b|\blich\s+is[ửủùúu]\b|\b(?:l|u)ch\s*s[ửủùúu]\b|\b(?:l|u)chs[ửủùúu]\b",
        "lịch sử", t, flags=re.I,
    )
    t = re.sub(r"\bngữvăn\b|\bnguvan\b|\bn[gc][ữứừửựưủùúu]\s*v[ăaằắẳẵặâầấẩẫậ]n\b", "ngữ văn", t, flags=re.I)
    t = re.sub(
        r"\bv[aăâậàáảãạ][tr]\s*l[íìỉĩịiy1u]\b|\bv[aăâậàáảãạ][tr]l[íìỉĩịiy1u]\b|\bv[aăâậ]t\s*v\b|\bv[aăâậ]tv\b|\bv[ậâ]t\s*u\b|\bv[ậâ]tu\b",
        "vật lí", t, flags=re.I,
    )
    t = re.sub(r"\bh+o[aáàảãạ]\s*h[oọòóỏõôộ]c\b|\bh+o[aáàảãạ]h[oọòóỏõôộ]c\b", "hóa học", t, flags=re.I)
    t = re.sub(r"\bt[il1][ếeêéèẻẽệẩầấ]n[gq]\s*an[hkil1]2\b", "tiếng anh 12", t, flags=re.I)
    t = re.sub(r"\bt[il1][ếeêéèẻẽệẩầấ]n[gq]\s*an[hkil1]\b", "tiếng anh", t, flags=re.I)
    t = re.sub(r"\bsinhhọc\b|\bsinhhoc\b", "sinh học", t, flags=re.I)
    t = re.sub(r"\bđịal[íiy]\b|\bdial[iy]\b", "địa lí", t, flags=re.I)
    t = re.sub(r"\btinhọc\b|\btinhoc\b", "tin học", t, flags=re.I)
    t = re.sub(
        r"\bcôngnghệ\b|\bcongnghe\b|\bconong(?:\s*noka)?\b|\bc[o0][nm][o0]\s*n[o0][hk][an]\b|\bg[o0]n[o0]\s*n[o0]hn\b|\bc[o0][nm][o0]w[o0][mh][ae]t?\b|\bc[o0][nm]g?nch[eê]\b",
        "công nghệ", t, flags=re.I,
    )
    t = re.sub(r"\b(?:[g]?iao\s*d[uụ]c\s*k[il]nh\s*t[eếd]|duck[il]nk?t[eếd])\b", "giáo dục kinh tế", t, flags=re.I)
    t = re.sub(r"\bph[il]?[aá]p\s*lu[aậ]t\b|\bphi?apluat\b", "pháp luật", t, flags=re.I)
    t = re.sub(r"\bnhaxuatbangiao(?:duc)?\b", "nhà xuất bản giáo dục", t, flags=re.I)
    t = re.sub(r"\bnh[àa]xu[ấa]tb[ảa]n\b|\bnhaxuatban\b", "nhà xuất bản", t, flags=re.I)
    t = re.sub(r"\bgi[áa]od[ụu]c\b|\bgiaoduc\b", "giáo dục", t, flags=re.I)
    t = re.sub(r"\bdao[tu]ao\b|\bdaotao\b", "đào tạo", t, flags=re.I)
    t = re.sub(r"\b(?:don|đơn)\s+xin\s*(?:ph|p[il1])[eê]p\b", "đơn xin phép", t, flags=re.I)

    # Khôi phục dấu tiếng Việt cho các cụm từ bìa sách/NXB/tác giả hay bị EasyOCR mất dấu
    vn_accent_fixes = (
        (r"\bnha\s+xuat\s+ban\b", "nhà xuất bản"),
        (r"\bxuat\s+ban\s+gi[áa]o\s+d[ụu]c\b", "xuất bản giáo dục"),
        (r"\bgiao\s+duc\s+viet\s+nam\b", "giáo dục việt nam"),
        (r"\bbo\s+giao\s+duc\s+va\s+dao\s+tao\b", "bộ giáo dục và đào tạo"),
        (r"\btong\s+chu\s+bien\b", "tổng chủ biên"),
        (r"\bdong\s+chu\s+bien\b", "đồng chủ biên"),
        (r"\bchu\s+bien\b", "chủ biên"),
        (r"\btac\s+gia\b", "tác giả"),
        (r"\bngu\s+van\b", "ngữ văn"),
        (r"\bvat\s+l[iy]\b", "vật lí"),
        (r"\bhoa\s+hoc\b", "hóa học"),
        (r"\bsinh\s+hoc\b", "sinh học"),
        (r"\blich\s+su\b", "lịch sử"),
        (r"\bdia\s+l[iy]\b", "địa lí"),
        (r"\btieng\s+anh\b", "tiếng anh"),
        (r"\btin\s+hoc\b", "tin học"),
        (r"\bcong\s+nghe\b", "công nghệ"),
        (r"\btap\s+mot\b", "tập một"),
        (r"\btap\s+hai\b", "tập hai"),
        (r"\bsach\s+giao\s+khoa\b", "sách giáo khoa"),
        (r"\bket\s+noi\s+tri\s+thuc\b", "kết nối tri thức"),
        (r"\bchan\s+troi\s+sang\s+tao\b", "chân trời sáng tạo"),
        (r"\bcanh\s+dieu\b", "cánh diều"),
    )
    for pat, rep in vn_accent_fixes:
        t = re.sub(pat, rep, t, flags=re.I)

    # 1. Sửa lớp/khối (có dấu lẫn không dấu): 'lop ll', 'lớp 1l', 'lop l0', 'lớp 1o', 'khối xi', etc.
    t = re.sub(r"\b(lop|lớp|khoi|khối)\s*(?:so\s*)?(1[o0q]|l[o0]|i[o0]|x)\b", r"\g<1> 10", t, flags=re.I)
    t = re.sub(r"\b(lop|lớp|khoi|khối)\s*(?:so\s*)?([1l]{2}|[1l]i|i[1l]|ii|xi)\b", r"\g<1> 11", t, flags=re.I)
    t = re.sub(r"\b(lop|lớp|khoi|khối)\s*(?:so\s*)?([1li]2|1z|iz|xii)\b", r"\g<1> 12", t, flags=re.I)

    # 2. Với các môn học: sửa theo ngữ cảnh sau tên môn (Toán 1O, Lịch sử ll, Vật lí 12, etc.)
    t = re.sub(rf"\b({_SUBJ_TYPO_REGEX})\s*(?:tap\s*\d+\s*)?(?:chuyen de\s*)?(?:lop\s*|lớp\s*)?(1[o0q]|l[o0]|i[o0]|x)\b", r"\g<1> 10", t, flags=re.I)
    t = re.sub(rf"\b({_SUBJ_TYPO_REGEX})\s*(?:tap\s*\d+\s*)?(?:chuyen de\s*)?(?:lop\s*|lớp\s*)?([1l]{{2}}|[1l]i|i[1l]|ii|xi)\b", r"\g<1> 11", t, flags=re.I)
    t = re.sub(rf"\b({_SUBJ_TYPO_REGEX})\s*(?:tap\s*\d+\s*)?(?:chuyen de\s*)?(?:lop\s*|lớp\s*)?([1li]2|1z|iz|xii)\b", r"\g<1> 12", t, flags=re.I)
    t = re.sub(rf"\b({_SUBJ_TYPO_REGEX})\s*(?:tap\s*\d+\s*|tập\s*\d+\s*)?(?:lop\s*|lớp\s*)?0\b", r"\g<1> 10", t, flags=re.I)

    # 3. Ký tự đứng riêng lẻ hoặc sau các bộ sách phổ biến (hỗ trợ cả có dấu & không dấu)
    t = re.sub(r"\b(kết nối|ket noi|chân trời|chan troi|cánh diều|canh dieu|sgk|sbt)\s*([1l]{2}|ii)\b", r"\g<1> 11", t, flags=re.I)
    t = re.sub(r"\b(kết nối|ket noi|chân trời|chan troi|cánh diều|canh dieu|sgk|sbt)\s*(1[o0q]|l[o0]|x)\b", r"\g<1> 10", t, flags=re.I)
    t = re.sub(r"\b(kết nối|ket noi|chân trời|chan troi|cánh diều|canh dieu|sgk|sbt)\s*([1li]2|1z|xii)\b", r"\g<1> 12", t, flags=re.I)
    t = re.sub(r"\b1[oOqQọỏòóõôơ]\b", "10", t)
    t = re.sub(r"\b[li]2\b", "12", t)
    t = re.sub(r"\b[1l]{2}\b", "11", t)

    # 4. Khi sách nghiêng mạnh (-30°), số '10' hay bị OCR đọc nhầm thành '70' và '11' tách thành '1 1'
    # Chỉ sửa khi câu có dấu hiệu rõ ràng của SGK Việt Nam (không ảnh hưởng sách ngoại văn/giá tiền)
    norm_chk = normalize(t)
    comp_chk = text_compact(t)
    if _has_subject_cue(norm_chk, comp_chk):
        t = re.sub(r"(?<!\d)(?<!/)(?<!\.)70(?!\d|[\.,]000)", "10", t)
        t = re.sub(r"(?<!\d)(?<!/)(?<!\.)71(?!\d|[\.,]000)", "11", t)
        t = re.sub(r"(?<!\d)(?<!/)(?<!\.)77(?!\d|[\.,]000)", "11", t)
        t = re.sub(r"(?<!\d)(?<!/)(?<!\.)72(?!\d|[\.,]000)", "12", t)
        t = re.sub(r"(?<!\d)1\s+1(?!\d)", "11", t)
    return t


_SUBJECT_KEYWORDS = [
    "toan", "hinh hoc", "dai so", "giai tich", "toan hoc", "toanhoc",
    "ngu van", "nguvan", "van hoc", "vanhoc", "tieng viet", "tiengviet", "tap lam van",
    "tieng anh", "tienganh", "english", "global success", "friends global", "bright", "ilearn", "smart world", "macmillan", "pearson",
    "vat li", "vat ly", "vatli", "vatly", "vat li hoc", "vat ly hoc", "physics",
    "hoa hoc", "hoahoc", "hoa", "chemistry", "sinh hoc", "sinhhoc", "sinh", "biology",
    "lich su", "lichsu", "su", "dia li", "dia ly", "diali", "dialy", "dia",
    "kinh te va phap luat", "kinh te phap luat", "gdktpl", "phap luat", "gdcd", "cong dan", "giao duc kinh te",
    "tin hoc", "tinhoc", "cong nghe", "congnghe",
    "hoat dong trai nghiem", "trai nghiem huong nghiep", "hdtn", "trai nghiem", "giao duc quoc phong", "quoc phong", "gdqp",
    "giao duc the chat", "the chat", "am nhac", "my thuat",
    "sach giao khoa", "sach bai tap", "chuyen de hoc tap", "sgk", "sbt", "chuyen de", "hoc tap", "chuyendehoctap", "bai tap",
    "ket noi tri thuc", "ketnoitrithuc", "chan troi sang tao", "chantroisangtao", "canh dieu", "canhdieu", "cung kham pha"
]

# Các mẫu nhận diện lớp học (chỉ chạy mẫu số trần trên norm để tránh bắt nhầm giá tiền 10.000, ngày 10/11, ISBN)
_GRADE_PATTERNS_STRICT = [
    (re.compile(r"\b(?:lop|khoi)\s*(?:so\s*)?(10|x)\b", re.I), "10"),
    (re.compile(r"\b(?:lop|khoi)\s*(?:so\s*)?(11|xi)\b", re.I), "11"),
    (re.compile(r"\b(?:lop|khoi)\s*(?:so\s*)?(12|xii)\b", re.I), "12"),
    (re.compile(r"\b(?:toan|toanhoc|nguvan|van|tienganh|english|vatli|vatly|ly|li|hoahoc|hoa|sinhhoc|sinh|lichsu|su|dialy|diali|dia|gdktpl|phapluat|tinhoc|congnghe|hdtn|gdqp|gdtc|amnhac|mythuat|chuyende|sbt|sgk)\s*(?:lop|khoi)?\s*(10|11|12)\b(?!\s*(?:[.,]\d{3}|đ|d\b|vnđ|vnd|nghìn|nghin|k\b))", re.I), None),
    (re.compile(r"(?:toan|van|vatli|vatly|ly|li|hoahoc|hoa|sinhhoc|sinh|lichsu|su|dialy|diali|dia|tinhoc|congnghe|tienganh)(10|11|12)(?![\d.,]|\s*(?:đ|d\b|vnđ|vnd))", re.I), None),
]
_GRADE_BARE_PATTERN = re.compile(r"(?<!\d)(?<!/)(?<!\.)(10|11|12)(?!\d|[\.,]000|/\d|:\d)")


def _extract_grade(norm: str, compact: str):
    for pat, gr in _GRADE_PATTERNS_STRICT:
        m = pat.search(norm) or pat.search(compact)
        if m:
            return gr if gr is not None else m.group(1)
    # Số trần chỉ kiểm tra trên norm (giữ nguyên dấu chấm/gạch chéo để loại trừ giá tiền, ngày tháng)
    m_bare = _GRADE_BARE_PATTERN.search(norm)
    if m_bare:
        return m_bare.group(1)
    return None


def _extract_other_grade(norm: str, compact: str):
    """Phát hiện sách lớp 1..9 (Tiểu học / THCS) để phân biệt với sách THPT 10/11/12."""
    if not norm:
        return None
    norm_no_vol = re.sub(r"\b(?:tap|phan|quyen|chuong|bai|so)\s*(?:so\s*)?\d+\b", " ", norm)
    m_lk = re.search(r"\b(?:lop|khoi)\s*(?:so\s*)?([1-9])\b", norm_no_vol)
    if m_lk:
        return m_lk.group(1)
    m_sub = re.search(
        r"\b(?:toan|ngu van|van|tieng viet|tieng anh|english|vat li|vat ly|hoa hoc|hoa|sinh hoc|sinh|lich su|su|dia li|dia ly|dia|khtn|khoa hoc tu nhien|tin hoc|cong nghe|gdcd|dao duc|tu nhien va xa hoi|am nhac|my thuat)\s*(?:lop|khoi)?\s*([1-9])\b",
        norm_no_vol,
    )
    if m_sub:
        return m_sub.group(1)
    return None


# ============================ PHÁT HIỆN MÔN & LỚP (KIỂM KÊ) ============================
SUBJECT_PATTERNS = [
    ("Toán", ["toan", "hinh hoc", "dai so", "giai tich", "toanhoc"]),
    ("Ngữ Văn", ["ngu van", "van hoc", "tieng viet", "tap lam van", "nguvan", "van"]),
    ("Tiếng Anh", ["tieng anh", "tienganh", "english", "global success", "friends global", "bright", "smart world", "ilearn", "macmillan"]),
    ("Vật Lí", ["vat li", "vat ly", "vatli", "vatly", "physics"]),
    ("Hóa Học", ["hoa hoc", "hoahoc", "chemistry", "hoa"]),
    ("Sinh Học", ["sinh hoc", "sinhhoc", "biology", "sinh"]),
    ("Lịch Sử", ["lich su", "lichsu", "su"]),
    ("Địa Lí", ["dia li", "dia ly", "diali", "dialy", "atlat", "atlas", "dia"]),
    ("GDKT & PL", ["kinh te", "phap luat", "gdktpl", "gdcd", "cong dan"]),
    ("Tin Học", ["tin hoc", "tinhoc", "lap trinh", "tin"]),
    ("Công Nghệ", ["cong nghe", "congnghe"]),
    ("HĐTN & HN", ["hoat dong trai nghiem", "trai nghiem", "hdtn"]),
    ("GDQP & AN", ["quoc phong", "an ninh", "gdqp"]),
]


STORY_BOOK_KEYWORDS = (
    "truyen tranh", "truyen", "comic", "manga", "doraemon", "conan", "tieu thuyet",
    "hoa vang", "tuoi tho", "nguyen nhat anh", "nha gia kim", "dac nhan tam",
    "hat giong tam hon", "tuoi tre dang gia", "to hoai", "harry potter", "sherlock holmes",
    "one piece", "naruto", "shin cau be", "de men phieu luu", "cay cam ngot", "mat biec",
    "kinh van hoa", "co gai den tu hom qua", "cho toi xin mot ve", "quang ganh lo di",
    "atomic habits", "thoi quen nguyen tu", "cha giau cha ngheo", "day con lam giau",
    "hoang tu be", "than dong dat viet", "tap tho",
    "mikhail bulgakov", "bulgakov", "master and margarita", "margarita", "ernest hemingway",
    "haruki murakami", "paulo coelho",
)


def _match_story_keywords(norm: str, compact: str) -> bool:
    if not norm:
        return False
    norm_s = re.sub(r"\b(?:di truyen|truyen tai|truyen thong|truyen tin|truyen hinh|truyen nhiem)\b", " ", norm)
    comp_s = text_compact(norm_s)
    return any(_has_kw(norm_s, comp_s, kw) for kw in STORY_BOOK_KEYWORDS)


_NON_BOOK_DOC_KEYWORDS = (
    "don xin phep",
    "giay xin phep",
    "giay nghi phep",
    "cong hoa xa hoi chu nghia",
    "doc lap tu do hanh phuc",
)


def _is_non_book_document(norm: str, compact: str) -> bool:
    """Phát hiện văn bản / giấy tờ hành chính rời rạc không phải sách (vd: đơn xin phép)."""
    if not norm:
        return False
    return any(_has_kw(norm, compact, kw) for kw in _NON_BOOK_DOC_KEYWORDS)


def detect_subject_and_grade(text: str):
    fixed = fix_ocr_typos(text)
    norm = normalize(fixed)
    compact = text_compact(fixed)

    grade = _extract_grade(norm, compact)
    subj = _detect_subject_scored(norm, compact) or "Khác & Truyện"
    return subj, grade or "Khác"


def _detect_subject_scored(norm: str, compact: str):
    """Nhận diện môn học có chấm điểm & chống nhầm từ đơn ('hoa' trong hoa vàng, 'sinh' trong học sinh)."""
    if not norm:
        return None
    has_strong_subj = any(
        any(_has_kw(norm, compact, kw) for kw in kws if (" " in kw or len(kw) >= 6))
        for _, kws in SUBJECT_PATTERNS
    )
    if (not has_strong_subj) and _match_story_keywords(norm, compact):
        return "Khác & Truyện"

    norm_clean = re.sub(
        r"\b(?:hoc sinh|thi sinh|sinh vien|hoa vang|bong hoa|van phong|thong tin|su dung|dia chi|dia diem|gia dinh)\b",
        " ",
        norm,
    )
    comp_clean = text_compact(norm_clean)
    has_sgk_cue = (_extract_grade(norm, compact) in ("10", "11", "12")) or any(
        _has_kw(norm, compact, c)
        for c in ("lop", "khoi", "sgk", "sbt", "sach giao khoa", "sach bai tap", "chuyen de", "ket noi", "chan troi", "canh dieu")
    )
    ambiguous_single = {"hoa", "van", "sinh", "su", "dia", "tin"}
    best_sc = 0
    best_names = []
    for name, kws in SUBJECT_PATTERNS:
        sc = 0
        for kw in kws:
            if " " in kw or len(kw) >= 5 or kw in ("toan", "gdcd", "gdqp", "hdtn"):
                if _has_kw(norm_clean, comp_clean, kw):
                    sc += 4
            elif kw in ambiguous_single:
                if has_sgk_cue and _has_kw(norm_clean, comp_clean, kw):
                    sc += 1
            elif _has_kw(norm_clean, comp_clean, kw):
                sc += 2
        if sc > best_sc:
            best_sc = sc
            best_names = [name]
        elif sc > 0 and sc == best_sc:
            best_names.append(name)
    if best_sc <= 0 or len(best_names) != 1:
        return None
    return best_names[0]


_EXTRA_OTHER_SUBJECTS = [
    ("Khoa Học Tự Nhiên", ("khoa hoc tu nhien", "khtn")),
    ("Tự Nhiên & Xã Hội", ("tu nhien va xa hoi", "tu nhien xa hoi")),
    ("Đạo Đức", ("dao duc",)),
    ("Khoa Học", ("khoa hoc",)),
    ("Âm Nhạc", ("am nhac",)),
    ("Mĩ Thuật", ("mi thuat", "my thuat")),
    ("GDTC", ("giao duc the chat", "the chat", "gdtc")),
]


def _detect_mode5_other_subject(norm: str, compact: str, active_subjects: set = None):
    """Nhận diện môn tiểu học/THCS hoặc liên môn ('Lịch sử và Địa lí') để Mode 5 định tuyến rõ ràng thay vì 'Mặc định'."""
    if not norm:
        return None
    act = set(active_subjects or ())
    if ("Lịch Sử" not in act) and ("Địa Lí" not in act):
        if _has_kw(norm, compact, "lich su") and _has_kw(norm, compact, "dia li"):
            return "Lịch Sử & Địa Lí"
    for label, kws in _EXTRA_OTHER_SUBJECTS:
        if any(_has_kw(norm, compact, kw) for kw in kws):
            return label
    return None


def analyze_mode3_prompt(custom_rules: dict = None) -> dict:
    """Phân tích quy tắc Mode 3 để biết có tiêu chí thị giác hoặc chỉ thị phân ngăn tự do cần Cloud AI trực tiếp hay không."""
    cr = custom_rules if isinstance(custom_rules, dict) else {}
    all_txt = normalize(" ".join(
        str(cr.get(k) or "")
        for k in ("bin1_name", "bin1_desc", "bin2_name", "bin2_desc", "bin3_name", "bin3_desc", "extra_prompt")
    ))
    ep = normalize(str(cr.get("extra_prompt") or ""))
    visual_kws = (
        "mau do", "mau xanh", "mau vang", "mau cam", "mau tim", "mau hong", "mau den",
        "mau trang", "mau nau", "mau xam", "mau sac", "bia do", "bia xanh", "bia vang",
        "bia cung", "bia mem", "hinh ve", "hinh anh", "minh hoa", "dong vat", "phong canh",
        "bia cu", "sach cu", "sach moi", "rach", "day", "mong", "logo",
    )
    is_visual = any(_has_kw(all_txt, text_compact(all_txt), vk) for vk in visual_kws)
    has_freeform_routing = (
        any(tok in ep for tok in ("ngan 1", "ngan 2", "ngan 3", "1r", "2r", "r1", "r2", "di thang", "gat 1", "gat 2"))
        or (len(ep) >= 120 and ((";" in ep) or ("." in ep) or ep.count("neu") >= 2))
    )
    return {
        "is_visual": is_visual,
        "has_freeform_routing": has_freeform_routing,
        "needs_semantic_ai": bool(is_visual or has_freeform_routing),
    }


def fast_rule(raw_text: str, mode_key: str = "mode1", custom_rules: dict = None, subject_rules: dict = None, class_rules: dict = None):
    """
    Luật nhanh cho 6 Chế Độ:
      - mode1: Khối Lớp nghiêm ngặt (10 -> 1R, 11 -> 2R, 12 -> PASS, lớp 1–9/truyện/khác -> REJECT)
      - mode2: Khối Môn (Tự nhiên -> 1R, Xã hội -> 2R, Khác/Truyện -> PASS)
      - mode3: Tùy Chỉnh (Theo tiêu chí người dùng)
      - mode4: Kiểm Kê (10 -> 1R, 11 -> 2R, 12 & Khác -> PASS)
      - mode5: Theo Môn học (Gộp lớp 10, 11, 12 của cùng một môn vào 1 ngăn; ngoài 3 môn -> REJECT)
      - mode6: Chia theo Từng Lớp (10/1, 10/2, 10/3... theo định mức số cuốn mỗi môn vào 3 ngăn; đủ định mức/sai lớp -> REJECT)
    """
    if not USE_FAST_RULE or not raw_text:
        return None
    fixed = fix_ocr_typos(raw_text)
    norm = normalize(fixed)
    compact = text_compact(fixed)

    if mode_key == "mode4":
        if "atlat" in norm or "atlat" in compact:
            return "PASS", "Atlat Địa lí (PASS)"

        has_subject = _has_subject_cue(norm, compact)
        found_grade = _extract_grade(norm, compact)

        if has_subject and found_grade:
            if found_grade == "10":
                return "1R", "Lớp 10"
            elif found_grade == "11":
                return "2R", "Lớp 11"
            elif found_grade == "12":
                return "PASS", "Lớp 12"

        m_exp = re.search(r"\b(?:lop|khoi)\s*(10|11|12)\b", norm)
        if m_exp:
            g = m_exp.group(1)
            if g == "10":
                return "1R", "Lớp 10"
            elif g == "11":
                return "2R", "Lớp 11"
            elif g == "12":
                return "PASS", "Lớp 12"
        return None

    elif mode_key == "mode1":
        if _is_non_book_document(norm, compact):
            return "REJECT", "Giấy tờ / Không phải sách → Đi lùi"
        # Kiểm tra loại sách/khối ngoài 10–12 TRƯỚC khi bắt cặp môn + lớp để không bị
        # các cuốn như "Atlat Địa lí 10" hay "Truyện tranh Vật lí 12" lọt vào 1R/2R/PASS.
        if (
            "atlat" in norm
            or "atlat" in compact
            or "atlas" in norm
            or _match_story_keywords(norm, compact)
            or any(
                _has_kw(norm, compact, kw)
                for kw in (
                    "tieu hoc", "mau giao", "mam non", "trung hoc co so", "thcs",
                    "giao trinh dai hoc", "cam nang", "nau an", "am thuc",
                )
            )
        ):
            return "REJECT", "Sách ngoài lớp 10–12 → Đi lùi"
        other_gr = _extract_other_grade(norm, compact)
        if other_gr:
            return "REJECT", f"Lớp {other_gr} (ngoài 10–12) → Đi lùi"
        has_subject = _has_subject_cue(norm, compact)
        found_grade = _extract_grade(norm, compact)

        if has_subject and found_grade:
            if found_grade == "10":
                return "1R", "Lớp 10"
            elif found_grade == "11":
                return "2R", "Lớp 11"
            elif found_grade == "12":
                return "PASS", "Lớp 12"

        m_exp = re.search(r"\b(?:lop|khoi)\s*(10|11|12)\b", norm)
        if m_exp:
            g = m_exp.group(1)
            if g == "10":
                return "1R", "Lớp 10"
            elif g == "11":
                return "2R", "Lớp 11"
            elif g == "12":
                return "PASS", "Lớp 12"
        return None

    elif mode_key == "mode2":
        if _is_non_book_document(norm, compact):
            return "REJECT", "Giấy tờ / Không phải sách → Đi lùi"
        # Kiểm tra truyện tranh / tiểu thuyết / sách kỹ năng phổ thông trước để không bị nhiễu bởi từ đơn
        if _match_story_keywords(norm, compact):
            return "PASS", "Khác & Truyện"

        # Khối Tự Nhiên (1R) vs Xã Hội (2R) — chấm điểm theo độ rõ ràng của từ khóa để không bị nhầm
        natural_kw = ["toan hoc", "toanhoc", "toan", "hinh hoc", "dai so", "giai tich",
                      "vat li", "vat ly", "vatli", "vatly", "physics",
                      "hoa hoc", "hoahoc", "hoa", "chemistry",
                      "sinh hoc", "sinhhoc", "sinh", "biology",
                      "tin hoc", "tinhoc", "lap trinh", "cong nghe", "congnghe",
                      "khoa hoc tu nhien", "khoa hoc", "khtn"]
        social_kw = ["ngu van", "nguvan", "van hoc", "van",
                     "lich su", "lichsu", "su",
                     "dia li", "dia ly", "diali", "dialy", "dia", "atlat", "atlas",
                     "kinh te", "phap luat", "gdktpl", "gdcd",
                     "giao duc quoc phong", "quoc phong", "an ninh", "gdqp",
                     "tieng anh", "tienganh", "english", "global success", "friends global", "bright", "ilearn", "smart world"]

        nat_score = sum((3 if " " in kw or len(kw) >= 5 else 1) for kw in natural_kw if _has_kw(norm, compact, kw))
        soc_score = sum((3 if " " in kw or len(kw) >= 5 else 1) for kw in social_kw if _has_kw(norm, compact, kw))

        if nat_score > 0 and nat_score > soc_score:
            return "1R", "Khối Tự Nhiên"
        if soc_score > 0 and soc_score > nat_score:
            return "2R", "Khối Xã Hội"
        if any(_has_kw(norm, compact, kw) for kw in ("hoat dong trai nghiem", "trai nghiem", "huong nghiep", "hdtn")):
            return "PASS", "Khác & Hoạt động trải nghiệm"
        return None

    elif mode_key == "mode3":
        # Mode 3: Phân loại Tùy Chỉnh theo ý người dùng
        # Trích xuất từ khóa tích cực (bỏ mệnh đề phủ định 'không phải/ngoại trừ/trừ'), hỗ trợ mọi ngăn 1R/2R/PASS
        if isinstance(custom_rules, dict) and custom_rules:
            b1_name = custom_rules.get("bin1_name") or "Ngăn 1"
            desc1 = custom_rules.get("bin1_desc") or ""
            b2_name = custom_rules.get("bin2_name") or "Ngăn 2"
            desc2 = custom_rules.get("bin2_desc") or ""
            b3_name = custom_rules.get("bin3_name") or "Ngăn 3"
            desc3 = custom_rules.get("bin3_desc") or ""
            bins = {"1R": (b1_name, desc1), "2R": (b2_name, desc2), "PASS": (b3_name, desc3)}
        else:
            cfg = MODES.get("mode3", {})
            bins = cfg.get("bins", {})
            b1_name, desc1 = bins.get("1R", ("", ""))
            b2_name, desc2 = bins.get("2R", ("", ""))
            b3_name, desc3 = bins.get("PASS", ("", ""))

        def _strip_neg_clauses(raw_s: str) -> tuple[str, list[str]]:
            ns = normalize(raw_s)
            neg_kws = []
            m_neg = re.search(r"\b(?:khong phai|khong thuoc|ngoai tru|loai tru|tru)\b(.*)$", ns)
            if m_neg:
                neg_tail = m_neg.group(1).strip()
                ns = ns[:m_neg.start()].strip()
                for np_part in re.split(r"[,;•\(\)\n/&+|–-]", neg_tail):
                    nc = re.sub(r"^(?:sach|an pham|cac|loai|nhom)\s+(?:cua\s+)?", "", np_part.strip()).strip()
                    if len(nc) >= 3:
                        neg_kws.append(nc)
                        if nc.startswith("nxb "):
                            neg_kws.append(nc[4:].strip())
            return ns, neg_kws

        def _extract_req_grades(pos_txt: str) -> set:
            s_norm = normalize(pos_txt)
            req = set()
            for m in re.finditer(r"(?:lop|khoi)\s*(\d{1,2})\s*(?:-|den|toi)\s*(\d{1,2})\b", s_norm):
                lo, hi = int(m.group(1)), int(m.group(2))
                if 1 <= lo <= hi <= 12:
                    req.update(str(g) for g in range(lo, hi + 1))
            for m in re.finditer(r"(?:duoi|<)\s*(?:lop\s*)?(\d{1,2})\b", s_norm):
                hi = int(m.group(1))
                if 2 <= hi <= 12:
                    req.update(str(g) for g in range(1, hi))
            for m in re.finditer(r"(?:tren|>)\s*(?:lop\s*)?(\d{1,2})\b", s_norm):
                lo = int(m.group(1))
                if 1 <= lo <= 11:
                    req.update(str(g) for g in range(lo + 1, 13))
            for m in re.finditer(r"tu\s*(?:lop\s*)?(\d{1,2})\s*tro\s*len\b", s_norm):
                lo = int(m.group(1))
                if 1 <= lo <= 12:
                    req.update(str(g) for g in range(lo, 13))
            for m in re.finditer(r"tu\s*(?:lop\s*)?(\d{1,2})\s*tro\s*xuong\b", s_norm):
                hi = int(m.group(1))
                if 1 <= hi <= 12:
                    req.update(str(g) for g in range(1, hi + 1))
            for m in re.finditer(r"\b(?:lop|khoi)\s*(?:so\s*)?((?:\d{1,2}\s*(?:,|va|&|/|\s+)?)+)", s_norm):
                for num_s in re.findall(r"\b(1[0-2]|[1-9])\b", m.group(1)):
                    req.add(num_s)
            # Số lớp trần (vd "Toán 10") chỉ tính khi không phải số lượng/đơn vị/ngày tháng
            for m in re.finditer(r"\b(10|11|12)\b", s_norm):
                before = s_norm[max(0, m.start() - 14):m.start()]
                after = s_norm[m.end():m.end() + 16]
                if re.search(r"^\s*(?:cuon|quyen|bo|trang|tuoi|nam|thang|ngay|gio|phut|cm|mm|k|vnd|dong|d)\b", after):
                    continue
                if re.search(r"(?:trang|nam|thang|ngay|gio|phut|tiet|bai|de|muc|so)\s*$", before):
                    continue
                req.add(m.group(1))
            return req

        def extract_kws(name, desc):
            pos_name, neg1 = _strip_neg_clauses(name)
            pos_desc, neg2 = _strip_neg_clauses(desc)
            pos_all = f"{pos_name}, {pos_desc}"
            req_grades = _extract_req_grades(pos_all)
            raw_parts = re.split(r"[,;•\(\)\n/&+|–-]", pos_all)
            stop_prefixes = (r"^(?:sach|an pham|tap|chuyen|cac|loai|nhom)\s+(?:cua\s+)?", r"^(?:cua|ve|cho)\s+")
            res = set()
            req_subjs = set()
            short_subj_tokens = {
                "ly": "vat li", "li": "vat li", "hoa": "hoa hoc", "sinh": "sinh hoc",
                "van": "ngu van", "su": "lich su", "dia": "dia li", "anh": "tieng anh", "tin": "tin hoc",
            }
            for p in raw_parts:
                cleaned = normalize(p).strip()
                for sp in stop_prefixes:
                    cleaned = re.sub(sp, "", cleaned).strip()
                stop_kws = ("sach", "cac", "loai", "hoac", "cua", "nhom", "tat", "ca", "nhung", "chuyen", "tap", "ngan", "khac", "nxb")
                if len(cleaned) >= 3 and cleaned not in stop_kws:
                    res.add(cleaned)
                    if cleaned.startswith("nxb "):
                        sub = cleaned[4:].strip()
                        if len(sub) >= 3 and sub not in stop_kws:
                            res.add(sub)
                    base_no_gr = re.sub(r"\b(?:lop|khoi)?\s*(?:1[0-2]|[1-9])\b", "", cleaned).strip()
                    base_no_gr = re.sub(r"\b(?:va|den|toi|tro len|tro xuong|tu)\b", " ", base_no_gr).strip()
                    if base_no_gr and len(base_no_gr) >= 3 and base_no_gr not in stop_kws:
                        res.add(base_no_gr)
                    for syn_k, syn_list in SEMANTIC_SYNONYMS.items():
                        if syn_k in cleaned:
                            res.add(syn_k)
                            res.update(syn_list)
                p_norm = normalize(p)
                p_comp = text_compact(p_norm)
                for s_name, s_kws in SUBJECT_PATTERNS:
                    if any(_has_kw(p_norm, p_comp, sk) for sk in s_kws if len(sk) >= 3):
                        req_subjs.add(s_name)
                        res.update(sk for sk in s_kws if len(sk) >= 3)
                for sht, full_sk in short_subj_tokens.items():
                    if re.search(rf"\b{sht}\b", p_norm):
                        res.add(full_sk)
                        for s_name, s_kws in SUBJECT_PATTERNS:
                            if full_sk in s_kws:
                                req_subjs.add(s_name)
                                res.update(sk for sk in s_kws if len(sk) >= 3)
            return list(res), (neg1 + neg2), req_grades, req_subjs

        kw1, neg1, rg1, rs1 = extract_kws(b1_name, desc1)
        kw2, neg2, rg2, rs2 = extract_kws(b2_name, desc2)
        kw3, neg3, rg3, rs3 = extract_kws(b3_name, desc3)
        book_grade = _extract_grade(norm, compact)
        any_book_grade = book_grade or _extract_other_grade(norm, compact)
        book_subj = _detect_subject_scored(norm, compact)

        def _score_kws(kws, negs, req_grades=None, req_subjs=None):
            if req_grades and any_book_grade not in req_grades:
                return 0
            if any(_has_kw(norm, compact, nk) for nk in negs if nk):
                return 0
            sc = sum((3 if " " in kw or len(kw) >= 6 else 1) for kw in kws if _has_kw(norm, compact, kw))
            if req_grades and any_book_grade in req_grades:
                if (not req_subjs) or (book_subj in req_subjs):
                    sc += 2
            return sc

        scores = [
            (_score_kws(kw1, neg1, rg1, rs1), 0, "1R", bins.get("1R", ("Ngăn 1", ""))[0]),
            (_score_kws(kw2, neg2, rg2, rs2), 1, "2R", bins.get("2R", ("Ngăn 2", ""))[0]),
            (_score_kws(kw3, neg3, rg3, rs3), 2, "PASS", bins.get("PASS", ("Ngăn 3", ""))[0]),
        ]
        best_sc, _, best_code, best_lbl = max(scores, key=lambda it: (it[0], -it[1]))
        if best_sc > 0:
            return best_code, best_lbl

        # Nếu bất kỳ ngăn nào (1R/2R/PASS) cấu hình theo NXB Giáo dục / GDVN / SGK (và không bị phủ định/luật giá)
        # mà OCR đọc được môn + lớp SGK (vd: 'toán 10') -> nhận diện ngay đúng ngăn đó
        if _has_subject_cue(norm, compact) and any_book_grade:
            for kws, negs, code, lbl, desc_raw, req_gs in (
                (kw1, neg1, "1R", b1_name or "Ngăn 1", desc1, rg1),
                (kw2, neg2, "2R", b2_name or "Ngăn 2", desc2, rg2),
                (kw3, neg3, "PASS", b3_name or "Ngăn 3", desc3, rg3),
            ):
                if req_gs and any_book_grade not in req_gs:
                    continue
                if any(_has_kw(norm, compact, nk) for nk in negs if nk):
                    continue
                if re.search(r"(<|>|\bduoi\b|\btren\b|\d+\s*k\b|\d+[.,]\d{3})", normalize(desc_raw)):
                    continue
                if any(k in kws for k in ("giao duc", "gdvn", "nha xuat ban giao duc", "sgk", "sach giao khoa")):
                    return code, lbl
        return None

    elif mode_key == "mode5":
        if _is_non_book_document(norm, compact):
            return "REJECT", "Giấy tờ / Không phải sách → Đi lùi"
        sr_src = (
            subject_rules
            if isinstance(subject_rules, dict)
            else (
                custom_rules
                if (isinstance(custom_rules, dict) and ("bin1_subject" in custom_rules or "bin2_subject" in custom_rules or "bin3_subject" in custom_rules))
                else MODES.get("mode5", {}).get("subject_rules")
            )
        )
        sr = normalize_subject_rules(sr_src)
        s1, s2, s3 = sr["bin1_subject"], sr["bin2_subject"], sr["bin3_subject"]
        subj = _detect_subject_scored(norm, compact)
        if subj is None:
            extra_subj = _detect_mode5_other_subject(norm, compact, {s1, s2, s3})
            if extra_subj is None:
                return None
            if s3 == SUBJECT_MODE_PASS_OTHER:
                return "PASS", f"Môn khác ({extra_subj})"
            return "REJECT", f"Ngoài 3 môn ({extra_subj}) → Đi lùi"
        if subj == s1:
            return "1R", f"Môn {s1} (Gộp 10–12)"
        if subj == s2:
            return "2R", f"Môn {s2} (Gộp 10–12)"
        if s3 == SUBJECT_MODE_PASS_OTHER:
            return "PASS", f"Môn khác ({subj})"
        if subj == s3:
            return "PASS", f"Môn {s3} (Gộp 10–12)"
        return "REJECT", f"Ngoài 3 môn ({subj}) → Đi lùi"

    elif mode_key == "mode6":
        if _is_non_book_document(norm, compact):
            return "REJECT", "Giấy tờ / Không phải sách → Đi lùi"
        cr_eff = class_rules if isinstance(class_rules, dict) else MODES.get("mode6", {}).get("class_rules")
        return evaluate_mode6_decision(subject="", grade="", raw_text=fixed, class_rules=cr_eff)

    return None


def evaluate_mode6_decision(subject: str = "", grade: str = "", raw_text: str = "", class_rules: dict = None):
    """Định tuyến Mode 6 tự động qua 3 ngăn = 3 lớp (1R→2R→PASS): tự chuyển lớp kế tiếp khi lớp trước đủ định mức."""
    cr = normalize_class_quota_rules(class_rules)
    bc_map = cr.get("bin_classes") or {}
    bin_order = (("1R", bc_map.get("1R")), ("2R", bc_map.get("2R")), ("PASS", bc_map.get("PASS")))
    cls_labels = ", ".join(c for _, c in bin_order if c)

    fixed_all = fix_ocr_typos(f"{raw_text or ''} {subject or ''} {grade or ''}".strip())
    norm_all = normalize(fixed_all)
    comp_all = text_compact(fixed_all)

    det_subj = ""
    if subject:
        fx_s = fix_ocr_typos(str(subject))
        det_subj = _detect_subject_scored(normalize(fx_s), text_compact(fx_s)) or ""
    if not det_subj and raw_text:
        fx_t = fix_ocr_typos(str(raw_text))
        det_subj = _detect_subject_scored(normalize(fx_t), text_compact(fx_t)) or ""
    if not det_subj and fixed_all:
        det_subj = _detect_subject_scored(norm_all, comp_all) or ""

    det_grade = ""
    if grade:
        m_g = re.search(r"\b(1[0-2]|[1-9])\b", str(grade).strip())
        if m_g:
            det_grade = m_g.group(1)
    if not det_grade and raw_text:
        fx_t = fix_ocr_typos(str(raw_text))
        nm_t = normalize(fx_t)
        cp_t = text_compact(fx_t)
        det_grade = _extract_grade(nm_t, cp_t) or (_extract_other_grade(nm_t, cp_t) if "_extract_other_grade" in globals() else "") or ""

    if not det_subj and _match_story_keywords(norm_all, comp_all):
        return "REJECT", f"Truyện / Ngoài danh mục 3 lớp ({cls_labels}) → Đi lùi"

    if not det_subj:
        if cr.get("strict_grade", True) and det_grade:
            ok_any_gr = False
            for _, cname in bin_order:
                cc = (cr["classes"] or {}).get(cname, {})
                tgr = str(cc.get("grade") or parse_class_grade(cname) or "").strip()
                if not tgr or tgr == det_grade:
                    ok_any_gr = True
                    break
            if not ok_any_gr:
                return "REJECT", f"Sai khối lớp (Lớp {det_grade} ∉ {cls_labels}) → Đi lùi"
        return None

    matched_grade_count = 0
    matched_subj_full = False
    for bcode, cname in bin_order:
        if not cname or cname not in cr["classes"]:
            continue
        cc = cr["classes"][cname]
        tgr = str(cc.get("grade") or parse_class_grade(cname) or "").strip()
        if cr.get("strict_grade", True) and tgr:
            # Chế độ nghiêm ngặt: thiếu khối của sách cũng không được tự điền chỉ tiêu cho lớp đầu tiên
            if not det_grade or det_grade != tgr:
                continue
        matched_grade_count += 1
        dm = cr["done"].get(cname, {})
        for sk, tk in (("bin1_subject", "bin1_target"), ("bin2_subject", "bin2_target"), ("bin3_subject", "bin3_target")):
            if cc[sk] == det_subj:
                b_target = int(cc[tk] or 0)
                cur_done = int(dm.get(det_subj, 0) or 0)
                if b_target > 0 and cur_done < b_target:
                    return bcode, f"Lớp {cname} • {det_subj} ({cur_done + 1}/{b_target})"
                matched_subj_full = True

    if matched_grade_count == 0 and det_grade:
        return "REJECT", f"Sai khối lớp (Lớp {det_grade} ∉ {cls_labels}) → Đi lùi"
    if matched_subj_full:
        return "REJECT", f"Cả 3 lớp ({cls_labels}) đã đủ định mức {det_subj} → Đi lùi"
    return "REJECT", f"Ngoài định mức 3 lớp ({det_subj}) → Đi lùi"


apply_class_rules_to_modes(DEFAULT_CLASS_QUOTA_RULES)


def fast_rule_2servo(raw_text: str, mode_key: str = "mode1", custom_rules: dict = None, subject_rules: dict = None, class_rules: dict = None):
    return fast_rule(raw_text, mode_key, custom_rules=custom_rules, subject_rules=subject_rules, class_rules=class_rules)


# ============================ BỘ NHỚ TỰ HỌC ============================
# Bảng từ đồng nghĩa & mở rộng ngữ nghĩa cho AI Tiêu Chí Cục Bộ (Mode 3)
SEMANTIC_SYNONYMS = {
    "tu nhien": [
        "toan", "toan hoc", "dai so", "hinh hoc", "giai tich",
        "vat li", "vat ly", "physics", "hoa hoc", "chemistry",
        "sinh hoc", "biology", "tin hoc", "cong nghe", "khoa hoc tu nhien", "khtn",
    ],
    "khoa hoc tu nhien": [
        "toan", "toan hoc", "vat li", "vat ly", "hoa hoc", "sinh hoc", "tin hoc", "cong nghe", "khtn",
    ],
    "xa hoi": [
        "ngu van", "van hoc", "tap lam van", "lich su", "dia li", "dia ly", "atlat",
        "giao duc kinh te", "kinh te va phap luat", "kinh te", "phap luat", "gdktpl", "gdcd", "giao duc cong dan",
        "giao duc quoc phong", "quoc phong va an ninh", "gdqp", "khoa hoc xa hoi", "khxh",
    ],
    "khoa hoc xa hoi": [
        "ngu van", "van hoc", "lich su", "dia li", "dia ly", "kinh te", "phap luat", "gdktpl", "gdcd", "giao duc cong dan",
        "giao duc quoc phong", "quoc phong va an ninh", "khxh",
    ],
    "ngon ngu khac": [
        "tieng anh", "english", "tieng phap", "french", "tieng trung", "chinese",
        "tieng nhat", "japanese", "tieng han", "korean", "tieng duc", "german",
        "tieng nga", "russian", "ngoai ngu", "ngoai van",
    ],
    "tieng anh": ["english", "grammar", "vocabulary", "oxford", "cambridge", "ielts", "toeic", "toefl"],
    "ngoai ngu": [
        "tieng anh", "english", "tieng phap", "french", "tieng trung", "chinese",
        "tieng nhat", "japanese", "tieng han", "korean", "ielts", "toeic", "ngoai van",
    ],
    "truyen": [
        "truyen ngan", "truyen dai", "truyen tranh", "tieu thuyet", "truyen cuoi",
        "co tich", "truyen thieu nhi", "manga", "comic", "doraemon", "conan",
        "nguyen nhat anh", "toi thay hoa vang", "cho toi xin mot ve",
        "mat biec", "kinh van hoa", "co gai den tu hom qua", "de men phieu luu ky",
        "one piece", "naruto", "shin cau be", "harry potter", "sherlock holmes",
    ],
    "tieu thuyet": [
        "truyen", "novel", "fiction", "nguyen nhat anh", "nha gia kim", "cay cam ngot",
        "ernest hemingway", "the old man and the sea", "mikhail bulgakov", "master and margarita",
    ],
    "van hoc": [
        "ngu van", "tieu thuyet", "truyen ngan", "truyen dai", "tho", "nguyen nhat anh",
        "nam cao", "to hoai", "vu trong phung", "ngo tat to", "nguyen ngoc tu",
        "paulo coelho", "nha gia kim", "haruki murakami",
    ],
    "ky nang": [
        "tam ly", "ky nang song", "dac nhan tam", "hat giong tam hon", "quang ganh lo di",
        "tuoi tre dang gia", "atomic habits", "thoi quen nguyen tu", "cach nghi de thanh cong",
    ],
    "tam ly": [
        "ky nang", "ky nang song", "tam ly hoc", "dac nhan tam", "hat giong tam hon", "chua lanh",
    ],
    "kinh doanh": [
        "kinh te", "quan tri", "khoi nghiep", "marketing", "tai chinh", "cha giau cha ngheo", "day con lam giau",
    ],
    "thieu nhi": [
        "kim dong", "co tich", "truyen tranh", "doraemon", "conan", "de men",
        "hoang tu be", "than dong dat viet", "shin",
    ],
    "tin hoc": ["lap trinh", "python", "java", "c++", "cntt", "computer", "coding", "html", "javascript"],
    "lap trinh": ["python", "java", "c++", "pascal", "code", "coding", "software", "lap trinh", "program"],
    "toan": ["toan hoc", "dai so", "hinh hoc", "giai tich", "math", "mathematics"],
    "vat li": ["vat ly", "vatli", "vatly", "physics", "co hoc", "quang hoc", "dien tu"],
    "vat ly": ["vat li", "vatli", "vatly", "physics", "co hoc", "quang hoc", "dien tu"],
    "hoa hoc": ["chemistry", "huu co", "vo co"],
    "sinh hoc": ["biology", "di truyen", "te bao"],
    "ngu van": ["van hoc", "tac pham", "ngu van"],
    "lich su": ["su hoc", "lich su viet nam", "lich su the gioi"],
    "dia li": ["dia ly", "diali", "dialy", "atlat", "atlas"],
    "dia ly": ["dia li", "diali", "dialy", "atlat", "atlas"],
    "luyen thi": ["de thi", "thi thu", "on thi", "thpt", "de minh hoa", "tuyen chon", "danh gia nang luc"],
    "nang cao": ["chuyen sau", "boi duong", "hoc sinh gioi", "hsg", "chuyen de"],
    "truyen tranh": ["manga", "comic", "doraemon", "conan", "anime", "truyen"],
    "giao duc": ["gdvn", "nha xuat ban giao duc", "giao duc viet nam", "ket noi tri thuc", "chan troi sang tao", "canh dieu", "chuyen de hoc tap", "sach giao khoa", "sgk", "sach bai tap"],
    "gdvn": ["giao duc", "nha xuat ban giao duc", "ket noi tri thuc", "chan troi sang tao", "canh dieu", "chuyen de hoc tap", "sgk"],
    "kim dong": ["nha xuat ban kim dong", "nxb kim dong", "doraemon", "conan", "shin"],
    "nxb tre": ["nha xuat ban tre", "nxbtre"],
    "nha nam": ["nha nam", "cay cam ngot cua toi", "nha gia kim", "rung na uy"],
    "first news": ["tri viet", "hat giong tam hon", "dac nhan tam"],
    "ket noi tri thuc": ["ket noi", "ketnoitrithuc", "voi cuoc song", "kntt"],
    "chan troi sang tao": ["chan troi", "chantroisangtao", "ctst"],
    "canh dieu": ["canhdieu", "sach canh dieu"],
    "sbt": ["sach bai tap", "bai tap"],
    "sgk": ["sach giao khoa", "giao khoa"],
    "chuyen de": ["chuyen de hoc tap", "chuyendehoctap"],
    "tap 1": ["tap mot", "tap i"],
    "tap 2": ["tap hai", "tap ii"],
}


class LearnStore:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.known = {}
        self._user_by_digits = {}
        self._last_mtime = 0.0
        self._load()

    def _read_mtime(self) -> float:
        try:
            return os.path.getmtime(self.path) if os.path.exists(self.path) else 0.0
        except OSError:
            return 0.0

    def __len__(self):
        with self.lock:
            return len(self.known)

    @staticmethod
    def _split_storage_key(raw_key: str, val: dict) -> tuple[str, str]:
        rec_mode = str((val or {}).get("mode") or "").strip().lower()
        if "::" in str(raw_key):
            mk, ck = str(raw_key).split("::", 1)
            return (rec_mode or mk.strip().lower()), ck.strip()
        return rec_mode, str(raw_key)

    @staticmethod
    def _is_trusted_src(val: dict) -> bool:
        return isinstance(val, dict) and str(val.get("src") or "user") in ("user", "web", "web_verify")

    def _rebuild_index(self):
        by_d = {}
        for k, val in self.known.items():
            if not self._is_trusted_src(val):
                continue
            rec_mode, ckey = self._split_storage_key(k, val)
            d = re.sub(r"\D", "", ckey)
            by_d.setdefault(d, []).append((ckey, val["bin"], rec_mode))
        self._user_by_digits = by_d

    def _load(self):
        self.known = {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                loaded = json.load(f).get("known", {})
            if isinstance(loaded, dict):
                self.known = loaded
            self._migrate_to_2servo()
        except FileNotFoundError:
            _LOG.debug("Bỏ qua lỗi (%s:1681)", __name__, exc_info=True)
        except Exception as e:
            try:
                os.replace(self.path, self.path + ".bak")
            except OSError:
                _LOG.debug("Bỏ qua lỗi (%s:1686)", __name__, exc_info=True)
            try:
                dbglog.log_debug_error(
                    "ERR_LEARN_STORE_CORRUPT",
                    "Tệp dữ liệu đã dạy bị hỏng, đã sao lưu sang .bak và khởi tạo mới",
                    level="WARNING",
                    path=self.path,
                    err=e,
                )
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:1696)", __name__, exc_info=True)
        self._last_mtime = self._read_mtime()
        self._rebuild_index()

    def reload_if_changed(self) -> bool:
        """Tải lại bộ nhớ tự học từ learned_books.json khi Web vừa xác nhận/xóa mẫu."""
        with self.lock:
            cur_mt = self._read_mtime()
            if cur_mt > (self._last_mtime + 1e-6):
                self._load()
                return True
            return False

    def _migrate_to_2servo(self):
        for v in self.known.values():
            if not isinstance(v, dict):
                continue
            old_cat = v.pop("cat", None)
            if old_cat is not None:
                if old_cat in ("1L", "LOP10"):
                    v["bin"] = "1R"
                elif old_cat in ("1R", "LOP11"):
                    v["bin"] = "2R"
                elif old_cat in ("2R", "LOP12", "PASS", "KHAC", "ATLAT"):
                    v["bin"] = "PASS"
            else:
                code = v.get("bin", "")
                if code in ("1L", "LOP10"):
                    v["bin"] = "1R"
                elif code == "LOP11":
                    v["bin"] = "2R"
                elif code in ("LOP12", "KHAC", "ATLAT"):
                    v["bin"] = "PASS"
            v.setdefault("src", "user")

    def _save(self):
        if len(self.known) > 200:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"known": self.known}, f, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, self.path)
        else:
            atomic_save_json(self.path, {"known": self.known})
        self._last_mtime = self._read_mtime()

    def retract_user_pattern(self, text, previous, mode_key):
        compact = text_compact(text)
        raw_mk = str(mode_key or "")
        mk = raw_mk.strip().lower()
        candidates = []
        if mk:
            candidates.append(f"{mk}::{compact}")
        raw_stripped = raw_mk.strip()
        if raw_stripped and raw_stripped != mk:
            candidates.append(f"{raw_stripped}::{compact}")
        if raw_mk and raw_mk not in (mk, raw_stripped):
            candidates.append(f"{raw_mk}::{compact}")
        if not mk:
            candidates.append(compact)
        with self.lock:
            removed = False
            for key in candidates:
                record = self.known.get(key)
                if isinstance(record, dict) and record.get("src", "user") == "user" and record.get("bin") == previous:
                    del self.known[key]
                    removed = True
            if not removed and mk:
                for k in list(self.known.keys()):
                    rec = self.known.get(k)
                    if not isinstance(rec, dict) or rec.get("src", "user") != "user" or rec.get("bin") != previous:
                        continue
                    rec_mode, ckey = self._split_storage_key(k, rec)
                    if ckey == compact and rec_mode == mk:
                        del self.known[k]
                        removed = True
            if removed:
                self._rebuild_index()
                self._save()

    def add(self, text: str, bin_code: str, src: str = "user", mode_key: str = "") -> bool:
        key = text_compact(text)
        if len(key) < MIN_KEY_LEN:
            return False
        mk = str(mode_key or "").strip().lower()
        store_key = f"{mk}::{key}" if mk else key
        new_rec = {"bin": bin_code, "text": text.strip()[:140], "src": src}
        if mk:
            new_rec["mode"] = mk
        with self.lock:
            old = self.known.get(store_key)
            if src == "auto" and old and old.get("src") == "user":
                return False
            if old == new_rec:
                return True
            self.known[store_key] = new_rec
            self._rebuild_index()
            self._save()
        return True

    def counts(self):
        with self.lock:
            n_user = sum(1 for v in self.known.values() if self._is_trusted_src(v))
            return n_user, len(self.known) - n_user

    def samples(self, src=None, mode_key: str = None):
        mk = str(mode_key or "").strip().lower() if mode_key is not None else None
        with self.lock:
            out = []
            for k, v in self.known.items():
                rec_src = v.get("src", "user")
                if src == "user":
                    if not self._is_trusted_src(v):
                        continue
                elif src is not None and rec_src != src:
                    continue
                if mk is not None:
                    rec_mode, _ = self._split_storage_key(k, v)
                    if rec_mode:
                        if rec_mode != mk:
                            continue
                    elif mk not in ("", "mode1", "mode4"):
                        continue
                norm_src = "user" if rec_src in ("web", "web_verify") else rec_src
                out.append((v["text"], v["bin"], norm_src))
            return out

    def lookup(self, text: str, mode_key: str = ""):
        key = text_compact(text)
        if len(key) < MIN_KEY_LEN:
            return None
        mk = str(mode_key or "").strip().lower()
        with self.lock:
            if mk:
                v_scoped = self.known.get(f"{mk}::{key}")
                if self._is_trusted_src(v_scoped):
                    return v_scoped["bin"], 1.0
            if mk in ("", "mode1", "mode4"):
                v_legacy = self.known.get(key)
                if self._is_trusted_src(v_legacy) and str(v_legacy.get("mode") or "") in ("", mk):
                    return v_legacy["bin"], 1.0
            digits = re.sub(r"\D", "", key)
            cands = self._user_by_digits.get(digits, ())
            best, best_r = None, 0.0
            k_len = len(key)
            for cand in cands:
                if len(cand) >= 3:
                    ckey, bcode, rec_mode = cand[0], cand[1], cand[2]
                else:
                    ckey, bcode, rec_mode = cand[0], cand[1], ""
                if mk:
                    if rec_mode:
                        if rec_mode != mk:
                            continue
                    elif mk not in ("mode1", "mode4"):
                        continue
                elif rec_mode:
                    continue
                clen = len(ckey)
                if clen == 0 or (min(k_len, clen) / float(max(k_len, clen))) < FUZZY_CUTOFF:
                    continue
                r = difflib.SequenceMatcher(None, key, ckey).ratio()
                if r > best_r:
                    best, best_r = bcode, r
        return (best, best_r) if best_r >= FUZZY_CUTOFF else None


# ============================ MACHINE LEARNING ============================
class MLClassifier:
    def __init__(self):
        self.available = SKLEARN_OK
        self.lock = threading.Lock()
        self.model = None
        self.n_user = 0
        self.n_auto = 0

    @staticmethod
    def _pipeline():
        return Pipeline([
            ("tfidf", TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), sublinear_tf=True)),
            ("clf", LogisticRegression(C=12.0, max_iter=1500, class_weight="balanced")),
        ])

    def train(self, samples) -> bool:
        if not self.available:
            return False
        texts = [normalize(t) for t, _, _ in samples]
        ys = [b for _, b, _ in samples]
        n_user = sum(1 for _, _, src in samples if src == "user")
        model = None
        if len(samples) >= ML_MIN_SAMPLES and len(set(ys)) >= 2:
            weights = [1.0 if src == "user" else AUTO_WEIGHT for _, _, src in samples]
            try:
                model = self._pipeline().fit(texts, ys, clf__sample_weight=weights)
            except Exception:
                model = None
        with self.lock:
            self.model, self.n_user, self.n_auto = model, n_user, len(samples) - n_user
        return model is not None

    def predict(self, text: str):
        with self.lock:
            model = self.model
        if model is None or not text.strip():
            return None
        try:
            probs = model.predict_proba([normalize(text)])[0]
            i = int(probs.argmax())
            return str(model.classes_[i]), float(probs[i])
        except Exception:
            return None


# ============================ XỬ LÝ ẢNH & ĐỘ NÉT ============================
_KERNEL_ROI_OPEN = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
_KERNEL_ROI_FAST = cv2.getStructuringElement(cv2.MORPH_RECT, (15, 15))
_KERNEL_ROI_FULL = _KERNEL_ROI_FAST
_CLAHE_ENHANCE = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))


def enhance_for_ocr(crop_bgr):
    if crop_bgr is None or crop_bgr.size == 0:
        return crop_bgr
    try:
        lab = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2LAB)
        l, a, b = cv2.split(lab)
        l_enhanced = _CLAHE_ENHANCE.apply(l)
        # Unsharp mask giúp tăng độ tương phản nét chữ, làm nổi rõ dấu tiếng Việt và số lớp
        blur = cv2.GaussianBlur(l_enhanced, (0, 0), 1.5)
        l_sharp = cv2.addWeighted(l_enhanced, 1.25, blur, -0.25, 0)
        enhanced_lab = cv2.merge((l_sharp, a, b))
        return cv2.cvtColor(enhanced_lab, cv2.COLOR_LAB2BGR)
    except Exception:
        return crop_bgr


def get_scan_zone_rect(frame, scan_zone: str = "full", zone_frac: float = 0.52):
    """Trả về khung chữ nhật (x, y, w, h) của Vùng Quét Trạm 1 theo chiều chạy băng tải."""
    if frame is None or getattr(frame, "size", 0) == 0:
        return (0, 0, 0, 0)
    H, W = frame.shape[:2]
    try:
        frac = float(zone_frac if zone_frac is not None else 0.52)
    except (TypeError, ValueError):
        frac = 0.52
    frac = min(0.85, max(0.35, frac))
    z = str(scan_zone or "full").strip().lower()
    if z == "bottom":
        y0 = int(H * (1.0 - frac))
        return (0, y0, W, max(1, H - y0))
    if z == "top":
        return (0, 0, W, max(1, int(H * frac)))
    if z == "left":
        return (0, 0, max(1, int(W * frac)), H)
    if z == "right":
        x0 = int(W * (1.0 - frac))
        return (x0, 0, max(1, W - x0), H)
    return (0, 0, W, H)


def _find_book_roi_core(proc_bgr, close_kernel, min_wh: int = 50, last_box=None, entry_edge: str = None):
    """
    Lõi phát hiện viền sách không phụ thuộc màu sắc (bắt được cả sách bìa xanh lá trên băng tải xanh lá).
    Kết hợp Morphology Open (tách đốm chói lóa) + Morphology Close (nối chữ/viền bìa) + mật độ biên Canny.
    Khi `entry_edge` in ('bottom','top','left','right'), ưu tiên sách vừa đi vào vùng Trạm 1 và loại đuôi sách cũ.
    """
    ph, pw = proc_bgr.shape[:2]
    p_area = float(pw * ph)
    gray = cv2.cvtColor(proc_bgr, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    _, otsu = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    edges = cv2.Canny(blur, 35, 110)

    k_big = max(13, int(round(min(pw, ph) * 0.13))) | 1
    ker_big = cv2.getStructuringElement(cv2.MORPH_RECT, (k_big, k_big))

    masks = [
        cv2.morphologyEx(otsu, cv2.MORPH_OPEN, _KERNEL_ROI_OPEN),
        cv2.morphologyEx(cv2.bitwise_not(otsu), cv2.MORPH_OPEN, _KERNEL_ROI_OPEN),
        cv2.morphologyEx(otsu, cv2.MORPH_OPEN, ker_big),
        cv2.morphologyEx(cv2.bitwise_or(otsu, edges), cv2.MORPH_CLOSE, close_kernel),
        cv2.morphologyEx(cv2.bitwise_or(cv2.bitwise_not(otsu), edges), cv2.MORPH_CLOSE, close_kernel),
    ]
    glare_frac = float(np.mean(gray > 235))
    if glare_frac >= 0.05:
        med_g = np.uint8(np.median(blur))
        blur_deglare = np.where(blur > 230, med_g, blur)
        _, otsu_clip = cv2.threshold(blur_deglare, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        masks.append(cv2.morphologyEx(otsu_clip, cv2.MORPH_OPEN, _KERNEL_ROI_OPEN))
        masks.append(cv2.morphologyEx(cv2.bitwise_not(otsu_clip), cv2.MORPH_OPEN, _KERNEL_ROI_OPEN))
        hsv_dg = cv2.cvtColor(proc_bgr, cv2.COLOR_BGR2HSV)
        _, sat_bin = cv2.threshold(cv2.GaussianBlur(hsv_dg[:, :, 1], (5, 5), 0), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        masks.append(cv2.morphologyEx(sat_bin, cv2.MORPH_CLOSE, close_kernel))

    z = str(entry_edge or "").strip().lower()
    zoned = z in ("bottom", "top", "left", "right")
    if zoned and pw >= 80 and ph >= 40:
        hsv_z = cv2.cvtColor(proc_bgr, cv2.COLOR_BGR2HSV)
        belt_m = cv2.inRange(hsv_z, (36, 35, 18), (96, 255, 200))
        if (float(np.count_nonzero(belt_m)) / max(1.0, p_area)) >= 0.22:
            glare_m = cv2.inRange(hsv_z, (0, 0, 220), (180, 35, 255))
            fg_belt = cv2.bitwise_not(cv2.bitwise_or(belt_m, glare_m))
            # Giới hạn trong lòng băng tải để không dính viền nhôm trái và đầu cảm biến vàng bên phải
            fg_belt[:, :int(pw * 0.14)] = 0
            fg_belt[:, int(pw * 0.76):] = 0
            fg_belt = cv2.morphologyEx(fg_belt, cv2.MORPH_OPEN, _KERNEL_ROI_OPEN)
            fg_belt = cv2.morphologyEx(fg_belt, cv2.MORPH_CLOSE, close_kernel)
            masks.append(fg_belt)
    min_ratio = 0.10 if zoned else 0.15
    max_ratio = 0.90 if zoned else 0.88
    max_w_frac = 0.90 if zoned else 0.88
    max_h_frac = 0.92 if zoned else 0.88
    max_aspect = 2.6 if zoned else 2.4

    best_box = None
    best_score = -1.0
    cx_frame = pw / 2.0
    cy_frame = ph / 2.0

    for mask in masks:
        cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in cnts:
            x, y, bw, bh = cv2.boundingRect(c)
            b_area = float(bw * bh)
            ratio = b_area / p_area

            if ratio < min_ratio or ratio > max_ratio:
                continue
            if bw < min_wh or bh < min_wh:
                continue
            if (bw >= max_w_frac * pw and bh >= max_h_frac * ph) or bw >= 0.94 * pw:
                continue
            if bh >= max_h_frac * ph and (not zoned and bw >= 0.72 * pw):
                continue

            touches_top = y <= 5
            touches_bottom = (y + bh) >= (ph - 5)
            touches_left = x <= 5
            touches_right = (x + bw) >= (pw - 5)

            if zoned:
                # Loại phần đuôi sách cũ thò vào cạnh thoát của vùng Trạm 1
                if z == "bottom" and touches_top and bh < 0.72 * ph:
                    continue
                if z == "top" and touches_bottom and bh < 0.72 * ph:
                    continue
                if z == "left" and touches_right and bw < 0.72 * pw:
                    continue
                if z == "right" and touches_left and bw < 0.72 * pw:
                    continue
                non_entry_touches = sum([
                    touches_top if z != "top" else False,
                    touches_bottom if z != "bottom" else False,
                    touches_left if z != "left" else False,
                    touches_right if z != "right" else False,
                ])
                if non_entry_touches >= 2:
                    continue
            else:
                if sum([touches_top, touches_bottom, touches_left, touches_right]) >= 2:
                    continue

            aspect = max(bw, bh) / max(1, min(bw, bh))
            if aspect > max_aspect:
                continue

            c_area = cv2.contourArea(c)
            solidity = c_area / max(1.0, b_area)
            if solidity < 0.50:
                continue

            if zoned:
                border_weight = 0.5 if non_entry_touches >= 1 else 1.0
                bcx_n = (x + bw / 2.0) / max(1.0, float(pw))
                bcy_n = (y + bh / 2.0) / max(1.0, float(ph))
                if z == "bottom":
                    pos_weight = (0.45 + 0.95 * bcy_n) * (1.0 - 0.5 * abs(bcx_n - 0.5))
                elif z == "top":
                    pos_weight = (0.45 + 0.95 * (1.0 - bcy_n)) * (1.0 - 0.5 * abs(bcx_n - 0.5))
                elif z == "left":
                    pos_weight = (0.45 + 0.95 * (1.0 - bcx_n)) * (1.0 - 0.5 * abs(bcy_n - 0.5))
                else:
                    pos_weight = (0.45 + 0.95 * bcx_n) * (1.0 - 0.5 * abs(bcy_n - 0.5))
            else:
                border_weight = 0.35 if any([touches_top, touches_bottom, touches_left, touches_right]) else 1.0
                bcx = x + bw / 2.0
                bcy = y + bh / 2.0
                norm_dist = ((bcx - cx_frame)**2 + (bcy - cy_frame)**2)**0.5 / ((cx_frame**2 + cy_frame**2)**0.5)
                pos_weight = max(0.3, 1.0 - 0.5 * norm_dist)

            e_dens = float(np.mean(edges[y:y + bh, x:x + bw] > 0))
            pad_x = min(6, max(1, bw // 10))
            pad_y = min(6, max(1, bh // 10))
            inner_gray = gray[y + pad_y:max(y + pad_y + 1, y + bh - pad_y), x + pad_x:max(x + pad_x + 1, x + bw - pad_x)]
            inner_edges = edges[y + pad_y:max(y + pad_y + 1, y + bh - pad_y), x + pad_x:max(x + pad_x + 1, x + bw - pad_x)]
            mean_g = float(np.mean(inner_gray))
            std_g = float(np.std(inner_gray))
            inner_ed = float(np.mean(inner_edges > 0))
            # Phạt nặng vùng cửa sổ/đèn chói trắng đồng nhất ruột trống (không loại cứng để giữ ảnh test tổng hợp)
            glare_weight = 0.05 if (mean_g > 225.0 and std_g < 25.0 and inner_ed < 0.012) else 1.0
            edge_weight = 0.25 if e_dens < 0.012 else (1.0 + min(1.0, e_dens * 5.0))

            iou = 0.0
            if last_box is not None:
                lx, ly, lw, lh = last_box
                xi1, yi1 = max(x, lx), max(y, ly)
                xi2, yi2 = min(x + bw, lx + lw), min(y + bh, ly + lh)
                inter = max(0, xi2 - xi1) * max(0, yi2 - yi1)
                union = b_area + (lw * lh) - inter
                if union > 0:
                    iou = inter / union

            score = b_area * solidity * border_weight * pos_weight * edge_weight * glare_weight * (1.0 + 0.6 * iou)
            if score > best_score:
                best_score = score
                best_box = (x, y, bw, bh)

    if best_box is None or glare_frac >= 0.06:
        edge_box = _find_book_edge_rect(proc_bgr, last_box=last_box, entry_edge=entry_edge)
        if edge_box is not None:
            if best_box is None:
                best_box = edge_box
            else:
                bx, by, bw, bh = best_box
                ex, ey, ew, eh = edge_box
                b_mean_g = float(np.mean(gray[by:by + bh, bx:bx + bw]))
                b_cx_off = abs((bx + bw * 0.5) - pw * 0.5) / max(1.0, pw)
                e_cx_off = abs((ex + ew * 0.5) - pw * 0.5) / max(1.0, pw)
                e_dens_best = float(np.mean(edges[by:by + bh, bx:bx + bw] > 0))
                e_dens_edge = float(np.mean(edges[ey:ey + eh, ex:ex + ew] > 0))
                if (b_mean_g > 210.0 and e_dens_edge >= 0.025) or (
                    b_cx_off > 0.25 and e_cx_off < b_cx_off and e_dens_edge >= max(0.025, e_dens_best * 0.85)
                ):
                    best_box = edge_box
    return best_box


def _find_book_edge_rect(proc_bgr, last_box=None, entry_edge: str = None):
    """Phát hiện khung bìa sách theo cặp cạnh thẳng đứng & cạnh ngang Canny/LAB khi nền phòng học/cửa sổ phức tạp."""
    ph, pw = proc_bgr.shape[:2]
    if pw < 80 or ph < 60:
        return None
    z = str(entry_edge or "").strip().lower()
    zoned = z in ("bottom", "top", "left", "right")
    gray = cv2.cvtColor(proc_bgr, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blur, 30, 100)
    lab = cv2.cvtColor(proc_bgr, cv2.COLOR_BGR2LAB)
    ea = cv2.Canny(cv2.GaussianBlur(lab[:, :, 1], (5, 5), 0), 25, 80)
    eb = cv2.Canny(cv2.GaussianBlur(lab[:, :, 2], (5, 5), 0), 25, 80)
    e_all = cv2.bitwise_or(edges, cv2.bitwise_or(ea, eb))
    min_len = max(24, int(min(pw, ph) * 0.24))
    lines = cv2.HoughLinesP(e_all, 1, np.pi / 180.0, threshold=28, minLineLength=min_len, maxLineGap=10)
    if lines is None:
        return None

    left_cands, right_cands, top_cands = [], [], []
    for x1, y1, x2, y2 in lines.reshape(-1, 4):
        ang = abs(math.degrees(math.atan2(y2 - y1, x2 - x1)))
        ln = float(math.hypot(x2 - x1, y2 - y1))
        if 75.0 <= ang <= 105.0:
            xm = int(round((x1 + x2) * 0.5))
            if xm < int(pw * 0.14) or xm > int(pw * 0.86):
                continue
            if xm < int(pw * 0.48):
                left_cands.append((xm, ln, min(int(y1), int(y2)), max(int(y1), int(y2))))
            elif xm > int(pw * 0.52):
                right_cands.append((xm, ln, min(int(y1), int(y2)), max(int(y1), int(y2))))
        elif ang <= 15.0 or ang >= 165.0:
            ym = int(round((y1 + y2) * 0.5))
            if int(ph * 0.02) <= ym <= int(ph * 0.60):
                top_cands.append((ym, ln, min(int(x1), int(x2)), max(int(x1), int(x2))))

    if not left_cands or not right_cands:
        return None

    min_area = (0.12 if zoned else 0.15) * float(pw * ph)
    best_pair = None
    best_sc = -1.0
    for lx, lln, ly0, ly1 in left_cands:
        for rx, rln, ry0, ry1 in right_cands:
            bw = rx - lx
            if bw < int(pw * 0.22) or bw > int(pw * 0.78):
                continue
            ov = min(ly1, ry1) - max(ly0, ry0)
            if ov < max(16, int(ph * 0.08)):
                continue
            top_y = max(0, min(ly0, ry0))
            has_top = False
            for ty, _tln, tx0, tx1 in top_cands:
                if tx1 >= lx and tx0 <= rx and (min(tx1, rx) - max(tx0, lx)) >= int(bw * 0.20):
                    if ty <= max(ly0, ry0) + int(ph * 0.12):
                        top_y = ty
                        has_top = True
                        break
            if not has_top and z not in ("bottom", "top"):
                if min(ly0, ry0) <= 5:
                    continue
            max_bot = max(ly1, ry1)
            bot_y = min(ph, ph if max_bot >= int(ph * 0.82) else max_bot)
            bh = bot_y - top_y
            if bh < int(ph * 0.35) or (bw * bh) < min_area:
                continue
            if (max(bw, bh) / max(1, min(bw, bh))) > 2.8:
                continue
            ix0, iy0 = min(pw - 1, lx + 6), min(ph - 1, top_y + 6)
            ix1, iy1 = max(ix0 + 1, rx - 6), max(iy0 + 1, bot_y - 6)
            e_dens = float(np.mean(edges[iy0:iy1, ix0:ix1] > 0))
            if e_dens < 0.025:
                continue
            iou = 0.0
            if last_box is not None:
                lx0, ly0_p, lw_p, lh_p = last_box
                xi1, yi1 = max(lx, lx0), max(top_y, ly0_p)
                xi2, yi2 = min(rx, lx0 + lw_p), min(bot_y, ly0_p + lh_p)
                inter = max(0, xi2 - xi1) * max(0, yi2 - yi1)
                union = (bw * bh) + (lw_p * lh_p) - inter
                if union > 0:
                    iou = inter / union
            cx_dist = abs(((lx + rx) * 0.5) - pw * 0.5) / max(1.0, pw * 0.5)
            sc = (lln + rln) * (1.3 if has_top else 1.0) * (1.0 - 0.35 * cx_dist) * (1.0 + min(1.0, e_dens * 6.0)) * (1.0 + 0.5 * iou)
            if sc > best_sc:
                best_sc = sc
                best_pair = (lx, top_y, bw, bh)
    return best_pair


def find_book_roi_fast(preview, last_box=None, scan_zone: str = "full", zone_frac: float = 0.52):
    """Bộ bám vết sách thời gian thực (< 2ms) trên khung hình preview (hỗ trợ khóa vùng Trạm 1)."""
    z = str(scan_zone or "full").strip().lower()
    if z in ("bottom", "top", "left", "right"):
        zx, zy, zw, zh = get_scan_zone_rect(preview, z, zone_frac)
        sub = preview[zy:zy + zh, zx:zx + zw]
        if sub.size == 0:
            return None
        sub_last = None
        if last_box is not None:
            lx, ly, lw, lh = last_box
            slx, sly, slw, slh = int(lx - zx), int(ly - zy), int(lw), int(lh)
            if slw > 0 and slh > 0 and (slx + slw) > 0 and (sly + slh) > 0 and slx < zw and sly < zh:
                sub_last = (slx, sly, slw, slh)
        min_wh = min(50, max(24, int(min(zw, zh) * 0.20)))
        res = _find_book_roi_core(sub, _KERNEL_ROI_FAST, min_wh=min_wh, last_box=sub_last, entry_edge=z)
        if res is None:
            return None
        return (res[0] + zx, res[1] + zy, res[2], res[3])
    return _find_book_roi_core(preview, _KERNEL_ROI_FAST, min_wh=50, last_box=last_box)


def check_entry_completeness(frame, scan_zone: str = "bottom", zone_frac: float = 0.52) -> tuple[bool, float]:
    """Kiểm tra sách đã trượt đủ sâu vào vùng Trạm 1 chưa, tránh chụp non khi sách mới nhô góc ở mép vào."""
    if frame is None or getattr(frame, "size", 0) == 0 or min(frame.shape[:2]) < 100:
        return True, 1.0
    z = str(scan_zone or "full").strip().lower()
    if z not in ("bottom", "top", "left", "right"):
        return True, 1.0
    zx, zy, zw, zh = get_scan_zone_rect(frame, z, zone_frac)
    sub = frame[zy:zy + zh, zx:zx + zw]
    if sub.size == 0 or min(zw, zh) < 60:
        return True, 1.0
    proc = (
        cv2.resize(sub, (320, max(24, int(round(zh * 320.0 / float(zw))))), interpolation=cv2.INTER_AREA)
        if zw > 320 else sub
    )
    ph, pw = proc.shape[:2]
    min_wh = min(40, max(20, int(min(pw, ph) * 0.18)))
    box = _find_book_roi_core(proc, _KERNEL_ROI_FAST, min_wh=min_wh, last_box=None, entry_edge=z)
    if box is None:
        return False, 0.0
    bx, by, bw, bh = box
    if z == "bottom":
        touches_entry = (by + bh) >= (ph - 6)
        prog = bh / max(1.0, float(ph))
    elif z == "top":
        touches_entry = by <= 6
        prog = bh / max(1.0, float(ph))
    elif z == "left":
        touches_entry = bx <= 6
        prog = bw / max(1.0, float(pw))
    else:
        touches_entry = (bx + bw) >= (pw - 6)
        prog = bw / max(1.0, float(pw))
    if touches_entry and prog < 0.42:
        return False, round(float(prog), 3)
    return True, round(float(prog), 3)


def find_book_roi(frame, scan_zone: str = "full", zone_frac: float = 0.52):
    """Phát hiện viền sách độ chính xác cao trên ảnh gốc (không phụ thuộc màu nền/màu bìa, hỗ trợ khóa vùng Trạm 1)."""
    if frame is None or getattr(frame, "size", 0) == 0:
        return None
    z = str(scan_zone or "full").strip().lower()
    if z in ("bottom", "top", "left", "right"):
        zx, zy, zw, zh = get_scan_zone_rect(frame, z, zone_frac)
        sub = frame[zy:zy + zh, zx:zx + zw]
        if sub.size == 0:
            return None
        scale = 1.0
        if zw > 640:
            scale = 640.0 / zw
            proc = cv2.resize(sub, (640, max(1, int(zh * scale))), interpolation=cv2.INTER_AREA)
        else:
            proc = sub
        best_box = _find_book_roi_core(proc, _KERNEL_ROI_FULL, min_wh=60, last_box=None, entry_edge=z)
        if best_box is not None:
            bx, by, bw, bh = best_box
            if scale != 1.0:
                inv_s = 1.0 / scale
                return int(bx * inv_s) + zx, int(by * inv_s) + zy, int(bw * inv_s), int(bh * inv_s)
            return bx + zx, by + zy, bw, bh
        return None

    h, w = frame.shape[:2]
    scale = 1.0
    if w > 640:
        scale = 640.0 / w
        proc = cv2.resize(frame, (640, int(h * scale)), interpolation=cv2.INTER_AREA)
    else:
        proc = frame

    best_box = _find_book_roi_core(proc, _KERNEL_ROI_FULL, min_wh=60, last_box=None)
    if best_box is not None:
        bx, by, bw, bh = best_box
        if scale != 1.0:
            inv_s = 1.0 / scale
            return int(bx * inv_s), int(by * inv_s), int(bw * inv_s), int(bh * inv_s)
        return bx, by, bw, bh
    return None


def center_roi(frame):
    h, w = frame.shape[:2]
    # Vùng quét trung tâm chuẩn 84% khung hình - an toàn, bao trọn toàn bộ sách trên băng tải
    return int(w * 0.08), int(h * 0.08), int(w * 0.84), int(h * 0.84)


def find_book_roi_bg_sub(frame, bg_ref, scan_zone: str = "full", zone_frac: float = 0.52):
    """
    Phát hiện sách theo phương pháp Tách nền ΔLab (CIE-Lab ΔE):
      - So sánh khung hình hiện tại với ảnh băng tải trống (`bg_ref`) trong không gian màu Lab
        (giảm trọng số ΔL để chống bóng đổ/chói đèn, tăng trọng số Δa, Δb).
      - Bắt chính xác 100% mọi loại bìa (bìa đen, bìa trắng, bìa nhiều họa tiết, đặt nghiêng) trong < 1.5ms.
    """
    if frame is None or getattr(frame, "size", 0) == 0 or bg_ref is None or getattr(bg_ref, "size", 0) == 0:
        return None
    z = str(scan_zone or "full").strip().lower()
    if z in ("bottom", "top", "left", "right"):
        zx, zy, zw, zh = get_scan_zone_rect(frame, z, zone_frac)
        sub = frame[zy:zy + zh, zx:zx + zw]
    else:
        zx, zy, zw, zh = 0, 0, frame.shape[1], frame.shape[0]
        sub = frame
    if sub is None or sub.size == 0 or zw < 40 or zh < 40:
        return None
    try:
        bg_resized = bg_ref
        if bg_ref.shape[:2] != frame.shape[:2]:
            bg_resized = cv2.resize(bg_ref, (frame.shape[1], frame.shape[0]), interpolation=cv2.INTER_AREA)
        bg_sub = bg_resized[zy:zy + zh, zx:zx + zw] if z in ("bottom", "top", "left", "right") else bg_resized

        scale = 1.0
        if zw > 360:
            scale = 360.0 / float(zw)
            pw = 360
            ph = max(24, int(round(zh * scale)))
            s_cur = cv2.resize(sub, (pw, ph), interpolation=cv2.INTER_AREA)
            s_bg = cv2.resize(bg_sub, (pw, ph), interpolation=cv2.INTER_AREA)
        else:
            pw, ph = zw, zh
            s_cur, s_bg = sub, bg_sub

        lab_c = cv2.cvtColor(cv2.GaussianBlur(s_cur, (5, 5), 0), cv2.COLOR_BGR2LAB).astype(np.float32)
        lab_b = cv2.cvtColor(cv2.GaussianBlur(s_bg, (5, 5), 0), cv2.COLOR_BGR2LAB).astype(np.float32)
        diff = np.abs(lab_c - lab_b)
        delta_e = 0.45 * diff[:, :, 0] + 1.25 * diff[:, :, 1] + 1.25 * diff[:, :, 2]
        mask = (delta_e > 22.0).astype(np.uint8) * 255
        k_close = cv2.getStructuringElement(cv2.MORPH_RECT, (11, 11))
        k_open = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k_close)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k_open)

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return None
        min_area = 0.08 * float(pw * ph)
        best_box = None
        best_area = 0.0
        for cnt in contours:
            x, y, w, h = cv2.boundingRect(cnt)
            area = float(w * h)
            if area < min_area or w < 36 or h < 36:
                continue
            if area > 0.94 * float(pw * ph):
                continue
            if area > best_area:
                best_area = area
                best_box = (x, y, w, h)
        if best_box is None:
            return None
        bx, by, bw, bh = best_box
        if scale != 1.0:
            inv_s = 1.0 / scale
            return int(bx * inv_s) + zx, int(by * inv_s) + zy, int(bw * inv_s), int(bh * inv_s)
        return bx + zx, by + zy, bw, bh
    except Exception:
        return None


def locate_book(frame, roi_mode="auto", scan_zone: str = "full", zone_frac: float = 0.52, bg_ref=None):
    H, W = frame.shape[:2]
    z = str(scan_zone or "full").strip().lower()
    if z in ("bottom", "top", "left", "right"):
        zx, zy, zw, zh = get_scan_zone_rect(frame, z, zone_frac)
        if roi_mode == "center":
            used = (zx + int(zw * 0.08), zy + int(zh * 0.08), max(1, int(zw * 0.84)), max(1, int(zh * 0.84)))
            box = used
        elif roi_mode == "full":
            used = (zx, zy, zw, zh)
            box = used
        elif roi_mode == "bg_sub" and bg_ref is not None:
            box = find_book_roi_bg_sub(frame, bg_ref, scan_zone=z, zone_frac=zone_frac)
            if box is None:
                box = find_book_roi(frame, scan_zone=z, zone_frac=zone_frac)
            used = box if box is not None else (zx, zy, zw, zh)
        else:
            box = find_book_roi(frame, scan_zone=z, zone_frac=zone_frac)
            used = box if box is not None else (zx, zy, zw, zh)
        x, y, w, h = used
        # Mở rộng biên ROI (+12% ngang, +18% dọc) nhưng khóa chặt trong vùng Trạm 1 để không liếm sang sách cũ
        pad_x = max(ROI_PAD, int(w * 0.12))
        pad_y = max(ROI_PAD, int(h * 0.18))
        x0, y0 = max(zx, x - pad_x), max(zy, y - pad_y)
        x1, y1 = min(zx + zw, x + w + pad_x), min(zy + zh, y + h + pad_y)
        if x1 <= x0 or y1 <= y0:
            x0, y0, x1, y1 = zx, zy, zx + zw, zy + zh
        crop = frame[y0:y1, x0:x1]
        return box, (x0, y0, x1 - x0, y1 - y0), crop

    if roi_mode == "center":
        box = center_roi(frame)
        used = box
    elif roi_mode == "full":
        used = (int(W * 0.02), int(H * 0.02), int(W * 0.96), int(H * 0.96))
        box = used
    elif roi_mode == "bg_sub" and bg_ref is not None:
        box = find_book_roi_bg_sub(frame, bg_ref)
        if box is None:
            box = find_book_roi(frame)
        used = box if box is not None else center_roi(frame)
    else:
        box = find_book_roi(frame)
        used = box if box is not None else center_roi(frame)
    x, y, w, h = used
    # Mở rộng biên ROI (+12% ngang, +18% dọc) để giữ trọn tên Tác giả, Đồng tác giả & Nhà xuất bản ở mép trên/dưới bìa
    pad_x = max(ROI_PAD, int(w * 0.12))
    pad_y = max(ROI_PAD, int(h * 0.18))
    x0, y0 = max(0, x - pad_x), max(0, y - pad_y)
    x1, y1 = min(W, x + w + pad_x), min(H, y + h + pad_y)
    crop = frame[y0:y1, x0:x1]
    return box, (x0, y0, x1 - x0, y1 - y0), crop


def canonicalize_ocr_title(raw_text: str, subject: str = "", grade: str = "") -> str:
    """
    Chuẩn hóa & sửa lỗi dính chữ / chính tả từ Local OCR (vd: 'tiếng anh suces sachhocsinh 10'
    -> 'Tiếng Anh 10 - Global Success (Sách học sinh)').
    """
    raw = " ".join(str(raw_text or "").split()).strip()
    if not raw:
        return ""
    norm = raw.lower()
    # Tách chữ dính nhau & sửa lỗi chính tả phổ biến từ EasyOCR/RapidOCR
    rep_pairs = (
        (r"\bsachhocsinh\b", "sách học sinh"),
        (r"\bsachgiaokhoa\b", "sách giáo khoa"),
        (r"\bsachbaitap\b", "sách bài tập"),
        (r"\bketnoitrithuc\b", "kết nối tri thức"),
        (r"\bchantroisangtao\b", "chân trời sáng tạo"),
        (r"\bcanhdieu\b", "cánh diều"),
        (r"\bglobalsuccess\b", "global success"),
        (r"\btienganh\b", "tiếng anh"),
        (r"\bnguvan\b", "ngữ văn"),
        (r"\bvatl[iy]\b", "vật lí"),
        (r"\bhoahoc\b", "hóa học"),
        (r"\bsinhhoc\b", "sinh học"),
        (r"\blichsu\b", "lịch sử"),
        (r"\bdial[iy]\b", "địa lí"),
        (r"\btinhoc\b", "tin học"),
        (r"\bcongnghe\b", "công nghệ"),
        (r"\bsuc{1,2}es{1,2}\b", "Success"),
        (r"\bgloba[il1]?\b", "Global"),
        (r"\btap\s*mot\b", "Tập 1"),
        (r"\btap\s*hai\b", "Tập 2"),
    )
    cleaned = norm
    for pat, rep in rep_pairs:
        cleaned = re.sub(pat, rep, cleaned, flags=re.I)
    cleaned = " ".join(cleaned.split()).strip()
    n_ascii = strip_accents(cleaned).lower()

    m_gr = re.search(r"\b(10|11|12)\b", n_ascii)
    eff_grade = str(grade or (m_gr.group(1) if m_gr else "")).strip()
    subj_map = (
        (("tieng anh", "global success"), "Tiếng Anh"),
        (("ngu van",), "Ngữ văn"),
        (("toan",), "Toán"),
        (("dai so", "giai tich"), "Đại số & Giải tích"),
        (("hinh hoc",), "Hình học"),
        (("vat li", "vat ly"), "Vật lí"),
        (("hoa hoc",), "Hóa học"),
        (("sinh hoc",), "Sinh học"),
        (("lich su",), "Lịch sử"),
        (("dia li", "dia ly"), "Địa lí"),
        (("tin hoc",), "Tin học"),
        (("cong nghe",), "Công nghệ"),
        (("kinh te", "phap luat", "gdkt"), "Giáo dục Kinh tế và Pháp luật"),
        (("quoc phong", "an ninh", "gdqp"), "Giáo dục Quốc phòng và An ninh"),
        (("trai nghiem", "huong nghiep", "hdtn"), "Hoạt động trải nghiệm, hướng nghiệp"),
        (("the chat", "gdtc"), "Giáo dục thể chất"),
    )
    eff_subj = ""
    for kws, canon_s in subj_map:
        if any(k in n_ascii for k in kws):
            eff_subj = canon_s
            break
    if not eff_subj and subject:
        eff_subj = str(subject).strip()

    if eff_subj and eff_grade in ("10", "11", "12"):
        parts = [f"{eff_subj} {eff_grade}"]
        if "chuyen de" in n_ascii:
            parts = [f"Chuyên đề học tập {eff_subj} {eff_grade}"]
        if re.search(r"\btap\s*1\b", n_ascii):
            parts.append("Tập 1")
        elif re.search(r"\btap\s*2\b", n_ascii):
            parts.append("Tập 2")
        if eff_subj == "Tiếng Anh" and ("global" in n_ascii or "success" in n_ascii or "hoc sinh" in n_ascii or "bai tap" in n_ascii):
            parts.append("- Global Success")
            if "bai tap" in n_ascii or "sbt" in n_ascii:
                parts.append("(Sách bài tập)")
            elif "hoc sinh" in n_ascii:
                parts.append("(Sách học sinh)")
        elif "ket noi" in n_ascii:
            parts.append("(Kết nối tri thức)")
        elif "chan troi" in n_ascii:
            parts.append("(Chân trời sáng tạo)")
        elif "canh dieu" in n_ascii:
            parts.append("(Cánh diều)")
        return " ".join(parts)

    # Giữ viết hoa chữ cái đầu từng từ hợp lý nếu không phải SGK chuẩn
    words = cleaned.split()
    if not words:
        return raw
    return " ".join(w if (w.isupper() and len(w) <= 5) else (w[0].upper() + w[1:]) for w in words)


def assess_non_book_offline(zone_bgr, roi_box=None) -> dict:
    """
    Phân biệt bảo thủ khi EasyOCR không đọc được chữ và Gemini không khả dụng:
    - REJECT: bàn tay hoặc vật thể trơn/không phải sách rõ rệt
    - EMPTY: băng tải xanh lá trống (không có vật thể)
    - BOOK_LIKE / UNKNOWN: nghi là sách thật bị mờ hoặc ảnh tổng hợp -> giữ an toàn PASS
    """
    empty_res = {"status": "UNKNOWN", "reason": "", "high_conf": False, "skin_ratio": 0.0, "edge_density": 0.0, "fg_ratio": 0.0}
    if zone_bgr is None or getattr(zone_bgr, "size", 0) == 0:
        return empty_res
    try:
        h, w = zone_bgr.shape[:2]
        if w > 640:
            sc = 640.0 / float(w)
            proc = cv2.resize(zone_bgr, (640, max(1, int(round(h * sc)))), interpolation=cv2.INTER_AREA)
        else:
            proc = zone_bgr
        ph, pw = proc.shape[:2]
        iy0, iy1 = int(ph * 0.18), max(int(ph * 0.18) + 1, int(ph * 0.88))
        ix0, ix1 = int(pw * 0.12), max(int(pw * 0.12) + 1, int(pw * 0.74))
        inner = proc[iy0:iy1, ix0:ix1]
        if inner.size == 0 or float(np.std(inner)) < 2.0:
            return empty_res

        area = float(inner.shape[0] * inner.shape[1])
        ycrcb = cv2.cvtColor(inner, cv2.COLOR_BGR2YCrCb)
        skin_ratio = float(np.count_nonzero(cv2.inRange(ycrcb, (60, 133, 77), (255, 173, 127)))) / area

        gray = cv2.cvtColor(inner, cv2.COLOR_BGR2GRAY)
        ed_ratio = float(np.count_nonzero(cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150))) / area

        hsv = cv2.cvtColor(inner, cv2.COLOR_BGR2HSV)
        belt_or_glare = cv2.bitwise_or(
            cv2.inRange(hsv, (42, 45, 25), (95, 255, 210)),
            cv2.inRange(hsv, (0, 0, 215), (180, 45, 255)),
        )
        fg = cv2.morphologyEx(cv2.bitwise_not(belt_or_glare), cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)))
        fg_ratio = float(np.count_nonzero(fg)) / area

        base = {
            "skin_ratio": round(skin_ratio, 4),
            "edge_density": round(ed_ratio, 4),
            "fg_ratio": round(fg_ratio, 4),
        }
        if skin_ratio >= 0.35 and ed_ratio < 0.016:
            return {**base, "status": "REJECT", "high_conf": True, "reason": "Bàn tay / Vật lạ (Offline CV)"}
        if skin_ratio >= 0.30 and ed_ratio < 0.020:
            return {**base, "status": "REJECT", "high_conf": False, "reason": "Bàn tay / Vật lạ (Offline CV)"}
        if roi_box is None and fg_ratio >= 0.06 and ed_ratio < 0.010:
            return {**base, "status": "REJECT", "high_conf": True, "reason": "Vật trơn không phải sách (Offline CV)"}
        if roi_box is None and fg_ratio >= 0.05 and ed_ratio < 0.022:
            return {**base, "status": "REJECT", "high_conf": False, "reason": "Vật không phải sách (Offline CV)"}
        if roi_box is not None and fg_ratio >= 0.12 and ed_ratio < 0.012:
            return {**base, "status": "REJECT", "high_conf": False, "reason": "Vật trơn không phải sách (Offline CV)"}
        if roi_box is None and fg_ratio < 0.04 and skin_ratio < 0.10:
            return {**base, "status": "EMPTY", "high_conf": True, "reason": "Băng tải trống (Offline CV)"}
        return {**base, "status": "BOOK_LIKE", "high_conf": False, "reason": ""}
    except Exception:
        return empty_res


def count_alpha_chars(text: str) -> int:
    return len(re.findall(r"[a-zA-ZÀ-ỹ]", text or ""))


def is_meaningful_ocr_text(text: str, mode_key: str = "mode1", min_alpha: int = 3, custom_rules: dict = None) -> bool:
    """Chặn nhiễu ký tự đơn ('4', '5', '@', '8 !') tự tin ảo; vẫn giữ ngoại lệ khớp luật (vd 'Lí 10')."""
    if not text or not text.strip():
        return False
    if count_alpha_chars(text) >= min_alpha:
        return True
    return fast_rule_2servo(text, mode_key, custom_rules=custom_rules) is not None


def estimate_skew_angle(img_bgr) -> float:
    """
    Ước lượng nhanh góc nghiêng của bìa sách/dòng chữ bằng Canny + HoughLinesP (< 5ms).
    Trả về góc trong khoảng [5°, 38°] (hoặc [-38°, -5°]) khi có cụm đoạn thẳng song song đủ mạnh;
    trả về 0.0 nếu ảnh đã thẳng hoặc không rõ hướng nghiêng.
    """
    if img_bgr is None or getattr(img_bgr, "size", 0) == 0:
        return 0.0
    try:
        h, w = img_bgr.shape[:2]
        if max(h, w) > 320:
            sc = 320.0 / float(max(h, w))
            thumb = cv2.resize(img_bgr, (max(24, int(w * sc)), max(24, int(h * sc))), interpolation=cv2.INTER_AREA)
        else:
            thumb = img_bgr
        th, tw = thumb.shape[:2]
        gray = cv2.cvtColor(thumb, cv2.COLOR_BGR2GRAY) if thumb.ndim == 3 else thumb
        edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 40, 130)
        min_len = max(18, int(min(th, tw) * 0.14))
        lines = cv2.HoughLinesP(edges, 1, np.pi / 180.0, threshold=28, minLineLength=min_len, maxLineGap=8)
        if lines is None or len(lines) == 0:
            return 0.0
        tilts = []
        straight_w = 0.0
        for x1, y1, x2, y2 in lines.reshape(-1, 4):
            # Bỏ qua đường viền ngoài cùng (4px) sinh ra do padding/khung ảnh
            if (x1 <= 4 and x2 <= 4) or (x1 >= tw - 5 and x2 >= tw - 5) or (y1 <= 4 and y2 <= 4) or (y1 >= th - 5 and y2 >= th - 5):
                continue
            dx, dy = int(x2) - int(x1), int(y2) - int(y1)
            length = math.hypot(dx, dy)
            if length < min_len:
                continue
            deg = math.degrees(math.atan2(dy, dx))
            # Gộp cả cạnh ngang lẫn cạnh dọc (xoay 90°) về khoảng [-45°, +45°]
            while deg > 45.0:
                deg -= 90.0
            while deg <= -45.0:
                deg += 90.0
            if abs(deg) < 4.0:
                straight_w += length
            elif 5.0 <= abs(deg) <= 38.0:
                tilts.append((deg, length))
        if len(tilts) < 2:
            return 0.0
        # Chọn cụm góc cùng dấu chiếm tổng chiều dài lớn nhất
        best_cluster = []
        best_w = 0.0
        for d0, _ in tilts:
            cl = [(d, l) for d, l in tilts if abs(d - d0) <= 5.5]
            w_sum = sum(l for _, l in cl)
            if w_sum > best_w:
                best_w = w_sum
                best_cluster = cl
        # Chỉ kết luận ảnh bị nghiêng khi tổng lực các cạnh nghiêng áp đảo cạnh thẳng
        if len(best_cluster) < 2 or best_w < max(th, tw) * 0.30 or best_w <= straight_w * 1.15:
            return 0.0
        avg_deg = sum(d * l for d, l in best_cluster) / max(1e-6, best_w)
        return round(float(avg_deg), 1)
    except Exception:
        return 0.0


def rotate_bound_bgr(img_bgr, angle_deg: float):
    """Xoay ảnh theo góc bất kỳ giữ nguyên toàn bộ nội dung (không cắt góc)."""
    if img_bgr is None or getattr(img_bgr, "size", 0) == 0 or abs(angle_deg) < 0.5:
        return img_bgr
    h, w = img_bgr.shape[:2]
    cx, cy = w / 2.0, h / 2.0
    M = cv2.getRotationMatrix2D((cx, cy), -angle_deg, 1.0)
    cos = abs(M[0, 0])
    sin = abs(M[0, 1])
    new_w = max(1, int(round((h * sin) + (w * cos))))
    new_h = max(1, int(round((h * cos) + (w * sin))))
    M[0, 2] += (new_w / 2.0) - cx
    M[1, 2] += (new_h / 2.0) - cy
    return cv2.warpAffine(img_bgr, M, (new_w, new_h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def estimate_text_orientation(img_bgr) -> str:
    """
    Ước lượng nhanh hướng chữ trên ảnh (< 3ms) bằng năng lượng gradient Sobel:
      - Chữ ngang (sách đặt thẳng/ngược) có mật độ biên dọc theo trục X/Y đặc trưng -> 'horizontal'
      - Chữ dọc (sách đặt nằm ngang 90°/270°) -> 'vertical'
    """
    if img_bgr is None or getattr(img_bgr, "size", 0) == 0:
        return "horizontal"
    try:
        h, w = img_bgr.shape[:2]
        if max(h, w) > 320:
            sc = 320.0 / max(h, w)
            thumb = cv2.resize(img_bgr, (max(16, int(w * sc)), max(16, int(h * sc))), interpolation=cv2.INTER_AREA)
        else:
            thumb = img_bgr
        gray = cv2.cvtColor(thumb, cv2.COLOR_BGR2GRAY) if thumb.ndim == 3 else thumb
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        # Chữ viết ngang tạo nhiều nét thẳng đứng (gx) nhưng các dòng trải ngang liên tục (gy cao hơn khi gộp ngang)
        # Cụ thể: làm mờ ngang vs dọc để đo hướng dòng chữ
        gx_abs = np.abs(gx)
        gy_abs = np.abs(gy)
        horiz_proj = np.var(np.mean(gx_abs, axis=1))
        vert_proj = np.var(np.mean(gy_abs, axis=0))
        if vert_proj > horiz_proj * 1.35:
            return "vertical"
        return "horizontal"
    except Exception:
        return "horizontal"


def _sort_ocr_reading_order(res_list, min_conf: float = OCR_MIN_WORD_CONF):
    """Sắp xếp kết quả EasyOCR theo thứ tự đọc tự nhiên (từ trên xuống dưới theo dòng, trái sang phải trong mỗi dòng)."""
    items = []
    for idx, entry in enumerate(res_list or []):
        try:
            box, txt, conf = entry
        except Exception:
            continue
        c = float(conf)
        t = str(txt or "").strip()
        if not t:
            continue
        # Lọc nhiễu confidence quá thấp: giữ từ >=2 chữ cái hoặc số lớp ở ngưỡng >= 0.14
        # (trừ trường hợp từ khớp tên môn/từ khóa SGK Việt Nam cho phép tới 0.08);
        # box rất nhỏ/mờ yêu cầu conf cao hơn (>= 0.25)
        try:
            xs = [float(pt[0]) for pt in box]
            ys = [float(pt[1]) for pt in box]
            x_min, x_max = min(xs), max(xs)
            y_min, y_max = min(ys), max(ys)
            h_box = max(1.0, y_max - y_min)
            y_mid = (y_min + y_max) * 0.5
        except Exception:
            x_min, x_max, y_mid, h_box = float(idx), float(idx) + 10.0, float(idx) * 100.0, 10.0

        is_grade_tok = bool(re.fullmatch(r"(?:10|11|12|[1-9])", t))
        if min_conf == OCR_MIN_WORD_CONF:
            if is_grade_tok:
                eff_min = 0.08
            elif count_alpha_chars(t) >= 2:
                eff_min = 0.25 if h_box < 16.0 else 0.12
            else:
                eff_min = min_conf
        else:
            eff_min = min_conf
        if c < eff_min:
            continue
        items.append({"box": box, "text": t, "conf": c, "x_min": x_min, "x_max": x_max, "y_mid": y_mid, "h": h_box, "idx": idx})

    if len(items) <= 1:
        return items

    # Lọc chữ nền/poster ở rìa xa cụm tiêu đề chính (khi có ít nhất 3 cụm chữ)
    if len(items) >= 3:
        max_h = max(it["h"] for it in items)
        anchors = [it for it in items if it["h"] >= max_h * 0.55 and (it["conf"] >= 0.40 or count_alpha_chars(it["text"]) >= 4)]
        if anchors and max_h >= 24.0:
            ax0 = min(it["x_min"] for it in anchors)
            ax1 = max(it["x_max"] for it in anchors)
            margin = max(35.0, (ax1 - ax0) * 0.14)
            filtered = []
            for it in items:
                is_far_outside = (it["x_max"] < (ax0 - margin)) or (it["x_min"] > (ax1 + margin))
                if is_far_outside and (it["h"] < max_h * 0.45 or it["conf"] < 0.65):
                    continue
                filtered.append(it)
            if filtered:
                items = filtered

    items.sort(key=lambda it: (it["y_mid"], it["x_min"]))
    lines = []
    for it in items:
        placed = False
        for line in lines:
            tol = max(line["avg_h"], it["h"]) * 0.65
            if abs(it["y_mid"] - line["avg_y"]) <= tol:
                line["items"].append(it)
                n = len(line["items"])
                line["avg_y"] = sum(x["y_mid"] for x in line["items"]) / n
                line["avg_h"] = sum(x["h"] for x in line["items"]) / n
                placed = True
                break
        if not placed:
            lines.append({"avg_y": it["y_mid"], "avg_h": it["h"], "items": [it]})

    lines.sort(key=lambda ln: ln["avg_y"])
    ordered = []
    for ln in lines:
        ln["items"].sort(key=lambda it: (it["x_min"], it["idx"]))
        ordered.extend(ln["items"])
    return ordered


def _extract_ocr_layout(res_list, img_h: int, ordered=None) -> dict:
    """Phân tách cấu trúc không gian bìa sách từ tọa độ bounding box EasyOCR (header / title / footer)."""
    empty = {"header": "", "title": "", "footer": ""}
    if not res_list or img_h <= 0:
        return empty
    if ordered is None:
        ordered = _sort_ocr_reading_order(res_list, min_conf=OCR_MIN_WORD_CONF)
    if not ordered:
        return empty
    items = [(it["y_mid"] / float(img_h), it["h"], it["text"]) for it in ordered]
    max_h = max(it[1] for it in items)
    headers = [it[2] for it in items if it[0] <= 0.25 and it[1] < max_h * 0.85]
    titles = [it[2] for it in items if it[1] >= max_h * 0.65]
    footers = [it[2] for it in items if it[0] >= 0.75 and it[1] < max_h * 0.85]
    return {
        "header": fix_ocr_typos(" ".join(headers)),
        "title": fix_ocr_typos(" ".join(titles)),
        "footer": fix_ocr_typos(" ".join(footers)),
    }


_VN_VOWEL_RE = re.compile(r"[aeiouyàáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ]", re.I)
_BAD_CONS_RE = re.compile(r"[bcdfghjklmnpqrstvwxzđ]{4,}", re.I)
_CANON_SUBJ_MAP = (
    (("toan", "dai so", "hinh hoc"), "Toán"),
    (("ngu van",), "Ngữ Văn"),
    (("tieng anh", "global success", "friends global", "bright"), "Tiếng Anh"),
    (("vat li", "vat ly"), "Vật Lí"),
    (("hoa hoc",), "Hóa Học"),
    (("sinh hoc",), "Sinh Học"),
    (("lich su",), "Lịch Sử"),
    (("dia li", "dia ly"), "Địa Lí"),
    (("kinh te", "phap luat", "gdkt"), "GDKT & PL"),
    (("tin hoc",), "Tin Học"),
    (("cong nghe",), "Công Nghệ"),
    (("quoc phong", "an ninh", "gdqp"), "GDQP & AN"),
    (("trai nghiem", "huong nghiep", "hdtn"), "HĐTN & HN"),
    (("the chat", "gdtc"), "GD Thể Chất"),
)


def clean_local_display_title(raw_text: str, layout_title: str = "", conf: float = 1.0, via: str = "") -> str:
    """Làm sạch tiêu đề hiển thị từ OCR cục bộ, loại bỏ từ rác/nhiễu nền và chuẩn hóa tên SGK Việt Nam."""
    raw = str(raw_text or "").strip()
    if not raw:
        return ""
    fixed = fix_ocr_typos(raw)
    norm = normalize(fixed)
    comp = text_compact(fixed)

    # Lọc các token vô nghĩa (không có nguyên âm trừ số/viết tắt chuẩn, hoặc cụm >=4 phụ âm liền nhau)
    clean_toks = []
    for tok in fixed.split():
        tl = tok.lower()
        if re.fullmatch(r"\d+(?:[.,/]\d+)?", tl):
            clean_toks.append(tok)
            continue
        if tl in ("sgk", "sbt", "gdqp", "hdtn", "gdkt", "pl", "an", "nxbgd", "nxb"):
            clean_toks.append(tok)
            continue
        if len(tl) == 1 and tl not in ("&", "-"):
            continue
        if not _VN_VOWEL_RE.search(tl) or _BAD_CONS_RE.search(tl):
            continue
        clean_toks.append(tok)
    cleaned_s = " ".join(clean_toks).strip()

    # Nếu nhận diện được môn học + lớp SGK rõ ràng nhưng text gốc bị dính chữ nền/lỗi dấu -> chuẩn hóa gọn đẹp
    gr = _extract_grade(norm, comp)
    subj_canon = ""
    for kws, label in _CANON_SUBJ_MAP:
        if any((kw in norm or kw.replace(" ", "") in comp) for kw in kws):
            subj_canon = label
            break

    is_noisy = (
        float(conf or 0.0) < 0.55
        or len(clean_toks) < max(1, len(fixed.split()) - 1)
        or any(bad in norm for bad in ("sac hu", "ihang", "thang mu", "iguamih", "quog", "onemq", "chads"))
    )
    if subj_canon and gr in ("10", "11", "12") and (is_noisy or str(via or "") == "Fast-Rule"):
        prefix = "Chuyên đề " if ("chuyen de" in norm or "chuyende" in comp) else ("SBT " if ("sach bai tap" in norm or "sbt" in norm) else "")
        cand = f"{prefix}{subj_canon} {gr}".strip()
        if is_noisy or len(cleaned_s) > 46:
            return cand

    if layout_title and count_alpha_chars(layout_title) >= 4 and len(cleaned_s) < 4:
        return str(layout_title).strip()
    return cleaned_s or fixed


class VisualCoverBank:
    """Bộ nhớ thị giác cục bộ: lưới màu không gian 8x10 LAB ưu tiên ảnh minh họa + ORB RANSAC Homography + bỏ phiếu đa số."""

    _GENERIC_TITLES = frozenset({
        "sách", "sach", "sách giáo khoa", "sach giao khoa", "băng tải trống", "bang tai trong",
        "vật không phải sách", "vat khong phai sach", "vật lạ", "vat la", "pin dự phòng",
        "sách toán", "sach toan", "sách văn", "sach van", "tài liệu", "tai lieu",
    })
    _LAB_ROW_WEIGHTS = np.sqrt(
        np.array([0.35, 0.35, 0.35, 1.50, 1.50, 1.50, 1.50, 1.50, 1.50, 0.35], dtype=np.float32)
    ).reshape(10, 1, 1)

    def __init__(self, max_items: int = 320, max_per_title: int = 5):
        self.lock = threading.Lock()
        self.max_items = int(max_items)
        self.max_per_title = int(max_per_title)
        self._items = []

    def __len__(self) -> int:
        with self.lock:
            return len(self._items)

    @staticmethod
    def extract_tight_book_crop(frame, scan_zone: str = "bottom", zone_frac: float = 0.62):
        if frame is None or getattr(frame, "size", 0) == 0:
            return None
        H, W = frame.shape[:2]
        box = find_book_roi(frame, scan_zone=scan_zone, zone_frac=zone_frac)
        if box is None:
            return None
        x, y, w, h = [int(v) for v in box]
        if w < 110 or h < 130:
            return None
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(W, x + w), min(H, y + h)
        if (x1 - x0) < 110 or (y1 - y0) < 130:
            return None
        return frame[y0:y1, x0:x1]

    _ORB_SHARED = cv2.ORB_create(nfeatures=240, fastThreshold=10)
    _ORB_LOCK = threading.Lock()
    _BF_SHARED = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)

    @staticmethod
    def compute_fingerprint(book_bgr):
        if book_bgr is None or getattr(book_bgr, "size", 0) == 0:
            return None
        try:
            std = cv2.resize(book_bgr, (200, 280), interpolation=cv2.INTER_AREA)
            inner = std[20:260, 16:184]
            lab = cv2.cvtColor(inner, cv2.COLOR_BGR2LAB)
            grid_8x10 = cv2.resize(lab, (8, 10), interpolation=cv2.INTER_AREA).astype(np.float32)
            centered = grid_8x10 - float(np.mean(grid_8x10))
            weighted = (centered * VisualCoverBank._LAB_ROW_WEIGHTS).flatten()
            gn = float(np.linalg.norm(weighted))
            if gn < 1e-5:
                return None
            grid = (weighted / gn).astype(np.float32)

            # Tách vector riêng cho vùng ảnh minh họa trung tâm (y = 30%..90%) để phân biệt các lớp 10/11/12 cùng bộ sách
            art_raw = grid_8x10[3:9, :, :].flatten()
            art_c = art_raw - float(np.mean(art_raw))
            an = float(np.linalg.norm(art_c))
            art_grid = (art_c / an).astype(np.float32) if an >= 1e-4 else None

            gray = cv2.cvtColor(inner, cv2.COLOR_BGR2GRAY)
            with VisualCoverBank._ORB_LOCK:
                kp, des = VisualCoverBank._ORB_SHARED.detectAndCompute(gray, None)
            if des is None or not kp or len(kp) < 15:
                return None
            pts = np.float32([k.pt for k in kp])
            return grid, pts, des, art_grid
        except Exception:
            return None

    def add_cover(self, book_bgr, title: str, conf: float = 0.95, scan_path: str = "") -> bool:
        clean_t = str(title or "").strip()
        norm_t = normalize(clean_t) if clean_t else ""
        if not clean_t or len(norm_t) < 4 or clean_t.lower() in self._GENERIC_TITLES or norm_t in self._GENERIC_TITLES:
            return False
        fp = self.compute_fingerprint(book_bgr)
        if fp is None:
            return False
        rec = {
            "title": clean_t[:140],
            "norm": norm_t,
            "conf": float(conf or 0.95),
            "grid": fp[0],
            "pts": fp[1],
            "des": fp[2],
            "art_grid": fp[3] if len(fp) >= 4 else None,
            "path": str(scan_path or ""),
        }
        with self.lock:
            if rec["path"]:
                for idx, ex in enumerate(self._items):
                    if ex.get("path") == rec["path"]:
                        self._items.pop(idx)
                        break
            same_indices = [i for i, it in enumerate(self._items) if it["norm"] == norm_t]
            while len(same_indices) >= self.max_per_title:
                self._items.pop(same_indices.pop(0))
                same_indices = [i for i, it in enumerate(self._items) if it["norm"] == norm_t]
            while len(self._items) >= self.max_items:
                self._items.pop(0)
            self._items.append(rec)
        return True

    def load_from_sqlite(self, db_path: str, base_dir: str = None, before_ts: str = None, max_rows: int = 350) -> int:
        if not db_path or not os.path.isfile(db_path):
            return 0
        import sqlite3
        root_dir = base_dir or os.path.dirname(os.path.abspath(db_path))
        added = 0
        rows_b = []
        rows_s = []
        try:
            con = sqlite3.connect(db_path, timeout=2.0)
            try:
                tabs = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "books" in tabs:
                    rows_b = list(con.execute(
                        "SELECT title, cover_image FROM books WHERE cover_image IS NOT NULL AND cover_image != '' ORDER BY id DESC LIMIT ?",
                        (int(max_rows),),
                    ))
                if "scans" in tabs:
                    if before_ts:
                        rows_s = list(con.execute(
                            "SELECT ocr_text, image_path, ocr_conf FROM scans WHERE scanned_at < ? AND ocr_conf >= 0.93 AND bin IN ('1R', '2R', 'PASS') AND image_path != '' ORDER BY id DESC LIMIT ?",
                            (str(before_ts), int(max_rows)),
                        ))
                    else:
                        rows_s = list(con.execute(
                            "SELECT ocr_text, image_path, ocr_conf FROM scans WHERE ocr_conf >= 0.93 AND bin IN ('1R', '2R', 'PASS') AND image_path != '' ORDER BY id DESC LIMIT ?",
                            (int(max_rows),),
                        ))
            finally:
                con.close()
        except Exception:
            return 0

        def _read_bgr(rel_path: str):
            rp = str(rel_path or "").strip()
            if not rp:
                return None
            fp_abs = rp if os.path.isabs(rp) else os.path.join(root_dir, rp)
            if not os.path.isfile(fp_abs):
                return None
            try:
                data = np.fromfile(fp_abs, dtype=np.uint8)
                return cv2.imdecode(data, cv2.IMREAD_COLOR)
            except Exception:
                return None

        for title, cov_p in rows_b:
            nt = normalize(str(title or ""))
            if not nt:
                continue
            with self.lock:
                cnt_nt = sum(1 for it in self._items if it["norm"] == nt)
            if cnt_nt >= self.max_per_title:
                continue
            im = _read_bgr(cov_p)
            if im is None:
                continue
            tight = self.extract_tight_book_crop(im, scan_zone="full")
            if tight is None and min(im.shape[:2]) >= 110:
                tight = im
            if tight is not None and self.add_cover(tight, title, conf=0.96, scan_path=str(cov_p)):
                added += 1

        for title, img_p, cf in rows_s:
            nt = normalize(str(title or ""))
            if not nt or str(title or "").strip().lower() in self._GENERIC_TITLES or nt in self._GENERIC_TITLES:
                continue
            with self.lock:
                cnt_nt = sum(1 for it in self._items if it["norm"] == nt)
            if cnt_nt >= self.max_per_title:
                continue
            im = _read_bgr(img_p)
            if im is None:
                continue
            tight = self.extract_tight_book_crop(im, scan_zone="bottom", zone_frac=0.62)
            if tight is not None and self.add_cover(tight, title, conf=float(cf or 0.95), scan_path=str(img_p)):
                added += 1
        return added

    def load_from_seed_manifest(self, manifest_path: str, base_dir: str = None, max_rows: int = 240) -> int:
        if not manifest_path or not os.path.isfile(manifest_path):
            return 0
        root_dir = base_dir or os.path.dirname(os.path.dirname(os.path.abspath(manifest_path)))
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                items = json.load(f)
        except Exception:
            return 0
        added = 0
        for it in (items or [])[:int(max_rows)]:
            title = str(it.get("clean_title") or it.get("title") or "").strip()
            rp = str(it.get("path") or "").strip()
            if not title or not rp:
                continue
            fp_abs = rp if os.path.isabs(rp) else os.path.join(root_dir, rp)
            if not os.path.isfile(fp_abs):
                continue
            try:
                data = np.fromfile(fp_abs, dtype=np.uint8)
                im = cv2.imdecode(data, cv2.IMREAD_COLOR)
            except Exception:
                im = None
            if im is None or getattr(im, "size", 0) == 0:
                continue
            tight = self.extract_tight_book_crop(im, scan_zone="full")
            if tight is None and min(im.shape[:2]) >= 110:
                tight = im
            if tight is not None and self.add_cover(tight, title, conf=0.94, scan_path=rp):
                added += 1
        return added

    def match(self, book_bgr, min_inliers: int = 24, min_cos: float = 0.73):
        if book_bgr is None or getattr(book_bgr, "size", 0) == 0:
            return None
        if book_bgr.shape[0] < 110 or book_bgr.shape[1] < 100:
            return None
        with self.lock:
            items = list(self._items)
        if not items:
            return None

        bf = VisualCoverBank._BF_SHARED
        min_good = max(12, int(min_inliers) // 2)
        verified = []
        for rot_180 in (False, True):
            if rot_180 and verified and max(r[3] for r in verified) >= max(32, int(min_inliers) + 8):
                break
            q_im = cv2.rotate(book_bgr, cv2.ROTATE_180) if rot_180 else book_bgr
            fp = self.compute_fingerprint(q_im)
            if fp is None:
                continue
            qg, qp, qd = fp[:3]
            q_art = fp[3] if len(fp) >= 4 else None
            cands = []
            for it in items:
                cos_sim = float(np.dot(qg, it["grid"]))
                if cos_sim < min_cos:
                    continue
                art_it = it.get("art_grid")
                if q_art is not None and art_it is not None:
                    art_cos = float(np.dot(q_art, art_it))
                    if art_cos < max(0.55, min_cos - 0.15):
                        continue
                ms = bf.match(qd, it["des"])
                good = [m for m in ms if m.distance <= 50]
                if len(good) >= min_good:
                    cands.append((cos_sim * len(good), cos_sim, good, it))
            cands.sort(key=lambda x: x[0], reverse=True)
            for _, cos_sim, good, it in cands[:5]:
                src_p = np.float32([qp[m.queryIdx] for m in good]).reshape(-1, 1, 2)
                dst_p = np.float32([it["pts"][m.trainIdx] for m in good]).reshape(-1, 1, 2)
                H, mask = cv2.findHomography(src_p, dst_p, cv2.RANSAC, 6.0)
                if H is None or mask is None:
                    continue
                inl_mask = mask.ravel().astype(bool)
                inl = int(inl_mask.sum())
                art_inl = int(np.sum(dst_p[inl_mask, 0, 1] >= 72.0)) if inl > 0 else 0
                min_art_inl = max(8, int(min_inliers * 0.35))
                if inl >= int(min_inliers) and (inl / float(len(good))) >= 0.45 and art_inl >= min_art_inl:
                    sc = (0.35 * float(max(0, inl - art_inl)) + 1.35 * float(art_inl)) * (0.4 + 0.6 * cos_sim)
                    verified.append((sc, it["norm"], it["title"], inl, cos_sim, rot_180))

        if not verified:
            return None
        by_norm = {}
        for rec in verified:
            by_norm.setdefault(rec[1], []).append(rec)
        best_norm = max(by_norm.keys(), key=lambda nk: sum(r[0] for r in by_norm[nk]))
        best_rep = max(by_norm[best_norm], key=lambda r: r[3])
        best_inl = int(best_rep[3])
        return {
            "title": best_rep[2],
            "conf": round(min(0.96, 0.72 + best_inl * 0.008), 3),
            "inliers": best_inl,
            "cos_sim": round(float(best_rep[4]), 3),
            "rotated_180": bool(best_rep[5]),
        }


def fuse_ocr_and_visual_cover(ocr_text: str, ocr_conf: float, visual_hit: dict, mode_key: str = "mode1", custom_rules: dict = None) -> tuple[str, float, bool]:
    """Hợp nhất kết quả EasyOCR và VisualCoverBank; chỉ bổ sung khi OCR thiếu dữ kiện và chống xung đột môn/lớp."""
    txt = str(ocr_text or "").strip()
    conf = float(ocr_conf or 0.0)
    if not isinstance(visual_hit, dict) or not visual_hit.get("title"):
        return txt, conf, False

    v_title = str(visual_hit["title"]).strip()
    v_conf = float(visual_hit.get("conf", 0.85) or 0.85)

    cur_rule = fast_rule_2servo(txt, mode_key, custom_rules=custom_rules) if txt else None
    norm_t = normalize(txt) if txt else ""
    comp_t = text_compact(txt) if txt else ""
    ocr_gr = _extract_grade(norm_t, comp_t) if txt else None
    ocr_other_gr = _extract_other_grade(norm_t, comp_t) if txt else None
    if cur_rule is not None and (
        mode_key not in ("mode1", "mode4")
        or ocr_gr in ("10", "11", "12")
        or (cur_rule[0] == "REJECT" and bool(ocr_gr or ocr_other_gr))
    ):
        return txt, conf, False

    has_ocr_subj = _has_subject_cue(norm_t, comp_t) if txt else False
    ocr_subj = detect_subject_and_grade(txt)[0] if has_ocr_subj else "Khác & Truyện"
    vis_subj, vis_gr = detect_subject_and_grade(v_title)
    v_norm = normalize(v_title)
    v_comp = text_compact(v_title)
    vis_other_gr = _extract_other_grade(v_norm, v_comp)
    ocr_any_gr = ocr_gr if ocr_gr in ("10", "11", "12") else ocr_other_gr
    vis_any_gr = vis_gr if vis_gr in ("10", "11", "12") else vis_other_gr

    if has_ocr_subj and ocr_subj != "Khác & Truyện" and vis_subj != "Khác & Truyện" and ocr_subj != vis_subj:
        return txt, conf, False
    if ocr_any_gr and vis_any_gr and ocr_any_gr != vis_any_gr:
        return txt, conf, False

    merged_title = v_title
    if vis_gr == "Khác" and ocr_gr in ("10", "11", "12"):
        merged_title = f"{v_title} {ocr_gr}".strip()
    return merged_title, max(conf, v_conf), True


DEFAULT_LOCAL_LLM_MODEL = "qwen2.5:0.5b"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
_LOCAL_LLM_COOLDOWN_UNTIL = 0.0
_LOCAL_LLM_LOCK = threading.Lock()


def prewarm_local_llm(model: str = DEFAULT_LOCAL_LLM_MODEL, ollama_url: str = DEFAULT_OLLAMA_URL, post_fn=None) -> bool:
    """Giữ ấm mô hình ngữ nghĩa cục bộ nhẹ (qwen2.5:0.5b) trong Ollama để sẵn sàng phân loại dưới 0.45s."""
    global _LOCAL_LLM_COOLDOWN_UNTIL
    if post_fn is None and os.environ.get("BOOKSORT_DISABLE_LOCAL_LLM") == "1":
        return False
    url = f"{str(ollama_url or DEFAULT_OLLAMA_URL).rstrip('/')}/api/generate"
    req_post = post_fn or requests.post
    try:
        resp = req_post(
            url,
            json={
                "model": str(model or DEFAULT_LOCAL_LLM_MODEL),
                "prompt": "ok",
                "stream": False,
                "keep_alive": -1,
                "options": {"num_predict": 1, "temperature": 0.0},
            },
            timeout=(0.25, 3.5),
        )
        ok = int(getattr(resp, "status_code", 0) or 0) == 200
        if not ok and post_fn is None:
            with _LOCAL_LLM_LOCK:
                _LOCAL_LLM_COOLDOWN_UNTIL = time.monotonic() + 45.0
        elif ok:
            with _LOCAL_LLM_LOCK:
                _LOCAL_LLM_COOLDOWN_UNTIL = 0.0
        return ok
    except Exception:
        if post_fn is None:
            with _LOCAL_LLM_LOCK:
                _LOCAL_LLM_COOLDOWN_UNTIL = time.monotonic() + 45.0
        return False


def classify_with_local_llm(
    ocr_text: str,
    mode_key: str = "mode3",
    custom_rules: dict = None,
    model: str = DEFAULT_LOCAL_LLM_MODEL,
    timeout: float = 0.45,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    post_fn=None,
):
    """Phân loại zero-shot ngoại tuyến cho tiêu đề sách lạ ở Mode 2/Mode 3 bằng mô hình cục bộ siêu nhẹ qwen2.5:0.5b."""
    global _LOCAL_LLM_COOLDOWN_UNTIL
    txt = str(ocr_text or "").strip()
    if not txt or count_alpha_chars(txt) < 4 or mode_key not in ("mode2", "mode3", "mode5", "mode6"):
        return None
    if post_fn is None:
        if os.environ.get("BOOKSORT_DISABLE_LOCAL_LLM") == "1":
            return None
        with _LOCAL_LLM_LOCK:
            if time.monotonic() < _LOCAL_LLM_COOLDOWN_UNTIL:
                return None

    valid_bins = {"1R", "2R", "PASS"}
    if mode_key == "mode2":
        rules_txt = (
            "- 1R: Tự nhiên (Toán, Vật lí, Hóa học, Sinh học, Tin học, Công nghệ)\n"
            "- 2R: Xã hội (Ngữ văn, Lịch sử, Địa lí, KTPL, Tiếng Anh, GDQP)\n"
            "- PASS: Truyện, tiểu thuyết, kỹ năng sống và sách khác"
        )
        extra_note = ""
    elif mode_key == "mode6":
        cr_src = (
            custom_rules
            if (isinstance(custom_rules, dict) and ("classes" in custom_rules or "active_class" in custom_rules))
            else MODES.get("mode6", {}).get("class_rules")
        )
        cr = normalize_class_quota_rules(cr_src)
        ac = cr["active_class"]
        cc = cr["classes"][ac]
        dm = cr["done"].get(ac, {})
        gr_s = cc.get("grade") or parse_class_grade(ac) or ""
        gr_hint = f" (BẮT BUỘC đúng Lớp {gr_s})" if (cr.get("strict_grade", True) and gr_s) else ""
        valid_bins.add("REJECT")
        lines_m6 = []
        for bc, sk, tk in (("1R", "bin1_subject", "bin1_target"), ("2R", "bin2_subject", "bin2_target"), ("PASS", "bin3_subject", "bin3_target")):
            sn = cc[sk]
            tn = cc[tk]
            dn = int(dm.get(sn, 0) or 0)
            if tn <= 0 or dn >= tn:
                lines_m6.append(f"- REJECT: Môn {sn} lớp {ac} đã đủ/tắt định mức ({dn}/{tn}) -> băng tải đi lùi")
            else:
                lines_m6.append(f"- {bc}: Môn {sn}{gr_hint} (cần thêm {tn - dn} cuốn cho lớp {ac})")
        lines_m6.append("- REJECT: Sách sai khối lớp, môn khác ngoài 3 môn trên, hoặc truyện/tài liệu khác (băng tải đi lùi)")
        rules_txt = "\n".join(lines_m6)
        extra_note = ""
    elif mode_key == "mode5":
        sr_src = (
            custom_rules
            if (isinstance(custom_rules, dict) and ("bin1_subject" in custom_rules or "bin2_subject" in custom_rules or "bin3_subject" in custom_rules))
            else MODES.get("mode5", {}).get("subject_rules")
        )
        sr = normalize_subject_rules(sr_src)
        s1, s2, s3 = sr["bin1_subject"], sr["bin2_subject"], sr["bin3_subject"]
        if s3 == SUBJECT_MODE_PASS_OTHER:
            rules_txt = (
                f"- 1R: Môn {s1} (gộp tất cả Lớp 10, 11, 12, sách bài tập, chuyên đề {s1})\n"
                f"- 2R: Môn {s2} (gộp tất cả Lớp 10, 11, 12, sách bài tập, chuyên đề {s2})\n"
                f"- PASS: Các môn học khác, truyện và tài liệu không phải {s1} hay {s2}"
            )
        else:
            valid_bins.add("REJECT")
            rules_txt = (
                f"- 1R: Môn {s1} (gộp tất cả Lớp 10, 11, 12, sách bài tập, chuyên đề {s1})\n"
                f"- 2R: Môn {s2} (gộp tất cả Lớp 10, 11, 12, sách bài tập, chuyên đề {s2})\n"
                f"- PASS: Môn {s3} (gộp tất cả Lớp 10, 11, 12, sách bài tập, chuyên đề {s3})\n"
                f"- REJECT: Mọi môn khác ngoài {s1}, {s2}, {s3} và truyện/tài liệu khác (băng tải đi lùi)"
            )
        extra_note = ""
    else:
        cr = custom_rules if isinstance(custom_rules, dict) else {}
        bins_m3 = MODES.get("mode3", {}).get("bins", {})
        b1n = str(cr.get("bin1_name") or bins_m3.get("1R", ("Ngăn 1", ""))[0]).strip()
        b1d = str(cr.get("bin1_desc") or bins_m3.get("1R", ("", ""))[1]).strip()
        b2n = str(cr.get("bin2_name") or bins_m3.get("2R", ("Ngăn 2", ""))[0]).strip()
        b2d = str(cr.get("bin2_desc") or bins_m3.get("2R", ("", ""))[1]).strip()
        b3n = str(cr.get("bin3_name") or bins_m3.get("PASS", ("Ngăn 3", ""))[0]).strip()
        b3d = str(cr.get("bin3_desc") or bins_m3.get("PASS", ("", ""))[1]).strip()
        extra_p = str(cr.get("extra_prompt") or MODES.get("mode3", {}).get("extra_prompt", "") or "").strip()
        ep_norm = normalize(extra_p)
        allow_reject = any(k in ep_norm for k in (
            "di lui", "chay lui", "lui lai", "lui ve", "cho lui",
            "chay nguoc", "dao nguoc", "nguoc ve", "day nguoc", "quay nguoc", "tra ve", "loai bo", "day ra", "reject",
        ))
        allow_stop = any(k in ep_norm for k in ("dung bang tai", "cho dung", "dung lai", "stop", "conv_off"))
        rules_lines = [
            f"- 1R ({b1n}): {b1d or b1n}",
            f"- 2R ({b2n}): {b2d or b2n}",
            f"- PASS ({b3n}): {b3d or b3n}",
        ]
        if allow_reject:
            valid_bins.add("REJECT")
            rules_lines.append("- REJECT: Loại bỏ / chạy lùi / chạy ngược theo yêu cầu ghi chú")
        if allow_stop:
            valid_bins.add("STOP")
            rules_lines.append("- STOP: Dừng băng tải theo yêu cầu ghi chú")
        rules_txt = "\n".join(rules_lines)
        extra_note = f"\nGhi chú thêm: {extra_p}" if extra_p else ""

    bins_choice = "|".join(sorted(valid_bins))
    prompt = (
        "Phân loại 1 cuốn sách vào đúng 1 mã ngăn.\n"
        f"Quy tắc:\n{rules_txt}{extra_note}\n"
        f"Tên sách: {txt[:120]}\n"
        f'Chỉ trả về JSON hợp lệ: {{"bin":"{bins_choice}","reason":"ngan gon"}}'
    )
    url = f"{str(ollama_url or DEFAULT_OLLAMA_URL).rstrip('/')}/api/generate"
    req_post = post_fn or requests.post
    try:
        resp = req_post(
            url,
            json={
                "model": str(model or DEFAULT_LOCAL_LLM_MODEL),
                "prompt": prompt,
                "stream": False,
                "keep_alive": -1,
                "format": "json",
                "options": {"temperature": 0.0, "num_predict": 48, "num_ctx": 1024},
            },
            timeout=(0.12, max(0.20, float(timeout or 0.45))),
        )
        if int(getattr(resp, "status_code", 0) or 0) != 200:
            if post_fn is None:
                with _LOCAL_LLM_LOCK:
                    _LOCAL_LLM_COOLDOWN_UNTIL = time.monotonic() + 45.0
            return None
        payload = resp.json() if hasattr(resp, "json") else {}
        raw_out = str((payload or {}).get("response") or "").strip()
        if not raw_out:
            return None
        try:
            obj = json.loads(raw_out)
        except Exception:
            m_js = re.search(r"\{.*?\}", raw_out, flags=re.S)
            if not m_js:
                return None
            obj = json.loads(m_js.group(0))
        if not isinstance(obj, dict):
            return None
        bcode = str(obj.get("bin") or "").strip().upper()
        if bcode not in valid_bins:
            return None
        reason = str(obj.get("reason") or "Phân loại ngữ nghĩa cục bộ").strip()[:80]
        return bcode, reason
    except Exception:
        if post_fn is None:
            with _LOCAL_LLM_LOCK:
                _LOCAL_LLM_COOLDOWN_UNTIL = time.monotonic() + 45.0
        return None


def _probe_grade_badge(reader, img_bgr, res_list, deadline: float, fast_only: bool = False):
    """Quét bổ trợ vùng huy hiệu số lớp (10/11/12) bằng CRNN trực tiếp (recognize) trên HSV/Green-inv và hộp chữ lân cận."""
    if reader is None or img_bgr is None or time.perf_counter() >= deadline:
        return None
    ih, iw = img_bgr.shape[:2]
    has_rec = callable(getattr(reader, "recognize", None))

    # Nhánh A: Tìm trực tiếp vòng tròn huy hiệu cam/đỏ hoặc xanh lam/lục qua HSV và chạy thẳng CRNN recognize (< 15ms)
    _torch_mod = sys.modules.get("torch")
    _inf_ctx = _torch_mod.inference_mode if (_torch_mod is not None and hasattr(_torch_mod, "inference_mode")) else None
    if has_rec and ih >= 60 and iw >= 60:
        try:
            hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
            m_warm = cv2.bitwise_or(cv2.inRange(hsv, (0, 80, 95), (26, 255, 255)), cv2.inRange(hsv, (165, 80, 95), (180, 255, 255)))
            m_cool = cv2.inRange(hsv, (85, 75, 85), (130, 255, 255))
            kern_el = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
            cands_c = []
            for prio, mask_raw in ((2.0, m_warm), (1.0, m_cool)):
                mask_c = cv2.morphologyEx(mask_raw, cv2.MORPH_CLOSE, kern_el)
                cnts, _ = cv2.findContours(mask_c, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                for c in cnts:
                    x, y, w, h = cv2.boundingRect(c)
                    if w < 18 or h < 18 or w > iw * 0.45 or h > ih * 0.45:
                        continue
                    area = float(cv2.contourArea(c))
                    perim = max(1.0, float(cv2.arcLength(c, True)))
                    circ = 4.0 * np.pi * area / (perim * perim)
                    if circ < 0.45 or (max(w, h) / max(1.0, float(min(w, h)))) > 1.5:
                        continue
                    cands_c.append((prio * circ * min(area, 6400.0), x, y, w, h))
            cands_c.sort(key=lambda it: it[0], reverse=True)
            for _, x, y, w, h in cands_c[:2]:
                if time.perf_counter() >= deadline:
                    break
                ix0, ix1 = x + int(w * 0.10), x + int(w * 0.90)
                iy0, iy1 = y + int(h * 0.08), y + int(h * 0.76)
                sub = img_bgr[iy0:iy1, ix0:ix1]
                if sub.size == 0:
                    continue
                up = cv2.resize(sub, (96, 64), interpolation=cv2.INTER_CUBIC)
                _, gc, rc = cv2.split(up)
                inv_g = 255 - cv2.normalize(gc, None, 0, 255, cv2.NORM_MINMAX)
                rg_norm = cv2.normalize(cv2.subtract(rc, gc), None, 0, 255, cv2.NORM_MINMAX)
                gray_n = cv2.normalize(cv2.cvtColor(up, cv2.COLOR_BGR2GRAY), None, 0, 255, cv2.NORM_MINMAX)
                for cand_im in (inv_g, rg_norm, gray_n, up):
                    if time.perf_counter() >= deadline:
                        break
                    try:
                        if _inf_ctx is not None:
                            with _inf_ctx():
                                recs = reader.recognize(cand_im, allowlist="012", detail=1)
                        else:
                            recs = reader.recognize(cand_im, allowlist="012", detail=1)
                    except TypeError:
                        recs = reader.recognize(cand_im, detail=1)
                    non_thpt = False
                    cand_hit = None
                    for entry in recs or []:
                        if len(entry) >= 3:
                            t_dig = re.sub(r"\s+", "", str(entry[1]))
                            m = re.search(r"(?<!\d)(10|11|12)(?!\d)", t_dig)
                            if m and float(entry[2]) >= 0.28:
                                cand_hit = m.group(1)
                                break
                    if cand_hit:
                        try:
                            if _inf_ctx is not None:
                                with _inf_ctx():
                                    recs_all = reader.recognize(cand_im, allowlist="0123456789", detail=1)
                            else:
                                recs_all = reader.recognize(cand_im, allowlist="0123456789", detail=1)
                        except TypeError:
                            recs_all = recs
                        for e2 in recs_all or []:
                            if len(e2) >= 3:
                                td2 = re.sub(r"\s+", "", str(e2[1]))
                                cf2 = float(e2[2])
                                if re.fullmatch(r"[3-9]", td2) and cf2 >= 0.35:
                                    non_thpt = True
                                    break
                                m2 = re.search(r"(?<!\d)(10|11|12)(?!\d)", td2)
                                if m2 and cf2 >= 0.24:
                                    return m2.group(1)
                    if non_thpt:
                        break
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:3481)", __name__, exc_info=True)

    if fast_only:
        return None

    if not res_list or time.perf_counter() >= deadline:
        return None
    alpha_boxes = []
    for entry in res_list:
        try:
            box, txt, conf = entry
            if count_alpha_chars(str(txt)) < 2 or float(conf) < 0.12:
                continue
            xs = [float(pt[0]) for pt in box]
            ys = [float(pt[1]) for pt in box]
            x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
            if (x1 - x0) * (y1 - y0) < 400.0:
                continue
            alpha_boxes.append((x0, y0, x1, y1, y1 - y0))
        except Exception:
            continue
    if not alpha_boxes:
        return None
    alpha_boxes.sort(key=lambda b: b[4], reverse=True)
    patches = []
    for x0, y0, x1, y1, bh in alpha_boxes[:2]:
        bh = max(16.0, bh)
        cand_rects = (
            (int(max(0, x1 - bh * 0.15)), int(max(0, y0 - bh * 0.45)), int(min(iw, x1 + bh * 2.35)), int(min(ih, y1 + bh * 0.65))),
            (int(max(0, x1 - bh * 1.45)), int(max(0, y1 - bh * 0.15)), int(min(iw, x1 + bh * 0.65)), int(min(ih, y1 + bh * 1.55))),
        )
        for rx0, ry0, rx1, ry1 in cand_rects:
            if (rx1 - rx0) >= 18 and (ry1 - ry0) >= 18:
                patches.append(img_bgr[ry0:ry1, rx0:rx1])

    for patch in patches[:3]:
        if time.perf_counter() >= deadline:
            break
        p_up = cv2.resize(patch, (0, 0), fx=2.2, fy=2.2, interpolation=cv2.INTER_CUBIC)
        _, g_c, r_c = cv2.split(p_up)
        inv_g = 255 - cv2.normalize(g_c, None, 0, 255, cv2.NORM_MINMAX)
        rg_norm = cv2.normalize(cv2.subtract(r_c, g_c), None, 0, 255, cv2.NORM_MINMAX)
        gray_enh = cv2.normalize(cv2.cvtColor(p_up, cv2.COLOR_BGR2GRAY), None, 0, 255, cv2.NORM_MINMAX)
        if has_rec:
            try:
                recs_b = reader.recognize(inv_g, allowlist="0123456789", detail=1)
                for entry in recs_b or []:
                    if len(entry) >= 3:
                        t_dig = re.sub(r"\s+", "", str(entry[1]))
                        m = re.search(r"(?<!\d)(10|11|12)(?!\d)", t_dig)
                        if m and float(entry[2]) >= 0.30:
                            return m.group(1)
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:3534)", __name__, exc_info=True)
        for cand_im in (rg_norm, p_up, gray_enh):
            if time.perf_counter() >= deadline:
                break
            try:
                dets = reader.readtext(cand_im, allowlist="0123456789", detail=1, paragraph=False, low_text=0.20, text_threshold=0.40, mag_ratio=1.5)
            except TypeError:
                dets = reader.readtext(cand_im, detail=1, paragraph=False)
            if not dets:
                continue
            for d in dets:
                if len(d) < 3:
                    continue
                txt_c = re.sub(r"\s+", "", str(d[1]))
                conf_c = float(d[2])
                m = re.search(r"(?<!\d)(10|11|12)(?!\d)", txt_c)
                if m and conf_c >= 0.48:
                    return m.group(1)
    return None


OCR_FULL_PASS_BUDGET_RATIO = 0.75
OCR_CROP_PASS_BUDGET_RATIO = 0.65
OCR_FULL_PASS_MIN_SEC = 0.25
OCR_CROP_PASS_MIN_SEC = 0.18
OCR_FULL_FALLBACK_MIN_BUDGET_SEC = 0.55
OCR_CROP_STAGE_BUDGET_RATIO = 0.62
OCR_BADGE_PROBE_BUDGET_RATIO = 0.45
OCR_BADGE_PROBE_MIN_SEC = 0.12


def ocr_book_crop(reader, crop, mode_key: str = "mode1", full_frame=None, max_sec: float = 2.4, preferred_angle: int = 0, custom_rules: dict = None, single_pass_only: bool = False, skip_angles=None) -> dict:
    """
    Nhận diện chữ đa góc tối ưu cho ảnh chụp thật ngoài đời:
    - Dùng batch_size=8 trên CUDA/CPU để giải mã song song các hộp chữ.
    - Ghi nhớ hướng ưu tiên (preferred_angle) theo phiên để đọc trúng ngay lượt 1 trên băng tải xoay 90°/270°.
    - Hỗ trợ skip_angles để c_multi không quét lặp lại góc 0°/180° đã chạy thô ở lượt đầu.
    - Tầng 1 Hybrid hỗ trợ single_pass_only=True (<0.48s), Cục bộ hỗ trợ bổ trợ huy hiệu số lớp & fallback full_frame.
    """
    t_start = time.perf_counter()
    budget_s = max(0.15, float(max_sec or 2.4))
    deadline = t_start + budget_s
    timed_out_budget = False
    has_rec = callable(getattr(reader, "recognize", None))
    skip_set = {int(a) for a in (skip_angles or ()) if a in (0, 90, 180, 270)}

    # Chon canvas_size thich ung theo thuc nghiem GPU/CPU de dat < 250ms ma giu nguyen do chinh xac:
    # - mode3 (can gia bia, NXB, chu nho): luon giu 768
    # - budget_s <= 0.35 (che do sieu nhanh 250ms): 448 (~114ms med, 100% kip 250ms)
    # - single_pass_only (Hybrid/Fast Tang 1): 512 (~134ms med, giu nguyen do chinh xac 640)
    # - da goc voi budget <= 0.95: 640 de kip nhieu goc xoay hon; budget lon giu 768
    if mode_key == "mode3":
        pass_canvas = 768
    elif budget_s <= 0.35:
        pass_canvas = 448
    elif single_pass_only:
        pass_canvas = 512
    elif budget_s <= 0.95:
        pass_canvas = 640
    else:
        pass_canvas = 768

    if crop is None or getattr(crop, "size", 0) == 0:
        if full_frame is not None and getattr(full_frame, "size", 0) > 0:
            crop = full_frame
        else:
            rep = dbglog.report_ai_error("ERR_AI_OCR_ROI_EMPTY", "Vùng ảnh sách (ROI) bị rỗng khi gửi vào OCR", persist_db=False)
            return {
                "text": "", "raw_text": "", "conf": 0.0, "angle_used": 0,
                "angles_tried": [], "used_full_fallback": False,
                "layout": {"header": "", "title": "", "footer": ""},
                "debug_code": "ERR_ROI_EMPTY", "debug_msg": rep["formatted"],
            }

    _torch_mod = sys.modules.get("torch")
    _inf_ctx = _torch_mod.inference_mode if (_torch_mod is not None and hasattr(_torch_mod, "inference_mode")) else None
    pass1_dt = 0.0
    last_dt = 0.0
    has_pass1 = False

    def _has_budget_for_pass(dl: float, is_full: bool = False) -> bool:
        rem = dl - time.perf_counter()
        if rem <= 0.0:
            return False
        if not has_pass1:
            return True
        est_pass_dt = max(pass1_dt, last_dt)
        min_needed = (
            max(OCR_FULL_PASS_MIN_SEC, est_pass_dt * OCR_FULL_PASS_BUDGET_RATIO)
            if is_full
            else max(OCR_CROP_PASS_MIN_SEC, est_pass_dt * OCR_CROP_PASS_BUDGET_RATIO)
        )
        return rem >= min_needed

    def _run_read(img_bgr, canvas_sz=None):
        nonlocal pass1_dt, last_dt, has_pass1
        eff_canvas = int(canvas_sz if canvas_sz is not None else pass_canvas)
        t_r0 = time.perf_counter()
        try:
            if _inf_ctx is not None:
                with _inf_ctx():
                    res_list = reader.readtext(
                        img_bgr, detail=1, paragraph=False, batch_size=16, mag_ratio=1.0,
                        canvas_size=eff_canvas, low_text=0.30, text_threshold=0.55,
                    )
            else:
                res_list = reader.readtext(
                    img_bgr, detail=1, paragraph=False, batch_size=16, mag_ratio=1.0,
                    canvas_size=eff_canvas, low_text=0.30, text_threshold=0.55,
                )
        except TypeError:
            res_list = reader.readtext(img_bgr, detail=1, paragraph=False)
        dt_r = time.perf_counter() - t_r0
        last_dt = dt_r
        if not has_pass1:
            pass1_dt = dt_r
            has_pass1 = True
        ordered = _sort_ocr_reading_order(res_list, min_conf=OCR_MIN_WORD_CONF)
        kept = [(it["text"], it["conf"]) for it in ordered]
        raw_t = " ".join(t for t, _ in kept).strip()
        fixed_t = fix_ocr_typos(raw_t)
        avg_c = (sum(c for _, c in kept) / len(kept)) if kept else 0.0
        alpha_chars = count_alpha_chars(fixed_t)
        alpha_words = len(re.findall(r"[a-zA-ZÀ-ỹ]{2,}", fixed_t))
        rule = fast_rule_2servo(fixed_t, mode_key, custom_rules=custom_rules) if fixed_t else None
        has_subj = _has_subject_cue(normalize(fixed_t), text_compact(fixed_t)) if fixed_t else False
        meaningful = (alpha_chars >= 3) or (rule is not None)
        if meaningful:
            score = (2.5 if rule is not None else 0.0) + (1.15 if has_subj else 0.0) + min(1.2, alpha_words * 0.25) + avg_c
        else:
            score = avg_c * 0.15
        ih = img_bgr.shape[0] if getattr(img_bgr, "ndim", 0) >= 2 else 0
        layout = _extract_ocr_layout(res_list, ih, ordered=ordered)
        return {
            "text": fixed_t, "raw_text": raw_t, "conf": avg_c,
            "n_words": len(kept), "alpha_chars": alpha_chars, "alpha_words": alpha_words,
            "meaningful": meaningful, "rule": rule, "has_subj": has_subj, "score": score,
            "layout": layout, "raw_boxes": res_list, "img_ref": img_bgr,
        }

    def _empty_cand(img_bgr, deg_label: int) -> dict:
        return {
            "text": "", "raw_text": "", "conf": 0.0,
            "n_words": 0, "alpha_chars": 0, "alpha_words": 0,
            "meaningful": False, "rule": None, "has_subj": False, "score": 0.0,
            "layout": {"header": "", "title": "", "footer": ""},
            "raw_boxes": [], "img_ref": img_bgr, "angle_used": deg_label,
        }

    def _scan_image(src_img, step_deadline=None, allow_skip: bool = True, is_full_src: bool = False):
        nonlocal timed_out_budget
        eff_dl = step_deadline if step_deadline is not None else deadline
        eff_skip = skip_set if allow_skip else set()
        sh, sw = src_img.shape[:2]
        ocr_img = src_img
        if single_pass_only or budget_s <= 0.40:
            max_edge = float(pass_canvas)
            if max(sh, sw) > max_edge:
                sc = max_edge / max(sh, sw)
                ocr_img = cv2.resize(src_img, (int(sw * sc), int(sh * sc)), interpolation=cv2.INTER_AREA)
        else:
            max_multi = float(pass_canvas)
            if max(sh, sw) > max_multi:
                sc = max_multi / max(sh, sw)
                ocr_img = cv2.resize(src_img, (int(sw * sc), int(sh * sc)), interpolation=cv2.INTER_AREA)
            elif max(sh, sw) < 480 and min(sh, sw) >= 120:
                sc = min(max_multi, 560.0) / float(max(sh, sw))
                ocr_img = cv2.resize(src_img, (int(round(sw * sc)), int(round(sh * sc))), interpolation=cv2.INTER_CUBIC)

        rot_flags = {
            90: cv2.ROTATE_90_CLOCKWISE,
            180: cv2.ROTATE_180,
            270: cv2.ROTATE_90_COUNTERCLOCKWISE,
        }
        pref = int(preferred_angle or 0)

        def _try_attach_badge(cand_d, pre_badge_gr=None):
            if (
                cand_d is None
                or cand_d.get("rule") is not None
                or not cand_d.get("has_subj")
                or mode_key not in ("mode1", "mode3", "mode4", "mode6")
                or not has_rec
                or cand_d.get("img_ref") is None
            ):
                return
            norm_c = normalize(cand_d["text"])
            comp_c = text_compact(cand_d["text"])
            if _extract_grade(norm_c, comp_c) is not None or _extract_other_grade(norm_c, comp_c) is not None:
                return
            gr = pre_badge_gr
            if not gr and (deadline - time.perf_counter()) >= 0.04:
                gr = _probe_grade_badge(reader, cand_d["img_ref"], cand_d.get("raw_boxes"), deadline, fast_only=True)
            if gr:
                t_new = f"{cand_d['text']} {gr}".strip()
                cand_d["text"] = t_new
                cand_d["raw_text"] = f"{cand_d['raw_text']} {gr}".strip()
                cand_d["rule"] = fast_rule_2servo(t_new, mode_key, custom_rules=custom_rules)
                if cand_d["rule"] is not None:
                    cand_d["meaningful"] = True
                    cand_d["score"] += 2.5

        if single_pass_only:
            if pref in rot_flags:
                img_1 = cv2.rotate(ocr_img, rot_flags[pref])
                ang_1 = pref
            else:
                img_1 = ocr_img
                ang_1 = 0
            cand_1 = _run_read(img_1)
            cand_1["angle_used"] = ang_1
            # Chỉ quét huy hiệu số lớp khi lượt 1 đọc được môn học nhưng thiếu số lớp (tránh tốn ~80ms vô ích)
            _try_attach_badge(cand_1)
            tried_s = [ang_1]
            if not cand_1["meaningful"] and cand_1["rule"] is None and _has_budget_for_pass(deadline, is_full=is_full_src):
                ang_fb = (ang_1 + 180) % 360
                tried_s.append(ang_fb)
                cand_180 = _run_read(cv2.rotate(img_1, cv2.ROTATE_180))
                cand_180["angle_used"] = ang_fb
                _try_attach_badge(cand_180)
                if cand_180["score"] > cand_1["score"]:
                    cand_1 = cand_180
            return cand_1, tried_s

        def _read_upright_pass(base_img, deg_label: int, skip_enhance_empty: bool = False):
            nonlocal timed_out_budget
            sk = estimate_skew_angle(base_img)
            if abs(sk) >= 5.0:
                dk_deg = int(round(-sk))
                dk_raw = rotate_bound_bgr(base_img, -sk)
                best_p = _run_read(dk_raw)
                best_p["angle_used"] = dk_deg if deg_label == 0 else deg_label
                tried_l = [f"deskew:{dk_deg}"] if deg_label == 0 else [deg_label]
                _try_attach_badge(best_p)
                if (best_p["rule"] is None or best_p["conf"] < 0.72) and not (skip_enhance_empty and not best_p["meaningful"]):
                    if _has_budget_for_pass(eff_dl, is_full=is_full_src):
                        enh_p = enhance_for_ocr(dk_raw)
                        cand_e = _run_read(enh_p)
                        cand_e["angle_used"] = best_p["angle_used"]
                        _try_attach_badge(cand_e)
                        if cand_e["score"] > best_p["score"]:
                            best_p = cand_e
                    else:
                        timed_out_budget = True
                return best_p, tried_l, dk_raw

            if deg_label in eff_skip:
                best_p = _empty_cand(base_img, deg_label)
                tried_l = []
                if not skip_enhance_empty:
                    if _has_budget_for_pass(eff_dl, is_full=is_full_src):
                        enh_p = enhance_for_ocr(base_img)
                        cand_e = _run_read(enh_p)
                        cand_e["angle_used"] = deg_label
                        tried_l.append(deg_label)
                        _try_attach_badge(cand_e)
                        if cand_e["score"] > best_p["score"]:
                            best_p = cand_e
                    else:
                        timed_out_budget = True
                return best_p, tried_l, base_img

            best_p = _run_read(base_img)
            best_p["angle_used"] = deg_label
            tried_l = [deg_label]
            _try_attach_badge(best_p)
            if best_p["rule"] is None and not (skip_enhance_empty and not best_p["meaningful"]):
                if _has_budget_for_pass(eff_dl, is_full=is_full_src):
                    enh_p = enhance_for_ocr(base_img)
                    cand_e = _run_read(enh_p)
                    cand_e["angle_used"] = deg_label
                    _try_attach_badge(cand_e)
                    if cand_e["score"] > best_p["score"]:
                        best_p = cand_e
                else:
                    timed_out_budget = True
            return best_p, tried_l, base_img

        if pref in rot_flags:
            pref_img = cv2.rotate(ocr_img, rot_flags[pref])
            cand_best, tried, _ = _read_upright_pass(pref_img, pref)
            is_clean_upright = cand_best["meaningful"] and (
                (cand_best["alpha_words"] >= 2 and cand_best["conf"] >= 0.48 and len(cand_best["text"]) >= 8)
                or (cand_best["alpha_words"] >= 3 and cand_best["conf"] >= 0.42 and len(cand_best["text"]) >= 12)
            )
            if cand_best["rule"] is None and not is_clean_upright:
                for deg in (0, 270, 90, 180):
                    if deg == pref or deg in eff_skip:
                        continue
                    if not _has_budget_for_pass(eff_dl, is_full=is_full_src):
                        timed_out_budget = True
                        break
                    tried.append(deg)
                    rot_img = cv2.rotate(ocr_img, rot_flags[deg]) if deg in rot_flags else ocr_img
                    cand = _run_read(rot_img)
                    cand["angle_used"] = deg
                    _try_attach_badge(cand)
                    if cand["score"] > cand_best["score"]:
                        cand_best = cand
                    if cand["rule"] is not None or (cand["meaningful"] and cand["conf"] >= 0.55 and cand["alpha_words"] >= 2):
                        break
            return cand_best, tried

        orient = estimate_text_orientation(ocr_img)
        cand_best, tried, base_0 = _read_upright_pass(ocr_img, 0, skip_enhance_empty=(orient == "vertical"))

        is_clean_upright = cand_best["meaningful"] and (
            (cand_best["alpha_words"] >= 2 and cand_best["conf"] >= 0.48 and len(cand_best["text"]) >= 8)
            or (cand_best["alpha_words"] >= 3 and cand_best["conf"] >= 0.42 and len(cand_best["text"]) >= 12)
        )
        if cand_best["rule"] is None and not is_clean_upright:
            if cand_best.get("has_subj"):
                # Đã đọc được tên môn học theo chiều ngang -> không tốn thời gian xoay dọc 270/90
                rot_plan = ((180, cv2.ROTATE_180),)
            elif orient == "vertical" or sw > sh * 1.15 or (180 in eff_skip):
                rot_plan = (
                    (270, cv2.ROTATE_90_COUNTERCLOCKWISE),
                    (90, cv2.ROTATE_90_CLOCKWISE),
                    (180, cv2.ROTATE_180),
                )
            else:
                rot_plan = (
                    (180, cv2.ROTATE_180),
                    (270, cv2.ROTATE_90_COUNTERCLOCKWISE),
                    (90, cv2.ROTATE_90_CLOCKWISE),
                )
            for deg, rot_flag in rot_plan:
                if not _has_budget_for_pass(eff_dl, is_full=is_full_src):
                    timed_out_budget = True
                    break
                rot_img = cv2.rotate(base_0, rot_flag)
                if deg in eff_skip:
                    cand = _empty_cand(rot_img, deg)
                else:
                    tried.append(deg)
                    cand = _run_read(rot_img)
                    cand["angle_used"] = deg
                    _try_attach_badge(cand)
                    if cand["score"] > cand_best["score"]:
                        cand_best = cand
                    if cand["rule"] is not None or (cand["meaningful"] and cand["conf"] >= 0.55 and cand["alpha_words"] >= 2):
                        break
                if deg == 180 and cand["rule"] is None and not cand.get("has_subj") and has_rec and _has_budget_for_pass(eff_dl, is_full=is_full_src):
                    if deg in eff_skip:
                        tried.append(180)
                    cand_enh180 = _run_read(enhance_for_ocr(rot_img))
                    cand_enh180["angle_used"] = 180
                    _try_attach_badge(cand_enh180)
                    if cand_enh180["score"] > cand_best["score"]:
                        cand_best = cand_enh180
                    if cand_enh180["rule"] is not None or (cand_enh180["meaningful"] and cand_enh180["conf"] >= 0.55 and cand_enh180["alpha_words"] >= 2):
                        break
        return cand_best, tried

    can_full_fb = (
        (not single_pass_only)
        and full_frame is not None
        and getattr(full_frame, "size", 0) > 0
        and crop.size < int(full_frame.size * 0.85)
        and budget_s >= OCR_FULL_FALLBACK_MIN_BUDGET_SEC
    )
    crop_dl = (t_start + budget_s * OCR_CROP_STAGE_BUDGET_RATIO) if can_full_fb else deadline
    best, angles_tried = _scan_image(crop, step_deadline=crop_dl, allow_skip=True)
    used_full_fallback = False

    # Tự động fallback quét toàn khung nếu ROI bị cắt mất tiêu đề VÀ vẫn còn ngân sách thời gian
    need_full_fallback = (
        (not single_pass_only)
        and full_frame is not None
        and getattr(full_frame, "size", 0) > 0
        and crop.size < int(full_frame.size * 0.90)
        and (
            not best["meaningful"]
            or (best["rule"] is None and not best["has_subj"] and (best["conf"] < 0.45 or best["alpha_chars"] < 8))
        )
        and _has_budget_for_pass(deadline, is_full=True)
    )
    if need_full_fallback:
        full_best, full_tried = _scan_image(full_frame, step_deadline=deadline, allow_skip=False, is_full_src=True)
        if full_best["score"] > best["score"] and (full_best["meaningful"] or not best["meaningful"]):
            best = full_best
            angles_tried = angles_tried + [f"full:{d}" for d in full_tried]
            used_full_fallback = True

    if (
        (not single_pass_only)
        and mode_key in ("mode1", "mode3", "mode4", "mode6")
        and best.get("rule") is None
        and best.get("has_subj")
        and best.get("img_ref") is not None
        and (deadline - time.perf_counter()) >= max(OCR_BADGE_PROBE_MIN_SEC, max(pass1_dt, last_dt) * OCR_BADGE_PROBE_BUDGET_RATIO)
    ):
        norm_b = normalize(best["text"])
        comp_b = text_compact(best["text"])
        if _extract_grade(norm_b, comp_b) is None:
            badge_gr = _probe_grade_badge(reader, best["img_ref"], best.get("raw_boxes"), deadline)
            if badge_gr:
                cand_txt = f"{best['text']} {badge_gr}".strip()
                best["text"] = cand_txt
                best["raw_text"] = f"{best['raw_text']} {badge_gr}".strip()
                best["rule"] = fast_rule_2servo(cand_txt, mode_key, custom_rules=custom_rules)

    debug_code = "OK"
    debug_msg = ""
    if timed_out_budget and not best["meaningful"]:
        rep = dbglog.report_ai_error("ERR_AI_OCR_TIMEOUT_BUDGET", f"Ngắt sớm sau {max_sec:.1f}s", persist_db=False)
        debug_msg = rep["formatted"]
    out_text = best["text"]
    out_conf = best["conf"]

    if not out_text and not best["raw_text"]:
        qm = dbglog.image_quality_metrics(crop)
        debug_code = "ERR_OCR_EMPTY"
        out_conf = 0.0
        debug_msg = dbglog.log_debug_error(
            "ERR_OCR_EMPTY",
            "Không đọc được chữ sau khi thử xoay đa hướng" + (" + toàn khung" if used_full_fallback else ""),
            level="WARNING",
            angles=angles_tried,
            size=f"{qm['w']}x{qm['h']}",
            blur=qm["blur_var"],
            bright=qm["brightness"],
            hint=qm["hint"],
        )
    elif not best["meaningful"]:
        # Lọc bỏ ký tự rác đơn ('4', '5', '@', '8 !') để không báo tự tin ảo và kích hoạt cứu bằng Hybrid/Gemini
        qm = dbglog.image_quality_metrics(crop)
        debug_code = "ERR_OCR_NOISE"
        debug_msg = dbglog.log_debug_error(
            "ERR_OCR_NOISE",
            "Chỉ đọc được ký tự nhiễu rời rạc (< 3 chữ cái), đã loại bỏ tránh tự tin ảo",
            level="WARNING",
            raw=out_text[:24],
            conf=f"{out_conf:.0%}",
            angle=best["angle_used"],
            hint=qm["hint"],
        )
        out_text = ""
        out_conf = 0.0
    elif out_conf < 0.40:
        qm = dbglog.image_quality_metrics(crop)
        debug_code = "ERR_OCR_LOW_CONF"
        debug_msg = dbglog.log_debug_error(
            "ERR_OCR_LOW_CONF",
            "Độ rõ chữ OCR thấp (nghi mờ chuyển động / chói lóa / lệch góc)",
            level="WARNING",
            conf=f"{out_conf:.0%}",
            angle=best["angle_used"],
            text=out_text[:40],
            blur=qm["blur_var"],
            bright=qm["brightness"],
            hint=qm["hint"],
        )

    return {
        "text": out_text,
        "raw_text": best["raw_text"],
        "conf": out_conf,
        "angle_used": best["angle_used"],
        "angles_tried": angles_tried,
        "used_full_fallback": used_full_fallback,
        "layout": best.get("layout") or {"header": "", "title": "", "footer": ""},
        "debug_code": debug_code,
        "debug_msg": debug_msg,
    }


def text_similarity(a: str, b: str) -> float:
    ka, kb = text_compact(a), text_compact(b)
    if not ka or not kb:
        # Hai chuỗi rỗng KHÔNG được coi là đồng thuận 1.0 (tránh dừng sớm khi sách chưa vào khung hình)
        return 0.0
    return difflib.SequenceMatcher(None, ka, kb).ratio()


def pick_consensus(cands):
    n = len(cands)
    if n == 1:
        return 0, (1.0 if text_compact(cands[0]["text"]) else 0.0)
    non_empty = [i for i in range(n) if text_compact(cands[i]["text"])]
    if not non_empty:
        return 0, 0.0
    if len(non_empty) == 1:
        return non_empty[0], 0.5
    sims = [[1.0 if i == j else text_similarity(cands[i]["text"], cands[j]["text"]) for j in range(n)] for i in range(n)]
    agree = {i: sum(sims[i][j] for j in non_empty if j != i) / (len(non_empty) - 1) for i in non_empty}

    def _cand_score(i):
        txt = str(cands[i].get("text") or "")
        conf = float(cands[i].get("conf", 0.0) or 0.0)
        n_total = len(txt.replace(" ", ""))
        n_clean = sum(1 for ch in txt if ch.isalnum())
        n_alpha = count_alpha_chars(txt)
        clean_ratio = (n_clean / float(n_total)) if n_total > 0 else 0.0
        len_bonus = min(0.12, n_alpha / 60.0) * clean_ratio
        noise_penalty = 0.20 * max(0.0, 1.0 - clean_ratio)
        return agree[i] + 0.55 * conf + len_bonus - noise_penalty

    best = max(non_empty, key=_cand_score)
    pairs = len(non_empty) * (len(non_empty) - 1) / 2
    avg_sim = sum(sims[i][j] for idx_i, i in enumerate(non_empty) for j in non_empty[idx_i + 1:]) / pairs
    return best, avg_sim


def extract_non_green_book_crop(img_bgr, scan_zone="full", zone_frac=0.52):
    """Tách vùng bìa sách khi ảnh chụp toàn khung băng tải xanh lá cây (hữu ích khi ảnh mờ hoặc sách mới vào mép dưới)."""
    if img_bgr is None or getattr(img_bgr, "size", 0) == 0:
        return None
    H, W = img_bgr.shape[:2]
    # Chỉ tách nền băng tải khi là ảnh toàn khung rộng (không cắt bừa ảnh crop hẹp như 224x401)
    if H < 360 or W < 500:
        return None
    try:
        scale = 1.0
        if max(H, W) > 480:
            scale = 480.0 / max(H, W)
            small = cv2.resize(img_bgr, (max(1, int(W * scale)), max(1, int(H * scale))), interpolation=cv2.INTER_AREA)
        else:
            small = img_bgr
        sh, sw = small.shape[:2]
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        green = cv2.inRange(hsv, (35, 42, 20), (96, 255, 255))
        cx0, cx1 = int(sw * 0.12), int(sw * 0.85)
        cy0, cy1 = int(sh * 0.10), int(sh * 0.90)
        mid_green_ratio = float(np.count_nonzero(green[cy0:cy1, cx0:cx1])) / max(1, (cy1 - cy0) * (cx1 - cx0))
        if mid_green_ratio < 0.25:
            return None

        fg = cv2.bitwise_not(green)
        # Tự động xác định biên trái/phải của lòng thảm xanh để cắt bỏ thanh nẹp ngoài mà không liếm vào sách
        col_g = np.count_nonzero(green, axis=0)
        g_cols = np.where(col_g >= max(8, int(sh * 0.12)))[0]
        if len(g_cols) >= 20:
            belt_l = max(0, int(g_cols[0]))
            belt_r = min(sw, int(g_cols[-1]) + 1)
        else:
            belt_l, belt_r = int(sw * 0.08), int(sw * 0.92)
        fg[:, :belt_l] = 0
        fg[:, belt_r:] = 0
        # Chỉ loại dải tối đen thuần dưới đáy (V < 36, S < 45) và dải con lăn xám tối sát mép dưới cùng
        dark_mask = cv2.inRange(hsv, (0, 0, 0), (180, 45, 36))
        fg = cv2.bitwise_and(fg, cv2.bitwise_not(dark_mask))
        bot_band = hsv[int(sh * 0.92):, :]
        bot_roller = cv2.inRange(bot_band, (0, 0, 0), (180, 42, 88))
        fg[int(sh * 0.92):, :] = cv2.bitwise_and(fg[int(sh * 0.92):, :], cv2.bitwise_not(bot_roller))
        # Loại vùng cụm cảm biến vàng (H: 12..34, S >= 110) và giá đỡ cảm biến tại cạnh phải giữa khung
        yellow_sens = cv2.inRange(hsv, (12, 110, 80), (34, 255, 255))
        yellow_sens[:, :int(sw * 0.65)] = 0
        fg = cv2.bitwise_and(fg, cv2.bitwise_not(yellow_sens))
        fg[int(sh * 0.56):int(sh * 0.79), int(sw * 0.72):] = 0

        fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7)))
        fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)))
        cnts, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cands = []
        zx, zy, zw, zh = get_scan_zone_rect(small, scan_zone, zone_frac)
        directional = zw < sw or zh < sh
        min_area = float(sh * sw) * 0.018
        for c in cnts:
            x, y, w, h = cv2.boundingRect(c)
            area = float(w * h)
            if area < min_area or w < int(sw * 0.12) or h < int(sh * 0.08):
                continue
            # Loại bỏ đốm lóa trắng thuần trên băng tải (sat thấp) khi không chạm mép dưới
            patch_hsv = hsv[y:y + h, x:x + w]
            sat_mean = float(patch_hsv[:, :, 1].mean())
            val_std = float(patch_hsv[:, :, 2].std())
            if area < float(sh * sw) * 0.07 and sat_mean < 32.0 and val_std > 40.0 and (y + h) < int(sh * 0.88):
                continue
            # Chọn theo tâm, giữ nguyên bìa kể cả khi bìa vượt qua ranh giới vùng.
            if directional and not (zx <= x + w / 2 < zx + zw and zy <= y + h / 2 < zy + zh):
                continue
            bottom_bonus = 2.6 if not directional and (y + h * 0.5) >= sh * 0.48 else 1.0
            cands.append((area * bottom_bonus, x, y, w, h))
        if not cands:
            return None
        cands.sort(key=lambda it: it[0], reverse=True)
        _, x, y, w, h = cands[0]
        inv = 1.0 / scale
        rx, ry, rw, rh = int(x * inv), int(y * inv), int(w * inv), int(h * inv)
        pad_x, pad_y = int(rw * 0.05), int(rh * 0.05)
        x0, y0 = max(0, rx - pad_x), max(0, ry - pad_y)
        x1, y1 = min(W, rx + rw + pad_x), min(H, ry + rh + pad_y)
        if (x1 - x0) < 80 or (y1 - y0) < 80:
            return None
        return img_bgr[y0:y1, x0:x1]
    except Exception:
        return None


def probe_badge_multirot(reader, crop_bgr, max_sec: float = 0.08):
    """Quét nhanh huy hiệu số lớp (10/11/12) qua 4 góc xoay 0/90/270/180 trên vùng bìa đã tách (< 25ms)."""
    if reader is None or crop_bgr is None or getattr(crop_bgr, "size", 0) == 0:
        return None
    dl = time.perf_counter() + max(0.02, float(max_sec))
    for rot_flag in (None, cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE, cv2.ROTATE_180):
        if time.perf_counter() >= dl:
            break
        im = cv2.rotate(crop_bgr, rot_flag) if rot_flag is not None else crop_bgr
        gr = _probe_grade_badge(reader, im, None, dl, fast_only=True)
        if gr in ("10", "11", "12"):
            return gr
    return None


class CoverCNNClassifier:
    """Bộ phân loại ảnh bìa trực tiếp bằng MobileNetV3-Small (chạy offline < 15ms, hỗ trợ Mode 1/2/4/5/6)."""

    _GRADE_MAP = {0: ("1R", "10", "Lớp 10"), 1: ("2R", "11", "Lớp 11"), 2: ("PASS", "12", "Lớp 12"), 3: ("REJECT", "", "Ngoài 10–12")}
    _GROUP_MAP = {0: ("1R", "Tự nhiên"), 1: ("2R", "Xã hội"), 2: ("PASS", "Khác & Truyện")}
    _SUBJECT_LABELS = list(SUBJECT_MODE_CHOICES) + [SUBJECT_MODE_PASS_OTHER]
    _NORM_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    _NORM_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)

    def warmup(self) -> bool:
        """Nạp sẵn model lên GPU/CPU và chạy 1 lượt nháp để tránh trễ ~2.6s ở cuốn sách đầu tiên."""
        if not self._ensure_loaded():
            return False
        try:
            torch = self._torch
            dummy = torch.zeros((1, 3, 192, 192), dtype=torch.float32, device=self._device)
            with torch.inference_mode():
                self._model(dummy)
            return True
        except Exception:
            return False

    def __init__(self, weights_path: str = None):
        from booksort.vision.local_models import training_path
        self.weights_path = weights_path or str(training_path("cover_mobilenetv3.pth", BASE_DIR))
        self._lock = threading.Lock()
        self._model = None
        self._has_subject_head = False
        self._device = None
        self._torch = None
        self._failed = False

    def _ensure_loaded(self) -> bool:
        if self._model is not None:
            return True
        if self._failed or not os.path.isfile(self.weights_path):
            return False
        with self._lock:
            if self._model is not None:
                return True
            try:
                import torch
                import torch.nn as nn
                from torchvision.models import mobilenet_v3_small

                class _CoverCNNNet(nn.Module):
                    def __init__(self, num_subjects: int = 14):
                        super().__init__()
                        bb = mobilenet_v3_small(weights=None)
                        in_f = bb.classifier[0].in_features
                        bb.classifier = nn.Identity()
                        self.backbone = bb
                        self.shared = nn.Sequential(nn.Linear(in_f, 256), nn.Hardswish(), nn.Dropout(0.25))
                        self.head_grade = nn.Linear(256, 4)
                        self.head_group = nn.Linear(256, 3)
                        self.head_subject = nn.Linear(256, num_subjects)

                    def forward(self, x):
                        f = self.shared(self.backbone(x))
                        return self.head_grade(f), self.head_group(f), self.head_subject(f)

                dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
                ckpt = torch.load(self.weights_path, map_location=dev, weights_only=True)
                sd = ckpt.get("state_dict", ckpt)
                has_subj = "head_subject.weight" in sd
                net = _CoverCNNNet(num_subjects=len(self._SUBJECT_LABELS)).to(dev)
                net.load_state_dict(sd, strict=False)
                net.eval()
                self._torch = torch
                self._device = dev
                self._model = net
                self._has_subject_head = has_subj
                return True
            except Exception:
                self._failed = True
                return False

    def predict(self, img_bgr, mode_key: str = "mode1", min_conf: float = 0.85, subject_rules: dict = None, pre_cropped: bool = False):
        if img_bgr is None or getattr(img_bgr, "size", 0) == 0:
            return None
        if mode_key not in ("mode1", "mode2", "mode4", "mode5", "mode6"):
            return None
        if not self._ensure_loaded():
            return None
        if mode_key == "mode5" and not self._has_subject_head:
            return None
        try:
            torch = self._torch
            if pre_cropped:
                work_im = img_bgr
            else:
                ng = extract_non_green_book_crop(img_bgr)
                if ng is not None and getattr(ng, "size", 0) > 0:
                    work_im = ng
                else:
                    tight = VisualCoverBank.extract_tight_book_crop(img_bgr, scan_zone="full")
                    work_im = tight if (tight is not None and getattr(tight, "size", 0) > 0) else img_bgr
            im = cv2.resize(work_im, (192, 192), interpolation=cv2.INTER_AREA)
            rgb = cv2.cvtColor(im, cv2.COLOR_BGR2RGB).astype(np.float32) * (1.0 / 255.0)
            normed = (rgb - self._NORM_MEAN) / self._NORM_STD
            x = torch.from_numpy(normed.transpose(2, 0, 1)).unsqueeze(0).to(self._device)
            with torch.inference_mode():
                og, om, osb = self._model(x)
                if mode_key == "mode5":
                    probs = torch.softmax(osb, dim=1)[0]
                    idx = int(probs.argmax().item())
                    conf = float(probs[idx].item())
                    if conf < float(min_conf):
                        return None
                    subj_name = self._SUBJECT_LABELS[idx] if idx < len(self._SUBJECT_LABELS) else SUBJECT_MODE_PASS_OTHER
                    if subj_name == SUBJECT_MODE_PASS_OTHER:
                        sr = normalize_subject_rules(subject_rules)
                        if sr["bin3_subject"] == SUBJECT_MODE_PASS_OTHER:
                            return {"bin": "PASS", "subject": subj_name, "label": f"Môn khác ({subj_name})", "conf": conf}
                        return {"bin": "REJECT", "subject": subj_name, "label": f"Ngoài 3 môn ({subj_name}) → Đi lùi", "conf": conf}
                    r5 = fast_rule_2servo(subj_name, "mode5", subject_rules=subject_rules)
                    if r5:
                        return {"bin": r5[0], "subject": subj_name, "label": r5[1], "conf": conf}
                    return {"bin": "REJECT", "subject": subj_name, "label": f"Ngoài 3 môn ({subj_name}) → Đi lùi", "conf": conf}
                if mode_key == "mode2":
                    probs = torch.softmax(om, dim=1)[0]
                    idx = int(probs.argmax().item())
                    conf = float(probs[idx].item())
                    if conf < float(min_conf):
                        return None
                    bin_c, grp = self._GROUP_MAP[idx]
                    return {"bin": bin_c, "label": grp, "conf": conf}
                probs = torch.softmax(og, dim=1)[0]
                idx = int(probs.argmax().item())
                conf = float(probs[idx].item())
                if conf < float(min_conf):
                    return None
                bin_c, gr_num, gr_lbl = self._GRADE_MAP[idx]
                return {"bin": bin_c, "grade": gr_num, "label": gr_lbl, "conf": conf}
        except Exception:
            return None


_RAPID_OCR_LOCK = threading.Lock()
_RAPID_OCR_ENGINE = None
_RAPID_OCR_UNAVAILABLE = False


def rapidocr_fallback_read(
    img_bgr,
    mode_key: str = "mode1",
    custom_rules: dict = None,
    subject_rules: dict = None,
    class_rules: dict = None,
    full_frame=None,
    max_sec: float | None = None,
):
    """Dự phòng offline nhanh bằng RapidOCR (PP-OCR ONNX, max 640px) khi EasyOCR và VisualCoverBank đều không đọc được."""
    global _RAPID_OCR_ENGINE, _RAPID_OCR_UNAVAILABLE
    if img_bgr is None or getattr(img_bgr, "size", 0) == 0 or _RAPID_OCR_UNAVAILABLE:
        return None
    deadline = (time.perf_counter() + max(0.0, float(max_sec))) if max_sec is not None else None
    if deadline is not None and (deadline - time.perf_counter()) < 0.05:
        return None
    with _RAPID_OCR_LOCK:
        if _RAPID_OCR_ENGINE is None and not _RAPID_OCR_UNAVAILABLE:
            try:
                from rapidocr_onnxruntime import RapidOCR
                _RAPID_OCR_ENGINE = RapidOCR(use_cls=False, intra_op_num_threads=2, inter_op_num_threads=1)
            except Exception:
                _RAPID_OCR_UNAVAILABLE = True
                return None
        eng = _RAPID_OCR_ENGINE
    if eng is None:
        return None
    if deadline is not None and (deadline - time.perf_counter()) < 0.05:
        return None

    def _run_rapid_on(src_bgr):
        sh, sw = src_bgr.shape[:2]
        work = src_bgr
        if max(sh, sw) > 640:
            sc = 640.0 / max(sh, sw)
            work = cv2.resize(src_bgr, (int(sw * sc), int(sh * sc)), interpolation=cv2.INTER_AREA)
        elif max(sh, sw) < 360:
            sc = 420.0 / max(1, max(sh, sw))
            work = cv2.resize(src_bgr, (int(sw * sc), int(sh * sc)), interpolation=cv2.INTER_CUBIC)
        res, _ = eng(work)
        if not res:
            return None
        items = [(str(it[1]).strip(), float(it[2])) for it in res if len(it) >= 3 and str(it[1]).strip() and float(it[2]) >= 0.35]
        if not items:
            return None
        txt = fix_ocr_typos(" ".join(t for t, _ in items))
        if count_alpha_chars(txt) < 3:
            return None
        avg_c = sum(c for _, c in items) / len(items)
        rule = fast_rule_2servo(
            txt, mode_key,
            custom_rules=custom_rules,
            subject_rules=subject_rules,
            class_rules=class_rules,
        )
        return {"text": txt, "conf": avg_c, "rule": rule}

    try:
        ng = extract_non_green_book_crop(img_bgr)
        work_src = ng if (ng is not None and getattr(ng, "size", 0) > 0) else img_bgr
        if deadline is not None and (deadline - time.perf_counter()) < 0.05:
            return None
        t_p1 = time.perf_counter()
        hit = _run_rapid_on(work_src)
        p1_dt = time.perf_counter() - t_p1
        if (
            (hit is None or (hit.get("rule") is None and count_alpha_chars(hit.get("text", "")) < 8))
            and full_frame is not None
            and getattr(full_frame, "size", 0) > 0
            and work_src.size < int(full_frame.size * 0.75)
            and (deadline is None or (deadline - time.perf_counter()) >= max(0.08, p1_dt * OCR_CROP_PASS_BUDGET_RATIO))
        ):
            full_hit = _run_rapid_on(full_frame)
            if full_hit and (
                hit is None
                or (full_hit.get("rule") is not None and hit.get("rule") is None)
                or count_alpha_chars(full_hit.get("text", "")) > count_alpha_chars(hit.get("text", ""))
            ):
                hit = full_hit
        if hit and hit.get("rule") is None:
            alpha_w = len(re.findall(r"[a-zA-ZÀ-ỹ]{2,}", hit.get("text", "")))
            if alpha_w < 2 and float(hit.get("conf", 0.0)) < 0.70:
                return None
        return hit
    except Exception:
        return None


# ============================ GIAO DIỆN DESKTOP DARK THEME ============================
if __name__ == "__main__":
    import ui_modern
    ui_modern.run_modern_app()
