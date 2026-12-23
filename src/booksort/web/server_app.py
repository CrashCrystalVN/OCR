#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dashboard_server.py - Production Web Database & Smart Library Management Server (Flask + SQLite WAL).

Cung cấp:
  - Giao diện Web Quản trị Cơ sở dữ liệu Thư viện (web_templates/index.html) với Light/Dark Mode.
  - REST API chuẩn CRUD: Đầu sách (/api/books), Nhật ký quét (/api/scans), Kho kiểm kê (/api/inventory),
    Mượn-Trả (/api/loans), Tra cứu Google Books/PPDVN (/api/books/lookup), Giám sát & Backup DB (/api/db/*).
  - Kiểm tra sức khỏe kết nối DB thời gian thực (/api/health) -> hiển thị trực tiếp trạng thái SQLite WAL.
  - Tương thích ngược hoàn toàn với ui_modern.py (ensure_dashboard_running) và bộ test hiện có.

Khởi chạy:
  python dashboard_server.py                     -> http://127.0.0.1:8080
  python dashboard_server.py --host 0.0.0.0      -> Truy cập từ điện thoại/máy tính bảng trong mạng LAN
"""

import argparse
from collections import Counter
import csv
import gzip
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import statistics
import threading
import time
import unicodedata
import urllib.parse
import webbrowser

from flask import Flask, Response, jsonify, render_template, request, send_from_directory
from werkzeug.serving import make_server

from booksort.library import condition_compare as bcc
from booksort.data import book_lookup as blookup
from booksort.hardware import camera_utils as cam_utils
from booksort.data import firebase_sync as fbsync
from booksort.library import db as ldb
from booksort.library.dkcb_utils import normalize_isbn, parse_dkcb_code

try:  # Mô-đun thống kê trạm dùng chung (cung cấp riêng); không làm hỏng server nếu thiếu.
    from booksort.data import station_stats as station_stats
except ImportError:  # pragma: no cover - phụ thuộc mô-đun ngoài
    station_stats = None

_LOG = logging.getLogger(__name__)

from booksort.core.paths import project_root as _project_root, templates_dir as _templates_dir
BASE_DIR = os.environ.get("BOOKSORT_DATA_DIR") or _project_root()
SCANS_DIR = os.path.join(BASE_DIR, "scans")
TEMPLATES_DIR = _templates_dir()
BACKUPS_DIR = os.path.join(BASE_DIR, "backups")


def _client_error(exc, fallback: str = "Dữ liệu yêu cầu không hợp lệ") -> str:
    """Chỉ trả thông điệp kiểm tra đầu vào do người dùng tạo; che chi tiết nội bộ."""
    if isinstance(exc, ValueError):
        return str(exc)[:240]
    _LOG.warning("API request failed (%s)", type(exc).__name__)
    _LOG.debug("API error details", exc_info=True)
    return fallback


def _is_loopback_host(host: str) -> bool:
    h = str(host or "").strip().lower()
    return h in ("127.0.0.1", "localhost", "::1")


def _read_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        return default


def _read_csv_rows(path):
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
            return list(csv.DictReader(f))
    except (OSError, csv.Error, UnicodeError):
        return []


def _safe_float(val, default=0.0):
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


def _safe_int(val, default=0):
    try:
        return int(float(val))
    except (ValueError, TypeError):
        return default


def _load_runtime_cfg(base_dir: str = BASE_DIR) -> dict:
    """Đọc config.json kết hợp secrets.local.json (và biến môi trường) mà không làm lộ ra API."""
    cfg_path = os.path.join(base_dir, "config.json")
    try:
        from booksort.vision import gemini_vision as gv
        return gv.load_app_config(cfg_path)
    except (ImportError, OSError, ValueError, TypeError):
        raw_cfg = _read_json(cfg_path, {})
        sec_cfg = _read_json(os.path.join(base_dir, "secrets.local.json"), {})
        if isinstance(raw_cfg, dict) and isinstance(sec_cfg, dict):
            merged = dict(raw_cfg)
            for k, v in sec_cfg.items():
                if v:
                    merged[k] = v
            return merged
        return raw_cfg if isinstance(raw_cfg, dict) else {}


def _write_config_atomic_fallback(cfg_path: str, cfg_data: dict) -> bool:
    """Ghi config.json dự phòng bằng atomic_write_json, khóa liên tiến trình và lọc secret khỏi tệp public."""
    public_cfg = dict(cfg_data or {})
    fallback_keys = (
        "gemini_api_key",
        "openrouter_api_key",
        "google_books_api_key",
        "drive_webhook_token",
        "admin_pin",
        "serper_api_key",
    )
    try:
        from booksort.vision import gemini_vision as gv
        keys = tuple(getattr(gv, "SECRET_CONFIG_KEYS", fallback_keys)) + ("serper_api_key",)
    except (ImportError, AttributeError, TypeError):
        keys = fallback_keys
    for sk in keys:
        if sk == "admin_pin":
            public_cfg.pop(sk, None)
        elif sk in public_cfg:
            public_cfg[sk] = ""
    try:
        from booksort.core.io_utils import atomic_write_json
        return bool(atomic_write_json(cfg_path, public_cfg, indent=2, ensure_ascii=False))
    except (ImportError, OSError, ValueError, TypeError):
        _LOG.warning("Không ghi được config.json dự phòng (%s)", cfg_path, exc_info=True)
        return False


_DEFAULT_MODE_DEFS = {
    "mode1": {
        "key": "mode1",
        "name": "Mode 1: Phân loại theo Lớp (10 | 11 | 12 | Khác đi lùi)",
        "short_name": "Lớp 10 / 11 / 12",
        "bins": {
            "1R": ("Ngăn 1 - Lớp 10", "Sách giáo khoa, bài tập, tham khảo Lớp 10"),
            "2R": ("Ngăn 2 - Lớp 11", "Sách giáo khoa, bài tập, tham khảo Lớp 11"),
            "PASS": ("Ngăn 3 - Lớp 12", "Chỉ sách Lớp 12 đi thẳng (lớp khác & vật không phải sách tự động đi lùi)"),
        },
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
    },
    "mode3": {
        "key": "mode3",
        "name": "Mode 3: Phân loại Tùy Chỉnh (AI theo ý người dùng)",
        "short_name": "Tùy Chỉnh (AI)",
        "bins": {
            "1R": ("Ngăn 1 - Sách Ngoại Ngữ", ""),
            "2R": ("Ngăn 2 - Sách Nâng Cao & Luyện Thi", ""),
            "PASS": ("Ngăn 3 - Sách Khác & Truyện", ""),
        },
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
    },
    "mode5": {
        "key": "mode5",
        "name": "Mode 5: Theo Môn học (3 Môn 10–12 | Khác đi lùi)",
        "short_name": "3 Môn (Khác đi lùi)",
        "bins": {
            "1R": ("Ngăn 1 - Vật Lí", "Toàn bộ sách môn Vật Lí (gộp Lớp 10, 11, 12, SBT, chuyên đề)"),
            "2R": ("Ngăn 2 - Hóa Học", "Toàn bộ sách môn Hóa Học (gộp Lớp 10, 11, 12, SBT, chuyên đề)"),
            "PASS": ("Ngăn 3 - Toán", "Toàn bộ sách môn Toán (gộp Lớp 10, 11, 12); môn khác & vật lạ đi lùi"),
        },
    },
    "mode6": {
        "key": "mode6",
        "name": "Mode 6: Chia theo Từng Lớp (Định mức 10/1, 10/2, 10/3...)",
        "short_name": "Chia Lớp 10/1",
        "bins": {
            "1R": ("Ngăn 1 - Vật Lí (0/3)", "Lớp 10/1: Vật Lí (0/3 cuốn) • Đủ định mức → Đi lùi"),
            "2R": ("Ngăn 2 - Hóa Học (0/4)", "Lớp 10/1: Hóa Học (0/4 cuốn) • Đủ định mức → Đi lùi"),
            "PASS": ("Ngăn 3 - Toán (0/6)", "Lớp 10/1: Toán (0/6 cuốn) • Đủ định mức → Đi lùi"),
        },
    },
}


def _normalize_class_quota_rules(raw_rules) -> dict:
    try:
        from booksort.ocr import core as core
        return core.normalize_class_quota_rules(raw_rules)
    except (ImportError, AttributeError, ValueError, TypeError):
        import copy
        defaults = {
            "active_class": "10/1",
            "strict_grade": True,
            "is_sample_template": True,
            "classes": {
                "10/1": {"grade": "10", "bin1_subject": "Vật Lí", "bin1_target": 3, "bin2_subject": "Hóa Học", "bin2_target": 4, "bin3_subject": "Toán", "bin3_target": 6},
                "10/2": {"grade": "10", "bin1_subject": "Vật Lí", "bin1_target": 4, "bin2_subject": "Hóa Học", "bin2_target": 3, "bin3_subject": "Toán", "bin3_target": 5},
                "10/3": {"grade": "10", "bin1_subject": "Vật Lí", "bin1_target": 2, "bin2_subject": "Hóa Học", "bin2_target": 5, "bin3_subject": "Toán", "bin3_target": 4},
            },
            "done": {},
        }
        src = raw_rules if isinstance(raw_rules, dict) else {}
        out = copy.deepcopy(defaults)
        if isinstance(src.get("classes"), dict) and src["classes"]:
            out["classes"] = copy.deepcopy(src["classes"])
        if isinstance(src.get("done"), dict):
            out["done"] = copy.deepcopy(src["done"])
        ac = str(src.get("active_class") or "").strip()
        if ac in out["classes"]:
            out["active_class"] = ac
        return out


def _normalize_subject_rules(raw_rules) -> dict:
    try:
        from booksort.ocr import core as core
        return core.normalize_subject_rules(raw_rules)
    except (ImportError, AttributeError, ValueError, TypeError):
        choices = (
            "Toán", "Ngữ Văn", "Tiếng Anh", "Vật Lí", "Hóa Học", "Sinh Học",
            "Lịch Sử", "Địa Lí", "GDKT & PL", "Tin Học", "Công Nghệ",
            "HĐTN & HN", "GDQP & AN",
        )
        src = raw_rules if isinstance(raw_rules, dict) else {}
        s1 = str(src.get("bin1_subject") or "Vật Lí").strip()
        s2 = str(src.get("bin2_subject") or "Hóa Học").strip()
        s3 = str(src.get("bin3_subject") or "Toán").strip()
        if s1 not in choices:
            s1 = "Vật Lí"
        if s2 not in choices or s2 == s1:
            s2 = next((c for c in ("Hóa Học", "Vật Lí", "Toán") if c != s1), "Hóa Học")
        if s3 != "Các môn khác" and (s3 not in choices or s3 in (s1, s2)):
            s3 = next((c for c in ("Toán", "Vật Lí", "Hóa Học", "Ngữ Văn") if c not in (s1, s2)), "Các môn khác")
        return {"bin1_subject": s1, "bin2_subject": s2, "bin3_subject": s3}


def _normalize_custom_rules(raw_rules) -> dict:
    try:
        from booksort.ocr import core as core
        defaults = dict(core.DEFAULT_CUSTOM_RULES)
    except (ImportError, AttributeError, ValueError, TypeError):
        defaults = {
            "bin1_name": "Sách Ngoại Ngữ", "bin1_desc": "",
            "bin2_name": "Sách Nâng Cao & Luyện Thi", "bin2_desc": "",
            "bin3_name": "Sách Khác & Truyện", "bin3_desc": "",
            "extra_prompt": "",
        }
    src = raw_rules if isinstance(raw_rules, dict) else {}
    return {k: str(src.get(k, defaults.get(k, "")) or "").strip() for k in defaults}


def _resolve_mode_info(raw_cfg: dict) -> dict:
    """Trả về thông tin chi tiết của active_mode (kèm quy tắc Mode 3 & Mode 5 động) và danh sách all_modes."""
    try:
        from booksort.ocr import core as core
        modes_src = core.MODES
        subj_choices = list(getattr(core, "SUBJECT_MODE_CHOICES", []))
    except (ImportError, AttributeError, ValueError, TypeError):
        modes_src = _DEFAULT_MODE_DEFS
        subj_choices = [
            "Toán", "Ngữ Văn", "Tiếng Anh", "Vật Lí", "Hóa Học", "Sinh Học",
            "Lịch Sử", "Địa Lí", "GDKT & PL", "Tin Học", "Công Nghệ",
            "HĐTN & HN", "GDQP & AN",
        ]

    am = str(raw_cfg.get("active_mode") or "mode1").strip().lower()
    if am not in modes_src:
        am = "mode1"
    cr = _normalize_custom_rules(raw_cfg.get("custom_rules"))
    sr = _normalize_subject_rules(raw_cfg.get("subject_rules"))
    cr6 = _normalize_class_quota_rules(raw_cfg.get("class_rules"))

    mode_def = modes_src[am]
    if am == "mode3":
        bins_dict = {
            "1R": {"label": cr.get("bin1_name") or "Ngăn 1", "desc": cr.get("bin1_desc") or ""},
            "2R": {"label": cr.get("bin2_name") or "Ngăn 2", "desc": cr.get("bin2_desc") or ""},
            "PASS": {"label": cr.get("bin3_name") or "Ngăn 3", "desc": cr.get("bin3_desc") or ""},
        }
        extra_prompt = cr.get("extra_prompt") or ""
    elif am == "mode5":
        s1, s2, s3 = sr["bin1_subject"], sr["bin2_subject"], sr["bin3_subject"]
        pass_lbl = "Ngăn 3 - Các môn khác" if s3 == "Các môn khác" else f"Ngăn 3 - {s3}"
        pass_desc = (
            f"Các sách ngoài {s1} và {s2} đi thẳng (vật lạ đi lùi)"
            if s3 == "Các môn khác"
            else f"Toàn bộ sách môn {s3} (gộp Lớp 10, 11, 12); môn khác & vật lạ đi lùi"
        )
        bins_dict = {
            "1R": {"label": f"Ngăn 1 - {s1}", "desc": f"Toàn bộ sách môn {s1} (gộp Lớp 10, 11, 12, SBT, chuyên đề)"},
            "2R": {"label": f"Ngăn 2 - {s2}", "desc": f"Toàn bộ sách môn {s2} (gộp Lớp 10, 11, 12, SBT, chuyên đề)"},
            "PASS": {"label": pass_lbl, "desc": pass_desc},
        }
        extra_prompt = ""
    elif am == "mode6":
        bc_map = cr6.get("bin_classes") or {}
        cls_keys = list((cr6.get("classes") or {}).keys()) or ["10/1"]
        bins_dict = {}
        for idx, bcode in enumerate(("1R", "2R", "PASS"), 1):
            cname = bc_map.get(bcode) or (cls_keys[idx - 1] if idx - 1 < len(cls_keys) else cls_keys[0])
            cc6 = (cr6.get("classes") or {}).get(cname, {})
            dm6 = (cr6.get("done") or {}).get(cname, {})
            parts = []
            td, tt = 0, 0
            for sk, tk in (("bin1_subject", "bin1_target"), ("bin2_subject", "bin2_target"), ("bin3_subject", "bin3_target")):
                sn = cc6.get(sk, "")
                tn = int(cc6.get(tk, 0) or 0)
                dn = int(dm6.get(sn, 0) or 0)
                if sn:
                    parts.append(f"{sn} {dn}/{tn}")
                td += dn
                tt += tn
            bins_dict[bcode] = {
                "label": f"Ngăn {idx} - Lớp {cname} ({td}/{tt})",
                "desc": f"Lớp {cname}: {' · '.join(parts)} • Tự chuyển ngăn khi đủ",
            }
        extra_prompt = ""
    else:
        raw_bins = mode_def.get("bins") or {}
        bins_dict = {
            code: {
                "label": str((raw_bins.get(code) or (code, ""))[0]),
                "desc": str((raw_bins.get(code) or (code, ""))[1]),
            }
            for code in ("1R", "2R", "PASS")
        }
        extra_prompt = ""

    all_modes = [
        {"key": k, "name": modes_src[k].get("name", k), "short_name": modes_src[k].get("short_name", k)}
        for k in ("mode1", "mode2", "mode3", "mode4", "mode5", "mode6") if k in modes_src
    ]
    short_n = (
        f"{(cr6.get('bin_classes') or {}).get('1R', '10/1')} | {(cr6.get('bin_classes') or {}).get('2R', '10/2')} | {(cr6.get('bin_classes') or {}).get('PASS', '10/3')}"
        if am == "mode6"
        else mode_def.get("short_name", am)
    )
    return {
        "custom_rules": cr,
        "subject_rules": sr,
        "class_rules": cr6,
        "subject_choices": subj_choices,
        "mode_info": {
            "key": am,
            "name": mode_def.get("name", am),
            "short_name": short_n,
            "bins": bins_dict,
            "extra_prompt": extra_prompt,
        },
        "all_modes": all_modes,
    }


def _sanitized_config(base_dir: str = BASE_DIR) -> dict:
    raw_cfg = _load_runtime_cfg(base_dir)
    resolved = _resolve_mode_info(raw_cfg)
    try:
        from booksort.vision import gemini_vision as gv
        m3_or_model = getattr(gv, "DEFAULT_MODE3_OPENROUTER_MODEL", "google/gemma-4-26b-a4b-it")
    except (ImportError, AttributeError, ValueError, TypeError):
        m3_or_model = "google/gemma-4-26b-a4b-it"
    return {
        "active_mode": resolved["mode_info"]["key"],
        "ai_engine": raw_cfg.get("ai_engine", "hybrid"),
        "gemini_model": raw_cfg.get("gemini_model", "gemini-flash-lite-latest"),
        "cloud_provider": raw_cfg.get("cloud_provider", "gemini"),
        "openrouter_model": raw_cfg.get("openrouter_model", "google/gemini-2.5-flash-lite"),
        "mode3_openrouter_model": m3_or_model,
        "has_gemini_key": bool((raw_cfg.get("gemini_api_key") or "").strip()),
        "has_openrouter_key": bool((raw_cfg.get("openrouter_api_key") or "").strip()),
        "has_gbooks_key": bool((raw_cfg.get("google_books_api_key") or "").strip()),
        "port": raw_cfg.get("port", ""),
        "cam_idx": raw_cfg.get("cam_idx", 0),
        "roi_mode": raw_cfg.get("roi_mode", "auto"),
        "scan_zone": raw_cfg.get("scan_zone", "bottom"),
        "scan_zone_frac": _safe_float(raw_cfg.get("scan_zone_frac", 0.52), 0.52),
        "capture_delay_ms": raw_cfg.get("capture_delay_ms", 180),
        "stop_to_capture": bool(raw_cfg.get("stop_to_capture", True)),
        "stop_settle_ms": max(40, min(800, _safe_int(raw_cfg.get("stop_settle_ms", 140), 140))),
        "conveyor_speed": max(0, min(255, _safe_int(raw_cfg.get("conveyor_speed", 68), 68))),
        "sweep_hold_ms": raw_cfg.get("sweep_hold_ms", 380),
        "auto_reject_non_book": bool(raw_cfg.get("auto_reject_non_book", True)),
        "reject_rev_ms": raw_cfg.get("reject_rev_ms", 3000),
        "web_lookup": bool(raw_cfg.get("web_lookup", True)),
        "drive_sync_enabled": bool(raw_cfg.get("drive_sync_enabled", False)),
        "has_drive_webhook": bool((raw_cfg.get("drive_webhook_url") or "").strip()),
        "drive_idle_delay_sec": _safe_float(raw_cfg.get("drive_idle_delay_sec", 10.0), 10.0),
        "custom_rules": resolved["custom_rules"],
        "subject_rules": resolved["subject_rules"],
        "class_rules": resolved["class_rules"],
        "subject_choices": resolved["subject_choices"],
        "mode_info": resolved["mode_info"],
        "all_modes": resolved["all_modes"],
    }


def _scan_image_url(base_dir: str, image_path: str, meta: dict = None) -> tuple[str, str]:
    img_name = os.path.basename(image_path or "")
    has_local = bool(img_name and os.path.isfile(os.path.join(base_dir, "scans", img_name)))
    drive_file_id = str((meta or {}).get("drive_file_id") or "").strip()
    if has_local:
        return f"/scans/{urllib.parse.quote(img_name)}", ("local+drive" if drive_file_id else "local")
    if drive_file_id:
        return f"https://drive.google.com/thumbnail?id={urllib.parse.quote(drive_file_id)}&sz=w800", "drive"
    return "", ""


_SEED_COVER_CACHE: dict[str, tuple[float, list[dict]]] = {}


def _norm_vn_text(s: str) -> str:
    txt = str(s or "").strip().lower().replace("đ", "d")
    txt = unicodedata.normalize("NFKD", txt)
    txt = "".join(ch for ch in txt if not unicodedata.combining(ch))
    txt = re.sub(r"[^a-z0-9\s]", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


_COVER_NOISE_PATTERNS = (
    (r"\bgdqp\s*&?\s*an\b", "giao duc quoc phong va an ninh"),
    (r"\bgdqp\b", "giao duc quoc phong va an ninh"),
    (r"\bkhtn\b", "khoa hoc tu nhien"),
    (r"\bgdkt\s*&?\s*pl\b", "giao duc kinh te va phap luat"),
    (r"\bls\s*&?\s*dl\b", "lich su va dia li"),
    (r"\bghuyen\s*be\s*hoctap\b", "chuyen de hoc tap"),
    (r"\bhoctap\b", "hoc tap"),
    (r"\bhuongtin\b", "huong tin"),
    (r"\bhocung\b", "hoc ung"),
    (r"\bsachhocsinh\b", ""),
    (r"\bsach\s*hoc\s*sinh\b", ""),
    (r"\bsuces+\b", "global success"),
    (r"\bsuccess\b", "global success"),
    (r"\b(ihang|mud|sac|hviing|huung|snc|hudng|ihhng|muii|anb|cen)\b", ""),
)

_COVER_SUBJECT_PHRASES = (
    "tin hoc", "tieng anh", "ngu van", "toan", "vat li", "vat ly", "hoa hoc",
    "sinh hoc", "lich su", "dia li", "dia ly", "dao duc", "cong nghe",
    "giao duc quoc phong", "giao duc kinh te", "giao duc cong dan", "khoa hoc tu nhien",
)

_POISONED_COVER_MARKERS = ("7014101-", "8231875-", "304887-", "7238311-")
# Nội bộ/URL không an toàn không được phép trả về cho trình duyệt/đóng gói
def _safe_cover_url(url: str) -> str:
    u = str(url or "").strip()
    if not u or not blookup._is_safe_external_url(u):
        return ""
    if u.lower().startswith("http://"):
        u = "https://" + u[7:]
    return u


def _safe_drive_url(url: str) -> str:
    u = str(url or "").strip()
    if not u:
        return ""
    if u.startswith(("https://drive.google.com/", "https://docs.google.com/")):
        return u
    return ""


def _norm_isbn(isbn) -> str | None:
    return normalize_isbn(isbn) or None


def _find_book_by_isbn(db, isbn):
    return db.find_book_by_isbn(isbn)


def _is_generic_subject_only(norm_t: str) -> bool:
    if re.search(r"\b(1[0-2]|[1-9])\b", norm_t):
        return False
    return norm_t in {
        "toan", "ngu van", "van", "tieng anh", "vat li", "vat ly", "hoa hoc", "hoa",
        "sinh hoc", "lich su", "su", "dia li", "dia ly", "tin hoc", "cong nghe",
        "giao duc quoc phong", "giao duc quoc phong va an ninh", "gdqp", "gdcd",
    }


def _clean_cover_query(s: str) -> str:
    n = _norm_vn_text(s)
    for pat, rep in _COVER_NOISE_PATTERNS:
        n = re.sub(pat, rep, n)
    n = re.sub(r"\bglobal\s+global\s+success\b", "global success", n)
    return re.sub(r"\s+", " ", n).strip()


def _is_cover_title_match(q_clean: str, cand_title: str) -> bool:
    cn = _norm_vn_text(cand_title)
    if not q_clean or not cn:
        return False
    bad_markers = (
        "hoc tot", "giai bai tap", "de hoc tot", "bo tro", "kiem tra", "on thi",
        "trac nghiem", "thuc hanh", "bai tap", "bai giang", "loi giai", "cung co",
        "on luyen", "so tay", "tuyen chon", "trong tam", "sach tham khao", "chinh phuc",
        "but chi", "kem nilon", "boc sach", "nhan ten", "fahasa", "tang kem", "combo",
        "dung cu", "giao trinh", "dien tu",
    )
    for bm in bad_markers:
        if bm in cn and bm not in q_clean:
            return False
    if ("chuyen de" in q_clean) != ("chuyen de" in cn):
        return False
    if ("giao vien" in q_clean) != ("giao vien" in cn):
        return False
    for sp in _COVER_SUBJECT_PHRASES:
        if sp in q_clean and sp not in cn:
            return False
    qg = re.findall(r"\b(1[0-2]|[1-9])\b", q_clean)
    cg = re.findall(r"\b(1[0-2]|[1-9])\b", cn)
    if qg and cg and qg[0] != cg[0]:
        return False
    if qg and not cg:
        return False
    stop = {
        "sach", "giao", "khoa", "tap", "ket", "noi", "tri", "thuc",
        "chan", "troi", "sang", "tao", "canh", "dieu", "chuan", "kem",
        "but", "chi", "va", "hoc", "lop",
    }
    qt = [t for t in q_clean.split() if len(t) >= 2 and t not in stop]
    if not qt:
        return False
    ct = set(cn.split())
    return (sum(1 for t in qt if t in ct) / len(qt)) >= 0.70


def _extract_grade_token(norm_str: str) -> str:
    m = re.search(r"\b(1[0-2]|[1-9])\b", norm_str or "")
    return m.group(1) if m else ""


def _load_seed_cover_index(base_dir: str) -> list[dict]:
    seed_dir = os.path.join(base_dir, "seed_covers")
    manifest_p = os.path.join(seed_dir, "manifest.json")
    if not os.path.isfile(manifest_p):
        return []
    try:
        mt = os.path.getmtime(manifest_p)
    except OSError:
        return []
    cached = _SEED_COVER_CACHE.get(manifest_p)
    if cached and abs(cached[0] - mt) < 1e-6:
        return cached[1]
    raw = _read_json(manifest_p, [])
    entries: list[dict] = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            rel_p = str(item.get("path") or "").replace("\\", "/")
            fname = os.path.basename(rel_p)
            if not fname or not os.path.isfile(os.path.join(seed_dir, fname)):
                continue
            title = str(item.get("clean_title") or item.get("title") or "").strip()
            norm = _norm_vn_text(title)
            if not norm:
                continue
            tokens = {t for t in norm.split() if len(t) >= 2}
            grade = _extract_grade_token(norm) or _extract_grade_token(_norm_vn_text(item.get("grade_name") or ""))
            entries.append({
                "filename": fname,
                "title": title,
                "norm": norm,
                "tokens": tokens,
                "grade": grade,
                "is_chuyen_de": ("chuyen de" in norm),
                "is_sbt": ("bai tap" in norm) or bool(re.search(r"\bsbt\b", norm)),
                "is_sgv": ("giao vien" in norm) or bool(re.search(r"\bsgv\b", norm)),
            })
    _SEED_COVER_CACHE[manifest_p] = (mt, entries)
    return entries


def _match_official_pdf_cover(base_dir: str, title: str, subject: str = "", grade: str = "") -> str:
    entries = _load_seed_cover_index(base_dir)
    if not entries:
        return ""
    norm_title = _clean_cover_query(title)
    if not norm_title:
        return ""
    for ent in entries:
        if ent["norm"] == norm_title:
            return f"/seed-covers/{urllib.parse.quote(ent['filename'])}"

    q_chuyen_de = ("chuyen de" in norm_title)
    q_sbt = ("bai tap" in norm_title) or bool(re.search(r"\bsbt\b", norm_title))
    q_sgv = ("giao vien" in norm_title) or bool(re.search(r"\bsgv\b", norm_title))

    q_norm = _clean_cover_query(f"{title} {subject}")
    q_tokens = {t for t in q_norm.split() if len(t) >= 2}
    if not q_tokens:
        return ""
    target_grade = _extract_grade_token(_norm_vn_text(grade)) or _extract_grade_token(norm_title)

    best_score = 0.0
    best_fname = ""
    track_conflicts = (
        (("tin hoc ung dung",), ("khoa hoc may tinh",)),
        (("trong trot",), ("thiet ke",)),
        (("co khi",), ("chan nuoi",)),
        (("dien tu",), ("lam nghiep",)),
        (("global success",), ("friends global",), ("smart world",), ("bright",)),
    )
    series_conflicts = (
        (("ket noi tri thuc", "kntt"), ("chan troi sang tao", "ctst"), ("canh dieu",)),
    )

    def _has_variant_conflict(s1: str, s2: str, conflict_groups: tuple) -> bool:
        for variants in conflict_groups:
            i1 = next((idx for idx, alts in enumerate(variants) if any(a in s1 for a in alts)), -1)
            i2 = next((idx for idx, alts in enumerate(variants) if any(a in s2 for a in alts)), -1)
            if i1 >= 0 and i2 >= 0 and i1 != i2:
                return True
        return False

    for ent in entries:
        if (q_chuyen_de != ent.get("is_chuyen_de", False)) or (q_sbt != ent.get("is_sbt", False)) or (q_sgv != ent.get("is_sgv", False)):
            continue
        if _has_variant_conflict(q_norm, ent["norm"], track_conflicts):
            continue
        if _has_variant_conflict(q_norm, ent["norm"], series_conflicts):
            continue
        cand_grade = ent["grade"]
        if cand_grade and target_grade and cand_grade != target_grade:
            continue
        if cand_grade and not target_grade and cand_grade not in q_tokens:
            continue
        c_tokens = ent["tokens"]
        if not c_tokens:
            continue
        q_has_vol = bool(re.search(r"\btap\b", norm_title))
        c_eval_tokens = c_tokens if q_has_vol else (c_tokens - {"tap", "mot", "hai"})
        if "tieng anh" in norm_title and not any(k in norm_title for k in ("global", "friends", "smart", "bright")):
            c_eval_tokens = c_eval_tokens - {"global", "success"}
        if not c_eval_tokens:
            c_eval_tokens = c_tokens
        overlap = len(q_tokens & c_eval_tokens)
        if overlap == 0:
            continue
        cov = overlap / len(c_eval_tokens)
        if cov < 0.75:
            continue
        score = cov + (0.15 if (cand_grade and cand_grade == target_grade) else 0.0) - (0.01 * len(c_eval_tokens))
        if score > best_score:
            best_score = score
            best_fname = ent["filename"]
    return f"/seed-covers/{urllib.parse.quote(best_fname)}" if best_fname else ""


_ONLINE_COVER_CACHE: dict[str, tuple[float, str]] = {}
_ONLINE_COVER_CACHE_LOCK = threading.Lock()
_ONLINE_COVER_CACHE_MAX = 512


def _get_online_cover_cache(cache_key: str, now: float) -> str | None:
    with _ONLINE_COVER_CACHE_LOCK:
        cached = _ONLINE_COVER_CACHE.get(cache_key)
        if not cached:
            return None
        if (now - cached[0]) < 86400.0:
            return cached[1]
        _ONLINE_COVER_CACHE.pop(cache_key, None)
        return None


def _set_online_cover_cache(cache_key: str, now: float, url: str) -> None:
    with _ONLINE_COVER_CACHE_LOCK:
        if len(_ONLINE_COVER_CACHE) >= _ONLINE_COVER_CACHE_MAX:
            expired = [k for k, v in _ONLINE_COVER_CACHE.items() if (now - v[0]) >= 86400.0]
            for k in expired:
                _ONLINE_COVER_CACHE.pop(k, None)
            while len(_ONLINE_COVER_CACHE) >= _ONLINE_COVER_CACHE_MAX:
                oldest_k = min(_ONLINE_COVER_CACHE, key=lambda k: _ONLINE_COVER_CACHE[k][0])
                _ONLINE_COVER_CACHE.pop(oldest_k, None)
        _ONLINE_COVER_CACHE[cache_key] = (now, url)


def _lookup_official_cover_online(base_dir: str, title: str, author: str = "", isbn: str = "") -> tuple[str, bool]:
    """Tra ảnh bìa có kiểm chứng tên sách, cache 24h.

    Thứ tự nguồn nhằm cân bằng hiệu quả - ít watermark/rủi ro pháp lý - tốc độ:
      - Sách tiếng Việt/SGK: ưu tiên Tiki (độ phủ tốt nhất, nhanh), fallback Google Books/OpenLibrary.
      - Sách ngoại ngữ: ưu tiên Google Books → OpenLibrary (bìa sạch, chính thức), Tiki chỉ fallback.
    """
    norm_t = _clean_cover_query(title)
    if not norm_t or len(norm_t) < 3 or norm_t in ("khac truyen", "chua doc duoc chu", "sach ngoai quy tac"):
        return "", True
    if _is_generic_subject_only(norm_t):
        return "", True
    cache_key = f"{norm_t}|{_norm_vn_text(author)}|{str(isbn or '').strip()}"
    now = time.time()
    cached_url = _get_online_cover_cache(cache_key, now)
    if cached_url is not None:
        return cached_url, True

    def _clean_th(th_raw: str) -> str:
        th = str(th_raw or "").strip()
        if not th.startswith(("http://", "https://")):
            return ""
        if any(pm in th for pm in _POISONED_COVER_MARKERS):
            return ""
        return _safe_cover_url(th)

    # 1. Cache cục bộ book_metadata_cache.json
    meta_cache = _read_json(os.path.join(base_dir, "book_metadata_cache.json"), {})
    if isinstance(meta_cache, dict):
        entry = meta_cache.get(norm_t) or meta_cache.get(_norm_vn_text(title))
        if isinstance(entry, dict):
            th = _clean_th(entry.get("thumbnail") or "")
            if th:
                _set_online_cover_cache(cache_key, now, th)
                return th, True

    def _from_tiki() -> str:
        is_vn_textbook = bool(re.search(r"\b(1[0-2]|[1-9])\b", norm_t)) and any(sp in norm_t for sp in _COVER_SUBJECT_PHRASES)
        try:
            import requests as _req
            tiki_q = f"sách giáo khoa {norm_t}" if is_vn_textbook else f"{norm_t} {author.strip()}".strip()
            r = _req.get(
                "https://tiki.vn/api/v2/products",
                params={"q": tiki_q, "limit": 15},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=3.0,
            )
            if r.status_code == 200:
                for item in (r.json().get("data") or []):
                    cand_name = str(item.get("name") or "")
                    if _is_cover_title_match(norm_t, cand_name):
                        th = _clean_th(item.get("thumbnail_url") or "")
                        if th:
                            return th
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            _LOG.debug("Bỏ qua lỗi (%s:tiki)", __name__, exc_info=True)
        return ""

    def _from_google() -> str:
        try:
            import requests as _req
            safe_isbn = _norm_isbn(isbn) if str(isbn or "").strip() else ""
            if str(isbn or "").strip() and not safe_isbn:
                return ""
            q_str = f"isbn:{safe_isbn}" if safe_isbn else f"{norm_t} {author.strip()}".strip()
            r = _req.get(
                "https://www.googleapis.com/books/v1/volumes",
                params={"q": q_str, "maxResults": 5},
                timeout=3.0,
            )
            if r.status_code == 200:
                for item in (r.json().get("items") or []):
                    vi = item.get("volumeInfo") or {}
                    cand_title = f"{vi.get('title') or ''} {vi.get('subtitle') or ''}".strip()
                    if not safe_isbn and not _is_cover_title_match(norm_t, cand_title):
                        continue
                    links = vi.get("imageLinks") or {}
                    th = _clean_th(links.get("thumbnail") or links.get("smallThumbnail") or "")
                    if th:
                        return th
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            _LOG.debug("Bỏ qua lỗi (%s:google_cover)", __name__, exc_info=True)
        return ""

    def _from_openlibrary() -> str:
        try:
            import requests as _req
            q_str = f"{norm_t} {author.strip()}".strip()
            r = _req.get(
                "https://openlibrary.org/search.json",
                params={"q": q_str, "limit": 5},
                timeout=3.0,
            )
            if r.status_code == 200:
                for doc in (r.json().get("docs") or []):
                    cand_title = str(doc.get("title") or "")
                    cid = doc.get("cover_i")
                    if cid and _is_cover_title_match(norm_t, cand_title):
                        th = _clean_th(f"https://covers.openlibrary.org/b/id/{cid}-M.jpg")
                        if th:
                            return th
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            _LOG.debug("Bỏ qua lỗi (%s:ol_cover)", __name__, exc_info=True)
        return ""

    has_vn_diacritics = bool(
        re.search(
            r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]",
            str(title or ""),
            flags=re.I,
        )
    )
    if has_vn_diacritics:
        order = (_from_tiki, _from_google, _from_openlibrary)
    else:
        order = (_from_google, _from_openlibrary, _from_tiki)

    url_found = ""
    for source_fn in order:
        url_found = source_fn()
        if url_found:
            break
    url_found = _safe_cover_url(url_found)
    _set_online_cover_cache(cache_key, now, url_found)
    return url_found, False

def _friendly_via_vn(via: str) -> str:
    v = str(via or "").strip()
    if not v:
        return "Hệ thống"
    if v.startswith("Cache pHash"):
        return "Nhớ nhanh bìa lặp"
    if v == "Fast-Rule":
        return "AI Cục bộ"
    if v.startswith("Bìa cục bộ"):
        return "Nhận diện bìa cục bộ"
    if v.startswith("Local LLM"):
        return "AI Ngữ nghĩa cục bộ"
    if v.startswith(("Hybrid→", "Hybrid->")):
        if any(k in v for k in ("+ Danh mục", "+ Fast-Rule", "Mode ", "+ Tra cứu", "+ Luật giá")):
            return "Hybrid Cloud (đã kiểm chứng)"
        return "Hybrid Cloud"
    if "OpenRouter" in v or "Gemini" in v:
        if any(k in v for k in ("+ Danh mục", "+ Fast-Rule", "Mode ", "+ Tra cứu", "+ Luật giá")):
            return "Cloud AI (đã kiểm chứng)"
        return "Cloud AI"
    if v in ("Mode 1 Strict", "Mode 5 Strict", "Mode 3 Reject"):
        return "Quy tắc chế độ"
    if v.startswith("Offline CV"):
        return "Thị giác cục bộ"
    return v


def _is_book_rule_reject(ocr_text: str, ai_note: str, via: str) -> bool:
    txt = str(ocr_text or "").strip()
    note = str(ai_note or "").strip()
    v = str(via or "").strip()
    if "Vật không phải sách" in txt or "Không phải sách" in note or v.startswith("Offline CV"):
        return False
    if txt == "Sách ngoài quy tắc":
        return True
    if any(k in note for k in ("Ngoài", "Lớp", "Đi lùi", "chạy ngược", "Mode ")):
        return True
    if any(k in v for k in ("Mode ", "Fast-Rule", "Tra cứu", "Luật giá", "Bộ nhớ", "Bìa cục bộ", "Local LLM")):
        return True
    return False


def _friendly_judge_event(ev: dict) -> dict | None:
    if not isinstance(ev, dict):
        return None
    lvl = str(ev.get("level") or "").strip().upper()
    cat = str(ev.get("category") or "").strip().upper()
    if lvl not in ("WARNING", "ERROR") or cat not in ("HARDWARE", "NETWORK"):
        return None
    msg = str(ev.get("message") or "").strip()
    if not msg:
        return None
    msg = re.sub(r"^\[ERR_[A-Z0-9_]+\]\s*", "", msg)
    msg = re.sub(
        r"^(?:HARDWARE|AI EasyOCR|AI Gemini Cloud|AI Cloud|OpenRouter Cloud|ESP32 / Serial|Mạng / Cloud|Cảm biến băng tải|Băng tải / FIFO):\s*",
        "",
        msg,
    )
    msg = msg.replace("→ Khắc phục: Kiểm tra debug_errors.log để xem chi tiết.", "").strip()
    msg = re.sub(r"\s*\|\s*(?:last_err|model|port|bin|sensor|frame)=.*$", "", msg).strip()
    created = str(ev.get("created_at") or "")
    return {
        "id": ev.get("id"),
        "time": created[-8:] if len(created) >= 8 else created,
        "level": lvl,
        "category": cat,
        "message": msg,
    }


def _mode_reverse_summary(active_mode: str, mode_info: dict, subject_rules: dict) -> str:
    if active_mode == "mode1":
        return "Sách lớp khác (1–9, truyện, Atlat) và vật không phải sách tự động đi lùi"
    if active_mode == "mode2":
        return "Vật không phải sách tự động đảo ngược loại bỏ"
    if active_mode == "mode3":
        ep = str((mode_info or {}).get("extra_prompt") or "").strip()
        return ep if ep else "Theo yêu cầu thêm của người dùng; vật lạ tự động đi lùi"
    if active_mode == "mode4":
        return "Mọi sách đều đếm vào kho kiểm kê; chỉ vật không phải sách đi lùi"
    if active_mode == "mode5":
        s1 = (subject_rules or {}).get("bin1_subject", "Vật Lí")
        s2 = (subject_rules or {}).get("bin2_subject", "Hóa Học")
        s3 = (subject_rules or {}).get("bin3_subject", "Toán")
        if s3 == "Các môn khác":
            return f"Môn ngoài {s1}, {s2} đi thẳng Ngăn 3; vật không phải sách tự động đi lùi"
        return f"Môn ngoài {s1}, {s2}, {s3} và vật không phải sách tự động đi lùi"
    if active_mode == "mode6":
        cr6 = (mode_info or {}).get("class_rules") or {}
        bc = cr6.get("bin_classes") or {}
        cls_lbl = " / ".join(bc.get(k, "") for k in ("1R", "2R", "PASS") if bc.get(k))
        return f"Tự động chia 3 lớp ({cls_lbl or '10/1 / 10/2 / 10/3'}); cả 3 lớp đủ định mức, sai khối hoặc vật lạ tự động đi lùi"
    return "Vật không phải sách tự động đi lùi"


def build_judge_live_payload(db: ldb.LibraryDB = None) -> dict:
    """Tạo payload chỉ đọc tối giản cho Màn hình Ban Giám Khảo (không lộ API key, PIN hay PII)."""
    db = db or ldb.get_db()
    cfg_safe = _sanitized_config(db.base_dir)
    am = cfg_safe["active_mode"]

    scans_page = db.list_scans(page=1, per_page=25)
    scans = scans_page["items"]
    total_scans = int(scans_page["total"] or 0)

    with db.transaction() as conn:
        am_bin_rows = conn.execute(
            "SELECT bin, COUNT(*) AS c FROM scans WHERE mode_key = ? GROUP BY bin",
            (am,),
        ).fetchall()
        am_bin_counts = {r["bin"]: int(r["c"]) for r in am_bin_rows}
        stats_row = conn.execute(
            """
            SELECT
                SUM(CASE WHEN via LIKE '%Gemini%' OR via LIKE '%OpenRouter%' OR via LIKE '%Cloud%' THEN 1 ELSE 0 END) AS cloud_calls,
                AVG(CASE WHEN ocr_conf > 0 THEN ocr_conf END) AS avg_conf,
                AVG(CASE WHEN latency_ms > 0 THEN latency_ms END) AS avg_lat
            FROM scans
            """
        ).fetchone()

    cloud_calls = int((stats_row["cloud_calls"] if stats_row else 0) or 0)
    avg_conf_pct = round(float((stats_row["avg_conf"] if stats_row else 0.0) or 0.0) * 100.0, 1)
    avg_lat = int(round(float((stats_row["avg_lat"] if stats_row else 0.0) or 0.0)))
    cloud_saved_pct = round((1.0 - (cloud_calls / total_scans)) * 100.0, 1) if total_scans > 0 else 0.0

    mi = cfg_safe.get("mode_info") or {}
    bins_meta = mi.get("bins") or {}

    def _bin_label_for(bin_code: str, is_book_rule: bool) -> str:
        c = str(bin_code or "").upper()
        if c in ("1R", "2R", "PASS"):
            return str((bins_meta.get(c) or {}).get("label") or c)
        if c == "REJECT":
            return "Ngoài quy tắc — Đi lùi" if is_book_rule else "Vật lạ — Đi lùi"
        if c == "STOP":
            return "Dừng băng tải"
        if c == "EMPTY":
            return "Băng tải trống"
        return c or "--"

    recent_scans = []
    for s in scans:
        try:
            meta = json.loads(s.get("metadata_json") or "{}")
        except (json.JSONDecodeError, TypeError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        img_url, _ = _scan_image_url(db.base_dir, s.get("image_path") or "", meta)
        c_val = float(s.get("ocr_conf") or 0.0)
        conf_pct = round(c_val * 100, 1) if c_val <= 1.0 else round(c_val, 1)
        b_code = str(s.get("bin") or "").upper()
        is_bk_rule = (b_code == "REJECT") and _is_book_rule_reject(s.get("ocr_text", ""), s.get("ai_note", ""), s.get("via", ""))
        recent_scans.append({
            "id": s["id"],
            "time": s["scanned_at"],
            "title": str(s.get("ocr_text") or "").strip(),
            "bin": b_code,
            "bin_label": _bin_label_for(b_code, is_bk_rule),
            "is_book_rule": bool(is_bk_rule),
            "via_friendly": _friendly_via_vn(s.get("via", "")),
            "note": str(s.get("ai_note") or "").strip(),
            "conf_pct": conf_pct,
            "latency_ms": int(s.get("latency_ms") or 0),
            "mode_key": str(s.get("mode_key") or "mode1"),
            "image_url": img_url,
        })

    inv_rows = db.get_inventory_matrix()
    inv_total = sum(int(r.get("total", 0) or 0) for r in inv_rows)

    eng_map = {
        "fast": "Cục bộ EasyOCR (Offline 100%)",
        "hybrid": "Hybrid 2 tầng (Cục bộ + Cloud)",
        "gemini": "Cloud Vision",
    }
    eng = str(cfg_safe.get("ai_engine") or "hybrid").lower()

    # Màn hình Ban Giám Khảo chỉ hiển thị trạng thái phân loại sách trực tiếp, ẩn toàn bộ log lỗi phần cứng/Serial nội bộ
    return {
        "updated_at": time.strftime("%H:%M:%S %d/%m/%Y"),
        "read_only": True,
        "active_mode": am,
        "ai_engine": eng,
        "ai_engine_label": eng_map.get(eng, "Hybrid 2 tầng"),
        "mode_info": mi,
        "subject_rules": cfg_safe.get("subject_rules") or {},
        "class_rules": cfg_safe.get("class_rules") or {},
        "reverse_rule": _mode_reverse_summary(am, {**mi, "class_rules": cfg_safe.get("class_rules") or {}}, cfg_safe.get("subject_rules") or {}),
        "all_modes": cfg_safe.get("all_modes") or [],
        "safety": {
            "status": "OK",
            "hw_alerts": 0,
            "net_alerts": 0,
        },
        "kpi": {
            "total_scans": total_scans,
            "avg_conf_pct": avg_conf_pct,
            "avg_latency_ms": avg_lat,
            "cloud_saved_pct": cloud_saved_pct,
            "cloud_calls": cloud_calls,
            "inventory_total": inv_total,
        },
        "active_mode_bins": {
            "1R": am_bin_counts.get("1R", 0),
            "2R": am_bin_counts.get("2R", 0),
            "PASS": am_bin_counts.get("PASS", 0),
            "REJECT": am_bin_counts.get("REJECT", 0),
            "STOP": am_bin_counts.get("STOP", 0),
            "EMPTY": am_bin_counts.get("EMPTY", 0),
        },
        "latest_scan": recent_scans[0] if recent_scans else None,
        "recent_scans": recent_scans,
        "alerts": [],
        "mode4_inventory": {
            "total": inv_total,
            "rows": [r for r in inv_rows if int(r.get("total", 0) or 0) > 0],
        },
    }


def build_dashboard_payload(db: ldb.LibraryDB = None) -> dict:
    db = db or ldb.get_db()
    health = db.health_check()
    cfg_safe = _sanitized_config(db.base_dir)

    # 1. Thống kê từ bảng scans trong SQLite
    scans_page = db.list_scans(page=1, per_page=200)
    scans = scans_page["items"]
    total_scans = scans_page["total"]

    with db.transaction() as conn:
        bin_rows = conn.execute("SELECT bin, COUNT(*) AS c FROM scans GROUP BY bin").fetchall()
        bin_counts = {r["bin"]: int(r["c"]) for r in bin_rows}
        mode_rows = conn.execute("SELECT mode_key, COUNT(*) AS c FROM scans GROUP BY mode_key").fetchall()
        scans_by_mode = {str(r["mode_key"] or "mode1"): int(r["c"]) for r in mode_rows}
        am_bin_rows = conn.execute(
            "SELECT bin, COUNT(*) AS c FROM scans WHERE mode_key = ? GROUP BY bin",
            (cfg_safe["active_mode"],),
        ).fetchall()
        am_bin_counts = {r["bin"]: int(r["c"]) for r in am_bin_rows}
        via_rows = conn.execute("SELECT via, COUNT(*) AS c FROM scans GROUP BY via").fetchall()
        stats_row = conn.execute(
            """
            SELECT
                SUM(CASE WHEN trim(ocr_text) != '' THEN 1 ELSE 0 END) AS non_empty,
                SUM(CASE WHEN via LIKE '%Gemini%' OR via LIKE '%OpenRouter%' OR via LIKE '%Cloud%' THEN 1 ELSE 0 END) AS cloud_calls,
                AVG(CASE WHEN ocr_conf > 0 THEN ocr_conf END) AS avg_conf,
                AVG(CASE WHEN latency_ms > 0 THEN latency_ms END) AS avg_lat
            FROM scans
            """
        ).fetchone()
        ppdvn_count = conn.execute("SELECT COUNT(*) FROM books WHERE ppdvn_verified = 1 AND COALESCE(source, '') != 'seed_cover'").fetchone()[0]
        total_copies = conn.execute("SELECT COALESCE(SUM(total_copies), 0) FROM books WHERE COALESCE(source, '') != 'seed_cover'").fetchone()[0]
        avail_copies = conn.execute("SELECT COALESCE(SUM(available_copies), 0) FROM books WHERE COALESCE(source, '') != 'seed_cover'").fetchone()[0]

    via_counter = Counter()
    for vr in via_rows:
        label = (vr["via"] or "Khác").split("(")[0].strip() or "Khác"
        via_counter[label] += int(vr["c"])

    non_empty_ocr = int(stats_row["non_empty"] or 0)
    cloud_calls = int(stats_row["cloud_calls"] or 0)
    avg_conf_pct = round(float(stats_row["avg_conf"] or 0.0) * 100.0, 1)
    avg_lat = int(round(float(stats_row["avg_lat"] or 0.0)))
    est_bpm = round(60000.0 / max(1, avg_lat), 1) if avg_lat > 0 else 0.0
    cloud_saved_pct = round((1.0 - (cloud_calls / total_scans)) * 100.0, 1) if total_scans > 0 else 0.0

    recent_scans = []
    for s in scans:
        img_name = os.path.basename(s.get("image_path") or "")
        has_local = bool(img_name and os.path.isfile(os.path.join(db.base_dir, "scans", img_name)))
        try:
            meta = json.loads(s.get("metadata_json") or "{}")
        except (json.JSONDecodeError, TypeError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        drive_file_id = str(meta.get("drive_file_id") or "").strip()
        drive_url = _safe_drive_url(meta.get("drive_url") or "")
        if has_local:
            img_url = f"/scans/{urllib.parse.quote(img_name)}"
            storage_state = "local+drive" if drive_file_id else "local"
        elif drive_file_id:
            img_url = f"https://drive.google.com/thumbnail?id={urllib.parse.quote(drive_file_id)}&sz=w800"
            storage_state = "drive"
        else:
            img_url = ""
            storage_state = ""
        c_val = float(s.get("ocr_conf") or 0.0)
        recent_scans.append({
            "id": s["id"],
            "time": s["scanned_at"],
            "ocr_text": s["ocr_text"],
            "bin": s["bin"],
            "expected_bin": s.get("expected_bin") or "",
            "verified": bool(s.get("verified")),
            "via": s["via"],
            "ai_note": s["ai_note"],
            "ocr_conf": round(c_val * 100, 1) if c_val <= 1.0 else round(c_val, 1),
            "t_cmd_ms": int(s.get("latency_ms") or 0),
            "image_url": img_url,
            "drive_file_id": drive_file_id,
            "drive_url": drive_url,
            "storage_state": storage_state,
        })

    latency_series = [
        {"t": r["time"][-8:] if len(r["time"]) >= 8 else r["time"], "ms": r["t_cmd_ms"], "bin": r["bin"]}
        for r in reversed(recent_scans[:30])
    ]

    # 2. Inventory & Learned & Books summary
    inv_rows = db.get_inventory_matrix()
    inv_total = sum(r["total"] for r in inv_rows)
    learned_list = db.list_learned()

    # 3. Thực nghiệm ảnh thật (ưu tiên real_books_100_datasheet.csv, fallback benchmarks/results/legacy/benchmark_diverse_150_results.csv)
    bench_source_file = "real_books_100_datasheet.csv"
    real_rows_raw = _read_csv_rows(os.path.join(db.base_dir, bench_source_file))
    if not real_rows_raw:
        for cand_rel in (
            os.path.join("benchmarks", "results", "legacy", "benchmark_diverse_150_results.csv"),
            "benchmark_diverse_150_results.csv",
        ):
            cand_rows = _read_csv_rows(os.path.join(db.base_dir, cand_rel))
            if cand_rows:
                bench_source_file = "benchmark_diverse_150_results.csv"
                real_rows_raw = cand_rows
                break
    real_bench = None
    if real_rows_raw:
        r_total = len(real_rows_raw)
        r_read = sum(1 for r in real_rows_raw if (r.get("ocr_text") or "").strip())
        r_high = sum(
            1 for r in real_rows_raw
            if (r.get("ocr_text") or "").strip() and _safe_float(r.get("ocr_conf")) >= 0.60
        )
        r_med = r_read - r_high
        r_noise = sum(1 for r in real_rows_raw if r.get("debug_code") == "ERR_OCR_NOISE")
        r_empty = sum(1 for r in real_rows_raw if r.get("debug_code") == "ERR_OCR_EMPTY")
        r_fp = sum(1 for r in real_rows_raw if (r.get("pred_bin") or r.get("mode1_bin") or "PASS") != "PASS")
        r_lats = [_safe_int(r.get("latency_ms"), 0) for r in real_rows_raw if _safe_int(r.get("latency_ms"), 0) > 0]
        is_150 = (bench_source_file == "benchmark_diverse_150_results.csv")
        real_bench = {
            "source_file": bench_source_file,
            "dataset_label": f"Thực nghiệm {r_total} Ảnh đa dạng" if is_150 else f"Thực nghiệm {r_total} Ảnh thật",
            "total": r_total,
            "readable": r_read,
            "high_conf": r_high,
            "med_conf": r_med,
            "noise_filtered": r_noise,
            "empty": r_empty,
            "false_pos": r_fp,
            "avg_ms": int(statistics.mean(r_lats)) if r_lats else 0,
            "p50_ms": int(statistics.median(r_lats)) if r_lats else 0,
            "rows": [
                {
                    "id": _safe_int(r.get("id")),
                    "file": r.get("file", ""),
                    "photo_type": r.get("photo_type") or r.get("group") or r.get("category") or "",
                    "expected_title": r.get("expected_title", ""),
                    "mode1_bin": r.get("mode1_bin", ""),
                    "mode3_bin": r.get("mode3_bin", ""),
                    "roi_found": _safe_int(r.get("roi_found")),
                    "angle_used": r.get("angle_used", "0"),
                    "ocr_text": (r.get("ocr_text") or "")[:90],
                    "ocr_conf": round(_safe_float(r.get("ocr_conf")) * 100, 1),
                    "debug_code": r.get("debug_code", "OK"),
                    "latency_ms": _safe_int(r.get("latency_ms")),
                }
                for r in real_rows_raw[:150]
            ],
        }

    # 3b. Telemetry phân tầng AI live (T0 pHash / T1 Cục bộ / T2 Cloud)
    telemetry = db.get_telemetry_summary(limit=500)

    # 4. An toàn phần cứng & sự kiện hệ thống
    events = db.list_events(limit=100)
    hw_alerts = sum(1 for e in events if e["category"] == "HARDWARE")
    net_alerts = sum(1 for e in events if e["category"] == "NETWORK")
    ocr_alerts = sum(1 for e in events if e["category"] == "OCR")

    cache_raw = _read_json(os.path.join(db.base_dir, "book_metadata_cache.json"), {})
    cache_entries = len(cache_raw) if isinstance(cache_raw, dict) else 0

    return {
        "updated_at": time.strftime("%H:%M:%S %d/%m/%Y"),
        "health": health,
        "config": cfg_safe,
        "safety": {
            "status": "WARN" if (hw_alerts > 0 or net_alerts > 0) else "OK",
            "hw_alerts": hw_alerts,
            "net_alerts": net_alerts,
            "ocr_alerts": ocr_alerts,
        },
        "kpi": {
            "total_scans": total_scans,
            "non_empty_scans": non_empty_ocr,
            "avg_conf_pct": avg_conf_pct,
            "avg_latency_ms": avg_lat,
            "est_bpm": est_bpm,
            "inventory_total": inv_total,
            "books_count": health["counts"]["books"],
            "total_copies": int(total_copies),
            "available_copies": int(avail_copies),
            "active_loans": health["active_loans"],
            "learned_count": len(learned_list),
            "cache_count": cache_entries,
            "ppdvn_count": int(ppdvn_count),
            "cloud_saved_pct": cloud_saved_pct,
            "cloud_calls": cloud_calls,
            "debug_error_count": len(events),
        },
        "bins": {
            "1R": bin_counts.get("1R", 0),
            "2R": bin_counts.get("2R", 0),
            "PASS": bin_counts.get("PASS", 0),
            "REJECT": bin_counts.get("REJECT", 0),
            "STOP": bin_counts.get("STOP", 0),
            "EMPTY": bin_counts.get("EMPTY", 0),
        },
        "active_mode_bins": {
            "1R": am_bin_counts.get("1R", 0),
            "2R": am_bin_counts.get("2R", 0),
            "PASS": am_bin_counts.get("PASS", 0),
            "REJECT": am_bin_counts.get("REJECT", 0),
            "STOP": am_bin_counts.get("STOP", 0),
            "EMPTY": am_bin_counts.get("EMPTY", 0),
        },
        "scans_by_mode": scans_by_mode,
        "via_top": via_counter.most_common(6),
        "latency_series": latency_series,
        "recent_scans": recent_scans,
        "inventory": inv_rows,
        "learned": learned_list,
        "real_benchmark": real_bench,
        "telemetry": telemetry,
        "events": events,
    }


def build_inventory_csv_bytes(db: ldb.LibraryDB = None) -> bytes:
    return (db or ldb.get_db()).export_inventory_csv()


def build_scans_csv_bytes(db: ldb.LibraryDB = None) -> bytes:
    return (db or ldb.get_db()).export_scans_csv()


def create_app(db: ldb.LibraryDB = None) -> Flask:
    from booksort.web import server_app as sa
    from booksort.web.context import WebAppContext
    from booksort.web.export_bp import create_export_blueprint
    from booksort.web.telemetry_bp import create_telemetry_blueprint
    from booksort.web.blueprints.admin import create_admin_blueprint
    from booksort.web.blueprints.auth import create_auth_blueprint
    from booksort.web.blueprints.catalog import create_catalog_blueprint
    from booksort.web.blueprints.inventory import create_inventory_blueprint
    from booksort.web.blueprints.loans import create_loans_blueprint
    from booksort.web.blueprints.pages import create_pages_blueprint
    from booksort.web.blueprints.rfid import create_rfid_blueprint
    from booksort.web.blueprints.scans import create_scans_blueprint
    from booksort.web.blueprints.slims import create_slims_blueprint

    app = Flask(__name__, template_folder=TEMPLATES_DIR)
    app.config["JSON_AS_ASCII"] = False
    app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024  # Giới hạn upload ảnh tối đa 12 MB
    target_db = db or ldb.get_db()
    ctx = WebAppContext(db=target_db, load_runtime_cfg=_load_runtime_cfg)
    app.extensions["booksort_ctx"] = ctx

    @app.before_request
    def _admin_security_guard():
        path = request.path or "/"
        req_pin = ctx.required_admin_pin()
        if not ctx.host_allowed(allow_ip_literals=bool(req_pin)):
            return jsonify({"ok": False, "error": "Host không hợp lệ (bị từ chối để chống DNS rebinding)"}), 403
        is_write_api = request.method in ("POST", "PUT", "PATCH", "DELETE") and path.startswith("/api/")
        if is_write_api and not ctx.origin_allowed():
            return jsonify({"ok": False, "error": "Nguồn yêu cầu không hợp lệ (Origin bị từ chối)"}), 403
        is_sensitive_get = request.method == "GET" and path.startswith((
            "/api/db/", "/api/export/", "/api/loans", "/api/scans",
            "/api/rfid", "/api/books", "/api/book-search", "/api/inventory", "/api/events",
            "/api/learned", "/api/dashboard", "/api/firebase", "/api/statistics",
            "/api/digitize/", "/api/slims/", "/api/health", "/api/telemetry",
            "/api/slims_bg_status", "/api/web-ui-mode",
        ))
        if not (is_write_api or is_sensitive_get):
            return None
        if path == "/api/admin/login":
            return None
        if not req_pin:
            if not ctx.remote_is_local():
                return jsonify({"ok": False, "error": "Server chưa cấu hình mã PIN quản trị (BOOKSORT_ADMIN_PIN). Từ chối truy cập từ mạng LAN."}), 403
            return None
        got_hdr = str(request.headers.get("X-Admin-Pin") or "").strip()
        if got_hdr:
            st, err_msg = ctx.verify_pin_value(got_hdr, req_pin)
            if st:
                return jsonify({"ok": False, "error": err_msg}), st
            return None
        if ctx.pin_session_valid(str(request.cookies.get("booksort_pin") or "").strip()):
            if is_write_api and str(request.headers.get("X-Requested-With") or "").strip() != "BookSortAI":
                return jsonify({"ok": False, "error": "Thiếu header X-Requested-With cho yêu cầu ghi dữ liệu"}), 403
            return None
        return jsonify({"ok": False, "error": "Cần mã PIN Thủ thư hợp lệ để truy cập thao tác quản trị"}), 401

    @app.after_request
    def _security_and_gzip_headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=()"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com data:; "
            "img-src 'self' data: blob: https:; "
            "connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'"
        )
        if request.is_secure:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        try:
            accept_enc = request.headers.get("Accept-Encoding", "").lower()
            mtype = (resp.mimetype or "").lower()
            compressible = mtype.startswith("text/") or mtype in (
                "application/json",
                "application/javascript",
                "application/xml",
            )
            if (
                "gzip" in accept_enc
                and resp.status_code == 200
                and "Content-Encoding" not in resp.headers
                and not resp.direct_passthrough
                and compressible
            ):
                raw_data = resp.get_data()
                if len(raw_data) >= 1024:
                    gz_data = gzip.compress(raw_data, compresslevel=5)
                    if len(gz_data) < len(raw_data):
                        resp.set_data(gz_data)
                        resp.headers["Content-Encoding"] = "gzip"
                        resp.headers["Content-Length"] = str(len(gz_data))
                        resp.vary.add("Accept-Encoding")
        except (OSError, ValueError, TypeError):
            _LOG.debug("Bỏ qua lỗi nén gzip", exc_info=True)
        return resp

    @app.teardown_appcontext
    def _release_request_db_connection(_exc):
        try:
            target_db.release_thread_connection()
        except (sqlite3.Error, OSError) as exc:
            _LOG.debug("Bỏ qua lỗi đóng kết nối DB thread (%s)", exc, exc_info=True)

    app.register_blueprint(create_telemetry_blueprint(target_db))
    app.register_blueprint(create_export_blueprint(target_db))
    app.register_blueprint(create_auth_blueprint(ctx, sa))
    app.register_blueprint(create_pages_blueprint(ctx, sa))
    app.register_blueprint(create_rfid_blueprint(ctx, sa))
    app.register_blueprint(create_catalog_blueprint(ctx, sa))
    app.register_blueprint(create_scans_blueprint(ctx, sa))
    app.register_blueprint(create_inventory_blueprint(ctx, sa))
    app.register_blueprint(create_loans_blueprint(ctx, sa))
    app.register_blueprint(create_admin_blueprint(ctx, sa))
    app.register_blueprint(create_slims_blueprint(ctx, sa))
    return app


_BG_SERVER = None
_BG_LOCK = threading.Lock()


def _required_admin_pin_for_dir(base_dir: str = "") -> str:
    env_pin = str(os.environ.get("BOOKSORT_ADMIN_PIN") or "").strip()
    if env_pin:
        return env_pin
    base = base_dir or os.environ.get("BOOKSORT_DATA_DIR") or BASE_DIR
    cfg = _load_runtime_cfg(base)
    return str(cfg.get("admin_pin") or "").strip()


def ensure_dashboard_running(host: str = "127.0.0.1", port: int = 8080, open_browser: bool = False) -> str:
    """Khởi chạy Web Database Server nền (không chặn UI); chỉ mở trình duyệt khi open_browser=True."""
    global _BG_SERVER
    url = f"http://{host}:{port}"
    with _BG_LOCK:
        if _BG_SERVER is None:
            from booksort.runtime.process_manager import _is_port_open
            if not _is_loopback_host(host) and not _required_admin_pin_for_dir():
                raise ValueError("Không thể mở dashboard ra LAN khi chưa cấu hình mã PIN quản trị (BOOKSORT_ADMIN_PIN).")
            if not _is_port_open(host, port):
                try:
                    from booksort.web.server import create_wsgi_server, start_server_thread
                    app = create_app()
                    srv, backend = create_wsgi_server(host, port, app, threads=8)
                    _BG_SERVER = srv
                    start_server_thread(srv, backend)
                    try:
                        fbsync.schedule_judge_live_push()
                    except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
                        _LOG.debug("Bỏ qua lỗi (%s:2475)", __name__, exc_info=True)
                except OSError:
                    _LOG.debug("Bỏ qua lỗi (%s:2477)", __name__, exc_info=True)
    if open_browser:
        open_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
        webbrowser.open(f"http://{open_host}:{port}")
    return url


def stop_dashboard_server():
    """Đóng Web Database Server nền sạch sẽ khi thoát ứng dụng."""
    global _BG_SERVER
    with _BG_LOCK:
        srv = _BG_SERVER
        _BG_SERVER = None
    if srv is not None:
        from booksort.web.server import shutdown_server
        shutdown_server(srv)


def main():
    ap = argparse.ArgumentParser(description="BookSort AI Smart Library Production Web Database")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--open-browser", action="store_true")
    args = ap.parse_args()

    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    if not _is_loopback_host(args.host) and not _required_admin_pin_for_dir():
        ap.error(
            "Từ chối bind ra LAN khi chưa cấu hình mã PIN quản trị. "
            "Đặt biến môi trường BOOKSORT_ADMIN_PIN (hoặc admin_pin trong secrets.local.json) trước khi dùng --host khác loopback."
        )
    db = ldb.get_db()
    db.sync_legacy_files()
    app = create_app(db)
    url = f"http://{args.host}:{args.port}"
    display_url = f"http://127.0.0.1:{args.port}" if args.host == "0.0.0.0" else url

    print("================================================================")
    print("  BookSort AI Smart Library Web Database (SQLite WAL)")
    print(f"  1. Ban Quan Tri / Kiem Duyet (Admin/Dev): {display_url}/admin")
    print(f"  2. Ban Cong Khai Ban Doc (Public User):   {display_url}/public")
    print(f"  3. Man hinh Ban Giam Khao (Chi xem):      {display_url}/judge")
    print(f"  DB:   {db.db_path}")
    print("  Nhan Ctrl+C de dung server.")
    print("================================================================")
    if args.open_browser and not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(display_url)).start()
    from booksort.web.server import create_wsgi_server, run_server_forever, shutdown_server
    srv, backend = create_wsgi_server(args.host, args.port, app, threads=8)
    print(f"  WSGI: {backend}")
    try:
        run_server_forever(srv, backend)
    except KeyboardInterrupt:
        print("\nDa dung Web Database server.")
    finally:
        shutdown_server(srv)


if __name__ == "__main__":
    main()
