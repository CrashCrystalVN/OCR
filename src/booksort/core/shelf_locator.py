# -*- coding: utf-8 -*-
"""Ánh xạ sách sang vị trí Kệ – Tầng – Ô trong thư viện để hỗ trợ thu hồi & xếp giá nhanh."""

import json
import os
import re
import unicodedata

from booksort.core.paths import project_root as _project_root

_DEFAULT_SGK_SHELF = {
    "Toán": ("Khu A · SGK", "Kệ A1", "Ô 1"),
    "Vật Lí": ("Khu A · SGK", "Kệ A1", "Ô 2"),
    "Hóa Học": ("Khu A · SGK", "Kệ A1", "Ô 3"),
    "Sinh Học": ("Khu A · SGK", "Kệ A1", "Ô 4"),
    "Ngữ Văn": ("Khu A · SGK", "Kệ A2", "Ô 1"),
    "Lịch Sử": ("Khu A · SGK", "Kệ A2", "Ô 2"),
    "Địa Lí": ("Khu A · SGK", "Kệ A2", "Ô 3"),
    "GDKT & PL": ("Khu A · SGK", "Kệ A2", "Ô 4"),
    "Tiếng Anh": ("Khu A · SGK", "Kệ A3", "Ô 1"),
    "Tin Học": ("Khu A · SGK", "Kệ A3", "Ô 2"),
    "Công Nghệ": ("Khu A · SGK", "Kệ A3", "Ô 3"),
    "GDQP & AN": ("Khu A · SGK", "Kệ A3", "Ô 4"),
    "HĐTN & HN": ("Khu A · SGK", "Kệ A3", "Ô 5"),
}

_SUBJECT_PATTERNS = (
    ("Toán", ("toan", "giai tich", "hinh hoc", "dai so")),
    ("Vật Lí", ("vat li", "vat ly")),
    ("Hóa Học", ("hoa hoc",)),
    ("Sinh Học", ("sinh hoc",)),
    ("Ngữ Văn", ("ngu van",)),
    ("Lịch Sử", ("lich su",)),
    ("Địa Lí", ("dia li", "dia ly")),
    ("GDKT & PL", ("gdkt", "kinh te phap luat", "giao duc kinh te", "gdcd")),
    ("Tiếng Anh", ("tieng anh", "english", "global success", "friends global", "i learn")),
    ("Tin Học", ("tin hoc",)),
    ("Công Nghệ", ("cong nghe",)),
    ("GDQP & AN", ("quoc phong", "gdqp")),
    ("HĐTN & HN", ("trai nghiem", "huong nghiep", "hdtn")),
)


def _norm(text: str) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFD", str(text).lower().replace("đ", "d"))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", s)).strip()


def _load_custom_shelf_map() -> dict:
    base_dir = os.environ.get("BOOKSORT_DATA_DIR") or _project_root()
    path = os.path.join(base_dir, "shelf_map.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        return {}


def _infer_subject_and_grade(title: str, subject: str, grade: str) -> tuple:
    subj_clean = str(subject or "").strip()
    grade_clean = str(grade or "").strip()
    nt = _norm(f"{title} {subj_clean}")

    if subj_clean not in _DEFAULT_SGK_SHELF:
        for canonical, kws in _SUBJECT_PATTERNS:
            if any(kw in nt for kw in kws):
                subj_clean = canonical
                break

    if grade_clean not in ("10", "11", "12"):
        m = re.search(r"(?:lop\s*|^|\s)(10|11|12)(?:\b|\s|$)", nt)
        if m:
            grade_clean = m.group(1)
        else:
            grade_clean = ""

    return subj_clean, grade_clean


def resolve_shelf_location(
    title: str = "",
    subject: str = "",
    grade: str = "",
    bbk_code: str = "",
    category: str = "",
    custom_map: dict = None,
) -> dict:
    """
    Xác định vị trí lưu trữ trong thư viện (Khu · Kệ · Tầng · Ô) để thủ thư
    xếp sách trả về mà không cần tự tìm kiếm.
    """
    cmap = custom_map if isinstance(custom_map, dict) else _load_custom_shelf_map()
    subj_c, grade_c = _infer_subject_and_grade(title, subject, grade)

    # Ưu tiên bản đồ tùy biến từ shelf_map.json (nếu có)
    if cmap:
        for key in (f"{subj_c}::{grade_c}", subj_c, str(bbk_code or "").strip()):
            if key and isinstance(cmap.get(key), dict):
                entry = cmap[key]
                zone = str(entry.get("zone") or "Khu A").strip()
                shelf = str(entry.get("shelf") or "Kệ 1").strip()
                floor = str(entry.get("floor") or "Tầng 1").strip()
                slot = str(entry.get("slot") or "Ô 1").strip()
                return {
                    "zone": zone,
                    "shelf": shelf,
                    "floor": floor,
                    "slot": slot,
                    "label": f"{shelf} · {floor} · {slot} ({zone})",
                    "bbk_group": str(bbk_code or "").strip(),
                }

    # 1. SGK THPT (có khối lớp 10/11/12 và môn học chuẩn)
    if subj_c in _DEFAULT_SGK_SHELF and grade_c in ("10", "11", "12"):
        zone, shelf, slot = _DEFAULT_SGK_SHELF[subj_c]
        floor_num = {"10": "1", "11": "2", "12": "3"}[grade_c]
        floor = f"Tầng {floor_num}"
        return {
            "zone": zone,
            "shelf": shelf,
            "floor": floor,
            "slot": slot,
            "label": f"{shelf} · {floor} · {slot} ({zone})",
            "bbk_group": f"SGK {grade_c}",
        }

    # 2. Sách tham khảo / Văn học / Ngoại văn / Kỹ năng (Khu B)
    combined_norm = _norm(f"{title} {category} {subject} {bbk_code}")
    bbk = str(bbk_code or "").strip()

    def _has_kw(keywords) -> bool:
        for kw in keywords:
            if " " in kw:
                if kw in combined_norm:
                    return True
            elif re.search(rf"(?:^|\s){re.escape(kw)}(?:\s|$)", combined_norm):
                return True
        return False

    if _has_kw(("thieu nhi", "truyen tranh", "doraemon", "conan", "de men", "co tich")) or bbk.startswith("84"):
        zone, shelf, floor, slot, grp = ("Khu B · Tham khảo", "Kệ B1", "Tầng 2", "Ô 1", "Thiếu nhi / Văn học")
    elif _has_kw(("ky nang", "tam ly", "kinh te", "tai chinh", "khoi nghiep", "self help", "business")) or bbk.startswith(("65", "88")):
        zone, shelf, floor, slot, grp = ("Khu B · Tham khảo", "Kệ B2", "Tầng 1", "Ô 1", "Kỹ năng / Kinh tế")
    elif _has_kw(("van hoc", "tieu thuyet", "truyen", "tho", "hoi ky", "but ky", "du ky", "nhat ky", "tap ky", "novel", "fiction")) or bbk.startswith("8"):
        zone, shelf, floor, slot, grp = ("Khu B · Tham khảo", "Kệ B1", "Tầng 1", "Ô 1", "Văn học")
    elif _has_kw(("khoa hoc", "tin hoc", "lap trinh", "cong nghe", "toan", "vat li", "hoa hoc", "sinh hoc", "science", "programming")) or bbk.startswith(("5", "6")):
        zone, shelf, floor, slot, grp = ("Khu B · Tham khảo", "Kệ B2", "Tầng 2", "Ô 1", "KHTN / Công nghệ")
    elif _has_kw(("ngoai ngu", "tu dien", "ielts", "toeic", "english", "dictionary", "cambridge", "oxford")) or bbk.startswith("81"):
        zone, shelf, floor, slot, grp = ("Khu B · Tham khảo", "Kệ B3", "Tầng 1", "Ô 1", "Ngoại ngữ / Từ điển")
    elif _has_kw(("lich su", "dia ly", "triet hoc", "chinh tri", "phap luat", "history")) or bbk.startswith(("63", "66", "67")):
        zone, shelf, floor, slot, grp = ("Khu B · Tham khảo", "Kệ B3", "Tầng 2", "Ô 1", "Lịch sử / Xã hội")
    elif subj_c in _DEFAULT_SGK_SHELF:
        zone, shelf, slot = _DEFAULT_SGK_SHELF[subj_c]
        floor, grp = ("Tầng 1", f"Tham khảo {subj_c}")
    else:
        zone, shelf, floor, slot, grp = ("Khu B · Tham khảo", "Kệ B4", "Tầng 1", "Ô 1", "Tổng hợp")

    return {
        "zone": zone,
        "shelf": shelf,
        "floor": floor,
        "slot": slot,
        "label": f"{shelf} · {floor} · {slot} ({zone})",
        "bbk_group": grp,
    }
