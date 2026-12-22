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
except Exception:  # pragma: no cover - phụ thuộc mô-đun ngoài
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
    except Exception:
        return default


def _read_csv_rows(path):
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
            return list(csv.DictReader(f))
    except Exception:
        return []


def _safe_float(val, default=0.0):
    try:
        return float(val)
    except Exception:
        return default


def _safe_int(val, default=0):
    try:
        return int(float(val))
    except Exception:
        return default


def _load_runtime_cfg(base_dir: str = BASE_DIR) -> dict:
    """Đọc config.json kết hợp secrets.local.json (và biến môi trường) mà không làm lộ ra API."""
    cfg_path = os.path.join(base_dir, "config.json")
    try:
        from booksort.vision import gemini_vision as gv
        return gv.load_app_config(cfg_path)
    except Exception:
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
    except Exception:
        keys = fallback_keys
    for sk in keys:
        if sk == "admin_pin":
            public_cfg.pop(sk, None)
        elif sk in public_cfg:
            public_cfg[sk] = ""
    try:
        from booksort.core.io_utils import atomic_write_json
        return bool(atomic_write_json(cfg_path, public_cfg, indent=2, ensure_ascii=False))
    except Exception:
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
    except Exception:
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
    except Exception:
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
    except Exception:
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
    except Exception:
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
    except Exception:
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
    except Exception:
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
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:tiki)", __name__, exc_info=True)
        return ""

    def _from_google() -> str:
        try:
            import requests as _req
            q_str = f"isbn:{isbn.strip()}" if str(isbn or "").strip() else f"{norm_t} {author.strip()}".strip()
            r = _req.get(
                "https://www.googleapis.com/books/v1/volumes",
                params={"q": q_str, "maxResults": 5},
                timeout=3.0,
            )
            if r.status_code == 200:
                for item in (r.json().get("items") or []):
                    vi = item.get("volumeInfo") or {}
                    cand_title = f"{vi.get('title') or ''} {vi.get('subtitle') or ''}".strip()
                    if not str(isbn or "").strip() and not _is_cover_title_match(norm_t, cand_title):
                        continue
                    links = vi.get("imageLinks") or {}
                    th = _clean_th(links.get("thumbnail") or links.get("smallThumbnail") or "")
                    if th:
                        return th
        except Exception:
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
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:ol_cover)", __name__, exc_info=True)
        return ""

    has_vn_diacritics = bool(re.search(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", norm_t, flags=re.I))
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
    if v.startswith("Hybrid→") or v.startswith("Hybrid->"):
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
        except Exception:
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
        except Exception:
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        drive_file_id = str(meta.get("drive_file_id") or "").strip()
        drive_url = str(meta.get("drive_url") or "").strip()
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
    app = Flask(__name__, template_folder=TEMPLATES_DIR)
    app.config["JSON_AS_ASCII"] = False
    app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024  # Giới hạn upload ảnh tối đa 12 MB
    target_db = db or ldb.get_db()
    scans_root = os.path.join(target_db.base_dir, "scans")
    backups_root = os.path.join(target_db.base_dir, "backups")
    _pin_fail_lock = threading.Lock()
    _pin_fails: dict[str, list[float]] = {}
    _PIN_FAILS_MAX = 1024
    _pin_sessions: dict[str, float] = {}
    _pin_sessions_lock = threading.Lock()
    _PIN_SESSIONS_MAX = 256
    _PIN_SESSION_TTL = 12 * 3600
    _COVER_CACHE_LOCK = threading.Lock()
    _COVER_REBUILD_LOCK = threading.Lock()
    _cover_public_cache = {"ts": 0.0, "names": set()}
    _PIN_CFG_LOCK = threading.Lock()
    _pin_cfg_cache = {"key": None, "pin": ""}

    def _required_admin_pin() -> str:
        env_pin = str(os.environ.get("BOOKSORT_ADMIN_PIN") or "").strip()
        if env_pin:
            return env_pin
        cfg_paths = (
            os.path.join(target_db.base_dir, "config.json"),
            os.path.join(target_db.base_dir, "secrets.local.json"),
        )
        key_parts = []
        for cp in cfg_paths:
            try:
                key_parts.append((cp, os.path.getmtime(cp)))
            except OSError:
                key_parts.append((cp, 0.0))
        cache_key = tuple(key_parts)
        with _PIN_CFG_LOCK:
            if _pin_cfg_cache["key"] == cache_key:
                return str(_pin_cfg_cache["pin"] or "")
        raw_cfg = _load_runtime_cfg(target_db.base_dir)
        pin = str(raw_cfg.get("admin_pin") or "").strip()
        with _PIN_CFG_LOCK:
            _pin_cfg_cache["key"] = cache_key
            _pin_cfg_cache["pin"] = pin
        return pin

    def _remote_is_local() -> bool:
        remote = str(request.remote_addr or "").strip()
        return remote in ("", "127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _pin_session_valid(tok: str) -> bool:
        if not tok:
            return False
        now_s = time.time()
        with _pin_sessions_lock:
            exp = _pin_sessions.get(tok)
            if not exp:
                return False
            if exp < now_s:
                _pin_sessions.pop(tok, None)
                return False
            return True

    def _pin_locked(remote: str, now_m: float) -> bool:
        with _pin_fail_lock:
            fails = [t for t in _pin_fails.get(remote, []) if (now_m - t) < 60.0]
            if fails:
                _pin_fails[remote] = fails
            else:
                _pin_fails.pop(remote, None)
            return len(fails) >= 8

    def _verify_pin_value(got: str, req_pin: str) -> tuple:
        """Xác thực PIN kèm rate-limit dùng chung cho login, API header và /scans."""
        remote = str(request.remote_addr or "local").strip() or "local"
        now_m = time.monotonic()
        if _pin_locked(remote, now_m):
            return 429, "Quá nhiều lần nhập sai mã PIN, vui lòng thử lại sau 60s"
        if not got or not hmac.compare_digest(got.encode("utf-8"), req_pin.encode("utf-8")):
            with _pin_fail_lock:
                if remote not in _pin_fails and len(_pin_fails) >= _PIN_FAILS_MAX:
                    stale = [
                        k for k, ts in _pin_fails.items()
                        if not ts or (now_m - max(ts)) >= 60.0
                    ]
                    for k in stale:
                        _pin_fails.pop(k, None)
                    while len(_pin_fails) >= _PIN_FAILS_MAX:
                        oldest_ip = min(_pin_fails, key=lambda k: max(_pin_fails[k]) if _pin_fails[k] else 0.0)
                        _pin_fails.pop(oldest_ip, None)
                lst = [t for t in _pin_fails.get(remote, []) if (now_m - t) < 60.0]
                lst.append(now_m)
                _pin_fails[remote] = lst
            return 401, "Mã PIN Thủ thư không đúng"
        with _pin_fail_lock:
            _pin_fails.pop(remote, None)
        return 0, ""

    def _scan_auth_result(req_pin: str) -> tuple:
        if not req_pin:
            return True, 200
        got_hdr = str(request.headers.get("X-Admin-Pin") or "").strip()
        if got_hdr:
            st, _msg = _verify_pin_value(got_hdr, req_pin)
            return (st == 0), st
        return _pin_session_valid(str(request.cookies.get("booksort_pin") or "").strip()), 200

    def _origin_allowed() -> bool:
        origin = str(request.headers.get("Origin") or "").strip()
        if not origin:
            return True
        try:
            return urllib.parse.urlsplit(origin).netloc.lower() == str(request.host or "").lower()
        except Exception:
            return False

    def _public_cover_names() -> set:
        """Tên file ảnh được phép công khai: bìa sách + ảnh scan thuộc catalog/Judge gần đây.

        Cache 60s + single-flight; truy vấn trực tiếp các cột ảnh thay vì dựng toàn bộ catalog.
        """
        with _COVER_CACHE_LOCK:
            if (time.monotonic() - float(_cover_public_cache.get("ts") or 0.0)) < 60.0:
                return set(_cover_public_cache.get("names") or set())
        with _COVER_REBUILD_LOCK:
            with _COVER_CACHE_LOCK:
                if (time.monotonic() - float(_cover_public_cache.get("ts") or 0.0)) < 60.0:
                    return set(_cover_public_cache.get("names") or set())
            names = set()
            try:
                with target_db.transaction() as conn:
                    for r in conn.execute("SELECT cover_image FROM books WHERE COALESCE(cover_image,'') <> ''").fetchall():
                        nm = os.path.basename(str(r["cover_image"] or "").strip())
                        if nm:
                            names.add(nm)
                    for r in conn.execute(
                        "SELECT image_path FROM scans ORDER BY scanned_at DESC, id DESC LIMIT 150"
                    ).fetchall():
                        nm = os.path.basename(str(r["image_path"] or "").strip())
                        if nm:
                            names.add(nm)
            except Exception:
                _LOG.debug("Không lấy được danh sách ảnh công khai", exc_info=True)
            with _COVER_CACHE_LOCK:
                _cover_public_cache["ts"] = time.monotonic()
                _cover_public_cache["names"] = names
            return set(names)

    @app.post("/api/admin/login")
    def api_admin_login():
        if not _origin_allowed():
            return jsonify({"ok": False, "error": "Nguồn yêu cầu không hợp lệ (Origin bị từ chối)"}), 403
        req_pin = _required_admin_pin()
        if not req_pin:
            return jsonify({"ok": True, "pin_required": False}), 200
        body = request.get_json(silent=True) or {}
        got = str(request.headers.get("X-Admin-Pin") or body.get("pin") or "").strip()
        st, err_msg = _verify_pin_value(got, req_pin)
        if st:
            return jsonify({"ok": False, "error": err_msg}), st
        tok = secrets.token_urlsafe(32)
        now_s = time.time()
        with _pin_sessions_lock:
            for k in [k for k, v in _pin_sessions.items() if v < now_s]:
                _pin_sessions.pop(k, None)
            while len(_pin_sessions) >= _PIN_SESSIONS_MAX:
                oldest_tok = min(_pin_sessions, key=lambda k: _pin_sessions[k])
                _pin_sessions.pop(oldest_tok, None)
            _pin_sessions[tok] = now_s + _PIN_SESSION_TTL
        resp = jsonify({"ok": True})
        secure_cookie = bool(request.is_secure) or str(os.environ.get("BOOKSORT_HTTPS") or "").strip() == "1"
        resp.set_cookie(
            "booksort_pin", tok,
            max_age=_PIN_SESSION_TTL,
            httponly=True,
            samesite="Strict",
            secure=secure_cookie,
            path="/",
        )
        return resp

    @app.post("/api/admin/logout")
    def api_admin_logout():
        tok = str(request.cookies.get("booksort_pin") or "").strip()
        if tok:
            with _pin_sessions_lock:
                _pin_sessions.pop(tok, None)
        resp = jsonify({"ok": True})
        resp.delete_cookie("booksort_pin", path="/")
        return resp

    @app.before_request
    def _admin_security_guard():
        path = request.path or "/"
        is_write_api = request.method in ("POST", "PUT", "PATCH", "DELETE") and path.startswith("/api/")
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
        req_pin = _required_admin_pin()
        if not req_pin:
            # Chưa đặt PIN: chỉ cho phép thao tác từ loopback, chặn mọi truy cập LAN vào API nội bộ.
            if not _remote_is_local():
                return jsonify({"ok": False, "error": "Server chưa cấu hình mã PIN quản trị (BOOKSORT_ADMIN_PIN). Từ chối truy cập từ mạng LAN."}), 403
            return None
        got_hdr = str(request.headers.get("X-Admin-Pin") or "").strip()
        if got_hdr:
            # API client gửi PIN qua header: header tự nó chống CSRF cross-origin.
            st, err_msg = _verify_pin_value(got_hdr, req_pin)
            if st:
                return jsonify({"ok": False, "error": err_msg}), st
            if is_write_api and not _origin_allowed():
                return jsonify({"ok": False, "error": "Nguồn yêu cầu không hợp lệ (Origin bị từ chối)"}), 403
            return None
        if _pin_session_valid(str(request.cookies.get("booksort_pin") or "").strip()):
            if is_write_api:
                if not _origin_allowed():
                    return jsonify({"ok": False, "error": "Nguồn yêu cầu không hợp lệ (Origin bị từ chối)"}), 403
                if str(request.headers.get("X-Requested-With") or "").strip() != "BookSortAI":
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
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:1097)", __name__, exc_info=True)
        return resp

    @app.route("/")
    @app.route("/admin")
    @app.route("/index.html")
    def index():
        q_ui = str(request.args.get("ui") or "").strip().lower()
        if q_ui in ("classic", "refined"):
            mode = q_ui
        else:
            cfg = _load_runtime_cfg(target_db.base_dir)
            raw_m = str(cfg.get("web_ui_mode") or "refined").strip().lower()
            mode = "classic" if raw_m == "classic" else "refined"
        return render_template("index_classic.html" if mode == "classic" else "index.html")

    @app.get("/api/web-ui-mode")
    def api_get_web_ui_mode():
        cfg = _load_runtime_cfg(target_db.base_dir)
        raw_m = str(cfg.get("web_ui_mode") or "refined").strip().lower()
        mode = "classic" if raw_m == "classic" else "refined"
        return jsonify({"ok": True, "mode": mode})

    @app.put("/api/web-ui-mode")
    def api_set_web_ui_mode():
        body = request.get_json(silent=True) or {}
        mode = str(body.get("mode") or "").strip().lower()
        if mode not in ("refined", "classic"):
            return jsonify({"ok": False, "error": "Chế độ không hợp lệ (chỉ hỗ trợ refined / classic)"}), 400
        cfg_path = os.path.join(target_db.base_dir, "config.json")
        raw_cfg = _read_json(cfg_path, {})
        if not isinstance(raw_cfg, dict):
            raw_cfg = {}
        raw_cfg["web_ui_mode"] = mode
        try:
            from booksort.vision import gemini_vision as gv
            gv.save_app_config(cfg_path, raw_cfg)
        except Exception:
            if not _write_config_atomic_fallback(cfg_path, raw_cfg):
                return jsonify({"ok": False, "error": "Không lưu được config.json"}), 500
        return jsonify({"ok": True, "mode": mode})

    @app.route("/public")
    @app.route("/user")
    def public_portal():
        return render_template("public.html")

    @app.route("/judge")
    @app.route("/live")
    def judge_portal():
        return render_template("judge.html")

    @app.get("/api/judge/live")
    def api_judge_live():
        return jsonify(build_judge_live_payload(target_db))

    # ---------------- PUBLIC READER / STUDENT PORTAL API ----------------
    seed_covers_root = os.path.join(target_db.base_dir, "seed_covers")

    @app.get("/seed-covers/<path:filename>")
    def serve_seed_cover(filename):
        resp = send_from_directory(seed_covers_root, filename)
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    def _enrich_rfid_tag(tag_obj):
        if isinstance(tag_obj, dict) and isinstance(tag_obj.get("active_loans"), list):
            for al in tag_obj["active_loans"]:
                al["borrow_image_url"] = _scan_url(al.get("borrow_image") or al.get("book_cover_image") or "")
        return tag_obj

    @app.get("/api/rfid/latest")
    def api_rfid_latest():
        try:
            with target_db.transaction() as conn:
                row = conn.execute(
                    "SELECT id, created_at, details_json FROM system_events WHERE code IN ('RFID_TAP', 'RFID_SCAN') ORDER BY id DESC LIMIT 1"
                ).fetchone()
            if row:
                d = json.loads(row["details_json"] or "{}") if row["details_json"] else {}
                uid = str(d.get("uid") or "").strip().upper()
                tag = _enrich_rfid_tag(target_db.get_rfid_tag(uid)) if uid else None
                return jsonify({"ok": True, "event_id": int(row["id"]), "uid": uid, "ts": row["created_at"], "tag": tag})
        except Exception as exc:
            _LOG.warning("Lỗi đọc sự kiện RFID mới nhất: %s", exc, exc_info=True)
        return jsonify({"ok": True, "event_id": 0, "uid": "", "ts": "", "tag": None})

    @app.get("/api/rfid/tags")
    def api_list_rfid_tags():
        items = target_db.list_rfid_tags(
            q=request.args.get("q", ""),
            tag_type=request.args.get("type", ""),
            limit=max(1, min(1000, _safe_int(request.args.get("limit"), 200))),
        )
        return jsonify({"ok": True, "items": items})

    @app.get("/api/rfid/tags/<uid>")
    def api_get_rfid_tag(uid):
        tag = _enrich_rfid_tag(target_db.get_rfid_tag(uid))
        return jsonify({"ok": True, "found": bool(tag), "tag": tag})

    @app.post("/api/rfid/tags")
    def api_upsert_rfid_tag():
        body = request.get_json(silent=True) or {}
        uid = str(body.get("uid") or "").strip()
        if not uid:
            return jsonify({"ok": False, "error": "Thiếu UID thẻ RFID"}), 400
        try:
            tag = target_db.upsert_rfid_tag(
                uid=uid,
                tag_type=body.get("tag_type", "borrower"),
                book_id=body.get("book_id"),
                book_title=body.get("book_title", ""),
                author=body.get("author", ""),
                dkcb_code=body.get("dkcb_code", ""),
                shelf_location=body.get("shelf_location", ""),
                borrower_name=body.get("borrower_name", ""),
                borrower_class=body.get("borrower_class", ""),
                borrower_code=body.get("borrower_code", ""),
                notes=body.get("notes", ""),
            )
            return jsonify({"ok": True, "tag": _enrich_rfid_tag(tag)})
        except Exception as e:
            return jsonify({"ok": False, "error": _client_error(e)}), 400

    @app.delete("/api/rfid/tags/<uid>")
    def api_delete_rfid_tag(uid):
        deleted = target_db.delete_rfid_tag(uid)
        return jsonify({"ok": True, "deleted": deleted})

    @app.get("/api/public/catalog")
    def api_public_catalog():
        data = target_db.get_public_catalog(
            q=request.args.get("q", ""),
            subject=request.args.get("subject", ""),
            grade=request.args.get("grade", ""),
            available_only=request.args.get("available", "") in ("1", "true"),
        )
        for it in data["items"]:
            img_name = os.path.basename(it.get("cover_image") or "")
            real_img_url = (
                f"/scans/{urllib.parse.quote(img_name)}"
                if (img_name and os.path.isfile(os.path.join(scans_root, img_name)))
                else ""
            )
            pdf_cover_url = _match_official_pdf_cover(
                target_db.base_dir,
                it.get("title", ""),
                it.get("subject", ""),
                it.get("grade", ""),
            )
            if not pdf_cover_url:
                thumb = str(it.get("thumbnail") or "").strip()
                if thumb.startswith(("http://", "https://")) and not any(pm in thumb for pm in _POISONED_COVER_MARKERS) and not _is_generic_subject_only(_clean_cover_query(it.get("title", ""))):
                    pdf_cover_url = _safe_cover_url(thumb)
            if "thumbnail" in it:
                it["thumbnail"] = _safe_cover_url(it.get("thumbnail") or "")
            it["real_image_url"] = real_img_url
            it["pdf_cover_url"] = pdf_cover_url
            it["image_url"] = pdf_cover_url or real_img_url
            from booksort.library import slims_exporter as _sx
            _ddc = _sx.infer_ddc_code(it.get("title", ""), it.get("subject", ""))
            it["ddc"] = _ddc
            it["shelf_location"] = f"Kệ DDC {_ddc}" if _ddc else "Kệ tổng hợp"
        return jsonify(data)

    @app.get("/api/public/suggest")
    def api_public_suggest():
        q = request.args.get("q", "")
        return jsonify({"items": target_db.suggest_books(q, limit=6)})

    @app.get("/api/public/cover-lookup")
    def api_public_cover_lookup():
        title = str(request.args.get("title") or "").strip()
        author = str(request.args.get("author") or "").strip()
        isbn = str(request.args.get("isbn") or "").strip()
        if len(_norm_vn_text(title)) < 3 or _norm_vn_text(title) == "khac truyen":
            return jsonify({"ok": True, "cover_url": "", "cached": True})
        # GET chỉ đọc: tuyệt đối không ghi DB/không mutate scan từ endpoint công khai.
        cover_url, was_cached = _lookup_official_cover_online(target_db.base_dir, title, author=author, isbn=isbn)
        return jsonify({"ok": True, "cover_url": cover_url, "cached": was_cached})

    @app.post("/api/books/import-from-scans")
    def api_import_scans_to_books():
        res = target_db.import_scans_to_books()
        target_db.log_event("INFO", "DB", "IMPORT_SCANS_BOOKS", f"Nhập sách từ Nhật ký quét: {res}", res)
        return jsonify({"ok": True, "result": res})

    # ---------------- HEALTH & DASHBOARD ----------------
    from booksort.web.telemetry_bp import create_telemetry_blueprint
    app.register_blueprint(create_telemetry_blueprint(target_db))

    @app.get("/api/dashboard")
    def api_dashboard():
        return jsonify(build_dashboard_payload(target_db))

    # ---------------- STATION STATISTICS (mô-đun dùng chung station_stats) ----------------
    def _stats_filters_from_request() -> dict:
        period = str(request.args.get("period") or "day").strip().lower() or "day"
        return {
            "period": period,
            "start": str(request.args.get("start") or "").strip(),
            "end": str(request.args.get("end") or "").strip(),
            "q": str(request.args.get("q") or "").strip(),
            "bin_filter": str(request.args.get("bin") or "").strip(),
        }

    def _stats_module_missing_response():
        if station_stats is None:
            return jsonify({"ok": False, "error": "Mô-đun thống kê station_stats chưa sẵn sàng"}), 503
        return None

    def _stats_public_row(row) -> dict:
        """Loại bỏ image_path thô, chỉ trả URL ảnh bìa an toàn qua endpoint quét hiện có."""
        if not isinstance(row, dict):
            return {}
        out = dict(row)
        raw = out.pop("image_path", "")
        name = os.path.basename(str(raw or "").strip())
        drive_file_id = str(out.pop("drive_file_id", "") or "").strip()
        out.pop("drive_url", None)
        if name and os.path.isfile(os.path.join(scans_root, name)):
            out["image_url"] = f"/scans/{urllib.parse.quote(name)}"
        elif drive_file_id:
            out["image_url"] = f"https://drive.google.com/thumbnail?id={urllib.parse.quote(drive_file_id)}&sz=w200"
        else:
            out["image_url"] = ""
        return out

    def _stats_public_report(filters: dict, page: int, per_page: int) -> dict:
        report = station_stats.report(target_db, **filters, page=page, per_page=per_page)
        if isinstance(report, dict) and isinstance(report.get("rows"), list):
            report["rows"] = [_stats_public_row(r) for r in report["rows"]]
        return report

    def _stats_admin_ok() -> bool:
        """Tuân thủ đúng các kiểm tra quản trị hiện có cho trang HTML Thống kê."""
        req_pin = _required_admin_pin()
        if not req_pin:
            return _remote_is_local()
        got_hdr = str(request.headers.get("X-Admin-Pin") or "").strip()
        if got_hdr:
            st, _msg = _verify_pin_value(got_hdr, req_pin)
            return st == 0
        return _pin_session_valid(str(request.cookies.get("booksort_pin") or "").strip())

    @app.route("/statistics")
    @app.route("/stats")
    def statistics_page():
        if not _stats_admin_ok():
            return Response(
                "<!doctype html><html lang='vi'><meta charset='utf-8'>"
                "<title>Cần mã PIN Thủ thư</title>"
                "<body style='font-family:system-ui,sans-serif;background:#0b2545;color:#e8f1f8;"
                "margin:0;display:flex;min-height:100vh;align-items:center;justify-content:center;text-align:center'>"
                "<div><h1>Trang Thống kê cần đăng nhập</h1>"
                "<p>Vui lòng đăng nhập bằng mã PIN Thủ thư rồi mở lại trang Thống kê.</p>"
                "<p><a style='color:#2dd4bf' href='/admin'>Quay lại trang quản trị</a></p></div></body></html>",
                status=401,
                mimetype="text/html; charset=utf-8",
            )
        return render_template("statistics.html")

    @app.get("/api/statistics")
    def api_statistics():
        missing = _stats_module_missing_response()
        if missing:
            return missing
        try:
            page = max(1, _safe_int(request.args.get("page"), 1))
            per_page = max(1, min(200, _safe_int(request.args.get("per_page"), 30)))
            report = _stats_public_report(_stats_filters_from_request(), page, per_page)
            return jsonify({"ok": True, "report": report})
        except ValueError as e:
            return jsonify({"ok": False, "error": _client_error(e)}), 400
        except Exception:
            _LOG.warning("Không tạo được báo cáo thống kê", exc_info=True)
            return jsonify({"ok": False, "error": "Không tạo được báo cáo thống kê"}), 500

    @app.get("/api/export/statistics.<fmt>")
    def api_export_statistics(fmt):
        missing = _stats_module_missing_response()
        if missing:
            return missing
        fmt = str(fmt or "").strip().lower()
        if fmt not in ("csv", "xlsx", "pdf"):
            return jsonify({"ok": False, "error": "Định dạng xuất không hợp lệ (chỉ hỗ trợ csv/xlsx/pdf)"}), 400
        try:
            data = station_stats.export_bytes(target_db, fmt, **_stats_filters_from_request())
        except ValueError as e:
            return jsonify({"ok": False, "error": _client_error(e)}), 400
        except Exception:
            _LOG.warning("Không xuất được báo cáo thống kê", exc_info=True)
            return jsonify({"ok": False, "error": "Không xuất được tệp thống kê"}), 500
        if not isinstance(data, (bytes, bytearray)):
            return jsonify({"ok": False, "error": "Máy chủ trả về tệp không hợp lệ"}), 500
        mimetypes = {
            "csv": "text/csv; charset=utf-8",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "pdf": "application/pdf",
        }
        return Response(
            bytes(data),
            mimetype=mimetypes[fmt],
            headers={"Content-Disposition": f'attachment; filename="booksort_thong_ke.{fmt}"'},
        )

    @app.put("/api/config/mode")
    def api_update_mode_config():
        """Cập nhật active_mode / ai_engine / custom_rules Mode 3 và lưu config.json để App Desktop đồng bộ theo thời gian thực."""
        body = request.get_json(silent=True) or {}
        cfg_path = os.path.join(target_db.base_dir, "config.json")
        raw_cfg = _read_json(cfg_path, {})
        if not isinstance(raw_cfg, dict):
            raw_cfg = {}

        if "active_mode" in body:
            am = str(body.get("active_mode") or "").strip().lower()
            if am not in ("mode1", "mode2", "mode3", "mode4", "mode5", "mode6"):
                return jsonify({"ok": False, "error": "Chế độ không hợp lệ (chỉ hỗ trợ mode1..mode6)"}), 400
            raw_cfg["active_mode"] = am

        if "ai_engine" in body:
            eng = str(body.get("ai_engine") or "").strip().lower()
            if eng not in ("gemini", "hybrid", "fast"):
                return jsonify({"ok": False, "error": "Động cơ AI không hợp lệ (gemini/hybrid/fast)"}), 400
            raw_cfg["ai_engine"] = eng

        if "capture_delay_ms" in body:
            try:
                raw_cfg["capture_delay_ms"] = max(0, min(2500, int(float(body.get("capture_delay_ms")))))
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "Trễ chụp không hợp lệ (0-2500 ms)"}), 400

        if "stop_to_capture" in body:
            raw_cfg["stop_to_capture"] = bool(body.get("stop_to_capture"))

        if "stop_settle_ms" in body:
            try:
                raw_cfg["stop_settle_ms"] = max(40, min(800, int(float(body.get("stop_settle_ms")))))
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "Thời gian ổn định dừng không hợp lệ (40-800 ms)"}), 400

        if "conveyor_speed" in body:
            try:
                raw_cfg["conveyor_speed"] = max(0, min(255, int(float(body.get("conveyor_speed")))))
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "Tốc độ băng tải không hợp lệ (0-255 PWM)"}), 400

        if "cloud_provider" in body:
            cp = str(body.get("cloud_provider") or "").strip().lower()
            if cp not in ("gemini", "openrouter"):
                return jsonify({"ok": False, "error": "Nhà cung cấp Cloud không hợp lệ (gemini/openrouter)"}), 400
            raw_cfg["cloud_provider"] = cp

        if isinstance(body.get("custom_rules"), dict):
            cur_cr = _normalize_custom_rules(raw_cfg.get("custom_rules"))
            max_lens = {"extra_prompt": 1500, "bin1_desc": 600, "bin2_desc": 600, "bin3_desc": 600}
            for k in cur_cr:
                if k in body["custom_rules"]:
                    lim = max_lens.get(k, 120)
                    cur_cr[k] = str(body["custom_rules"][k] or "").strip()[:lim]
            raw_cfg["custom_rules"] = cur_cr

        if isinstance(body.get("subject_rules"), dict):
            raw_cfg["subject_rules"] = _normalize_subject_rules(body.get("subject_rules"))
        if isinstance(body.get("class_rules"), dict):
            raw_cfg["class_rules"] = _normalize_class_quota_rules(body.get("class_rules"))
        reset_cls = str(body.get("reset_class_done") or "").strip()
        if reset_cls:
            cr_cur = _normalize_class_quota_rules(raw_cfg.get("class_rules"))
            if reset_cls == "__all__":
                for cn, cc in cr_cur["classes"].items():
                    cr_cur["done"][cn] = {cc["bin1_subject"]: 0, cc["bin2_subject"]: 0, cc["bin3_subject"]: 0}
            elif reset_cls in cr_cur["classes"]:
                cc = cr_cur["classes"][reset_cls]
                cr_cur["done"][reset_cls] = {cc["bin1_subject"]: 0, cc["bin2_subject"]: 0, cc["bin3_subject"]: 0}
            raw_cfg["class_rules"] = cr_cur
        del_cls = str(body.get("delete_class") or "").strip()
        if del_cls:
            cr_cur = _normalize_class_quota_rules(raw_cfg.get("class_rules"))
            if len(cr_cur["classes"]) > 1 and del_cls in cr_cur["classes"]:
                cr_cur["classes"].pop(del_cls, None)
                cr_cur["done"].pop(del_cls, None)
                if cr_cur["active_class"] == del_cls:
                    cr_cur["active_class"] = next(iter(cr_cur["classes"]))
                cr_cur["is_sample_template"] = False
            raw_cfg["class_rules"] = _normalize_class_quota_rules(cr_cur)

        try:
            from booksort.ocr import core as core
            if isinstance(raw_cfg.get("custom_rules"), dict) and os.path.abspath(target_db.base_dir) == os.path.abspath(core.BASE_DIR):
                cr = raw_cfg["custom_rules"]
                core.MODES["mode3"]["bins"] = {
                    "1R": (cr.get("bin1_name") or "Ngăn 1", cr.get("bin1_desc") or ""),
                    "2R": (cr.get("bin2_name") or "Ngăn 2", cr.get("bin2_desc") or ""),
                    "PASS": (cr.get("bin3_name") or "Ngăn 3", cr.get("bin3_desc") or ""),
                }
                core.MODES["mode3"]["extra_prompt"] = cr.get("extra_prompt") or ""
            if isinstance(raw_cfg.get("subject_rules"), dict) and os.path.abspath(target_db.base_dir) == os.path.abspath(core.BASE_DIR):
                if hasattr(core, "apply_subject_rules_to_modes"):
                    core.apply_subject_rules_to_modes(raw_cfg["subject_rules"])
            if isinstance(raw_cfg.get("class_rules"), dict) and os.path.abspath(target_db.base_dir) == os.path.abspath(core.BASE_DIR):
                if hasattr(core, "apply_class_rules_to_modes"):
                    core.apply_class_rules_to_modes(raw_cfg["class_rules"])
            from booksort.vision import gemini_vision as _gv_mode
            _gv_mode.save_app_config(cfg_path, raw_cfg)
            saved = True
        except Exception:
            saved = _write_config_atomic_fallback(cfg_path, raw_cfg)

        if not saved:
            return jsonify({"ok": False, "error": "Không lưu được config.json"}), 500
        cfg_safe = _sanitized_config(target_db.base_dir)
        target_db.log_event(
            "INFO", "DB", "CONFIG_MODE_UPDATED",
            f"Web cập nhật cấu hình phân loại: {cfg_safe['active_mode'].upper()} ({cfg_safe['ai_engine']})",
            {"active_mode": cfg_safe["active_mode"], "ai_engine": cfg_safe["ai_engine"]},
        )
        try:
            fbsync.schedule_judge_live_push(target_db)
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:1350)", __name__, exc_info=True)
        return jsonify({"ok": True, "config": cfg_safe})

    # ---------------- BOOKS CRUD + GOOGLE BOOKS / PPDVN LOOKUP ----------------
    @app.get("/api/books")
    def api_list_books():
        return jsonify(
            target_db.list_books(
                q=request.args.get("q", ""),
                subject=request.args.get("subject", ""),
                grade=request.args.get("grade", ""),
                default_bin=request.args.get("bin", ""),
                ppdvn_only=request.args.get("ppdvn", "") in ("1", "true"),
                page=_safe_int(request.args.get("page"), 1),
                per_page=_safe_int(request.args.get("per_page"), 25),
            )
        )

    @app.get("/api/books/<int:book_id>")
    def api_get_book(book_id: int):
        item = target_db.get_book_detail(book_id)
        if not item:
            return jsonify({"ok": False, "error": "Không tìm thấy đầu sách"}), 404
        img_name = os.path.basename(item.get("cover_image") or "")
        item["image_url"] = (
            f"/scans/{urllib.parse.quote(img_name)}"
            if (img_name and os.path.isfile(os.path.join(scans_root, img_name)))
            else ""
        )
        return jsonify({"ok": True, "item": item})

    @app.post("/api/books")
    def api_create_book():
        body = request.get_json(silent=True) or {}
        save_uid = str(body.get("save_uid") or "").strip()
        try:
            with target_db.transaction(immediate=True) as conn:
                if save_uid:
                    existing_op = target_db.get_book_by_save_op(save_uid, conn=conn)
                    if existing_op:
                        return jsonify({"ok": True, "item": existing_op, "deduplicated": True, "replayed": True}), 200
                isbn_val = _norm_isbn(body.get("isbn"))
                if not isbn_val:
                    existing_ed = target_db.find_book_by_edition_key(body, conn=conn)
                    if existing_ed:
                        upd = {}
                        for k in (
                            "author", "publisher", "publish_year", "subject", "grade", "category",
                            "price_vnd", "page_count", "description", "notes", "shelf_location",
                        ):
                            if k in body and body.get(k) not in (None, ""):
                                upd[k] = body[k]
                        if "total_copies" in body and body.get("total_copies") not in (None, ""):
                            req_total = max(0, _safe_int(body.get("total_copies"), existing_ed["total_copies"]))
                            if req_total > int(existing_ed.get("total_copies") or 0):
                                upd["total_copies"] = req_total
                        if "slims_json" in body and isinstance(body.get("slims_json"), dict):
                            old_sj = ldb._extract_slims_dict(existing_ed.get("slims_json"))
                            upd["slims_json"] = {**old_sj, **body["slims_json"]}
                        book = target_db.update_book(int(existing_ed["id"]), upd, conn=conn) if upd else existing_ed
                        if save_uid and book:
                            target_db.link_book_save_op(save_uid, int(book["id"]), conn=conn)
                        return jsonify({"ok": True, "item": book, "deduplicated": True}), 200
                book = target_db.create_book(body, conn=conn)
                if save_uid and book:
                    target_db.link_book_save_op(save_uid, int(book["id"]), conn=conn)
                return jsonify({"ok": True, "item": book}), 201
        except ValueError as e:
            return jsonify({"ok": False, "error": _client_error(e)}), 400
        except sqlite3.IntegrityError:
            return jsonify({"ok": False, "error": "Mã ISBN này đã tồn tại trong cơ sở dữ liệu"}), 409

    @app.put("/api/books/<int:book_id>")
    def api_update_book(book_id: int):
        body = request.get_json(silent=True) or {}
        try:
            book = target_db.update_book(book_id, body)
            if not book:
                return jsonify({"ok": False, "error": "Không tìm thấy đầu sách"}), 404
            return jsonify({"ok": True, "item": book})
        except ValueError as e:
            return jsonify({"ok": False, "error": _client_error(e)}), 400
        except sqlite3.IntegrityError:
            return jsonify({"ok": False, "error": "Mã ISBN bị trùng với đầu sách khác"}), 409

    @app.delete("/api/books/<int:book_id>")
    def api_delete_book(book_id: int):
        try:
            if not target_db.delete_book(book_id):
                return jsonify({"ok": False, "error": "Không tìm thấy đầu sách"}), 404
        except ValueError as e:
            return jsonify({"ok": False, "error": _client_error(e)}), 409
        return jsonify({"ok": True})

    @app.post("/api/books/lookup")
    def api_lookup_book():
        body = request.get_json(silent=True) or {}
        query = str(body.get("query") or "").strip()
        if not query:
            return jsonify({"ok": False, "error": "Vui lòng nhập tên sách hoặc ISBN để tra cứu"}), 400
        raw_cfg = _load_runtime_cfg(target_db.base_dir)
        gkey = str(raw_cfg.get("google_books_api_key") or "").strip()
        meta = blookup.lookup_book_metadata(query, google_books_api_key=gkey)
        return jsonify({"ok": True, "meta": meta})

    @app.get("/api/book-search")
    def api_vietnam_book_search():
        q = str(request.args.get("q") or "").strip()
        if not q:
            return jsonify({"ok": False, "error": "Thiếu tham số ?q="}), 400
        pub = str(request.args.get("publisher") or "").strip()
        auth = str(request.args.get("author") or "").strip()
        curr = str(request.args.get("curriculum") or "").strip()
        try:
            limit = max(1, min(10, int(request.args.get("limit") or 5)))
        except Exception:
            limit = 5
        nocache = str(request.args.get("nocache") or "").strip().lower() in ("1", "true", "yes")
        t_s = time.time()
        res = blookup.vietnam_book_search(
            title=q,
            publisher=pub,
            author=auth,
            curriculum=curr,
            timeout=1.8,
            max_results=limit,
            use_cache=not nocache,
        )
        return jsonify({
            "ok": True,
            "query": q,
            "elapsed_ms": int((time.time() - t_s) * 1000),
            "count": len(res),
            "results": res,
        })

    # ---------------- SCANS HISTORY, RICH BOOK DOSSIER & VERIFICATION ----------------
    def _decorate_scan(item: dict) -> dict:
        if "metadata" not in item:
            try:
                item["metadata"] = json.loads(item.get("metadata_json") or "{}")
            except Exception:
                item["metadata"] = {}
        meta = item["metadata"] if isinstance(item["metadata"], dict) else {}
        img_name = os.path.basename(item.get("image_path") or "")
        has_local = bool(img_name and os.path.isfile(os.path.join(scans_root, img_name)))
        drive_file_id = str(meta.get("drive_file_id") or "").strip()
        drive_url = str(meta.get("drive_url") or "").strip()
        if has_local:
            item["image_url"] = f"/scans/{urllib.parse.quote(img_name)}"
            item["storage_state"] = "local+drive" if drive_file_id else "local"
        elif drive_file_id:
            item["image_url"] = f"https://drive.google.com/thumbnail?id={urllib.parse.quote(drive_file_id)}&sz=w800"
            item["storage_state"] = "drive"
        else:
            item["image_url"] = ""
            item["storage_state"] = ""
        item["drive_file_id"] = drive_file_id
        item["drive_url"] = drive_url
        c = float(item.get("ocr_conf") or 0.0)
        item["ocr_conf_pct"] = round(c * 100, 1) if c <= 1.0 else round(c, 1)
        return item

    @app.get("/api/scans")
    def api_list_scans():
        data = target_db.list_scans(
            q=request.args.get("q", ""),
            bin_filter=request.args.get("bin", ""),
            mode_filter=request.args.get("mode", ""),
            page=_safe_int(request.args.get("page"), 1),
            per_page=_safe_int(request.args.get("per_page"), 30),
        )
        data["items"] = [_decorate_scan(it) for it in data["items"]]
        return jsonify(data)

    @app.get("/api/scans/<int:scan_id>")
    def api_get_scan_detail(scan_id: int):
        detail = target_db.get_scan_detail(scan_id)
        if not detail:
            return jsonify({"ok": False, "error": "Không tìm thấy lượt quét"}), 404
        return jsonify({"ok": True, "item": _decorate_scan(detail)})

    @app.post("/api/scans/<int:scan_id>/enrich")
    def api_enrich_scan(scan_id: int):
        detail = target_db.get_scan_detail(scan_id)
        if not detail:
            return jsonify({"ok": False, "error": "Không tìm thấy lượt quét"}), 404
        raw_cfg = _load_runtime_cfg(target_db.base_dir)
        gkey = str(raw_cfg.get("google_books_api_key") or "").strip()
        gem_key = str(raw_cfg.get("gemini_api_key") or "").strip()
        gem_model = str(raw_cfg.get("gemini_model") or "gemini-flash-lite-latest").strip()
        cloud_prov = str(raw_cfg.get("cloud_provider") or "gemini").strip().lower()
        or_key = str(raw_cfg.get("openrouter_api_key") or "").strip()
        or_model = str(raw_cfg.get("openrouter_model") or "google/gemini-2.5-flash-lite").strip()
        img_name = os.path.basename(detail.get("image_path") or "")
        img_abs = os.path.join(scans_root, img_name) if img_name else ""
        query = (detail.get("ocr_text") or "").strip()
        dossier = blookup.enrich_book_dossier(
            query=query,
            image_path=img_abs if os.path.isfile(img_abs) else "",
            google_books_api_key=gkey,
            gemini_api_key=gem_key,
            gemini_model=gem_model,
            timeout=15.0,
            cloud_provider=cloud_prov,
            openrouter_api_key=or_key,
            openrouter_model=or_model,
        )
        updated = target_db.update_scan_metadata(scan_id, dossier, mark_reviewed=False)
        target_db.log_event(
            "INFO", "DB", "SCAN_ENRICHED",
            f"Đã làm giàu hồ sơ sách lượt quét #{scan_id}: {dossier.get('title', '')[:60]}",
            {"sources": dossier.get("sources", [])},
        )
        return jsonify({"ok": True, "item": _decorate_scan(updated)})

    @app.put("/api/scans/<int:scan_id>/metadata")
    def api_update_scan_metadata(scan_id: int):
        body = request.get_json(silent=True) or {}
        updated = target_db.update_scan_metadata(scan_id, body, merge=True, mark_reviewed=True)
        if not updated:
            return jsonify({"ok": False, "error": "Không tìm thấy lượt quét"}), 404
        target_db.log_event(
            "INFO", "DB", "SCAN_META_EDITED",
            f"Người kiểm duyệt đã cập nhật thông tin sách lượt quét #{scan_id}: {body.get('title', '')[:60]}",
        )
        return jsonify({"ok": True, "item": _decorate_scan(updated)})

    @app.post("/api/scans/<int:scan_id>/save-book")
    def api_save_scan_as_book(scan_id: int):
        body = request.get_json(silent=True) or {}
        dup_action = str(body.pop("duplicate_action", "auto") or "auto")
        try:
            book = target_db.save_scan_as_book(scan_id, overrides=body, duplicate_action=dup_action)
            if not book:
                return jsonify({"ok": False, "error": "Không tìm thấy lượt quét"}), 404
            return jsonify({"ok": True, "book": book}), 201
        except ValueError as e:
            return jsonify({"ok": False, "error": _client_error(e)}), 400
        except sqlite3.IntegrityError:
            return jsonify({"ok": False, "error": "ISBN của sách bị trùng trong kho"}), 409

    @app.patch("/api/scans/<int:scan_id>")
    def api_verify_scan(scan_id: int):
        body = request.get_json(silent=True) or {}
        exp = body.get("expected_bin")
        if not exp:
            return jsonify({"ok": False, "error": "Thiếu nhãn ngăn expected_bin (1R/2R/PASS)"}), 400
        try:
            updated = target_db.verify_scan(scan_id, exp, teach=bool(body.get("teach", True)))
        except ValueError as e:
            return jsonify({"ok": False, "error": _client_error(e)}), 400
        if not updated:
            return jsonify({"ok": False, "error": "Không tìm thấy lượt quét"}), 404
        return jsonify({"ok": True, "item": _decorate_scan(updated)})

    @app.delete("/api/scans/<int:scan_id>")
    def api_delete_scan(scan_id: int):
        if not target_db.delete_scan(scan_id):
            return jsonify({"ok": False, "error": "Không tìm thấy lượt quét"}), 404
        return jsonify({"ok": True})

    # ---------------- LEARNED AI MEMORY ----------------
    @app.get("/api/learned")
    def api_list_learned():
        return jsonify({"items": target_db.list_learned()})

    @app.delete("/api/learned/<int:pattern_id>")
    def api_delete_learned(pattern_id: int):
        if not target_db.delete_learned(pattern_id):
            return jsonify({"ok": False, "error": "Không tìm thấy mẫu học"}), 404
        return jsonify({"ok": True})

    @app.post("/api/learned/seed-cover")
    def api_seed_cover_learned():
        """Nạp trước mẫu ảnh bìa + nhãn từ Web Dashboard vào SQLite, learned_books.json và kho books."""
        body = request.form if request.files else (request.get_json(silent=True) or {})
        title = str(body.get("title") or "").strip()
        target_bin = str(body.get("target_bin") or "PASS").strip().upper()
        if len(title) < 2:
            return jsonify({"ok": False, "error": "Tên sách phải có ít nhất 2 ký tự"}), 400
        if target_bin not in ("1R", "2R", "PASS"):
            return jsonify({"ok": False, "error": "Ngăn phân loại không hợp lệ (1R/2R/PASS)"}), 400
        raw_cfg = _load_runtime_cfg(target_db.base_dir)
        mk = str(body.get("mode_key") or raw_cfg.get("active_mode") or "mode1").strip().lower()
        if mk not in ("mode1", "mode2", "mode3", "mode4", "mode5", "mode6"):
            mk = "mode1"

        os.makedirs(scans_root, exist_ok=True)
        img_rel = ""
        if "image" in request.files and request.files["image"].filename:
            f = request.files["image"]
            raw = f.read()
            import cv2
            import numpy as np
            decoded = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR) if raw else None
            if decoded is None or getattr(decoded, "size", 0) == 0:
                return jsonify({"ok": False, "error": "Tệp ảnh bìa không hợp lệ"}), 400
            ok_enc, jbuf = cv2.imencode(".jpg", decoded, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            if not ok_enc:
                return jsonify({"ok": False, "error": "Không mã hóa được ảnh bìa"}), 500
            fname = f"seed_{int(time.time() * 1000)}.jpg"
            abs_p = os.path.join(scans_root, fname)
            with open(abs_p, "wb") as out_fh:
                out_fh.write(jbuf.tobytes())
            img_rel = f"scans/{fname}"
        else:
            scan_id = _safe_int(body.get("scan_id"), 0)
            if scan_id:
                sc = target_db.get_scan_detail(scan_id)
                if sc and sc.get("image_path") and target_db._resolve_scan_image_abs(sc.get("image_path")):
                    img_rel = str(sc.get("image_path"))
        if not img_rel:
            return jsonify({"ok": False, "error": "Cần chọn ảnh bìa sách hoặc scan_id hợp lệ"}), 400

        target_db.upsert_learned(title, target_bin, source="web", mode_key=mk)
        subj, gr = blookup.infer_subject_and_grade(title)
        book_rec = None
        try:
            book_rec = target_db.ensure_seed_book({
                "title": title,
                "subject": subj,
                "grade": gr,
                "default_bin": target_bin,
                "source": "seed_cover",
                "cover_image": img_rel,
                "total_copies": 1,
                "available_copies": 1,
            })
        except Exception as exc:
            _LOG.warning("Không thể lưu bản ghi seed_cover cho '%s': %s", title, exc, exc_info=True)
            book_rec = None
        target_db.log_event(
            "INFO", "DB", "SEED_COVER_ADDED",
            f"Web nạp mẫu bìa '{title[:60]}' -> {target_bin} ({mk.upper()})",
            {"title": title, "target_bin": target_bin, "mode_key": mk, "image_path": img_rel},
        )
        return jsonify({
            "ok": True,
            "title": title,
            "target_bin": target_bin,
            "mode_key": mk,
            "image_path": img_rel,
            "image_url": _scan_url(img_rel),
            "book_id": book_rec.get("id") if isinstance(book_rec, dict) else None,
        }), 201

    # ---------------- INVENTORY ----------------
    @app.get("/api/inventory")
    def api_get_inventory():
        return jsonify({"items": target_db.get_inventory_matrix()})

    @app.put("/api/inventory")
    def api_put_inventory():
        body = request.get_json(silent=True) or {}
        try:
            res = target_db.set_inventory(
                subject=body.get("subject", ""),
                grade=body.get("grade", ""),
                quantity=body.get("quantity"),
                delta=body.get("delta"),
            )
            return jsonify({"ok": True, "item": res})
        except ValueError as e:
            return jsonify({"ok": False, "error": _client_error(e)}), 400

    # ---------------- LOANS (CIRCULATION & RETURN CONDITION CV COMPARISON) ----------------
    def _scan_url(rel_or_abs: str) -> str:
        name = os.path.basename(rel_or_abs or "")
        return f"/scans/{urllib.parse.quote(name)}" if (name and os.path.isfile(os.path.join(scans_root, name))) else ""

    @app.get("/api/loans/available-items")
    def api_loans_available():
        items = target_db.list_lendable_items()
        for it in items:
            it["image_url"] = _scan_url(it.get("cover_image", ""))
        return jsonify({"items": items})

    @app.get("/api/loans")
    def api_list_loans():
        req_status = str(request.args.get("status", "") or "").strip().upper()
        db_status = "" if req_status == "DUE_SOON" else req_status
        raw_limit = request.args.get("limit")
        limit_val = None
        if raw_limit not in (None, ""):
            parsed_lim = _safe_int(raw_limit, 0)
            if parsed_lim > 0:
                limit_val = parsed_lim
        items = target_db.list_loans(
            status=db_status,
            q=request.args.get("q", ""),
            borrower_rfid_uid=request.args.get("borrower_rfid_uid", ""),
            limit=limit_val,
        )
        if req_status == "DUE_SOON":
            items = [l for l in items if l.get("is_due_soon")]
        for l in items:
            l["borrow_image_url"] = _scan_url(l.get("borrow_image") or l.get("book_cover_image") or "")
            l["return_image_url"] = _scan_url(l.get("return_image", ""))
            l["compare_image_url"] = _scan_url(l.get("compare_image", ""))
            try:
                l["damage_regions"] = json.loads(l.get("damage_regions_json") or "[]")
            except Exception:
                l["damage_regions"] = []
        return jsonify({"items": items})

    @app.get("/api/loans/dashboard")
    def api_loans_dashboard():
        dash_data = target_db.get_loans_dashboard()
        for b in dash_data.get("borrowers", []):
            for al in b.get("active_loans", []):
                al["borrow_image_url"] = _scan_url(al.get("borrow_image") or al.get("book_cover_image") or "")
        return jsonify({"ok": True, **dash_data})

    @app.post("/api/loans")
    def api_create_loan():
        body = request.get_json(silent=True) or {}
        try:
            loan = target_db.create_loan(body)
            return jsonify({"ok": True, "item": loan}), 201
        except LookupError as e:
            return jsonify({"ok": False, "error": _client_error(e, "Không tìm thấy dữ liệu")}), 404
        except ValueError as e:
            return jsonify({"ok": False, "error": _client_error(e)}), 400

    @app.post("/api/loans/borrow-photo")
    def api_loan_borrow_photo():
        """
        Chụp hoặc tải ảnh bìa sách lúc cho mượn để làm mốc đối chứng hư hại (CV) khi trả sách.
        Hỗ trợ: multipart upload ('image'), JSON {'source': 'latest_scan'}, hoặc JSON {'source': 'camera'}.
        """
        os.makedirs(scans_root, exist_ok=True)
        ts_id = int(time.time() * 1000)
        if "image" in request.files and request.files["image"].filename:
            f = request.files["image"]
            ext = os.path.splitext(f.filename or "")[1].lower()
            if ext not in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
                return jsonify({"ok": False, "error": "Định dạng ảnh không hợp lệ (chỉ hỗ trợ JPG, PNG, WEBP, BMP)"}), 400
            import cv2
            import numpy as np
            raw = f.read()
            decoded = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR) if raw else None
            if decoded is None or getattr(decoded, "size", 0) == 0:
                return jsonify({"ok": False, "error": "Tệp tải lên không phải ảnh hợp lệ"}), 400
            ok_enc, jbuf = cv2.imencode(".jpg", decoded, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            if not ok_enc:
                return jsonify({"ok": False, "error": "Không mã hóa được ảnh tải lên"}), 500
            fname = f"borrow_upload_{ts_id}.jpg"
            out_abs = os.path.join(scans_root, fname)
            with open(out_abs, "wb") as out_fh:
                out_fh.write(jbuf.tobytes())
            rel = f"scans/{fname}"
            return jsonify({"ok": True, "image_path": rel, "image_url": _scan_url(rel)})

        body = request.get_json(silent=True) or {}
        source = str(body.get("source") or "camera").strip().lower()
        if source == "latest_scan":
            latest = target_db.list_scans(page=1, per_page=5)["items"]
            for s in latest:
                rel = s.get("image_path") or ""
                if rel and target_db._resolve_scan_image_abs(rel):
                    return jsonify({"ok": True, "image_path": rel, "image_url": _scan_url(rel), "scan_id": s.get("id")})
            return jsonify({"ok": False, "error": "Chưa có ảnh quét gần nhất trên băng tải"}), 404

        raw_cfg = _read_json(os.path.join(target_db.base_dir, "config.json"), {})
        cam_src = cam_utils.parse_camera_source(raw_cfg.get("cam_idx"), default=0)
        cap = None
        try:
            import cv2
            if isinstance(cam_src, int) and os.name == "nt":
                cap = cv2.VideoCapture(cam_src, cv2.CAP_DSHOW)
            else:
                cap = cv2.VideoCapture(cam_src)
            if not cap.isOpened():
                return jsonify({
                    "ok": False,
                    "camera_busy": True,
                    "error": f"Camera băng tải ({cam_src}) đang được ứng dụng Băng tải sử dụng. Hãy quét sách trên băng tải rồi bấm 'Lấy ảnh quét mới nhất' hoặc tải ảnh bìa lên!",
                }), 409
            frame = None
            for _ in range(5):
                ok_f, fr = cap.read()
                if ok_f and fr is not None and fr.size > 0:
                    frame = fr
            if frame is None:
                return jsonify({
                    "ok": False,
                    "camera_busy": True,
                    "error": "Không lấy được khung hình từ camera băng tải (camera đang bận).",
                }), 409
            fname = f"borrow_cam_{ts_id}.jpg"
            out_abs = os.path.join(scans_root, fname)
            bcc._imwrite_unicode(out_abs, frame)
            rel = f"scans/{fname}"
            return jsonify({"ok": True, "image_path": rel, "image_url": _scan_url(rel)})
        except Exception as e:
            return jsonify({"ok": False, "error": _client_error(e, "Lỗi chụp ảnh lúc mượn")}), 500
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass

    @app.post("/api/loans/<int:loan_id>/compare-return")
    def api_compare_return_loan(loan_id: int):
        """
        So sánh ảnh bìa sách Lúc Mượn vs Lúc Trả (từ lượt quét băng tải mới nhất hoặc ảnh tải lên),
        có chống nhiễu đọng sương camera (CLAHE dehaze) và khoanh khung đỏ vùng hư hại.
        """
        loan = target_db.get_loan(loan_id)
        if not loan:
            return jsonify({"ok": False, "error": "Không tìm thấy phiếu mượn"}), 404
        if str(loan.get("status") or "").upper() == "RETURNED":
            return jsonify({"ok": False, "error": "Phiếu mượn đã trả xong, không thể đối chứng lại"}), 409

        before_rel = loan.get("borrow_image") or loan.get("book_cover_image") or ""
        before_abs = target_db._resolve_scan_image_abs(before_rel)
        if not before_abs:
            return jsonify({"ok": False, "error": "Phiếu mượn chưa có ảnh bìa gốc lúc mượn để so sánh"}), 400

        os.makedirs(scans_root, exist_ok=True)
        after_abs = ""
        after_rel = ""

        if "image" in request.files and request.files["image"].filename:
            f = request.files["image"]
            ext = os.path.splitext(f.filename or "")[1].lower()
            if ext not in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
                return jsonify({"ok": False, "error": "Định dạng ảnh không hợp lệ (chỉ hỗ trợ JPG, PNG, WEBP, BMP)"}), 400
            import cv2
            import numpy as np
            raw = f.read()
            decoded = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR) if raw else None
            if decoded is None or getattr(decoded, "size", 0) == 0:
                return jsonify({"ok": False, "error": "Tệp tải lên không phải ảnh hợp lệ"}), 400
            if (decoded.shape[0] * decoded.shape[1]) > 20_000_000:
                return jsonify({"ok": False, "error": "Ảnh quá lớn (tối đa 20 MP)"}), 413
            ok_enc, jbuf = cv2.imencode(".jpg", decoded, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            if not ok_enc:
                return jsonify({"ok": False, "error": "Không mã hóa được ảnh tải lên"}), 500
            fname = f"return_loan_{loan_id}_{int(time.time() * 1000)}.jpg"
            after_abs = os.path.join(scans_root, fname)
            with open(after_abs, "wb") as out_fh:
                out_fh.write(jbuf.tobytes())
            after_rel = f"scans/{fname}"
        else:
            body = request.get_json(silent=True) or {}
            scan_id = _safe_int(body.get("scan_id"), 0)
            if scan_id > 0:
                sc = target_db.get_scan_detail(scan_id)
                if sc:
                    after_rel = sc.get("image_path") or ""
                    after_abs = target_db._resolve_scan_image_abs(after_rel)
                if not after_abs:
                    return jsonify({"ok": False, "error": f"Không tìm thấy ảnh hợp lệ cho lượt quét #{scan_id}"}), 404
            else:
                latest = target_db.list_scans(page=1, per_page=5)["items"]
                for s in latest:
                    cand = target_db._resolve_scan_image_abs(s.get("image_path") or "")
                    if cand:
                        after_rel = s.get("image_path") or ""
                        after_abs = cand
                        break

        if not after_abs:
            return jsonify({"ok": False, "error": "Chưa có ảnh lúc trả (hãy quét sách trên băng tải hoặc chọn tệp ảnh trả)"}), 400

        cmp_name = f"compare_loan_{loan_id}_{int(time.time() * 1000)}.jpg"
        cmp_abs = os.path.join(scans_root, cmp_name)
        cmp_rel = f"scans/{cmp_name}"

        res = bcc.compare_book_condition(before_abs, after_abs, out_compare_path=cmp_abs)
        if not res.get("ok"):
            return jsonify({"ok": False, "error": res.get("error", "Lỗi so sánh ảnh")}), 500

        target_db.save_loan_comparison(
            loan_id=loan_id,
            return_image=after_rel,
            compare_image=cmp_rel if res.get("compare_saved") else "",
            damage_score=res["damage_score"],
            regions=res["regions"],
            fog_warning=res["fog_warning"],
        )
        res["compare_image_url"] = _scan_url(cmp_rel)
        res["borrow_image_url"] = _scan_url(before_rel)
        res["return_image_url"] = _scan_url(after_rel)
        return jsonify({"ok": True, "comparison": res})

    @app.post("/api/loans/<int:loan_id>/capture-conveyor-camera")
    def api_capture_conveyor_camera(loan_id: int):
        """
        Chụp ảnh trực tiếp từ camera băng tải (cam_idx trong config.json) và so sánh ngay với ảnh lúc mượn.
        Nếu app desktop đang chiếm camera -> trả về camera_busy=True để Web tự chuyển sang chế độ Chờ băng tải tự động.
        """
        loan = target_db.get_loan(loan_id)
        if not loan:
            return jsonify({"ok": False, "error": "Không tìm thấy phiếu mượn"}), 404
        if str(loan.get("status") or "").upper() == "RETURNED":
            return jsonify({"ok": False, "error": "Phiếu mượn đã trả xong, không thể đối chứng lại"}), 409
        before_rel = loan.get("borrow_image") or loan.get("book_cover_image") or ""
        before_abs = target_db._resolve_scan_image_abs(before_rel)
        if not before_abs:
            return jsonify({"ok": False, "error": "Phiếu mượn chưa có ảnh bìa gốc lúc mượn để so sánh"}), 400

        raw_cfg = _read_json(os.path.join(target_db.base_dir, "config.json"), {})
        cam_src = cam_utils.parse_camera_source(raw_cfg.get("cam_idx"), default=0)

        cap = None
        try:
            import cv2
            if isinstance(cam_src, int) and os.name == "nt":
                cap = cv2.VideoCapture(cam_src, cv2.CAP_DSHOW)
            else:
                cap = cv2.VideoCapture(cam_src)
            if not cap.isOpened():
                return jsonify({
                    "ok": False,
                    "camera_busy": True,
                    "error": f"Camera băng tải ({cam_src}) đang được ứng dụng Băng tải sử dụng. Hãy đặt sách lên băng tải — chế độ Chờ Băng Tải Tự Động sẽ tự nhận ảnh và so sánh ngay!",
                }), 409
            frame = None
            for _ in range(5):
                ok_f, fr = cap.read()
                if ok_f and fr is not None and fr.size > 0:
                    frame = fr
            if frame is None:
                return jsonify({
                    "ok": False,
                    "camera_busy": True,
                    "error": "Không lấy được khung hình từ camera băng tải (camera đang bận). Hãy đặt sách chạy qua băng tải để tự động so sánh!",
                }), 409

            os.makedirs(scans_root, exist_ok=True)
            ts_id = int(time.time() * 1000)
            after_name = f"return_cam_loan_{loan_id}_{ts_id}.jpg"
            after_abs = os.path.join(scans_root, after_name)
            after_rel = f"scans/{after_name}"
            bcc._imwrite_unicode(after_abs, frame)

            cmp_name = f"compare_loan_{loan_id}_{ts_id}.jpg"
            cmp_abs = os.path.join(scans_root, cmp_name)
            cmp_rel = f"scans/{cmp_name}"

            res = bcc.compare_book_condition(before_abs, after_abs, out_compare_path=cmp_abs)
            if not res.get("ok"):
                return jsonify({"ok": False, "error": res.get("error", "Lỗi so sánh ảnh")}), 500

            target_db.save_loan_comparison(
                loan_id=loan_id,
                return_image=after_rel,
                compare_image=cmp_rel if res.get("compare_saved") else "",
                damage_score=res["damage_score"],
                regions=res["regions"],
                fog_warning=res["fog_warning"],
            )
            res["compare_image_url"] = _scan_url(cmp_rel)
            res["borrow_image_url"] = _scan_url(before_rel)
            res["return_image_url"] = _scan_url(after_rel)
            return jsonify({"ok": True, "comparison": res})
        except Exception as e:
            return jsonify({"ok": False, "error": _client_error(e, "Lỗi chụp từ camera băng tải")}), 500
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass

    @app.post("/api/loans/<int:loan_id>/return")
    def api_return_loan(loan_id: int):
        body = request.get_json(silent=True) or {}
        try:
            loan = target_db.return_loan(
                loan_id,
                condition_after=body.get("condition_after", "Tốt"),
                notes=body.get("notes", ""),
            )
            if not loan:
                return jsonify({"ok": False, "error": "Không tìm thấy phiếu mượn"}), 404
            return jsonify({"ok": True, "item": loan})
        except ValueError as e:
            return jsonify({"ok": False, "error": _client_error(e)}), 400

    # ---------------- DB ADMIN, SYNC, BACKUP & AUDIT ----------------
    @app.get("/api/db/schema")
    def api_db_schema():
        return jsonify(target_db.get_schema_info())

    @app.post("/api/db/sync")
    def api_db_sync():
        imported = target_db.sync_legacy_files()
        catalog_res = target_db.import_scans_to_books()
        target_db.log_event(
            "INFO", "DB", "DB_SYNC_LEGACY",
            f"Đồng bộ & Biên mục vào kho: scans=+{imported['scans']}, đầu sách mới=+{catalog_res['created_titles']}, gộp=+{catalog_res['merged_copies']}",
            {"imported": imported, "catalog": catalog_res},
        )
        return jsonify({
            "ok": True,
            "imported": imported,
            "catalog_imported": catalog_res,
            "health": target_db.health_check(),
        })

    @app.post("/api/firebase/sync")
    def api_firebase_sync():
        body = request.get_json(silent=True) or {}
        deploy_web = bool(body.get("deploy_web", True))
        res = fbsync.sync_all_to_firebase(target_db, deploy_web=deploy_web)
        return jsonify(res), (200 if res.get("ok") else 500)

    @app.post("/api/db/backup")
    def api_db_backup():
        info = target_db.backup_database(backups_root)
        return jsonify({
            "ok": True,
            "filename": info["filename"],
            "size_bytes": info["size_bytes"],
            "created_at": info["created_at"],
            "download_url": f"/api/db/backup/{urllib.parse.quote(info['filename'])}",
        }), 201

    @app.get("/api/db/backup/<path:filename>")
    def api_download_backup(filename: str):
        safe_name = os.path.basename(filename)
        if not safe_name.endswith(".db") or safe_name != filename:
            return jsonify({"ok": False, "error": "Tên tệp không hợp lệ"}), 400
        full_p = os.path.realpath(os.path.join(backups_root, safe_name))
        if not full_p.startswith(os.path.realpath(backups_root) + os.sep) or not os.path.isfile(full_p):
            return jsonify({"ok": False, "error": "Không tìm thấy bản sao lưu"}), 404
        return send_from_directory(backups_root, safe_name, as_attachment=True)

    @app.get("/api/events")
    def api_events():
        return jsonify({
            "items": target_db.list_events(
                category=request.args.get("category", ""),
                limit=max(1, min(1000, (_safe_int(request.args.get("limit"), 120) if _safe_int(request.args.get("limit"), 120) > 0 else 120))),
            )
        })

    # ---------------- EXPORTS (EXCEL UTF-8-BOM CSV) ----------------
    from booksort.web.export_bp import create_export_blueprint
    app.register_blueprint(create_export_blueprint(target_db))

    @app.get("/api/export/allocations.csv")
    def export_allocations_csv():
        import csv as _csv
        import io as _io
        raw_cfg = _load_runtime_cfg(target_db.base_dir)
        cr6 = _normalize_class_quota_rules(raw_cfg.get("class_rules"))
        buf = _io.StringIO()
        buf.write("\ufeff")
        w = _csv.writer(buf)
        w.writerow([
            "Lop", "Khoi",
            "Ngan_1_Mon", "Ngan_1_Can", "Ngan_1_Da_Chia",
            "Ngan_2_Mon", "Ngan_2_Can", "Ngan_2_Da_Chia",
            "Ngan_3_Mon", "Ngan_3_Can", "Ngan_3_Da_Chia",
        ])
        for cname, cc in cr6.get("classes", {}).items():
            dm = (cr6.get("done") or {}).get(cname, {})
            s1, s2, s3 = cc.get("bin1_subject", ""), cc.get("bin2_subject", ""), cc.get("bin3_subject", "")
            w.writerow([ldb.LibraryDB._csv_safe_cell(x) for x in [
                cname, cc.get("grade", ""),
                s1, cc.get("bin1_target", 0), int(dm.get(s1, 0) or 0),
                s2, cc.get("bin2_target", 0), int(dm.get(s2, 0) or 0),
                s3, cc.get("bin3_target", 0), int(dm.get(s3, 0) or 0),
            ]])
        return Response(
            buf.getvalue(),
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="booksort_dinh_muc_theo_lop.csv"'},
        )

    @app.post("/api/slims/parse_invoice")
    def parse_slims_invoice_pdf():
        from booksort.library import slims_exporter as sx
        pdf_bytes = b""
        if "file" in request.files and request.files["file"]:
            pdf_bytes = request.files["file"].read()
        else:
            pdf_bytes = request.get_data() or b""
        if not pdf_bytes:
            return jsonify({"ok": False, "error": "Chưa nhận được dữ liệu PDF hóa đơn"}), 400
        try:
            parsed = sx.parse_invoice_pdf_bytes(pdf_bytes)
            biblio, dkcb = sx.build_slims_from_invoice(items=parsed["items"], header=parsed["header"])
            return jsonify({
                "ok": True,
                "header": parsed["header"],
                "titles_count": len(biblio),
                "copies_count": len(dkcb),
                "biblio": biblio,
                "dkcb": dkcb,
            })
        except Exception as e:
            return jsonify({"ok": False, "error": _client_error(e)}), 400

    # ---------------- SỐ HÓA THƯ VIỆN (4 TRỤ CỘT) ----------------
    from booksort.library import digitization as _ld
    batch_mgr = _ld.InvoiceBatchManager(target_db.base_dir)

    @app.get("/api/digitize/batch")
    def api_digitize_batch():
        return jsonify({"ok": True, **batch_mgr.reconcile_with_db(target_db)})

    @app.post("/api/digitize/batch/settings")
    def api_digitize_batch_settings():
        body = request.get_json(silent=True) or {}
        st = batch_mgr.update_settings(
            so_so_dktq=body.get("so_so_dktq"),
            dkcb_prefix=body.get("dkcb_prefix"),
            next_dkcb_seq=body.get("next_dkcb_seq"),
            operation_mode=body.get("operation_mode"),
            school_name=body.get("school_name"),
        )
        if body.get("next_dkcb_seq") is not None or body.get("dkcb_prefix") is not None:
            try:
                target_db.set_dkcb_sequence(
                    next_seq=st.get("next_dkcb_seq") if body.get("next_dkcb_seq") is not None else None,
                    prefix=st.get("dkcb_prefix") if body.get("dkcb_prefix") is not None else None,
                )
            except Exception as exc:
                _LOG.warning("Không thể đồng bộ cài đặt ĐKCB sang library.db: %s", exc, exc_info=True)
        if body.get("operation_mode") in ("conveyor", "desk_scan"):
            cfg_p = os.path.join(target_db.base_dir, "config.json")
            if os.path.isfile(cfg_p):
                try:
                    from booksort.vision import gemini_vision as _gv_cfg
                    # save_app_config khóa liên tiến trình, ghi atomic và tách secret khỏi config.json
                    _gv_cfg.save_app_config(cfg_p, {"operation_mode": body["operation_mode"]})
                except Exception:
                    _LOG.debug("Bỏ qua lỗi lưu operation_mode (%s:1995)", __name__, exc_info=True)
        return jsonify({"ok": True, "settings": {
            "so_so_dktq": st["so_so_dktq"],
            "dkcb_prefix": st["dkcb_prefix"],
            "next_dkcb_seq": st["next_dkcb_seq"],
            "operation_mode": st["operation_mode"],
            "school_name": st["school_name"],
        }})

    @app.post("/api/digitize/batch/upload_pdf")
    @app.post("/api/digitize/batch/upload_voucher")
    def api_digitize_upload_pdf():
        file_bytes = b""
        filename = "invoice.pdf"
        if "file" in request.files and request.files["file"]:
            fobj = request.files["file"]
            filename = fobj.filename or "invoice.pdf"
            file_bytes = fobj.read()
        else:
            file_bytes = request.get_data() or b""
            filename = request.args.get("filename") or request.headers.get("X-Filename") or "invoice.pdf"
        if not file_bytes:
            return jsonify({"ok": False, "error": "Chưa chọn tệp chứng từ (PDF / Excel / Word)"}), 400
        try:
            so_so = request.form.get("so_so_dktq", "") if request.form else ""
            pref = request.form.get("dkcb_prefix", "") if request.form else ""
            batch_mgr.load_voucher_file(filename, file_bytes, so_so_dktq=so_so, prefix=pref)
            return jsonify({"ok": True, **batch_mgr.reconcile_with_db(target_db)})
        except Exception as e:
            return jsonify({"ok": False, "error": _client_error(e)}), 400

    @app.get("/api/slims/lookup_dktq")
    def api_slims_lookup_dktq():
        so_so = (request.args.get("so_so_dktq") or "").strip()
        title = (request.args.get("title") or "").strip()
        if not so_so:
            return jsonify({"ok": False, "error": "Thiếu số sổ ĐKTQ"}), 400
        res = batch_mgr.lookup_by_dktq(so_so, title=title)
        return jsonify({"ok": True, **res})

    @app.get("/api/slims/lookup_price")
    def api_slims_lookup_price():
        title = (request.args.get("title") or "").strip()
        publisher = (request.args.get("publisher") or "").strip()
        isbn = (request.args.get("isbn") or "").strip()
        if not title:
            return jsonify({"ok": False, "error": "Thiếu tên sách"}), 400
        from booksort.data import book_lookup as _bl
        res = _bl.lookup_official_vn_price(
            title,
            publisher=publisher,
            isbn=isbn,
            timeout=3.5,
            cache=_bl.get_default_cache(),
        )
        return jsonify({"ok": True, **res})

    @app.post("/api/digitize/scan_image")
    def api_digitize_scan_image():
        import cv2 as _cv2
        import numpy as _np
        img_bgr = None
        if "file" in request.files and request.files["file"]:
            raw = request.files["file"].read()
            if raw:
                img_bgr = _cv2.imdecode(_np.frombuffer(raw, dtype=_np.uint8), _cv2.IMREAD_COLOR)
        body = request.get_json(silent=True) or {}
        ocr_text = (request.form.get("ocr_text", "") if request.form else "") or str(body.get("ocr_text") or "")
        save_flag = (
            (request.form.get("save_to_db", "") if request.form else "") in ("1", "true", "yes")
            or bool(body.get("save_to_db"))
        )
        st = batch_mgr.get_state()
        # Nạp cấu hình + cache 1 lần cho cả request, luôn dùng đúng thư mục dữ liệu của target_db
        cfg_path_shared = os.path.join(target_db.base_dir, "config.json")
        cache_path_shared = os.path.join(target_db.base_dir, "book_metadata_cache.json")
        try:
            from booksort.vision import gemini_vision as _gv_shared
            vcfg_shared = _gv_shared.load_app_config(cfg_path_shared)
        except Exception:
            vcfg_shared = {}
        try:
            from booksort.data import book_lookup as _bl_shared
            _cache_shared = _bl_shared.BookMetadataCache(cache_path_shared)
        except Exception:
            _cache_shared = None

        def _lookup_wrap(q_str: str, title: str = "", publisher: str = "", isbn: str = "", img_bgr=None, author: str = "", curriculum: str = ""):
            try:
                from booksort.data import book_lookup as _bl
                cache = _cache_shared if _cache_shared is not None else _bl.BookMetadataCache(cache_path_shared)
                gb_key = str(vcfg_shared.get("google_books_api_key") or "").strip()
                q_clean = str(q_str or "").strip()
                eff_title = str(title or "").strip()
                if not eff_title and q_clean and not re.sub(r"[\s\-Xx]", "", q_clean).isdigit():
                    eff_title = q_clean
                web_res = _bl.lookup_slims_web_match(
                    title=eff_title,
                    img_bgr=img_bgr,
                    publisher=str(publisher or "").strip(),
                    isbn=str(isbn or "").strip(),
                    google_books_api_key=gb_key,
                    timeout=3.5,
                    cache=cache,
                    author=str(author or "").strip(),
                    curriculum=str(curriculum or "").strip(),
                )
                if web_res and web_res.get("found"):
                    return web_res
                off_res = _bl.lookup_offline_catalog(q_clean, cache=cache)
                if off_res and off_res.get("found"):
                    out_fast = dict(off_res)
                    if out_fast.get("authors") and not out_fast.get("author"):
                        out_fast["author"] = ", ".join(str(a) for a in out_fast["authors"] if a)
                    return out_fast
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:2102)", __name__, exc_info=True)
            return None

        use_vision_raw = (request.form.get("use_vision", "") if request.form else "") or str(body.get("use_vision") if "use_vision" in body else "1")
        use_vision = str(use_vision_raw).strip().lower() not in ("0", "false", "no")

        def _vision_wrap(im):
            try:
                from booksort.vision import gemini_vision as _gv
                has_key = bool(str(vcfg_shared.get("openrouter_api_key") or "").strip() or str(vcfg_shared.get("gemini_api_key") or "").strip())
                if not has_key:
                    return None
                return _gv.extract_slims_metadata(im, cfg=vcfg_shared, timeout=15.0, grounded_web=False)
            except Exception:
                return None

        def _local_ocr_wrap(im):
            try:
                from booksort.ocr import core as core
                if hasattr(core, "rapidocr_fallback_read"):
                    return core.rapidocr_fallback_read(im, mode_key="mode7")
            except Exception:
                _LOG.debug("Bỏ qua lỗi _local_ocr_wrap", exc_info=True)
            return None

        def _web_enrich_wrap(im, init_fields):
            try:
                from booksort.vision import gemini_vision as _gv
                has_key = bool(str(vcfg_shared.get("openrouter_api_key") or "").strip() or str(vcfg_shared.get("gemini_api_key") or "").strip())
                if not has_key:
                    return None
                return _gv.enrich_slims_with_web_search(im, initial_fields=init_fields, cfg=vcfg_shared, timeout=5.5)
            except Exception:
                return None

        info = _ld.digitize_book_image(
            img_bgr=img_bgr,
            ocr_text=ocr_text,
            lookup_fn=_lookup_wrap,
            invoice_items=st.get("items"),
            invoice_header=st.get("header"),
            vision_fn=_vision_wrap if (img_bgr is not None and use_vision) else None,
            so_so_dktq=str((st.get("settings") or {}).get("so_so_dktq") or st.get("so_so_dktq") or ""),
            dkcb_prefix=str(st.get("dkcb_prefix") or "GK"),
            next_dkcb_seq=int(st.get("next_dkcb_seq") or 1),
            copy_count=max(1, _safe_int(request.form.get("copy_count") if request.form else body.get("copy_count"), 1)),
            web_enrich_fn=_web_enrich_wrap if (img_bgr is not None and use_vision) else None,
            use_cover_cache=True,
            local_ocr_fn=_local_ocr_wrap if (img_bgr is not None and not ocr_text) else None,
        )
        def _save_slims_book(book_payload: dict, slims_rec: dict, copy_cnt: int, has_explicit_copy: bool = False, save_uid_val: str = "", default_prefix: str = "") -> dict:
            slims_in = dict(slims_rec) if isinstance(slims_rec, dict) else {}
            for preview_k in ("Mã ĐKCB", "Mã ĐKCB bổ sung", "Mã Đoạn"):
                slims_in.pop(preview_k, None)
            return target_db.upsert_slims_book(
                book_payload,
                slims_record=slims_in,
                copy_count=copy_cnt,
                copy_mode="set" if has_explicit_copy else "preserve_or_grow",
                save_uid=save_uid_val,
                source=str(book_payload.get("source") or "digitize_scan"),
                default_prefix=default_prefix,
            )

        saved_book = None
        if save_flag and info.get("title"):
            save_uid_scan = str(
                body.get("save_uid")
                or (request.form.get("save_uid") if request.form else "")
                or info.get("save_uid")
                or ""
            ).strip()
            has_explicit_copy = ("copy_count" in body) or bool(request.form and "copy_count" in request.form)
            cnt_scan = max(1, int((info.get("slims_record") or {}).get("Số bản") or 1))
            book_in = {
                "isbn": info.get("isbn") or None,
                "title": info["title"],
                "author": info.get("author", ""),
                "publisher": info.get("publisher", ""),
                "publish_year": int(info["publish_year"]) if str(info.get("publish_year", "")).isdigit() else None,
                "price_vnd": int(info["price_vnd"]) if str(info.get("price_vnd", "")).isdigit() else None,
                "page_count": int(info["page_count"]) if str(info.get("page_count", "")).isdigit() else None,
                "source": "digitize_scan",
            }
            try:
                upsert_res = _save_slims_book(
                    book_in,
                    info.get("slims_record") or {},
                    cnt_scan,
                    has_explicit_copy=has_explicit_copy,
                    save_uid_val=save_uid_scan,
                    default_prefix=str(st.get("dkcb_prefix") or "GK"),
                )
                saved_book = upsert_res["book"]
                info["slims_record"] = upsert_res["slims_record"]
                if upsert_res["slims_record"].get("Mã ĐKCB"):
                    info["dkcb_scanned"] = upsert_res["slims_record"]["Mã ĐKCB"]
            except ValueError as e:
                return jsonify({"ok": False, "error": _client_error(e)}), 400
        return jsonify({"ok": True, "digitized": info, "saved_book": saved_book})

    @app.post("/api/slims/save_record")
    def api_slims_save_record():
        body = request.get_json(silent=True) or {}
        key = str(body.get("save_uid") or "").strip()
        return _save_slims_form(body, key)

    def _save_slims_form(body, save_uid):
        from booksort.library import slims_exporter as _sx
        rec = body.get("slims_record") if isinstance(body.get("slims_record"), dict) else body
        title = str(rec.get("Nhan đề (Tên sách)") or rec.get("title") or "").strip()
        if not title:
            return jsonify({"ok": False, "error": "Thiếu Nhan đề (Tên sách)"}), 400

        raw_copies = rec.get("Số bản") if "Số bản" in rec else body.get("copy_count")
        has_explicit_copies = raw_copies not in (None, "")
        if has_explicit_copies:
            try:
                copy_cnt = max(1, int(raw_copies))
            except (TypeError, ValueError):
                copy_cnt = 1
            copy_mode = "set"
        else:
            copy_cnt = None
            copy_mode = "preserve_or_grow"

        final_rec = dict(rec)
        raw_price = re.sub(r"[^0-9]", "", str(final_rec.get("Giá Bìa") or ""))
        raw_year = re.sub(r"[^0-9]", "", str(final_rec.get("Năm XB") or ""))
        raw_pages = re.sub(r"[^0-9]", "", str(final_rec.get("Số trang") or ""))
        author_val = str(final_rec.get("Tác giả chính") or final_rec.get("Đồng tác giả") or "").strip()
        publisher_val = str(final_rec.get("Nhà XB") or "").strip()
        pub_year_val = int(raw_year) if raw_year.isdigit() else None
        isbn_val = _norm_isbn(body.get("isbn"))
        if not str(final_rec.get("Mã hóa tên sách") or "").strip():
            final_rec["Mã hóa tên sách"] = _sx.make_title_cutter(title)

        book_payload = {
            "isbn": isbn_val,
            "title": title,
            "author": author_val,
            "publisher": publisher_val,
            "publish_year": pub_year_val,
            "price_vnd": int(raw_price) if raw_price.isdigit() else None,
            "page_count": int(raw_pages) if raw_pages.isdigit() else None,
            "source": "slims_form",
        }
        try:
            res = target_db.upsert_slims_book(
                book_payload,
                slims_record=final_rec,
                copy_count=copy_cnt,
                copy_mode=copy_mode,
                save_uid=save_uid,
                source="slims_form",
            )
        except ValueError as e:
            return jsonify({"ok": False, "error": _client_error(e)}), 400
        out = {
            "ok": True,
            "allocated": res["allocated"],
            "slims_record": res["slims_record"],
            "saved_book": res["book"],
        }
        if res.get("replayed"):
            out["replayed"] = True
        return jsonify(out)

    @app.get("/api/slims/standard_13_bins")
    def api_slims_standard_13_bins():
        from booksort.library import slims_exporter as _sx
        counts = {b["code"]: 0 for b in _sx.STANDARD_13_BINS}
        try:
            with target_db.transaction() as conn:
                rows = conn.execute("SELECT title, subject, category FROM books LIMIT 5000").fetchall()
            for bk in rows:
                b13 = _sx.classify_standard_13_bins(
                    bk["title"] or "",
                    subject=bk["subject"] or "",
                    category=bk["category"] or "",
                )
                c = b13.get("code", "N01")
                counts[c] = counts.get(c, 0) + 1
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:2279)", __name__, exc_info=True)
        bins_out = [{**b, "count": counts.get(b["code"], 0)} for b in _sx.STANDARD_13_BINS]
        return jsonify({"ok": True, "bins": bins_out, "counts": counts})

    @app.get("/api/slims/standard_19_rows")
    def api_slims_standard_19_rows():
        from booksort.library import slims_exporter as _sx
        from booksort.library import standards as _lstd
        src = str(request.args.get("source") or "invoice").strip().lower()
        year_filter = str(request.args.get("year") or "").strip()
        if src == "db":
            biblio_rows, _ = _sx.build_slims_from_db(target_db)
        else:
            st = batch_mgr.get_state()
            so_so = str((st.get("settings") or {}).get("so_so_dktq") or st.get("so_so_dktq") or "01/NH26-27")
            hdr_eff = {**(st.get("header") or {}), "so_so_dktq": so_so}
            biblio_rows, _ = _sx.build_slims_from_invoice(
                items=st.get("items"),
                header=hdr_eff,
            )
        if year_filter:
            filtered = []
            for r in biblio_rows:
                imp_y, sch_y = _lstd.infer_school_year(
                    str(r.get("Ngày Chứng từ") or ""),
                    str(r.get("Số sổ ĐKTQ") or ""),
                    str(r.get("Năm XB") or ""),
                )
                if year_filter in (imp_y, sch_y):
                    filtered.append(r)
            biblio_rows = filtered
        rep = _lstd.build_yearly_19_row_report(biblio_rows)
        return jsonify({"ok": True, "source": src, "report": rep, "rows_19": _lstd.STANDARD_19_ROWS})

    @app.get("/api/export/marc21.mrk")
    def api_export_marc21_mrk():
        from booksort.library import slims_exporter as _sx
        from booksort.library import standards as _lstd
        src = str(request.args.get("source") or "invoice").strip().lower()
        if src == "db":
            biblio_rows, _ = _sx.build_slims_from_db(target_db)
        else:
            st = batch_mgr.get_state()
            so_so = str((st.get("settings") or {}).get("so_so_dktq") or st.get("so_so_dktq") or "01/NH26-27")
            hdr_eff = {**(st.get("header") or {}), "so_so_dktq": so_so}
            biblio_rows, _ = _sx.build_slims_from_invoice(
                items=st.get("items"),
                header=hdr_eff,
            )
        return Response(
            _lstd.export_marc21_bytes(biblio_rows),
            mimetype="text/plain; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="booksort_marc21.mrk"'},
        )

    @app.get("/api/export/slims_report_19_rows.xlsx")
    def api_export_slims_report_19_rows_xlsx():
        from booksort.library import slims_exporter as _sx
        src = str(request.args.get("source") or "invoice").strip().lower()
        if src == "db":
            biblio_rows, dkcb_rows = _sx.build_slims_from_db(target_db)
        else:
            st = batch_mgr.get_state()
            so_so = str((st.get("settings") or {}).get("so_so_dktq") or st.get("so_so_dktq") or "01/NH26-27")
            hdr_eff = {**(st.get("header") or {}), "so_so_dktq": so_so}
            biblio_rows, dkcb_rows = _sx.build_slims_from_invoice(
                items=st.get("items"),
                header=hdr_eff,
            )
        return Response(
            _sx.export_slims_xlsx_bytes(biblio_rows, dkcb_rows, include_19_row_sheet=True),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="SLiMS_BaoCao_19Day_TheoNam.xlsx"'},
        )

    @app.get("/api/export/spine_labels.pdf")
    def api_export_spine_labels_pdf():
        from booksort.library import slims_exporter as _sx
        src = str(request.args.get("source") or "invoice").strip().lower()
        limit = _safe_int(request.args.get("limit"), 80)
        if limit <= 0:
            limit = 1200
        st = batch_mgr.get_state()
        if src == "db":
            _, dkcb_rows = _sx.build_slims_from_db(
                target_db,
                invoice_items=st.get("items"),
                invoice_header=st.get("header"),
                start_dkcb=int(st.get("next_dkcb_seq") or 1),
            )
        else:
            _, dkcb_rows = _sx.build_slims_from_invoice(
                items=st.get("items"),
                header=st.get("header"),
                start_dkcb=int(st.get("next_dkcb_seq") or 1),
            )
        pdf_bytes = _ld.generate_spine_labels_pdf(
            dkcb_rows,
            school_name=st.get("school_name", "THPT NGUYEN THUONG HIEN"),
            max_labels=limit,
        )
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="booksort_nhan_gay_{src}.pdf"'},
        )

    @app.teardown_appcontext
    def _release_request_db_connection(_exc):
        try:
            target_db.release_thread_connection()
        except Exception:
            _LOG.debug("Bỏ qua lỗi giải phóng kết nối DB theo request", exc_info=True)

    @app.post("/api/loans/quick_scan")
    def api_loans_quick_scan():
        body = request.get_json(silent=True) or {}
        action = str(body.get("action") or "borrow").strip().lower()
        code_or_q = str(body.get("dkcb_or_isbn") or body.get("isbn") or body.get("title") or "").strip()
        book_id = _safe_int(body.get("book_id"), None)

        if not book_id and code_or_q:
            with target_db.transaction() as conn:
                row_dk = conn.execute(
                    "SELECT b.id FROM dkcb_registry r JOIN books b ON b.id = r.book_id "
                    "WHERE UPPER(r.dkcb) = ? AND COALESCE(b.source, '') != 'seed_cover' LIMIT 1",
                    (code_or_q.upper(),),
                ).fetchone()
                if row_dk:
                    book_id = int(row_dk["id"])
                if not book_id and re.fullmatch(r"[0-9Xx\s\-\.]{10,20}", code_or_q):
                    isbn_match = target_db.find_book_by_isbn(code_or_q, conn=conn)
                    if isbn_match:
                        book_id = int(isbn_match["id"])
                if not book_id:
                    row = conn.execute(
                        "SELECT id FROM books WHERE COALESCE(source, '') != 'seed_cover' "
                        "AND LOWER(title) LIKE ? ORDER BY id DESC LIMIT 1",
                        (f"%{code_or_q.lower()}%",),
                    ).fetchone()
                    if row:
                        book_id = int(row["id"])
                if not book_id and parse_dkcb_code(code_or_q) is not None:
                    # Khớp Số ĐKCB (vd GK00001) từ danh sách hóa đơn đang kích hoạt nếu chưa lưu registry
                    from booksort.library import slims_exporter as _sx
                    st = batch_mgr.get_state()
                    _, dkcb_rows = _sx.build_slims_from_invoice(
                        st.get("items"), st.get("header"), start_dkcb=int(st.get("next_dkcb_seq") or 1)
                    )
                    hit_dkcb = next((d for d in dkcb_rows if d["Số ĐKCB"].upper() == code_or_q.upper()), None)
                    if hit_dkcb:
                        b2 = conn.execute(
                            "SELECT id FROM books WHERE COALESCE(source, '') != 'seed_cover' AND LOWER(title) = ? LIMIT 1",
                            (hit_dkcb["Tên Sách"].lower(),),
                        ).fetchone()
                        if b2:
                            book_id = int(b2["id"])

        if not book_id:
            return jsonify({"ok": False, "error": f"Không tìm thấy đầu sách khớp '{code_or_q}'"}), 404

        if action == "return":
            with target_db.transaction() as conn:
                open_loans = [dict(r) for r in conn.execute(
                    "SELECT id, borrower_name, borrower_code, status FROM loans "
                    "WHERE book_id = ? AND status IN ('BORROWED', 'OVERDUE') ORDER BY id ASC",
                    (book_id,),
                ).fetchall()]
            if not open_loans:
                return jsonify({"ok": False, "error": "Không có phiếu đang mượn cho đầu sách này"}), 404
            chosen = None
            req_loan_id = _safe_int(body.get("loan_id"), None)
            req_code = str(body.get("borrower_code") or "").strip()
            req_name = str(body.get("borrower_name") or "").strip().lower()
            if req_loan_id:
                chosen = next((x for x in open_loans if int(x["id"]) == int(req_loan_id)), None)
            elif req_code:
                chosen = next((x for x in open_loans if str(x.get("borrower_code") or "").strip() == req_code), None)
            elif req_name:
                chosen = next((x for x in open_loans if str(x.get("borrower_name") or "").strip().lower() == req_name), None)
            if chosen is None and len(open_loans) == 1:
                chosen = open_loans[0]
            if chosen is None:
                return jsonify({
                    "ok": False,
                    "error": "Có nhiều phiếu đang mở cho đầu sách này; cần chọn loan_id hoặc borrower_code/borrower_name",
                    "open_loans": open_loans,
                }), 409
            ret = target_db.return_loan(int(chosen["id"]), condition_after=str(body.get("condition") or "Tốt"))
            return jsonify({"ok": True, "action": "return", "loan": ret})

        try:
            loan = target_db.create_loan({
                "book_id": book_id,
                "borrower_name": str(body.get("borrower_name") or "").strip(),
                "borrower_class": str(body.get("borrower_class") or "").strip(),
                "borrower_code": str(body.get("borrower_code") or "").strip(),
                "condition_before": str(body.get("condition") or "Tốt").strip(),
            })
            return jsonify({"ok": True, "action": "borrow", "loan": loan}), 201
        except (ValueError, LookupError) as e:
            return jsonify({"ok": False, "error": _client_error(e)}), 400

    # ---------------- SAFE SCAN THUMBNAIL SERVING ----------------
    @app.get("/scans/<path:filename>")
    def serve_scan_image(filename: str):
        safe_name = os.path.basename(filename)
        if safe_name != filename:
            return Response("Not Found", status=404)
        req_pin = _required_admin_pin()
        is_public_cover = False
        if req_pin:
            authed, auth_st = _scan_auth_result(req_pin)
            if not authed:
                if auth_st == 429:
                    return Response("Too Many Requests", status=429, mimetype="text/plain")
                # Không có header PIN sai: ảnh công khai (bìa/catalog/Judge) vẫn xem được;
                # ảnh nội bộ khác thì trả 401 trước khi kiểm tra tồn tại để tránh dò tên file.
                sent_pin_header = bool(str(request.headers.get("X-Admin-Pin") or "").strip())
                if sent_pin_header or safe_name not in _public_cover_names():
                    return Response("Unauthorized", status=401, mimetype="text/plain")
                is_public_cover = True
        else:
            if not _remote_is_local():
                return Response("Forbidden", status=403, mimetype="text/plain")
            is_public_cover = True
        full_p = os.path.realpath(os.path.join(scans_root, safe_name))
        if not full_p.startswith(os.path.realpath(scans_root) + os.sep) or not os.path.isfile(full_p):
            return Response("Not Found", status=404)
        resp = send_from_directory(scans_root, safe_name)
        resp.headers["Cache-Control"] = "public, max-age=3600" if is_public_cover else "private, no-store"
        return resp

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
                    except Exception:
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
