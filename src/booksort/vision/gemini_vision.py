# -*- coding: utf-8 -*-
"""
gemini_vision.py - Tích hợp Google Gemini Vision API (Cloud) cho BookSort AI.

Chức năng:
  - Trích xuất vùng ảnh sách (ROI) từ camera và mã hóa JPEG/Base64.
  - Tạo prompt phân loại theo chế độ đang hoạt động (mode1..mode4) & custom_rules.
  - Gửi ảnh trực tiếp lên Google Gemini Vision REST API với timeout & xử lý lỗi an toàn.
  - Ánh xạ kết quả JSON về lệnh băng tải chuẩn: '1R', '2R', 'PASS'.
  - Nạp và lưu cấu hình (bao gồm gemini_api_key, gemini_model, gemini_timeout) vào config.json.
"""

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import copy
import json
import math
import os
import re
import threading
import time
import unicodedata

import cv2
import requests
from requests.adapters import HTTPAdapter

from booksort.ocr import core as core
from booksort.core import debug_logger as dbglog
import logging

_LOG = logging.getLogger(__name__)

_GEMINI_SESSION = requests.Session()
_GEMINI_ADAPTER = HTTPAdapter(pool_connections=4, pool_maxsize=8)
_GEMINI_SESSION.mount("https://", _GEMINI_ADAPTER)
_GEMINI_SESSION.mount("http://", _GEMINI_ADAPTER)

DEFAULT_GEMINI_MODEL = "gemini-flash-lite-latest"
DEPRECATED_GEMINI_MODELS = {
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
}
GEMINI_MODELS = [
    "gemini-flash-lite-latest",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
    "gemini-4-neon",
    "gemini-4-carbon",
    "gemini-4-argon",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite-preview",
]
MODEL_FALLBACK_POOL = (
    "gemini-flash-lite-latest",
    "gemini-3.1-flash-lite",
    "gemini-3.6-flash",
    "gemini-3-flash-preview",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
)
OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_DECISIONS_URL = "https://openrouter.ai/api/v1/decisions"
OPENROUTER_MODELS_LIST_URL = "https://openrouter.ai/api/v1/models"
DEFAULT_OPENROUTER_MODEL = "google/gemini-2.5-flash-lite"
DEFAULT_MODE3_OPENROUTER_MODEL = "google/gemma-4-26b-a4b-it"
DEFAULT_SLIMS_OPENROUTER_MODEL = "google/gemini-3.1-flash-lite"
DECISION_MIN_CONFIDENCE = 0.55
SECRETS_FILENAME = "secrets.local.json"
SECRET_CONFIG_KEYS = (
    "gemini_api_key",
    "openrouter_api_key",
    "google_books_api_key",
    "serper_api_key",
    "drive_webhook_token",
    "admin_pin",
)
_SECRET_ENV_MAP = {
    "gemini_api_key": "GEMINI_API_KEY",
    "openrouter_api_key": "OPENROUTER_API_KEY",
    "google_books_api_key": "GOOGLE_BOOKS_API_KEY",
    "serper_api_key": "SERPER_API_KEY",
    "drive_webhook_token": "BOOKSORT_DRIVE_TOKEN",
    "admin_pin": "BOOKSORT_ADMIN_PIN",
}


def secrets_file_for_config(config_path: str = None) -> str:
    """Đường dẫn tệp secrets.local.json nằm cùng thư mục với config.json."""
    path = os.path.abspath(config_path or core.CONFIG_FILE)
    return os.path.join(os.path.dirname(path), SECRETS_FILENAME)
DECISION_MODELS = (
    "typesafe/jev-1.14",
    "google/gemini-decision-1",
    "~typesafe/jev-latest",
)
# Model điều phối chính (mặc định) cho Decisions API — Jev 1.14 rẻ hơn Decision-1 ~58%,
# Decision-1 vẫn được giữ làm baseline/fallback theo báo cáo đã nộp.
DEFAULT_DECISION_OPENROUTER_MODEL = "typesafe/jev-1.14"
DECISION_FALLBACK_MODELS = ("google/gemini-decision-1",)


def _is_decision_model(model_name: str) -> bool:
    m = str(model_name or "").strip().lower()
    if not m:
        return False
    return m in DECISION_MODELS or "gemini-decision-1" in m or "jev-1." in m or "jev-latest" in m


def _preferred_decision_model() -> str:
    return str(os.environ.get("BOOKSORT_DECISION_MODEL") or DEFAULT_DECISION_OPENROUTER_MODEL).strip() or DEFAULT_DECISION_OPENROUTER_MODEL


def _resolve_decision_primary(primary: str) -> str:
    """Chọn model Decisions chính: ưu tiên biến môi trường, đè tem Jev 1.14 cho cấu hình cũ.

    Đặt BOOKSORT_DECISION_MODEL để đổi model chính; đặt BOOKSORT_STRICT_DECISION_MODEL=1
    để giữ nguyên model người dùng chọn (không override) phục vụ tái lập báo cáo cũ.
    """
    p = str(primary or "").strip()
    if str(os.environ.get("BOOKSORT_STRICT_DECISION_MODEL") or "").strip() == "1":
        return p or DEFAULT_DECISION_OPENROUTER_MODEL
    env_model = str(os.environ.get("BOOKSORT_DECISION_MODEL") or "").strip()
    if env_model:
        return env_model
    if not p:
        return DEFAULT_DECISION_OPENROUTER_MODEL
    if p.lower() == "google/gemini-decision-1" or p.lower().startswith("google/gemini-decision-1-"):
        return DEFAULT_DECISION_OPENROUTER_MODEL
    return p


def _decision_model_candidates(primary: str) -> list:
    """Thứ tự thử model cho Decisions API: model ưu tiên (Jev 1.14) -> model cấu hình -> Decision-1 fallback."""
    ordered = []
    for m in (
        _resolve_decision_primary(primary),
        str(primary or "").strip(),
        _preferred_decision_model(),
        *DECISION_FALLBACK_MODELS,
    ):
        if m and _is_decision_model(m) and m not in ordered:
            ordered.append(m)
    return ordered or [DEFAULT_DECISION_OPENROUTER_MODEL]


OPENROUTER_MODELS = [
    "typesafe/jev-1.14",
    "google/gemini-decision-1",
    "google/gemini-2.5-flash-lite",
    "google/gemma-4-26b-a4b-it",
    "qwen/qwen4-35b-a3b",
    "qwen/qwen3-vl-8b-instruct",
    "qwen/qwen3.7-flash",
    "bytedance-seed/seed-2.0-mini",
    "qwen/qwen3.8-flash",
    "google/gemini-3.1-flash-lite",
    "google/gemini-2.5-flash",
    "openrouter/free",
]
OPENROUTER_FALLBACK_POOL = (
    "google/gemini-2.5-flash-lite",
    "google/gemma-4-26b-a4b-it",
    "qwen/qwen4-35b-a3b",
    "qwen/qwen3-vl-8b-instruct",
    "qwen/qwen3.7-flash",
    "qwen/qwen3.8-flash",
)
_MODEL_COOLDOWN_LOCK = threading.Lock()
_MODEL_COOLDOWN_UNTIL: dict[tuple[str, str], float] = {}
DEFAULT_GEMINI_TIMEOUT = 10.0
GEMINI_API_URL_TEMPLATE = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GEMINI_MODELS_LIST_URL = "https://generativelanguage.googleapis.com/v1beta/models"
VALID_BINS = ("1R", "2R", "PASS")
REJECT_BIN = "REJECT"
EMPTY_BIN = "EMPTY"
STOP_BIN = "STOP"
_NON_VISION_MODEL_TOKENS = (
    "-tts",
    "-transcribe",
    "-image",
    "computer-use",
    "robotics",
    "nano-banana",
    "embedding",
    "imagen",
    "veo",
    "aqa",
)


def load_app_config(config_path: str = None) -> dict:
    """Nạp config.json, giữ nguyên toàn bộ khóa cục bộ và bổ sung mặc định cho Gemini."""
    path = config_path or core.CONFIG_FILE
    cfg = {
        "port": "COM6",
        "cam_idx": 0,
        "web_lookup": True,
        "active_mode": "mode1",
        "ai_engine": "hybrid",
        "conveyor_speed": 68,
        "roi_mode": "auto",
        "scan_zone": "bottom",
        "scan_zone_frac": 0.52,
        "capture_delay_ms": 180,
        "sensor1_delay_ms": 0,
        "sensor2_delay_ms": 0,
        "servo1_close": 25,
        "servo1_open": 125,
        "servo2_close": 20,
        "servo2_open": 85,
        "custom_rules": dict(core.DEFAULT_CUSTOM_RULES),
        "subject_rules": dict(getattr(core, "DEFAULT_SUBJECT_RULES", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học"})),
        "gemini_api_key": "",
        "gemini_model": DEFAULT_GEMINI_MODEL,
        "gemini_timeout": DEFAULT_GEMINI_TIMEOUT,
        "cloud_provider": "gemini",
        "openrouter_api_key": "",
        "openrouter_model": DEFAULT_OPENROUTER_MODEL,
        "decision_model": DEFAULT_DECISION_OPENROUTER_MODEL,
        "slims_openrouter_model": DEFAULT_SLIMS_OPENROUTER_MODEL,
        "google_books_api_key": "",
        "serper_api_key": "",
        "web_search_backend": "auto",
        "drive_sync_enabled": False,
        "drive_webhook_url": "",
        "drive_webhook_token": "",
        "drive_idle_delay_sec": 10.0,
        "drive_delete_local": True,
        "auto_reject_non_book": True,
        "reject_rev_ms": 3000,
        "stop_to_capture": True,
        "stop_settle_ms": 140,
    }
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            _LOG.debug("Bỏ qua lỗi (%s:180)", __name__, exc_info=True)
    sec_path = secrets_file_for_config(path)
    if os.path.exists(sec_path):
        try:
            with open(sec_path, "r", encoding="utf-8") as sf:
                sec_loaded = json.load(sf)
            if isinstance(sec_loaded, dict):
                for sk in SECRET_CONFIG_KEYS:
                    if sk in sec_loaded and str(sec_loaded.get(sk) or "").strip():
                        cfg[sk] = str(sec_loaded.get(sk)).strip()
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            _LOG.debug("Bỏ qua lỗi (%s:191)", __name__, exc_info=True)
    for sk, env_name in _SECRET_ENV_MAP.items():
        env_v = str(os.environ.get(env_name) or "").strip()
        if env_v:
            cfg[sk] = env_v
    if not isinstance(cfg.get("custom_rules"), dict):
        cfg["custom_rules"] = dict(core.DEFAULT_CUSTOM_RULES)
    if hasattr(core, "normalize_subject_rules"):
        cfg["subject_rules"] = core.normalize_subject_rules(cfg.get("subject_rules"))
    elif not isinstance(cfg.get("subject_rules"), dict):
        cfg["subject_rules"] = dict(getattr(core, "DEFAULT_SUBJECT_RULES", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học"}))
    if hasattr(core, "normalize_class_quota_rules"):
        cfg["class_rules"] = core.normalize_class_quota_rules(cfg.get("class_rules"))
    elif not isinstance(cfg.get("class_rules"), dict):
        cfg["class_rules"] = dict(getattr(core, "DEFAULT_CLASS_QUOTA_RULES", {}))
    # Tự động chuyển đổi các model cũ (2.5/2.0) đã ngừng hỗ trợ người dùng mới sang model mặc định mới
    saved_model = str(cfg.get("gemini_model") or "").strip()
    if saved_model.startswith("models/"):
        saved_model = saved_model[len("models/"):].strip()
    if not saved_model or saved_model in DEPRECATED_GEMINI_MODELS:
        cfg["gemini_model"] = DEFAULT_GEMINI_MODEL
    cp = str(cfg.get("cloud_provider") or "gemini").strip().lower()
    cfg["cloud_provider"] = cp if cp in ("openrouter", "gemini") else "gemini"
    or_mod = str(cfg.get("openrouter_model") or "").strip()
    cfg["openrouter_model"] = or_mod or DEFAULT_OPENROUTER_MODEL
    dec_mod = str(cfg.get("decision_model") or "").strip()
    cfg["decision_model"] = dec_mod or DEFAULT_DECISION_OPENROUTER_MODEL
    return cfg


def save_app_config(config_path: str, updates: dict, allow_clear_secrets: bool = False) -> dict:
    """Khóa liên tiến trình trong suốt chu trình đọc-merge-ghi config + secrets."""
    from booksort.core.io_utils import file_lock
    with file_lock(config_path or core.CONFIG_FILE):
        return _save_app_config_unlocked(config_path, updates, allow_clear_secrets=allow_clear_secrets)


def _save_app_config_unlocked(config_path: str, updates: dict, allow_clear_secrets: bool = False) -> dict:
    """Gộp cấu hình, tách API key/PIN sang secrets.local.json để config.json không lưu bí mật dạng chữ thường."""
    path = config_path or core.CONFIG_FILE
    sec_path = secrets_file_for_config(path)
    sec_data = {}
    if os.path.exists(sec_path):
        try:
            with open(sec_path, "r", encoding="utf-8") as sf:
                old_sec = json.load(sf)
            if isinstance(old_sec, dict):
                sec_data.update(old_sec)
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            _LOG.debug("Bỏ qua lỗi (%s:251)", __name__, exc_info=True)

    # Chỉ đọc secrets từ đĩa (KHÔNG nạp từ biến môi trường os.environ để tránh ghi secret tạm xuống đĩa).
    disk_secrets = {
        sk: str(sec_data.get(sk) or "").strip()
        for sk in SECRET_CONFIG_KEYS
    }
    merged = {}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                for sk in SECRET_CONFIG_KEYS:
                    if not disk_secrets.get(sk) and str(raw.get(sk) or "").strip():
                        disk_secrets[sk] = str(raw.get(sk)).strip()
                raw.update(updates or {})
                for sk in SECRET_CONFIG_KEYS:
                    if sk not in (updates or {}) and not str(raw.get(sk) or "").strip() and disk_secrets.get(sk):
                        raw[sk] = disk_secrets[sk]
                merged = raw
            else:
                merged = dict(disk_secrets)
                merged.update(updates or {})
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            merged = dict(disk_secrets)
            merged.update(updates or {})
    else:
        merged = dict(disk_secrets)
        merged.update(updates or {})

    for sk in SECRET_CONFIG_KEYS:
        if sk in merged:
            val = str(merged.get(sk) or "").strip()
            if val:
                sec_data[sk] = val
            elif allow_clear_secrets:
                sec_data.pop(sk, None)
            elif sk in sec_data and str(sec_data.get(sk) or "").strip():
                merged[sk] = str(sec_data[sk]).strip()

    if sec_data or os.path.exists(sec_path):
        core.atomic_save_json(sec_path, sec_data)

    public_cfg = dict(merged)
    for sk in SECRET_CONFIG_KEYS:
        if sk == "admin_pin":
            public_cfg.pop(sk, None)
        elif sk in public_cfg:
            public_cfg[sk] = ""
    core.atomic_save_json(path, public_cfg)
    return merged


def prewarm_gemini_connection() -> None:
    """Mở sẵn kết nối HTTPS/TLS tới Google Gemini API để lượt quét đầu không bị trễ bắt tay TLS."""
    try:
        _GEMINI_SESSION.head("https://generativelanguage.googleapis.com/", timeout=4.0)
    except (requests.RequestException, OSError):
        _LOG.debug("Bỏ qua lỗi (%s:281)", __name__, exc_info=True)


def prewarm_openrouter_connection(api_key: str = "", model_name: str = "") -> None:
    """Mở sẵn kết nối HTTPS/TLS tới OpenRouter API (chỉ gửi POST làm ấm trả phí khi prewarm_cloud_on_startup=True)."""
    try:
        _GEMINI_SESSION.head(OPENROUTER_MODELS_LIST_URL, timeout=4.0)
    except (requests.RequestException, OSError):
        _LOG.debug("Bỏ qua lỗi (%s:289)", __name__, exc_info=True)
    if str(os.environ.get("BOOKSORT_DISABLE_PREWARM") or "").strip() == "1":
        return
    try:
        cfg = load_app_config()
        if not bool(cfg.get("prewarm_cloud_on_startup", False)):
            return
        key = (api_key or "").strip() or str(cfg.get("openrouter_api_key") or "").strip()
        mod = (model_name or "").strip() or str(cfg.get("openrouter_model") or "").strip()
        keys = _split_api_keys(key)
        if not keys:
            return
        eff_key = keys[0]
        headers = {
            "Authorization": f"Bearer {eff_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://booksort.local",
            "X-Title": "BookSort AI",
        }
        low_m = mod.lower()
        if _is_decision_model(low_m):
            dec_payload = {
                "model": _resolve_decision_primary(mod),
                "state": "Book cover warmup check: Toan 10",
                "questions": {
                    "is_book": {"type": "noul", "instructions": "Is this a book?"},
                },
            }
            _GEMINI_SESSION.post(OPENROUTER_DECISIONS_URL, headers=headers, json=dec_payload, timeout=5.0)
        elif "gemma-4" in low_m and ":free" not in low_m:
            payload = {
                "model": mod,
                "temperature": 0.0,
                "max_tokens": 1,
                "reasoning": {"effort": "none"},
                "provider": {"sort": "latency", "quantizations": ["bf16", "fp8"], "allow_fallbacks": True},
                "messages": [{"role": "user", "content": "OK"}],
            }
            _GEMINI_SESSION.post(OPENROUTER_API_URL, headers=headers, json=payload, timeout=5.0)
        elif "qwen4" in low_m and ":free" not in low_m:
            payload = {
                "model": mod,
                "temperature": 0.0,
                "max_tokens": 1,
                "reasoning": {"effort": "none"},
                "provider": {
                    "sort": "latency",
                    "quantizations": ["fp8"],
                    "order": ["primeintellect/fp8", "primeintellect/flex", "akashml/fp8"],
                    "allow_fallbacks": True,
                },
                "messages": [{"role": "user", "content": "OK"}],
            }
            _GEMINI_SESSION.post(OPENROUTER_API_URL, headers=headers, json=payload, timeout=5.0)
    except (requests.RequestException, OSError):
        _LOG.debug("Bỏ qua lỗi (%s:343)", __name__, exc_info=True)


def extract_and_encode_roi(
    frame,
    roi_mode: str = "auto",
    custom_roi=None,
    max_dim: int = 576,
    jpeg_quality: int = 82,
    scan_zone: str = "full",
    zone_frac: float = 0.52,
    min_dim: int = 0,
    sharpen: bool = False,
):
    """
    Trích xuất vùng sách (ROI) từ khung hình BGR (khóa trong Vùng Quét Trạm 1 nếu bật) và mã hóa JPEG.
    Trả về (jpeg_bytes, crop_bgr, box).
    """
    if frame is None or getattr(frame, "size", 0) == 0:
        return None, None, None

    if frame.ndim == 2:
        frame = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    elif frame.ndim == 3 and frame.shape[2] == 1:
        frame = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    elif frame.ndim == 3 and frame.shape[2] == 4:
        frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)

    H, W = frame.shape[:2]
    zx, zy, zw, zh = core.get_scan_zone_rect(frame, scan_zone, zone_frac)
    crop = None
    box = None
    if custom_roi and len(custom_roi) == 4 and custom_roi[2] >= 80 and custom_roi[3] >= 80:
        rx, ry, rw, rh = [int(v) for v in custom_roi]
        pad_x = max(core.ROI_PAD, int(rw * 0.12))
        pad_y = max(core.ROI_PAD, int(rh * 0.18))
        x0 = max(zx, rx - pad_x)
        y0 = max(zy, ry - pad_y)
        x1 = min(zx + zw, max(0, rx + rw + pad_x))
        y1 = min(zy + zh, max(0, ry + rh + pad_y))
        if x1 > x0 and y1 > y0:
            crop = frame[y0:y1, x0:x1]
            box = custom_roi
    if crop is None or getattr(crop, "size", 0) == 0:
        box, _, crop = core.locate_book(frame, roi_mode=roi_mode, scan_zone=scan_zone, zone_frac=zone_frac)

    if crop is None or getattr(crop, "size", 0) == 0:
        return None, None, box

    ch, cw = crop.shape[:2]
    if max(ch, cw) > max_dim:
        scale = float(max_dim) / float(max(ch, cw))
        new_w = max(1, int(round(cw * scale)))
        new_h = max(1, int(round(ch * scale)))
        img_to_encode = cv2.resize(crop, (new_w, new_h), interpolation=cv2.INTER_AREA)
    elif min_dim and min_dim > 0 and max(ch, cw) < min_dim:
        scale = float(min_dim) / float(max(ch, cw))
        new_w = max(1, int(round(cw * scale)))
        new_h = max(1, int(round(ch * scale)))
        img_to_encode = cv2.resize(crop, (new_w, new_h), interpolation=cv2.INTER_CUBIC)
    else:
        img_to_encode = crop

    if sharpen:
        blur = cv2.GaussianBlur(img_to_encode, (0, 0), 1.0)
        img_to_encode = cv2.addWeighted(img_to_encode, 1.35, blur, -0.35, 0)

    ok, buf = cv2.imencode(".jpg", img_to_encode, [int(cv2.IMWRITE_JPEG_QUALITY), int(jpeg_quality)])
    if not ok:
        return None, crop, box
    return buf.tobytes(), crop, box


LOCKED_BASIC_FIELDS = (
    "la_sach",
    "sach",
    "loai_sach",
    "mon_hoc",
    "lop",
    "bo_sach",
    "dinh_huong",
    "tap",
    "nha_xb",
    "tac_gia",
    "ngon_ngu",
    "the_loai",
    "ngan",
    "confidence",
)

OPENROUTER_LOCKED_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "booksort_locked_output",
        "strict": True,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "required": list(LOCKED_BASIC_FIELDS),
            "properties": {
                "la_sach": {"type": "boolean"},
                "sach": {"type": "string"},
                "loai_sach": {"type": "string", "enum": ["sgk", "chuyen_de", "sbt", "sgv", "other"]},
                "mon_hoc": {"type": "string"},
                "lop": {"type": "string"},
                "bo_sach": {"type": "string", "enum": ["kntt", "ctst", "cd", "none"]},
                "dinh_huong": {"type": "string"},
                "tap": {"type": "string", "enum": ["tap1", "tap2", "none"]},
                "nha_xb": {"type": "string"},
                "tac_gia": {"type": "string"},
                "ngon_ngu": {"type": "string", "enum": ["vi", "en", "other"]},
                "the_loai": {"type": "string"},
                "ngan": {"type": "string", "enum": ["1R", "2R", "PASS", "STOP", "REJECT", "EMPTY"]},
                "confidence": {"type": "number"},
            },
        },
    },
}

GEMINI_LOCKED_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "required": list(LOCKED_BASIC_FIELDS),
    "properties": {
        "la_sach": {"type": "BOOLEAN"},
        "sach": {"type": "STRING"},
        "loai_sach": {"type": "STRING", "enum": ["sgk", "chuyen_de", "sbt", "sgv", "other"]},
        "mon_hoc": {"type": "STRING"},
        "lop": {"type": "STRING"},
        "bo_sach": {"type": "STRING", "enum": ["kntt", "ctst", "cd", "none"]},
        "dinh_huong": {"type": "STRING"},
        "tap": {"type": "STRING", "enum": ["tap1", "tap2", "none"]},
        "nha_xb": {"type": "STRING"},
        "tac_gia": {"type": "STRING"},
        "ngon_ngu": {"type": "STRING", "enum": ["vi", "en", "other"]},
        "the_loai": {"type": "STRING"},
        "ngan": {"type": "STRING", "enum": ["1R", "2R", "PASS", "STOP", "REJECT", "EMPTY"]},
        "confidence": {"type": "NUMBER"},
    },
}


def build_gemini_vision_prompt(
    mode_key: str = "mode1",
    custom_rules: dict = None,
    modes_dict: dict = None,
    subject_rules: dict = None,
    class_rules: dict = None,
) -> str:
    """Tạo prompt phân loại ảnh bìa sách cho Google Gemini Vision theo active_mode & custom_rules."""
    modes = copy.deepcopy(modes_dict if modes_dict is not None else core.MODES)
    if not isinstance(mode_key, str) or mode_key not in modes:
        mode_key = "mode1"

    if isinstance(custom_rules, dict) and custom_rules and "mode3" in modes:
        modes["mode3"]["bins"] = {
            "1R": (custom_rules.get("bin1_name") or "Ngăn 1", custom_rules.get("bin1_desc") or ""),
            "2R": (custom_rules.get("bin2_name") or "Ngăn 2", custom_rules.get("bin2_desc") or ""),
            "PASS": (custom_rules.get("bin3_name") or "Ngăn 3", custom_rules.get("bin3_desc") or ""),
        }
        modes["mode3"]["extra_prompt"] = custom_rules.get("extra_prompt") or ""

    sr_src = subject_rules if isinstance(subject_rules, dict) else modes.get("mode5", {}).get("subject_rules")
    sr = core.normalize_subject_rules(sr_src) if hasattr(core, "normalize_subject_rules") else {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học", "bin3_subject": "Toán"}
    if "mode5" in modes and hasattr(core, "build_mode5_bins"):
        modes["mode5"]["bins"] = core.build_mode5_bins(sr)

    cr_src = class_rules if isinstance(class_rules, dict) else modes.get("mode6", {}).get("class_rules")
    if hasattr(core, "normalize_class_quota_rules"):
        cr = core.normalize_class_quota_rules(cr_src)
        if "mode6" in modes and hasattr(core, "build_mode6_bins"):
            modes["mode6"]["bins"] = core.build_mode6_bins(cr)
            modes["mode6"]["short_name"] = f"Chia Lớp {cr['active_class']}"
    else:
        cr = None

    cfg = modes[mode_key]
    bins = cfg["bins"]
    other_tok = getattr(core, "SUBJECT_MODE_PASS_OTHER", "Các môn khác")
    s1, s2, s3 = sr.get("bin1_subject", "Vật Lí"), sr.get("bin2_subject", "Hóa Học"), sr.get("bin3_subject", "Toán")
    if s3 == other_tok:
        mode5_rule_str = (
            f"Phân loại theo MÔN HỌC (gộp tất cả Lớp 10, 11, 12, SBT, chuyên đề của cùng một môn): "
            f"Môn {s1}->1R; Môn {s2}->2R; Các môn khác->PASS; vật không phải sách->REJECT. "
            "Ghi rõ tên sách vào sach và tên môn vào mon_hoc."
        )
    else:
        mode5_rule_str = (
            f"Phân loại theo 3 MÔN HỌC (gộp tất cả Lớp 10, 11, 12, SBT, chuyên đề của cùng môn vào 1 ngăn): "
            f"Môn {s1} (lớp 10, 11, 12)->1R; "
            f"Môn {s2} (lớp 10, 11, 12)->2R; "
            f"Môn {s3} (lớp 10, 11, 12)->PASS; "
            f"TẤT CẢ các môn khác (ngoài {s1}, {s2}, {s3}), truyện/tài liệu khác và vật không phải sách BẮT BUỘC trả ngan=\"REJECT\" (băng tải đi lùi). "
            "Ghi rõ tên sách vào sach và tên môn vào mon_hoc."
        )

    mode_rules = {
        "mode1": (
            "CHỈ nhận sách Lớp 10, 11, 12: Lớp 10->1R; Lớp 11->2R; Lớp 12->PASS; "
            "TẤT CẢ sách lớp khác (Lớp 1-9, đại học, mẫu giáo...), truyện/tiểu thuyết/Atlat/sách không thuộc lớp 10-11-12 "
            "VÀ mọi vật không phải sách BẮT BUỘC trả ngan=\"REJECT\" (băng tải đi lùi). Ghi rõ mon_hoc và lop."
        ),
        "mode2": (
            "Tự nhiên (Toán, Vật lí, Hóa học, Sinh học, Tin học, Công nghệ, KHTN)->1R; "
            "Xã hội (Ngữ văn, Lịch sử, Địa lí, Atlat, GDKT&PL/GDCD, GDQP&AN, Tiếng Anh)->2R; "
            "Khác/Truyện/Kỹ năng/HĐTN->PASS."
        ),
        "mode3": (
            f"1R({bins['1R'][0]}): {bins['1R'][1]} | "
            f"2R({bins['2R'][0]}): {bins['2R'][1]} | "
            f"PASS({bins['PASS'][0]}): {bins['PASS'][1]}"
            + (f" | Yêu cầu thêm: {cfg.get('extra_prompt', '')}" if cfg.get("extra_prompt") else "")
        ),
        "mode4": (
            "Kiểm kê TẤT CẢ sách: Lớp 10->1R; Lớp 11->2R; Lớp 12 và mọi sách lớp khác/truyện/Atlat/tài liệu khác->PASS "
            "(CHỈ trả REJECT khi la_sach=false là vật không phải sách). Ghi rõ mon_hoc và lop."
        ),
        "mode5": mode5_rule_str,
    }
    if cr is not None:
        bc_map = cr.get("bin_classes") or {}
        m6_parts = []
        for bc in ("1R", "2R", "PASS"):
            cname = bc_map.get(bc) or cr["active_class"]
            cc = (cr.get("classes") or {}).get(cname, {})
            dm = (cr.get("done") or {}).get(cname, {})
            gr_s = cc.get("grade") or (core.parse_class_grade(cname) if hasattr(core, "parse_class_grade") else "")
            gr_txt = f"Lớp {gr_s}" if gr_s else cname
            needs = []
            for sk, tk in (("bin1_subject", "bin1_target"), ("bin2_subject", "bin2_target"), ("bin3_subject", "bin3_target")):
                sn = cc.get(sk, "")
                tn = int(cc.get(tk, 0) or 0)
                dn = int(dm.get(sn, 0) or 0)
                if tn > 0 and dn < tn:
                    needs.append(f"{sn} còn {tn - dn}")
            if needs:
                m6_parts.append(f"{bc} (Lớp {cname}, {gr_txt}: {', '.join(needs)})")
            else:
                m6_parts.append(f"{bc} (Lớp {cname}: ĐÃ ĐỦ HẾT)")
        mode_rules["mode6"] = (
            "TỰ ĐỘNG CHIA SÁCH VÀO 3 LỚP / 3 NGĂN theo thứ tự ưu tiên 1R → 2R → PASS (ngăn trước đủ thì đẩy sang ngăn kế tiếp): "
            + "; ".join(m6_parts) + ". "
            "Nếu sách sai khối lớp, hoặc cả 3 lớp đã đủ định mức môn đó, hoặc môn không có trong định mức, hoặc vật không phải sách thì BẮT BUỘC trả ngan=\"REJECT\" (băng tải đi lùi). "
            "Ghi chính xác tên sách vào sach, tên môn vào mon_hoc và số lớp vào lop."
        )

    rule_text = mode_rules.get(mode_key, mode_rules["mode1"])
    mode_lbl = cfg.get("short_name") or cfg.get("name", mode_key)
    if mode_key == "mode3":
        return (
            f"Kiểm tra vật trên băng tải [{mode_lbl}].\n"
            "BƯỚC 1: Nếu băng tải hoàn toàn trống (không có vật nào) -> trả la_sach=false, ngan=\"EMPTY\". "
            "Nếu là vật không phải sách (bàn tay, chai nước, bút, điện thoại, hộp...) -> kiểm tra quy tắc/yêu cầu thêm: nếu yêu cầu DỪNG BĂNG TẢI cho vật lạ thì trả la_sach=false, ngan=\"STOP\", ngược lại trả la_sach=false, ngan=\"REJECT\" và ghi tên vật vào sach.\n"
            f"BƯỚC 2 (HIỂU VÀ TUÂN THỦ TUYỆT ĐỐI MỌI QUY TẮC & YÊU CẦU THÊM): {rule_text}\n"
            "- Tham chiếu nhóm môn THPT: Tự nhiên = Toán, Vật Lí, Hóa Học, Sinh Học, Tin Học, Công Nghệ, KHTN; Xã hội = Ngữ Văn, Lịch Sử, Địa Lí, GDKT&PL/GDCD, GDQP&AN.\n"
            "- Hỗ trợ mọi loại tiêu chí người dùng nhập: theo lớp/khoảng lớp (1..12), môn học, bộ sách (Kết nối tri thức/Chân trời sáng tạo/Cánh diều), Tập 1/2, SGK/SBT, tác giả, Nhà xuất bản, giá bìa, ngôn ngữ, hoặc đặc điểm thị giác trên bìa (màu sắc bìa, hình minh họa, độ dày/cũ/mới).\n"
            "BƯỚC 3 (ÁNH XẠ MÃ NGĂN CHÍNH XÁC):\n"
            "- Ngăn 1 / 1R / R1 / gạt 1 -> \"1R\"; Ngăn 2 / 2R / R2 / gạt 2 -> \"2R\"; Ngăn 3 / đi thẳng / PASS -> \"PASS\".\n"
            "- Nếu quy tắc hoặc yêu cầu thêm bảo DỪNG BĂNG TẢI / CHO DỪNG / STOP -> bắt buộc trả ngan=\"STOP\" (KHÔNG trả PASS hay REJECT).\n"
            "- Nếu quy tắc hoặc yêu cầu thêm bảo ĐI LÙI / CHẠY LÙI / LÙI VỀ / CHẠY NGƯỢC / ĐẢO NGƯỢC / ĐẨY RA / LOẠI BỎ cho một loại sách/lớp/sách ngoài 3 ngăn -> bắt buộc trả ngan=\"REJECT\" (kể cả khi la_sach=true).\n"
            "BƯỚC 4: Nếu sách không thuộc ngăn 1, 2, 3 mà quy tắc yêu cầu loại bỏ/đi lùi hoặc dừng thì KHÔNG tự đẩy sang PASS. Nếu thấy 2 cuốn sách, chỉ xét cuốn ở phía dưới/gần cảm biến nhất.\n"
            "Đọc kỹ chữ tiêu đề (kể cả font cách điệu) VÀ dòng nhỏ/logo Nhà xuất bản, tác giả, cấp lớp, giá bìa: ghi tên đầy đủ cuốn sách vào \"sach\" (giữ nguyên Chuyên đề học tập / Bài tập / Định hướng / Tập 1-2 nếu có), ghi lý do/tiêu chí khớp vào \"the_loai\", môn vào \"mon_hoc\", lớp học vào \"lop\". KHÔNG ghi chung chung kiểu \"sách\", \"sách giáo khoa\" hay \"truyện\" nếu đọc được chữ trên bìa.\n"
            "BẮT BUỘC xuất ĐỦ toàn bộ các trường cơ bản trong 1 JSON (không bỏ sót trường nào): "
            '{"la_sach":true,"sach":"","loai_sach":"sgk|chuyen_de|sbt|sgv|other","mon_hoc":"","lop":"","bo_sach":"kntt|ctst|cd|none","dinh_huong":"","tap":"tap1|tap2|none","nha_xb":"","tac_gia":"","ngon_ngu":"vi|en|other","the_loai":"","ngan":"1R|2R|PASS|STOP|REJECT|EMPTY","confidence":0.95}'
        )
    title_guide = (
        "Nếu thấy 2 cuốn sách trong khung hình, chỉ xét cuốn ở phía dưới/gần cảm biến nhất. "
        "Đọc kỹ toàn bộ chữ lớn, dòng phụ và số lớp trên bìa (kể cả khi ảnh hơi nghiêng/mờ hoặc font chữ cách điệu, uốn lượn): "
        "ghi tên đầy đủ kèm số lớp vào \"sach\" (giữ nguyên Chuyên đề học tập / Bài tập / Định hướng / Tập 1-2 nếu in trên bìa, vd: \"Chuyên đề học tập Tin học 10 - Định hướng Tin học ứng dụng\", \"Toán 11\", \"Ngữ Văn 10\", \"Giáo dục quốc phòng và an ninh 10\"), "
        "ghi tên môn vào \"mon_hoc\", số lớp vào \"lop\", loại sách vào \"loai_sach\" (sgk/chuyen_de/sbt/sgv/other), bộ sách vào \"bo_sach\" (kntt/ctst/cd/none), phân ban/series vào \"dinh_huong\", tập vào \"tap\", NXB vào \"nha_xb\", tác giả vào \"tac_gia\", ngôn ngữ vào \"ngon_ngu\". "
        "Tên môn SGK chuẩn: Toán, Ngữ Văn, Tiếng Anh, Vật Lí, Hóa Học, Sinh Học, Lịch Sử, Địa Lí, Tin Học, Công Nghệ, "
        "Giáo dục kinh tế và pháp luật, Giáo dục quốc phòng và an ninh, Hoạt động trải nghiệm, hướng nghiệp "
        "(phân biệt kỹ Địa Lí vs Vật Lí và số lớp 10/11/12 trong vòng tròn màu). "
        "KHÔNG ghi chung chung kiểu \"sách\" hay \"sách giáo khoa\" nếu đọc được chữ hoặc số trên bìa."
    )
    return (
        f"Kiểm tra vật trên băng tải [{mode_lbl}]. "
        f"Nếu băng tải hoàn toàn trống (không có vật nào) thì trả la_sach=false, ngan=\"EMPTY\". "
        f"Nếu có vật nhưng KHÔNG PHẢI sách/vở/truyện (vd: bàn tay, chai nước, bút, điện thoại, cốc, hộp, đồ dùng) thì trả la_sach=false, ngan=\"REJECT\" và ghi tên vật vào sach. "
        f"Nếu LÀ sách/vở/truyện, phân loại theo quy tắc: {rule_text}\n"
        f"{title_guide}\n"
        "BẮT BUỘC xuất ĐỦ toàn bộ các trường cơ bản trong 1 JSON (không bỏ sót trường nào): "
        '{"la_sach":true,"sach":"","loai_sach":"sgk|chuyen_de|sbt|sgv|other","mon_hoc":"","lop":"","bo_sach":"kntt|ctst|cd|none","dinh_huong":"","tap":"tap1|tap2|none","nha_xb":"","tac_gia":"","ngon_ngu":"vi|en|other","the_loai":"","ngan":"1R|2R|PASS|REJECT|EMPTY","confidence":0.95}'
    )


def _parse_bool_flag(val):
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("false", "0", "no", "khong", "không"):
            return False
        if low in ("true", "1", "yes", "co", "có"):
            return True
    return None


def parse_gemini_response(raw_text: str, bins_dict: dict = None) -> dict:
    """Phân tích phản hồi văn bản/JSON từ Gemini Vision thành mã ngăn ('1R', '2R', 'PASS', 'REJECT', 'EMPTY') và metadata."""
    bins = bins_dict or {c: (c, "") for c in VALID_BINS}
    if not raw_text or not isinstance(raw_text, str):
        return {"bin": None, "is_book": True, "title": "", "category": "", "subject": "", "grade": "", "confidence": 0.0}

    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.S).strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    data = {}
    parsed_json_obj = False
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, list):
            for item in parsed:
                if isinstance(item, dict):
                    parsed = item
                    break
        if isinstance(parsed, dict):
            data = parsed
            parsed_json_obj = True
    except ValueError:
        m_json = re.search(r"\{.*\}", cleaned, flags=re.S)
        if m_json:
            try:
                parsed = json.loads(m_json.group(0))
                if isinstance(parsed, dict):
                    data = parsed
                    parsed_json_obj = True
            except (json.JSONDecodeError, ValueError, TypeError):
                data = {}
        if not parsed_json_obj:
            for candidate in reversed(re.findall(r"\{[^{}]*\}", cleaned, flags=re.S)):
                try:
                    parsed = json.loads(candidate)
                    if isinstance(parsed, dict):
                        data = parsed
                        parsed_json_obj = True
                        break
                except (json.JSONDecodeError, ValueError, TypeError):
                    continue

    is_book_flag = _parse_bool_flag(data.get("la_sach") if "la_sach" in data else data.get("is_book"))
    raw_code = str(data.get("ngan") or data.get("bin") or data.get("command") or "").strip().upper()

    code = None
    if raw_code in ("REJECT", "NON_BOOK", "KHONG_PHAI_SACH", "LOAI_BO", "REVERSE", "REJECT_REV", "DI_LUI", "CHAY_LUI", "CHAY_NGUOC", "LUI"):
        code = REJECT_BIN
    elif raw_code in ("EMPTY", "TRONG", "NO_OBJECT", "EMPTY_BELT"):
        code = EMPTY_BIN
    elif raw_code in ("STOP", "DUNG", "DUNG_BANG_TAI", "CONV_OFF", "HALT", "PAUSE"):
        code = STOP_BIN
    elif raw_code in ("R1", "NGAN1", "NGAN_1"):
        code = "1R"
    elif raw_code in ("R2", "NGAN2", "NGAN_2"):
        code = "2R"
    elif raw_code in ("NGAN3", "NGAN_3", "DI_THANG"):
        code = "PASS"
    elif raw_code in bins:
        code = raw_code

    all_codes = list(bins.keys()) + [REJECT_BIN, EMPTY_BIN, STOP_BIN]
    code_pat = r"\b(" + "|".join(re.escape(c) for c in all_codes) + r")\b"
    if code is None and raw_code:
        matches = set(re.findall(code_pat, raw_code))
        if len(matches) == 1:
            code = next(iter(matches))
    if code is None and not parsed_json_obj:
        matches = set(re.findall(code_pat, cleaned.upper()))
        if len(matches) == 1:
            code = next(iter(matches))

    title_val = str(data.get("sach") or "").strip()
    cat_val = str(data.get("the_loai") or "").strip()
    if is_book_flag is False and code not in (REJECT_BIN, EMPTY_BIN, STOP_BIN):
        low_meta = f"{title_val} {cat_val}".lower()
        code = EMPTY_BIN if ("trống" in low_meta or "empty" in low_meta) else REJECT_BIN

    if code in (STOP_BIN, REJECT_BIN):
        is_book = bool(is_book_flag) if is_book_flag is not None else (code == STOP_BIN)
    else:
        is_book = bool(code != EMPTY_BIN if code else (is_book_flag is not False))

    default_conf = 0.90 if code else 0.0
    try:
        raw_conf = data.get("confidence", default_conf)
        conf = float(default_conf if raw_conf is None else raw_conf)
        if not math.isfinite(conf):
            conf = default_conf
    except (TypeError, ValueError):
        conf = default_conf
    conf = max(0.0, min(1.0, conf))
    if code is None:
        conf = 0.0

    subject_val = str(data.get("mon_hoc") or "").strip()
    grade_val = str(data.get("lop") or "").strip()
    if not grade_val and title_val:
        title_no_vol = re.sub(r"\bt[aậ]p\s*[123]\b", " ", title_val, flags=re.I)
        m_gr = re.search(r"\b(1[0-2]|[1-9])\b", title_no_vol)
        if m_gr:
            grade_val = m_gr.group(1)

    low_title = core.normalize(title_val) if title_val else ""
    book_type = str(data.get("loai_sach") or data.get("book_type") or "").strip().lower()
    if book_type not in ("sgk", "chuyen_de", "sbt", "sgv", "other"):
        if "chuyen de" in low_title:
            book_type = "chuyen_de"
        elif "bai tap" in low_title or re.search(r"\bsbt\b", low_title):
            book_type = "sbt"
        elif "giao vien" in low_title or re.search(r"\bsgv\b", low_title):
            book_type = "sgv"
        elif grade_val in {str(i) for i in range(1, 13)} and subject_val and subject_val != "Khác & Truyện":
            book_type = "sgk"
        else:
            book_type = "other"

    series_val = str(data.get("bo_sach") or data.get("series") or "none").strip().lower()
    if series_val not in ("kntt", "ctst", "cd", "none"):
        if "ket noi" in series_val or "kntt" in series_val:
            series_val = "kntt"
        elif "chan troi" in series_val or "ctst" in series_val:
            series_val = "ctst"
        elif "canh dieu" in series_val or series_val == "cd":
            series_val = "cd"
        else:
            series_val = "none"

    track_val = str(data.get("dinh_huong") or data.get("track") or "").strip()
    if track_val.lower() in ("none", "khong", "không", "n/a"):
        track_val = ""
    vol_val = str(data.get("tap") or data.get("volume") or "none").strip().lower()
    if vol_val not in ("tap1", "tap2", "none"):
        if "1" in vol_val or "mot" in vol_val or "một" in vol_val:
            vol_val = "tap1"
        elif "2" in vol_val or "hai" in vol_val:
            vol_val = "tap2"
        else:
            vol_val = "none"
    pub_val = str(data.get("nha_xb") or data.get("publisher") or "").strip()
    author_val = str(data.get("tac_gia") or data.get("author") or "").strip()
    lang_val = str(data.get("ngon_ngu") or data.get("language") or "vi").strip().lower()
    if lang_val not in ("vi", "en", "other"):
        lang_val = "en" if ("english" in lang_val or lang_val.startswith("en")) else ("vi" if ("viet" in lang_val or lang_val.startswith("vi")) else "other")

    # Khóa tên sách: không để mất 'Chuyên đề học tập' hoặc 'Định hướng' nếu model đã nhận ra ở trường cấu trúc
    if is_book and code not in (EMPTY_BIN, REJECT_BIN, STOP_BIN):
        if not title_val and (subject_val or grade_val):
            title_val = f"{subject_val} {grade_val}".strip() if (subject_val and grade_val and grade_val != "Khác") else (subject_val or grade_val)
        if title_val:
            nt_chk = core.normalize(title_val)
            if book_type == "chuyen_de" and "chuyen de" not in nt_chk:
                title_val = f"Chuyên đề học tập {title_val}"
            elif book_type == "sbt" and "bai tap" not in nt_chk and "sbt" not in nt_chk:
                title_val = f"Bài tập {title_val}"
            elif book_type == "sgv" and "giao vien" not in nt_chk and "sgv" not in nt_chk:
                title_val = f"Sách giáo viên {title_val}"
            if track_val and core.normalize(track_val) not in core.normalize(title_val):
                title_val = f"{title_val} - {track_val}"
        if not subject_val:
            subject_val = "Khác & Truyện"
        if not grade_val:
            grade_val = "Khác"

    lookup_q = re.sub(r"\s+", " ", f"{title_val} {author_val} {pub_val}".strip()).strip()
    return {
        "bin": code,
        "is_book": is_book,
        "title": title_val,
        "category": cat_val,
        "subject": subject_val,
        "grade": grade_val,
        "book_type": book_type,
        "series": series_val,
        "track": track_val,
        "volume": vol_val,
        "publisher": pub_val,
        "author": author_val,
        "language": lang_val,
        "lookup_query": lookup_q,
        "search_meta": {
            "subject": subject_val,
            "grade": grade_val,
            "book_type": book_type,
            "series": series_val,
            "track": track_val,
            "volume": vol_val,
            "publisher": pub_val,
            "author": author_val,
            "language": lang_val,
        },
        "output_locked": True,
        "confidence": conf,
    }


GENERIC_BOOK_LABELS = {
    "sach",
    "sach giao khoa",
    "sgk",
    "sach bai tap",
    "sbt",
    "sach tham khao",
    "vo",
    "quyen sach",
    "cuon sach",
    "truyen",
    "khong xac dinh",
    "khong ro",
    "book",
    "textbook",
    "unknown",
}


def is_generic_book_label(text: str) -> bool:
    """Kiểm tra nhãn trả về có rỗng hoặc quá chung chung (vd: 'sách', 'sách giáo khoa') hay không."""
    norm = core.normalize(str(text or ""))
    return (not norm) or (norm in GENERIC_BOOK_LABELS)


def format_cloud_display_title(res: dict, fallback: str = "") -> str:
    """Chuẩn hóa tên hiển thị từ kết quả Cloud Vision: ưu tiên ghép `mon_hoc + lop` khi `sach` chung chung hoặc thiếu lớp."""
    if not isinstance(res, dict):
        return str(fallback or "").strip()

    title = str(res.get("title") or "").strip()
    subject = str(res.get("subject") or "").strip()
    grade = str(res.get("grade") or "").strip()
    category = str(res.get("category") or "").strip()
    bin_code = str(res.get("bin") or "").strip().upper()

    if bin_code in (REJECT_BIN, EMPTY_BIN) or (bin_code == STOP_BIN and res.get("is_book") is False):
        return title or category or str(fallback or "").strip()

    m_gr = re.search(r"\b(1[0-2]|[1-9])\b", grade)
    grade_num = m_gr.group(1) if m_gr else ""
    has_grade = lambda s: bool(grade_num and re.search(rf"(?<!\d){re.escape(grade_num)}(?!\d)", s))

    if is_generic_book_label(title):
        if subject and not is_generic_book_label(subject):
            return f"{subject} {grade_num}" if (grade_num and not has_grade(subject)) else subject
        if grade_num:
            return f"Sách Lớp {grade_num}"
        fb = str(fallback or "").strip()
        if fb and not is_generic_book_label(fb):
            return fb
        if category and not is_generic_book_label(category):
            return category
        return title or category or fb

    if grade_num and not has_grade(title):
        return f"{title} {grade_num}"
    return title


def _extract_gemini_text(resp_json: dict) -> tuple[str, str]:
    """Trích xuất text từ payload JSON phản hồi của Gemini generateContent."""
    if not isinstance(resp_json, dict):
        return "", "Phản hồi JSON không hợp lệ"

    if "error" in resp_json and resp_json["error"]:
        err_val = resp_json["error"]
        msg = (err_val.get("message") or str(err_val)) if isinstance(err_val, dict) else str(err_val)
        return "", msg

    candidates = resp_json.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        fb = resp_json.get("promptFeedback")
        reason = (fb.get("blockReason") if isinstance(fb, dict) else None) or "Không có candidate phản hồi"
        return "", f"Gemini từ chối hoặc rỗng ({reason})"

    cand = candidates[0] if isinstance(candidates[0], dict) else {}
    content = cand.get("content")
    parts = content.get("parts") if isinstance(content, dict) else []
    if not isinstance(parts, list):
        parts = []
    texts = [
        str(p.get("text", ""))
        for p in parts
        if isinstance(p, dict) and "text" in p and not p.get("thought")
    ]
    joined = "\n".join(t for t in texts if t).strip()
    if not joined:
        finish_reason = cand.get("finishReason", "UNKNOWN")
        return "", f"Phản hồi Gemini rỗng (finishReason={finish_reason})"
    return joined, ""


def classify_image_with_gemini(
    frame,
    api_key: str,
    mode_key: str = "mode1",
    custom_rules: dict = None,
    model_name: str = DEFAULT_GEMINI_MODEL,
    timeout: float = DEFAULT_GEMINI_TIMEOUT,
    roi_mode: str = "auto",
    custom_roi=None,
    default_bin: str = "PASS",
    post_fn=None,
    scan_zone: str = "full",
    zone_frac: float = 0.52,
    subject_rules: dict = None,
    class_rules: dict = None,
) -> dict:
    """
    Chụp vùng ROI từ frame (khóa trong Vùng Quét Trạm 1 nếu bật), mã hóa JPEG/Base64 và gọi Gemini Vision API.
    Không ném exception ra ngoài khi lỗi mạng/timeout/API; luôn trả về dict có `bin` fallback an toàn.
    """
    t0 = time.time()
    key = (api_key or "").strip()
    model = (model_name or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    if model.startswith("models/"):
        model = model[len("models/"):].strip() or DEFAULT_GEMINI_MODEL
    try:
        timeout_s = float(timeout)
        if not math.isfinite(timeout_s):
            timeout_s = DEFAULT_GEMINI_TIMEOUT
        timeout_s = min(120.0, max(1.0, timeout_s))
    except (TypeError, ValueError):
        timeout_s = DEFAULT_GEMINI_TIMEOUT

    if not key:
        return {
            "ok": False,
            "bin": default_bin,
            "title": "",
            "category": "",
            "subject": "",
            "grade": "",
            "confidence": 0.0,
            "via": "Thiếu API Key",
            "error": "Chưa nhập Google Gemini API Key",
            "crop": None,
            "box": None,
            "t_api_ms": 0,
            "raw_response": "",
        }

    jpeg_bytes, crop, box = extract_and_encode_roi(
        frame,
        roi_mode=roi_mode,
        custom_roi=custom_roi,
        max_dim=768 if mode_key == "mode3" else 576,
        scan_zone=scan_zone,
        zone_frac=zone_frac,
    )
    if not jpeg_bytes:
        return {
            "ok": False,
            "bin": default_bin,
            "title": "",
            "category": "",
            "subject": "",
            "grade": "",
            "confidence": 0.0,
            "via": "Không có ảnh",
            "error": "Không trích xuất được ảnh ROI từ camera",
            "crop": crop,
            "box": box,
            "t_api_ms": int((time.time() - t0) * 1000),
            "raw_response": "",
        }

    prompt = build_gemini_vision_prompt(mode_key=mode_key, custom_rules=custom_rules, subject_rules=subject_rules, class_rules=class_rules)
    b64_jpeg = base64.b64encode(jpeg_bytes).decode("ascii")
    base_contents = [
        {
            "parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": "image/jpeg", "data": b64_jpeg}},
            ]
        }
    ]
    base_gen_cfg = {
        "temperature": 0.0,
        "maxOutputTokens": 384,
        "responseMimeType": "application/json",
        "responseSchema": GEMINI_LOCKED_RESPONSE_SCHEMA,
    }

    url_tpl = GEMINI_API_URL_TEMPLATE
    sender = post_fn or _GEMINI_SESSION.post
    mode_entry = core.MODES.get(mode_key, core.MODES["mode1"]) if isinstance(mode_key, str) else core.MODES["mode1"]
    if mode_key == "mode5" and hasattr(core, "build_mode5_bins"):
        bins_dict = core.build_mode5_bins(subject_rules if subject_rules is not None else mode_entry.get("subject_rules"))
    elif mode_key == "mode6" and hasattr(core, "build_mode6_bins"):
        bins_dict = core.build_mode6_bins(class_rules if class_rules is not None else mode_entry.get("class_rules"))
    else:
        bins_dict = mode_entry["bins"]

    def _call_once(cur_key: str, cur_model: str, cur_timeout: float) -> dict:
        t_call = time.time()
        url = url_tpl.format(model=cur_model)
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": cur_key,
        }
        gen_cfg = dict(base_gen_cfg)
        low_m = cur_model.lower()
        if ("flash-lite-latest" in low_m or "flash-lite" in low_m or "gemini-3-flash" in low_m or "gemini-3.5" in low_m or "gemini-3.6" in low_m) and "2.5" not in low_m and "2.0" not in low_m:
            gen_cfg["thinkingConfig"] = {"thinkingLevel": "MINIMAL"}
        elif "gemini-3.8" in low_m:
            gen_cfg["thinkingConfig"] = {"thinkingLevel": "LOW"}

        def _post_payload(g_cfg: dict, req_timeout: float = None):
            p_dict = {"contents": base_contents, "generationConfig": g_cfg}
            return sender(url, headers=headers, json=p_dict, timeout=cur_timeout if req_timeout is None else req_timeout)

        try:
            resp = _post_payload(gen_cfg)
        except (requests.exceptions.Timeout, TimeoutError) as e:
            err_line = dbglog.log_debug_error("ERR_GEMINI_TIMEOUT", f"Hết thời gian chờ ({cur_timeout:.1f}s)", model=cur_model, err=e)
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "Gemini Timeout", "error": err_line,
                "debug_code": "ERR_GEMINI_TIMEOUT", "status": 0,
                "crop": crop, "box": box, "t_api_ms": int((time.time() - t_call) * 1000), "raw_response": "",
            }
        except (requests.exceptions.RequestException, OSError) as e:
            err_line = dbglog.log_debug_error("ERR_GEMINI_NET", "Lỗi kết nối mạng tới Gemini API", model=cur_model, err=e)
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "Gemini Lỗi mạng", "error": err_line,
                "debug_code": "ERR_GEMINI_NET", "status": 0,
                "crop": crop, "box": box, "t_api_ms": int((time.time() - t_call) * 1000), "raw_response": "",
            }
        except (RuntimeError, ValueError, TypeError, KeyError, AttributeError) as e:
            err_line = dbglog.log_debug_error("ERR_GEMINI_UNKNOWN", "Lỗi ngoại lệ khi gọi Gemini API", model=cur_model, err=e)
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "Gemini Lỗi", "error": err_line,
                "debug_code": "ERR_GEMINI_UNKNOWN", "status": 0,
                "crop": crop, "box": box, "t_api_ms": int((time.time() - t_call) * 1000), "raw_response": "",
            }

        try:
            raw_status = getattr(resp, "status_code", 500)
            status_code = int(raw_status) if raw_status is not None else 500
        except (TypeError, ValueError):
            status_code = 500

        if status_code == 400 and ("thinkingConfig" in gen_cfg or "responseSchema" in gen_cfg):
            try:
                err_txt = str((resp.json() or {}).get("error", {}).get("message", "") or getattr(resp, "text", ""))
            except (ValueError, TypeError, KeyError, AttributeError):
                err_txt = str(getattr(resp, "text", "") or "")
            err_l = err_txt.lower()
            if "thinking" in err_l or "schema" in err_l or "responseschema" in err_l:
                no_tc_cfg = dict(base_gen_cfg)
                if "schema" in err_l or "responseschema" in err_l:
                    no_tc_cfg.pop("responseSchema", None)
                try:
                    rem_t = cur_timeout - (time.time() - t_call)
                    if rem_t >= 0.8:
                        resp = _post_payload(no_tc_cfg, req_timeout=max(0.8, rem_t))
                        raw_status = getattr(resp, "status_code", 500)
                        status_code = int(raw_status) if raw_status is not None else 500
                        if status_code == 400:
                            rem_t2 = cur_timeout - (time.time() - t_call)
                            if rem_t2 >= 0.8:
                                low_tc_cfg = dict(no_tc_cfg)
                                low_tc_cfg["thinkingConfig"] = {"thinkingLevel": "LOW"}
                                resp = _post_payload(low_tc_cfg, req_timeout=max(0.8, rem_t2))
                                raw_status = getattr(resp, "status_code", 500)
                                status_code = int(raw_status) if raw_status is not None else 500
                except (requests.RequestException, OSError, ValueError, TypeError):
                    _LOG.debug("Bỏ qua lỗi (%s:947)", __name__, exc_info=True)

        elapsed_ms = int((time.time() - t_call) * 1000)
        try:
            resp_json = resp.json()
        except (ValueError, TypeError):
            resp_json = None

        if status_code >= 400:
            err_msg = f"HTTP {status_code}"
            if isinstance(resp_json, dict) and isinstance(resp_json.get("error"), dict):
                err_msg = f"HTTP {status_code}: {resp_json['error'].get('message', err_msg)}"
            elif getattr(resp, "text", ""):
                err_msg = f"HTTP {status_code}: {resp.text[:160]}"
            hint = (
                "Hãy bấm 'Quét' để đổi model khả dụng" if status_code == 404
                else ("Hết quota / giới hạn tần suất (RPM)" if status_code == 429
                else ("Server quá tải tạm thời" if status_code == 503 else ""))
            )
            err_line = dbglog.log_debug_error(f"ERR_GEMINI_HTTP_{status_code}", err_msg, model=cur_model, ms=elapsed_ms, hint=hint)
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": f"Gemini HTTP {status_code}", "error": err_line,
                "debug_code": f"ERR_GEMINI_HTTP_{status_code}", "status": status_code,
                "crop": crop, "box": box, "t_api_ms": elapsed_ms, "raw_response": "",
            }

        raw_text, extract_err = _extract_gemini_text(resp_json)
        if extract_err:
            err_line = dbglog.log_debug_error("ERR_GEMINI_EMPTY_RESP", extract_err, model=cur_model, ms=elapsed_ms)
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "Gemini Lỗi phản hồi", "error": err_line,
                "debug_code": "ERR_GEMINI_EMPTY_RESP", "status": status_code,
                "crop": crop, "box": box, "t_api_ms": elapsed_ms, "raw_response": raw_text,
            }

        parsed = parse_gemini_response(raw_text, bins_dict=bins_dict)
        if not parsed["bin"]:
            err_line = dbglog.log_debug_error(
                "ERR_GEMINI_PARSE",
                "Không xác định được mã ngăn (1R/2R/PASS) từ phản hồi JSON",
                model=cur_model,
                raw=raw_text[:100],
            )
            return {
                "ok": False, "bin": default_bin, "title": parsed["title"], "category": parsed["category"],
                "subject": parsed["subject"], "grade": parsed["grade"], "confidence": 0.0,
                "via": "Gemini JSON lỗi", "error": err_line,
                "debug_code": "ERR_GEMINI_PARSE", "status": status_code,
                "crop": crop, "box": box, "t_api_ms": elapsed_ms, "raw_response": raw_text,
            }

        return {
            "ok": True,
            "bin": parsed["bin"],
            "is_book": parsed.get("is_book", True),
            "title": parsed["title"],
            "category": parsed["category"],
            "subject": parsed["subject"],
            "grade": parsed["grade"],
            "book_type": parsed.get("book_type", "other"),
            "series": parsed.get("series", "none"),
            "track": parsed.get("track", ""),
            "volume": parsed.get("volume", "none"),
            "publisher": parsed.get("publisher", ""),
            "author": parsed.get("author", ""),
            "language": parsed.get("language", "vi"),
            "lookup_query": parsed.get("lookup_query", parsed["title"]),
            "search_meta": parsed.get("search_meta", {}),
            "output_locked": True,
            "confidence": parsed["confidence"],
            "via": f"Gemini ({cur_model})",
            "error": "",
            "crop": crop,
            "box": box,
            "t_api_ms": elapsed_ms,
            "raw_response": raw_text,
        }

    keys = _split_api_keys(key)
    if post_fn is not None:
        return _call_once(keys[0], model, timeout_s)
    out = _classify_with_fallback_impl(keys, model, timeout_s, _call_once)
    if isinstance(out, dict) and not out.get("ok") and out.get("crop") is None:
        out["crop"] = crop
        out["box"] = box
        out["bin"] = default_bin
    return out




_SLIMS_EXTRACT_SYSTEM_PROMPT = (
    "Chuyên viên biên mục SLiMS VN. Đọc NGUYÊN VĂN chữ/dấu tiếng Việt trên ảnh (giữ nguyên tên người, số lớp, Tập 1/Tập 2, Chuyên đề, Sách bài tập, tên bộ sách: Kết nối tri thức / Chân trời sáng tạo / Cánh diều). "
    "Chú ý nhìn thật kỹ số lớp lớn trên bìa (10, 11, 12 — phân biệt rõ chữ số 0 và 2) và LUÔN ghi số lớp vào CẢ 'nhan_de' lẫn 'lop' (vd 'Giáo dục quốc phòng và an ninh 10'). "
    "KHÔNG tự rút gọn nhan đề và KHÔNG bịa thông tin không thấy trên ảnh.\n"
    "- 'gia_bia': CHỈ ghi số nguyên VNĐ (vd '24000') khi nhìn thấy RÕ con số giá tiền in trên ảnh; không thấy để \"\". Tuyệt đối KHÔNG đoán giá.\n"
    "- 'nam_xb','lan_xb','chi_tiet_lan_xb','isbn','so_trang','kho_co_cm': CHỈ điền khi nhìn thấy RÕ in trên ảnh; không thấy để \"\". Tuyệt đối KHÔNG đoán từ trí nhớ.\n"
    "- 'noi_xb','ma_pl_ddc': điền nơi xuất bản (vd 'Hà Nội', 'TP. Hồ Chí Minh', 'New York') và mã phân loại DDC chuẩn (vd '510', '530', '004', '158', '895.922', '800', '959.7') phù hợp nội dung sách.\n"
    "- 'tac_gia_chinh': CHỈ ghi DUY NHẤT 1 tên người thấy RÕ trên ảnh (Tổng Chủ biên/Chủ biên/Tác giả, bỏ chức danh trong ngoặc); người khác ghi vào 'dong_tac_gia'.\n"
    "- 'tac_gia_goi_y': Nếu bìa trước SGK không in tác giả nhưng chắc chắn nhận diện ĐÚNG 100% cả tên sách, lớp và đúng chương trình (CT 2006 vs CT 2018), điền 1 tên Tổng Chủ biên; nếu không chắc chắn 100% thì ĐỂ TRỐNG \"\". TUYỆT ĐỐI không gán tác giả bộ Kết nối tri thức cho SGK chương trình cũ (2006).\n"
    "- 'chuong_trinh': Lưu ý QUAN TRỌNG: SGK CT 2018 bộ 'Kết nối tri thức với cuộc sống' CŨNG in dòng chữ 'BỘ GIÁO DỤC VÀ ĐÀO TẠO' ở mép trên và KHÔNG in tên tác giả ở bìa trước, nên việc thấy 'BỘ GIÁO DỤC VÀ ĐÀO TẠO' mà không thấy tên tác giả KHÔNG phải dấu hiệu của CT 2006! "
    "Ghi 'ct2018' khi thấy logo/chữ Kết nối tri thức / Chân trời sáng tạo / Cánh diều / Global Success, HOẶC thiết kế bìa hiện đại CT 2018 (ví dụ số lớp 10/11/12 nằm trong hình tròn/huy hiệu màu đặc trưng của KNTT, minh họa vector/đồ họa hiện đại, hoặc có in tên tác giả/Tổng Chủ biên ở bìa trước), HOẶC năm XB >= 2022. "
    "CHỈ ghi 'ct2006' khi thấy dấu hiệu KHÔNG THỂ NHẦM của CT 2006: tên môn/phân ban cũ (Đại số / Hình học / Giải tích / GDCD / Giáo dục công dân / Nâng cao / Cơ bản), HOẶC năm XB <= 2021, HOẶC bố cục bìa cũ trước 2018 (không có huy hiệu số lớp hình tròn màu). Nếu logo đáy bị tay che/cắt mất và không chắc 100%, ĐỂ TRỐNG \"\".\n"
    "Trả về đúng 1 JSON:\n"
    '{"nhan_de":"","nhan_de_song_song":"","phu_de":"","tap":"","ten_tap":"",'
    '"bo_sach":"","chuong_trinh":"","tac_gia_chinh":"","dong_tac_gia":"","tac_gia_goi_y":"","dong_tac_gia_goi_y":"",'
    '"dich_gia":"","tac_gia_ngoai":false,'
    '"lan_xb":"","chi_tiet_lan_xb":"","nam_xb":"","noi_xb":"","nha_xb":"",'
    '"so_trang":"","minh_hoa":"","kho_co_cm":"","tai_lieu_kem_theo":"",'
    '"tung_thu":"","phu_chu_1":"","phu_chu_2":"","ma_pl_ddc":"","gia_bia":"",'
    '"isbn":"","mon_hoc":"","lop":"","the_loai":"","la_sgk":false}'
)


def extract_slims_metadata_with_openrouter(
    frame,
    api_key: str,
    model_name: str = "",
    timeout: float = 25.0,
    post_fn=None,
    grounded_web: bool = False,
    pre_encoded_jpeg: bytes | None = None,
) -> dict:
    """Trích xuất trực tiếp toàn bộ trường biên mục SLiMS từ ảnh bìa sách / trang lưu chiểu qua OpenRouter Vision."""
    t0 = time.time()
    keys = _split_api_keys(api_key or "")
    if not keys:
        return {"ok": False, "fields": {}, "t_api_ms": 0, "via": "Thiếu OpenRouter Key", "error": "Chưa nhập OpenRouter API Key"}
    model = (model_name or DEFAULT_OPENROUTER_MODEL).strip() or DEFAULT_OPENROUTER_MODEL
    key = next((k for k in keys if _model_cooldown_remaining(k, model) <= 0), "")
    if not key:
        return {"ok": False, "fields": {}, "t_api_ms": 0, "via": "OpenRouter tạm nghỉ", "error": f"Model {model} đang cooldown"}

    if pre_encoded_jpeg:
        jpeg_bytes = pre_encoded_jpeg
    else:
        jpeg_bytes, _, _ = extract_and_encode_roi(
            frame,
            roi_mode="full",
            max_dim=768,
            min_dim=448,
            jpeg_quality=80,
            sharpen=True,
        )
    if not jpeg_bytes:
        return {"ok": False, "fields": {}, "t_api_ms": int((time.time() - t0) * 1000), "via": "Không có ảnh", "error": "Không mã hóa được ảnh"}

    b64_jpeg = base64.b64encode(jpeg_bytes).decode("ascii")
    img_url_obj = {"url": f"data:image/jpeg;base64,{b64_jpeg}"}

    low_m = model.lower()
    provider_cfg = {}
    if low_m != "openrouter/free":
        provider_cfg = {"sort": "latency", "require_parameters": True, "allow_fallbacks": True}
        if "gemma-4" in low_m and ":free" not in low_m:
            provider_cfg["quantizations"] = ["bf16", "fp8"]
        elif "qwen4" in low_m and ":free" not in low_m:
            provider_cfg["quantizations"] = ["fp8"]
            provider_cfg["order"] = ["primeintellect/fp8", "primeintellect/flex", "akashml/fp8"]

    payload = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": 900,
        "reasoning": {"effort": "none"},
        "messages": [
            {"role": "system", "content": _SLIMS_EXTRACT_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Trích xuất thông tin biên mục SLiMS từ ảnh này."},
                    {"type": "image_url", "image_url": img_url_obj},
                ],
            },
        ],
    }
    if grounded_web:
        payload["plugins"] = [{"id": "web", "max_results": 2}]
    else:
        payload["response_format"] = {"type": "json_object"}
    if provider_cfg:
        payload["provider"] = provider_cfg

    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://booksort.local",
        "X-Title": "BookSort AI",
    }
    sender = post_fn or _GEMINI_SESSION.post
    try:
        resp = sender(OPENROUTER_API_URL, headers=headers, json=payload, timeout=float(timeout or 25.0))
        ms = int((time.time() - t0) * 1000)
        status = int(getattr(resp, "status_code", 500) or 500)
        if status >= 400:
            if status in (401, 402, 429, 503):
                _mark_model_cooldown(key, model, 300.0 if status in (401, 402) else 60.0)
            return {"ok": False, "fields": {}, "t_api_ms": ms, "via": f"OpenRouter HTTP {status}", "error": f"HTTP {status}"}
        rj = resp.json()
        raw_text, ext_err = _extract_openrouter_text(rj)
        if ext_err:
            return {"ok": False, "fields": {}, "t_api_ms": ms, "via": "OpenRouter Lỗi phản hồi", "error": ext_err}
        cleaned = re.sub(r"<think>.*?</think>", "", raw_text or "", flags=re.S).strip()
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3].rstrip()
        data = None
        try:
            data = json.loads(cleaned)
        except (json.JSONDecodeError, ValueError, TypeError, AttributeError):
            m_j = re.search(r"\{.*\}", cleaned, flags=re.S)
            if m_j:
                data = json.loads(m_j.group(0))
        if not isinstance(data, dict):
            return {"ok": False, "fields": {}, "t_api_ms": ms, "via": "OpenRouter JSON lỗi", "error": "JSON không phải dict"}
        return {"ok": True, "fields": data, "t_api_ms": ms, "via": f"OpenRouter ({model})" + (" +Web" if grounded_web else ""), "error": "", "raw_response": raw_text, "grounded_web": bool(grounded_web)}
    except (requests.RequestException, OSError, json.JSONDecodeError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as e:
        return {"ok": False, "fields": {}, "t_api_ms": int((time.time() - t0) * 1000), "via": "OpenRouter Lỗi", "error": str(e)}


def extract_slims_metadata_with_gemini(
    frame,
    api_key: str,
    model_name: str = "",
    timeout: float = 25.0,
    post_fn=None,
    grounded_web: bool = False,
    pre_encoded_jpeg: bytes | None = None,
) -> dict:
    """Trích xuất trực tiếp toàn bộ trường biên mục SLiMS từ ảnh bìa sách / trang lưu chiểu qua Google Gemini Vision."""
    t0 = time.time()
    keys = _split_api_keys(api_key or "")
    if not keys:
        return {"ok": False, "fields": {}, "t_api_ms": 0, "via": "Thiếu Gemini Key", "error": "Chưa nhập Gemini API Key"}
    model = (model_name or DEFAULT_GEMINI_MODEL).strip().replace("models/", "") or DEFAULT_GEMINI_MODEL
    key = next((k for k in keys if _model_cooldown_remaining(k, model) <= 0), "")
    if not key:
        return {"ok": False, "fields": {}, "t_api_ms": 0, "via": "Gemini tạm nghỉ", "error": f"Model {model} đang cooldown"}

    if pre_encoded_jpeg:
        jpeg_bytes = pre_encoded_jpeg
    else:
        jpeg_bytes, _, _ = extract_and_encode_roi(
            frame,
            roi_mode="full",
            max_dim=768,
            min_dim=448,
            jpeg_quality=80,
            sharpen=True,
        )
    if not jpeg_bytes:
        return {"ok": False, "fields": {}, "t_api_ms": int((time.time() - t0) * 1000), "via": "Không có ảnh", "error": "Không mã hóa được ảnh"}

    b64_jpeg = base64.b64encode(jpeg_bytes).decode("ascii")
    url = GEMINI_API_URL_TEMPLATE.format(model=model)
    gen_cfg = {
        "temperature": 0.0,
        "maxOutputTokens": 900,
    }
    payload = {
        "systemInstruction": {"parts": [{"text": _SLIMS_EXTRACT_SYSTEM_PROMPT}]},
        "contents": [{
            "parts": [
                {"text": "Trích xuất thông tin biên mục SLiMS từ ảnh này."},
                {"inline_data": {"mime_type": "image/jpeg", "data": b64_jpeg}},
            ]
        }],
        "generationConfig": gen_cfg,
    }
    if grounded_web:
        payload["tools"] = [{"google_search": {}}]
    else:
        gen_cfg["responseMimeType"] = "application/json"
    sender = post_fn or _GEMINI_SESSION.post
    try:
        resp = sender(url, headers={"x-goog-api-key": key, "Content-Type": "application/json"}, json=payload, timeout=float(timeout or 25.0))
        ms = int((time.time() - t0) * 1000)
        status = int(getattr(resp, "status_code", 500) or 500)
        if status >= 400:
            if status in (401, 402, 429, 503):
                _mark_model_cooldown(key, model, 300.0 if status in (401, 402) else 60.0)
            return {"ok": False, "fields": {}, "t_api_ms": ms, "via": f"Gemini HTTP {status}", "error": f"HTTP {status}"}
        rj = resp.json()
        raw_text, ext_err = _extract_gemini_text(rj)
        if ext_err:
            return {"ok": False, "fields": {}, "t_api_ms": ms, "via": "Gemini Lỗi phản hồi", "error": ext_err}
        cleaned = re.sub(r"<think>.*?</think>", "", raw_text or "", flags=re.S).strip()
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3].rstrip()
        data = None
        try:
            data = json.loads(cleaned)
        except (json.JSONDecodeError, ValueError, TypeError, AttributeError):
            m_j = re.search(r"\{.*\}", cleaned, flags=re.S)
            if m_j:
                data = json.loads(m_j.group(0))
        if not isinstance(data, dict):
            return {"ok": False, "fields": {}, "t_api_ms": ms, "via": "Gemini JSON lỗi", "error": "JSON không phải dict"}
        return {"ok": True, "fields": data, "t_api_ms": ms, "via": f"Gemini ({model})" + (" +Web" if grounded_web else ""), "error": "", "raw_response": raw_text, "grounded_web": bool(grounded_web)}
    except (requests.RequestException, OSError, json.JSONDecodeError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as e:
        return {"ok": False, "fields": {}, "t_api_ms": int((time.time() - t0) * 1000), "via": "Gemini Lỗi", "error": str(e)}


def _decision_verify_for_slims(frame, api_key: str, configured_model: str, timeout: float) -> dict:
    """Verify lớp bằng Decisions API: ưu tiên Jev 1.14, fallback Decision-1."""
    for dm in _decision_model_candidates(configured_model):
        try:
            res = classify_image_with_openrouter_decision(
                frame, api_key, "mode1", None, dm, timeout, "full"
            )
            if isinstance(res, dict) and res.get("ok"):
                return res
        except (requests.RequestException, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
            _LOG.debug("Bỏ qua lỗi verify Decision model %s", dm, exc_info=True)
    return {}


def extract_slims_metadata(
    frame,
    cfg: dict | None = None,
    timeout: float = 25.0,
    grounded_web: bool = False,
) -> dict:
    """Điều phối trích xuất SLiMS theo cloud_provider đang cấu hình và tự động dự phòng sang provider còn lại."""
    conf = cfg if isinstance(cfg, dict) else load_app_config()
    provider = str(conf.get("cloud_provider") or "gemini").strip().lower()
    or_key = str(conf.get("openrouter_api_key") or "").strip()
    raw_or_mod = str(conf.get("slims_openrouter_model") or conf.get("openrouter_model") or "").strip()
    if not raw_or_mod or "decision" in raw_or_mod.lower():
        or_mod = DEFAULT_SLIMS_OPENROUTER_MODEL
    else:
        or_mod = raw_or_mod
    gm_key = str(conf.get("gemini_api_key") or "").strip()
    gm_mod = str(conf.get("gemini_model") or "").strip().replace("models/", "")
    slims_gm_mod = str(conf.get("slims_gemini_model") or "").strip().replace("models/", "")
    eff_gm_mod = slims_gm_mod or gm_mod or DEFAULT_GEMINI_MODEL

    attempts = []
    if conf.get("slims_force_openrouter") is True or provider != "gemini":
        if or_key:
            attempts.append(("openrouter", or_key, or_mod))
        if gm_key:
            attempts.append(("gemini", gm_key, eff_gm_mod))
    else:
        if gm_key:
            attempts.append(("gemini", gm_key, eff_gm_mod))
        if or_key:
            attempts.append(("openrouter", or_key, or_mod))

    fut_dec = None
    dec_pool = None
    if bool(conf.get("slims_use_decision_verify")) and or_key and frame is not None:
        dec_pool = ThreadPoolExecutor(max_workers=1)
        dec_model = str(conf.get("decision_model") or DEFAULT_DECISION_OPENROUTER_MODEL).strip() or DEFAULT_DECISION_OPENROUTER_MODEL
        fut_dec = dec_pool.submit(
            _decision_verify_for_slims,
            frame,
            or_key,
            dec_model,
            min(float(timeout or 25.0), 8.0),
        )

    last_res = {"ok": False, "fields": {}, "t_api_ms": 0, "via": "Chưa có API Key", "error": "Thiếu API Key Cloud"}
    total_timeout = max(1.0, float(timeout or 15.0))
    deadline = time.monotonic() + total_timeout
    per_provider_cap = total_timeout if len(attempts) <= 1 else min(12.0, max(2.0, total_timeout / len(attempts)))
    # Encode ảnh 1 lần cho toàn bộ chuỗi provider + retry (tránh resize/JPEG encode lặp lại)
    pre_jpeg = None
    if frame is not None and attempts:
        try:
            pre_jpeg, _, _ = extract_and_encode_roi(frame, roi_mode="full", max_dim=768, min_dim=448, jpeg_quality=80, sharpen=True)
        except (cv2.error, ValueError, TypeError, RuntimeError, AttributeError, OSError):
            pre_jpeg = None
    try:
        hedged_delay_s = float(conf.get("slims_hedged_delay_s", 2.2) or 0.0)
        use_hedging = (
            len(attempts) == 2
            and not grounded_web
            and not bool(conf.get("slims_disable_hedging"))
            and hedged_delay_s > 0.0
        )

        def _invoke_attempt(item):
            kind, key, mod = item
            rem_loc = max(0.5, min(per_provider_cap, deadline - time.monotonic()))
            if kind == "gemini":
                r = extract_slims_metadata_with_gemini(
                    frame, api_key=key, model_name=mod, timeout=rem_loc,
                    grounded_web=grounded_web, pre_encoded_jpeg=pre_jpeg,
                )
                if grounded_web and not r.get("ok"):
                    rem2 = deadline - time.monotonic()
                    if rem2 > 0.8:
                        r = extract_slims_metadata_with_gemini(
                            frame, api_key=key, model_name=mod,
                            timeout=min(max(0.8, rem2 * 0.55), rem2, per_provider_cap),
                            grounded_web=False, pre_encoded_jpeg=pre_jpeg,
                        )
                return r
            r = extract_slims_metadata_with_openrouter(
                frame, api_key=key, model_name=mod, timeout=rem_loc,
                grounded_web=grounded_web, pre_encoded_jpeg=pre_jpeg,
            )
            if grounded_web and not r.get("ok"):
                rem2 = deadline - time.monotonic()
                if rem2 > 0.8:
                    r = extract_slims_metadata_with_openrouter(
                        frame, api_key=key, model_name=mod,
                        timeout=min(max(0.8, rem2 * 0.55), rem2, per_provider_cap),
                        grounded_web=False, pre_encoded_jpeg=pre_jpeg,
                    )
            return r

        def _post_verify(res: dict) -> dict:
            if fut_dec is not None:
                try:
                    dres = fut_dec.result(timeout=1.0)
                    if isinstance(dres, dict) and dres.get("ok"):
                        d_gr = str(dres.get("grade") or "").strip()
                        d_conf = float(dres.get("confidence") or 0.0)
                        if d_gr in ("10", "11", "12") and d_conf >= 0.92:
                            flds = res["fields"]
                            v_gr = str(flds.get("lop") or "").strip()
                            v_title = str(flds.get("nhan_de") or "").strip()
                            if v_gr != d_gr:
                                is_sgk_like = bool(flds.get("la_sgk")) or bool(
                                    re.match(
                                        r"^(toan|vat\s*l[iy]|hoa\s*hoc|sinh\s*hoc|ngu\s*van|lich\s*su|dia\s*l[iy]|tieng\s*anh|tin\s*hoc|cong\s*nghe|gdcd|giao\s*duc)",
                                        core.normalize(v_title),
                                    )
                                )
                                if is_sgk_like:
                                    flds["lop"] = d_gr
                                    if v_title:
                                        if re.search(r"\b(10|11|12)\b", v_title):
                                            flds["nhan_de"] = re.sub(r"\b(10|11|12)\b", d_gr, v_title, count=1)
                                        else:
                                            flds["nhan_de"] = f"{v_title} {d_gr}".strip()
                except (TimeoutError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, OSError):
                    _LOG.debug("Bỏ qua lỗi (%s:2355)", __name__, exc_info=True)
            return res

        if use_hedging:
            from concurrent.futures import FIRST_COMPLETED, wait as _cf_wait
            hp = ThreadPoolExecutor(max_workers=2)
            try:
                f0 = hp.submit(_invoke_attempt, attempts[0])
                wait_s = max(0.05, min(hedged_delay_s, max(0.1, deadline - time.monotonic())))
                done, _ = _cf_wait({f0}, timeout=wait_s)
                if f0 in done:
                    try:
                        r0 = f0.result()
                    except (TimeoutError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
                        r0 = {"ok": False, "fields": {}, "error": str(exc)}
                    if r0.get("ok") and isinstance(r0.get("fields"), dict):
                        return _post_verify(r0)
                    last_res = r0
                    # Primary failed early -> run backup immediately
                    if (deadline - time.monotonic()) > 0.35:
                        f1 = hp.submit(_invoke_attempt, attempts[1])
                        try:
                            r1 = f1.result(timeout=max(0.5, deadline - time.monotonic()))
                        except (TimeoutError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
                            r1 = {"ok": False, "fields": {}, "error": str(exc)}
                        if r1.get("ok") and isinstance(r1.get("fields"), dict):
                            return _post_verify(r1)
                        last_res = r1
                else:
                    # Primary still running past hedged_delay_s -> fire backup in parallel!
                    f1 = hp.submit(_invoke_attempt, attempts[1])
                    pending = {f0, f1}
                    while pending and (deadline - time.monotonic()) > 0.05:
                        rem_w = max(0.05, deadline - time.monotonic())
                        done_now, pending = _cf_wait(pending, timeout=rem_w, return_when=FIRST_COMPLETED)
                        if not done_now:
                            break
                        for df in done_now:
                            try:
                                rd = df.result()
                            except (TimeoutError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
                                rd = {"ok": False, "fields": {}, "error": str(exc)}
                            if rd.get("ok") and isinstance(rd.get("fields"), dict):
                                return _post_verify(rd)
                            last_res = rd
            finally:
                hp.shutdown(wait=False)
        else:
            for item in attempts:
                rem = deadline - time.monotonic()
                if rem <= 0.35:
                    break
                res = _invoke_attempt(item)
                if res.get("ok") and isinstance(res.get("fields"), dict):
                    return _post_verify(res)
                last_res = res
    finally:
        if dec_pool is not None:
            dec_pool.shutdown(wait=False)
    return last_res


# Re-export extracted vision submodules (imported after core globals/helpers to avoid circular imports).
from booksort.vision.gemini_models import (  # noqa: E402, F401
    _is_candidate_vision_model,
    _probe_single_model,
    check_available_gemini_models,
    list_gemini_models,
)
from booksort.vision.openrouter_client import (  # noqa: E402, F401
    _build_candidate_models,
    _canonical_model_bucket,
    _classify_with_fallback_impl,
    _clear_model_cooldown,
    _extract_openrouter_text,
    _mark_model_cooldown,
    _model_cooldown_remaining,
    _split_api_keys,
    classify_image_with_openrouter,
    classify_image_with_openrouter_decision,
    reset_model_cooldowns,
)
from booksort.vision.slims_web_enrich import (  # noqa: E402, F401
    _NON_BOOK_PRICE_CTX_RE,
    _SERIES_ALIAS_MAP,
    _SLIMS_WEB_ENRICH_KEYS,
    _SLIMS_WEB_ENRICH_PROMPT,
    _detect_series_key,
    _filter_grounded_snippets,
    _is_non_book_price_context,
    _isbn_matches_publisher,
    _parse_json_dict_safe,
    _parse_price_vnd_safe,
    _sanitize_web_enrich_fields,
    _snippet_confirms_series_for_isbn,
    _valid_isbn13_chk,
    enrich_slims_with_web_search,
)
