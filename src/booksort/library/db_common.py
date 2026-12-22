# -*- coding: utf-8 -*-
"""Shared constants and pure helpers for LibraryDB and its repository mixins."""

from __future__ import annotations

import csv
import datetime
import difflib
import hashlib
import io
import json
import logging
import os
import re
import sqlite3
import threading
import time
import unicodedata
import uuid

from booksort.library import condition_compare as bcc
from booksort.core.paths import project_root as _project_root
from booksort.core.shelf_locator import resolve_shelf_location
from booksort.core.telemetry import build_scan_telemetry, summarize_telemetry
from booksort.library.dkcb_utils import (
    collect_dkcb_codes,
    expand_dkcb_range,
    format_dkcb_code,
    format_dkcb_segments,
    normalize_isbn,
    parse_dkcb_code,
)

BASE_DIR = os.environ.get("BOOKSORT_DATA_DIR") or _project_root()
DEFAULT_DB_PATH = os.path.join(BASE_DIR, "booksort_library.db")
BACKUPS_DIR = os.path.join(BASE_DIR, "backups")

DEFAULT_SUBJECTS = (
    "Toán", "Ngữ Văn", "Tiếng Anh", "Vật Lí", "Hóa Học", "Sinh Học",
    "Lịch Sử", "Địa Lí", "GDKT & PL", "Tin Học", "Công Nghệ",
    "HĐTN & HN", "GDQP & AN", "Khác & Truyện",
)
DEFAULT_GRADES = ("10", "11", "12")
VALID_BINS = ("1R", "2R", "PASS")
VALID_SCAN_BINS = ("1R", "2R", "PASS", "REJECT", "STOP", "EMPTY")
VALID_CONDITIONS = ("Tốt", "Cấn góc nhẹ", "Tróc bìa", "Rách / Hư hại")

SCHEMA_VERSION = 6
STATION_STATS_CATEGORY = "STATION_STATS"
_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_parse_dkcb_code = parse_dkcb_code

def _validate_sql_ident(name: str) -> str:
    """Kiểm tra tên bảng/cột SQLite hợp lệ để phòng ngừa ghép chuỗi ngoài danh sách an toàn."""
    s = str(name or "").strip()
    if not _SQL_IDENT_RE.fullmatch(s):
        raise ValueError(f"Định danh SQL không hợp lệ: {name!r}")
    return s

def now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def normalize_text(text: str) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFD", str(text).lower().replace("đ", "d"))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _compact_pattern_key(text: str) -> str:
    """Chuẩn hóa khóa bộ nhớ tự học không khoảng trắng (đồng bộ 1:1 với LearnStore.text_compact)."""
    return re.sub(r"[^a-z0-9]", "", normalize_text(text))


def fuzzy_match_score(query: str, target_text: str) -> float:
    """
    Chấm điểm khớp mờ (typo-tolerant, không phân biệt dấu) trong khoảng 0.0 -> 1.0:
      - Khớp chính xác chuỗi con -> >= 0.92
      - Sai chính tả 1-2 ký tự từng từ (VD: 'nug van', 'master marganta', 'toan 1o') -> 0.58 -> 0.90
    """
    qn = normalize_text(query)
    tn = normalize_text(target_text)
    if not qn or not tn:
        return 0.0
    if qn == tn:
        return 1.0
    if qn in tn:
        return 0.95
    q_tokens = [t for t in qn.split() if len(t) >= 2]
    t_tokens = [t for t in tn.split() if len(t) >= 2]
    if not q_tokens or not t_tokens:
        return difflib.SequenceMatcher(None, qn, tn).ratio()

    token_scores = []
    for qt in q_tokens:
        best = 0.0
        for tt in t_tokens:
            if qt == tt:
                best = 1.0
                break
            if qt in tt or tt in qt:
                best = max(best, 0.88)
            else:
                sim = difflib.SequenceMatcher(None, qt, tt).ratio()
                if sim > best:
                    best = sim
        token_scores.append(best)
    avg_tok = sum(token_scores) / len(token_scores)
    seq_sim = difflib.SequenceMatcher(None, qn, tn[: max(len(qn) + 30, 80)]).ratio()
    return round(max(avg_tok * 0.92, seq_sim), 4)


def _clean_bin(val: str, default: str = "PASS") -> str:
    b = str(val or default).strip().upper()
    if b == "1L":
        b = "1R"
    return b if b in VALID_BINS else default


def _clean_scan_bin(val: str, default: str = "PASS") -> str:
    b = str(val or default).strip().upper()
    if b == "1L":
        b = "1R"
    return b if b in VALID_SCAN_BINS else default


def _safe_int(val, default=None):
    if val is None or val == "":
        return default
    try:
        return int(float(str(val).replace(",", "").strip()))
    except (ValueError, TypeError):
        return default


def _safe_float(val, default=0.0):
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


_parse_dkcb_code = parse_dkcb_code


def _expand_dkcb_range_str(first_code: str, range_str: str, max_items: int = 2000) -> list[str]:
    """Khôi phục các mã ĐKCB từ chuỗi Mã Đoạn cũ (vd '(00001-00003)' hoặc '(GK00001-GK00005)')."""
    return expand_dkcb_range(range_str, first_code=first_code, max_items=max_items)


def _extract_slims_dict(raw) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            obj = json.loads(raw)
            return dict(obj) if isinstance(obj, dict) else {}
        except Exception:
            return {}
    return {}
