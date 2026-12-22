# -*- coding: utf-8 -*-
"""Sorting mode definitions (Mode 1..6), subject rules, and class-quota CSV rules."""

from __future__ import annotations

import copy
import csv
import difflib
import json
import logging
import math
import os
import re
import sys
import threading
import time
import unicodedata

import cv2
import numpy as np

from booksort.core import debug_logger as dbglog
from booksort.ocr.core import (
    SUBJECT_PATTERNS,
    _detect_subject_scored,
    _has_kw,
    fix_ocr_typos,
    normalize,
    text_compact,
)

_LOG = logging.getLogger("booksort.ocr.core")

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
