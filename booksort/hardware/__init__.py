# -*- coding: utf-8 -*-
"""Giao tiếp phần cứng & phân tích giao thức Serial ESP32 (lazy export)."""

from .esp32_protocol import (
    SERIAL_CRITICAL_CMDS,
    classify_esp_line_event,
    compute_checksum,
    decode_serial_cmd,
    encode_serial_cmd,
    is_critical_serial_cmd,
    parse_esp_status_line,
)

__all__ = [
    "CameraPreviewMixin",
    "SERIAL_CRITICAL_CMDS",
    "SerialHardwareMixin",
    "classify_esp_line_event",
    "compute_checksum",
    "decode_serial_cmd",
    "encode_serial_cmd",
    "is_critical_serial_cmd",
    "parse_esp_status_line",
]


def __getattr__(name):
    if name == "CameraPreviewMixin":
        from .camera_mixin import CameraPreviewMixin
        return CameraPreviewMixin
    if name == "SerialHardwareMixin":
        from .serial_mixin import SerialHardwareMixin
        return SerialHardwareMixin
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
