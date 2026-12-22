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
        except Exception:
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
        except Exception:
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
        except Exception:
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
        except Exception:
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
    except Exception:
        _LOG.debug("Bỏ qua lỗi (%s:281)", __name__, exc_info=True)


def prewarm_openrouter_connection(api_key: str = "", model_name: str = "") -> None:
    """Mở sẵn kết nối HTTPS/TLS tới OpenRouter API (chỉ gửi POST làm ấm trả phí khi prewarm_cloud_on_startup=True)."""
    try:
        _GEMINI_SESSION.head(OPENROUTER_MODELS_LIST_URL, timeout=4.0)
    except Exception:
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
    except Exception:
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
            except Exception:
                data = {}
        if not parsed_json_obj:
            for candidate in reversed(re.findall(r"\{[^{}]*\}", cleaned, flags=re.S)):
                try:
                    parsed = json.loads(candidate)
                    if isinstance(parsed, dict):
                        data = parsed
                        parsed_json_obj = True
                        break
                except Exception:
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
        except Exception as e:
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
            except Exception:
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
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:947)", __name__, exc_info=True)

        elapsed_ms = int((time.time() - t_call) * 1000)
        try:
            resp_json = resp.json()
        except Exception:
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



def _split_api_keys(api_key: str) -> list[str]:
    """Tách chuỗi nhiều API key Google AI Studio (ngăn cách bởi dấu phẩy, chấm phẩy hoặc xuống dòng)."""
    return [k.strip() for k in re.split(r"[,;\n]+", str(api_key or "")) if k.strip()]


def _canonical_model_bucket(model_name: str) -> str:
    """Chuẩn hóa tên model về nhóm hạn mức RPM chung (vd: gemini-flash-lite-latest ~ gemini-3.5-flash-lite)."""
    m = str(model_name or "").strip().lower()
    if m.startswith("models/"):
        m = m[len("models/"):].strip()
    if m == "gemini-flash-lite-latest":
        return "gemini-3.5-flash-lite"
    return m


def reset_model_cooldowns() -> None:
    """Xóa toàn bộ bộ nhớ cooldown của các model Gemini."""
    with _MODEL_COOLDOWN_LOCK:
        _MODEL_COOLDOWN_UNTIL.clear()


def _model_cooldown_remaining(api_key: str, model_name: str, now: float = None) -> float:
    t_now = time.monotonic() if now is None else float(now)
    bkey = (str(api_key or "").strip(), _canonical_model_bucket(model_name))
    with _MODEL_COOLDOWN_LOCK:
        until = float(_MODEL_COOLDOWN_UNTIL.get(bkey, 0.0) or 0.0)
        if until <= t_now:
            if bkey in _MODEL_COOLDOWN_UNTIL:
                del _MODEL_COOLDOWN_UNTIL[bkey]
            return 0.0
        return until - t_now


def _mark_model_cooldown(api_key: str, model_name: str, sec: float, now: float = None) -> None:
    t_now = time.monotonic() if now is None else float(now)
    bkey = (str(api_key or "").strip(), _canonical_model_bucket(model_name))
    expiry = t_now + max(1.0, float(sec))
    with _MODEL_COOLDOWN_LOCK:
        prev = float(_MODEL_COOLDOWN_UNTIL.get(bkey, 0.0) or 0.0)
        _MODEL_COOLDOWN_UNTIL[bkey] = max(prev, expiry)


def _clear_model_cooldown(api_key: str, model_name: str) -> None:
    bkey = (str(api_key or "").strip(), _canonical_model_bucket(model_name))
    with _MODEL_COOLDOWN_LOCK:
        _MODEL_COOLDOWN_UNTIL.pop(bkey, None)


def _extract_openrouter_text(resp_json: dict) -> tuple[str, str]:
    """Trích xuất text từ payload JSON phản hồi chuẩn OpenAI/OpenRouter chat/completions."""
    if not isinstance(resp_json, dict):
        return "", "Phản hồi JSON không hợp lệ"
    if "error" in resp_json and resp_json["error"]:
        err_val = resp_json["error"]
        msg = (err_val.get("message") or str(err_val)) if isinstance(err_val, dict) else str(err_val)
        return "", msg
    choices = resp_json.get("choices")
    if not isinstance(choices, list) or not choices:
        return "", "OpenRouter trả về choices rỗng"
    c0 = choices[0] if isinstance(choices[0], dict) else {}
    msg_obj = c0.get("message") if isinstance(c0.get("message"), dict) else {}
    content = msg_obj.get("content")
    if isinstance(content, list):
        parts = [
            str(p.get("text", ""))
            for p in content
            if isinstance(p, dict) and p.get("type") in ("text", "output_text", None) and "text" in p
        ]
        joined = "\n".join(t for t in parts if t).strip()
    else:
        joined = str(content or "").strip()
    if not joined:
        return "", f"Phản hồi OpenRouter rỗng (finish_reason={c0.get('finish_reason', 'UNKNOWN')})"
    return joined, ""


def _build_candidate_models(primary_model: str, pool=None) -> list[str]:
    """Tạo danh sách xoay vòng gồm model chính + bể dự phòng, loại bỏ các bí danh trùng bucket RPM."""
    fallback = MODEL_FALLBACK_POOL if pool is None else pool
    primary = str(primary_model or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    seen_buckets = {_canonical_model_bucket(primary)}
    out = [primary]
    for m in fallback:
        bk = _canonical_model_bucket(m)
        if bk not in seen_buckets:
            seen_buckets.add(bk)
            out.append(m)
    return out



def _classify_with_fallback_impl(
    keys: list[str],
    primary_model: str,
    timeout_s: float,
    call_once_fn,
    fallback_pool=None,
    default_bin: str = "PASS",
) -> dict:
    """Xoay vòng tự động qua bể model & bỏ qua tức thì model đang cooldown RPM (429/503/402/timeout)."""
    candidates = _build_candidate_models(primary_model, pool=fallback_pool)
    t_start = time.perf_counter()
    budget_s = max(1.5, float(timeout_s))
    deadline = t_start + budget_s
    if fallback_pool is OPENROUTER_FALLBACK_POOL:
        per_call_cap = 3.5
        primary_cap = 2.8 if len(candidates) > 1 else 3.5
    elif budget_s >= 6.0:
        per_call_cap = 3.5
        primary_cap = 3.5
    elif budget_s >= 5.5:
        per_call_cap = 3.2
        primary_cap = 3.2
    else:
        per_call_cap = 2.5
        primary_cap = 2.5
    primary_to = min(budget_s, primary_cap) if budget_s >= 4.0 else budget_s

    attempts = 0
    last_res = None
    soonest_rem = None

    for cur_model in candidates:
        now_m = time.monotonic()
        active_keys = []
        for k in keys:
            cd = _model_cooldown_remaining(k, cur_model, now=now_m)
            if cd > 0.0:
                soonest_rem = cd if soonest_rem is None else min(soonest_rem, cd)
            else:
                active_keys.append(k)
        if not active_keys:
            continue

        for k in active_keys:
            rem = deadline - time.perf_counter()
            if attempts > 0 and rem < 1.2:
                return last_res
            call_to = min(primary_to if attempts == 0 else per_call_cap, max(0.5, rem))
            attempts += 1
            res = call_once_fn(k, cur_model, call_to)
            last_res = res
            if res.get("ok"):
                _clear_model_cooldown(k, cur_model)
                return res

            status = int(res.get("status", 0) or 0)
            dcode = str(res.get("debug_code") or "")
            if status == 429:
                _mark_model_cooldown(k, cur_model, 60.0)
                continue
            if status == 503:
                _mark_model_cooldown(k, cur_model, 90.0)
                break
            if status in (401, 402):
                # Lỗi khóa hoặc hết credit toàn tài khoản: ngắn mạch ngay để không đốt thêm request.
                _mark_model_cooldown(k, cur_model, 300.0)
                return last_res
            if status == 404:
                _mark_model_cooldown(k, cur_model, 300.0)
                break
            if status == 400:
                _mark_model_cooldown(k, cur_model, 180.0)
                break
            if dcode == "ERR_GEMINI_TIMEOUT":
                _mark_model_cooldown(k, cur_model, 15.0)
                break
            return last_res

    if last_res is not None:
        return last_res

    wait_s = max(1, int(round(soonest_rem or 60.0)))
    prov_lbl = "OpenRouter" if (fallback_pool is OPENROUTER_FALLBACK_POOL) else "Gemini"
    return {
        "ok": False,
        "bin": default_bin,
        "title": "",
        "category": "",
        "subject": "",
        "grade": "",
        "confidence": 0.0,
        "via": f"{prov_lbl} tạm nghỉ RPM ({wait_s}s)",
        "error": f"Tất cả model {prov_lbl} đang tạm nghỉ hạn mức RPM (tự hồi sau ~{wait_s}s)",
        "debug_code": "ERR_GEMINI_HTTP_429",
        "status": 429,
        "crop": None,
        "box": None,
        "t_api_ms": 0,
        "raw_response": "",
    }


def classify_image_with_openrouter_decision(
    frame,
    api_key: str,
    mode_key: str = "mode1",
    custom_rules: dict = None,
    model_name: str = DEFAULT_DECISION_OPENROUTER_MODEL,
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
    Phân loại sách siêu nhanh trên băng tải bằng OpenRouter Decisions API (`google/gemini-decision-1`):
    0 output tokens, trả xác suất chuẩn hóa cho từng tiêu chí và ánh xạ về '1R'/'2R'/'PASS'/'REJECT'/'EMPTY'/'STOP'.
    """
    t0 = time.time()
    keys = _split_api_keys(api_key or "")
    if not keys:
        return {
            "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
            "confidence": 0.0, "via": "Thiếu OpenRouter Key", "error": "Chưa nhập OpenRouter API Key",
            "crop": None, "box": None, "t_api_ms": 0, "raw_response": "",
        }
    key = keys[0]
    model = (model_name or DEFAULT_DECISION_OPENROUTER_MODEL).strip() or DEFAULT_DECISION_OPENROUTER_MODEL

    jpeg_bytes, crop, box = extract_and_encode_roi(
        frame,
        roi_mode=roi_mode,
        custom_roi=custom_roi,
        max_dim=640,
        jpeg_quality=82,
        scan_zone=scan_zone,
        zone_frac=zone_frac,
    )
    if not jpeg_bytes:
        return {
            "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
            "confidence": 0.0, "via": "Không có ảnh", "error": "Không trích xuất được ảnh ROI từ camera",
            "crop": crop, "box": box, "t_api_ms": int((time.time() - t0) * 1000), "raw_response": "",
        }

    b64_jpeg = base64.b64encode(jpeg_bytes).decode("ascii")
    questions: dict[str, dict] = {
        "is_empty": {
            "type": "noul",
            "instructions": "Is the conveyor scan zone completely empty with no book and no object on it?",
        },
        "is_book": {
            "type": "noul",
            "instructions": "Is the main object in the scan zone a book, textbook, workbook, comic, or printed volume (not a hand, tool, phone, bottle, or non-book item)?",
        },
        "grade": {
            "type": "choice",
            "instructions": "Which school grade is printed on this book cover?",
            "criteria": {
                "10": "Grade 10 (Lớp 10)",
                "11": "Grade 11 (Lớp 11)",
                "12": "Grade 12 (Lớp 12)",
                "other": "Other grades (1-9) or not a grade-specific school book (novel, comic, general book)",
            },
        },
        "subject": {
            "type": "choice",
            "instructions": "Which subject or book category does this book belong to?",
            "criteria": {
                "Toán": "Mathematics (Toán, Đại số, Hình học)",
                "Ngữ Văn": "Literature / Vietnamese (Ngữ văn)",
                "Tiếng Anh": "English (Tiếng Anh, Global Success)",
                "Vật Lí": "Physics (Vật lí / Vật lý)",
                "Hóa Học": "Chemistry (Hóa học)",
                "Sinh Học": "Biology (Sinh học)",
                "Lịch Sử": "History (Lịch sử)",
                "Địa Lí": "Geography (Địa lí / Địa lý)",
                "GDKT & PL": "Economics & Law Education (Giáo dục kinh tế và pháp luật)",
                "Tin Học": "Informatics / Computer Science (Tin học)",
                "Công Nghệ": "Technology (Công nghệ)",
                "GDQP & AN": "National Defense & Security Education (Giáo dục quốc phòng và an ninh)",
                "HĐTN & HN": "Experiential Activities & Career Guidance (Hoạt động trải nghiệm, hướng nghiệp)",
                "GD Thể Chất": "Physical Education (Giáo dục thể chất)",
                "Khác & Truyện": "Comics, novels, skills, foreign language other than English, or general books",
            },
        },
        "book_type": {
            "type": "choice",
            "instructions": "What exact edition/type is printed on the book cover?",
            "criteria": {
                "sgk": "Standard Vietnamese textbook (Sách giáo khoa / SGK, NOT Chuyên đề and NOT Bài tập)",
                "chuyen_de": "Special Topics textbook (Chuyên đề học tập printed on cover)",
                "sbt": "Workbook / Exercise book (Sách bài tập / Bài tập / SBT printed on cover)",
                "sgv": "Teacher's guide (Sách giáo viên / SGV printed on cover)",
                "other": "Novel, comic, manga, story, reference book, or non-textbook volume",
            },
        },
        "volume": {
            "type": "choice",
            "instructions": "Which volume number (Tập) is printed on the cover, if any?",
            "criteria": {
                "tap1": "Volume 1 (Tập 1 / Tập một / Tập I)",
                "tap2": "Volume 2 (Tập 2 / Tập hai / Tập II)",
                "none": "No volume number printed on cover",
            },
        },
        "series": {
            "type": "choice",
            "instructions": "Which textbook publisher series logo/name is printed on the cover, if any?",
            "criteria": {
                "kntt": "Kết nối tri thức với cuộc sống",
                "ctst": "Chân trời sáng tạo",
                "cd": "Cánh diều",
                "none": "Not one of the 3 textbook series above or unclear",
            },
        },
        "track": {
            "type": "choice",
            "instructions": "Which specific specialization, sub-track, or English textbook series is printed on the cover, if any?",
            "criteria": {
                "tin_ung_dung": "Định hướng Tin học ứng dụng (Applied Informatics printed on Tin học cover)",
                "khmt": "Định hướng Khoa học máy tính (Computer Science / KHMT printed on Tin học cover)",
                "cn_thiet_ke": "Thiết kế và Công nghệ (printed on Công nghệ 10 cover)",
                "cn_trong_trot": "Công nghệ trồng trọt (printed on Công nghệ 10 cover)",
                "cn_co_khi": "Công nghệ cơ khí (printed on Công nghệ 11 cover)",
                "cn_chan_nuoi": "Công nghệ chăn nuôi (printed on Công nghệ 11 cover)",
                "cn_dien_tu": "Công nghệ điện - điện tử (printed on Công nghệ 12 cover)",
                "cn_lam_thuy": "Công nghệ lâm nghiệp - thủy sản (printed on Công nghệ 12 cover)",
                "en_global_success": "Tiếng Anh Global Success",
                "en_friends_global": "Tiếng Anh Friends Global",
                "en_ilearn": "Tiếng Anh i-Learn Smart World",
                "en_bright": "Tiếng Anh Bright",
                "none": "No sub-track / specialization printed on cover or not applicable",
            },
        },
        "publisher_group": {
            "type": "choice",
            "instructions": "Which publisher or publishing group is printed on the cover?",
            "criteria": {
                "nxbgd": "NXB Giáo dục Việt Nam (Vietnam Education Publishing House)",
                "nxbdhsp": "NXB Đại học Sư phạm / NXB Đại học Quốc gia (Cánh diều / reference)",
                "nxb_tre_kd": "NXB Kim Đồng or NXB Trẻ (comics, manga, youth literature)",
                "nxb_vanhoc": "NXB Văn Học / NXB Hội Nhà Văn / Nhã Nam / NXB Tổng hợp TP.HCM",
                "foreign": "Foreign/international publisher (Penguin, Vintage, Cambridge, Oxford, etc.)",
                "other": "Other publisher or not visible on cover",
            },
        },
        "language": {
            "type": "choice",
            "instructions": "What is the primary language printed on the book cover?",
            "criteria": {
                "vi": "Vietnamese (Tiếng Việt)",
                "en": "English (Tiếng Anh)",
                "other": "Other language (Japanese, Chinese, French, Korean, etc.)",
            },
        },
    }

    if mode_key == "mode3":
        cr = custom_rules if isinstance(custom_rules, dict) else core.DEFAULT_CUSTOM_RULES
        b1n = str(cr.get("bin1_name") or "Ngăn 1").strip()
        b1d = str(cr.get("bin1_desc") or "").strip()
        b2n = str(cr.get("bin2_name") or "Ngăn 2").strip()
        b2d = str(cr.get("bin2_desc") or "").strip()
        b3n = str(cr.get("bin3_name") or "Ngăn 3").strip()
        b3d = str(cr.get("bin3_desc") or "").strip()
        ep = str(cr.get("extra_prompt") or "").strip()
        ep_note = f" Extra rule: {ep}" if ep else ""
        questions["route"] = {
            "type": "choice",
            "instructions": f"Decide which conveyor bin/action this item should take based on user rules.{ep_note}",
            "criteria": {
                "1R": f"Bin 1 ({b1n}): {b1d or b1n}",
                "2R": f"Bin 2 ({b2n}): {b2d or b2n}",
                "PASS": f"Bin 3 ({b3n}): {b3d or b3n}",
                "REJECT": "Reject / reverse conveyor if item violates rules, is excluded, or is a non-book item meant to be rejected",
                "STOP": "Stop conveyor immediately only if extra rules explicitly require stopping for this object",
            },
        }

    payload = {
        "model": model,
        "state": [{"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_jpeg}"}}],
        "questions": questions,
    }
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://booksort.local",
        "X-Title": "BookSort AI",
    }
    sender = post_fn or _GEMINI_SESSION.post
    try:
        resp = sender(OPENROUTER_DECISIONS_URL, headers=headers, json=payload, timeout=float(timeout or DEFAULT_GEMINI_TIMEOUT))
        ms = int((time.time() - t0) * 1000)
        status = int(getattr(resp, "status_code", 500) or 500)
        if status >= 400:
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": f"Decision HTTP {status}", "error": f"HTTP {status}",
                "crop": crop, "box": box, "t_api_ms": ms, "raw_response": getattr(resp, "text", "")[:300],
            }
        rj = resp.json() if hasattr(resp, "json") else {}
        ans = rj.get("answers") or {}
        if not isinstance(ans, dict) or not ans:
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "Decision rỗng", "error": "Không có answers",
                "crop": crop, "box": box, "t_api_ms": ms, "raw_response": json.dumps(rj, ensure_ascii=False)[:300],
            }

        is_book_obj = ans.get("is_book")
        if not isinstance(is_book_obj, dict) or "noul" not in is_book_obj or not isinstance(is_book_obj.get("noul"), (int, float)):
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "Decision thiếu is_book",
                "error": "Thiếu trường khóa đầu ra bắt buộc: is_book.noul",
                "crop": crop, "box": box, "t_api_ms": ms, "raw_response": json.dumps(ans, ensure_ascii=False)[:300],
            }
        is_empty_obj = ans.get("is_empty") if isinstance(ans.get("is_empty"), dict) else {}
        p_empty = float(is_empty_obj.get("noul")) if isinstance(is_empty_obj.get("noul"), (int, float)) else 0.0
        p_book = float(is_book_obj["noul"])
        # Khóa đầu ra theo từng mode: chỉ bắt buộc trường mà mode thực sự dùng.
        # Mode 1/4 chỉ cần grade; mode 2/5 cần subject; mode 6 cần cả hai; mode 3 cần route.
        required_dec_keys = []
        if mode_key in ("mode1", "mode4", "mode6"):
            required_dec_keys.append("grade")
        if mode_key in ("mode2", "mode5", "mode6"):
            required_dec_keys.append("subject")
        if mode_key == "mode3":
            required_dec_keys.append("route")
        if p_empty < 0.65 and p_book >= 0.40:
            missing_dec = [rk for rk in required_dec_keys if not isinstance(ans.get(rk), dict) or not str((ans.get(rk) or {}).get("choice") or "").strip()]
            if missing_dec:
                return {
                    "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                    "confidence": 0.0, "via": "Decision thiếu trường cơ bản",
                    "error": f"Thiếu trường khóa đầu ra: {', '.join(missing_dec)}",
                    "crop": crop, "box": box, "t_api_ms": ms, "raw_response": json.dumps(ans, ensure_ascii=False)[:300],
                }
        gr_ans = ans.get("grade") or {}
        sb_ans = ans.get("subject") or {}
        bt_ans = ans.get("book_type") or {}
        vol_ans = ans.get("volume") or {}
        ser_ans = ans.get("series") or {}
        tr_ans = ans.get("track") or {}
        pub_ans = ans.get("publisher_group") or {}
        lang_ans = ans.get("language") or {}
        grade_val = str(gr_ans.get("choice") or "other").strip()
        subj_val = str(sb_ans.get("choice") or "Khác & Truyện").strip()
        grade_lbl = "Khác" if grade_val == "other" else grade_val
        conf_gr = float(gr_ans.get("confidence") or 0.0)
        conf_sb = float(sb_ans.get("confidence") or 0.0)
        book_type = str(bt_ans.get("choice") or "").strip().lower()
        conf_bt = float(bt_ans.get("confidence") or 0.0)
        vol_val = str(vol_ans.get("choice") or "none").strip().lower()
        conf_vol = float(vol_ans.get("confidence") or 0.0)
        ser_val = str(ser_ans.get("choice") or "none").strip().lower()
        conf_ser = float(ser_ans.get("confidence") or 0.0)
        track_val = str(tr_ans.get("choice") or "none").strip().lower()
        conf_tr = float(tr_ans.get("confidence") or 0.0)
        pub_grp = str(pub_ans.get("choice") or "other").strip().lower()
        conf_pub = float(pub_ans.get("confidence") or 0.0)
        lang_val = str(lang_ans.get("choice") or "vi").strip().lower()
        conf_lang = float(lang_ans.get("confidence") or 0.0)
        conf_rt = float((ans.get("route") or {}).get("confidence") or 0.0)

        # Ngưỡng tự tin: không định tuyến/bác bỏ theo Decision khi bằng chứng quá yếu.
        if p_empty < 0.65 and p_book >= 0.40:
            min_conf = DECISION_MIN_CONFIDENCE
            low_fields = []
            if mode_key in ("mode1", "mode4", "mode6") and conf_gr < min_conf:
                low_fields.append(f"grade={grade_val}({conf_gr:.2f})")
            if mode_key in ("mode2", "mode5", "mode6") and conf_sb < min_conf:
                low_fields.append(f"subject={subj_val}({conf_sb:.2f})")
            if mode_key == "mode3" and conf_rt < min_conf:
                low_fields.append(f"route({conf_rt:.2f})")
            if low_fields:
                return {
                    "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                    "confidence": 0.0, "via": "Decision chưa đủ tự tin",
                    "error": f"Decision confidence dưới ngưỡng {min_conf:.2f}: {', '.join(low_fields)}",
                    "crop": crop, "box": box, "t_api_ms": ms, "raw_response": json.dumps(ans, ensure_ascii=False)[:300],
                }

        track_label = ""
        publisher_label = ""
        lookup_query = ""
        needs_title_ocr = False

        if p_empty >= 0.65:
            out_bin = EMPTY_BIN
            conf = p_empty
            disp_title = ""
        elif p_book < 0.40:
            if mode_key == "mode3" and str((ans.get("route") or {}).get("choice") or "").upper() == STOP_BIN:
                out_bin = STOP_BIN
                conf = float((ans.get("route") or {}).get("confidence") or (1.0 - p_book))
            else:
                out_bin = REJECT_BIN
                conf = 1.0 - p_book
            disp_title = "Vật lạ (không phải sách)"
        else:
            base_name = subj_val if grade_lbl == "Khác" else f"{subj_val} {grade_lbl}".strip()
            disp_title = base_name
            if (grade_lbl != "Khác" or subj_val != "Khác & Truyện") and conf_bt >= 0.45:
                if book_type == "chuyen_de":
                    disp_title = f"Chuyên đề học tập {base_name}"
                elif book_type == "sbt":
                    disp_title = f"Bài tập {base_name}"
                elif book_type == "sgv":
                    disp_title = f"Sách giáo viên {base_name}"

            # Guard track theo đúng môn học để tránh ghép nhầm sang môn khác
            if conf_tr >= 0.50 and track_val != "none":
                if subj_val == "Tin Học" and track_val in ("tin_ung_dung", "khmt"):
                    track_label = {
                        "tin_ung_dung": "Định hướng Tin học ứng dụng",
                        "khmt": "Định hướng Khoa học máy tính",
                    }[track_val]
                elif subj_val == "Công Nghệ" and track_val.startswith("cn_"):
                    track_label = {
                        "cn_thiet_ke": "Thiết kế và Công nghệ",
                        "cn_trong_trot": "Công nghệ trồng trọt",
                        "cn_co_khi": "Công nghệ cơ khí",
                        "cn_chan_nuoi": "Công nghệ chăn nuôi",
                        "cn_dien_tu": "Công nghệ điện - điện tử",
                        "cn_lam_thuy": "Công nghệ lâm nghiệp - thủy sản",
                    }.get(track_val, "")
                elif subj_val == "Tiếng Anh" and track_val.startswith("en_"):
                    track_label = {
                        "en_global_success": "Global Success",
                        "en_friends_global": "Friends Global",
                        "en_ilearn": "i-Learn Smart World",
                        "en_bright": "Bright",
                    }.get(track_val, "")
            if track_label:
                disp_title = f"{disp_title} - {track_label}"

            if conf_vol >= 0.55:
                if vol_val == "tap1":
                    disp_title = f"{disp_title} - Tập 1"
                elif vol_val == "tap2":
                    disp_title = f"{disp_title} - Tập 2"
            if conf_ser >= 0.55:
                ser_lbl = {"kntt": "Kết nối tri thức", "ctst": "Chân trời sáng tạo", "cd": "Cánh diều"}.get(ser_val, "")
                if ser_lbl:
                    disp_title = f"{disp_title} ({ser_lbl})"

            if conf_pub >= 0.55:
                publisher_label = {
                    "nxbgd": "NXB Giáo dục Việt Nam",
                    "nxbdhsp": "NXB Đại học Sư phạm",
                    "nxb_tre_kd": "NXB Kim Đồng",
                    "nxb_vanhoc": "NXB Văn Học",
                }.get(pub_grp, "")

            needs_title_ocr = (subj_val == "Khác & Truyện")
            clean_q = re.sub(r"[()]", " ", disp_title)
            if publisher_label and publisher_label.lower() not in clean_q.lower():
                clean_q = f"{clean_q} {publisher_label}"
            lookup_query = re.sub(r"\s+", " ", clean_q).strip()
            if mode_key == "mode1":
                out_bin = {"10": "1R", "11": "2R", "12": "PASS"}.get(grade_val, REJECT_BIN)
                conf = conf_gr
            elif mode_key == "mode3":
                rt_ans = ans.get("route") or {}
                cand_bin = str(rt_ans.get("choice") or default_bin).upper()
                out_bin = cand_bin if cand_bin in (VALID_BINS + (REJECT_BIN, STOP_BIN)) else default_bin
                conf = float(rt_ans.get("confidence") or conf_sb)
            elif mode_key == "mode6":
                res_m6 = core.evaluate_mode6_decision(
                    subject=subj_val,
                    grade=grade_lbl,
                    raw_text=disp_title,
                    class_rules=class_rules,
                )
                out_bin = res_m6[0] if res_m6 else REJECT_BIN
                conf = min(conf_gr, conf_sb)
            elif mode_key == "mode2":
                nat_subjs = {"Toán", "Vật Lí", "Hóa Học", "Sinh Học", "Tin Học", "Công Nghệ"}
                soc_subjs = {"Ngữ Văn", "Lịch Sử", "Địa Lí", "GDKT & PL", "Tiếng Anh", "GDQP & AN", "HĐTN & HN", "GD Thể Chất"}
                if subj_val in nat_subjs:
                    out_bin = "1R"
                elif subj_val in soc_subjs:
                    out_bin = "2R"
                else:
                    out_bin = "PASS"
                conf = conf_sb
            elif mode_key == "mode4":
                out_bin = {"10": "1R", "11": "2R"}.get(grade_val, "PASS")
                conf = conf_gr
            elif mode_key == "mode5":
                res_m5 = core.fast_rule_2servo(disp_title, "mode5", subject_rules=subject_rules)
                out_bin = res_m5[0] if res_m5 else REJECT_BIN
                conf = conf_sb
            else:
                out_bin = default_bin
                conf = conf_sb

        return {
            "ok": True,
            "bin": out_bin,
            "title": disp_title,
            "category": subj_val,
            "subject": subj_val,
            "grade": grade_lbl,
            "book_type": book_type,
            "volume": vol_val,
            "series": ser_val,
            "track": track_val if track_label else "none",
            "publisher": publisher_label,
            "language": lang_val if conf_lang >= 0.45 else "vi",
            "lookup_query": lookup_query,
            "search_meta": {
                "subject": subj_val,
                "grade": grade_lbl,
                "book_type": book_type,
                "volume": vol_val,
                "series": ser_val,
                "track": track_val if track_label else "none",
                "track_label": track_label,
                "publisher": publisher_label,
                "language": lang_val if conf_lang >= 0.45 else "vi",
                "needs_title_ocr": needs_title_ocr,
            },
            "output_locked": True,
            "confidence": round(float(conf or 0.0), 4),
            "via": f"OpenRouter Decision ({model})",
            "error": "",
            "crop": crop,
            "box": box,
            "t_api_ms": ms,
            "raw_response": json.dumps(ans, ensure_ascii=False)[:400],
        }
    except Exception as e:
        return {
            "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
            "confidence": 0.0, "via": "Decision Lỗi", "error": str(e),
            "crop": crop, "box": box, "t_api_ms": int((time.time() - t0) * 1000), "raw_response": "",
        }


def classify_image_with_openrouter(
    frame,
    api_key: str,
    mode_key: str = "mode1",
    custom_rules: dict = None,
    model_name: str = DEFAULT_OPENROUTER_MODEL,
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
    Chụp vùng ROI từ frame, mã hóa JPEG/Base64 và gọi OpenRouter Vision API (Qwen 3.7 Flash, Gemini, Gemma 4...).
    Tự động tắt reasoning để phản hồi nhanh & xoay vòng model dự phòng khi gặp 429/503/402.
    """
    t0 = time.time()
    key = (api_key or "").strip()
    model = (model_name or DEFAULT_OPENROUTER_MODEL).strip() or DEFAULT_OPENROUTER_MODEL
    if mode_key == "mode3" and _is_decision_model(model):
        # Mode 3 (Tùy chỉnh AI) cần hiểu ngữ nghĩa/màu bìa/NXB chi tiết -> luôn dùng Gemma 4 26B A4B thay cho Decision
        model = DEFAULT_MODE3_OPENROUTER_MODEL
    if _is_decision_model(model):
        last_dec = None
        dec_keys = _split_api_keys(key)
        for dk in (dec_keys or [key]):
            for dec_model in _decision_model_candidates(model):
                if _model_cooldown_remaining(dk, dec_model) > 0:
                    continue
                dec_res = classify_image_with_openrouter_decision(
                    frame=frame,
                    api_key=dk,
                    mode_key=mode_key,
                    custom_rules=custom_rules,
                    model_name=dec_model,
                    timeout=timeout,
                    roi_mode=roi_mode,
                    custom_roi=custom_roi,
                    default_bin=default_bin,
                    post_fn=post_fn,
                    scan_zone=scan_zone,
                    zone_frac=zone_frac,
                    subject_rules=subject_rules,
                    class_rules=class_rules,
                )
                if dec_res.get("ok"):
                    _clear_model_cooldown(dk, dec_model)
                    return dec_res
                d_status = int(dec_res.get("status", 0) or 0)
                if d_status in (401, 402):
                    _mark_model_cooldown(dk, dec_model, 300.0)
                    return dec_res
                if d_status in (429, 503):
                    _mark_model_cooldown(dk, dec_model, 60.0)
                last_dec = dec_res
        if last_dec is not None and not last_dec.get("ok"):
            return last_dec
        return {
            "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
            "confidence": 0.0, "via": "Decision tạm nghỉ", "error": "Các Decision model đang trong thời gian chờ cooldown",
            "crop": None, "box": None, "t_api_ms": 0, "raw_response": "",
        }
    try:
        timeout_s = float(timeout)
        if not math.isfinite(timeout_s):
            timeout_s = DEFAULT_GEMINI_TIMEOUT
        timeout_s = min(120.0, max(1.0, timeout_s))
    except (TypeError, ValueError):
        timeout_s = DEFAULT_GEMINI_TIMEOUT

    if not key:
        return {
            "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
            "confidence": 0.0, "via": "Thiếu OpenRouter Key", "error": "Chưa nhập OpenRouter API Key",
            "crop": None, "box": None, "t_api_ms": 0, "raw_response": "",
        }

    is_qwen4 = "qwen4" in model.lower()
    jpeg_bytes, crop, box = extract_and_encode_roi(
        frame,
        roi_mode=roi_mode,
        custom_roi=custom_roi,
        max_dim=896 if is_qwen4 else (768 if mode_key == "mode3" else 576),
        jpeg_quality=88 if is_qwen4 else 82,
        scan_zone=scan_zone,
        zone_frac=zone_frac,
        min_dim=512 if is_qwen4 else 0,
        sharpen=is_qwen4,
    )
    if not jpeg_bytes:
        return {
            "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
            "confidence": 0.0, "via": "Không có ảnh", "error": "Không trích xuất được ảnh ROI từ camera",
            "crop": crop, "box": box, "t_api_ms": int((time.time() - t0) * 1000), "raw_response": "",
        }

    prompt = build_gemini_vision_prompt(mode_key=mode_key, custom_rules=custom_rules, subject_rules=subject_rules, class_rules=class_rules)
    b64_jpeg = base64.b64encode(jpeg_bytes).decode("ascii")
    img_url_obj = {"url": f"data:image/jpeg;base64,{b64_jpeg}"}
    if is_qwen4:
        img_url_obj["detail"] = "high"
        messages = [
            {"role": "system", "content": prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Phân loại ảnh bìa sách này theo quy tắc trên và trả về đúng 1 JSON."},
                    {"type": "image_url", "image_url": img_url_obj},
                ],
            },
        ]
    else:
        messages = [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": img_url_obj},
            ],
        }]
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
        headers = {
            "Authorization": f"Bearer {cur_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://booksort.local",
            "X-Title": "BookSort AI",
        }
        low_m = cur_model.lower()
        provider_cfg = {}
        if low_m != "openrouter/free":
            provider_cfg = {
                "sort": "latency",
                "require_parameters": True,
                "allow_fallbacks": True,
            }
            # Tránh bản nén int4/fp4 (dễ nhìn nhầm dấu tiếng Việt / số lớp nhỏ) với Gemma 4 và Qwen 4 trả phí
            if "gemma-4" in low_m and ":free" not in low_m:
                provider_cfg["quantizations"] = ["bf16", "fp8"]
            elif "qwen4" in low_m and ":free" not in low_m:
                provider_cfg["quantizations"] = ["fp8"]
                provider_cfg["order"] = ["primeintellect/fp8", "primeintellect/flex", "akashml/fp8"]

        cur_max_tokens = 128 if "qwen4" in low_m else 256
        payload = {
            "model": cur_model,
            "temperature": 0.0,
            "max_tokens": cur_max_tokens,
            "reasoning": {"effort": "none"},
            "response_format": OPENROUTER_LOCKED_RESPONSE_FORMAT,
            "messages": messages,
        }
        if provider_cfg:
            payload["provider"] = provider_cfg
        try:
            resp = sender(OPENROUTER_API_URL, headers=headers, json=payload, timeout=cur_timeout)
        except (requests.exceptions.Timeout, TimeoutError) as e:
            err_line = dbglog.log_debug_error("ERR_GEMINI_TIMEOUT", f"Hết thời gian chờ OpenRouter ({cur_timeout:.1f}s)", model=cur_model, err=e)
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "OpenRouter Timeout", "error": err_line,
                "debug_code": "ERR_GEMINI_TIMEOUT", "status": 0,
                "crop": crop, "box": box, "t_api_ms": int((time.time() - t_call) * 1000), "raw_response": "",
            }
        except (requests.exceptions.RequestException, OSError) as e:
            err_line = dbglog.log_debug_error("ERR_GEMINI_NET", "Lỗi kết nối mạng tới OpenRouter API", model=cur_model, err=e)
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "OpenRouter Lỗi mạng", "error": err_line,
                "debug_code": "ERR_GEMINI_NET", "status": 0,
                "crop": crop, "box": box, "t_api_ms": int((time.time() - t_call) * 1000), "raw_response": "",
            }
        except Exception as e:
            err_line = dbglog.log_debug_error("ERR_GEMINI_UNKNOWN", "Lỗi ngoại lệ khi gọi OpenRouter API", model=cur_model, err=e)
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "OpenRouter Lỗi", "error": err_line,
                "debug_code": "ERR_GEMINI_UNKNOWN", "status": 0,
                "crop": crop, "box": box, "t_api_ms": int((time.time() - t_call) * 1000), "raw_response": "",
            }

        try:
            raw_status = getattr(resp, "status_code", 500)
            status_code = int(raw_status) if raw_status is not None else 500
        except (TypeError, ValueError):
            status_code = 500

        if status_code in (400, 404):
            try:
                err_txt = str((resp.json() or {}).get("error", {}).get("message", "") or getattr(resp, "text", ""))
            except Exception:
                err_txt = str(getattr(resp, "text", "") or "")
            err_low = err_txt.lower()
            schema_unsupported = (
                status_code == 400
                and "reasoning" not in err_low
                and any(k in err_low for k in ("json_schema", "schema", "structured"))
            )
            need_param_retry = (
                ("reasoning" in err_low or "response_format" in err_low)
                and status_code == 400
                and not schema_unsupported
            )
            need_prov_retry = ("provider" in payload) and (
                "provider" in err_low or "quantization" in err_low or "no endpoints" in err_low or "no allowed providers" in err_low
            )
            if need_param_retry or need_prov_retry or schema_unsupported:
                fallback_payload = {
                    "model": cur_model,
                    "temperature": 0.0,
                    "max_tokens": cur_max_tokens,
                    "messages": messages,
                }
                if schema_unsupported or not need_param_retry:
                    fallback_payload["reasoning"] = {"effort": "none"}
                    fallback_payload["response_format"] = {"type": "json_object"}
                try:
                    rem_t = cur_timeout - (time.time() - t_call)
                    if rem_t >= 0.8:
                        resp = sender(OPENROUTER_API_URL, headers=headers, json=fallback_payload, timeout=max(0.8, rem_t))
                        raw_status = getattr(resp, "status_code", 500)
                        status_code = int(raw_status) if raw_status is not None else 500
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:1822)", __name__, exc_info=True)

        elapsed_ms = int((time.time() - t_call) * 1000)
        try:
            resp_json = resp.json()
        except Exception:
            resp_json = None

        if status_code >= 400:
            err_msg = f"HTTP {status_code}"
            if isinstance(resp_json, dict) and isinstance(resp_json.get("error"), dict):
                err_msg = f"HTTP {status_code}: {resp_json['error'].get('message', err_msg)}"
            elif getattr(resp, "text", ""):
                err_msg = f"HTTP {status_code}: {resp.text[:160]}"
            hint = (
                "Hết credit OpenRouter (nạp tối thiểu $5 hoặc đổi model :free)" if status_code == 402
                else ("Hết quota / giới hạn tần suất (RPM)" if status_code == 429
                else ("Server quá tải tạm thời" if status_code == 503 else ""))
            )
            err_line = dbglog.log_debug_error(f"ERR_GEMINI_HTTP_{status_code}", err_msg, model=cur_model, ms=elapsed_ms, hint=hint)
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": f"OpenRouter HTTP {status_code}", "error": err_line,
                "debug_code": f"ERR_GEMINI_HTTP_{status_code}", "status": status_code,
                "crop": crop, "box": box, "t_api_ms": elapsed_ms, "raw_response": "",
            }

        raw_text, extract_err = _extract_openrouter_text(resp_json)
        if extract_err:
            err_line = dbglog.log_debug_error("ERR_GEMINI_EMPTY_RESP", extract_err, model=cur_model, ms=elapsed_ms)
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "OpenRouter Lỗi phản hồi", "error": err_line,
                "debug_code": "ERR_GEMINI_EMPTY_RESP", "status": status_code,
                "crop": crop, "box": box, "t_api_ms": elapsed_ms, "raw_response": raw_text,
            }

        parsed = parse_gemini_response(raw_text, bins_dict=bins_dict)
        if not parsed["bin"]:
            err_line = dbglog.log_debug_error(
                "ERR_GEMINI_PARSE",
                "Không xác định được mã ngăn từ phản hồi JSON OpenRouter",
                model=cur_model,
                raw=raw_text[:100],
            )
            return {
                "ok": False, "bin": default_bin, "title": parsed["title"], "category": parsed["category"],
                "subject": parsed["subject"], "grade": parsed["grade"], "confidence": 0.0,
                "via": "OpenRouter JSON lỗi", "error": err_line,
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
            "via": f"OpenRouter ({cur_model})",
            "error": "",
            "crop": crop,
            "box": box,
            "t_api_ms": elapsed_ms,
            "raw_response": raw_text,
        }

    keys = _split_api_keys(key)
    if post_fn is not None:
        return _call_once(keys[0], model, timeout_s)
    out = _classify_with_fallback_impl(keys, model, timeout_s, _call_once, fallback_pool=OPENROUTER_FALLBACK_POOL)
    if isinstance(out, dict) and not out.get("ok") and out.get("crop") is None:
        out["crop"] = crop
        out["box"] = box
        out["bin"] = default_bin
    return out



def _is_candidate_vision_model(model_id: str) -> bool:
    low = model_id.lower()
    if not low.startswith("gemini"):
        return False
    return not any(tok in low for tok in _NON_VISION_MODEL_TOKENS)


def list_gemini_models(api_key: str, timeout: float = 10.0, get_fn=None) -> dict:
    """Lấy toàn bộ danh sách model Gemini hỗ trợ generateContent từ API Google."""
    key = (api_key or "").strip()
    if not key:
        return {"ok": False, "models": [], "error": "Chưa cấu hình Google Gemini API Key."}

    req_get = get_fn or _GEMINI_SESSION.get
    headers = {"x-goog-api-key": key}
    found = []
    seen = set()
    page_token = None

    try:
        for _ in range(10):
            params = {"pageSize": 100}
            if page_token:
                params["pageToken"] = page_token
            resp = req_get(GEMINI_MODELS_LIST_URL, headers=headers, params=params, timeout=timeout)
            status = int(getattr(resp, "status_code", 500) or 500)
            try:
                data = resp.json()
            except Exception:
                data = {}
            if status >= 400:
                msg = f"HTTP {status}"
                if isinstance(data, dict) and isinstance(data.get("error"), dict):
                    msg = f"HTTP {status}: {data['error'].get('message', msg)}"
                return {"ok": False, "models": [], "error": msg}

            for m in data.get("models", []) if isinstance(data, dict) else []:
                if not isinstance(m, dict):
                    continue
                methods = m.get("supportedGenerationMethods") or []
                if "generateContent" not in methods:
                    continue
                name = str(m.get("name") or "").strip()
                if name.startswith("models/"):
                    name = name[len("models/"):].strip()
                if name and name not in seen and _is_candidate_vision_model(name):
                    seen.add(name)
                    found.append(name)

            page_token = data.get("nextPageToken") if isinstance(data, dict) else None
            if not page_token:
                break
    except requests.exceptions.Timeout:
        return {"ok": False, "models": [], "error": f"Hết thời gian tải danh sách model ({timeout:.1f}s)"}
    except Exception as e:
        return {"ok": False, "models": [], "error": f"Lỗi tải danh sách model: {e}"}

    # Sắp xếp ưu tiên các model flash-lite / flash nhanh lên đầu
    def _rank(name: str):
        low = name.lower()
        if low == DEFAULT_GEMINI_MODEL:
            return (0, low)
        if "flash-lite" in low:
            return (1, low)
        if "flash" in low:
            return (2, low)
        return (3, low)

    found.sort(key=_rank)
    return {"ok": True, "models": found, "error": ""}


def _probe_single_model(api_key: str, model_id: str, timeout: float, post_fn) -> dict:
    """Ping nhẹ một model để xác nhận khả dụng thực tế (HTTP 200) và đo độ trễ (ms)."""
    url = GEMINI_API_URL_TEMPLATE.format(model=model_id)
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    payload = {
        "contents": [{"parts": [{"text": "OK"}]}],
        "generationConfig": {"maxOutputTokens": 4, "temperature": 0.0},
    }
    t0 = time.time()
    try:
        resp = post_fn(url, headers=headers, json=payload, timeout=timeout)
        elapsed_ms = int((time.time() - t0) * 1000)
        status = int(getattr(resp, "status_code", 500) or 500)
        if status == 200:
            return {"model": model_id, "ok": True, "status": 200, "latency_ms": elapsed_ms, "error": ""}
        err_msg = f"HTTP {status}"
        try:
            err_json = resp.json()
            if isinstance(err_json, dict) and isinstance(err_json.get("error"), dict):
                err_msg = f"HTTP {status}: {err_json['error'].get('message', err_msg)}"
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:1997)", __name__, exc_info=True)
        return {"model": model_id, "ok": False, "status": status, "latency_ms": elapsed_ms, "error": err_msg}
    except requests.exceptions.Timeout:
        return {"model": model_id, "ok": False, "status": 408, "latency_ms": int((time.time() - t0) * 1000), "error": "Timeout"}
    except Exception as e:
        return {"model": model_id, "ok": False, "status": 0, "latency_ms": int((time.time() - t0) * 1000), "error": str(e)}


def check_available_gemini_models(
    api_key: str,
    models: list = None,
    probe: bool = True,
    timeout: float = 8.0,
    max_workers: int = 6,
    get_fn=None,
    post_fn=None,
) -> dict:
    """
    Tự động liệt kê và kiểm tra song song toàn bộ model Gemini khả dụng cho API Key hiện tại.
    Trả về danh sách `available` đã sắp xếp từ nhanh nhất đến chậm nhất, kèm chi tiết từng model.
    """
    key = (api_key or "").strip()
    if not key:
        return {
            "ok": False,
            "available": [],
            "unavailable": [],
            "results": [],
            "fastest": "",
            "error": "Chưa cấu hình Google Gemini API Key.",
        }

    if models is None:
        listed = list_gemini_models(key, timeout=timeout, get_fn=get_fn)
        if not listed["ok"]:
            return {
                "ok": False,
                "available": [],
                "unavailable": [],
                "results": [],
                "fastest": "",
                "error": listed["error"],
            }
        candidates = listed["models"]
    else:
        candidates = [str(m).strip().replace("models/", "") for m in models if str(m).strip()]

    if not candidates:
        return {
            "ok": False,
            "available": [],
            "unavailable": [],
            "results": [],
            "fastest": "",
            "error": "Không tìm thấy model Gemini nào hỗ trợ generateContent.",
        }

    if not probe:
        return {
            "ok": True,
            "available": list(candidates),
            "unavailable": [],
            "results": [{"model": m, "ok": True, "status": 200, "latency_ms": 0, "error": ""} for m in candidates],
            "fastest": candidates[0],
            "error": "",
        }

    req_post = post_fn or _GEMINI_SESSION.post
    results = []
    workers = max(1, min(int(max_workers or 1), len(candidates)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_probe_single_model, key, m, timeout, req_post) for m in candidates]
        for fut in as_completed(futs):
            results.append(fut.result())

    ok_results = sorted([r for r in results if r["ok"]], key=lambda r: (r["latency_ms"], r["model"]))
    bad_results = sorted([r for r in results if not r["ok"]], key=lambda r: (r["status"], r["model"]))
    available = [r["model"] for r in ok_results]

    return {
        "ok": bool(available),
        "available": available,
        "unavailable": bad_results,
        "results": ok_results + bad_results,
        "fastest": available[0] if available else "",
        "error": "" if available else "Không có model nào phản hồi HTTP 200 cho API Key này.",
    }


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
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
        data = None
        try:
            data = json.loads(cleaned)
        except Exception:
            m_j = re.search(r"\{.*\}", cleaned, flags=re.S)
            if m_j:
                data = json.loads(m_j.group(0))
        if not isinstance(data, dict):
            return {"ok": False, "fields": {}, "t_api_ms": ms, "via": "OpenRouter JSON lỗi", "error": "JSON không phải dict"}
        return {"ok": True, "fields": data, "t_api_ms": ms, "via": f"OpenRouter ({model})" + (" +Web" if grounded_web else ""), "error": "", "raw_response": raw_text, "grounded_web": bool(grounded_web)}
    except Exception as e:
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
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
        data = None
        try:
            data = json.loads(cleaned)
        except Exception:
            m_j = re.search(r"\{.*\}", cleaned, flags=re.S)
            if m_j:
                data = json.loads(m_j.group(0))
        if not isinstance(data, dict):
            return {"ok": False, "fields": {}, "t_api_ms": ms, "via": "Gemini JSON lỗi", "error": "JSON không phải dict"}
        return {"ok": True, "fields": data, "t_api_ms": ms, "via": f"Gemini ({model})" + (" +Web" if grounded_web else ""), "error": "", "raw_response": raw_text, "grounded_web": bool(grounded_web)}
    except Exception as e:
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
        except Exception:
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
        except Exception:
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
                except Exception:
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
                    except Exception as exc:
                        r0 = {"ok": False, "fields": {}, "error": str(exc)}
                    if r0.get("ok") and isinstance(r0.get("fields"), dict):
                        return _post_verify(r0)
                    last_res = r0
                    # Primary failed early -> run backup immediately
                    if (deadline - time.monotonic()) > 0.35:
                        f1 = hp.submit(_invoke_attempt, attempts[1])
                        try:
                            r1 = f1.result(timeout=max(0.5, deadline - time.monotonic()))
                        except Exception as exc:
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
                            except Exception as exc:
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


_SLIMS_WEB_ENRICH_PROMPT = (
    "Chuyên viên biên mục thư viện SLiMS. Bạn được cung cấp ảnh bìa cuốn sách, thông tin đã đọc từ bìa và 'Kết quả tìm kiếm web'.\n"
    "CHỈ trích xuất các trường có căn cứ rõ ràng từ 'Kết quả tìm kiếm web' hoặc nhìn thấy trực tiếp trên ảnh bìa. "
    "TUYỆT ĐỐI KHÔNG nội suy từ trí nhớ, KHÔNG đoán, KHÔNG tự bịa bất kỳ thông tin nào; trường nào không có trong kết quả tìm kiếm hoặc trên bìa thì để chuỗi rỗng \"\".\n"
    "Quy tắc bắt buộc:\n"
    "- NẾU thông tin đầu vào ghi 'Chương trình: ct2006' (SGK chương trình cũ trước 2022) hoặc bìa là ấn bản cũ trước tái bản: CHỈ lấy thông tin đúng ấn bản cũ đó (TUYỆT ĐỐI KHÔNG lấy tác giả, năm XB hay giá bìa của bộ Kết nối tri thức / Chân trời sáng tạo / Cánh diều hoặc bản tái bản mới).\n"
    "- 'tac_gia_chinh': CHỈ ghi 1 tên người có mặt trong snippet hoặc trên bìa (không kèm học hàm/chức danh).\n"
    "- 'dong_tac_gia': các đồng tác giả/chủ biên khác có mặt trong snippet hoặc trên bìa, cách nhau bởi dấu phẩy (không lặp lại tác giả chính).\n"
    "- 'so_trang': chỉ ghi số trang có trong snippet (vd '240'); 'kho_co_cm': khổ sách theo cm có trong snippet (vd '14 x 20.5 cm'); 'isbn': chỉ ghi ISBN-13 có trong snippet hoặc trên bìa, tuyệt đối không bịa.\n"
    "- 'gia_bia': ghi số nguyên VNĐ của ĐÚNG 1 cuốn sách lẻ (vd '16200') từ snippet có ghi giá rõ ràng; TUYỆT ĐỐI KHÔNG lấy giá của combo / bộ nhiều cuốn / trọn bộ; riêng sách 'ct2006' tuyệt đối KHÔNG lấy giá bản tái bản CT 2018 mới.\n"
    "- 'nguon_tra_cuu': sao chép NGUYÊN VĂN 1 URL có thật từ 'Kết quả tìm kiếm web' ở trên; nếu không có URL nào trong kết quả tìm kiếm thì để \"\".\n"
    "- Chỉ trả về đúng 1 JSON:\n"
    '{"tac_gia_chinh":"","dong_tac_gia":"","dich_gia":"","nha_xb":"","noi_xb":"","nam_xb":"",'
    '"so_trang":"","kho_co_cm":"","gia_bia":"","isbn":"","ma_pl_ddc":"","nguon_tra_cuu":""}'
)

_SLIMS_WEB_ENRICH_KEYS = (
    "tac_gia_chinh",
    "dong_tac_gia",
    "dich_gia",
    "nha_xb",
    "noi_xb",
    "nam_xb",
    "so_trang",
    "kho_co_cm",
    "gia_bia",
    "isbn",
    "ma_pl_ddc",
    "nguon_tra_cuu",
)
_SEARCH_ENGINE_URL_RE = re.compile(
    r"(?:google\.[^/]+/search|bing\.com/search|duckduckgo\.com|yahoo\.com/search|search\?q=)",
    re.IGNORECASE,
)
_CT2018_SERIES_MARKERS = ("ket noi tri thuc", "chan troi sang tao", "canh dieu", "global success", "ct 2018", "gdpt 2018")
_SERIES_ALIAS_MAP = (
    ("ket noi tri thuc", ("ket noi tri thuc", "kntt")),
    ("chan troi sang tao", ("chan troi sang tao", "ctst")),
    ("canh dieu", ("canh dieu",)),
    ("cung hoc de phat trien", ("cung hoc de phat trien",)),
    ("vi su binh dang", ("vi su binh dang",)),
    ("global success", ("global success",)),
)
_PRICE_EXPLICIT_LABEL_RE = re.compile(
    r"(?:gi[aá]\s*(?:b[iì]a|ni[eê]m\s*y[eế]t|g[oố]c|b[aá]n)|price)\s*[:：]?\s*(\d{1,3}(?:[.,]\d{3})+|\d{4,7})(?!\d)",
    re.IGNORECASE,
)
_PRICE_PREFIX_RE = re.compile(
    r"(?:gi[aá](?:\s*b[iì]a|\s*tham\s*kh[aả]o|\s*b[aá]n)?|price)\s*[:：]?\s*(\d{1,3}(?:[.,]\d{3})+|\d{4,7})(?!\d)",
    re.IGNORECASE,
)
_PRICE_SUFFIX_RE = re.compile(
    r"(?<![\d.-])(\d{1,3}(?:[.,]\d{3})+|\d{4,7})\s*(?:đ|vnđ|vnd|₫)(?![a-zA-ZÀ-ỹĐđ])",
    re.IGNORECASE,
)
_PRICE_GROUPED_D_RE = re.compile(
    r"(?<![\d.-])(\d{1,3}(?:[.,]\d{3})+)\s*d(?![a-zA-ZÀ-ỹĐđ])",
    re.IGNORECASE,
)
_NON_BOOK_PRICE_CTX_RE = re.compile(
    r"(?:mien\s*phi\s*ship|free\s*ship|freeship|phi\s*ship|van\s*chuyen|giao\s*hang|"
    r"don\s*(?:hang\s*)?tu|giam\s*(?:ngay|them|toi\s*da|den)?|voucher|ma\s*giam|"
    r"hoan\s*tien|tiet\s*kiem|khuyen\s*mai|uu\s*dai|chi\s*tu)\s*[:：]?\s*$",
    re.IGNORECASE,
)
_EXPLICIT_PRICE_BEFORE_RE = re.compile(
    r"(?:gia\s*bia|gia\s*niem\s*yet|gia\s*goc|gia\s*ban|price)\s*[:：]?\s*$",
    re.IGNORECASE,
)


def _is_non_book_price_context(text: str, match_start: int) -> bool:
    prefix_raw = str(text[max(0, match_start - 48) : match_start] or "").strip().lower().replace("đ", "d")
    prefix_n = "".join(
        ch for ch in unicodedata.normalize("NFD", prefix_raw) if unicodedata.category(ch) != "Mn"
    )
    prefix_n = re.sub(r"\s+", " ", prefix_n).strip()
    if not prefix_n:
        return False
    if _EXPLICIT_PRICE_BEFORE_RE.search(prefix_n):
        return False
    return bool(_NON_BOOK_PRICE_CTX_RE.search(prefix_n))


def _snippet_confirms_series_for_isbn(sn: dict, comb_n: str, q_series: str, init_author: str, bl=None) -> bool:
    if not q_series:
        return True
    if str(sn.get("source") or "").strip() == "PPDVN-Verified":
        return True
    c_series = _detect_series_key(comb_n)
    if c_series:
        return c_series == q_series
    if bl is not None:
        auth_n = re.sub(r"[^a-z0-9]+", " ", bl._norm(init_author)).strip()
    else:
        auth_n = re.sub(r"[^a-z0-9]+", " ", str(init_author or "").lower()).strip()
    if auth_n and len(auth_n.split()) >= 2:
        comb_sp = re.sub(r"[^a-z0-9]+", " ", comb_n).strip()
        if re.search(rf"(?<![a-z0-9]){re.escape(auth_n)}(?![a-z0-9])", comb_sp):
            return True
    return False


def _valid_isbn13_chk(digs: str) -> bool:
    if len(digs) != 13 or not digs.isdigit() or not digs.startswith(("978", "979")):
        return False
    if digs == "9786040000000" or "000000" in digs:
        return False
    s = sum(int(d) * (1 if idx % 2 == 0 else 3) for idx, d in enumerate(digs[:12]))
    return ((10 - (s % 10)) % 10) == int(digs[12])


def _isbn_matches_publisher(isbn_digits: str, publisher: str) -> bool:
    digs = re.sub(r"[^0-9]", "", str(isbn_digits or ""))
    if len(digs) != 13:
        return True
    pub_raw = str(publisher or "").strip().lower().replace("đ", "d")
    pub_norm = "".join(
        ch for ch in unicodedata.normalize("NFD", pub_raw) if unicodedata.category(ch) != "Mn"
    )
    pub_norm = re.sub(r"\s+", " ", pub_norm).strip()
    if digs.startswith("978128") and not any(
        tok in pub_norm for tok in ("ebook", "e-book", "proquest", "ebrary", "myilibrary")
    ):
        return False
    if not pub_norm or not digs.startswith("978604"):
        return True
    if "giao duc" in pub_norm:
        return digs.startswith("9786040")
    if "kim dong" in pub_norm:
        return digs.startswith("9786042")
    if "nxb tre" in pub_norm or "nha xuat ban tre" in pub_norm:
        return digs.startswith("9786041")
    if "van hoc" in pub_norm and digs.startswith(("9786040", "9786041", "9786042")):
        return False
    return True


def _parse_price_vnd_safe(val) -> int:
    if val is None or isinstance(val, bool):
        return 0
    if isinstance(val, (int, float)):
        v = int(round(val))
        return v if 1000 <= v <= 5000000 else 0
    s = str(val).strip()
    if not s:
        return 0
    s = re.sub(r"[.,]\d{1,2}(?=\s*(?:đ|vnđ|vnd|₫)?$)", "", s, flags=re.IGNORECASE)
    digits = re.sub(r"[^\d]", "", s)
    if not digits:
        return 0
    v = int(digits)
    return v if 1000 <= v <= 5000000 else 0


def _detect_series_key(norm_txt: str) -> str:
    if not norm_txt:
        return ""
    for canon, aliases in _SERIES_ALIAS_MAP:
        for al in aliases:
            if len(al) <= 4:
                if re.search(rf"\b{re.escape(al)}\b", norm_txt):
                    return canon
            elif al in norm_txt:
                return canon
    return ""


def _filter_grounded_snippets(snippets_list: list[dict], init: dict, bl=None) -> list[dict]:
    if not snippets_list:
        return []
    if bl is None:
        from booksort.data import book_lookup as bl

    init_d = init if isinstance(init, dict) else {}
    init_title_raw = str(init_d.get("title") or "").strip()
    init_title_n = bl._norm(init_title_raw)
    init_title_base_raw = re.sub(r"\([^)]*\)", " ", init_title_raw).strip()
    init_title_base_n = bl._norm(init_title_base_raw) or init_title_n
    init_toks = [t for t in init_title_base_n.split() if len(t) >= 2 or t.isdigit()]
    init_tok_set = set(init_toks)
    init_curr = str(init_d.get("chuong_trinh") or "").strip().lower()
    init_series_n = bl._norm(str(init_d.get("bo_sach") or ""))
    q_series = _detect_series_key(init_series_n) or _detect_series_key(init_title_n)
    init_is_bundle = bool(bl._VN_BUNDLE_RE.search(init_title_n))

    kept: list[dict] = []
    for sn in snippets_list:
        if not isinstance(sn, dict):
            continue
        link = str(sn.get("link") or "").strip()
        if link and _SEARCH_ENGINE_URL_RE.search(link):
            continue
        sn_src = str(sn.get("source") or "").strip()
        cand_title = str(sn.get("title") or "").strip()
        cand_snip = str(sn.get("snippet") or "").strip()
        cand_title_n = bl._norm(cand_title)
        cand_title_base_n = bl._norm(re.sub(r"\([^)]*\)", " ", cand_title)) or cand_title_n
        comb_n = bl._norm(f"{cand_title} {cand_snip}")
        if not comb_n:
            continue
        if bl._VN_BUNDLE_RE.search(comb_n) and not init_is_bundle:
            continue
        if init_title_n and cand_title_n and bl._has_book_match_conflict(init_title_n, cand_title_n):
            continue
        if init_title_base_n and cand_title_n and bl._has_book_match_conflict(init_title_base_n, cand_title_n):
            continue
        c_series = _detect_series_key(comb_n)
        if init_curr == "ct2006" and (bool(c_series) or any(mk in comb_n for mk in _CT2018_SERIES_MARKERS) or re.search(r"\b(?:kntt|ctst)\b", comb_n)):
            continue
        if init_curr == "ct2018" and re.search(r"\b(199\d|200\d|201[0-7])\b", comb_n) and "2018" not in comb_n and not c_series and not any(mk in comb_n for mk in _CT2018_SERIES_MARKERS):
            continue
        if q_series and c_series and c_series != q_series:
            continue
        if sn_src != "PPDVN-Verified" and init_toks and cand_title_n:
            cand_toks_list = [t for t in cand_title_base_n.split() if len(t) >= 2 or t.isdigit()]
            cand_tok_set = set(cand_toks_list)
            init_cov = sum(1 for t in init_toks if t in cand_tok_set) / len(init_toks)
            cand_cov = (sum(1 for t in cand_toks_list if t in init_tok_set) / len(cand_toks_list)) if cand_toks_list else 0.0
            if init_cov < 0.60 and not (len(cand_toks_list) >= 2 and cand_cov >= 0.60):
                continue
        kept.append(sn)
    return kept


def _sanitize_web_enrich_fields(
    data: dict,
    snippets: list[dict] | None,
    init: dict | None,
    used_live_search: bool = False,
    fallback_isbn: str = "",
) -> dict:
    from booksort.data import book_lookup as _bl

    raw_d = data if isinstance(data, dict) else {}
    init_d = init if isinstance(init, dict) else {}
    sn_list = [s for s in (snippets or []) if isinstance(s, dict)]

    def _norm_author_entry(val: str, hint: str = "") -> str:
        s = " ".join(str(val or "").split()).strip()
        if not s:
            return ""
        s = re.sub(r"\([^)]*\)", "", s).strip(" ,;.-:")
        if not s:
            return ""
        try:
            from booksort.library import standards as _ls
            return _ls.normalize_vn_author_name(s, hint_author=hint)
        except ImportError:
            return s

    out = {k: str(raw_d.get(k) or "").strip() for k in _SLIMS_WEB_ENRICH_KEYS}
    init_author = str(init_d.get("author") or "").strip()
    init_curr = str(init_d.get("chuong_trinh") or "").strip().lower()
    is_single_tb = (
        init_d.get("la_sgk") is not False
        and (
            init_d.get("la_sgk") is True
            or init_curr in ("ct2006", "ct2018")
            or bool(str(init_d.get("bo_sach") or "").strip())
        )
    )

    # Luôn chuẩn hóa & kiểm tra định dạng / ngưỡng an toàn (kể cả khi used_live_search=True)
    if out["nguon_tra_cuu"]:
        u = out["nguon_tra_cuu"]
        if _SEARCH_ENGINE_URL_RE.search(u) or not u.lower().startswith(("http://", "https://")):
            out["nguon_tra_cuu"] = ""

    if out["isbn"]:
        digs = re.sub(r"[^0-9X]", "", out["isbn"].upper())
        isbn_pub = str(init_d.get("publisher") or out.get("nha_xb") or "")
        out["isbn"] = digs if (_valid_isbn13_chk(digs) and _isbn_matches_publisher(digs, isbn_pub)) else ""

    if out["ma_pl_ddc"]:
        if not re.fullmatch(r"\d{3}(?:\.\d+)?", out["ma_pl_ddc"]):
            out["ma_pl_ddc"] = ""

    if out["gia_bia"]:
        p_int = _parse_price_vnd_safe(out["gia_bia"])
        if p_int <= 0 or (is_single_tb and p_int > 50000):
            out["gia_bia"] = ""
        else:
            out["gia_bia"] = str(p_int)

    if out["nam_xb"]:
        m_y = re.search(r"\b(19\d{2}|20\d{2})\b", out["nam_xb"])
        if not m_y:
            out["nam_xb"] = ""
        else:
            yi = int(m_y.group(1))
            if init_curr == "ct2006" and not (2006 <= yi <= 2023):
                out["nam_xb"] = ""
            elif init_curr == "ct2018" and not (2020 <= yi <= 2030):
                out["nam_xb"] = ""
            else:
                out["nam_xb"] = str(yi)

    if out["so_trang"]:
        m_pg = re.search(r"\b(\d{1,5})\b", out["so_trang"])
        if not m_pg or not (1 <= int(m_pg.group(1)) <= 5000):
            out["so_trang"] = ""
        else:
            out["so_trang"] = m_pg.group(1)

    if used_live_search:
        if out["tac_gia_chinh"]:
            out["tac_gia_chinh"] = _norm_author_entry(out["tac_gia_chinh"], hint=init_author)
        if out["dong_tac_gia"]:
            seen_co: set[str] = set()
            for excl in (out["tac_gia_chinh"], init_author):
                en = _bl._norm(excl)
                if en:
                    seen_co.add(en)
            kept_co: list[str] = []
            for part in re.split(r"[,;]+", out["dong_tac_gia"]):
                na = _norm_author_entry(part, hint=init_author)
                nan = _bl._norm(na)
                if na and nan and nan not in seen_co:
                    seen_co.add(nan)
                    kept_co.append(na)
            out["dong_tac_gia"] = ", ".join(kept_co)
        return out

    # Chế độ grounded snippets (used_live_search=False): mọi trường phải có căn cứ từ snippets hoặc init
    raw_sn_parts: list[str] = []
    snippet_links: set[str] = set()
    labeled_prices: set[int] = set()
    explicit_prices: set[int] = set()
    series_confirmed_isbn_parts: list[str] = []
    extra_author_phrases: list[str] = []
    init_title_n = _bl._norm(str(init_d.get("title") or ""))
    init_series_n = _bl._norm(str(init_d.get("bo_sach") or ""))
    q_series = _detect_series_key(init_series_n) or _detect_series_key(init_title_n)
    init_is_bundle = bool(_bl._VN_BUNDLE_RE.search(init_title_n))

    for sn in sn_list:
        s_title = str(sn.get("title") or "").strip()
        s_body = str(sn.get("snippet") or "").strip()
        s_src = str(sn.get("source") or "").strip()
        s_link = str(sn.get("link") or "").strip()
        if s_link:
            snippet_links.add(s_link)
        raw_sn_parts.append(f"{s_title} {s_body} {s_src}")

        comb_sn_n = _bl._norm(f"{s_title} {s_body}")
        if _snippet_confirms_series_for_isbn(sn, comb_sn_n, q_series, init_author, _bl):
            series_confirmed_isbn_parts.append(f"{s_title} {s_body}")
        if not (_bl._VN_BUNDLE_RE.search(comb_sn_n) and not init_is_bundle):
            raw_sn_txt = f"{s_title} {s_body}"
            for rx, is_exp in (
                (_PRICE_EXPLICIT_LABEL_RE, True),
                (_PRICE_PREFIX_RE, False),
                (_PRICE_SUFFIX_RE, False),
                (_PRICE_GROUPED_D_RE, False),
            ):
                for m_p in rx.finditer(raw_sn_txt):
                    if _is_non_book_price_context(raw_sn_txt, m_p.start()):
                        continue
                    pv = _parse_price_vnd_safe(m_p.group(1))
                    if pv > 0:
                        labeled_prices.add(pv)
                        if is_exp:
                            explicit_prices.add(pv)
            for pv_raw in (sn.get("price"), (sn.get("detail") or {}).get("price_vnd") if isinstance(sn.get("detail"), dict) else None):
                pv = _parse_price_vnd_safe(pv_raw)
                if pv > 0:
                    labeled_prices.add(pv)
                    explicit_prices.add(pv)

        for m_au in re.finditer(r"(?:Tác giả|Đồng tác giả|Chủ biên|Dịch giả)\s*[:：]\s*([^|\n]+)", s_body, flags=re.IGNORECASE):
            seg = m_au.group(1).strip()
            na_seg = _norm_author_entry(seg, hint=init_author)
            if na_seg:
                extra_author_phrases.append(na_seg)
            for sub in re.split(r"[;]+", seg):
                na_sub = _norm_author_entry(sub, hint=init_author)
                if na_sub:
                    extra_author_phrases.append(na_sub)

    raw_init_parts = [
        str(init_d.get(k) or "").strip()
        for k in ("title", "author", "dong_tac_gia", "publisher", "bo_sach", "isbn", "publish_year", "page_count", "size_cm")
    ]
    raw_corpus = " | ".join(p for p in (raw_sn_parts + raw_init_parts) if p)
    norm_corpus = _bl._norm(raw_corpus)
    norm_corpus_sp = re.sub(r"[^a-z0-9]+", " ", norm_corpus).strip()
    author_corpus_sp = re.sub(
        r"[^a-z0-9]+",
        " ",
        _bl._norm(raw_corpus + " " + " ".join(extra_author_phrases)),
    ).strip()
    digit_corpus = re.sub(r"(?<=\d)[-\s]+(?=\d)", "", f"{raw_corpus} {fallback_isbn}")
    isbn_digit_corpus = (
        re.sub(
            r"(?<=\d)[-\s]+(?=\d)",
            "",
            " | ".join(series_confirmed_isbn_parts + [str(init_d.get("isbn") or ""), fallback_isbn]),
        )
        if q_series
        else digit_corpus
    )

    def _phrase_grounded(val: str, corpus_sp: str, min_tokens: int = 2) -> bool:
        vn = re.sub(r"[^a-z0-9]+", " ", _bl._norm(val)).strip()
        if not vn or len(vn.split()) < min_tokens:
            return False
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(vn)}(?![a-z0-9])", corpus_sp))

    # 1. nguon_tra_cuu
    if out["nguon_tra_cuu"] and out["nguon_tra_cuu"] not in snippet_links:
        out["nguon_tra_cuu"] = ""

    # 2. isbn
    if out["isbn"]:
        digs = out["isbn"]
        if not re.search(rf"(?<!\d){re.escape(digs)}(?!\d)", isbn_digit_corpus):
            out["isbn"] = ""

    # 3. gia_bia
    if out["gia_bia"]:
        p_int = int(out["gia_bia"])
        if p_int not in labeled_prices:
            out["gia_bia"] = ""
        elif is_single_tb and p_int > 32000 and p_int not in explicit_prices:
            out["gia_bia"] = ""

    # 4. tac_gia_chinh & dong_tac_gia & dich_gia
    if out["tac_gia_chinh"]:
        cand_a = _norm_author_entry(out["tac_gia_chinh"], hint=init_author)
        if _phrase_grounded(cand_a, author_corpus_sp, min_tokens=2):
            out["tac_gia_chinh"] = cand_a
        else:
            out["tac_gia_chinh"] = ""

    if out["dong_tac_gia"]:
        seen_co_g: set[str] = set()
        for excl in (out["tac_gia_chinh"], init_author):
            en = _bl._norm(excl)
            if en:
                seen_co_g.add(en)
        kept_co_g: list[str] = []
        for part in re.split(r"[,;]+", out["dong_tac_gia"]):
            na = _norm_author_entry(part, hint=init_author)
            nan = _bl._norm(na)
            if na and nan and nan not in seen_co_g and _phrase_grounded(na, author_corpus_sp, min_tokens=2):
                seen_co_g.add(nan)
                kept_co_g.append(na)
        out["dong_tac_gia"] = ", ".join(kept_co_g)

    if out["dich_gia"]:
        kept_tr: list[str] = []
        seen_tr: set[str] = set()
        for part in re.split(r"[,;]+", out["dich_gia"]):
            na = _norm_author_entry(part)
            nan = _bl._norm(na)
            if na and nan and nan not in seen_tr and _phrase_grounded(na, author_corpus_sp, min_tokens=2):
                seen_tr.add(nan)
                kept_tr.append(na)
        out["dich_gia"] = ", ".join(kept_tr)

    # 5. so_trang, nam_xb, kho_co_cm, ma_pl_ddc
    if out["so_trang"]:
        pg = out["so_trang"]
        if not re.search(rf"(?<!\d){re.escape(pg)}(?!\d)", raw_corpus):
            out["so_trang"] = ""

    if out["nam_xb"]:
        yr = out["nam_xb"]
        if not re.search(rf"(?<!\d){re.escape(yr)}(?!\d)", raw_corpus):
            out["nam_xb"] = ""

    if out["kho_co_cm"]:
        nums = re.findall(r"\d+(?:[.,]\d+)?", out["kho_co_cm"])
        corpus_dot = raw_corpus.replace(",", ".")
        if not nums or not all(
            re.search(rf"(?<![\d.]){re.escape(n.replace(',', '.'))}(?![\d.])", corpus_dot)
            for n in nums
        ):
            out["kho_co_cm"] = ""

    if out["ma_pl_ddc"]:
        ddc = out["ma_pl_ddc"]
        if not re.search(rf"(?<![\d.]){re.escape(ddc)}(?![\d.])", raw_corpus):
            out["ma_pl_ddc"] = ""

    # 6. nha_xb & noi_xb
    if out["nha_xb"]:
        nx_n = re.sub(r"[^a-z0-9]+", " ", _bl._norm(out["nha_xb"])).strip()
        nx_core = re.sub(r"^(?:nha xuat ban|nxb)\s+", "", nx_n).strip()
        is_gdvn_out = "giao duc" in nx_n
        gdvn_ok = is_gdvn_out and any(k in norm_corpus_sp for k in ("giao duc", "nxbgd", "gdvn"))
        if not gdvn_ok and not (nx_core and len(nx_core) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(nx_core)}(?![a-z0-9])", norm_corpus_sp)):
            out["nha_xb"] = ""

    if out["noi_xb"]:
        loc_n = re.sub(r"[^a-z0-9]+", " ", _bl._norm(out["noi_xb"])).strip()
        if not loc_n or not re.search(rf"(?<![a-z0-9]){re.escape(loc_n)}(?![a-z0-9])", norm_corpus_sp):
            out["noi_xb"] = ""

    return out


def _parse_json_dict_safe(raw_text: str) -> dict | None:
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text or "", flags=re.S).strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    try:
        data = json.loads(cleaned)
        return data if isinstance(data, dict) else None
    except Exception:
        m_j = re.search(r"\{.*\}", cleaned, flags=re.S)
        if m_j:
            try:
                data = json.loads(m_j.group(0))
                return data if isinstance(data, dict) else None
            except Exception:
                return None
    return None


def enrich_slims_with_web_search(
    frame,
    initial_fields: dict | None = None,
    cfg: dict | None = None,
    timeout: float = 25.0,
    post_fn=None,
    search_backend: str | None = None,
    bypass_cache: bool = False,
    snippets: list[dict] | None = None,
) -> dict:
    """
    Dùng AI kết hợp Web Search (Serper.dev, Free Search Tiki+GBooks+DDG, hoặc Gemini/OpenRouter)
    để trích xuất có căn cứ tác giả, đồng tác giả, NXB, năm XB, số trang, khổ cỡ cho cuốn sách giống bìa.
    """
    t0 = time.time()
    conf = cfg if isinstance(cfg, dict) else load_app_config()
    provider = str(conf.get("cloud_provider") or "gemini").strip().lower()
    or_key = str(conf.get("openrouter_api_key") or "").strip()
    raw_or_mod = str(conf.get("slims_openrouter_model") or conf.get("openrouter_model") or "").strip()
    or_mod = DEFAULT_SLIMS_OPENROUTER_MODEL if (not raw_or_mod or "decision" in raw_or_mod.lower()) else raw_or_mod
    gm_key = str(conf.get("gemini_api_key") or "").strip()
    gm_mod = str(conf.get("gemini_model") or "").strip().replace("models/", "")
    slims_gm_mod = str(conf.get("slims_gemini_model") or "").strip().replace("models/", "")
    eff_gm_mod = slims_gm_mod or gm_mod or DEFAULT_GEMINI_MODEL
    serper_key = str(conf.get("serper_api_key") or "").strip()
    eff_backend = str(search_backend or conf.get("web_search_backend") or "auto").strip().lower()

    init = initial_fields if isinstance(initial_fields, dict) else {}
    has_explicit_snippets = snippets is not None
    explicit_snippets_in = [dict(s) for s in snippets if isinstance(s, dict)] if has_explicit_snippets else []
    cache_obj = None
    cache_key = ""
    if post_fn is None and not has_explicit_snippets and not bypass_cache and str(init.get("title") or "").strip():
        try:
            from booksort.data import book_lookup as _bl
            cache_obj = _bl.get_default_cache()
            cache_key = "slims_web::v4::" + "::".join(
                _bl._norm(str(init.get(k) or ""))
                for k in ("title", "publisher", "chuong_trinh", "author", "isbn", "bo_sach", "publish_year")
            )
            cached_w = cache_obj.get(cache_key)
            if isinstance(cached_w, dict) and cached_w.get("ok") and isinstance(cached_w.get("fields"), dict):
                return dict(cached_w, via=f"{cached_w.get('via', 'Web')} (Cache)")
        except Exception:
            cache_obj = None
    hints = []
    for k, lbl in (("title", "Nhan đề"), ("author", "Tác giả"), ("chuong_trinh", "Chương trình"), ("bo_sach", "Bộ sách"), ("publisher", "NXB"), ("isbn", "ISBN"), ("publish_year", "Năm XB")):
        v = str(init.get(k) or "").strip()
        if v:
            hints.append(f"{lbl}: {v}")
    hint_txt = " | ".join(hints) if hints else "Chưa rõ tên sách"

    snippets_list: list[dict] = []
    snippet_src = ""
    fallback_isbn = ""

    if has_explicit_snippets or (post_fn is None and eff_backend in ("auto", "serper", "free", "vn_book_api")):
        try:
            from booksort.data import book_lookup as _bl
            if has_explicit_snippets:
                snippets_list = explicit_snippets_in
                snippet_src = "Snippets" if snippets_list else ""
            else:
                q_parts = [str(init.get("title") or "").strip()]
                if init.get("bo_sach"):
                    q_parts.append(str(init["bo_sach"]).strip())
                if init.get("publisher"):
                    q_parts.append(str(init["publisher"]).strip())
                if init.get("author"):
                    q_parts.append(str(init["author"]).strip())
                if str(init.get("chuong_trinh") or "").strip().lower() == "ct2006":
                    q_parts.append("NXB Giáo dục cũ")
                q_str = " ".join(p for p in q_parts if p).strip()
                if q_str:
                    if eff_backend == "serper":
                        if serper_key:
                            snippets_list = _bl.search_web_snippets_serper(f"{q_str} sách tác giả NXB năm xuất bản", serper_key, num=4, timeout=3.0)
                            snippet_src = "Serper"
                    elif eff_backend in ("free", "vn_book_api"):
                        snippets_list = _bl.vietnam_book_search(
                            title=str(init.get("title") or ""),
                            publisher=str(init.get("publisher") or ""),
                            author=str(init.get("author") or ""),
                            curriculum=str(init.get("chuong_trinh") or ""),
                            timeout=1.25,
                            use_cache=(not bypass_cache),
                        )
                        snippet_src = "VNBookAPI"
                    else:  # auto: chạy song song VNBookAPI + SerperISBN cho sách VN chưa có ISBN
                        _q_norm = _bl._norm(q_str)
                        is_vn_s = any(ord(ch) > 127 for ch in q_str) or any(
                            kw in _q_norm for kw in ("vat li", "vat ly", "hoa hoc", "sinh hoc", "toan ", "ngu van", "lich su", "dia li", "dia ly", "tin hoc", "cong nghe", "tieng viet", "tieng anh", "gdcd", "giao duc")
                        )
                        need_isbn_par = bool(serper_key and not str(init.get("isbn") or "").strip() and is_vn_s)
                        include_ppdvn_in_enrich = bool(conf.get("slims_enrich_include_ppdvn", False))
                        if need_isbn_par:
                            from concurrent.futures import ThreadPoolExecutor as _TPEW
                            isbn_prefix = "978-604-0" if "giao duc" in _bl._norm(str(init.get("publisher") or "")) else "978"
                            isbn_q = f'{init.get("title", "")} {init.get("bo_sach") or init.get("publisher") or ""} ISBN {isbn_prefix}'.strip()
                            ppdvn_to = min(1.5, max(0.8, float(timeout or 5.5) * 0.35))
                            with _TPEW(max_workers=3 if include_ppdvn_in_enrich else 2) as _pw:
                                _fv = _pw.submit(
                                    _bl.vietnam_book_search,
                                    title=str(init.get("title") or ""),
                                    publisher=str(init.get("publisher") or ""),
                                    author=str(init.get("author") or ""),
                                    curriculum=str(init.get("chuong_trinh") or ""),
                                    timeout=1.25,
                                    use_cache=(not bypass_cache),
                                    include_ppdvn=False,
                                )
                                _fp = _pw.submit(
                                    _bl.lookup_ppdvn,
                                    str(init.get("title") or ""),
                                    ppdvn_to,
                                    None,
                                    str(init.get("publisher") or ""),
                                    str(init.get("author") or ""),
                                    (not bypass_cache),
                                ) if include_ppdvn_in_enrich else None
                                _fs = _pw.submit(_bl.search_web_snippets_serper, isbn_q, serper_key, 4, 2.2)
                                try:
                                    snippets_list = _fv.result() or []
                                except Exception:
                                    snippets_list = []
                                if _fp is not None:
                                    try:
                                        pp_res = _fp.result() or {}
                                    except Exception:
                                        pp_res = {}
                                else:
                                    pp_res = {}
                                try:
                                    s_isbn = _fs.result() or []
                                except Exception:
                                    s_isbn = []
                            if isinstance(pp_res, dict) and pp_res.get("found"):
                                pp_sn = {
                                    "source": "PPDVN-Verified",
                                    "title": str(pp_res.get("title") or ""),
                                    "snippet": " | ".join(
                                        x for x in (
                                            f"ISBN: {pp_res.get('isbn')}" if pp_res.get("isbn") else "",
                                            f"Tác giả: {', '.join(pp_res.get('authors') or [])}" if pp_res.get("authors") else "",
                                            f"NXB: {pp_res.get('publisher')}" if pp_res.get("publisher") else "",
                                            f"Năm XB: {pp_res.get('publish_year')}" if pp_res.get("publish_year") else "",
                                        ) if x
                                    ),
                                    "link": "",
                                }
                                snippets_list = [pp_sn] + list(snippets_list)
                            if s_isbn:
                                if snippets_list:
                                    snippets_list = [snippets_list[0]] + list(s_isbn[:2]) + list(snippets_list[1:])
                                    snippet_src = "VNBookAPI+SerperISBN"
                                else:
                                    snippets_list = list(s_isbn)
                                    snippet_src = "Serper"
                            elif snippets_list:
                                snippet_src = "VNBookAPI"
                        else:
                            snippets_list = _bl.vietnam_book_search(
                                title=str(init.get("title") or ""),
                                publisher=str(init.get("publisher") or ""),
                                author=str(init.get("author") or ""),
                                curriculum=str(init.get("chuong_trinh") or ""),
                                timeout=1.25,
                                use_cache=(not bypass_cache),
                                include_ppdvn=include_ppdvn_in_enrich,
                            )
                            if snippets_list:
                                snippet_src = "VNBookAPI"
                            elif serper_key:
                                snippets_list = _bl.search_web_snippets_serper(f"{q_str} sách tác giả NXB năm xuất bản ISBN", serper_key, num=4, timeout=3.0)
                                if snippets_list:
                                    snippet_src = "Serper"

            snippets_list = _filter_grounded_snippets(snippets_list, init, _bl)
            _q_series_fb = _detect_series_key(_bl._norm(str(init.get("bo_sach") or ""))) or _detect_series_key(
                _bl._norm(str(init.get("title") or ""))
            )
            _init_auth_fb = str(init.get("author") or "").strip()
            for _si in snippets_list:
                _txt = f"{_si.get('title') or ''} {_si.get('snippet') or ''}"
                if not _snippet_confirms_series_for_isbn(_si, _bl._norm(_txt), _q_series_fb, _init_auth_fb, _bl):
                    continue
                for _m in re.findall(r"(?<!\d)(97[89](?:[-\s]?\d){10})(?!\d)", _txt):
                    _dig = re.sub(r"[^0-9]", "", _m)
                    if _valid_isbn13_chk(_dig) and _isbn_matches_publisher(_dig, str(init.get("publisher") or "")):
                        fallback_isbn = _dig
                        break
                if fallback_isbn:
                    break
            snippet_txt = _bl.format_web_snippets_for_prompt(snippets_list, max_chars=2200) if snippets_list else ""
        except Exception:
            snippets_list = []
            snippet_txt = ""
    else:
        snippet_txt = ""

    if eff_backend in ("auto", "free", "vn_book_api", "serper") and (post_fn is None or has_explicit_snippets) and not snippet_txt:
        return {
            "ok": False,
            "fields": {},
            "t_api_ms": int((time.time() - t0) * 1000),
            "via": "Không có snippet xác thực",
            "error": "no_grounded_snippets",
            "snippet_count": 0,
        }

    det_fields: dict = {}
    if snippets_list and eff_backend in ("auto", "free", "vn_book_api", "serper"):
        try:
            from booksort.vision.slims_fast_extract import (
                extract_structured_fields_from_snippets as _det_extract,
                needs_llm_fallback as _det_needs_llm,
            )
            det_fields = _det_extract(snippets_list, init)
            has_det_val = any(
                str(det_fields.get(k) or "").strip()
                for k in _SLIMS_WEB_ENRICH_KEYS
                if k != "nguon_tra_cuu"
            )
            if has_det_val and not _det_needs_llm(det_fields, init, snippets_list):
                det_out = {
                    "ok": True,
                    "fields": det_fields,
                    "t_api_ms": int((time.time() - t0) * 1000),
                    "via": f"Deterministic ({snippet_src or eff_backend})",
                    "error": "",
                    "snippet_count": len(snippets_list),
                    "snippet_backend": snippet_src or eff_backend,
                    "used_deterministic": True,
                }
                if not bypass_cache and not has_explicit_snippets and cache_obj is not None and cache_key:
                    cache_obj.put(cache_key, det_out, ttl=30.0 * 86400.0)
                return det_out
        except Exception:
            det_fields = {}

    if snippet_txt:
        user_txt = (
            f"Thông tin đã đọc từ bìa: {hint_txt}.\n"
            f"Kết quả tìm kiếm web:\n{snippet_txt}\n\n"
            "Hãy đối chiếu ảnh bìa với kết quả tìm kiếm trên và trả JSON bổ sung."
        )
    else:
        user_txt = f"Thông tin đã đọc từ bìa: {hint_txt}. Hãy tìm đúng cuốn sách giống ảnh bìa này trên web và trả JSON bổ sung."

    img_url_obj = None
    b64_jpeg = ""
    _need_img_for_disambig = (
        not snippet_txt
        or not str(init.get("title") or "").strip()
    )
    if frame is not None and _need_img_for_disambig:
        jpeg_bytes, _, _ = extract_and_encode_roi(frame, roi_mode="full", max_dim=640, min_dim=384, jpeg_quality=75, sharpen=True)
        if jpeg_bytes:
            b64_jpeg = base64.b64encode(jpeg_bytes).decode("ascii")
            img_url_obj = {"url": f"data:image/jpeg;base64,{b64_jpeg}"}

    sender = post_fn or _GEMINI_SESSION.post

    def _remaining_timeout() -> float:
        total_budget = float(timeout or 25.0)
        elapsed = max(0.0, time.time() - t0)
        return max(3.0, total_budget - elapsed)

    def _call_openrouter_web(use_plugin: bool) -> dict:
        if not or_key:
            return {"ok": False, "fields": {}, "via": "Thiếu OpenRouter Key", "error": "no key"}
        content = [{"type": "text", "text": user_txt}]
        if img_url_obj is not None and _need_img_for_disambig:
            content.append({"type": "image_url", "image_url": img_url_obj})
        payload = {
            "model": or_mod,
            "temperature": 0.0,
            "max_tokens": 400,
            "reasoning": {"effort": "none"},
            "messages": [
                {"role": "system", "content": _SLIMS_WEB_ENRICH_PROMPT},
                {"role": "user", "content": content},
            ],
        }
        if use_plugin:
            payload["plugins"] = [{"id": "web", "max_results": 1}]
        else:
            payload["response_format"] = {"type": "json_object"}
        headers = {
            "Authorization": f"Bearer {or_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://booksort.local",
            "X-Title": "BookSort AI",
        }
        try:
            resp = sender(OPENROUTER_API_URL, headers=headers, json=payload, timeout=_remaining_timeout())
            ms = int((time.time() - t0) * 1000)
            status = int(getattr(resp, "status_code", 500) or 500)
            if status >= 400:
                return {"ok": False, "fields": {}, "t_api_ms": ms, "via": f"OpenRouter Web HTTP {status}", "error": f"HTTP {status}"}
            rj = resp.json()
            raw_text, ext_err = _extract_openrouter_text(rj)
            if ext_err:
                return {"ok": False, "fields": {}, "t_api_ms": ms, "via": "OpenRouter Web lỗi", "error": ext_err}
            data = _parse_json_dict_safe(raw_text)
            if not isinstance(data, dict):
                return {"ok": False, "fields": {}, "t_api_ms": ms, "via": "OpenRouter Web JSON lỗi", "error": "invalid json"}
            if not str(data.get("isbn") or "").strip() and fallback_isbn:
                data["isbn"] = fallback_isbn
            via_lbl = f"{snippet_src}+OR ({or_mod})" if (not use_plugin and snippet_src) else f"OpenRouter Web ({or_mod})"
            return {
                "ok": True,
                "fields": data,
                "t_api_ms": ms,
                "via": via_lbl,
                "error": "",
                "snippet_count": len(snippets_list),
                "snippet_backend": snippet_src or eff_backend,
                "used_or_plugin": bool(use_plugin),
                "_used_live_search": bool(use_plugin),
            }
        except Exception as e:
            return {"ok": False, "fields": {}, "t_api_ms": int((time.time() - t0) * 1000), "via": "OpenRouter Web lỗi", "error": str(e)}

    def _call_gemini_grounding(use_search_tool: bool = True) -> dict:
        if not gm_key:
            return {"ok": False, "fields": {}, "via": "Thiếu Gemini Key", "error": "no key"}
        parts = [{"text": user_txt}]
        if b64_jpeg and _need_img_for_disambig:
            parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64_jpeg}})
        gen_cfg = {"temperature": 0.0, "maxOutputTokens": 700}
        if not use_search_tool:
            gen_cfg["responseMimeType"] = "application/json"
        payload = {
            "systemInstruction": {"parts": [{"text": _SLIMS_WEB_ENRICH_PROMPT}]},
            "contents": [{"parts": parts}],
            "generationConfig": gen_cfg,
        }
        if use_search_tool:
            payload["tools"] = [{"google_search": {}}]
        try:
            url = GEMINI_API_URL_TEMPLATE.format(model=eff_gm_mod)
            resp = sender(
                url,
                headers={"x-goog-api-key": gm_key, "Content-Type": "application/json"},
                json=payload,
                timeout=_remaining_timeout(),
            )
            ms = int((time.time() - t0) * 1000)
            status = int(getattr(resp, "status_code", 500) or 500)
            if status >= 400:
                return {"ok": False, "fields": {}, "t_api_ms": ms, "via": f"Gemini Web HTTP {status}", "error": f"HTTP {status}"}
            rj = resp.json()
            raw_text, ext_err = _extract_gemini_text(rj)
            if ext_err:
                return {"ok": False, "fields": {}, "t_api_ms": ms, "via": "Gemini Web lỗi", "error": ext_err}
            data = _parse_json_dict_safe(raw_text)
            if not isinstance(data, dict):
                return {"ok": False, "fields": {}, "t_api_ms": ms, "via": "Gemini Web JSON lỗi", "error": "invalid json"}
            if not str(data.get("isbn") or "").strip() and fallback_isbn:
                data["isbn"] = fallback_isbn
            via_lbl = f"{snippet_src}+Gemini ({eff_gm_mod})" if (not use_search_tool and snippet_src) else f"Gemini Google Search ({eff_gm_mod})"
            return {
                "ok": True,
                "fields": data,
                "t_api_ms": ms,
                "via": via_lbl,
                "error": "",
                "snippet_count": len(snippets_list),
                "snippet_backend": snippet_src or eff_backend,
                "used_or_plugin": False,
                "_used_live_search": bool(use_search_tool),
            }
        except Exception as e:
            return {"ok": False, "fields": {}, "t_api_ms": int((time.time() - t0) * 1000), "via": "Gemini Web lỗi", "error": str(e)}

    def _finalize_and_cache(out_res: dict) -> dict:
        if not isinstance(out_res, dict) or not out_res.get("ok"):
            return out_res
        used_live = bool(out_res.pop("_used_live_search", False))
        sanitized = _sanitize_web_enrich_fields(
            out_res.get("fields") or {},
            snippets_list,
            init,
            used_live_search=used_live,
            fallback_isbn=fallback_isbn,
        )
        if det_fields:
            for _dk in _SLIMS_WEB_ENRICH_KEYS:
                if str(det_fields.get(_dk) or "").strip() and not str(sanitized.get(_dk) or "").strip():
                    sanitized[_dk] = str(det_fields[_dk]).strip()
                elif _dk in ("isbn", "nam_xb", "so_trang", "kho_co_cm", "gia_bia") and str(det_fields.get(_dk) or "").strip():
                    sanitized[_dk] = str(det_fields[_dk]).strip()
        has_meaningful = any(str(sanitized.get(k) or "").strip() for k in _SLIMS_WEB_ENRICH_KEYS if k != "nguon_tra_cuu")
        if not has_meaningful:
            return {
                "ok": False,
                "fields": {},
                "t_api_ms": out_res.get("t_api_ms", int((time.time() - t0) * 1000)),
                "via": out_res.get("via", ""),
                "error": "ungrounded_fields_filtered",
                "snippet_count": out_res.get("snippet_count", len(snippets_list)),
            }
        clean_res = dict(out_res, fields=sanitized)
        if not bypass_cache and not has_explicit_snippets and cache_obj is not None and cache_key:
            raw_isbn = re.sub(r"[^0-9X]", "", str(sanitized.get("isbn") or "").upper())
            if raw_isbn and not _valid_isbn13_chk(raw_isbn):
                return clean_res
            cache_obj.put(cache_key, clean_res, ttl=30.0 * 86400.0)
        return clean_res

    if eff_backend in ("serper", "free", "vn_book_api", "auto"):
        if provider == "gemini" and gm_key and conf.get("slims_force_openrouter") is not True:
            res = _call_gemini_grounding(use_search_tool=False)
            if res.get("ok"):
                return _finalize_and_cache(res)
            if or_key:
                r_or = _call_openrouter_web(use_plugin=False)
                if r_or.get("ok"):
                    return _finalize_and_cache(r_or)
            return res
        elif or_key:
            res = _call_openrouter_web(use_plugin=False)
            if res.get("ok"):
                return _finalize_and_cache(res)
            if gm_key:
                r_gm = _call_gemini_grounding(use_search_tool=False)
                if r_gm.get("ok"):
                    return _finalize_and_cache(r_gm)
            return res
        elif gm_key:
            res = _call_gemini_grounding(use_search_tool=False)
            return _finalize_and_cache(res) if res.get("ok") else res
    elif provider == "gemini" and conf.get("slims_force_openrouter") is not True:
        res = _call_gemini_grounding()
        if res.get("ok"):
            return _finalize_and_cache(res)
        if or_key:
            r_or = _call_openrouter_web(use_plugin=(eff_backend == "openrouter_plugin"))
            if r_or.get("ok"):
                return _finalize_and_cache(r_or)
        return res
    else:
        res = _call_openrouter_web(use_plugin=(eff_backend == "openrouter_plugin"))
        if res.get("ok"):
            return _finalize_and_cache(res)
        if gm_key:
            r_gm = _call_gemini_grounding()
            if r_gm.get("ok"):
                return _finalize_and_cache(r_gm)
        if eff_backend == "openrouter_plugin":
            r_fb = _call_openrouter_web(use_plugin=False)
            return _finalize_and_cache(r_fb) if r_fb.get("ok") else res
        return res
