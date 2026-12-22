# -*- coding: utf-8 -*-
"""Explicit runtime state dataclass for ModernBookSortApp.

Documents and centralizes the core configuration, routing, camera, hardware, and scan
state shared across UI panels and pipeline/hardware mixins.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import queue
import threading
from typing import Any


@dataclass
class AppState:
    """Central explicit state container attached to ``app.state``."""

    active_mode: str = "mode1"
    ai_engine: str = "hybrid"
    cloud_provider: str = "gemini"
    gemini_model: str = "gemini-flash-lite-latest"
    openrouter_model: str = "google/gemini-2.5-flash-lite"
    decision_model: str = "typesafe/jev-1.14"
    gemini_timeout: float = 10.0

    roi_mode: str = "auto"
    scan_zone: str = "bottom"
    scan_zone_frac: float = 0.52
    capture_delay_ms: int = 180
    conveyor_speed: int = 68
    stop_to_capture: bool = True
    stop_settle_ms: int = 140
    auto_reject_non_book: bool = True

    enable_phash_cache: bool = True
    tracking_active: bool = False
    scan_seq: int = 0
    last_scan: dict[str, Any] | None = None
    history: list[dict[str, Any]] = field(default_factory=list)

    scans_lock: threading.Lock = field(default_factory=threading.Lock)
    models_ready: threading.Event = field(default_factory=threading.Event)
    ui_q: queue.Queue = field(default_factory=queue.Queue)
    closing: bool = False
