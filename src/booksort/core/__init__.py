# -*- coding: utf-8 -*-
"""Tiện ích I/O, cấu hình và điều phối cốt lõi (không phụ thuộc UI)."""

from .circuit_breaker import CloudCircuitBreaker
from .config import AppConfig, collect_app_config
from .io_utils import atomic_write_json
from .shelf_locator import resolve_shelf_location
from .telemetry import build_scan_telemetry, infer_tier_hit, summarize_telemetry

__all__ = [
    "AppConfig",
    "CloudCircuitBreaker",
    "atomic_write_json",
    "build_scan_telemetry",
    "collect_app_config",
    "infer_tier_hit",
    "resolve_shelf_location",
    "summarize_telemetry",
]
