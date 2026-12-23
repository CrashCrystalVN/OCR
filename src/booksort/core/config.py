# -*- coding: utf-8 -*-
"""Quản lý cấu hình ứng dụng độc lập khỏi giao diện Tkinter."""

import copy
from dataclasses import dataclass, field
import logging
import math

_LOG = logging.getLogger(__name__)


@dataclass
class AppConfig:
    port: str = ""
    cam_idx: object = 0
    active_mode: str = "mode1"
    ai_engine: str = "hybrid"
    roi_mode: str = "auto"
    scan_zone: str = "bottom"
    scan_zone_frac: float = 0.52
    capture_delay_ms: int = 150
    sensor1_delay_ms: int = 0
    sensor2_delay_ms: int = 0
    conveyor_speed: int = 68
    sweep_hold_ms: int = 380
    sensor_debounce_ms: int = 25
    auto_reject_non_book: bool = True
    reject_rev_ms: int = 3000
    stop_to_capture: bool = True
    stop_settle_ms: int = 140
    cloud_provider: str = "gemini"
    classification_sync_enabled: bool = False
    slims_bg_auto_enrich: bool = False
    prewarm_cloud_on_startup: bool = False
    drive_sync_enabled: bool = False
    drive_webhook_url: str = ""
    drive_webhook_token: str = ""
    drive_idle_delay_sec: float = 10.0
    drive_delete_local: bool = True
    preferred_ocr_angle: int = 0
    app_ui_mode: str = "refined"
    web_ui_mode: str = "refined"
    custom_rules: dict = field(default_factory=dict)


def _safe_int(val, default: int) -> int:
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def _safe_float(val, default: float) -> float:
    try:
        res = float(val)
        return res if math.isfinite(res) else default
    except (ValueError, TypeError):
        return default


def collect_app_config(app, core_mod, gv_mod, cam_utils_mod, dsync_mod) -> dict:
    """
    Thu thập từ điển cấu hình hiện tại từ đối tượng app (hoặc bản mock tối thiểu)
    mà không bao giờ ném AttributeError khi thiếu thuộc tính hoặc widget.
    """
    defaults = AppConfig()
    raw_cfg = getattr(app, "config", None)
    cfg = dict(raw_cfg) if isinstance(raw_cfg, dict) else {}

    cfg["port"] = app.port_var.get() if hasattr(app, "port_var") else cfg.get("port", defaults.port)
    if hasattr(app, "cam_entry") and cam_utils_mod is not None:
        parsed_cam = cam_utils_mod.parse_camera_source(app.cam_entry.get().strip(), default=None)
        if parsed_cam is not None:
            cfg["cam_idx"] = parsed_cam

    cfg["active_mode"] = str(getattr(app, "active_mode", cfg.get("active_mode", defaults.active_mode)) or defaults.active_mode)
    cfg["ai_engine"] = str(getattr(app, "ai_engine", cfg.get("ai_engine", defaults.ai_engine)) or defaults.ai_engine)
    cfg["roi_mode"] = str(getattr(app, "roi_mode", cfg.get("roi_mode", defaults.roi_mode)) or defaults.roi_mode)
    cfg["scan_zone"] = str(getattr(app, "scan_zone", cfg.get("scan_zone", defaults.scan_zone)) or defaults.scan_zone)
    cfg["scan_zone_frac"] = round(_safe_float(getattr(app, "scan_zone_frac", cfg.get("scan_zone_frac", defaults.scan_zone_frac)), defaults.scan_zone_frac), 2)
    cfg["capture_delay_ms"] = _safe_int(getattr(app, "capture_delay_ms", cfg.get("capture_delay_ms", defaults.capture_delay_ms)), defaults.capture_delay_ms)
    cfg["sensor1_delay_ms"] = min(2000, max(0, _safe_int(getattr(app, "sensor1_delay_ms", cfg.get("sensor1_delay_ms", defaults.sensor1_delay_ms)), defaults.sensor1_delay_ms)))
    cfg["sensor2_delay_ms"] = min(2000, max(0, _safe_int(getattr(app, "sensor2_delay_ms", cfg.get("sensor2_delay_ms", defaults.sensor2_delay_ms)), defaults.sensor2_delay_ms)))
    cfg["conveyor_speed"] = max(0, min(255, _safe_int(getattr(app, "conveyor_speed", cfg.get("conveyor_speed", defaults.conveyor_speed)), defaults.conveyor_speed)))
    cfg["sweep_hold_ms"] = max(150, min(5000, _safe_int(getattr(app, "sweep_hold_ms", cfg.get("sweep_hold_ms", defaults.sweep_hold_ms)), defaults.sweep_hold_ms)))
    cfg["sensor_debounce_ms"] = max(5, min(200, _safe_int(getattr(app, "sensor_debounce_ms", cfg.get("sensor_debounce_ms", defaults.sensor_debounce_ms)), defaults.sensor_debounce_ms)))
    cfg["classification_sync_enabled"] = bool(getattr(app, "classification_sync_enabled", cfg.get("classification_sync_enabled", defaults.classification_sync_enabled)))
    cfg["slims_bg_auto_enrich"] = bool(getattr(app, "slims_bg_auto_enrich", cfg.get("slims_bg_auto_enrich", defaults.slims_bg_auto_enrich)))
    cfg["prewarm_cloud_on_startup"] = bool(getattr(app, "prewarm_cloud_on_startup", cfg.get("prewarm_cloud_on_startup", defaults.prewarm_cloud_on_startup)))
    cfg["auto_reject_non_book"] = bool(getattr(app, "auto_reject_non_book", cfg.get("auto_reject_non_book", defaults.auto_reject_non_book)))
    cfg["reject_rev_ms"] = _safe_int(getattr(app, "reject_rev_ms", cfg.get("reject_rev_ms", defaults.reject_rev_ms)), defaults.reject_rev_ms)
    cfg["stop_to_capture"] = bool(getattr(app, "stop_to_capture", cfg.get("stop_to_capture", defaults.stop_to_capture)))
    cfg["stop_settle_ms"] = min(800, max(40, _safe_int(getattr(app, "stop_settle_ms", cfg.get("stop_settle_ms", defaults.stop_settle_ms)), defaults.stop_settle_ms) or defaults.stop_settle_ms))

    custom_rules = getattr(app, "custom_rules", cfg.get("custom_rules", {}))
    cfg["custom_rules"] = copy.deepcopy(custom_rules) if isinstance(custom_rules, dict) else {}

    default_subj = getattr(core_mod, "DEFAULT_SUBJECT_RULES", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học"})
    subj_rules = getattr(app, "subject_rules", cfg.get("subject_rules", default_subj))
    cfg["subject_rules"] = dict(subj_rules) if isinstance(subj_rules, dict) else dict(default_subj)

    class_rules = getattr(app, "class_rules", cfg.get("class_rules"))
    if hasattr(core_mod, "normalize_class_quota_rules"):
        cfg["class_rules"] = core_mod.normalize_class_quota_rules(class_rules)
    elif isinstance(class_rules, dict):
        cfg["class_rules"] = copy.deepcopy(class_rules)

    if hasattr(app, "web_switch"):
        cfg["web_lookup"] = bool(app.web_switch.get())
    if hasattr(app, "api_key_entry"):
        app.gemini_api_key = app.api_key_entry.get().strip()
    if hasattr(app, "gemini_model_var"):
        m = app.gemini_model_var.get().strip()
        if m:
            app.gemini_model = m
    if hasattr(app, "or_key_entry"):
        app.openrouter_api_key = app.or_key_entry.get().strip()
    if hasattr(app, "or_model_var"):
        om = app.or_model_var.get().strip()
        if om:
            app.openrouter_model = om
    if hasattr(app, "gemini_timeout_entry"):
        try:
            t = float(app.gemini_timeout_entry.get().strip())
            if t >= 2.0:
                app.gemini_timeout = min(60.0, t)
        except (ValueError, TypeError):
            _LOG.debug("Bỏ qua lỗi (%s:115)", __name__, exc_info=True)
    if hasattr(app, "gbooks_key_entry"):
        app.google_books_api_key = app.gbooks_key_entry.get().strip()
    if hasattr(app, "drive_sync_switch"):
        app.drive_sync_enabled = bool(app.drive_sync_switch.get())
    if hasattr(app, "drive_url_entry"):
        app.drive_webhook_url = app.drive_url_entry.get().strip()
    if hasattr(app, "drive_token_entry"):
        app.drive_webhook_token = app.drive_token_entry.get().strip()
    if hasattr(app, "drive_delay_entry") and dsync_mod is not None:
        app.drive_idle_delay_sec = dsync_mod.clamp_idle_delay(
            app.drive_delay_entry.get().strip(),
            default=getattr(app, "drive_idle_delay_sec", defaults.drive_idle_delay_sec),
        )

    default_or_model = getattr(gv_mod, "DEFAULT_OPENROUTER_MODEL", "google/gemini-2.5-flash-lite")
    default_gem_model = getattr(gv_mod, "DEFAULT_GEMINI_MODEL", "gemini-flash-lite-latest")
    cfg["gemini_api_key"] = str(getattr(app, "gemini_api_key", cfg.get("gemini_api_key", "")) or "")
    cfg["gemini_model"] = str(getattr(app, "gemini_model", cfg.get("gemini_model", default_gem_model)) or default_gem_model)
    cfg["gemini_timeout"] = _safe_float(getattr(app, "gemini_timeout", cfg.get("gemini_timeout", 6.0)), 6.0)
    cfg["cloud_provider"] = str(getattr(app, "cloud_provider", cfg.get("cloud_provider", defaults.cloud_provider)) or defaults.cloud_provider)
    cfg["openrouter_api_key"] = str(getattr(app, "openrouter_api_key", cfg.get("openrouter_api_key", "")) or "")
    cfg["openrouter_model"] = str(getattr(app, "openrouter_model", cfg.get("openrouter_model", default_or_model)) or default_or_model)
    cfg["google_books_api_key"] = str(getattr(app, "google_books_api_key", cfg.get("google_books_api_key", "")) or "")
    cfg["drive_sync_enabled"] = bool(getattr(app, "drive_sync_enabled", cfg.get("drive_sync_enabled", defaults.drive_sync_enabled)))
    cfg["drive_webhook_url"] = str(getattr(app, "drive_webhook_url", cfg.get("drive_webhook_url", defaults.drive_webhook_url)) or "")
    cfg["drive_webhook_token"] = str(getattr(app, "drive_webhook_token", cfg.get("drive_webhook_token", defaults.drive_webhook_token)) or "")
    cfg["drive_idle_delay_sec"] = _safe_float(getattr(app, "drive_idle_delay_sec", cfg.get("drive_idle_delay_sec", defaults.drive_idle_delay_sec)), defaults.drive_idle_delay_sec)
    cfg["drive_delete_local"] = bool(getattr(app, "drive_delete_local", cfg.get("drive_delete_local", defaults.drive_delete_local)))
    cfg["preferred_ocr_angle"] = _safe_int(getattr(app, "_preferred_ocr_angle", cfg.get("preferred_ocr_angle", defaults.preferred_ocr_angle)), defaults.preferred_ocr_angle)
    raw_ui_mode = str(getattr(app, "web_ui_mode", cfg.get("web_ui_mode", defaults.web_ui_mode)) or defaults.web_ui_mode).strip().lower()
    cfg["web_ui_mode"] = "classic" if raw_ui_mode == "classic" else "refined"
    raw_app_mode = str(getattr(app, "app_ui_mode", cfg.get("app_ui_mode", defaults.app_ui_mode)) or defaults.app_ui_mode).strip().lower()
    cfg["app_ui_mode"] = "classic" if raw_app_mode == "classic" else "refined"
    return cfg
