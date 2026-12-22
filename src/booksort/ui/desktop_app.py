#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BookSort AI — Giao diện hiện đại, tối giản, bo tròn (CustomTkinter)
Sử dụng trực tiếp lõi OCR, Fast-Rule, ML, Google Gemini Vision (Cloud) và giao thức ESP32 V2 (FIFO + NVS).
"""

import io
import os
import re
import copy
import math
import time
import wave
import queue
import struct
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import logging

_LOG = logging.getLogger(__name__)
try:
    import winsound
except ImportError:
    winsound = None
from tkinter import ttk, messagebox, filedialog
import tkinter as tk

import cv2
import numpy as np
from PIL import Image
import serial  # noqa: F401
import customtkinter as ctk

from booksort.ocr import core as core
from booksort.data import book_lookup as blookup
from booksort.hardware import camera_utils as cam_utils
from booksort.data import drive_cache_sync as dsync
from booksort.vision import gemini_vision as gv
from booksort.library import db as ldb
from booksort.hardware import phone_cam_server as phone_cam
from booksort.core.config import collect_app_config
from booksort.data import ScanLoggingMixin
from booksort.hardware import CameraPreviewMixin, SerialHardwareMixin
from booksort.hardware.route_tracker import get_route_tracker, resolve_app_route_ttl_s
from booksort.hardware.esp32_protocol import (
    SERIAL_CRITICAL_CMDS as _SERIAL_CRITICAL_CMDS,  # noqa: F401
    is_critical_serial_cmd as _is_critical_serial_cmd_impl,
)
from booksort.vision import ClassificationPipelineMixin
from booksort.ui.station_monitor import StationMonitor
from booksort.ui.theme import (
    C_AMBER, C_AMBER_H, C_BG, C_BORDER, C_CARD, C_EMERALD, C_EMERALD_H,
    C_HOVER, C_INDIGO, C_INDIGO_DK, C_INDIGO_DK_H, C_INDIGO_H, C_INK, C_MUTED,
    C_ROSE, C_ROSE_H, C_SIDEBAR, C_SKY, C_SKY_DK, C_SKY_DK_H, C_SKY_H,
    C_SURFACE, C_TEXT, MAX_HISTORY_ITEMS, PREVIEW_DISP_H, PREVIEW_DISP_W,
    PREVIEW_H, PREVIEW_W,
)

_ALARM_WAV_CACHE = {}
_ALARM_LAST_TS = {}
_ALARM_LOCK = threading.Lock()
_ESP_LOG_LOCK = threading.Lock()
_ESP_LOG_MAX_BYTES = 2 * 1024 * 1024


def _is_critical_serial_cmd(cmd: str) -> bool:
    return _is_critical_serial_cmd_impl(cmd)


def _friendly_via_label(via: str) -> str:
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
        if "+ Danh mục" in v or "+ Fast-Rule" in v or "Mode" in v:
            return "Hybrid Cloud (đã kiểm chứng)"
        return "Hybrid Cloud"
    if "OpenRouter" in v or "Gemini" in v:
        if "+ Danh mục" in v or "+ Fast-Rule" in v or "Mode" in v or "+ Tra cứu" in v or "+ Luật giá" in v:
            return "Cloud AI (đã kiểm chứng)"
        return "Cloud AI"
    if v in ("Mode 1 Strict", "Mode 5 Strict", "Mode 3 Reject"):
        return "Quy tắc chế độ"
    if v.startswith("Offline CV"):
        return "Thị giác cục bộ"
    return v


def _friendly_bin_name(bin_code: str, bins_dict: dict = None) -> tuple[str, str, str]:
    c = str(bin_code or "").strip().upper()
    if c == "1R":
        lbl = (bins_dict or {}).get("1R", ("Ngăn 1", ""))[0] if isinstance(bins_dict, dict) else "Ngăn 1"
        return "[NGĂN 1]", "b_1r", str(lbl or "Ngăn 1")
    if c == "2R":
        lbl = (bins_dict or {}).get("2R", ("Ngăn 2", ""))[0] if isinstance(bins_dict, dict) else "Ngăn 2"
        return "[NGĂN 2]", "b_2r", str(lbl or "Ngăn 2")
    if c == "PASS":
        lbl = (bins_dict or {}).get("PASS", ("Ngăn 3", ""))[0] if isinstance(bins_dict, dict) else "Ngăn 3"
        return "[NGĂN 3]", "b_pass", str(lbl or "Ngăn 3")
    if c == "REJECT":
        return "[ĐI LÙI]", "b_rej", "Đi lùi trả lại"
    if c == "STOP":
        return "[DỪNG]", "b_err", "Dừng băng tải"
    return "[TRỐNG]", "b_sys", "Bỏ qua"


_LOG_PILL_STYLE = {
    "b_1r": ("#0E2740", "#7DD3FC", "#38BDF8"),
    "b_2r": ("#2A2211", "#FDE047", "#FBBF24"),
    "b_pass": ("#0D2E26", "#6EE7B7", "#34D399"),
    "b_rej": ("#331722", "#FDA4AF", "#FB7185"),
    "b_err": ("#3A1220", "#FDA4AF", "#F43F5E"),
    "b_warn": ("#2A2211", "#FCD34D", "#F59E0B"),
    "b_ok": ("#0D2E24", "#6EE7B7", "#10B981"),
    "b_hw": ("#1B2350", "#A5B4FC", "#818CF8"),
    "b_sys": ("#1B2A44", "#C3D2EA", "#7C93B4"),
}

_BADGE_TO_PILL = {
    "[NGĂN 1]": "Ngăn 1",
    "[NGĂN 2]": "Ngăn 2",
    "[NGĂN 3]": "Ngăn 3",
    "[ĐI LÙI]": "Đi lùi",
    "[DỪNG]": "Dừng",
    "[TRỐNG]": "Trống",
    "[TRẠM 1]": "Trạm 1",
    "[TAY GẠT]": "Tay gạt",
    "[HOÀN TẤT]": "Hoàn tất",
    "[PHẦN CỨNG]": "Băng tải",
    "[CẢNH BÁO]": "Cảnh báo",
    "[LỖI]": "Lỗi",
    "[CAMERA]": "Camera",
    "[ĐỒNG BỘ]": "Trang Web",
    "[SẴN SÀNG]": "Sẵn sàng",
    "[HỆ THỐNG]": "Hệ thống",
    "[CHI TIẾT]": "Kỹ thuật",
    "[TÍN HIỆU]": "Tín hiệu",
}


def format_friendly_log_entry(source: str, raw_msg: str, bins_dict: dict = None) -> dict:
    """Chuyển dòng log kỹ thuật sang định dạng nhật ký hoạt động trực quan, dễ hiểu cho người dùng."""
    s_raw = str(raw_msg or "").strip()
    m_ts = re.match(r"^(\d{2}:\d{2}:\d{2})\s+(.*)$", s_raw)
    if m_ts:
        ts, body = m_ts.group(1), m_ts.group(2).strip()
    else:
        ts, body = time.strftime("%H:%M:%S"), s_raw

    def _pack(
        category: str,
        badge: str,
        badge_tag: str,
        title: str,
        detail: str = "",
        show: bool = True,
        dedup: str = None,
        pill_label: str = None,
    ):
        p_bg, p_fg, acc = _LOG_PILL_STYLE.get(badge_tag, _LOG_PILL_STYLE["b_sys"])
        return {
            "ts": ts,
            "source": source,
            "category": category,
            "badge": badge,
            "badge_tag": badge_tag,
            "pill_label": pill_label or _BADGE_TO_PILL.get(badge, badge.strip("[]").capitalize()),
            "pill_bg": p_bg,
            "pill_fg": p_fg,
            "accent": acc,
            "title": title,
            "detail": detail,
            "raw": body,
            "show_in_friendly": show,
            "dedup_key": dedup or f"{source}:{category}:{badge}:{title}",
        }

    # 1. Lọc nhiễu kỹ thuật nội bộ khỏi chế độ Dễ hiểu (vẫn xem được ở Kỹ thuật)
    diag_prefixes = (
        "[ERR_OCR_LOW_CONF]", "[ERR_OCR_EMPTY]", "[ERR_OCR_NOISE]",
        "[ERR_AI_OCR_TIMEOUT_BUDGET]", "[ROI Fallback]",
        "[Mode 1 Nghiêm ngặt]", "[Mode 2 hiệu chỉnh]", "[Mode 3 Danh mục SGK]",
        "[Mode 3 Fast-Rule]", "[Mode 3 đối chiếu]", "[Mode 3 Đi lùi]",
        "[Mode 5 hiệu chỉnh]", "[Tra cứu] Đang tra cứu ", "[Dự phòng] ",
        "[ESP] Firmware ESP32 chưa nạp",
    )
    if (
        body.startswith(diag_prefixes)
        or body.startswith("[Hybrid] EasyOCR ")
        or body.startswith("[Hybrid] Mode 3 quy tắc")
        or body.startswith("[Camera] Đang tự động dò")
        or body.startswith("[Camera] Tìm thấy ")
        or body.startswith("Đang nạp EasyOCR")
        or body.startswith("[Local AI] Đã kết nối mô hình ngữ nghĩa")
        or body.startswith("[Local AI] Đã nạp ")
    ):
        return _pack("diag", "[CHI TIẾT]", "b_sys", body, show=False)

    if source == "esp" and (
        body.startswith("SENSORS:")
        or body.startswith("ACK:")
        or body.startswith("-> Gửi lệnh ")
        or body.startswith("→ Gửi lệnh ")
        or body.startswith("[CB17]")
        or body.startswith("[ESP] Vật/nhiễu đi qua Cảm biến 17")
        or body.startswith("[Bỏ qua] Bỏ qua kích Trạm 1")
    ):
        return _pack("diag", "[TÍN HIỆU]", "b_hw", body, show=False)

    # 2. Kết quả phân loại sách / vật thể (hiển thị nổi bật, dễ đọc)
    m_ocr = re.match(r"^OCR\s*\(([^)]+)\):\s*(.*?)\s*→\s*(1R|2R|PASS|REJECT|STOP|EMPTY)\s*\[([^\]]+)\]\s*\(([^)]+)\)$", body)
    if m_ocr:
        conf_s, title_s, code_s, via_s, ms_s = m_ocr.groups()
        badge, btag, target_lbl = _friendly_bin_name(code_s, bins_dict)
        clean_t = "Sách chưa rõ tên" if title_s.strip() in ("", "(trống)", "(không rõ)") else title_s.strip()
        return _pack("scan", badge, btag, f"{clean_t}  →  {target_lbl}", f"{_friendly_via_label(via_s)} · {ms_s} · Độ tin cậy {conf_s}", show=True, dedup=None)

    m_cloud = re.match(r"^\[Cloud\]\s*Gemini\s*\(([^)]+)\):\s*(.*?)\s*→\s*(1R|2R|PASS|REJECT|STOP|EMPTY)\s*\[([^\]]+)\]\s*\(([^)]+)\)$", body)
    if m_cloud:
        conf_s, title_s, code_s, via_s, ms_s = m_cloud.groups()
        badge, btag, target_lbl = _friendly_bin_name(code_s, bins_dict)
        clean_t = "Sách chưa rõ tên" if title_s.strip() in ("", "(trống)", "(không rõ)") else title_s.strip()
        return _pack("scan", badge, btag, f"{clean_t}  →  {target_lbl}", f"{_friendly_via_label(via_s)} · {ms_s} · Độ tin cậy {conf_s}", show=True, dedup=None)

    m_hyb = re.match(r"^\[Hybrid\]\s*Cứu thành công\s*\(([^)]+)\):\s*(.*?)\s*→\s*(1R|2R|PASS|REJECT|STOP|EMPTY)\s*\(([^)]+)\)$", body)
    if m_hyb:
        conf_s, title_s, code_s, ms_s = m_hyb.groups()
        badge, btag, target_lbl = _friendly_bin_name(code_s, bins_dict)
        clean_t = "Sách chưa rõ tên" if title_s.strip() in ("", "(trống)", "(không rõ)") else title_s.strip()
        return _pack("scan", badge, btag, f"{clean_t}  →  {target_lbl}", f"AI Kết hợp Cloud · {ms_s} · Độ tin cậy {conf_s}", show=True, dedup=None)

    m_ph = re.match(r"^\[pHash Cache\]\s*(.*?)\s*→\s*(1R|2R|PASS|REJECT|STOP|EMPTY)\s*\(([^)]+)\)$", body)
    if m_ph:
        title_s, code_s, ms_s = m_ph.groups()
        badge, btag, target_lbl = _friendly_bin_name(code_s, bins_dict)
        clean_t = "Bìa lặp lại" if title_s.strip() in ("", "(không rõ)") else title_s.strip()
        return _pack("scan", badge, btag, f"{clean_t}  →  {target_lbl}", f"Nhớ nhanh bìa lặp · {ms_s}", show=True, dedup=None)

    m_rule_rev = re.match(r"^\[Đảo ngược băng tải\]\s*Sách ngoài quy tắc\s*\((.*?)\)\s*→\s*Đi lùi loại bỏ\s*\[([^\]]+)\]\s*\(([^)]+)\)$", body)
    if m_rule_rev:
        name_s, via_s, ms_s = m_rule_rev.groups()
        return _pack("scan", "[ĐI LÙI]", "b_rej", f"{name_s}  →  Đi lùi trả lại (ngoài quy tắc)", f"{_friendly_via_label(via_s)} · {ms_s}", show=True, dedup=None)

    m_nb = re.match(r"^\[Vật lạ\]\s*Vật không phải sách\s*\((.*?)\)\s*→\s*Đảo ngược băng tải loại bỏ\s*\[([^\]]+)\]\s*\(([^)]+)\)$", body)
    if m_nb:
        item_s, via_s, ms_s = m_nb.groups()
        return _pack("scan", "[ĐI LÙI]", "b_rej", f"Vật lạ ({item_s})  →  Chạy lùi đẩy ra", f"{_friendly_via_label(via_s)} · {ms_s}", show=True, dedup=None)

    if body.startswith("[Vật lạ] Đã BẬT"):
        return _pack("sys", "[HỆ THỐNG]", "b_ok", "Đã bật tự động đẩy vật lạ ra ngoài", "Dừng băng tải an toàn và báo còi nếu có sách khác", show=True, pill_label="Cài đặt")

    m_stop = re.match(r"^\[Mode 3 Dừng băng tải\]\s*(.*?)\s*→\s*CONV_OFF.*\[([^\]]+)\]\s*\(([^)]+)\)$", body)
    if m_stop:
        item_s, via_s, ms_s = m_stop.groups()
        return _pack("scan", "[DỪNG]", "b_err", f"{item_s}  →  Dừng băng tải an toàn", f"{_friendly_via_label(via_s)} · {ms_s}", show=True, dedup=None)

    if body.startswith("[Trống] Băng tải trống"):
        return _pack("scan", "[TRỐNG]", "b_sys", "Băng tải trống qua Trạm 1 — tự động bỏ qua", show=True)

    # 3. Sự kiện phần cứng & băng tải (ESP32)
    if body.startswith("[ESP] Trạm 1 kích hoạt"):
        return _pack("hw", "[TRẠM 1]", "b_hw", "Phát hiện vật tại Trạm 1", "Đang chụp ảnh và phân tích bằng AI", show=True)
    if body.startswith("[Servo 1]"):
        return _pack("hw", "[TAY GẠT]", "b_hw", "Tay gạt 1 đang đẩy sách vào Ngăn 1", show=True)
    if body.startswith("[Servo 2]"):
        return _pack("hw", "[TAY GẠT]", "b_hw", "Tay gạt 2 đang đẩy sách vào Ngăn 2", show=True)
    m_done = re.match(r"^\[OK\]\s*Hoàn thành phân loại\s*(1R|2R|PASS)$", body)
    if m_done:
        lbl_done = {"1R": "Ngăn 1", "2R": "Ngăn 2", "PASS": "Ngăn 3"}[m_done.group(1)]
        return _pack("hw", "[HOÀN TẤT]", "b_ok", f"Đã đưa sách vào {lbl_done} thành công", show=True)
    if body.startswith("[Đi lùi] Băng tải đang đi lùi"):
        return _pack("hw", "[ĐI LÙI]", "b_rej", "Băng tải đang chạy lùi để trả sách ngoài quy tắc", show=True)
    if body.startswith("[Vật lạ] Băng tải đang đảo ngược"):
        return _pack("hw", "[ĐI LÙI]", "b_rej", "Băng tải đang chạy lùi để đẩy vật lạ ra ngoài", show=True)
    if body.startswith("[OK] Đã trả sách"):
        return _pack("hw", "[HOÀN TẤT]", "b_ok", "Đã trả sách về đầu băng tải — tiếp tục chạy", show=True)
    if body.startswith("[OK] Đã đảo ngược loại bỏ vật lạ"):
        return _pack("hw", "[HOÀN TẤT]", "b_ok", "Đã đẩy vật lạ ra khỏi băng tải — tiếp tục chạy", show=True)
    m_dly_flash = re.match(r"^\[ESP\]\s*Đã lưu Flash trễ cảm biến:\s*CB1=(\d+)ms,\s*CB2=(\d+)ms", body)
    if m_dly_flash:
        d1, d2 = m_dly_flash.groups()
        return _pack("hw", "[PHẦN CỨNG]", "b_hw", "Đã lưu độ trễ cảm biến 1 & 2", f"CB Ngăn 1: {d1} ms · CB Ngăn 2: {d2} ms", show=True, pill_label="Băng tải")
    if re.match(r"^Đã kết nối\s+\S+\s*@\s*\d+", body) or body.startswith("Đã kết nối "):
        return _pack("hw", "[PHẦN CỨNG]", "b_hw", "Đã kết nối băng tải tự động", "Sẵn sàng điều khiển cần gạt và cảm biến", show=True, pill_label="Băng tải")
    if body.startswith("[ESP] Đã lưu Flash"):
        return _pack("hw", "[PHẦN CỨNG]", "b_hw", "Đã lưu góc gạt cho băng tải", "Thông số cần gạt đã được ghi nhớ vào mạch", show=True, pill_label="Băng tải")

    # 4. Cảnh báo, an toàn & lỗi cần chú ý
    if (
        body.startswith("[ERR_")
        or body.startswith("[CẢNH BÁO]")
        or body.startswith("[LỖI]")
        or body.startswith("[KHẨN CẤP]")
        or body.startswith("[AN TOÀN")
        or body.startswith("[VẬT LẠ GẦN CUỐI]")
        or body.startswith("[Bù trễ]")
        or body.startswith("[Cứu gạt]")
        or body.startswith("[Auto-Offline]")
        or body.startswith("Lỗi xử lý:")
        or body.startswith("Không mở được Camera")
    ):
        if "[Bù trễ]" in body:
            return _pack("hw", "[PHẦN CỨNG]", "b_hw", "Sách đi hơi nhanh — tự động chuyển sang Ngăn 2", show=True, pill_label="Băng tải")
        if "[Cứu gạt]" in body:
            return _pack("hw", "[PHẦN CỨNG]", "b_hw", "Đã kịp thời kích hoạt tay gạt Ngăn 2", show=True, pill_label="Băng tải")
        if "ERR_NET_OFFLINE_FALLBACK" in body or body.startswith("[Auto-Offline]"):
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Mạng Cloud tạm gián đoạn — tự động dùng AI tại máy", "Hệ thống vẫn tiếp tục phân loại bình thường", show=True, pill_label="Cảnh báo")
        if "[Hybrid] Gemini không phản hồi" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Mạng Cloud phản hồi chậm — tiếp tục dùng AI tại máy", "Không làm gián đoạn băng tải", show=True, pill_label="Cảnh báo")
        if "Vật lạ đã chạy sát cuối băng tải" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Phát hiện vật lạ gần cuối băng tải — đã dừng an toàn", "Vui lòng lấy vật lạ ra khỏi băng tải", show=True, pill_label="Cảnh báo")
        if "hàng đợi FIFO khi gặp vật lạ" in body or "chờ AI phía sau vật lạ" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Tạm dừng băng tải an toàn khi phát hiện vật lạ", "Vui lòng lấy vật lạ ra rồi bấm tiếp tục", show=True, pill_label="Cảnh báo")
        if "DỪNG KHẨN CẤP" in body:
            return _pack("warn", "[LỖI]", "b_err", "Băng tải đã dừng khẩn cấp", "Kiểm tra băng tải trước khi khởi động lại", show=True, pill_label="Lỗi")
        if "Lệnh 1R về sau khi sách đã qua Cảm biến 17" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Phản hồi hơi chậm — đã bỏ qua lượt gạt Ngăn 1 để tránh gạt nhầm", show=True, pill_label="Cảnh báo")
        if "tràn hàng đợi FIFO" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Sách đưa vào quá nhanh — vui lòng đặt cách đều hơn", show=True, pill_label="Cảnh báo")
        if "Cổng Serial bị nghẽn ghi" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Kết nối cáp băng tải bị gián đoạn", "Kiểm tra lại dây cáp USB cắm vào máy tính", show=True, pill_label="Cảnh báo")
        if "Không phát hiện thấy camera nào" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Chưa tìm thấy camera kết nối", "Kiểm tra lại dây cắm webcam", show=True, pill_label="Cảnh báo")
        if body.startswith("Không mở được Camera"):
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Không mở được camera giám sát", "Kiểm tra camera có đang bị ứng dụng khác dùng không", show=True, pill_label="Cảnh báo")
        if "Đang TẮT tự xử lý vật lạ" in body or "Đã TẮT tự xử lý vật lạ" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Đã tắt tự động đẩy vật lạ ra ngoài", "Vật lạ sẽ đi theo ngăn mặc định", show=True, pill_label="Cảnh báo")

        clean_w = re.sub(r"^\[ERR_[A-Z0-9_]+\]\s*", "", body)
        clean_w = re.sub(r"^(?:HARDWARE|AI EasyOCR|AI Gemini Cloud|AI Cloud|OpenRouter Cloud|ESP32 / Serial|Mạng / Cloud|Cảm biến băng tải|Băng tải / FIFO):\s*", "", clean_w)
        clean_w = clean_w.replace("→ Khắc phục: Kiểm tra debug_errors.log để xem chi tiết.", "").strip()
        clean_w = re.sub(r"\s*\|\s*(?:last_err|model|port|bin|sensor|frame)=.*$", "", clean_w).strip()
        for tag_rm in ("[CẢNH BÁO] ", "[LỖI] ", "[KHẨN CẤP] ", "[Auto-Offline] "):
            if clean_w.startswith(tag_rm):
                clean_w = clean_w[len(tag_rm):].strip()
        is_crit = any(k in body for k in ("[LỖI]", "[KHẨN CẤP]", "ERR_HW_CAM_STALE", "ERR_HW_CAM_NO_FRAME", "ERR_HW_SENSOR_JAM", "ERR_HW_SERIAL_WRITE_FAIL", "ERR_HW_SERIAL_PERMISSION"))
        badge = "[LỖI]" if is_crit else "[CẢNH BÁO]"
        btag = "b_err" if is_crit else "b_warn"
        return _pack("warn", badge, btag, clean_w, show=True)

    # 5. Thông báo khởi động, cấu hình & học máy (ngắn gọn, 0 thuật ngữ kỹ thuật)
    if body.startswith("[Cloud] Sẵn sàng chế độ 100% Cloud"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "Hệ thống AI đã sẵn sàng phân loại", "Đang sử dụng chế độ nhận diện Cloud", show=True, pill_label="AI Sẵn sàng")
    if body.startswith("[OK] EasyOCR sẵn sàng"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "AI dự phòng tại máy đã sẵn sàng", "Hoạt động ổn định ngay cả khi mất mạng", show=True, pill_label="AI Sẵn sàng")
    if body.startswith("[OK] Kết nối Gemini Cloud đã phục hồi"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "Kết nối AI Cloud đã hoạt động trở lại", show=True, pill_label="AI Sẵn sàng")
    if body.startswith("[Hybrid] Đã bật chế độ HYBRID"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "Đã bật chế độ AI Kết hợp thông minh", "Phối hợp nhận diện tại máy và hỗ trợ Cloud", show=True, pill_label="AI Sẵn sàng")
    if body.startswith("[Cloud] Đã chuyển sang động cơ Cloud Vision"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "Đã chuyển sang chế độ AI Cloud", "Ưu tiên độ chính xác cao khi có mạng", show=True, pill_label="AI Sẵn sàng")
    if body.startswith("[AI] Đã chuyển sang động cơ AI Cục Bộ"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "Đã chuyển sang chế độ Ngoại tuyến", "Chạy hoàn toàn trên máy, không cần mạng", show=True, pill_label="AI Sẵn sàng")
    if body.startswith("[Cloud] Đã chọn model Cloud:") or body.startswith("[Cloud] Đã chọn Cloud chính:"):
        return _pack("sys", "[HỆ THỐNG]", "b_sys", "Đã cập nhật thiết lập AI Cloud", show=True, pill_label="Cài đặt")
    if body.startswith("[OK] Đã lưu cấu hình Cloud:") or body == "[OK] Đã lưu Google Books API Key":
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "Đã lưu cài đặt kết nối AI", show=True, pill_label="Cài đặt")
    if body.startswith("[OK] Test Gemini Vision thành công") or body.startswith("[OK] Test OpenRouter Vision thành công"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "Kiểm tra kết nối Cloud thành công", show=True, pill_label="AI Sẵn sàng")

    if body.startswith("[Camera] Đã mở "):
        return _pack("sys", "[CAMERA]", "b_ok", "Đã bật camera giám sát", "Sẵn sàng chụp ảnh bìa sách", show=True, pill_label="Camera")
    if body.startswith("[ROI] Đã đặt Vùng Quét Trạm 1:"):
        zone_txt = body.split(":", 1)[1].strip()
        return _pack("sys", "[CAMERA]", "b_sys", "Đã đổi vùng quét trên băng tải", zone_txt, show=True, pill_label="Camera")

    if body.startswith("[Dashboard] Đã mở Màn hình Ban Giám Khảo"):
        return _pack("sys", "[HỆ THỐNG]", "b_hw", "Đã mở Màn hình Ban Giám Khảo", "Chế độ theo dõi trực tiếp (chỉ xem)", show=True, pill_label="Màn hình BGK")
    if body.startswith("[Dashboard] Đã mở Live Dashboard"):
        return _pack("sys", "[HỆ THỐNG]", "b_hw", "Đã mở trang Quản lý Thư viện", "Tự động đồng bộ trên trình duyệt", show=True, pill_label="Trang Web")
    if body.startswith("[Đồng bộ Web]"):
        if "tải lại bộ nhớ" in body:
            return _pack("sys", "[ĐỒNG BỘ]", "b_hw", "Đã cập nhật dữ liệu sách mới từ Trang Web", show=True, pill_label="Trang Web")
        return _pack("sys", "[ĐỒNG BỘ]", "b_hw", "Đã đồng bộ thiết lập từ Trang Web", show=True, pill_label="Trang Web")

    m_mode = re.match(r"^Chuyển chế độ:\s*(.+)$", body)
    if m_mode:
        return _pack("sys", "[HỆ THỐNG]", "b_hw", "Đã chuyển chế độ phân loại", m_mode.group(1).strip(), show=True, pill_label="Chế độ")

    if body.startswith("[Mode 5]"):
        m_m5 = re.search(r"1R\s*[:=]\s*([^|]+?)\s*\|\s*2R\s*[:=]\s*([^|]+?)\s*\|\s*PASS\s*[:=]\s*([^|]+?)(?:\s*\||$)", body)
        if m_m5:
            s1, s2, s3 = m_m5.group(1).strip(), m_m5.group(2).strip(), m_m5.group(3).strip()
            return _pack("sys", "[HỆ THỐNG]", "b_hw", "Đã cập nhật 3 môn phân loại", f"Ngăn 1: {s1} · Ngăn 2: {s2} · Ngăn 3: {s3}", show=True, pill_label="Chế độ")
        return _pack("sys", "[HỆ THỐNG]", "b_hw", "Đã cập nhật quy tắc phân loại theo môn", show=True, pill_label="Chế độ")

    if body.startswith("[Mode 3] Đã áp dụng mẫu quy tắc nhanh:"):
        lbl_m3 = body.split(":", 1)[1].strip()
        return _pack("sys", "[HỆ THỐNG]", "b_hw", "Đã áp dụng mẫu quy tắc nhanh", lbl_m3, show=True, pill_label="Chế độ")
    if body.startswith("[Mode 3]"):
        return _pack("sys", "[HỆ THỐNG]", "b_hw", "Đã lưu quy tắc phân loại tùy chỉnh", show=True, pill_label="Chế độ")

    m_ok_lbl = re.match(r"^\[OK\]\s*Đã xác nhận\s*'([^']*)'\s*->\s*(1R|2R|PASS|REJECT|STOP|EMPTY)", body)
    if m_ok_lbl:
        bk_t = m_ok_lbl.group(1).strip() or "Sách vừa quét"
        _, _, target_lbl = _friendly_bin_name(m_ok_lbl.group(2), bins_dict)
        return _pack("sys", "[SẴN SÀNG]", "b_ok", f"Đã ghi nhớ: {bk_t} → {target_lbl}", "AI sẽ nhận diện chính xác hơn ở các lần sau", show=True, pill_label="Đã học")

    m_seed = re.match(r"^\[(?:Seed Cover|Dạy mẫu)\]\s*.*?'([^']+)'\s*->\s*(1R|2R|PASS|REJECT|STOP|EMPTY)", body)
    if m_seed:
        bk_t = m_seed.group(1).strip()
        _, _, target_lbl = _friendly_bin_name(m_seed.group(2), bins_dict)
        return _pack("sys", "[SẴN SÀNG]", "b_ok", f"Đã lưu mẫu bìa: {bk_t}", f"Gán mặc định vào {target_lbl}", show=True, pill_label="Đã học")

    if body.startswith("[Camera]"):
        return _pack("sys", "[CAMERA]", "b_sys", body.replace("[Camera] ", ""), show=True)
    if body.startswith("[OK]"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", body.replace("[OK] ", ""), show=True)
    for pref in ("[Hybrid] ", "[Cloud] ", "[AI] ", "[Local AI] ", "[Mode 3] ", "[Mode 5] ", "[Seed Cover] ", "[Dạy mẫu] ", "[Dashboard] ", "[Drive] ", "[Dự phòng] "):
        if body.startswith(pref):
            return _pack("sys", "[HỆ THỐNG]", "b_sys", body[len(pref):], show=True)
    return _pack("sys", "[HỆ THỐNG]", "b_sys", body, show=True)


class _TextboxEntryAdapter:
    """Lớp bọc CTkTextbox để dùng chung API .get() / .delete(0, 'end') / .insert(0, txt) như CTkEntry."""

    def __init__(self, textbox):
        self._tb = textbox
        self._entry = getattr(textbox, "_textbox", textbox)

    def get(self) -> str:
        return self._tb.get("1.0", "end-1c")

    def delete(self, first, last=None):
        f_idx = "1.0" if str(first) == "0" else first
        l_idx = "end" if (last is None or str(last) == "end") else last
        self._tb.delete(f_idx, l_idx)

    def insert(self, index, text: str):
        idx = "1.0" if str(index) == "0" else index
        self._tb.insert(idx, str(text or ""))



def _build_alarm_wav_bytes(kind: str = "siren") -> bytes:
    """Tổng hợp âm thanh còi cảnh báo WAV PCM 16-bit mono trong bộ nhớ (0 phụ thuộc ngoài)."""
    k = "stop" if kind == "stop" else "siren"
    with _ALARM_LOCK:
        cached = _ALARM_WAV_CACHE.get(k)
    if cached is not None:
        return cached

    sr = 22050
    if k == "siren":
        segments = [
            (1100.0, 130, 24000), (1520.0, 130, 24000), (0.0, 75, 0),
            (1100.0, 130, 24000), (1520.0, 130, 24000), (0.0, 75, 0),
            (1100.0, 130, 24000), (1520.0, 130, 24000),
        ]
    else:
        segments = [(920.0, 110, 22000), (0.0, 70, 0), (680.0, 150, 22000)]

    fade_n = max(1, int(sr * 0.005))
    samples = []
    for freq, dur_ms, amp in segments:
        n_samp = max(1, int(sr * dur_ms / 1000.0))
        if freq <= 0.0 or amp <= 0:
            samples.extend([0] * n_samp)
            continue
        two_pi_f_over_sr = 2.0 * math.pi * freq / float(sr)
        for i in range(n_samp):
            env = 1.0
            if i < fade_n:
                env = i / float(fade_n)
            elif i >= n_samp - fade_n:
                env = max(0.0, (n_samp - 1 - i) / float(fade_n))
            val = int(amp * env * math.sin(two_pi_f_over_sr * i))
            samples.append(max(-32767, min(32767, val)))

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    data = buf.getvalue()
    with _ALARM_LOCK:
        _ALARM_WAV_CACHE[k] = data
    return data


def play_pc_alarm_sound(kind: str = "siren", blocking: bool = False) -> bool:
    """Phát còi cảnh báo qua loa máy tính (không chặn luồng UI khi blocking=False)."""
    if os.environ.get("BOOKSORT_MUTE_ALARM") == "1" or winsound is None:
        return False
    k = "stop" if kind == "stop" else "siren"
    now = time.monotonic()
    with _ALARM_LOCK:
        if now - _ALARM_LAST_TS.get(k, 0.0) < 1.2:
            return False
        _ALARM_LAST_TS[k] = now

    def _play():
        try:
            wav_bytes = _build_alarm_wav_bytes(k)
            winsound.PlaySound(wav_bytes, winsound.SND_MEMORY)
        except Exception:
            try:
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:511)", __name__, exc_info=True)

    if blocking:
        _play()
    else:
        threading.Thread(target=_play, daemon=True).start()
    return True


class ModernBookSortApp(
    SerialHardwareMixin,
    CameraPreviewMixin,
    ClassificationPipelineMixin,
    ScanLoggingMixin,
):
    def __init__(self, root: ctk.CTk):
        self.root = root
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.root.title("BookSort AI • Phân Loại Sách Thông Minh")
        try:
            sw = int(self.root.winfo_screenwidth() or 1280)
            sh = int(self.root.winfo_screenheight() or 800)
        except Exception:
            sw, sh = 1280, 800
        # Tk reports physical pixels while CTk geometry takes logical pixels.
        scale = self.root._get_window_scaling()
        fit = min(1.0, (sw - 40) / (1160 * scale), (sh - 70) / (640 * scale))
        if fit < 1:
            ctk.set_widget_scaling(fit)
            ctk.set_window_scaling(fit)
            scale = self.root._get_window_scaling()
        w = min(1320, max(1160, int((sw - 40) / scale)))
        h = min(780, max(640, int((sh - 70) / scale)))
        self.root.geometry(f"{w}x{h}+20+12")
        self.root.minsize(1160, 640)
        self.root.configure(fg_color=C_BG)

        # ---- Khởi tạo cấu hình & động cơ lõi ----
        self.config = self._load_config()
        self._config_mtime = self._read_config_mtime()
        self._last_ext_sync_ts = 0.0
        self.custom_rules = self.config.get("custom_rules", dict(core.DEFAULT_CUSTOM_RULES))
        self._apply_custom_rules(self.custom_rules)
        self.subject_rules = (
            core.normalize_subject_rules(self.config.get("subject_rules"))
            if hasattr(core, "normalize_subject_rules")
            else dict(getattr(core, "DEFAULT_SUBJECT_RULES", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học"}))
        )
        self._apply_subject_rules(self.subject_rules)
        get_route_tracker(self)
        self.class_rules = (
            core.normalize_class_quota_rules(self.config.get("class_rules"))
            if hasattr(core, "normalize_class_quota_rules")
            else copy.deepcopy(getattr(core, "DEFAULT_CLASS_QUOTA_RULES", {}))
        )
        self._apply_class_rules(self.class_rules)
        self.active_mode = self.config.get("active_mode", "mode1")
        if self.active_mode not in core.MODES:
            self.active_mode = "mode1"
        self.ai_engine = self.config.get("ai_engine", "hybrid" if self.config.get("gemini_api_key") else "fast")
        if self.ai_engine not in ("fast", "hybrid", "gemini"):
            self.ai_engine = "fast"
        self.gemini_api_key = str(self.config.get("gemini_api_key") or "").strip()
        self.gemini_model = str(self.config.get("gemini_model") or gv.DEFAULT_GEMINI_MODEL).strip()
        self.cloud_provider = str(self.config.get("cloud_provider") or "gemini").strip().lower()
        if self.cloud_provider not in ("openrouter", "gemini"):
            self.cloud_provider = "gemini"
        self.openrouter_api_key = str(self.config.get("openrouter_api_key") or "").strip()
        self.openrouter_model = str(self.config.get("openrouter_model") or gv.DEFAULT_OPENROUTER_MODEL).strip() or gv.DEFAULT_OPENROUTER_MODEL
        self._show_or_key = False
        self.google_books_api_key = str(self.config.get("google_books_api_key") or "").strip()
        self.book_cache = blookup.BookMetadataCache()
        try:
            self.gemini_timeout = max(2.0, min(60.0, float(self.config.get("gemini_timeout", gv.DEFAULT_GEMINI_TIMEOUT))))
        except Exception:
            self.gemini_timeout = gv.DEFAULT_GEMINI_TIMEOUT
        self._show_api_key = False
        self._show_gbooks_key = False
        self._show_drive_token = False
        self._checking_models = False
        self.drive_sync_enabled = bool(self.config.get("drive_sync_enabled", False))
        self.classification_sync_enabled = bool(self.config.get("classification_sync_enabled", False))
        self.slims_bg_auto_enrich = bool(self.config.get("slims_bg_auto_enrich", False))
        self.prewarm_cloud_on_startup = bool(self.config.get("prewarm_cloud_on_startup", False))
        self.drive_webhook_url = str(self.config.get("drive_webhook_url") or "").strip()
        self.drive_webhook_token = str(self.config.get("drive_webhook_token") or "").strip()
        self.drive_idle_delay_sec = dsync.clamp_idle_delay(self.config.get("drive_idle_delay_sec", 10.0))
        self.drive_delete_local = bool(self.config.get("drive_delete_local", True))
        self.web_ui_mode = "classic" if str(self.config.get("web_ui_mode") or "refined").strip().lower() == "classic" else "refined"
        self.app_ui_mode = "classic" if str(self.config.get("app_ui_mode") or self.web_ui_mode or "refined").strip().lower() == "classic" else "refined"
        self._refined_recent_items = []
        self._gemini_fail_streak = 0
        self._gemini_cooldown_until = 0.0
        self._gemini_fail_threshold = 2
        self._gemini_cooldown_sec = 60.0
        self.roi_mode = self.config.get("roi_mode", "auto")
        self._bg_ref_path = os.path.join(core.BASE_DIR, "bg_reference.jpg")
        self._bg_ref_frame = None
        if os.path.isfile(self._bg_ref_path):
            try:
                self._bg_ref_frame = cv2.imdecode(np.fromfile(self._bg_ref_path, dtype=np.uint8), cv2.IMREAD_COLOR)
            except Exception:
                self._bg_ref_frame = None
        _sz = str(self.config.get("scan_zone", "bottom") or "bottom").strip().lower()
        self.scan_zone = _sz if _sz in ("bottom", "top", "left", "right", "full") else "bottom"
        try:
            self.scan_zone_frac = min(0.85, max(0.35, float(self.config.get("scan_zone_frac", 0.52) or 0.52)))
        except (TypeError, ValueError):
            self.scan_zone_frac = 0.52
        self.capture_delay_ms = int(self.config.get("capture_delay_ms", 180))
        self.sensor1_delay_ms = min(2000, max(0, int(self.config.get("sensor1_delay_ms", 0) or 0)))
        self.sensor2_delay_ms = min(2000, max(0, int(self.config.get("sensor2_delay_ms", 0) or 0)))
        self.conveyor_speed = int(self.config.get("conveyor_speed", 68))
        self.sweep_hold_ms = max(150, min(5000, int(self.config.get("sweep_hold_ms", 380) or 380)))
        self.sensor_debounce_ms = max(5, min(200, int(self.config.get("sensor_debounce_ms", 25) or 25)))
        self.auto_reject_non_book = bool(self.config.get("auto_reject_non_book", True))
        self.reject_rev_ms = int(self.config.get("reject_rev_ms", 3000) or 3000)
        self.stop_to_capture = bool(self.config.get("stop_to_capture", True))
        self.stop_settle_ms = min(800, max(40, int(self.config.get("stop_settle_ms", 140) or 140)))
        self._micro_stop_active = False
        self._micro_stop_lock = threading.Lock()
        self._conveyor_user_stopped = False
        self._capture_session_id = 0

        self.inventory = core.InventoryManager(core.INVENTORY_FILE)
        self.store = core.LearnStore(core.LEARN_FILE)
        self.ml = core.MLClassifier()

        self.ui_q = queue.Queue()
        self.trigger_q = queue.Queue()
        self._io_q = queue.Queue()
        self.lib_db = ldb.get_db()
        self._serial_tx_q = queue.Queue()
        self._serial_connecting = False
        self._serial_connect_seq = 0
        self._serial_tx_fail_streak = 0
        self._bt_ports = set()
        self._ocr_load_lock = threading.Lock()
        self._ocr_loading = False
        self._cam_open_seq = 0
        self._opening_cam_idx = None
        self._last_preview_fid = -1
        self._last_preview_zone_sig = None
        self._last_fps_fid = 0
        self._preview_tick = 0
        self.ser = None
        self.ser_lock = threading.Lock()
        self._serial_tx_lock = threading.Lock()
        self._serial_cmd_seq = 0
        self._config_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self.csv_lock = threading.Lock()
        self.train_lock = threading.Lock()
        self.stats_lock = threading.Lock()
        self.scans_lock = threading.Lock()

        self.reader = None
        self.models_ready = threading.Event()
        self.gpu_active = False
        self.enable_phash_cache = bool(self.config.get("enable_phash_cache", False))
        try:
            pref_cfg = int(self.config.get("preferred_ocr_angle", 0) or 0)
        except Exception:
            pref_cfg = 0
        self._preferred_ocr_angle = pref_cfg if pref_cfg in (0, 90, 180, 270) else 0
        self.cover_bank = core.VisualCoverBank(max_items=520)
        self.cover_cnn = core.CoverCNNClassifier()
        self.enable_local_llm = bool(self.config.get("enable_local_llm", True))
        self.local_llm_model = str(
            self.config.get("local_llm_model", getattr(core, "DEFAULT_LOCAL_LLM_MODEL", "qwen2.5:0.5b"))
            or getattr(core, "DEFAULT_LOCAL_LLM_MODEL", "qwen2.5:0.5b")
        ).strip()
        self._vision_cache = []  # LRU pHash cache theo phiên: tối đa 128 bìa sách gần nhất
        self._vision_cache_max = 128
        self._vision_cache_ttl = 3600.0

        self.last_scan = None
        self.history = []
        self._history_max = MAX_HISTORY_ITEMS
        self._total_scans_count = 0
        self._total_cmd_ms_sum = 0
        self.scan_seq = 0
        self.stats = {k: 0 for k in core.STAT_KEYS}
        self._cloud_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="cloud_vis")

        # Camera & Tracking
        self.cap = None
        self.cam_run = False
        self.cam_lock = threading.Lock()
        self.latest_frame = None
        self.latest_frame_ts = 0.0
        self.frame_id = 0
        self.annotated_until = 0.0
        self.last_roi_info = None
        self.smooth_box = None
        self.tracking_active = False
        self.tracked_roi_full = None
        self.lost_frames = 0
        self.fps_frames = 0
        self.fps_last_time = time.monotonic()
        self.live_fps = 30

        # Hardware / FIFO state
        self.conveyor_running = False
        self.sorting_state = "IDLE"
        self._displayed_scan = self._latest_result = None
        self._review_pinned = False
        self._operator_pending = None
        self._operator_uncertain = False
        self._operator_fault = False
        self._operator_state_lock = threading.RLock()
        self._station_connected = False
        self._station_events = []
        self._station_outcomes = {}
        self._station_reasons = {}
        self._station_pending = {}
        self._station_reset_at = 0.0
        self._station_early = {}
        self._next_station_expiry = 0.0
        self._station_revision = 0
        self._station_status_at = 0.0
        self._station_motion = ""
        self._monitor_queues = [None, None]
        self._monitor_running = None
        self._q1 = "0"
        self._q2 = "0"
        self._reject_block_until = 0.0
        self._last_reject_is_book_rule = False
        self._closing = False
        self._poll_job = None
        self._preview_job = None
        self._last_trigger_ts = 0.0
        self._pending_timers = set()
        self._pending_timers_lock = threading.Lock()
        self.sensor_flash_until = {"s0": 0.0, "s1": 0.0, "s2": 0.0}
        self._log_buf = {"ai": [], "esp": [], "events": []}
        self._active_log_tab = "Tất cả"
        self._log_detail_mode = False
        self._active_page = "operate"
        self._scanning_cameras = False
        self.available_cameras = []
        self.current_cam_idx = None

        # ---- Xây dựng giao diện bo tròn tối giản ----
        self._build_layout()
        self._bind_hotkeys()
        self.root.bind("<F11>", lambda e: self.root.attributes("-fullscreen", not self.root.attributes("-fullscreen")))
        self.root.bind("<Escape>", lambda e: self.root.attributes("-fullscreen", False))
        self._update_station_conveyor(False, False)
        self._switch_page("operate")

        # ---- Khởi chạy dịch vụ nền ----
        self.refresh_ports()
        self._refresh_stats()
        self._refresh_inventory()
        threading.Thread(target=self._retrain_ml, daemon=True).start()
        threading.Thread(target=self._load_models, daemon=True).start()
        self._ai_thread = threading.Thread(target=self._ai_worker, daemon=True)
        self._io_thread = threading.Thread(target=self._io_worker, daemon=True)
        self._tx_thread = threading.Thread(target=self._serial_tx_worker, daemon=True)
        for worker in (self._ai_thread, self._io_thread, self._tx_thread):
            worker.start()
        self.drive_uploader = dsync.DriveCacheUploader(
            db_getter=ldb.get_db,
            scans_dir=core.SCANS_DIR,
            enabled=self.drive_sync_enabled,
            webhook_url=self.drive_webhook_url,
            token=self.drive_webhook_token,
            idle_delay_sec=self.drive_idle_delay_sec,
            delete_local=self.drive_delete_local,
            log_fn=self.log_ai,
        )
        self.drive_uploader.start()

        sel_port = self.port_var.get()
        saved_port = str(self.config.get("port") or "").strip()
        if sel_port and sel_port != "Không có cổng" and (sel_port not in self._bt_ports or sel_port == saved_port):
            self.root.after(450, self.connect_serial)
        self.root.after(150, lambda: self.refresh_cameras(auto_open=True))
        self._poll_ui()
        self._update_preview()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ============================ CẤU HÌNH ============================
    @property
    def current_mode(self):
        return core.MODES.get(self.active_mode, core.MODES["mode1"])

    @property
    def current_bins(self):
        return self.current_mode["bins"]

    @property
    def default_bin(self):
        return self.current_mode["default_bin"]

    def _read_config_mtime(self) -> float:
        try:
            return os.path.getmtime(core.CONFIG_FILE) if os.path.exists(core.CONFIG_FILE) else 0.0
        except OSError:
            return 0.0

    def _load_config(self):
        return gv.load_app_config(core.CONFIG_FILE)

    def _save_config(self):
        cfg_lock = getattr(self, "_config_lock", None)
        ctx = cfg_lock if cfg_lock is not None else None
        try:
            if ctx is not None:
                ctx.acquire()
            with getattr(self, "_quota_lock", nullcontext()):
                self.config = collect_app_config(self, core, gv, cam_utils, dsync)
            _ = core.atomic_save_json  # giữ tham chiếu cho test tương thích
            self.config = gv.save_app_config(core.CONFIG_FILE, dict(self.config))
            self._config_mtime = self._read_config_mtime()
            try:
                _cfg_now = self.config if isinstance(getattr(self, "config", None), dict) else {}
                if _cfg_now.get("classification_sync_enabled", False):
                    from booksort.data import firebase_sync as _fbs
                    _fbs.schedule_judge_live_push()
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:793)", __name__, exc_info=True)
            du = getattr(self, "drive_uploader", None)
            if du is not None:
                du.configure(
                    enabled=self.config["drive_sync_enabled"],
                    webhook_url=self.config["drive_webhook_url"],
                    token=self.config["drive_webhook_token"],
                    idle_delay_sec=self.config["drive_idle_delay_sec"],
                    delete_local=self.config["drive_delete_local"],
                )
        except Exception as e:
            try:
                core.dbglog.log_debug_error("ERR_CFG_SAVE", "Lưu cấu hình thất bại", level="WARNING", err=e)
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:807)", __name__, exc_info=True)
        finally:
            if ctx is not None:
                ctx.release()

    def _sync_external_changes(self) -> bool:
        """Đồng bộ thay đổi từ Web Dashboard (config.json, learned_books.json, inventory.json) vào App Desktop."""
        changed_any = False
        cur_cfg_mt = self._read_config_mtime()
        if cur_cfg_mt > (getattr(self, "_config_mtime", 0.0) + 1e-6):
            try:
                ext_cfg = self._load_config()
                self._config_mtime = self._read_config_mtime()
                if isinstance(ext_cfg, dict):
                    self.config = ext_cfg
                    new_mode = str(ext_cfg.get("active_mode") or self.active_mode).strip().lower()
                    new_eng = str(ext_cfg.get("ai_engine") or self.ai_engine).strip().lower()
                    new_rules = ext_cfg.get("custom_rules")
                    new_srules = ext_cfg.get("subject_rules")
                    new_crules = ext_cfg.get("class_rules")
                    cfg_changed = False

                    if isinstance(new_srules, dict):
                        norm_sr = (
                            core.normalize_subject_rules(new_srules)
                            if hasattr(core, "normalize_subject_rules")
                            else dict(new_srules)
                        )
                        if norm_sr != getattr(self, "subject_rules", None):
                            self._apply_subject_rules(norm_sr)
                            cfg_changed = True
                            threading.Thread(target=self._retrain_ml, daemon=True).start()

                    if isinstance(new_crules, dict):
                        retrain_cr = False
                        with getattr(self, "_quota_lock", nullcontext()):
                            norm_cr = (
                                core.normalize_class_quota_rules(new_crules)
                                if hasattr(core, "normalize_class_quota_rules")
                                else copy.deepcopy(new_crules)
                            )
                            if norm_cr != getattr(self, "class_rules", None):
                                self._apply_class_rules(norm_cr)
                                cfg_changed = True
                                retrain_cr = True
                        if retrain_cr:
                            threading.Thread(target=self._retrain_ml, daemon=True).start()

                    if isinstance(new_rules, dict) and new_rules != getattr(self, "custom_rules", None):
                        self.custom_rules = dict(new_rules)
                        self._apply_custom_rules(self.custom_rules)
                        cfg_changed = True
                        if hasattr(self, "m3_entries"):
                            root = getattr(self, "root", None)
                            focused = root.focus_get() if root is not None else None
                            for k, ent in self.m3_entries.items():
                                inner = getattr(ent, "_entry", ent)
                                if focused is not None and focused in (ent, inner):
                                    continue
                                new_val = str(self.custom_rules.get(k, "") or "")
                                if ent.get() != new_val:
                                    ent.delete(0, "end")
                                    if new_val:
                                        ent.insert(0, new_val)

                    if new_mode in core.MODES and new_mode != self.active_mode:
                        self.active_mode = new_mode
                        cfg_changed = True
                        if hasattr(self, "mode_menu"):
                            lbl_map = getattr(self, "_mode_key_to_label", {})
                            target_lbl = lbl_map.get(new_mode, core.MODES[new_mode]["name"])
                            cur_vals = list(self.mode_menu.cget("values") or [])
                            if target_lbl not in cur_vals:
                                cur_vals.append(target_lbl)
                                self.mode_menu.configure(values=cur_vals)
                                if hasattr(self, "_mode_label_to_key"):
                                    self._mode_label_to_key[target_lbl] = new_mode
                            self.mode_menu.set(target_lbl)
                        threading.Thread(target=self._retrain_ml, daemon=True).start()

                    if new_eng in ("fast", "hybrid", "gemini") and new_eng != self.ai_engine:
                        self.ai_engine = new_eng
                        cfg_changed = True
                        if hasattr(self, "engine_seg"):
                            self.engine_seg.set({"gemini": "Cloud Vision", "hybrid": "Hybrid"}.get(new_eng, "Cục Bộ"))
                        if new_eng in ("hybrid", "fast") and not self.models_ready.is_set() and hasattr(self, "_ensure_ocr_loaded_async"):
                            self._ensure_ocr_loaded_async()
                        if hasattr(self, "_sync_roi_menu_state"):
                            self._sync_roi_menu_state()
                        if hasattr(self, "_refresh_ai_pill"):
                            self._refresh_ai_pill()

                    new_delay = ext_cfg.get("capture_delay_ms")
                    if new_delay is not None:
                        try:
                            nd = max(0, min(2500, int(float(new_delay))))
                            if nd != int(getattr(self, "capture_delay_ms", nd)):
                                self.capture_delay_ms = nd
                                cfg_changed = True
                                if hasattr(self, "delay_lbl"):
                                    self.delay_lbl.configure(text=f"{nd} ms")
                                if hasattr(self, "delay_slider"):
                                    self.delay_slider.set(nd)
                        except Exception:
                            _LOG.debug("Bỏ qua lỗi (%s:907)", __name__, exc_info=True)

                    if "stop_to_capture" in ext_cfg:
                        try:
                            new_stc = bool(ext_cfg.get("stop_to_capture"))
                            if new_stc != bool(getattr(self, "stop_to_capture", True)):
                                self.stop_to_capture = new_stc
                                cfg_changed = True
                                sw = getattr(self, "sw_stop_capture", None)
                                if sw is not None:
                                    if new_stc:
                                        sw.select()
                                    else:
                                        sw.deselect()
                        except Exception:
                            _LOG.debug("Bỏ qua lỗi (%s:922)", __name__, exc_info=True)

                    new_settle = ext_cfg.get("stop_settle_ms")
                    if new_settle is not None:
                        try:
                            ns = max(40, min(800, int(float(new_settle))))
                            if ns != int(getattr(self, "stop_settle_ms", 140)):
                                self.stop_settle_ms = ns
                                cfg_changed = True
                                if hasattr(self, "settle_lbl"):
                                    self.settle_lbl.configure(text=f"{ns} ms")
                                if hasattr(self, "settle_slider"):
                                    self.settle_slider.set(min(400, max(60, ns)))
                        except Exception:
                            _LOG.debug("Bỏ qua lỗi (%s:936)", __name__, exc_info=True)

                    new_prov = str(ext_cfg.get("cloud_provider") or "").strip().lower()
                    if new_prov in ("gemini", "openrouter") and new_prov != getattr(self, "cloud_provider", "gemini"):
                        try:
                            self.cloud_provider = new_prov
                            cfg_changed = True
                            if hasattr(self, "provider_seg"):
                                self.provider_seg.set("OpenRouter" if new_prov == "openrouter" else "Google Gemini")
                            if hasattr(self, "_refresh_ai_pill"):
                                self._refresh_ai_pill()
                        except Exception:
                            _LOG.debug("Bỏ qua lỗi (%s:948)", __name__, exc_info=True)

                    new_spd = ext_cfg.get("conveyor_speed")
                    if new_spd is not None:
                        try:
                            nsp = max(0, min(255, int(float(new_spd))))
                            if nsp != int(getattr(self, "conveyor_speed", 68)):
                                self.conveyor_speed = nsp
                                cfg_changed = True
                                if hasattr(self, "spd_lbl"):
                                    self.spd_lbl.configure(text=f"{nsp} ({int(nsp*100/255)}%)")
                                if hasattr(self, "spd_slider"):
                                    self.spd_slider.set(nsp)
                        except Exception:
                            _LOG.debug("Bỏ qua lỗi (%s:958)", __name__, exc_info=True)

                    if cfg_changed:
                        changed_any = True
                        if hasattr(self, "_update_bin_button_labels"):
                            self._update_bin_button_labels()
                        if hasattr(self, "_refresh_mode5_ui"):
                            self._refresh_mode5_ui()
                        if hasattr(self, "_refresh_mode6_ui"):
                            self._refresh_mode6_ui()
                        m5_card = getattr(self, "_m5_ai_card", None)
                        if m5_card is not None:
                            if getattr(self, "active_mode", "mode1") == "mode5":
                                m5_card.grid()
                            else:
                                m5_card.grid_remove()
                        if hasattr(self, "_refresh_mode_rule_bar"):
                            self._refresh_mode_rule_bar()
                        if hasattr(self, "log_ai"):
                            self.log_ai(f"[Đồng bộ Web] Đã cập nhật cấu hình từ Web Dashboard: {self.active_mode.upper()} ({self.ai_engine})")
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:979)", __name__, exc_info=True)

        store = getattr(self, "store", None)
        if store is not None and hasattr(store, "reload_if_changed") and store.reload_if_changed():
            changed_any = True
            threading.Thread(target=self._retrain_ml, daemon=True).start()
            cb = getattr(self, "cover_bank", None)
            if cb is not None and os.environ.get("BOOKSORT_DISABLE_REAL_DB_LOG") != "1":
                def _reload_cb_web():
                    try:
                        cb.load_from_sqlite(os.path.join(core.BASE_DIR, "booksort_library.db"), base_dir=core.BASE_DIR)
                        cb.load_from_seed_manifest(os.path.join(core.BASE_DIR, "seed_covers", "manifest.json"), base_dir=core.BASE_DIR)
                    except Exception:
                        _LOG.debug("Bỏ qua lỗi (%s:992)", __name__, exc_info=True)
                threading.Thread(target=_reload_cb_web, daemon=True).start()
            if hasattr(self, "log_ai"):
                self.log_ai("[Đồng bộ Web] Đã tải lại bộ nhớ tự học AI từ Web Dashboard")

        inv = getattr(self, "inventory", None)
        if inv is not None and hasattr(inv, "reload_if_changed") and inv.reload_if_changed():
            changed_any = True
            if hasattr(self, "inv_tree"):
                self._refresh_inventory()

        return changed_any

    def _apply_custom_rules(self, rules):
        core.MODES["mode3"]["bins"] = {
            "1R": (rules.get("bin1_name", "Ngăn 1"), rules.get("bin1_desc", "")),
            "2R": (rules.get("bin2_name", "Ngăn 2"), rules.get("bin2_desc", "")),
            "PASS": (rules.get("bin3_name", "Ngăn 3"), rules.get("bin3_desc", "")),
        }
        core.MODES["mode3"]["extra_prompt"] = rules.get("extra_prompt", "")

    def _apply_subject_rules(self, rules):
        if hasattr(core, "apply_subject_rules_to_modes"):
            sr = core.apply_subject_rules_to_modes(rules)
        else:
            sr = dict(rules or {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học"})
        self.subject_rules = dict(sr)
        return sr

    def _apply_class_rules(self, rules):
        with getattr(self, "_quota_lock", nullcontext()):
            if hasattr(core, "apply_class_rules_to_modes"):
                cr = core.apply_class_rules_to_modes(rules)
            elif hasattr(core, "normalize_class_quota_rules"):
                cr = core.normalize_class_quota_rules(rules)
            else:
                cr = copy.deepcopy(rules or {})
            self.class_rules = copy.deepcopy(cr)
            return cr

    # ============================ XÂY DỰNG LAYOUT BO TRÒN ============================
    def _build_layout(self):
        self.root.grid_columnconfigure(0, weight=0)
        self.root.grid_columnconfigure(1, weight=1)
        self.root.grid_rowconfigure(0, weight=1)

        # ---------------- 1. SIDEBAR TRÁI TỐI GIẢN (210px) ----------------
        self.sidebar = ctk.CTkFrame(self.root, width=210, corner_radius=0, fg_color=C_SIDEBAR,
                                    border_width=1, border_color=C_BORDER)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)

        # Brand Header (KHÔNG dùng tên Antigravity)
        brand = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        brand.pack(fill="x", padx=18, pady=(20, 18))
        ctk.CTkLabel(brand, text="BookSort AI", font=ctk.CTkFont("Segoe UI", 18, "bold"),
                     text_color=C_TEXT).pack(anchor="w")
        sub_row = ctk.CTkFrame(brand, fg_color="transparent")
        sub_row.pack(fill="x", pady=(4, 0))
        ctk.CTkLabel(sub_row, text="Thư viện Số", font=ctk.CTkFont("Segoe UI", 10, "bold"),
                     fg_color=C_SURFACE, text_color=C_INDIGO, corner_radius=8,
                     padx=8, pady=2).pack(side="left")
        self._esp_tag_lbl = ctk.CTkLabel(sub_row, text="ESP32-S3", font=ctk.CTkFont("Segoe UI", 10),
                                         text_color=C_MUTED, padx=6)
        self._esp_tag_lbl.pack(side="left")

        # Navigation Pills — nhóm theo nhiệm vụ (chữ thuần gọn, không dùng icon trang trí)
        self.nav_btns = {}
        nav_groups = [
            ("VẬN HÀNH", [("operate", "Vận hành"), ("monitor", "Giám sát")]),
            ("THIẾT LẬP MÁY", [("hardware", "Phần cứng"), ("ai", "AI & Dạy học")]),
            ("THƯ VIỆN", [("inventory", "Kiểm kê"), ("slims", "Số hóa & SLiMS")]),
        ]
        nav_wrap = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        nav_wrap.pack(fill="x", padx=12, pady=(2, 4))
        for group_idx, (group_label, group_items) in enumerate(nav_groups):
            ctk.CTkLabel(nav_wrap, text=group_label, font=ctk.CTkFont("Segoe UI", 9, "bold"),
                         text_color=C_MUTED).pack(anchor="w", padx=10, pady=(6 if group_idx else 0, 1))
            for key, label in group_items:
                btn = ctk.CTkButton(
                    nav_wrap, text=label, anchor="w", height=36, corner_radius=11,
                    font=ctk.CTkFont("Segoe UI", 13, "bold"),
                    fg_color="transparent", hover_color=C_SURFACE, text_color=C_MUTED,
                    command=lambda k=key: self._switch_page(k)
                )
                btn.pack(fill="x", pady=2)
                self.nav_btns[key] = btn

        ctk.CTkLabel(nav_wrap, text="MÀN HÌNH PHỤ", font=ctk.CTkFont("Segoe UI", 9, "bold"),
                     text_color=C_MUTED).pack(anchor="w", padx=10, pady=(8, 1))
        ctk.CTkButton(
            nav_wrap, text="Mở Dashboard", anchor="w", height=36, corner_radius=11,
            font=ctk.CTkFont("Segoe UI", 12, "bold"),
            fg_color=C_SURFACE, hover_color=C_HOVER, text_color=C_SKY,
            border_width=1, border_color=C_BORDER,
            command=self._open_dashboard
        ).pack(fill="x", pady=(8, 3))

        ctk.CTkButton(
            nav_wrap, text="Màn hình BGK", anchor="w", height=36, corner_radius=11,
            font=ctk.CTkFont("Segoe UI", 12, "bold"),
            fg_color="#0F2A28", hover_color="#16413C", text_color="#7FF0D3",
            border_width=1, border_color="#1E4A44",
            command=self._open_judge_view
        ).pack(fill="x", pady=(2, 3))

        # Bottom Live Telemetry Pills
        bottom_box = ctk.CTkFrame(self.sidebar, fg_color=C_CARD, corner_radius=14,
                                  border_width=1, border_color=C_BORDER)
        bottom_box.pack(side="bottom", fill="x", padx=12, pady=14)

        self.pill_esp = ctk.CTkLabel(bottom_box, text="ESP32: Chưa kết nối", anchor="w",
                                     justify="left", wraplength=172,
                                     font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_ROSE)
        self.pill_esp.pack(fill="x", padx=12, pady=(10, 4))

        init_ai_txt = f"Cloud: {self._short_cloud_label()}" if (self.ai_engine == "gemini" and self._has_cloud_key()) else "AI: Đang nạp OCR..."
        init_ai_col = C_SKY if (self.ai_engine == "gemini" and self._has_cloud_key()) else C_AMBER
        self.pill_ai = ctk.CTkLabel(bottom_box, text=init_ai_txt, anchor="w",
                                    justify="left", wraplength=172,
                                    font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=init_ai_col)
        self.pill_ai.pack(fill="x", padx=12, pady=4)

        self.pill_fifo = ctk.CTkLabel(bottom_box, text="FIFO   1R: 0  |  2R: 0", anchor="w",
                                      font=ctk.CTkFont("Consolas", 11, "bold"),
                                      fg_color=C_SURFACE, text_color=C_SKY, corner_radius=8,
                                      padx=10, pady=5)
        self.pill_fifo.pack(fill="x", padx=10, pady=(6, 10))

        # ---------------- 2. VÙNG NỘI DUNG CHÍNH ----------------
        main_wrap = ctk.CTkFrame(self.root, fg_color=C_BG, corner_radius=0)
        main_wrap.grid(row=0, column=1, sticky="nsew")
        main_wrap.grid_rowconfigure(1, weight=1)
        main_wrap.grid_columnconfigure(0, weight=1)
        self._main_wrap = main_wrap

        # Top Minimal Header Bar (Classic)
        topbar = ctk.CTkFrame(main_wrap, height=58, fg_color=C_BG, corner_radius=0)
        topbar.grid(row=0, column=0, sticky="ew", padx=18, pady=(12, 6))
        topbar.grid_propagate(False)
        self.classic_topbar = topbar

        self.page_title_lbl = ctk.CTkLabel(topbar, text="Vận hành",
                                           font=ctk.CTkFont("Segoe UI", 18, "bold"), text_color=C_TEXT)
        self.page_title_lbl.pack(side="left")

        # Mode Selector (Bo tròn) — tinh gọn còn 3 chế độ cốt lõi (giữ tương thích ngược cho config cũ)
        _primary_mode_labels = {
            "mode1": "1. Theo Lớp (10 | 11 | 12 | Khác đi lùi)",
            "mode3": "2. Tùy chỉnh AI (3 Ngăn tự do)",
            "mode6": "3. Chia bộ theo Lớp học (Định mức)",
        }
        _primary_mode_keys = [k for k in ("mode1", "mode3", "mode6") if k in core.MODES]
        self._mode_key_to_label = {k: _primary_mode_labels[k] for k in _primary_mode_keys}
        self._mode_label_to_key = {_primary_mode_labels[k]: k for k in _primary_mode_keys}
        if self.active_mode in core.MODES and self.active_mode not in _primary_mode_keys:
            _primary_mode_keys.append(self.active_mode)
            legacy_lbl = core.MODES[self.active_mode]["name"]
            self._mode_key_to_label[self.active_mode] = legacy_lbl
            self._mode_label_to_key[legacy_lbl] = self.active_mode
        mode_names = [self._mode_key_to_label[k] for k in _primary_mode_keys] or [m["name"] for m in core.MODES.values()]
        self.mode_menu = ctk.CTkOptionMenu(
            topbar, values=mode_names, width=290, height=34, corner_radius=10,
            fg_color=C_SURFACE, button_color="#1E3050", button_hover_color=C_HOVER,
            dropdown_fg_color=C_CARD, dropdown_hover_color=C_SURFACE,
            font=ctk.CTkFont("Segoe UI", 12), command=self._on_mode_changed
        )
        self.mode_menu.set(self._mode_key_to_label.get(self.active_mode, self.current_mode["name"]))
        self.mode_menu.pack(side="left", padx=(14, 8))

        # Nút thao tác chính bên phải — tách riêng nhóm MÁY (băng tải) khỏi nhóm QUÉT
        self.btn_conv_top = ctk.CTkButton(
            topbar, text="Chạy băng tải", height=36, width=136, corner_radius=12,
            fg_color=C_EMERALD, hover_color=C_EMERALD_H, text_color=C_INK, border_width=0,
            font=ctk.CTkFont("Segoe UI", 12, "bold"), command=self.toggle_conveyor
        )
        self.btn_conv_top.pack(side="right")
        ctk.CTkLabel(topbar, text="MÁY", font=ctk.CTkFont("Segoe UI", 9, "bold"),
                     text_color=C_MUTED).pack(side="right", padx=(0, 8))

        self._top_cluster_sep = ctk.CTkFrame(topbar, width=1, height=28, fg_color=C_BORDER)
        self._top_cluster_sep.pack(side="right", padx=10)

        self.btn_scan_top = ctk.CTkButton(
            topbar, text="Quét ngay (Space)", height=36, width=148, corner_radius=12,
            fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK,
            font=ctk.CTkFont("Segoe UI", 12, "bold"), command=self._ui_manual_scan
        )
        self.btn_scan_top.pack(side="right", padx=(8, 0))
        ctk.CTkLabel(topbar, text="QUÉT", font=ctk.CTkFont("Segoe UI", 9, "bold"),
                     text_color=C_MUTED).pack(side="right", padx=(0, 8))

        # Floating Editorial Top Header (Refined Studio - không dùng sidebar trái)
        self.refined_header = ctk.CTkFrame(
            main_wrap, height=66, fg_color=C_CARD, corner_radius=18,
            border_width=1, border_color=C_BORDER,
        )
        self.refined_header.grid_propagate(False)

        ref_brand = ctk.CTkFrame(self.refined_header, fg_color="transparent")
        ref_brand.pack(side="left", padx=(16, 4), pady=10)
        ctk.CTkLabel(
            ref_brand, text="BookSort AI",
            font=ctk.CTkFont("Georgia", 22, "bold"), text_color=C_TEXT,
        ).pack(side="left")
        # Pill Navigation giữa thanh tiêu đề
        ref_nav_bar = ctk.CTkFrame(
            self.refined_header, fg_color=C_SURFACE, corner_radius=14,
            border_width=1, border_color=C_BORDER,
        )
        ref_nav_bar.pack(side="left", padx=6, pady=12)
        self.refined_nav_btns = {}
        ref_nav_groups = (
            (("operate", "Trạm quét"), ("monitor", "Giám sát")),
            (("hardware", "Thiết bị"), ("ai", "Cài đặt")),
            (("inventory", "Kiểm kê"), ("slims", "Số hóa")),
        )
        for group_idx, ref_group in enumerate(ref_nav_groups):
            if group_idx:
                ctk.CTkFrame(ref_nav_bar, width=1, fg_color=C_BORDER).pack(
                    side="left", fill="y", padx=4, pady=9)
            for k_nav, lbl_nav in ref_group:
                nb = ctk.CTkButton(
                    ref_nav_bar, text=lbl_nav, height=34, width=70, corner_radius=10,
                    font=ctk.CTkFont("Segoe UI", 12, "bold"),
                    fg_color="transparent", hover_color=C_HOVER, text_color=C_MUTED,
                    command=lambda k=k_nav: self._switch_page(k),
                )
                nb.pack(side="left", padx=3, pady=3)
                self.refined_nav_btns[k_nav] = nb

        # Cụm thao tác bên phải — nhóm MÁY tách riêng khỏi nhóm QUÉT/WEB
        ref_right = ctk.CTkFrame(self.refined_header, fg_color="transparent")
        ref_right.pack(side="right", padx=(8, 16), pady=12)

        self.ref_btn_conv = ctk.CTkButton(
            ref_right, text="Chạy băng tải", state="disabled", text_color_disabled=C_MUTED, height=36, width=112, corner_radius=10,
            fg_color=C_SURFACE, hover_color=C_EMERALD_H, text_color="#06131E",
            font=ctk.CTkFont("Segoe UI", 12, "bold"), command=self.toggle_conveyor,
        )
        self.ref_btn_conv.pack(side="right", padx=(8, 0))
        ctk.CTkLabel(ref_right, text="MÁY", font=ctk.CTkFont("Segoe UI", 9, "bold"),
                     text_color=C_MUTED).pack(side="right", padx=(0, 8))

        self._ref_cluster_sep = ctk.CTkFrame(ref_right, width=1, height=28, fg_color=C_BORDER)
        self._ref_cluster_sep.pack(side="right", padx=10)

        self.ref_btn_scan = ctk.CTkButton(
            ref_right, text="Quét ngay", height=36, width=94, corner_radius=10,
            fg_color=C_INDIGO, text_color=C_INK, hover_color=C_INDIGO_H, text_color_disabled=C_MUTED,
            font=ctk.CTkFont("Segoe UI", 12, "bold"), command=self._ui_manual_scan,
        )
        self.ref_btn_scan.pack(side="right", padx=(8, 0))

        ctk.CTkButton(
            ref_right, text="Web", height=34, width=54, corner_radius=17,
            fg_color=C_SURFACE, hover_color=C_HOVER, text_color=C_INDIGO,
            border_width=1, border_color="#1E3050",
            font=ctk.CTkFont("Segoe UI", 12, "bold"), command=self._open_dashboard,
        ).pack(side="right", padx=(8, 0))
        ctk.CTkLabel(ref_right, text="QUÉT · WEB", font=ctk.CTkFont("Segoe UI", 9, "bold"),
                     text_color=C_MUTED).pack(side="right", padx=(0, 8))

        self.ref_esp_pill = ctk.CTkLabel(
            ref_right, text="ESP32 · Chưa nối",
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            fg_color=C_SURFACE, text_color=C_MUTED, corner_radius=12,
            padx=12, pady=5,
        )
        self.ref_esp_pill.pack(side="right")

        # Container chứa các trang
        self.pages_container = ctk.CTkFrame(main_wrap, fg_color=C_BG, corner_radius=0)
        self.pages_container.grid(row=1, column=0, sticky="nsew", padx=18, pady=(4, 16))
        self.pages_container.grid_rowconfigure(0, weight=1)
        self.pages_container.grid_columnconfigure(0, weight=1)

        self.pages = {}
        self._build_page_operate()
        self.pages["monitor"] = StationMonitor(self.pages_container, on_stats=self._open_statistics_window)
        self._build_page_hardware()
        self._build_page_ai()
        self._build_page_inventory()
        self._build_page_slims()
        self._apply_app_ui_mode()

    # ---------------- TRANG 1: VẬN HÀNH ----------------
    def _build_page_operate(self):
        page = ctk.CTkFrame(self.pages_container, fg_color="transparent")
        page.grid(row=0, column=0, sticky="nsew")
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(0, weight=1)
        self.pages["operate"] = page

        # Container chế độ Cổ điển (Đầy đủ số liệu)
        self.operate_classic_view = ctk.CTkFrame(page, fg_color="transparent")
        self.operate_classic_view.grid(row=0, column=0, sticky="nsew")
        self.operate_classic_view.grid_columnconfigure(0, weight=3)
        self.operate_classic_view.grid_columnconfigure(1, weight=2, minsize=368)
        self.operate_classic_view.grid_rowconfigure(0, weight=1)

        # --- Cột trái: Camera Viewport + Tóm tắt chế độ + Nút điều hướng nhanh ---
        left_col = ctk.CTkFrame(self.operate_classic_view, fg_color="transparent")
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left_col.grid_rowconfigure(0, weight=1)
        left_col.grid_columnconfigure(0, weight=1)

        cam_card = ctk.CTkFrame(left_col, fg_color=C_CARD, corner_radius=16,
                                border_width=1, border_color=C_BORDER)
        cam_card.grid(row=0, column=0, sticky="nsew")

        cam_hdr = ctk.CTkFrame(cam_card, fg_color="transparent")
        cam_hdr.pack(fill="x", padx=14, pady=(10, 6))
        ctk.CTkLabel(cam_hdr, text="Camera trực tiếp", font=ctk.CTkFont("Segoe UI", 12, "bold"),
                     text_color=C_TEXT).pack(side="left")
        self.cam_meta_lbl = ctk.CTkLabel(cam_hdr, text="ROI: Tự động • 0 FPS",
                                         font=ctk.CTkFont("Consolas", 11), text_color=C_MUTED)
        self.cam_meta_lbl.pack(side="right", padx=(8, 0))

        self._blank_img = ctk.CTkImage(Image.new("RGB", (PREVIEW_W, PREVIEW_H), "#0A1120"),
                                       size=(PREVIEW_DISP_W, PREVIEW_DISP_H))
        self.cam_label = ctk.CTkLabel(cam_card, text="", image=self._blank_img, corner_radius=12)
        self.cam_label.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        # Thanh tóm tắt quy tắc đang chạy & nút phân loại thủ công gọn đẹp không cắt chữ
        action_card = ctk.CTkFrame(left_col, fg_color=C_CARD, corner_radius=16,
                                   border_width=1, border_color=C_BORDER)
        action_card.grid(row=1, column=0, sticky="ew", pady=(12, 0))

        self.mode_rule_bar = ctk.CTkFrame(action_card, fg_color=C_SURFACE, corner_radius=10)
        self.mode_rule_lbl = ctk.CTkLabel(
            self.mode_rule_bar, text="", font=ctk.CTkFont("Segoe UI", 11),
            text_color="#D3DEF0", anchor="w", justify="left",
        )
        self.mode_rule_lbl.pack(side="left", fill="x", expand=True, padx=(10, 6), pady=6)
        self.btn_mode_rule_act = ctk.CTkButton(
            self.mode_rule_bar, text="Sửa quy tắc", width=88, height=24, corner_radius=7,
            fg_color="#1D3556", hover_color=C_INDIGO, text_color="#C7D2FE",
            font=ctk.CTkFont("Segoe UI", 10, "bold"),
            command=self._on_mode_rule_action,
        )

        subj_choices = list(getattr(core, "SUBJECT_MODE_CHOICES", ["Vật Lí", "Hóa Học", "Toán"]))
        other_tok = getattr(core, "SUBJECT_MODE_PASS_OTHER", "Các môn khác")
        subj_choices_b3 = subj_choices + [other_tok]
        sr_now = getattr(self, "subject_rules", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học", "bin3_subject": "Toán"})
        self.m5_quick_bar = ctk.CTkFrame(action_card, fg_color=C_SURFACE, corner_radius=10)
        ctk.CTkLabel(
            self.m5_quick_bar, text="1R:", font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_SKY,
        ).pack(side="left", padx=(8, 3), pady=6)
        self.m5_op_b1 = ctk.CTkOptionMenu(
            self.m5_quick_bar, values=subj_choices, width=98, height=28, corner_radius=8,
            fg_color=C_CARD, button_color="#1E3050", button_hover_color=C_HOVER,
            font=ctk.CTkFont("Segoe UI", 11),
            command=lambda v: self._on_m5_subject_changed("bin1_subject", v),
        )
        self.m5_op_b1.set(sr_now.get("bin1_subject", "Vật Lí"))
        self.m5_op_b1.pack(side="left", padx=(0, 6), pady=6)

        ctk.CTkLabel(
            self.m5_quick_bar, text="2R:", font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_AMBER,
        ).pack(side="left", padx=(0, 3), pady=6)
        self.m5_op_b2 = ctk.CTkOptionMenu(
            self.m5_quick_bar, values=subj_choices, width=98, height=28, corner_radius=8,
            fg_color=C_CARD, button_color="#1E3050", button_hover_color=C_HOVER,
            font=ctk.CTkFont("Segoe UI", 11),
            command=lambda v: self._on_m5_subject_changed("bin2_subject", v),
        )
        self.m5_op_b2.set(sr_now.get("bin2_subject", "Hóa Học"))
        self.m5_op_b2.pack(side="left", padx=(0, 6), pady=6)

        ctk.CTkLabel(
            self.m5_quick_bar, text="PASS:", font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_EMERALD,
        ).pack(side="left", padx=(0, 3), pady=6)
        self.m5_op_b3 = ctk.CTkOptionMenu(
            self.m5_quick_bar, values=subj_choices_b3, width=104, height=28, corner_radius=8,
            fg_color=C_CARD, button_color="#1E3050", button_hover_color=C_HOVER,
            font=ctk.CTkFont("Segoe UI", 11),
            command=lambda v: self._on_m5_subject_changed("bin3_subject", v),
        )
        self.m5_op_b3.set(sr_now.get("bin3_subject", "Toán"))
        self.m5_op_b3.pack(side="left", padx=(0, 6), pady=6)

        ctk.CTkLabel(
            self.m5_quick_bar, text="Khác→Lùi", font=ctk.CTkFont("Segoe UI", 11), text_color=C_MUTED,
        ).pack(side="right", padx=(2, 8), pady=6)

        # Thanh hiển thị tiến độ tự động chia 3 lớp / 3 ngăn Mode 6 ngay trên trang Vận hành
        self.m6_quick_bar = ctk.CTkFrame(action_card, fg_color=C_SURFACE, corner_radius=10)
        self.m6_op_summary_lbl = ctk.CTkLabel(
            self.m6_quick_bar, text="", font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color="#D3DEF0", anchor="w",
        )
        self.m6_op_summary_lbl.pack(side="left", fill="x", expand=True, padx=(10, 6), pady=6)
        ctk.CTkButton(
            self.m6_quick_bar, text="Sửa định mức", width=86, height=24, corner_radius=7,
            fg_color="#1D3556", hover_color=C_INDIGO, text_color="#C7D2FE",
            font=ctk.CTkFont("Segoe UI", 10, "bold"),
            command=lambda: self._switch_page("ai"),
        ).pack(side="right", padx=(2, 8), pady=5)
        ctk.CTkButton(
            self.m6_quick_bar, text="Đặt lại 0", width=68, height=24, corner_radius=7,
            fg_color="#1D3556", hover_color=C_ROSE_H, text_color="#FCA5A5",
            font=ctk.CTkFont("Segoe UI", 10, "bold"),
            command=self._reset_m6_active_done,
        ).pack(side="right", padx=(2, 4), pady=5)

        btn_row = ctk.CTkFrame(action_card, fg_color="transparent")
        self._op_btn_row = btn_row
        btn_row.pack(fill="x", padx=12, pady=(2, 8))
        btn_row.grid_columnconfigure((0, 1, 2), weight=3)
        btn_row.grid_columnconfigure(3, weight=2)

        man_hdr = ctk.CTkFrame(action_card, fg_color="transparent")
        self._op_manual_hdr = man_hdr
        ctk.CTkLabel(man_hdr, text="PHÂN LOẠI THỦ CÔNG", font=ctk.CTkFont("Segoe UI", 10, "bold"),
                     text_color=C_MUTED).pack(side="left")
        ctk.CTkLabel(man_hdr, text="Phím tắt: 1 · 2 · P · R", font=ctk.CTkFont("Segoe UI", 10),
                     text_color=C_MUTED).pack(side="right")
        man_hdr.pack(fill="x", padx=12, pady=(8, 0), before=btn_row)

        self.btn_1r = ctk.CTkButton(btn_row, text="1R [1]", height=38, width=0, corner_radius=11,
                                    fg_color=C_SKY, hover_color=C_SKY_H, text_color=C_INK,
                                    font=ctk.CTkFont("Segoe UI", 11, "bold"),
                                    command=lambda: self._manual_route("M1R"))
        self.btn_1r.grid(row=0, column=0, sticky="ew", padx=(0, 4))

        self.btn_2r = ctk.CTkButton(btn_row, text="2R [2]", height=38, width=0, corner_radius=11,
                                    fg_color=C_AMBER, hover_color=C_AMBER_H, text_color=C_INK,
                                    font=ctk.CTkFont("Segoe UI", 11, "bold"),
                                    command=lambda: self._manual_route("M2R"))
        self.btn_2r.grid(row=0, column=1, sticky="ew", padx=3)

        self.btn_pass = ctk.CTkButton(btn_row, text="PASS [P]", height=38, width=0, corner_radius=11,
                                      fg_color=C_EMERALD, hover_color=C_EMERALD_H, text_color=C_INK,
                                      font=ctk.CTkFont("Segoe UI", 11, "bold"),
                                      command=lambda: self._manual_route("MPASS"))
        self.btn_pass.grid(row=0, column=2, sticky="ew", padx=3)

        self.btn_rev = ctk.CTkButton(btn_row, text="Đi lùi [R]", height=38, width=0, corner_radius=11,
                                     fg_color="#3B1D2A", hover_color=C_ROSE_H, text_color="#FDA4AF",
                                     font=ctk.CTkFont("Segoe UI", 11, "bold"),
                                     command=lambda: self._manual_route("REJECT_REV"))
        self.btn_rev.grid(row=0, column=3, sticky="ew", padx=(4, 0))

        self._update_bin_button_labels()
        self._refresh_mode5_ui()
        if hasattr(self, "_refresh_mode6_ui"):
            self._refresh_mode6_ui()
        self._refresh_mode_rule_bar()

        # --- Cột phải: Quyết định + KPI + Nhật ký Hoạt động ---
        right_col = ctk.CTkFrame(self.operate_classic_view, fg_color="transparent")
        right_col.grid(row=0, column=1, sticky="nsew")
        right_col.grid_rowconfigure(2, weight=1)
        right_col.grid_columnconfigure(0, weight=1)

        # Card Kết quả gần nhất
        dec_card = ctk.CTkFrame(right_col, fg_color=C_CARD, corner_radius=16,
                                border_width=1, border_color=C_BORDER)
        dec_card.grid(row=0, column=0, sticky="ew")
        self._dec_card = dec_card

        dec_top = ctk.CTkFrame(dec_card, fg_color="transparent")
        dec_top.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(dec_top, text="KẾT QUẢ GẦN NHẤT", font=ctk.CTkFont("Segoe UI", 10, "bold"),
                     text_color=C_MUTED).pack(side="left")
        self.bin_badge = ctk.CTkLabel(dec_top, text="CHỜ LỆNH", font=ctk.CTkFont("Segoe UI", 11, "bold"),
                                      fg_color=C_SURFACE, text_color=C_TEXT, corner_radius=9, padx=10, pady=3)
        self.bin_badge.pack(side="right")

        self.res_title_lbl = ctk.CTkLabel(dec_card, text="Chờ sách đến Trạm 1...",
                                          font=ctk.CTkFont("Segoe UI", 15, "bold"), text_color=C_TEXT,
                                          anchor="w", justify="left", wraplength=325)
        self.res_title_lbl.pack(fill="x", padx=14, pady=(4, 2))

        self.res_note_lbl = ctk.CTkLabel(dec_card, text="",
                                         font=ctk.CTkFont("Segoe UI", 11), text_color="#93C5FD",
                                         anchor="w", justify="left", wraplength=325)
        self.res_note_lbl.pack(fill="x", padx=14, pady=(0, 6))

        # Thanh độ tin cậy mượt mà
        self.conf_bar = ctk.CTkProgressBar(dec_card, height=8, corner_radius=4,
                                           fg_color=C_SURFACE, progress_color=C_EMERALD)
        self.conf_bar.set(0.0)
        self.conf_bar.pack(fill="x", padx=14, pady=(0, 6))

        self.res_meta_lbl = ctk.CTkLabel(dec_card, text="Độ tin cậy: --  •  Phản hồi: --ms  •  Nguồn: --",
                                         font=ctk.CTkFont("Segoe UI", 11), text_color=C_MUTED,
                                         anchor="w", justify="left", wraplength=325)
        self.res_meta_lbl.pack(fill="x", padx=14, pady=(0, 10))

        # Phản hồi nhanh Đúng / Sửa ngăn (co giãn đều không cắt chữ ở mọi kích thước)
        fb_row = ctk.CTkFrame(dec_card, fg_color="transparent")
        fb_row.pack(fill="x", padx=14, pady=(0, 12))
        self._fb_row = fb_row
        fb_row.grid_columnconfigure((0, 1, 2, 3, 4), weight=1, uniform="fb")
        ctk.CTkButton(fb_row, text="Đúng", height=30, width=0, corner_radius=9,
                      fg_color="#1D3A2F", hover_color="#22543D", text_color="#6EE7B7",
                      font=ctk.CTkFont("Segoe UI", 10, "bold"),
                      command=lambda: self.label_last(None)).grid(row=0, column=0, sticky="ew", padx=(0, 2))
        for idx, (code, lbl_fb, col) in enumerate(
            (("1R", "Sửa 1R", C_SKY), ("2R", "Sửa 2R", C_AMBER), ("PASS", "Sửa PASS", C_EMERALD), ("REJECT", "Sửa Lùi", C_ROSE)),
            start=1,
        ):
            ctk.CTkButton(fb_row, text=lbl_fb, height=30, width=0, corner_radius=9,
                          fg_color=C_SURFACE, hover_color=C_HOVER, text_color=col,
                          font=ctk.CTkFont("Segoe UI", 10, "bold"),
                          command=lambda c=code: self.label_last(c)).grid(
                              row=0, column=idx, sticky="ew",
                              padx=(2 if idx > 0 else 0, 0 if idx == 4 else 2),
                          )

        # 3 Thẻ KPI tối giản
        kpi_row = ctk.CTkFrame(right_col, fg_color="transparent")
        kpi_row.grid(row=1, column=0, sticky="ew", pady=10)
        kpi_row.grid_columnconfigure((0, 1, 2), weight=1)
        self._kpi_row = kpi_row

        self.kpi_total = self._make_kpi(kpi_row, 0, "ĐÃ QUÉT", "0", C_SKY)
        self.kpi_acc = self._make_kpi(kpi_row, 1, "ĐÚNG / XÁC NHẬN", "--", C_EMERALD)
        self.kpi_acc.configure(font=ctk.CTkFont("Segoe UI", 13, "bold"))
        self.kpi_time  = self._make_kpi(kpi_row, 2, "PHẢN HỒI", "0ms", C_AMBER)

        # Card Nhật ký hoạt động trực quan, phân màu & lọc theo nhóm
        log_card = ctk.CTkFrame(right_col, fg_color=C_CARD, corner_radius=16,
                                border_width=1, border_color=C_BORDER)
        log_card.grid(row=2, column=0, sticky="nsew")
        self._log_card = log_card
        log_card.grid_rowconfigure(2, weight=1)
        log_card.grid_columnconfigure(0, weight=1)

        log_hdr_top = ctk.CTkFrame(log_card, fg_color="transparent")
        log_hdr_top.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))
        ctk.CTkLabel(log_hdr_top, text="NHẬT KÝ HOẠT ĐỘNG", font=ctk.CTkFont("Segoe UI", 10, "bold"),
                     text_color=C_MUTED).pack(side="left")
        self.log_count_lbl = ctk.CTkLabel(log_hdr_top, text="(0)", font=ctk.CTkFont("Segoe UI", 10),
                                          text_color="#8AA0C0")
        self.log_count_lbl.pack(side="left", padx=(4, 0))

        ctk.CTkButton(log_hdr_top, text="Xóa", width=42, height=24, corner_radius=7,
                      fg_color=C_SURFACE, hover_color=C_HOVER, text_color=C_MUTED,
                      font=ctk.CTkFont("Segoe UI", 10), command=self._clear_log).pack(side="right")
        ctk.CTkButton(log_hdr_top, text="Sao chép", width=60, height=24, corner_radius=7,
                      fg_color=C_SURFACE, hover_color=C_HOVER, text_color="#D3DEF0",
                      font=ctk.CTkFont("Segoe UI", 10), command=self._copy_log).pack(side="right", padx=(0, 4))
        self.btn_log_detail = ctk.CTkButton(
            log_hdr_top, text="Dễ hiểu", width=74, height=24, corner_radius=7,
            fg_color="#0D2E26", hover_color="#16413C", text_color="#6EE7B7",
            font=ctk.CTkFont("Segoe UI", 10, "bold"), command=self._toggle_log_detail,
        )
        self.btn_log_detail.pack(side="right", padx=(0, 4))

        log_hdr_seg = ctk.CTkFrame(log_card, fg_color="transparent")
        log_hdr_seg.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 6))
        self.log_seg = ctk.CTkSegmentedButton(
            log_hdr_seg, values=["Tất cả", "Sách", "Băng tải", "Cảnh báo"], corner_radius=9, height=28,
            fg_color=C_SURFACE, selected_color=C_INDIGO_DK, selected_hover_color=C_INDIGO_DK_H,
            unselected_color=C_SURFACE, unselected_hover_color=C_HOVER,
            font=ctk.CTkFont("Segoe UI", 11, "bold"), command=self._on_log_tab_changed,
        )
        self.log_seg.set("Tất cả")
        self.log_seg.pack(fill="x", expand=True)

        self._log_card_fonts = {
            "pill": ctk.CTkFont("Segoe UI", 10, "bold"),
            "cnt": ctk.CTkFont("Segoe UI", 9, "bold"),
            "ts": ctk.CTkFont("Segoe UI", 10),
            "title": ctk.CTkFont("Segoe UI", 11, "bold"),
            "detail": ctk.CTkFont("Segoe UI", 10),
        }
        self.log_cards_frame = ctk.CTkScrollableFrame(
            log_card, corner_radius=12, fg_color="#0A1424", border_width=0,
            scrollbar_button_color="#1E3050", scrollbar_button_hover_color="#2A4163",
        )
        self.log_cards_frame.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 12))

        self.log_box = ctk.CTkTextbox(log_card, corner_radius=12, fg_color="#0A1424",
                                      text_color="#DCE6F5", font=ctk.CTkFont("Consolas", 10),
                                      border_width=0, wrap="word")
        self.log_box.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 12))
        self._init_log_tags()
        self.log_box.configure(state="disabled")
        self.log_box.grid_remove()
        self._render_log_box(force_scroll=True)

        # ================= CHẾ ĐỘ STUDIO TINH GỌN (BỐ CỤC MỚI HOÀN TOÀN) =================
        self.operate_refined_view = ctk.CTkFrame(page, fg_color="transparent")
        self.operate_refined_view.grid_columnconfigure(0, weight=5, uniform="station")
        self.operate_refined_view.grid_columnconfigure(1, weight=3, minsize=380, uniform="station")
        self.operate_refined_view.grid_rowconfigure(0, weight=1)
        self.operate_refined_view.grid_rowconfigure(1, weight=0)

        # Cột trái Studio: Cinema Camera Stage + Điều khiển tay tối giản
        stage_card = ctk.CTkFrame(
            self.operate_refined_view, fg_color=C_CARD, corner_radius=22,
            border_width=1, border_color=C_BORDER,
        )
        stage_card.grid(row=0, column=0, sticky="nsew", padx=(0, 18))

        stage_top = ctk.CTkFrame(stage_card, fg_color="transparent")
        stage_top.pack(fill="x", padx=20, pady=(16, 8))
        ctk.CTkLabel(
            stage_top, text="KHUNG HÌNH TRỰC TIẾP",
            font=ctk.CTkFont("Segoe UI", 10, "bold"), text_color=C_INDIGO,
        ).pack(side="left")

        ref_mode_vals = list(self._mode_key_to_label.values()) if hasattr(self, "_mode_key_to_label") else [m["name"] for m in core.MODES.values()]
        self.ref_mode_menu = ctk.CTkOptionMenu(
            stage_top, values=ref_mode_vals, width=268, height=32, corner_radius=12,
            fg_color=C_SURFACE, button_color="#1E3050", button_hover_color=C_HOVER,
            dropdown_fg_color=C_CARD, dropdown_hover_color=C_SURFACE,
            font=ctk.CTkFont("Segoe UI", 11, "bold"), command=self._on_mode_changed,
        )
        self.ref_mode_menu.set(self._mode_key_to_label.get(self.active_mode, self.current_mode["name"]))
        self.ref_mode_menu.pack(side="right")

        # Keep the manual controls visible even at the minimum window height.
        viewport = ctk.CTkFrame(stage_card, fg_color="#070E1A", corner_radius=14, height=1, width=1)
        self._ref_blank_img = ctk.CTkImage(
            Image.new("RGB", (680, 382), C_BG), size=(680, 382)
        )
        self.refined_cam_label = ctk.CTkLabel(
            viewport, text="", image=self._ref_blank_img, corner_radius=0,
        )
        self.refined_cam_label.place(relx=.5, rely=.5, anchor="center")
        self._camera_hint = ctk.CTkFrame(viewport, fg_color="#070E1A", corner_radius=0)
        self._camera_hint.place(relwidth=1, relheight=1)
        prompt = ctk.CTkFrame(self._camera_hint, fg_color="transparent")
        prompt.place(relx=.5, rely=.5, anchor="center")
        self._camera_heading = ctk.CTkLabel(
            prompt, text="Chưa có hình từ camera", font=ctk.CTkFont("Segoe UI", 21, "bold"), text_color=C_TEXT)
        self._camera_heading.pack()
        ctk.CTkLabel(prompt, text="Chọn nguồn hình và kiểm tra kết nối trong Thiết bị.",
                     font=ctk.CTkFont("Segoe UI", 13), text_color=C_MUTED).pack(pady=(2, 14))
        ctk.CTkButton(prompt, text="Mở thiết bị  →", command=lambda: self._switch_page("hardware"),
                      fg_color=C_INDIGO, hover_color="#14B8A6", text_color="#06131E",
                      height=36, corner_radius=9, font=ctk.CTkFont("Segoe UI", 13, "bold")).pack()
        viewport.bind("<Configure>", self._size_station_preview, add="+")

        # Thanh điều khiển ngăn thủ công (Tonal sang trọng, không chói)
        dock_row = ctk.CTkFrame(stage_card, fg_color="transparent")
        dock_row.pack(side="bottom", fill="x", padx=18, pady=(0, 16))
        ctk.CTkLabel(stage_card, text="ĐIỀU KHIỂN TAY", anchor="w", height=22, text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11, "bold")).pack(side="bottom", fill="x", padx=20, pady=(5, 3))
        viewport.pack(fill="both", expand=True, padx=18, pady=(4, 2))
        dock_row.grid_columnconfigure((0, 1, 2, 3), weight=1, uniform="refdock")
        for idx_d, (lbl_d, cmd_d, fg_d, txt_d, bdr_d) in enumerate((
            ("Ngăn 1   ·   1", "M1R", "#16232D", "#7DD3FC", "#1F3647"),
            ("Ngăn 2   ·   2", "M2R", "#282112", "#FDE047", "#3F331B"),
            ("Ngăn 3   ·   P", "MPASS", "#14261C", "#86EFAC", "#1E3B2B"),
            ("Trả lại   ·   R", "REJECT_REV", "#2A161B", "#FDA4AF", "#422028"),
        )):
            ctk.CTkButton(
                dock_row, text=lbl_d, width=1, height=38, corner_radius=12,
                fg_color=fg_d, hover_color=C_HOVER, text_color=txt_d,
                border_width=1, border_color=bdr_d,
                font=ctk.CTkFont("Segoe UI", 12, "bold"),
                command=lambda c=cmd_d: self._manual_route(c),
            ).grid(row=0, column=idx_d, sticky="ew", padx=(0 if idx_d == 0 else 5, 0 if idx_d == 3 else 5))

        self._station_manual_buttons = dock_row.winfo_children()
        self._update_station_conveyor(False, False)

        # Cột phải Studio: Thẻ Editorial Spotlight + Sách vừa nhận diện
        spot_card = ctk.CTkFrame(
            self.operate_refined_view, fg_color=C_CARD, corner_radius=22,
            border_width=1, border_color=C_BORDER,
        )
        spot_card.grid(row=0, column=1, sticky="nsew")

        scan_header = ctk.CTkFrame(spot_card, fg_color="transparent", height=28)
        scan_header.pack(fill="x", padx=22, pady=(12, 2))
        self._result_button = ctk.CTkButton(
            scan_header, text="Chi tiết", width=108, height=26, corner_radius=8,
            fg_color=C_SURFACE, hover_color=C_HOVER, text_color=C_TEXT,
            font=ctk.CTkFont("Segoe UI", 12, "bold"), state="disabled",
            command=self._open_result_detail)
        self._result_button.pack(side="right")
        self._result_header = ctk.CTkLabel(
            scan_header, text="KẾT QUẢ QUÉT",
            font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_INDIGO, anchor="w")
        self._result_header.pack(side="left", fill="x", expand=True)

        cover_row = ctk.CTkFrame(spot_card, fg_color="transparent", height=62)
        cover_row.pack(fill="x", padx=22, pady=(0, 5))
        cover_row.pack_propagate(False)
        self._cover_preview = ctk.CTkLabel(cover_row, text="Bìa", width=52, height=60, corner_radius=6,
                                           fg_color=C_SURFACE, text_color=C_MUTED)
        self._cover_preview.pack(side="left", padx=(0, 10))
        self.ref_title_lbl = ctk.CTkLabel(
            cover_row, text="Chưa có kết quả",
            font=ctk.CTkFont("Georgia", 20, "bold"), text_color=C_TEXT,
            anchor="w", justify="left", wraplength=340,
        )
        self.ref_title_lbl.configure(wraplength=255, font=ctk.CTkFont("Georgia", 16, "bold"))
        self.ref_title_lbl.pack(fill="x", expand=True)

        self.ref_bin_banner = ctk.CTkLabel(
            spot_card, text="Chưa phân ngăn",
            font=ctk.CTkFont("Segoe UI", 14, "bold"),
            fg_color=C_SURFACE, text_color=C_INDIGO,
            corner_radius=12, height=44,
        )
        self.ref_bin_banner.pack(fill="x", padx=22, pady=(0, 4))

        self.ref_note_lbl = ctk.CTkLabel(
            spot_card, text="Nhấn phím cách để quét khi đã có hình.",
            font=ctk.CTkFont("Segoe UI", 12), text_color=C_MUTED,
            anchor="w", justify="left", wraplength=340,
        )
        self.ref_note_lbl.pack(fill="x", padx=22, pady=(0, 1))
        self._result_ack = ctk.CTkLabel(spot_card, text="Chưa có lệnh", height=20, anchor="w",
                                        font=ctk.CTkFont("Segoe UI", 12, "bold"), text_color=C_MUTED)
        self._result_ack.pack(fill="x", padx=22)

        self._scan_details = ctk.CTkLabel(spot_card, text="Chưa có số liệu", anchor="w", height=23,
                                           font=ctk.CTkFont("Segoe UI", 12), text_color=C_MUTED)
        self._scan_details.pack(fill="x", padx=22)
        self._feedback_header = ctk.CTkLabel(spot_card, text="XÁC NHẬN HOẶC SỬA KẾT QUẢ", anchor="w", height=22,
                                              font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_MUTED)
        self._feedback_header.pack(fill="x", padx=22, pady=(3, 3))
        ref_fb = ctk.CTkFrame(spot_card, fg_color="transparent")
        ref_fb.pack(fill="x", padx=22, pady=(0, 10))
        ref_fb.grid_columnconfigure((0, 1, 2, 3, 4), weight=1, uniform="reffb")
        ctk.CTkButton(
            ref_fb, text="Đúng", height=32, width=0, corner_radius=10,
            fg_color="#14261C", hover_color="#1E3B2B", text_color="#86EFAC",
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=lambda: self.label_last(None),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 3))
        for i_fb, (c_fb, l_fb, tc_fb) in enumerate((
            ("1R", "Sửa 1", C_SKY), ("2R", "Sửa 2", C_AMBER),
            ("PASS", "Sửa 3", C_EMERALD), ("REJECT", "Ghi trả", C_ROSE),
        ), start=1):
            ctk.CTkButton(
                ref_fb, text=l_fb, height=32, width=0, corner_radius=10,
                fg_color=C_SURFACE, hover_color=C_HOVER, text_color=tc_fb,
                font=ctk.CTkFont("Segoe UI", 11, "bold"),
                command=lambda c=c_fb: self.label_last(c),
            ).grid(row=0, column=i_fb, sticky="ew", padx=(3, 0 if i_fb == 4 else 3))

        self._feedback_buttons = ref_fb.winfo_children() + self._fb_row.winfo_children()
        for button in self._feedback_buttons:
            button.configure(state="disabled")
        ctk.CTkFrame(spot_card, height=1, fg_color=C_BORDER).pack(fill="x", padx=22, pady=(0, 6))

        recent_header = ctk.CTkFrame(spot_card, fg_color="transparent")
        recent_header.pack(fill="x", padx=22, pady=(0, 4))
        ctk.CTkLabel(recent_header, text="CHỌN LƯỢT ĐỂ SỬA", font=ctk.CTkFont("Segoe UI", 11, "bold"),
                     text_color=C_MUTED).pack(side="left")
        self._follow_latest = ctk.CTkButton(recent_header, text="Đang theo dõi", width=116, height=24,
                                            state="disabled", fg_color=C_SURFACE, text_color=C_AMBER,
                                            command=self._resume_live_result)
        self._follow_latest.pack(side="right")
        self._refined_recent_list = ctk.CTkScrollableFrame(spot_card, height=80, fg_color="transparent",
                                                           scrollbar_button_color=C_BORDER, scrollbar_button_hover_color=C_MUTED)
        self._refined_recent_list.pack(fill="both", expand=True, padx=18, pady=(0, 10))
        self._render_refined_recent_list()

        # Thanh quy tắc mỏng bên dưới
        ref_bottom = ctk.CTkFrame(
            self.operate_refined_view, height=40, fg_color=C_CARD, corner_radius=12,
            border_width=1, border_color=C_BORDER,
        )
        ref_bottom.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(14, 0))
        ref_bottom.grid_propagate(False)
        self.ref_rule_lbl = ctk.CTkLabel(
            ref_bottom, text="Quy tắc: Lớp 10 -> Ngăn 1  |  Lớp 11 -> Ngăn 2  |  Lớp 12 -> Ngăn 3",
            font=ctk.CTkFont("Segoe UI", 11), text_color=C_MUTED, anchor="w",
        )
        self.ref_rule_lbl.pack(side="left", fill="x", expand=True, padx=16)
        ctk.CTkButton(
            ref_bottom, text="Xem số liệu", height=26, width=128, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, text_color=C_TEXT,
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._switch_to_classic_quick,
        ).pack(side="right", padx=10)

    def _make_kpi(self, parent, col, title, value, color):
        tile = ctk.CTkFrame(parent, fg_color=C_CARD, corner_radius=14,
                            border_width=1, border_color=C_BORDER)
        tile.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 5, 0 if col == 2 else 5))
        ctk.CTkLabel(tile, text=title, font=ctk.CTkFont("Segoe UI", 10, "bold"),
                     text_color=C_MUTED).pack(pady=(10, 2))
        val = ctk.CTkLabel(tile, text=value, font=ctk.CTkFont("Segoe UI", 18, "bold"),
                           text_color=color)
        val.pack(pady=(0, 10))
        return val

    # ---------------- TRANG 2: PHẦN CỨNG & CÂN CHỈNH SERVO ----------------
    def _build_page_hardware(self):
        page = ctk.CTkScrollableFrame(self.pages_container, fg_color="transparent", corner_radius=0)
        page.grid(row=0, column=0, sticky="nsew")
        page.grid_columnconfigure((0, 1), weight=1)
        self.pages["hardware"] = page

        # Card 1: Kết nối ESP32 & Camera
        c1 = self._make_card(page, "Cơ bản · Kết nối ESP32-S3 và camera", 0, 0)
        r1 = ctk.CTkFrame(c1, fg_color="transparent")
        r1.pack(fill="x", padx=14, pady=6)
        ctk.CTkLabel(r1, text="Cổng COM", width=76, anchor="w", text_color=C_MUTED).pack(side="left")
        self.btn_connect = ctk.CTkButton(r1, text="Kết nối", width=96, corner_radius=9,
                                         fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK,
                                         command=self.toggle_serial)
        self.btn_connect.pack(side="right")
        ctk.CTkButton(r1, text="Tải lại", width=58, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_HOVER, command=self.refresh_ports).pack(side="right", padx=(0, 4))
        self.port_var = ctk.StringVar(value=self.config.get("port", "COM6"))
        self.port_menu = ctk.CTkOptionMenu(r1, variable=self.port_var, values=[self.port_var.get() or "COM6"],
                                           width=90, corner_radius=9, fg_color=C_SURFACE)
        self.port_menu.pack(side="left", fill="x", expand=True, padx=(0, 4))

        r2 = ctk.CTkFrame(c1, fg_color="transparent")
        r2.pack(fill="x", padx=14, pady=6)
        ctk.CTkLabel(r2, text="Camera", width=76, anchor="w", text_color=C_MUTED).pack(side="left")
        ctk.CTkButton(r2, text="Mở", width=46, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_HOVER, command=self.open_camera).pack(side="right")
        ctk.CTkButton(r2, text="Phone", width=54, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_INDIGO, command=self._open_phone_cam_dialog).pack(side="right", padx=(0, 4))
        self.btn_refresh_cams = ctk.CTkButton(r2, text="Tải lại", width=56, corner_radius=9, fg_color=C_SURFACE,
                                              hover_color=C_HOVER, command=self.refresh_cameras)
        self.btn_refresh_cams.pack(side="right", padx=(0, 4))
        init_cam = str(self.config.get("cam_idx", 0))
        self.cam_var = ctk.StringVar(value=init_cam)
        self.cam_menu = ctk.CTkComboBox(r2, variable=self.cam_var, values=[init_cam], width=90,
                                        corner_radius=9, fg_color=C_SURFACE, border_color=C_BORDER,
                                        button_color="#1E3050", button_hover_color=C_HOVER,
                                        command=self._on_camera_selected)
        self.cam_menu.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.cam_entry = self.cam_menu._entry

        r2b = ctk.CTkFrame(c1, fg_color="transparent")
        r2b.pack(fill="x", padx=14, pady=6)
        ctk.CTkLabel(r2b, text="Vùng ROI", width=76, anchor="w", text_color=C_MUTED).pack(side="left")
        roi_map = {
            "auto": "Tự động bám sách",
            "bg_sub": "Tách nền ΔLab (Chính xác)",
            "center": "Trung tâm 84%",
            "full": "Toàn khung 96%",
        }
        self.roi_menu = ctk.CTkOptionMenu(r2b, values=list(roi_map.values()), width=145, corner_radius=9,
                                          fg_color=C_SURFACE, command=self._on_roi_changed)
        self.roi_menu.set(roi_map.get(self.roi_mode, "Tự động bám sách"))
        self.roi_menu.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(
            r2b, text="Chụp nền trống", width=106, height=28, corner_radius=9,
            fg_color=C_INDIGO, text_color=C_INK, hover_color=C_INDIGO_H,
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._capture_bg_reference,
        ).pack(side="right")

        self.roi_hint_lbl = ctk.CTkLabel(c1, text="", font=ctk.CTkFont("Segoe UI", 10),
                                         text_color=C_AMBER, anchor="w")
        self.roi_hint_lbl.pack(fill="x", padx=(90, 14), pady=(0, 2))
        self._sync_roi_menu_state()

        r2c = ctk.CTkFrame(c1, fg_color="transparent")
        r2c.pack(fill="x", padx=14, pady=6)
        ctk.CTkLabel(r2c, text="Vùng Trạm 1", width=76, anchor="w", text_color=C_MUTED).pack(side="left")
        zone_map = {
            "bottom": "Nửa dưới (Dưới→Trên)",
            "top": "Nửa trên (Trên→Dưới)",
            "left": "Nửa trái (Trái→Phải)",
            "right": "Nửa phải (Phải→Trái)",
            "full": "Toàn khung (Tắt khóa)",
        }
        self.zone_menu = ctk.CTkOptionMenu(r2c, values=list(zone_map.values()), width=145, corner_radius=9,
                                           fg_color=C_SURFACE, command=self._on_scan_zone_changed)
        self.zone_menu.set(zone_map.get(self.scan_zone, "Nửa dưới (Dưới→Trên)"))
        self.zone_menu.pack(side="left", fill="x", expand=True)

        r3 = ctk.CTkFrame(c1, fg_color="transparent")
        r3.pack(fill="x", padx=14, pady=(6, 12))
        ctk.CTkLabel(r3, text="Trễ chụp (ms)", width=76, anchor="w", text_color=C_MUTED).pack(side="left")
        self.delay_lbl = ctk.CTkLabel(r3, text=f"{self.capture_delay_ms} ms", width=58,
                                      font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_SKY)
        self.delay_lbl.pack(side="right")
        self.delay_slider = ctk.CTkSlider(r3, from_=0, to=2500, number_of_steps=250,
                                          button_color=C_INDIGO, progress_color=C_INDIGO,
                                          command=self._on_delay_slider)
        self.delay_slider.set(min(2500, max(0, self.capture_delay_ms)))
        self.delay_slider.pack(side="left", fill="x", expand=True, padx=6)

        ctk.CTkLabel(c1, text="Mẹo: cắm cáp USB vào máy rồi bấm 'Tải lại' để nhận cổng COM; chọn đúng camera đang chiếu vào băng tải.",
                     font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED, anchor="w",
                     wraplength=440, justify="left").pack(fill="x", padx=14, pady=(0, 12))

        # Card 2: Băng tải BTS7960
        c2 = self._make_card(page, "Cơ bản · Băng tải (BTS7960)", 0, 1)
        br1 = ctk.CTkFrame(c2, fg_color="transparent")
        br1.pack(fill="x", padx=14, pady=6)
        br1.grid_columnconfigure((0, 1, 2), weight=1)
        self.btn_hw_conv_on = ctk.CTkButton(br1, text="Chạy", width=0, corner_radius=10, fg_color=C_EMERALD,
                                            hover_color=C_EMERALD_H, text_color=C_INK, command=self._ui_conv_on)
        self.btn_hw_conv_on.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.btn_hw_conv_off = ctk.CTkButton(br1, text="Dừng", width=0, corner_radius=10, fg_color=C_ROSE,
                                             hover_color=C_ROSE_H, command=self._ui_conv_off)
        self.btn_hw_conv_off.grid(row=0, column=1, sticky="ew", padx=3)
        self.btn_hw_reverse = ctk.CTkButton(br1, text="Đảo chiều", width=0, corner_radius=10, fg_color=C_SURFACE,
                      hover_color=C_HOVER, command=lambda: self._manual_route("CONV_REV"))
        self.btn_hw_reverse.grid(row=0, column=2, sticky="ew", padx=(4, 0))

        br2 = ctk.CTkFrame(c2, fg_color="transparent")
        br2.pack(fill="x", padx=14, pady=(8, 10))
        ctk.CTkLabel(br2, text="Tốc độ PWM", width=78, anchor="w", text_color=C_MUTED).pack(side="left")
        self.spd_lbl = ctk.CTkLabel(br2, text=f"{self.conveyor_speed} ({int(self.conveyor_speed*100/255)}%)",
                                    width=80, font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_EMERALD)
        self.spd_lbl.pack(side="right")
        self.spd_slider = ctk.CTkSlider(br2, from_=0, to=255, number_of_steps=51,
                                        button_color=C_EMERALD, progress_color=C_EMERALD,
                                        command=self._on_speed_slider)
        self.spd_slider.set(self.conveyor_speed)
        self.spd_slider.pack(side="left", fill="x", expand=True, padx=6)

        br3 = ctk.CTkFrame(c2, fg_color="transparent")
        br3.pack(fill="x", padx=14, pady=(0, 8))
        br3.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(br3, text="Xóa FIFO", width=0, height=30, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_HOVER, command=lambda: self.send_cmd("CLEAR_QUEUE")).grid(row=0, column=0, sticky="ew", padx=(0, 4), pady=(0, 4))
        ctk.CTkButton(br3, text="Reset ESP32", width=0, height=30, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_ROSE_H, command=self._ui_reset_esp).grid(row=0, column=1, sticky="ew", padx=(4, 0), pady=(0, 4))
        self.btn_hw_reject = ctk.CTkButton(br3, text="Đảo loại vật lạ", width=0, height=30, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_ROSE_H, command=lambda: self._manual_route("REJECT_REV"))
        self.btn_hw_reject.grid(row=1, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(br3, text="Test còi", width=0, height=30, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_HOVER, command=lambda: self.send_cmd("BEEP")).grid(row=1, column=1, sticky="ew", padx=(4, 0))

        # Card An toàn vận hành — luôn hiển thị, KHÔNG nằm trong nhóm nâng cao có thể ẩn
        c2b = self._make_card(page, "An toàn vận hành · Luôn hiển thị", 1, 0)
        c2b.grid_configure(columnspan=2)

        br4 = ctk.CTkFrame(c2b, fg_color="transparent")
        br4.pack(fill="x", padx=14, pady=(4, 6))
        self.sw_stop_capture = ctk.CTkSwitch(
            br4,
            text="Dừng chụp nét (Stop & Go)",
            progress_color=C_EMERALD,
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._on_stop_capture_toggle,
        )
        if getattr(self, "stop_to_capture", True):
            self.sw_stop_capture.select()
        self.sw_stop_capture.pack(side="left")

        br4_s = ctk.CTkFrame(c2b, fg_color="transparent")
        br4_s.pack(fill="x", padx=14, pady=(0, 8))
        ctk.CTkLabel(br4_s, text="Ổn định dừng (ms)", width=108, anchor="w", text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11)).pack(side="left")
        self.settle_lbl = ctk.CTkLabel(br4_s, text=f"{self.stop_settle_ms} ms", width=54,
                                       font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_SKY)
        self.settle_lbl.pack(side="right")
        self.settle_slider = ctk.CTkSlider(br4_s, from_=60, to=400, number_of_steps=17,
                                           button_color=C_SKY, progress_color=C_SKY,
                                           command=self._on_settle_slider)
        self.settle_slider.set(min(400, max(60, self.stop_settle_ms)))
        self.settle_slider.pack(side="left", fill="x", expand=True, padx=6)

        def _on_auto_reject_toggle():
            self.auto_reject_non_book = bool(self.auto_reject_switch.get())
            self._save_config()
            self.log_ai(
                "[Vật lạ] Đã BẬT tự xử lý vật lạ (Đảo loại CB18 / Dừng an toàn + còi khi có sách khác)"
                if self.auto_reject_non_book else
                "[CẢNH BÁO] Đã TẮT tự xử lý vật lạ (đẩy về ngăn mặc định)"
            )

        self.auto_reject_switch = ctk.CTkSwitch(
            c2b, text="Tự xử lý vật lạ (Đảo loại / Dừng an toàn)",
            progress_color=C_ROSE, font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=_on_auto_reject_toggle,
        )
        if self.auto_reject_non_book:
            self.auto_reject_switch.select()
        self.auto_reject_switch.pack(anchor="w", padx=14, pady=(0, 4))

        br5 = ctk.CTkFrame(c2b, fg_color="transparent")
        br5.pack(fill="x", padx=14, pady=(0, 6))
        ctk.CTkLabel(br5, text="Đảo loại (ms)", width=78, anchor="w", text_color=C_MUTED).pack(side="left")
        init_rej = min(10000, max(800, int(getattr(self, "reject_rev_ms", 3000))))
        self.rej_ms_lbl = ctk.CTkLabel(br5, text=f"{init_rej} ms", width=64,
                                       font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_ROSE)
        self.rej_ms_lbl.pack(side="right")

        def _on_rej_slider(v):
            ms = int(round(v))
            if ms == getattr(self, "reject_rev_ms", 3000):
                return
            self.reject_rev_ms = ms
            self.rej_ms_lbl.configure(text=f"{ms} ms")
            self._debounce_ui("reject_rev_ms", 250, lambda val=ms: (self.send_cmd(f"REJECT_MS:{val}"), self._save_config()))

        self.rej_ms_slider = ctk.CTkSlider(br5, from_=800, to=10000, number_of_steps=46,
                                           button_color=C_ROSE, progress_color=C_ROSE,
                                           command=_on_rej_slider)
        self.rej_ms_slider.set(init_rej)
        self.rej_ms_slider.pack(side="left", fill="x", expand=True, padx=6)

        ctk.CTkLabel(c2b, text="Đảo loại đẩy sách ngoài quy tắc / vật lạ ra khỏi băng tải. Nên bật để máy tự xử lý an toàn.",
                     font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED, anchor="w",
                     wraplength=880, justify="left").pack(fill="x", padx=14, pady=(0, 10))

        # Nhóm Nâng cao (ẩn/hiện được) — không chứa điều khiển an toàn
        self._advanced_toggle = ctk.CTkButton(page, text="Mở nâng cao · Tay gạt, cảm biến và RFID",
                                              height=34, fg_color=C_SURFACE, text_color=C_AMBER,
                                              command=self._toggle_hardware_settings)
        self._advanced_toggle.grid(row=2, column=0, columnspan=2, sticky="ew", padx=6, pady=6)
        c3 = self._make_card(page, "Nâng cao · Cân chỉnh hai tay gạt (NVS)", 3, 0)
        self.s1_c = self._make_angle_row(c3, "Servo 1 Nghỉ (GPIO 11)", self.config.get("servo1_close", 25), "SERVO1_SET")
        self.s1_o = self._make_angle_row(c3, "Servo 1 Gạt  (GPIO 11)", self.config.get("servo1_open", 125), "SERVO1_SET")
        self.s2_c = self._make_angle_row(c3, "Servo 2 Nghỉ (GPIO 9)",  self.config.get("servo2_close", 20), "SERVO2_SET")
        self.s2_o = self._make_angle_row(c3, "Servo 2 Gạt  (GPIO 9)",  self.config.get("servo2_open", 85),  "SERVO2_SET")

        sw_row = ctk.CTkFrame(c3, fg_color="transparent")
        sw_row.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(sw_row, text="Giữ gạt (ms)", width=132, anchor="w", text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11)).pack(side="left")
        init_sw = min(5000, max(150, int(getattr(self, "sweep_hold_ms", 380))))
        self.sweep_hold_lbl = ctk.CTkLabel(sw_row, text=f"{init_sw} ms", width=56,
                                           font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_SKY)
        self.sweep_hold_lbl.pack(side="right")

        def _on_sweep_hold(v):
            ms = int(round(v))
            if ms == getattr(self, "sweep_hold_ms", 380):
                return
            self.sweep_hold_ms = ms
            self.sweep_hold_lbl.configure(text=f"{ms} ms")
            self._debounce_ui("sweep_hold", 250, lambda val=ms: (self.send_cmd(f"SWEEP_HOLD:{val}"), self._save_config()))

        self.sweep_hold_slider = ctk.CTkSlider(sw_row, from_=150, to=5000, number_of_steps=97,
                                               button_color=C_SKY, progress_color=C_SKY,
                                               command=_on_sweep_hold)
        self.sweep_hold_slider.set(init_sw)
        self.sweep_hold_slider.pack(side="left", fill="x", expand=True, padx=6)

        sr = ctk.CTkFrame(c3, fg_color="transparent")
        sr.pack(fill="x", padx=14, pady=(8, 12))
        sr.grid_columnconfigure((0, 1), weight=1)
        sr.grid_columnconfigure(2, weight=2)
        ctk.CTkButton(sr, text="Gạt thử S1", width=0, corner_radius=9, fg_color=C_SKY,
                      hover_color=C_SKY_H, text_color=C_INK, command=lambda: self.send_cmd("SWEEP1")).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(sr, text="Gạt thử S2", width=0, corner_radius=9, fg_color=C_AMBER,
                      hover_color=C_AMBER_H, text_color=C_INK, command=lambda: self.send_cmd("SWEEP2")).grid(row=0, column=1, sticky="ew", padx=3)
        ctk.CTkButton(sr, text="Lưu Flash ESP32", width=0, corner_radius=9, fg_color=C_INDIGO,
                      hover_color=C_INDIGO_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 12, "bold"),
                      command=self._save_servo_limits).grid(row=0, column=2, sticky="ew", padx=(4, 0))

        # Card 4: Cảm biến IR & Cực tính
        c4 = self._make_card(page, "Nâng cao · Cảm biến và RFID", 3, 1)
        self._advanced_cards = (c3, c4)
        self._advanced_visible = True
        self._toggle_hardware_settings()
        srow = ctk.CTkFrame(c4, fg_color="transparent")
        srow.pack(fill="x", padx=14, pady=10)
        srow.grid_columnconfigure((0, 1, 2), weight=1)
        self.s_pills = {}
        for idx, (k, lbl) in enumerate([("s0", "Trạm 1\nGPIO 18"), ("s1", "Ngăn 1 (1R)\nGPIO 17"), ("s2", "Ngăn 2 (2R)\nGPIO 15")]):
            p = ctk.CTkLabel(srow, text=lbl, height=58, corner_radius=12,
                             fg_color=C_SURFACE, text_color=C_MUTED,
                             font=ctk.CTkFont("Segoe UI", 11, "bold"))
            p.grid(row=0, column=idx, sticky="ew", padx=4)
            self.s_pills[k] = p

        prow = ctk.CTkFrame(c4, fg_color="transparent")
        prow.pack(fill="x", padx=14, pady=(4, 8))
        prow.grid_columnconfigure((0, 1, 2), weight=1)
        ctk.CTkButton(prow, text="Đọc trạng thái", width=0, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_HOVER, command=lambda: self.send_cmd("STATUS")).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.btn_pol_high = ctk.CTkButton(prow, text="Active HIGH", width=0, corner_radius=9, fg_color=C_SURFACE,
                                          hover_color=C_HOVER, command=lambda: self.send_cmd("POLARITY:HIGH"))
        self.btn_pol_high.grid(row=0, column=1, sticky="ew", padx=3)
        self.btn_pol_low = ctk.CTkButton(prow, text="Active LOW", width=0, corner_radius=9, fg_color=C_SURFACE,
                                         hover_color=C_HOVER, command=lambda: self.send_cmd("POLARITY:LOW"))
        self.btn_pol_low.grid(row=0, column=2, sticky="ew", padx=(4, 0))

        preset_row = ctk.CTkFrame(c4, fg_color="transparent")
        preset_row.pack(fill="x", padx=14, pady=(0, 6))
        preset_row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(
            preset_row, text="Preset Omron E3Z-LS61", width=0, corner_radius=9, fg_color=C_SURFACE,
            hover_color=C_HOVER, command=lambda: (self.send_cmd("SENSOR_PRESET:OMRON"), self.send_cmd("STATUS")),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(
            preset_row, text="Preset IR thường", width=0, corner_radius=9, fg_color=C_SURFACE,
            hover_color=C_HOVER, command=lambda: (self.send_cmd("SENSOR_PRESET:IR"), self.send_cmd("STATUS")),
        ).grid(row=0, column=1, sticky="ew", padx=(4, 0))

        deb_row = ctk.CTkFrame(c4, fg_color="transparent")
        deb_row.pack(fill="x", padx=14, pady=2)
        ctk.CTkLabel(deb_row, text="Lọc nhiễu (Debounce)", width=118, anchor="w", text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11)).pack(side="left")
        init_deb = min(200, max(5, int(getattr(self, "sensor_debounce_ms", 25))))
        self.debounce_lbl = ctk.CTkLabel(deb_row, text=f"{init_deb} ms", width=58,
                                         font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_EMERALD)
        self.debounce_lbl.pack(side="right")

        def _on_debounce_ms(v):
            ms = int(round(v))
            if ms == getattr(self, "sensor_debounce_ms", 25):
                return
            self.sensor_debounce_ms = ms
            self.debounce_lbl.configure(text=f"{ms} ms")
            self._debounce_ui("sensor_debounce_ms", 250, lambda val=ms: (self.send_cmd(f"DEBOUNCE:{val}"), self._save_config()))

        self.debounce_slider = ctk.CTkSlider(deb_row, from_=5, to=200, number_of_steps=39,
                                             button_color=C_EMERALD, progress_color=C_EMERALD,
                                             command=_on_debounce_ms)
        self.debounce_slider.set(init_deb)
        self.debounce_slider.pack(side="left", fill="x", expand=True, padx=6)

        # Chỉnh độ trễ từ lúc Cảm biến 1 (Ngăn 1) & Cảm biến 2 (Ngăn 2) kích tới khi gạt
        ctk.CTkFrame(c4, height=1, fg_color=C_BORDER).pack(fill="x", padx=14, pady=(2, 8))

        d1_row = ctk.CTkFrame(c4, fg_color="transparent")
        d1_row.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(d1_row, text="Trễ CB 1 (Ngăn 1)", width=118, anchor="w", text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11)).pack(side="left")
        init_d1 = min(2000, max(0, int(getattr(self, "sensor1_delay_ms", 0))))
        self.s1_delay_lbl = ctk.CTkLabel(d1_row, text=f"{init_d1} ms", width=58,
                                         font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_SKY)
        self.s1_delay_lbl.pack(side="right")

        def _on_s1_delay(v):
            ms = int(round(v))
            if ms == getattr(self, "sensor1_delay_ms", 0):
                return
            self.sensor1_delay_ms = ms
            self.s1_delay_lbl.configure(text=f"{ms} ms")
            self._debounce_ui("s1_delay_ms", 250, lambda val=ms: (self.send_cmd(f"S1_DELAY:{val}"), self._save_config()))

        self.s1_delay_slider = ctk.CTkSlider(d1_row, from_=0, to=2000, number_of_steps=200,
                                             button_color=C_SKY, progress_color=C_SKY,
                                             command=_on_s1_delay)
        self.s1_delay_slider.set(init_d1)
        self.s1_delay_slider.pack(side="left", fill="x", expand=True, padx=6)

        d2_row = ctk.CTkFrame(c4, fg_color="transparent")
        d2_row.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(d2_row, text="Trễ CB 2 (Ngăn 2)", width=118, anchor="w", text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11)).pack(side="left")
        init_d2 = min(2000, max(0, int(getattr(self, "sensor2_delay_ms", 0))))
        self.s2_delay_lbl = ctk.CTkLabel(d2_row, text=f"{init_d2} ms", width=58,
                                         font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_AMBER)
        self.s2_delay_lbl.pack(side="right")

        def _on_s2_delay(v):
            ms = int(round(v))
            if ms == getattr(self, "sensor2_delay_ms", 0):
                return
            self.sensor2_delay_ms = ms
            self.s2_delay_lbl.configure(text=f"{ms} ms")
            self._debounce_ui("s2_delay_ms", 250, lambda val=ms: (self.send_cmd(f"S2_DELAY:{val}"), self._save_config()))

        self.s2_delay_slider = ctk.CTkSlider(d2_row, from_=0, to=2000, number_of_steps=200,
                                             button_color=C_AMBER, progress_color=C_AMBER,
                                             command=_on_s2_delay)
        self.s2_delay_slider.set(init_d2)
        self.s2_delay_slider.pack(side="left", fill="x", expand=True, padx=6)

        ctk.CTkLabel(
            c4, text="Độ trễ từ lúc cảm biến CB17 / CB15 nhận sách đến khi tay gạt đẩy (0 ms = gạt ngay)",
            font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED, anchor="w", wraplength=440, justify="left",
        ).pack(fill="x", padx=14, pady=(2, 6))

        def _reset_sensor_delays():
            self.sensor1_delay_ms = 0
            self.sensor2_delay_ms = 0
            self.s1_delay_lbl.configure(text="0 ms")
            self.s2_delay_lbl.configure(text="0 ms")
            self.s1_delay_slider.set(0)
            self.s2_delay_slider.set(0)
            self._save_sensor_delays()

        d_btns = ctk.CTkFrame(c4, fg_color="transparent")
        d_btns.pack(fill="x", padx=14, pady=(0, 12))
        d_btns.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(d_btns, text="Đặt về 0 ms", width=0, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_HOVER, command=_reset_sensor_delays).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(d_btns, text="Lưu trễ vào Flash ESP32", width=0, corner_radius=9, fg_color=C_INDIGO,
                      hover_color=C_INDIGO_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 11, "bold"),
                      command=self._save_sensor_delays).grid(row=0, column=1, sticky="ew", padx=(4, 0))

        ctk.CTkFrame(c4, height=1, fg_color=C_BORDER).pack(fill="x", padx=14, pady=(2, 8))
        self.door_status_lbl = ctk.CTkLabel(
            c4, text="Cửa trước (GPIO 10): Đang đóng",
            font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_MUTED, anchor="w",
        )
        self.door_status_lbl.pack(fill="x", padx=14, pady=(0, 6))
        door_btns = ctk.CTkFrame(c4, fg_color="transparent")
        door_btns.pack(fill="x", padx=14, pady=(0, 12))
        door_btns.grid_columnconfigure((0, 1, 2), weight=1)
        ctk.CTkButton(
            door_btns, text="Mở cửa", width=0, corner_radius=9, fg_color=C_SURFACE,
            hover_color=C_HOVER, command=lambda: self.send_cmd("DOOR_OPEN"),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(
            door_btns, text="Đóng cửa", width=0, corner_radius=9, fg_color=C_SURFACE,
            hover_color=C_HOVER, command=lambda: self.send_cmd("DOOR_CLOSE"),
        ).grid(row=0, column=1, sticky="ew", padx=3)
        ctk.CTkButton(
            door_btns, text="Mở 3s tự đóng", width=0, corner_radius=9, fg_color=C_SURFACE,
            hover_color=C_HOVER, command=lambda: self.send_cmd("DOOR_OPEN:3000"),
        ).grid(row=0, column=2, sticky="ew", padx=(4, 0))
        ctk.CTkButton(
            c4, text="Quản lý Thẻ Học Sinh RFID...", height=34, corner_radius=9, fg_color=C_INDIGO,
            hover_color=C_INDIGO_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 12, "bold"),
            command=self._open_rfid_manager_popup,
        ).pack(fill="x", padx=14, pady=(0, 6))
        ctk.CTkButton(
            c4, text="Mở Quầy Mượn – Trả (Web)", height=32, corner_radius=9, fg_color=C_SURFACE,
            hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 12, "bold"),
            command=self._open_loans_web_desk,
        ).pack(fill="x", padx=14, pady=(0, 12))

    def _open_loans_web_desk(self):
        import webbrowser
        try:
            from booksort.web import server_app as dashboard_server
            url = dashboard_server.ensure_dashboard_running(open_browser=False)
            webbrowser.open(f"{url}/#loans")
        except Exception:
            webbrowser.open("http://127.0.0.1:8080/#loans")

    def _open_rfid_manager_popup(self):
        existing = getattr(self, "_rfid_mgr_win", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            existing.focus_force()
            return

        win = ctk.CTkToplevel(self.root)
        win.title("Quản lý Thẻ Học Sinh RFID (MFRC522)")
        win.geometry("920x560")
        win.configure(fg_color=C_BG)
        win.lift()
        win.focus_force()
        self._rfid_mgr_win = win

        body = ctk.CTkFrame(win, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=14, pady=12)
        body.grid_columnconfigure(0, weight=5)
        body.grid_columnconfigure(1, weight=6)
        body.grid_rowconfigure(0, weight=1)

        form_card = ctk.CTkFrame(body, fg_color=C_CARD, corner_radius=12, border_width=1, border_color=C_BORDER)
        form_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        ctk.CTkLabel(
            form_card, text="Đăng ký / Sửa Thẻ Học Sinh (Quẹt thẻ tự điền UID)",
            font=ctk.CTkFont("Segoe UI", 13, "bold"), text_color=C_TEXT,
        ).pack(anchor="w", padx=14, pady=(12, 8))

        uid_var = ctk.StringVar(value=getattr(self, "last_rfid_uid", "") or "")
        name_var = ctk.StringVar()
        class_var = ctk.StringVar()
        code_var = ctk.StringVar()
        notes_var = ctk.StringVar()

        def _add_row(lbl_txt, var_obj, placeholder=""):
            r = ctk.CTkFrame(form_card, fg_color="transparent")
            r.pack(fill="x", padx=14, pady=5)
            ctk.CTkLabel(r, text=lbl_txt, width=135, anchor="w", font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_MUTED).pack(side="left")
            ent = ctk.CTkEntry(r, textvariable=var_obj, placeholder_text=placeholder, height=32, corner_radius=8)
            ent.pack(side="left", fill="x", expand=True)
            return ent

        _add_row("UID thẻ RFID:", uid_var, "Quẹt thẻ hoặc nhập UID (vd A1B2C3D4)")
        _add_row("Họ tên học sinh *:", name_var, "Vd: Nguyễn Văn A")
        _add_row("Lớp:", class_var, "Vd: 10/3")
        _add_row("Mã học sinh / thẻ:", code_var, "Vd: HS10301 (để trống lấy UID)")
        _add_row("Ghi chú:", notes_var, "")

        status_lbl = ctk.CTkLabel(form_card, text="Sẵn sàng — chạm thẻ học sinh lên đầu đọc MFRC522.", font=ctk.CTkFont("Segoe UI", 11), text_color=C_SKY, anchor="w", wraplength=340)
        status_lbl.pack(fill="x", padx=14, pady=(10, 6))

        list_card = ctk.CTkFrame(body, fg_color=C_CARD, corner_radius=12, border_width=1, border_color=C_BORDER)
        list_card.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        list_card.grid_rowconfigure(1, weight=1)
        list_card.grid_columnconfigure(0, weight=1)

        top_bar = ctk.CTkFrame(list_card, fg_color="transparent")
        top_bar.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 6))
        search_var = ctk.StringVar()
        ctk.CTkEntry(top_bar, textvariable=search_var, placeholder_text="Tìm theo UID, tên học sinh, lớp, mã HS...", height=30, corner_radius=8).pack(side="left", fill="x", expand=True, padx=(0, 6))

        tags_box = ctk.CTkTextbox(list_card, font=ctk.CTkFont("Consolas", 11), fg_color=C_BG, text_color=C_TEXT, corner_radius=8)
        tags_box.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        tags_box.configure(state="disabled")

        def _refresh_list():
            items = ldb.get_db().list_rfid_tags(q=search_var.get(), tag_type="borrower", limit=200)
            tags_box.configure(state="normal")
            tags_box.delete("1.0", "end")
            if not items:
                tags_box.insert("1.0", "Chưa có thẻ học sinh nào được đăng ký.\nHãy quẹt thẻ hoặc nhập UID ở cột bên trái rồi bấm 'Lưu thẻ học sinh'.")
            else:
                lines = [f"Tổng: {len(items)} thẻ học sinh RFID", "=" * 54]
                for it in items:
                    cnt = int(it.get("active_loan_count") or 0)
                    b_code = it.get("borrower_code") or it["uid"]
                    lines.append(
                        f"[{it['uid']}] {it.get('borrower_name') or '—'} | Lớp: {it.get('borrower_class') or '—'} | Mã: {b_code} | Đang mượn: {cnt} cuốn"
                    )
                tags_box.insert("1.0", "\n".join(lines))
            tags_box.configure(state="disabled")

        def _save_tag():
            u = uid_var.get().strip().upper()
            bname = name_var.get().strip()
            if not u:
                status_lbl.configure(text="Vui lòng nhập hoặc quẹt UID thẻ RFID!", text_color=C_ROSE)
                return
            if not bname:
                status_lbl.configure(text="Vui lòng nhập họ tên học sinh!", text_color=C_ROSE)
                return
            try:
                ldb.get_db().upsert_rfid_tag(
                    uid=u,
                    tag_type="borrower",
                    borrower_name=bname,
                    borrower_class=class_var.get().strip(),
                    borrower_code=code_var.get().strip(),
                    notes=notes_var.get().strip(),
                )
                status_lbl.configure(text=f"Đã lưu thẻ học sinh [{u}] — {bname}!", text_color=C_EMERALD)
                _refresh_list()
            except Exception as exc:
                status_lbl.configure(text=f"Lỗi lưu thẻ: {exc}", text_color=C_ROSE)

        def _delete_tag():
            u = uid_var.get().strip().upper()
            if not u:
                return
            if ldb.get_db().delete_rfid_tag(u):
                status_lbl.configure(text=f"Đã xóa thẻ [{u}].", text_color=C_AMBER)
                _refresh_list()
            else:
                status_lbl.configure(text=f"Không tìm thấy thẻ [{u}] để xóa.", text_color=C_MUTED)

        def _on_tap_fill(t_uid: str, tag_info):
            if not win.winfo_exists():
                return
            uid_var.set(t_uid)
            if isinstance(tag_info, dict) and tag_info.get("tag_type") == "borrower":
                name_var.set(tag_info.get("borrower_name") or "")
                class_var.set(tag_info.get("borrower_class") or "")
                code_var.set(tag_info.get("borrower_code") or "")
                notes_var.set(tag_info.get("notes") or "")
                cnt = int(tag_info.get("active_loan_count") or 0)
                status_lbl.configure(text=f"Đã nhận diện thẻ [{t_uid}] — Đang mượn {cnt} cuốn!", text_color=C_EMERALD)
            else:
                status_lbl.configure(text=f"Thẻ học sinh mới [{t_uid}] — nhập họ tên rồi bấm 'Lưu thẻ học sinh'.", text_color=C_SKY)

        self._rfid_mgr_on_tap = _on_tap_fill

        btn_row = ctk.CTkFrame(form_card, fg_color="transparent")
        btn_row.pack(fill="x", padx=14, pady=(4, 12))
        btn_row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(btn_row, text="Lưu thẻ học sinh", height=34, corner_radius=9, fg_color=C_EMERALD, hover_color=C_EMERALD_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 12, "bold"), command=_save_tag).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(btn_row, text="Xóa thẻ", height=34, corner_radius=9, fg_color=C_ROSE, hover_color=C_ROSE_H, font=ctk.CTkFont("Segoe UI", 12, "bold"), command=_delete_tag).grid(row=0, column=1, sticky="ew", padx=(4, 0))
        ctk.CTkButton(top_bar, text="Tìm / Tải lại", width=96, height=30, corner_radius=8, command=_refresh_list).pack(side="right")

        def _on_close_mgr():
            self._rfid_mgr_on_tap = None
            self._rfid_mgr_win = None
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", _on_close_mgr)
        _refresh_list()

    def _toggle_hardware_settings(self):
        self._advanced_visible = not self._advanced_visible
        for card in self._advanced_cards:
            if self._advanced_visible:
                card.grid()
            else:
                card.grid_remove()
        self._advanced_toggle.configure(text=("Thu gọn" if self._advanced_visible else "Mở")
                                        + " nâng cao · Tay gạt, cảm biến và RFID")

    def _make_card(self, parent, title, row, col):
        card = ctk.CTkFrame(parent, fg_color=C_CARD, corner_radius=16,
                            border_width=1, border_color=C_BORDER)
        card.grid(row=row, column=col, sticky="nsew", padx=6, pady=6)
        ctk.CTkLabel(card, text=title, font=ctk.CTkFont("Segoe UI", 13, "bold"),
                     text_color=C_TEXT).pack(anchor="w", padx=14, pady=(12, 6))
        return card

    def _make_angle_row(self, parent, label, init_val, cmd_prefix):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(row, text=label, width=140, anchor="w", text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11)).pack(side="left")
        val_lbl = ctk.CTkLabel(row, text=f"{int(init_val)}°", width=40,
                               font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_TEXT)
        val_lbl.pack(side="right")

        last_ang = [int(round(init_val))]

        def _on_slide(v):
            ang = int(round(v))
            if ang == last_ang[0]:
                return
            last_ang[0] = ang
            val_lbl.configure(text=f"{ang}°")
            self._debounce_ui(f"ang_{label}", 60, lambda a=ang: self.send_cmd(f"{cmd_prefix}:{a}"))

        sl = ctk.CTkSlider(row, from_=0, to=180, number_of_steps=180,
                           button_color=C_INDIGO, progress_color=C_INDIGO, command=_on_slide)
        sl.set(init_val)
        sl.pack(side="left", fill="x", expand=True, padx=6)
        return sl

    # ---------------- TRANG 3: AI & DẠY HỌC ----------------
    def _build_page_ai(self):
        page = ctk.CTkScrollableFrame(self.pages_container, fg_color="transparent", corner_radius=0)
        page.grid(row=0, column=0, sticky="nsew")
        page.grid_columnconfigure((0, 1), weight=1)
        self.pages["ai"] = page

        # Card 1: Động cơ AI (Cục bộ EasyOCR / Hybrid / Cloud Vision)
        c1 = self._make_card(page, "Động cơ AI & Cloud Vision", 0, 0)
        self._ocr_device = ctk.CTkLabel(c1, text="EasyOCR · Chưa nạp mô hình", anchor="w",
                                         font=ctk.CTkFont("Segoe UI", 12, "bold"), text_color=C_AMBER)
        self._ocr_device.pack(fill="x", padx=14, pady=(0, 4))
        self.engine_seg = ctk.CTkSegmentedButton(
            c1, values=["Cục Bộ", "Hybrid", "Cloud Vision"], height=36, corner_radius=10,
            fg_color=C_SURFACE, selected_color=C_INDIGO_DK, selected_hover_color=C_INDIGO_DK_H,
            command=self._on_engine_changed
        )
        _eng_label = {"gemini": "Cloud Vision", "hybrid": "Hybrid"}.get(self.ai_engine, "Cục Bộ")
        self.engine_seg.set(_eng_label)
        self.engine_seg.pack(fill="x", padx=14, pady=(8, 6))
        ctk.CTkLabel(c1, text="Cục Bộ = nhanh, không cần mạng. Hybrid = tự dùng Cloud khi ảnh mờ. Cloud = chính xác cao khi có mạng.",
                     font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED, anchor="w",
                     wraplength=400, justify="left").pack(fill="x", padx=14, pady=(0, 6))

        r_prov = ctk.CTkFrame(c1, fg_color="transparent")
        r_prov.pack(fill="x", padx=14, pady=3)
        ctk.CTkLabel(r_prov, text="Cloud chính", width=82, anchor="w", text_color=C_MUTED).pack(side="left")
        self.provider_seg = ctk.CTkSegmentedButton(
            r_prov, values=["OpenRouter", "Google Gemini"], height=28, corner_radius=8,
            fg_color=C_SURFACE, selected_color=C_SKY_DK, selected_hover_color=C_SKY_DK_H,
            command=self._on_cloud_provider_changed,
        )
        self.provider_seg.set("OpenRouter" if self.cloud_provider == "openrouter" else "Google Gemini")
        self.provider_seg.pack(side="left", fill="x", expand=True)

        # Cấu hình Google Gemini Cloud
        r_gkey = ctk.CTkFrame(c1, fg_color="transparent")
        r_gkey.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_gkey, text="Gemini Key", width=82, anchor="w", text_color=C_MUTED).pack(side="left")
        self.api_key_entry = ctk.CTkEntry(
            r_gkey, placeholder_text="AIza...", height=30, corner_radius=9,
            fg_color=C_SURFACE, border_color=C_BORDER, show="•"
        )
        if self.gemini_api_key:
            self.api_key_entry.insert(0, self.gemini_api_key)
        self.api_key_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.btn_show_gkey = ctk.CTkButton(
            r_gkey, text="Hiện", width=46, height=30, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, command=self._toggle_api_key_visibility
        )
        self.btn_show_gkey.pack(side="right")

        r_gmod = ctk.CTkFrame(c1, fg_color="transparent")
        r_gmod.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_gmod, text="Model Gemini", width=82, anchor="w", text_color=C_MUTED).pack(side="left")
        self.gemini_model_var = ctk.StringVar(value=self.gemini_model)
        g_models = list(gv.GEMINI_MODELS)
        if self.gemini_model and self.gemini_model not in g_models:
            g_models.insert(0, self.gemini_model)
        self.gemini_model_box = ctk.CTkComboBox(
            r_gmod, variable=self.gemini_model_var, values=g_models, width=110,
            height=30, corner_radius=9, fg_color=C_SURFACE, border_color=C_BORDER,
            button_color="#1E3050", button_hover_color=C_HOVER,
            command=self._on_cloud_model_changed,
        )
        self.gemini_model_box.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.btn_scan_models = ctk.CTkButton(
            r_gmod, text="Quét", width=64, height=30, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self.check_available_models
        )
        self.btn_scan_models.pack(side="right")

        # OpenRouter Vision Cloud
        r_orkey = ctk.CTkFrame(c1, fg_color="transparent")
        r_orkey.pack(fill="x", padx=14, pady=3)
        ctk.CTkLabel(r_orkey, text="OpenRouter", width=82, anchor="w", text_color=C_MUTED).pack(side="left")
        self.or_key_entry = ctk.CTkEntry(
            r_orkey, placeholder_text="sk-or-v1-...", height=30, corner_radius=9,
            fg_color=C_SURFACE, border_color=C_BORDER, show="•",
        )
        if self.openrouter_api_key:
            self.or_key_entry.insert(0, self.openrouter_api_key)
        self.or_key_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.btn_show_orkey = ctk.CTkButton(
            r_orkey, text="Hiện", width=46, height=30, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, command=self._toggle_or_key_visibility,
        )
        self.btn_show_orkey.pack(side="right")

        r_ormod = ctk.CTkFrame(c1, fg_color="transparent")
        r_ormod.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_ormod, text="Model OR", width=82, anchor="w", text_color=C_MUTED).pack(side="left")
        self.or_model_var = ctk.StringVar(value=self.openrouter_model)
        or_models = list(gv.OPENROUTER_MODELS)
        if self.openrouter_model and self.openrouter_model not in or_models:
            or_models.insert(0, self.openrouter_model)
        self.or_model_box = ctk.CTkComboBox(
            r_ormod, variable=self.or_model_var, values=or_models, width=110,
            height=30, corner_radius=9, fg_color=C_SURFACE, border_color=C_BORDER,
            button_color="#1E3050", button_hover_color=C_HOVER,
            command=self._on_cloud_model_changed,
        )
        self.or_model_box.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(
            r_ormod, text="Test OR", width=68, height=30, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, command=self.test_openrouter_connection,
        ).pack(side="right")

        r_gb = ctk.CTkFrame(c1, fg_color="transparent")
        r_gb.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_gb, text="Books Key", width=82, anchor="w", text_color=C_MUTED).pack(side="left")
        ctk.CTkButton(
            r_gb, text="Tra thử", width=66, height=30, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, command=self.test_book_lookup
        ).pack(side="right")
        self.btn_show_gbkey = ctk.CTkButton(
            r_gb, text="Hiện", width=46, height=30, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, command=self._toggle_gbooks_key_visibility,
        )
        self.btn_show_gbkey.pack(side="right", padx=(0, 4))
        self.gbooks_key_entry = ctk.CTkEntry(
            r_gb, placeholder_text="Google Books Key (tùy chọn)", height=30, corner_radius=9,
            fg_color=C_SURFACE, border_color=C_BORDER, show="•"
        )
        if self.google_books_api_key:
            self.gbooks_key_entry.insert(0, self.google_books_api_key)
        self.gbooks_key_entry.pack(side="left", fill="x", expand=True, padx=(0, 4))

        r_gact = ctk.CTkFrame(c1, fg_color="transparent")
        r_gact.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_gact, text="Timeout (s)", width=82, anchor="w", text_color=C_MUTED).pack(side="left")
        self.gemini_timeout_entry = ctk.CTkEntry(
            r_gact, width=50, height=30, corner_radius=9, fg_color=C_SURFACE, border_color=C_BORDER
        )
        self.gemini_timeout_entry.insert(0, str(int(self.gemini_timeout) if self.gemini_timeout.is_integer() else self.gemini_timeout))
        self.gemini_timeout_entry.pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            r_gact, text="Lưu tất cả", width=88, height=30, corner_radius=9,
            fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK, command=self.save_gemini_settings
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            r_gact, text="Test Gemini", width=90, height=30, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, command=self.test_gemini_connection
        ).pack(side="left")

        self.gemini_detail_lbl = ctk.CTkLabel(
            c1, text=f"Cloud: {self._active_cloud_label() if self._has_cloud_key() else 'Chưa có API Key'}",
            font=ctk.CTkFont("Segoe UI", 11), text_color=C_SKY if self._has_cloud_key() else C_MUTED,
            anchor="w", justify="left", wraplength=360
        )
        self.gemini_detail_lbl.pack(fill="x", padx=14, pady=(2, 4))

        self.web_switch = ctk.CTkSwitch(c1, text="Tra cứu Google Books + kiểm chứng PPDVN (VN)",
                                        progress_color=C_INDIGO, command=self._save_config)
        if self.config.get("web_lookup", True):
            self.web_switch.select()
        self.web_switch.pack(anchor="w", padx=14, pady=(4, 10))

        ctk.CTkLabel(
            c1, text="Chế độ giao diện (App & Web)",
            font=ctk.CTkFont("Segoe UI", 12, "bold"), text_color=C_TEXT
        ).pack(anchor="w", padx=14, pady=(2, 4))
        self.web_ui_mode_seg = ctk.CTkSegmentedButton(
            c1,
            values=["Tinh gọn (Sang trọng)", "Đầy đủ (Số liệu)"],
            height=30,
            corner_radius=9,
            selected_color=C_INDIGO_DK,
            selected_hover_color=C_INDIGO_DK_H,
            command=self._on_web_ui_mode_change,
        )
        self.web_ui_mode_seg.set("Đầy đủ (Số liệu)" if self.app_ui_mode == "classic" else "Tinh gọn (Sang trọng)")
        self.web_ui_mode_seg.pack(fill="x", padx=14, pady=(0, 12))

        # Card 2: Dạy AI nhanh (Active Learning)
        c2 = self._make_card(page, "Dạy thêm mẫu cho Bộ nhớ AI", 0, 1)
        self.manual_entry = ctk.CTkEntry(c2, placeholder_text="Nhập tên sách / từ khóa cần dạy...",
                                         height=36, corner_radius=10, fg_color=C_SURFACE, border_color=C_BORDER)
        self.manual_entry.pack(fill="x", padx=14, pady=6)

        m_row = ctk.CTkFrame(c2, fg_color="transparent")
        m_row.pack(fill="x", padx=14, pady=(4, 12))
        self.manual_bin_menu = ctk.CTkOptionMenu(m_row, values=["1R · Ngăn 1", "2R · Ngăn 2", "PASS · Đi thẳng"], width=148,
                                                 height=34, corner_radius=9, fg_color=C_SURFACE)
        self.manual_bin_menu.set("1R · Ngăn 1")
        self.manual_bin_menu.pack(side="left", padx=(0, 8))
        self._update_bin_button_labels()
        ctk.CTkButton(m_row, text="+ Lưu mẫu & Huấn luyện", height=34, corner_radius=10,
                      fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK,
                      command=self._add_manual_sample).pack(side="left", fill="x", expand=True)

        seed_row = ctk.CTkFrame(c2, fg_color="transparent")
        seed_row.pack(fill="x", padx=14, pady=(0, 10))
        seed_row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(
            seed_row, text="Nạp bìa từ Tệp ảnh", height=32, width=0, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._seed_cover_from_file,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(
            seed_row, text="Chụp bìa từ Camera", height=32, width=0, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._seed_cover_from_camera,
        ).grid(row=0, column=1, sticky="ew", padx=(4, 0))

        # Cô lập dữ liệu & kiểm soát chi phí API nền
        ctk.CTkFrame(c2, height=1, fg_color=C_BORDER).pack(fill="x", padx=14, pady=(2, 8))
        ctk.CTkLabel(c2, text="Đồng bộ & Chi phí API nền",
                     font=ctk.CTkFont("Segoe UI", 12, "bold"), text_color=C_TEXT).pack(anchor="w", padx=14, pady=(0, 4))

        def _toggle_cls_sync():
            self.classification_sync_enabled = bool(self.cls_sync_switch.get())
            self._save_config()

        self.cls_sync_switch = ctk.CTkSwitch(
            c2, text="Lưu & đồng bộ Mode Phân loại lên Web/SQLite/Thống kê",
            progress_color=C_EMERALD, command=_toggle_cls_sync,
        )
        if self.classification_sync_enabled:
            self.cls_sync_switch.select()
        self.cls_sync_switch.pack(anchor="w", padx=14, pady=(2, 4))

        def _toggle_slims_bg():
            self.slims_bg_auto_enrich = bool(self.slims_bg_switch.get())
            self._save_config()

        self.slims_bg_switch = ctk.CTkSwitch(
            c2, text="Tự làm giàu SLiMS chạy nền sau khi quét (tốn API)",
            progress_color=C_AMBER, command=_toggle_slims_bg,
        )
        if self.slims_bg_auto_enrich:
            self.slims_bg_switch.select()
        self.slims_bg_switch.pack(anchor="w", padx=14, pady=(2, 6))

        # Google Drive Cache Uploader (Training Data thật sau 10s rảnh)
        ctk.CTkFrame(c2, height=1, fg_color=C_BORDER).pack(fill="x", padx=14, pady=(2, 8))
        ctk.CTkLabel(c2, text="Lưu Training Data lên Google Drive (Cache máy)",
                     font=ctk.CTkFont("Segoe UI", 12, "bold"), text_color=C_TEXT).pack(anchor="w", padx=14, pady=(0, 4))
        self.drive_sync_switch = ctk.CTkSwitch(
            c2, text="Tự đẩy ảnh lên Drive khi rảnh & xóa cache máy",
            progress_color=C_EMERALD, command=self.save_drive_settings
        )
        if self.drive_sync_enabled:
            self.drive_sync_switch.select()
        self.drive_sync_switch.pack(anchor="w", padx=14, pady=(2, 6))

        r_durl = ctk.CTkFrame(c2, fg_color="transparent")
        r_durl.pack(fill="x", padx=14, pady=3)
        ctk.CTkLabel(r_durl, text="Webhook", width=64, anchor="w", text_color=C_MUTED).pack(side="left")
        self.drive_url_entry = ctk.CTkEntry(
            r_durl, placeholder_text="URL Web App Apps Script (https://script.google.com/.../exec)",
            height=30, corner_radius=9, fg_color=C_SURFACE, border_color=C_BORDER
        )
        if self.drive_webhook_url:
            self.drive_url_entry.insert(0, self.drive_webhook_url)
        self.drive_url_entry.pack(side="left", fill="x", expand=True)

        r_dopt = ctk.CTkFrame(c2, fg_color="transparent")
        r_dopt.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_dopt, text="Chờ (s)", width=46, anchor="w", text_color=C_MUTED).pack(side="left")
        self.drive_delay_entry = ctk.CTkEntry(
            r_dopt, width=42, height=30, corner_radius=9, fg_color=C_SURFACE, border_color=C_BORDER
        )
        self.drive_delay_entry.insert(0, str(int(self.drive_idle_delay_sec)))
        self.drive_delay_entry.pack(side="left", padx=(0, 4))
        ctk.CTkButton(r_dopt, text="Script", width=54, height=30, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, command=self._open_drive_script).pack(side="right")
        ctk.CTkButton(r_dopt, text="Test", width=48, height=30, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, command=self.test_drive_connection).pack(side="right", padx=(0, 4))
        ctk.CTkButton(r_dopt, text="Lưu", width=42, height=30, corner_radius=9,
                      fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK, command=self.save_drive_settings).pack(side="right", padx=(0, 4))
        self.btn_show_dtoken = ctk.CTkButton(r_dopt, text="Hiện", width=44, height=30, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, command=self._toggle_drive_token_visibility)
        self.btn_show_dtoken.pack(side="right", padx=(0, 4))
        self.drive_token_entry = ctk.CTkEntry(
            r_dopt, placeholder_text="Token bí mật", width=70, height=30, corner_radius=9,
            fg_color=C_SURFACE, border_color=C_BORDER, show="•"
        )
        if self.drive_webhook_token:
            self.drive_token_entry.insert(0, self.drive_webhook_token)
        self.drive_token_entry.pack(side="left", fill="x", expand=True, padx=(0, 4))

        drive_txt = (
            f"Drive Cache: Đã bật (chờ {int(self.drive_idle_delay_sec)}s rảnh rồi tải & xóa cache)"
            if (self.drive_sync_enabled and self.drive_webhook_url)
            else "Drive Cache: Chưa bật (bấm Script để lấy mã dán lên Google Apps Script)"
        )
        self.drive_detail_lbl = ctk.CTkLabel(
            c2, text=drive_txt, font=ctk.CTkFont("Segoe UI", 11),
            text_color=C_EMERALD if (self.drive_sync_enabled and self.drive_webhook_url) else C_MUTED,
            anchor="w", justify="left", wraplength=380
        )
        self.drive_detail_lbl.pack(fill="x", padx=14, pady=(2, 10))

        # Card 3: Tùy chỉnh Mode 3 (Span 2 cột)
        c3 = ctk.CTkFrame(page, fg_color=C_CARD, corner_radius=16,
                          border_width=1, border_color=C_BORDER)
        c3.grid(row=1, column=0, columnspan=2, sticky="ew", padx=6, pady=6)
        ctk.CTkLabel(c3, text="Quy tắc Tùy chỉnh (Mode 3)", font=ctk.CTkFont("Segoe UI", 13, "bold"),
                     text_color=C_TEXT).pack(anchor="w", padx=14, pady=(12, 8))

        self.m3_entries = {}
        for key, lbl in [
            ("bin1_name", "Tên Ngăn 1 (1R)"), ("bin1_desc", "Mô tả / Từ khóa Ngăn 1"),
            ("bin2_name", "Tên Ngăn 2 (2R)"), ("bin2_desc", "Mô tả / Từ khóa Ngăn 2"),
            ("bin3_name", "Tên Ngăn 3 (PASS)"), ("bin3_desc", "Mô tả / Từ khóa Ngăn 3"),
            ("extra_prompt", "Ghi chú thêm cho AI"),
        ]:
            row = ctk.CTkFrame(c3, fg_color="transparent")
            row.pack(fill="x", padx=14, pady=4)
            ctk.CTkLabel(row, text=lbl, width=180, anchor="w", text_color=C_MUTED).pack(side="left", anchor="n", pady=5)
            if key == "extra_prompt":
                col_ep = ctk.CTkFrame(row, fg_color="transparent")
                col_ep.pack(side="left", fill="x", expand=True)
                tb = ctk.CTkTextbox(
                    col_ep, height=68, corner_radius=9, fg_color=C_SURFACE,
                    border_width=1, border_color=C_BORDER, wrap="word",
                    font=ctk.CTkFont("Segoe UI", 12),
                )
                tb.pack(fill="x", expand=True)
                ent = _TextboxEntryAdapter(tb)
                ent.insert(0, self.custom_rules.get(key, ""))
                ctk.CTkLabel(
                    col_ep,
                    text="VD: bìa đỏ vào ngăn 1, lớp 1-9 hoặc truyện thì đi lùi, vật lạ dừng băng tải...",
                    font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED, anchor="w",
                ).pack(anchor="w", pady=(2, 0))
            else:
                ent = ctk.CTkEntry(row, height=32, corner_radius=9, fg_color=C_SURFACE, border_color=C_BORDER)
                ent.insert(0, self.custom_rules.get(key, ""))
                ent.pack(side="left", fill="x", expand=True)
            self.m3_entries[key] = ent

        m3_pre_row = ctk.CTkFrame(c3, fg_color="transparent")
        m3_pre_row.pack(fill="x", padx=14, pady=(6, 4))
        ctk.CTkLabel(m3_pre_row, text="Mẫu nhanh:", width=90, anchor="w", text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11)).pack(side="left")
        m3_presets_row1 = [
            ("SGK / Nâng cao / Truyện lùi", {
                "bin1_name": "Sách Ngoại Ngữ",
                "bin1_desc": "Sách tiếng Anh, tiếng Pháp, tiếng Trung, từ điển, IELTS, TOEIC",
                "bin2_name": "Nâng Cao & Luyện Thi",
                "bin2_desc": "Sách nâng cao, bồi dưỡng học sinh giỏi, bộ đề luyện thi THPT",
                "bin3_name": "SGK Chính Khóa",
                "bin3_desc": "Sách giáo khoa, sách bài tập lớp 10, 11, 12",
                "extra_prompt": "Truyện tranh, tiểu thuyết và sách lớp 1-9 cho băng tải đi lùi; vật lạ không phải sách thì dừng băng tải.",
            }),
            ("3 Bộ sách (KNTT/CTST/CD)", {
                "bin1_name": "Kết nối tri thức",
                "bin1_desc": "Sách giáo khoa, chuyên đề bộ Kết nối tri thức với cuộc sống",
                "bin2_name": "Chân trời sáng tạo",
                "bin2_desc": "Sách giáo khoa, chuyên đề bộ Chân trời sáng tạo",
                "bin3_name": "Cánh diều",
                "bin3_desc": "Sách giáo khoa, chuyên đề bộ Cánh diều",
                "extra_prompt": "Sách ngoài 3 bộ sách trên và sách lớp 1-9 cho đi lùi; vật lạ không phải sách thì dừng băng tải.",
            }),
            ("Khối Tự Nhiên / Xã Hội", {
                "bin1_name": "Khối Tự Nhiên",
                "bin1_desc": "Toán, Vật lí, Hóa học, Sinh học, Tin học, Công nghệ",
                "bin2_name": "Khối Xã Hội",
                "bin2_desc": "Ngữ văn, Lịch sử, Địa lí, GDKT & PL, Tiếng Anh",
                "bin3_name": "Khác & Truyện",
                "bin3_desc": "Truyện tranh, tiểu thuyết, sách kỹ năng sống, sách khác",
                "extra_prompt": "Vật lạ không phải sách thì cho băng tải đi lùi.",
            }),
        ]
        m3_presets_row2 = [
            ("3 Môn (Lí / Hóa / Toán)", {
                "bin1_name": "Vật Lí",
                "bin1_desc": "Toàn bộ sách môn Vật Lí (lớp 10, 11, 12, SBT, chuyên đề)",
                "bin2_name": "Hóa Học",
                "bin2_desc": "Toàn bộ sách môn Hóa Học (lớp 10, 11, 12, SBT, chuyên đề)",
                "bin3_name": "Toán",
                "bin3_desc": "Toàn bộ sách môn Toán (lớp 10, 11, 12, SBT, chuyên đề)",
                "extra_prompt": "Các môn học khác ngoài Vật Lí, Hóa Học, Toán và vật lạ thì cho đi lùi.",
            }),
            ("Màu bìa (Cloud)", {
                "bin1_name": "Bìa Đỏ / Cam",
                "bin1_desc": "Sách có bìa chủ đạo màu đỏ, cam hoặc hồng",
                "bin2_name": "Bìa Xanh",
                "bin2_desc": "Sách có bìa chủ đạo màu xanh dương hoặc xanh lá",
                "bin3_name": "Màu bìa khác",
                "bin3_desc": "Sách bìa vàng, trắng, tím, đen hoặc màu khác",
                "extra_prompt": "Phân loại theo màu sắc chủ đạo trên bìa sách; vật lạ không phải sách thì đi lùi.",
            }),
        ]
        for p_lbl, p_data in m3_presets_row1:
            ctk.CTkButton(
                m3_pre_row, text=p_lbl, height=28, corner_radius=8,
                fg_color=C_SURFACE, hover_color=C_HOVER, text_color="#D3DEF0",
                font=ctk.CTkFont("Segoe UI", 10, "bold"),
                command=lambda pd=p_data, pn=p_lbl: self._apply_mode3_preset(pd, pn),
            ).pack(side="left", padx=(0, 6))

        m3_pre_row2 = ctk.CTkFrame(c3, fg_color="transparent")
        m3_pre_row2.pack(fill="x", padx=14, pady=(2, 12))
        ctk.CTkLabel(m3_pre_row2, text="", width=90).pack(side="left")
        for p_lbl, p_data in m3_presets_row2:
            ctk.CTkButton(
                m3_pre_row2, text=p_lbl, height=28, corner_radius=8,
                fg_color=C_SURFACE, hover_color=C_HOVER, text_color="#D3DEF0",
                font=ctk.CTkFont("Segoe UI", 10, "bold"),
                command=lambda pd=p_data, pn=p_lbl: self._apply_mode3_preset(pd, pn),
            ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(m3_pre_row2, text="Lưu quy tắc Mode 3", height=34, corner_radius=10,
                      fg_color=C_EMERALD, hover_color=C_EMERALD_H, text_color=C_INK,
                      font=ctk.CTkFont("Segoe UI", 12, "bold"),
                      command=self._save_mode3_rules).pack(side="right")

        # Card 4: Cấu hình Môn học Mode 5 (Ẩn mặc định, chỉ hiện khi đang dùng legacy mode5)
        c4 = ctk.CTkFrame(page, fg_color=C_CARD, corner_radius=16,
                          border_width=1, border_color=C_BORDER)
        c4.grid(row=2, column=0, columnspan=2, sticky="ew", padx=6, pady=6)
        self._m5_ai_card = c4
        if getattr(self, "active_mode", "mode1") != "mode5":
            c4.grid_remove()
        ctk.CTkLabel(
            c4, text="Cấu hình 3 Môn học (Mode 5 — Gộp lớp 10–11–12 | Khác đi lùi)",
            font=ctk.CTkFont("Segoe UI", 13, "bold"), text_color=C_TEXT,
        ).pack(anchor="w", padx=14, pady=(12, 8))

        subj_choices = list(getattr(core, "SUBJECT_MODE_CHOICES", ["Vật Lí", "Hóa Học", "Toán"]))
        other_tok = getattr(core, "SUBJECT_MODE_PASS_OTHER", "Các môn khác")
        subj_choices_b3 = subj_choices + [other_tok]
        sr_now = getattr(self, "subject_rules", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học", "bin3_subject": "Toán"})
        r_m5 = ctk.CTkFrame(c4, fg_color="transparent")
        r_m5.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_m5, text="Môn Ngăn 1 (1R)", width=124, anchor="w", text_color=C_MUTED).pack(side="left")
        self.m5_ai_b1 = ctk.CTkOptionMenu(
            r_m5, values=subj_choices, width=150, height=32, corner_radius=9,
            fg_color=C_SURFACE, button_color="#1E3050", button_hover_color=C_HOVER,
            command=lambda v: self._on_m5_subject_changed("bin1_subject", v),
        )
        self.m5_ai_b1.set(sr_now.get("bin1_subject", "Vật Lí"))
        self.m5_ai_b1.pack(side="left", padx=(0, 14))

        ctk.CTkLabel(r_m5, text="Môn Ngăn 2 (2R)", width=124, anchor="w", text_color=C_MUTED).pack(side="left")
        self.m5_ai_b2 = ctk.CTkOptionMenu(
            r_m5, values=subj_choices, width=150, height=32, corner_radius=9,
            fg_color=C_SURFACE, button_color="#1E3050", button_hover_color=C_HOVER,
            command=lambda v: self._on_m5_subject_changed("bin2_subject", v),
        )
        self.m5_ai_b2.set(sr_now.get("bin2_subject", "Hóa Học"))
        self.m5_ai_b2.pack(side="left")

        r_m5_b3 = ctk.CTkFrame(c4, fg_color="transparent")
        r_m5_b3.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_m5_b3, text="Môn Ngăn 3 (PASS)", width=124, anchor="w", text_color=C_MUTED).pack(side="left")
        self.m5_ai_b3 = ctk.CTkOptionMenu(
            r_m5_b3, values=subj_choices_b3, width=165, height=32, corner_radius=9,
            fg_color=C_SURFACE, button_color="#1E3050", button_hover_color=C_HOVER,
            command=lambda v: self._on_m5_subject_changed("bin3_subject", v),
        )
        self.m5_ai_b3.set(sr_now.get("bin3_subject", "Toán"))
        self.m5_ai_b3.pack(side="left")

        r_m5_btn = ctk.CTkFrame(c4, fg_color="transparent")
        r_m5_btn.pack(fill="x", padx=14, pady=(6, 12))
        ctk.CTkLabel(
            r_m5_btn, text="Môn ngoài 3 ngăn & vật không phải sách: băng tải tự động đi lùi",
            font=ctk.CTkFont("Segoe UI", 11), text_color=C_MUTED,
        ).pack(side="left")
        ctk.CTkButton(
            r_m5_btn, text="Lưu cấu hình Mode 5", height=34, corner_radius=10,
            fg_color=C_EMERALD, hover_color=C_EMERALD_H, text_color=C_INK,
            font=ctk.CTkFont("Segoe UI", 12, "bold"),
            command=self._save_mode5_rules,
        ).pack(side="right")
        self._refresh_mode5_ui()

        # Card 5: Chia sách theo Từng Lớp (Mode 6 - Span 2 cột)
        c5 = ctk.CTkFrame(page, fg_color=C_CARD, corner_radius=16,
                          border_width=1, border_color=C_BORDER)
        c5.grid(row=3, column=0, columnspan=2, sticky="ew", padx=6, pady=6)
        c5_hdr = ctk.CTkFrame(c5, fg_color="transparent")
        c5_hdr.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(
            c5_hdr, text="Cấu hình Chia sách theo Từng Lớp (Mode 6 — 10/1, 10/2, 10/3...)",
            font=ctk.CTkFont("Segoe UI", 13, "bold"), text_color=C_TEXT,
        ).pack(side="left")
        ctk.CTkLabel(
            c5_hdr, text="Mẫu khởi tạo có thể sửa / thêm lớp / đặt lại bất kỳ lúc nào",
            font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED,
        ).pack(side="right")

        with getattr(self, "_quota_lock", nullcontext()):
            cr6 = getattr(self, "class_rules", getattr(core, "DEFAULT_CLASS_QUOTA_RULES", {}))
            cr6 = core.normalize_class_quota_rules(cr6) if hasattr(core, "normalize_class_quota_rules") else copy.deepcopy(cr6)
        ac6 = cr6.get("active_class") or "10/1"
        cls_names = list((cr6.get("classes") or {"10/1": {}}).keys())
        ac_cfg = (cr6.get("classes") or {}).get(ac6, {})

        r_m6_top = ctk.CTkFrame(c5, fg_color="transparent")
        r_m6_top.pack(fill="x", padx=14, pady=(4, 6))
        ctk.CTkLabel(r_m6_top, text="Lớp đang chia", width=96, anchor="w", text_color=C_MUTED).pack(side="left")
        self.m6_ai_cls = ctk.CTkOptionMenu(
            r_m6_top, values=cls_names or ["10/1"], width=106, height=30, corner_radius=8,
            fg_color=C_SURFACE, button_color="#1E3050", button_hover_color=C_HOVER,
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._on_m6_class_changed,
        )
        self.m6_ai_cls.set(ac6)
        self.m6_ai_cls.pack(side="left", padx=(0, 8))

        self.m6_new_cls_entry = ctk.CTkEntry(
            r_m6_top, placeholder_text="VD: 10/4, 11/1...", width=136, height=30, corner_radius=8,
            fg_color=C_SURFACE, border_color=C_BORDER,
        )
        self.m6_new_cls_entry.pack(side="left", padx=(0, 4))
        ctk.CTkButton(
            r_m6_top, text="+ Thêm lớp", width=86, height=30, corner_radius=8,
            fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._add_m6_class,
        ).pack(side="left", padx=(0, 4))
        ctk.CTkButton(
            r_m6_top, text="Xóa lớp", width=68, height=30, corner_radius=8,
            fg_color=C_SURFACE, hover_color=C_ROSE_H, font=ctk.CTkFont("Segoe UI", 11),
            command=self._delete_m6_class,
        ).pack(side="left", padx=(0, 10))

        self.m6_strict_grade_sw = ctk.CTkSwitch(
            r_m6_top, text="Đúng khối lớp", progress_color=C_INDIGO,
            command=self._save_mode6_rules,
        )
        if cr6.get("strict_grade", True):
            self.m6_strict_grade_sw.select()
        self.m6_strict_grade_sw.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            r_m6_top, text="Xuất CSV", width=76, height=30, corner_radius=8,
            fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11),
            command=self._export_m6_csv,
        ).pack(side="right", padx=(4, 0))
        ctk.CTkButton(
            r_m6_top, text="Nhập CSV", width=76, height=30, corner_radius=8,
            fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11),
            command=self._import_m6_csv,
        ).pack(side="right", padx=(4, 0))
        ctk.CTkButton(
            r_m6_top, text="Đặt lại 0", width=76, height=30, corner_radius=8,
            fg_color=C_SURFACE, hover_color=C_AMBER_H, font=ctk.CTkFont("Segoe UI", 11),
            command=self._reset_m6_active_done,
        ).pack(side="right")

        r_m6_bins = ctk.CTkFrame(c5, fg_color="transparent")
        r_m6_bins.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_m6_bins, text="1R:", width=34, anchor="w", text_color=C_SKY, font=ctk.CTkFont("Segoe UI", 11, "bold")).pack(side="left")
        self.m6_ai_b1 = ctk.CTkOptionMenu(
            r_m6_bins, values=subj_choices, width=116, height=30, corner_radius=8,
            fg_color=C_SURFACE, button_color="#1E3050", button_hover_color=C_HOVER,
        )
        self.m6_ai_b1.set(ac_cfg.get("bin1_subject", "Vật Lí"))
        self.m6_ai_b1.pack(side="left", padx=(0, 4))
        self.m6_ai_t1 = ctk.CTkEntry(r_m6_bins, width=48, height=30, corner_radius=8, fg_color=C_SURFACE, border_color=C_BORDER)
        self.m6_ai_t1.insert(0, str(ac_cfg.get("bin1_target", 3)))
        self.m6_ai_t1.pack(side="left", padx=(0, 12))

        ctk.CTkLabel(r_m6_bins, text="2R:", width=34, anchor="w", text_color=C_AMBER, font=ctk.CTkFont("Segoe UI", 11, "bold")).pack(side="left")
        self.m6_ai_b2 = ctk.CTkOptionMenu(
            r_m6_bins, values=subj_choices, width=116, height=30, corner_radius=8,
            fg_color=C_SURFACE, button_color="#1E3050", button_hover_color=C_HOVER,
        )
        self.m6_ai_b2.set(ac_cfg.get("bin2_subject", "Hóa Học"))
        self.m6_ai_b2.pack(side="left", padx=(0, 4))
        self.m6_ai_t2 = ctk.CTkEntry(r_m6_bins, width=48, height=30, corner_radius=8, fg_color=C_SURFACE, border_color=C_BORDER)
        self.m6_ai_t2.insert(0, str(ac_cfg.get("bin2_target", 4)))
        self.m6_ai_t2.pack(side="left", padx=(0, 12))

        ctk.CTkLabel(r_m6_bins, text="PASS:", width=44, anchor="w", text_color=C_EMERALD, font=ctk.CTkFont("Segoe UI", 11, "bold")).pack(side="left")
        self.m6_ai_b3 = ctk.CTkOptionMenu(
            r_m6_bins, values=subj_choices, width=116, height=30, corner_radius=8,
            fg_color=C_SURFACE, button_color="#1E3050", button_hover_color=C_HOVER,
        )
        self.m6_ai_b3.set(ac_cfg.get("bin3_subject", "Toán"))
        self.m6_ai_b3.pack(side="left", padx=(0, 4))
        self.m6_ai_t3 = ctk.CTkEntry(r_m6_bins, width=48, height=30, corner_radius=8, fg_color=C_SURFACE, border_color=C_BORDER)
        self.m6_ai_t3.insert(0, str(ac_cfg.get("bin3_target", 6)))
        self.m6_ai_t3.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            r_m6_bins, text="Lưu & Đồng bộ Lớp", height=30, corner_radius=9,
            fg_color=C_EMERALD, hover_color=C_EMERALD_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._save_mode6_rules,
        ).pack(side="right")

        self.m6_ai_progress_lbl = ctk.CTkLabel(
            c5, text="", font=ctk.CTkFont("Segoe UI", 11), text_color="#D3DEF0", anchor="w",
        )
        self.m6_ai_progress_lbl.pack(fill="x", padx=14, pady=(2, 4))

        m6_style = ttk.Style()
        m6_style.theme_use("clam")
        m6_style.configure("Modern.Treeview", background="#0E182A", fieldbackground="#0E182A",
                           foreground=C_TEXT, rowheight=26, borderwidth=0, font=("Segoe UI", 10))
        m6_style.configure("Modern.Treeview.Heading", background=C_SURFACE, foreground="#A5B4FC",
                           relief="flat", font=("Segoe UI", 10, "bold"))
        m6_style.map("Modern.Treeview", background=[("selected", C_INDIGO_DK)], foreground=[("selected", C_TEXT)])

        m6_tbl_wrap = ctk.CTkFrame(c5, fg_color="#0E182A", corner_radius=10)
        m6_tbl_wrap.pack(fill="x", padx=14, pady=(0, 12))
        self.m6_tree = ttk.Treeview(
            m6_tbl_wrap, columns=("cls", "grade", "b1", "b2", "b3", "total"),
            show="headings", height=4, style="Modern.Treeview",
        )
        for col, txt, w in [
            ("cls", "Lớp", 78), ("grade", "Khối", 60),
            ("b1", "Ngăn 1 (1R)", 175), ("b2", "Ngăn 2 (2R)", 175),
            ("b3", "Ngăn 3 (PASS)", 175), ("total", "Tiến độ", 90),
        ]:
            self.m6_tree.heading(col, text=txt)
            self.m6_tree.column(col, width=w, anchor="w" if col == "cls" else "center")
        self.m6_tree.bind("<Double-1>", self._on_m6_tree_select)
        self.m6_tree.pack(fill="x", expand=True, padx=6, pady=6)
        self._refresh_mode6_ui()

    # ---------------- TRANG 4: KIỂM KÊ ----------------
    def _build_page_inventory(self):
        page = ctk.CTkFrame(self.pages_container, fg_color=C_CARD, corner_radius=16,
                            border_width=1, border_color=C_BORDER)
        page.grid(row=0, column=0, sticky="nsew")
        page.grid_rowconfigure(1, weight=1)
        page.grid_columnconfigure(0, weight=1)
        self.pages["inventory"] = page

        hdr = ctk.CTkFrame(page, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", padx=16, pady=12)
        hdr.grid_columnconfigure(0, weight=1)

        hdr_row = ctk.CTkFrame(hdr, fg_color="transparent")
        hdr_row.grid(row=0, column=0, sticky="ew")
        self.inv_total_lbl = ctk.CTkLabel(hdr_row, text="Tổng số sách đã kiểm kê: 0 cuốn",
                                          font=ctk.CTkFont("Segoe UI", 14, "bold"), text_color=C_TEXT)
        self.inv_total_lbl.pack(side="left")
        self._pending_inv_label = ctk.CTkLabel(hdr_row, text="Chờ ESP32: 0", text_color=C_AMBER)
        self._pending_inv_label.pack(side="left", padx=12)
        self._inv_review_button = ctk.CTkButton(hdr_row, text="Cần kiểm tra · 0", state="disabled",
                                                width=132, height=32, fg_color=C_SURFACE,
                                                text_color=C_AMBER, command=self._show_inventory_exceptions)
        self._inv_review_button.pack(side="left")
        ctk.CTkButton(hdr_row, text="Xuất CSV", width=96, height=32, corner_radius=9,
                      fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK,
                      command=self._export_inventory).pack(side="right", padx=(6, 0))
        ctk.CTkButton(hdr_row, text="Xóa bảng", width=88, height=32, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_ROSE_H,
                      command=self._clear_inventory).pack(side="right")

        ctk.CTkLabel(hdr, text="Kiểm kê tủ sách theo môn học & khối lớp. Bấm 'Cần kiểm tra' để xem các lượt chưa được ESP32 xác nhận.",
                     font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED, anchor="w",
                     justify="left", wraplength=820).grid(row=1, column=0, sticky="ew", pady=(8, 0))

        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Modern.Treeview", background=C_BG, fieldbackground=C_BG,
                        foreground=C_TEXT, rowheight=30, borderwidth=0, font=("Segoe UI", 10))
        style.configure("Modern.Treeview.Heading", background=C_SURFACE, foreground=C_INDIGO,
                        relief="flat", font=("Segoe UI", 10, "bold"))
        style.map("Modern.Treeview", background=[("selected", C_INDIGO_DK)], foreground=[("selected", C_TEXT)])

        tree_wrap = ctk.CTkFrame(page, fg_color=C_BG, corner_radius=12)
        tree_wrap.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
        self.inv_tree_wrap = tree_wrap
        inv_scroll = ttk.Scrollbar(tree_wrap, orient="vertical")
        self.inv_tree = ttk.Treeview(tree_wrap, columns=("subject", "g10", "g11", "g12", "g_other", "total"),
                                     show="headings", style="Modern.Treeview", yscrollcommand=inv_scroll.set)
        inv_scroll.configure(command=self.inv_tree.yview)
        for col, text, w in [("subject", "Môn học", 240), ("g10", "Lớp 10", 95),
                             ("g11", "Lớp 11", 95), ("g12", "Lớp 12", 95),
                             ("g_other", "Khác", 90), ("total", "Tổng", 95)]:
            self.inv_tree.heading(col, text=text)
            self.inv_tree.column(col, width=w, anchor="w" if col == "subject" else "center")
        inv_scroll.pack(side="right", fill="y", padx=(0, 4), pady=6)
        self.inv_tree.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=6)

        self.inv_refined_cards = ctk.CTkScrollableFrame(page, fg_color=C_BG, corner_radius=12)
        self.inv_refined_cards.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))

    # ---------------- TRANG 5: SỐ HÓA & SLIMS ----------------
    def _build_page_slims(self):
        page = ctk.CTkFrame(self.pages_container, fg_color="transparent")
        page.grid_rowconfigure(1, weight=1)
        page.grid_columnconfigure(0, weight=3, uniform="catalog")
        page.grid_columnconfigure(1, weight=2, uniform="catalog")
        self.pages["slims"] = page
        self._last_slims_info = None
        self._slims_inflight = 0
        self._slims_batch_saved = 0
        self._slims_batch_lock = threading.Lock()
        self._slims_write_lock = threading.Lock()
        self._slims_jobs = ThreadPoolExecutor(max_workers=3, thread_name_prefix="catalog")
        self._slims_errors = 0
        self._slims_version = 0
        self._slims_busy = False

        bar = ctk.CTkFrame(page, fg_color=C_CARD, corner_radius=12, border_width=1, border_color=C_BORDER)
        bar.grid(row=0, column=0, columnspan=2, sticky="ew", padx=12, pady=(8, 8))
        b_row = ctk.CTkFrame(bar, fg_color="transparent")
        b_row.pack(fill="x", padx=12, pady=10)

        self._slims_camera_btn = ctk.CTkButton(b_row, width=108, text="Quét camera", height=34, corner_radius=9,
                      fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 12, "bold"),
                      command=self._slims_scan_camera)
        self._slims_camera_btn.pack(side="left", padx=(0, 6))
        ctk.CTkButton(b_row, width=108, text="Chọn ảnh sách...", height=34, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 12),
                      command=self._slims_scan_file).pack(side="left", padx=(0, 6))
        self._slims_add_btn = ctk.CTkButton(b_row, width=108, text="+ Bổ sung (Cam)", height=34, corner_radius=9,
                      fg_color="#1E3A5F", hover_color="#254E7E", font=ctk.CTkFont("Segoe UI", 11, "bold"),
                      command=self._slims_merge_camera)
        self._slims_add_btn.pack(side="left", padx=(0, 4))
        ctk.CTkButton(b_row, width=108, text="+ Bổ sung (Ảnh)", height=34, corner_radius=9,
                      fg_color="#1E3A5F", hover_color="#254E7E", font=ctk.CTkFont("Segoe UI", 11, "bold"),
                      command=self._slims_merge_file).pack(side="left", padx=(0, 6))
        self._slims_save_btn = ctk.CTkButton(b_row, width=108, text="Lưu vào Kho", height=34, corner_radius=9,
                      fg_color=C_EMERALD, hover_color=C_EMERALD_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 12, "bold"),
                      command=self._slims_save_last)
        self._slims_save_btn.pack(side="left", padx=(0, 6))
        ctk.CTkButton(b_row, width=108, text="Nạp chứng từ", height=34, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11),
                      command=self._slims_upload_voucher).pack(side="left", padx=(0, 12))

        exports = ctk.CTkFrame(bar, fg_color="transparent")
        exports.pack(fill="x", padx=12, pady=(0, 6))
        ctk.CTkButton(exports, width=150, text="In Nhãn gáy PDF", height=32, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11),
                      command=self._slims_export_labels_pdf).pack(side="left", padx=(6, 0))
        ctk.CTkButton(exports, width=150, text="Xuất MARC21 (.mrk)", height=32, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11),
                      command=self._slims_export_marc21).pack(side="left", padx=(6, 0))
        ctk.CTkButton(exports, width=150, text="Xuất SLiMS + 19 dãy (.xlsx)", height=32, corner_radius=9,
                      fg_color="#1E3A8A", hover_color="#2563EB", font=ctk.CTkFont("Segoe UI", 11, "bold"),
                      command=self._slims_export_xlsx).pack(side="left")
        ctk.CTkButton(exports, width=150, text="Mẫu 31 cột (.xlsx)", height=32, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11),
                      command=self._slims_export_maubmmoi_xlsx).pack(side="left", padx=(0, 6))

        b_row2 = ctk.CTkFrame(bar, fg_color="transparent")
        b_row2.pack(fill="x", padx=12, pady=(0, 8))
        self.slims_batch_auto_switch = ctk.CTkSwitch(
            b_row2,
            text="Tự lưu khi quét liên tiếp (Space)",
            progress_color=C_EMERALD,
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
        )
        self.slims_batch_auto_switch.pack(side="left")
        self._slims_save_status = ctk.CTkLabel(b_row2, text="Chưa có phiếu", text_color=C_MUTED,
                                               font=ctk.CTkFont("Segoe UI", 11, "bold"))
        self._slims_save_status.pack(side="left", padx=14)
        self.slims_queue_lbl = ctk.CTkLabel(
            b_row2,
            text="Hàng đợi: 0 đang xử lý  •  Đã tự lưu: 0 cuốn",
            font=ctk.CTkFont("Segoe UI", 11),
            text_color=C_MUTED,
        )
        self.slims_queue_lbl.pack(side="right")

        ctk.CTkLabel(bar, text="Quy trình: quét hoặc chọn ảnh bìa → kiểm tra & sửa nhanh → Lưu vào Kho → xuất SLiMS / MARC21 / nhãn gáy.",
                     font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED, anchor="w",
                     wraplength=1000, justify="left").pack(fill="x", padx=12, pady=(0, 8))

        # Cột trái: Camera + Sửa nhanh (hàng trên) & Phiếu biên mục SLiMS 37 trường (hàng dưới)
        left = ctk.CTkFrame(page, fg_color=C_CARD, corner_radius=12, border_width=1, border_color=C_BORDER)
        left.grid(row=1, column=0, sticky="nsew", padx=(12, 6), pady=(0, 12))
        left.grid_rowconfigure(3, weight=1)
        left.grid_columnconfigure(0, weight=1)

        top_split = ctk.CTkFrame(left, fg_color="transparent")
        top_split.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))
        top_split.grid_columnconfigure(0, weight=0)
        top_split.grid_columnconfigure(1, weight=1)

        slims_cam_card = ctk.CTkFrame(top_split, fg_color=C_BG, corner_radius=10, border_width=1, border_color=C_BORDER)
        slims_cam_card.grid(row=0, column=0, sticky="ns", padx=(0, 8))
        sc_hdr = ctk.CTkFrame(slims_cam_card, fg_color="transparent")
        sc_hdr.pack(fill="x", padx=8, pady=(5, 2))
        ctk.CTkLabel(sc_hdr, text="Camera", font=ctk.CTkFont("Segoe UI", 11, "bold"),
                     text_color=C_TEXT).pack(side="left")
        self._slims_cam_visible = True
        self._slims_cam_toggle_btn = ctk.CTkButton(
            sc_hdr, text="Thu gọn", width=64, height=20, corner_radius=6,
            font=ctk.CTkFont("Segoe UI", 10), fg_color=C_SURFACE, hover_color=C_HOVER,
            command=self._toggle_slims_camera_preview,
        )
        self._slims_cam_toggle_btn.pack(side="right", padx=(6, 0))
        self.slims_cam_meta_lbl = ctk.CTkLabel(sc_hdr, text="0 FPS", font=ctk.CTkFont("Consolas", 10),
                                               text_color=C_MUTED)
        self.slims_cam_meta_lbl.pack(side="right", padx=4)
        self._slims_preview_size = (200, 112)
        self._slims_blank_img = ctk.CTkImage(Image.new("RGB", (PREVIEW_W, PREVIEW_H), "#0A1120"), size=self._slims_preview_size)
        self.slims_cam_label = ctk.CTkLabel(slims_cam_card, text="Chờ hình mới", image=self._slims_blank_img, compound="center", corner_radius=8)
        self.slims_cam_label.pack(padx=6, pady=(0, 6))

        # Khung sửa nhanh đặt ngang cạnh Camera để chừa toàn bộ nửa dưới cho Phiếu SLiMS & Log
        edit_card = ctk.CTkFrame(top_split, fg_color=C_SURFACE, corner_radius=8, border_width=1, border_color=C_BORDER)
        edit_card.grid(row=0, column=1, sticky="nsew")
        edit_card.grid_columnconfigure((1, 3), weight=1)
        self.slims_edit_vars = {}
        _quick_fields = [
            (0, 0, "title", "Nhan đề"),
            (0, 2, "isbn", "ISBN"),
            (1, 0, "author", "Tác giả chính"),
            (1, 2, "co_authors", "Đồng tác giả"),
            (2, 0, "publisher", "Nhà XB"),
            (2, 2, "publish_year", "Năm XB"),
            (3, 0, "price_vnd", "Giá bìa (đ)"),
        ]
        for r_i, c_i, fk, flbl in _quick_fields:
            ctk.CTkLabel(edit_card, text=flbl, font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED).grid(
                row=r_i, column=c_i, sticky="w", padx=(8, 4), pady=4
            )
            ent_q = ctk.CTkEntry(edit_card, height=26, corner_radius=6, fg_color=C_SURFACE, border_color=C_BORDER,
                                 font=ctk.CTkFont("Segoe UI", 11))
            ent_q.grid(row=r_i, column=c_i + 1, sticky="ew", padx=(0, 8), pady=4)
            self.slims_edit_vars[fk] = ent_q
            ent_q.bind("<KeyRelease>", lambda _e: self._mark_slims_changed(), add="+")

        slims_hdr_row = ctk.CTkFrame(left, fg_color="transparent")
        slims_hdr_row.grid(row=1, column=0, sticky="ew", padx=14, pady=(4, 2))
        ctk.CTkLabel(slims_hdr_row, text="Phiếu SLiMS · 37 trường",
                     font=ctk.CTkFont("Segoe UI", 13, "bold"), text_color=C_TEXT).pack(side="left")
        ctk.CTkButton(
            slims_hdr_row, text="Mở toàn bộ phiếu", width=135, height=26, corner_radius=7,
            font=ctk.CTkFont("Segoe UI", 11, "bold"), fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK,
            command=self._open_slims_full_popup,
        ).pack(side="right")
        self.slims_badge_lbl = ctk.CTkLabel(
            left, text="Chưa quét · Chọn ảnh sách hoặc kết nối camera.",
            font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_SKY, anchor="w", justify="left", wraplength=540
        )
        self.slims_badge_lbl.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 4))

        self.slims_detail_box = ctk.CTkTextbox(left, height=260, font=ctk.CTkFont("Consolas", 11),
                                               fg_color=C_BG, text_color=C_TEXT, corner_radius=8)
        self.slims_detail_box.grid(row=3, column=0, sticky="nsew", padx=12, pady=(0, 12))
        self.slims_detail_box.configure(state="disabled")

        # Cột phải: Thống kê 19 Dãy theo Năm / Sổ ĐKTQ
        right = ctk.CTkFrame(page, fg_color=C_CARD, corner_radius=12, border_width=1, border_color=C_BORDER)
        right.grid(row=1, column=1, sticky="nsew", padx=(6, 12), pady=(0, 12))
        right.grid_rowconfigure(3, weight=1)
        right.grid_columnconfigure(0, weight=1)

        rhdr = ctk.CTkFrame(right, fg_color="transparent")
        rhdr.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))
        ctk.CTkLabel(rhdr, text="Phân bổ 19 dãy · BBK",
                     font=ctk.CTkFont("Segoe UI", 13, "bold"), text_color=C_TEXT).pack(side="left")
        ctk.CTkButton(rhdr, text="Làm mới", width=72, height=28, corner_radius=8,
                      fg_color=C_SURFACE, hover_color=C_HOVER,
                      command=self._refresh_slims_19_rows).pack(side="right", padx=(6, 0))
        self.slims_src_seg = ctk.CTkSegmentedButton(
            right, values=["Hóa đơn", "Kho đã quét"], height=32, dynamic_resizing=False,
            fg_color=C_SURFACE, selected_color=C_INDIGO_DK, selected_hover_color=C_INDIGO_DK_H,
            command=lambda _v: self._refresh_slims_19_rows()
        )
        self.slims_src_seg.set("Hóa đơn")
        self.slims_src_seg.grid(row=1, column=0, sticky="ew", padx=12, pady=(2, 4))

        self.slims_year_lbl = ctk.CTkLabel(right, text="Đang tải thống kê...",
                                           font=ctk.CTkFont("Segoe UI", 11), text_color=C_MUTED, anchor="w")
        self.slims_year_lbl.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 6))

        self.slims_19_box = ctk.CTkTextbox(right, font=ctk.CTkFont("Consolas", 11),
                                           fg_color=C_BG, text_color=C_TEXT, corner_radius=8)
        self.slims_19_box.grid(row=3, column=0, sticky="nsew", padx=12, pady=(0, 12))
        self.slims_19_box.configure(state="disabled")

        self.slims_19_cards = ctk.CTkScrollableFrame(right, fg_color=C_BG, corner_radius=10)
        self.slims_19_cards.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 12))

    def _slims_scan_camera(self):
        self._submit_slims_camera(False)

    def _slims_merge_camera(self):
        self._submit_slims_camera(isinstance(getattr(self, "_last_slims_info", None), dict))

    def _submit_slims_camera(self, merge):
        if getattr(self, "_slims_inflight", 0) >= 8:
            self._slims_state("Đang bận · chờ hàng đợi", C_AMBER)
            return
        frame, error = self._fresh_slims_frame()
        if frame is None:
            badge = getattr(self, "slims_badge_lbl", None)
            if badge is not None:
                badge.configure(text=error, text_color=C_AMBER)
            return
        self._run_slims_scan_async(frame, source_label="Bổ sung Camera" if merge else "Camera trực tiếp",
                                   merge_with_last=merge)

    def _slims_scan_file(self):
        paths = filedialog.askopenfilenames(
            title="Chọn 1 hoặc nhiều ảnh bìa sách / trang lưu chiểu CIP",
            filetypes=[("Ảnh sách", "*.jpg;*.jpeg;*.png;*.bmp;*.webp"), ("Tất cả", "*.*")],
        )
        if not paths:
            return
        multi = len(paths) > 1
        if multi and hasattr(self, "slims_batch_auto_switch"):
            try:
                self.slims_batch_auto_switch.select()
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:2886)", __name__, exc_info=True)
        auto = multi or bool(self.slims_batch_auto_switch.get())
        for path in paths:
            # Keep paths, not decoded images, in the executor queue.
            self._run_slims_scan_async(path, source_label=os.path.basename(path), auto_save=auto)

    def _slims_merge_file(self):
        if not isinstance(getattr(self, "_last_slims_info", None), dict):
            self._slims_scan_file()
            return
        p = filedialog.askopenfilename(
            title="Chọn ảnh bìa sau hoặc trang lưu chiểu CIP để bổ sung",
            filetypes=[("Ảnh sách", "*.jpg;*.jpeg;*.png;*.bmp;*.webp"), ("Tất cả", "*.*")],
        )
        if not p:
            return
        self._run_slims_scan_async(p, source_label=f"Bổ sung: {os.path.basename(p)}", merge_with_last=True)

    def _lock_slims_form(self, busy):
        self._slims_busy = busy
        state = "disabled" if busy else "normal"
        for entry in getattr(self, "slims_edit_vars", {}).values():
            entry.configure(state=state)
        if hasattr(self, "_slims_save_btn"):
            self._slims_save_btn.configure(state=state)

    def _slims_error(self, version, message):
        self._slims_errors = getattr(self, "_slims_errors", 0) + 1
        self.log_ai("[SLiMS] " + message)
        if self._slims_version == version:
            self._lock_slims_form(False)
            self._slims_state("Lỗi · xem nhật ký", C_ROSE)
            self.slims_badge_lbl.configure(text=self._station_excerpt(message, 135), text_color=C_ROSE)
        self._update_slims_queue_label()

    def _update_slims_queue_label(self):
        lbl = getattr(self, "slims_queue_lbl", None)
        if lbl is None:
            return
        with self._slims_batch_lock:
            inf = self._slims_inflight
            svd = self._slims_batch_saved
        errors = getattr(self, "_slims_errors", 0)
        col = C_ROSE if errors else C_AMBER if inf else C_EMERALD if svd else C_MUTED
        lbl.configure(text=f"Đang xử lý {inf}   •   Đã tự lưu {svd}   •   Lỗi {errors}", text_color=col)

    def _mark_slims_changed(self):
        if getattr(self, "_last_slims_info", None):
            self._slims_state("Chưa lưu thay đổi", C_AMBER)

    def _slims_state(self, message, color, uid=None):
        if uid and (getattr(self, "_last_slims_info", None) or {}).get("save_uid") != uid:
            return
        label = getattr(self, "_slims_save_status", None)
        if label is not None:
            label.configure(text=message, text_color=color)

    def _save_slims_info_to_db(self, info: dict) -> dict | None:
        if not isinstance(info, dict) or not info.get("title"):
            return None
        from booksort.library import digitization as ld
        import uuid
        self.lib_db = getattr(self, "lib_db", None) or ldb.get_db()
        key = str(info.get("save_uid") or "").strip() or ("slims_" + uuid.uuid4().hex)
        info["save_uid"] = key
        with getattr(self, "_slims_write_lock", self._slims_batch_lock), self.lib_db.transaction(immediate=True):
            existed = self.lib_db.get_book_by_save_op(key)
            if existed:
                alloc = None
            else:
                alloc = ld.InvoiceBatchManager(core.BASE_DIR).allocate_dkcb_range(1)
            saved = ld.save_slims_book_to_db(
                self.lib_db, info, dkcb_alloc=alloc, source="desktop_slims_batch", copy_count=1, save_uid=key,
            )
        if alloc and alloc.get("dkcb_first"):
            info["dkcb_scanned"] = alloc["dkcb_first"]
        info["_save_existing"] = bool(existed)
        return saved

    def _run_slims_scan_async(self, img_bgr, source_label: str = "", merge_with_last: bool = False, auto_save: bool | None = None):
        if getattr(self, "_closing", False):
            return
        if merge_with_last and getattr(self, "_slims_busy", False):
            self._slims_state("Chờ phiếu hiện tại", C_AMBER)
            return
        eff_auto_save = (
            bool(auto_save)
            if auto_save is not None
            else (not merge_with_last and bool(getattr(self, "slims_batch_auto_switch", None) and self.slims_batch_auto_switch.get()))
        )
        merge_snapshot = None
        merge_snapshot_uid = ""
        if merge_with_last and isinstance(getattr(self, "_last_slims_info", None), dict):
            merge_base = self._last_slims_info
            merge_snapshot = copy.deepcopy(merge_base)
            merge_snapshot_uid = str(merge_snapshot.get("save_uid") or "").strip()
        self._slims_version = getattr(self, "_slims_version", 0) + 1
        version = self._slims_version
        self._lock_slims_form(True)
        self._slims_state("Đang nhận dạng…", C_AMBER)
        with self._slims_batch_lock:
            self._slims_inflight += 1
            cur_inf = self._slims_inflight
        self._update_slims_queue_label()
        self.slims_badge_lbl.configure(
            text=f"Đang phân tích ({source_label}) [{cur_inf} cuốn trong hàng đợi]...",
            text_color=C_AMBER,
        )

        def _worker():
            t0 = time.perf_counter()
            try:
                from booksort.library import digitization as ld
                if isinstance(img_bgr, (str, os.PathLike)):
                    raw = np.fromfile(img_bgr, dtype=np.uint8)
                    image = cv2.imdecode(raw, cv2.IMREAD_COLOR) if raw.size else None
                    del raw
                    if image is None:
                        raise ValueError("Không đọc được tệp ảnh")
                else:
                    image = img_bgr
                bm = ld.InvoiceBatchManager(core.BASE_DIR)
                st = bm.get_state()
                cfg = gv.load_app_config()
                has_cloud_key = bool(str(cfg.get("openrouter_api_key") or "").strip() or str(cfg.get("gemini_api_key") or "").strip())
                gb_key = str(cfg.get("google_books_api_key") or "").strip()

                def _vision_cb(im):
                    if not has_cloud_key:
                        return None
                    return gv.extract_slims_metadata(im, cfg=cfg, timeout=15.0, grounded_web=False)

                def _local_ocr_cb(im):
                    if hasattr(core, "rapidocr_fallback_read"):
                        return core.rapidocr_fallback_read(im, mode_key="mode7")
                    return None

                def _lookup_cb(q_str, title="", publisher="", isbn="", img_bgr=None, author="", curriculum=""):
                    cache = blookup.get_default_cache()
                    q_clean = str(q_str or "").strip()
                    eff_title = str(title or "").strip()
                    if not eff_title and q_clean and not re.sub(r"[\s\-Xx]", "", q_clean).isdigit():
                        eff_title = q_clean
                    web_res = blookup.lookup_slims_web_match(
                        title=eff_title,
                        img_bgr=img_bgr,
                        publisher=str(publisher or "").strip(),
                        isbn=str(isbn or "").strip(),
                        google_books_api_key=gb_key,
                        timeout=1.8,
                        cache=cache,
                        author=str(author or "").strip(),
                        curriculum=str(curriculum or "").strip(),
                    )
                    if web_res and web_res.get("found"):
                        return web_res
                    off_res = blookup.lookup_offline_catalog(q_clean, cache=cache)
                    if off_res and off_res.get("found"):
                        out_fast = dict(off_res)
                        if out_fast.get("authors") and not out_fast.get("author"):
                            out_fast["author"] = ", ".join(str(a) for a in out_fast["authors"] if a)
                        return out_fast
                    return None

                def _web_enrich_cb(im, init_fields):
                    if not has_cloud_key:
                        return None
                    return gv.enrich_slims_with_web_search(im, initial_fields=init_fields, cfg=cfg, timeout=3.5)

                import uuid
                scan_uid = "slims_" + uuid.uuid4().hex

                def _on_partial_cb(p_info):
                    if merge_with_last:
                        return
                    title = self._station_excerpt(p_info.get("title") or source_label, 70)
                    def preview():
                        if self._slims_version == version and self._slims_busy:
                            self.slims_badge_lbl.configure(text=f"{title} · Đang bổ sung thông tin…", text_color=C_AMBER)
                    self.ui_q.put(("call", preview))

                info = ld.digitize_book_image(
                    img_bgr=image,
                    lookup_fn=_lookup_cb,
                    invoice_items=st.get("items"),
                    invoice_header=st.get("header"),
                    vision_fn=_vision_cb if has_cloud_key else None,
                    so_so_dktq=str(st.get("so_so_dktq") or ""),
                    dkcb_prefix=str(st.get("dkcb_prefix") or ""),
                    next_dkcb_seq=int(st.get("next_dkcb_seq") or 1),
                    copy_count=1,
                    web_enrich_fn=_web_enrich_cb if (has_cloud_key and not merge_with_last) else None,
                    use_cover_cache=(not merge_with_last),
                    on_partial=_on_partial_cb,
                    local_ocr_fn=_local_ocr_cb if (merge_with_last or not has_cloud_key) else None,
                    parallel_web_enrich=(has_cloud_key and not merge_with_last),
                )
                if merge_with_last and merge_snapshot is not None:
                    info = ld.merge_slims_scans(
                        merge_snapshot,
                        info,
                        so_so_dktq=str(st.get("so_so_dktq") or ""),
                        copy_count=1,
                    )
                    if merge_snapshot_uid:
                        info["save_uid"] = merge_snapshot_uid
                if not merge_with_last or not info.get("save_uid"):
                    info["save_uid"] = scan_uid
                saved_auto = None
                if eff_auto_save and not merge_with_last and info.get("title"):
                    def saving():
                        if self._slims_version == version:
                            self._slims_state("Đang lưu…", C_AMBER)
                    self.ui_q.put(("call", saving))
                    try:
                        saved_auto = self._save_slims_info_to_db(info)
                    except Exception as exc:
                        info["_save_error"] = str(exc)
                    if saved_auto is not None and not info.get("_save_existing"):
                        with self._slims_batch_lock:
                            self._slims_batch_saved += 1
                if eff_auto_save and not merge_with_last and not info.get("title"):
                    info["_save_error"] = "Thiếu nhan đề · kiểm tra ảnh"
                elap_s = round(time.perf_counter() - t0, 1)
                lbl_out = f"{source_label} · {elap_s}s" + (" · ĐÃ TỰ LƯU" if saved_auto else "")

                def _finish_ui():
                    if saved_auto is not None:
                        self._debounce_ui("slims_report", 250, self._refresh_slims_19_rows)
                    if self._slims_version != version:
                        if info.get("_save_error"):
                            self._slims_error(version, f"{source_label} · {info['_save_error']}")
                        elif saved_auto is None:
                            self.log_ai(f"[SLiMS] {source_label} · Phiếu trước chưa lưu, hiện đã chuyển lượt")
                        return
                    self._lock_slims_form(False)
                    if merge_with_last and merge_snapshot is not None:
                        cur_last = getattr(self, "_last_slims_info", None)
                        if merge_snapshot_uid:
                            stale = not isinstance(cur_last, dict) or str(cur_last.get("save_uid") or "").strip() != merge_snapshot_uid
                        else:
                            stale = cur_last is not merge_base
                        if stale:
                            self.slims_badge_lbl.configure(
                                text=f"Đã bỏ qua kết quả bổ sung ({source_label}) vì bạn đã chuyển sang sách khác. Hãy bổ sung lại nếu cần.",
                                text_color=C_AMBER,
                            )
                            self._update_slims_queue_label()
                            return
                    self._render_slims_result(info, lbl_out)
                    if info.get("_save_error"):
                        self._slims_error(version, f"{source_label} · Lỗi lưu: {info.pop('_save_error')}")
                        self._slims_state("Lưu lỗi · thử lại", C_ROSE)
                    elif saved_auto is not None:
                        self._slims_state("Đã cập nhật · không tạo trùng" if info.get("_save_existing") else "Đã tự lưu", C_EMERALD)
                    self._update_slims_queue_label()

                self.ui_q.put(("call", _finish_ui))
            except Exception as exc:
                msg = f"{source_label} · Lỗi phân tích: {exc}"
                self.ui_q.put(("call", lambda m=msg: self._slims_error(version, m)))
            finally:
                with self._slims_batch_lock:
                    self._slims_inflight = max(0, self._slims_inflight - 1)
                self.ui_q.put(("call", self._update_slims_queue_label))

        try:
            self._slims_jobs.submit(_worker)
        except RuntimeError as exc:
            with self._slims_batch_lock:
                self._slims_inflight -= 1
            self._slims_error(version, f"{source_label} · Không xếp được việc: {exc}")

    def _slims_upload_voucher(self):
        p = filedialog.askopenfilename(
            title="Chọn chứng từ nhập sách (PDF / Excel / Word)",
            filetypes=[("Chứng từ", "*.pdf;*.xlsx;*.xlsm;*.docx"), ("PDF", "*.pdf"), ("Excel", "*.xlsx;*.xlsm"), ("Word", "*.docx")],
        )
        if not p:
            return
        try:
            from booksort.library import digitization as ld
            with open(p, "rb") as f:
                data = f.read()
            st = ld.InvoiceBatchManager(core.BASE_DIR).load_voucher_file(os.path.basename(p), data)
            hdr = st.get("header") or {}
            items = st.get("items") or []
            self._refresh_slims_19_rows()
            messagebox.showinfo(
                "Nạp Chứng từ",
                f"Đã nạp '{os.path.basename(p)}' ({len(items)} đầu sách, ĐKTQ: {st.get('so_so_dktq') or '-'}, Chứng từ: {hdr.get('invoice_no') or '-'}).",
            )
        except Exception as e:
            messagebox.showerror("Lỗi nạp chứng từ", str(e))

    def _render_slims_result(self, info: dict, source_label: str = ""):
        self._last_slims_info = info
        self._slims_state("Chưa lưu thay đổi", C_AMBER)
        b13 = info.get("standard_bin_13") or {}
        r19 = info.get("standard_row_19") or {}
        sz_cls = info.get("book_size_class") or {}
        sz_txt = f"  |  {sz_cls.get('label')}" if sz_cls.get("label") else ""
        pr_src = f" ({info['price_source']})" if info.get("price_source") else ""
        badge = (
            f"[{source_label}] {info.get('title') or '(Chưa rõ tên)'}\n"
            f"{b13.get('label', '')}  |  {r19.get('label', '')}{sz_txt}\n"
            f"DDC: {info.get('ddc') or '-'}  •  BBK: {info.get('bbk_code') or '-'}  •  "
            f"LCC: {info.get('lcc_code') or '-'}  •  Giá: {info.get('price_vnd') or '-'}{pr_src}  •  Năm học: {info.get('school_year') or '-'}"
        )
        self.slims_badge_lbl.configure(text=badge, text_color=C_EMERALD)

        slims_rec = info.get("slims_record") or {}
        non_empty = [(k, v) for k, v in slims_rec.items() if v not in ("", None)]
        lines = []
        if info.get("edition_warning"):
            lines.append(f"[CẢNH BÁO ẤN BẢN] {info['edition_warning']}")
            lines.append("")
        if info.get("author_source") == "ai_cover_match":
            lines.append("[AI TRA CỨU TÁC GIẢ] Tác giả được AI nhận diện từ bìa sách (vui lòng kiểm tra lại).")
            lines.append("")
        wmi = info.get("web_match_info")
        if isinstance(wmi, dict) and wmi.get("source"):
            sim_pct = f" • giống bìa {int(round(wmi['cover_similarity'] * 100))}%" if wmi.get("cover_similarity", 0) > 0 else ""
            mt_txt = f" '{wmi['matched_title']}'" if wmi.get("matched_title") else ""
            lines.append(f"[ĐỐI CHIẾU WEB] Khớp{mt_txt} ({wmi['source']}{sim_pct})")
            lines.append("")
        lines.extend([
            "=== PHIẾU MÔ TẢ CHUẨN ANH-MỸ (ISBD / AACR2) ===",
            info.get("isbd_card") or "(Chưa đủ thông tin tạo phiếu ISBD)",
            "",
            f"=== BIÊN MỤC SLiMS ({len(non_empty)}/37 TRƯỜNG ĐÃ ĐIỀN) ===",
        ])
        for k, v in non_empty:
            lines.append(f"  {k:26}: {v}")
        if info.get("marc21_mrk"):
            lines.extend(["", "=== BIỂU GHI MARC21 (.mrk) ===", info["marc21_mrk"]])

        self.slims_detail_box.configure(state="normal")
        self.slims_detail_box.delete("1.0", "end")
        self.slims_detail_box.insert("1.0", "\n".join(lines))
        self.slims_detail_box.configure(state="disabled")

        edit_vars = getattr(self, "slims_edit_vars", None) or {}
        for fk, ent_q in edit_vars.items():
            ent_q.delete(0, "end")
            val_q = str(info.get(fk) or "").strip()
            if val_q:
                ent_q.insert(0, val_q)

    def _toggle_slims_camera_preview(self):
        vis = not getattr(self, "_slims_cam_visible", True)
        self._slims_cam_visible = vis
        if vis:
            self.slims_cam_label.pack(padx=8, pady=(0, 6))
            self._slims_cam_toggle_btn.configure(text="Thu gọn")
            self._last_preview_fid = -1
        else:
            self.slims_cam_label.pack_forget()
            self._slims_cam_toggle_btn.configure(text="Hiện")

    def _open_slims_full_popup(self):
        info = getattr(self, "_last_slims_info", None)
        if not isinstance(info, dict):
            messagebox.showinfo("Phiếu SLiMS", "Chưa có dữ liệu sách nào được quét. Hãy quét sách trước khi phóng to.")
            return
        win = ctk.CTkToplevel(self.root)
        win.title(f"Phiếu biên mục SLiMS 37 trường — {info.get('title') or 'Sách vừa quét'}")
        win.geometry("1040x760")
        win.configure(fg_color=C_BG)
        win.lift()
        win.focus_force()

        hdr = ctk.CTkFrame(win, fg_color=C_CARD, corner_radius=10, border_width=1, border_color=C_BORDER)
        hdr.pack(fill="x", padx=14, pady=(12, 8))
        ctk.CTkLabel(
            hdr,
            text=f"{info.get('title') or '(Chưa rõ tên)'}  •  DDC: {info.get('ddc') or '—'}  •  BBK: {info.get('bbk_code') or '—'}  •  LCC: {info.get('lcc_code') or '—'}  •  Giá: {info.get('price_vnd') or '—'} đ",
            font=ctk.CTkFont("Segoe UI", 14, "bold"),
            text_color=C_EMERALD,
            anchor="w",
        ).pack(fill="x", padx=14, pady=(10, 4))
        b13 = info.get("standard_bin_13") or {}
        r19 = info.get("standard_row_19") or {}
        ctk.CTkLabel(
            hdr,
            text=f"{b13.get('label', '')}  |  {r19.get('label', '')}  |  Tác giả: {info.get('author') or '—'}  |  NXB: {info.get('publisher') or '—'}",
            font=ctk.CTkFont("Segoe UI", 12),
            text_color=C_TEXT,
            anchor="w",
        ).pack(fill="x", padx=14, pady=(0, 10))

        body = ctk.CTkFrame(win, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        body.grid_columnconfigure((0, 1), weight=1)
        body.grid_rowconfigure(0, weight=1)

        rec = info.get("slims_record") if isinstance(info.get("slims_record"), dict) else {}
        non_empty = [(k, v) for k, v in rec.items() if str(v).strip()]
        half = (len(non_empty) + 1) // 2

        left_box = ctk.CTkTextbox(body, font=ctk.CTkFont("Consolas", 11.5), fg_color=C_CARD, text_color=C_TEXT, corner_radius=10, border_width=1, border_color=C_BORDER)
        left_box.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        l_lines = [f"=== BIÊN MỤC SLiMS ({len(non_empty)}/37 TRƯỜNG ĐÃ ĐIỀN) ===", ""]
        for k, v in non_empty[:half]:
            l_lines.append(f"  {k:24}: {v}")
        left_box.insert("1.0", "\n".join(l_lines))
        left_box.configure(state="disabled")

        right_box = ctk.CTkTextbox(body, font=ctk.CTkFont("Consolas", 11.5), fg_color=C_CARD, text_color=C_TEXT, corner_radius=10, border_width=1, border_color=C_BORDER)
        right_box.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        r_lines = ["=== TIẾP THEO & CHUẨN ISBD / MARC21 ===", ""]
        for k, v in non_empty[half:]:
            r_lines.append(f"  {k:24}: {v}")
        if info.get("isbd_card"):
            r_lines.extend(["", "=== PHIẾU ISBD / AACR2 ===", info["isbd_card"]])
        if info.get("marc21_mrk"):
            r_lines.extend(["", "=== MARC21 (.mrk) ===", info["marc21_mrk"]])
        right_box.insert("1.0", "\n".join(r_lines))
        right_box.configure(state="disabled")

    def _slims_save_last(self):
        if getattr(self, "_slims_busy", False):
            return
        info = getattr(self, "_last_slims_info", None)
        if not isinstance(info, dict):
            messagebox.showwarning("Lưu vào Kho", "Chưa có kết quả quét sách hợp lệ để lưu.")
            return
        edit_vars = getattr(self, "slims_edit_vars", None) or {}
        if edit_vars:
            for fk, ent_q in edit_vars.items():
                val_q = ent_q.get().strip()
                if fk == "price_vnd":
                    digits_p = re.sub(r"[^\d]", "", val_q)
                    info[fk] = int(digits_p) if digits_p else ""
                else:
                    info[fk] = val_q
        if not info.get("title"):
            messagebox.showwarning("Lưu vào Kho", "Chưa có Nhan đề (Tên sách) hợp lệ để lưu.")
            return
        self._slims_state("Đang lưu…", C_AMBER)
        if hasattr(self, "_slims_save_status"):
            self._slims_save_status.update_idletasks()
        try:
            self.lib_db = getattr(self, "lib_db", None) or ldb.get_db()
            from booksort.library import digitization as ld
            import uuid
            key = str(info.get("save_uid") or "").strip() or ("slims_" + uuid.uuid4().hex)
            info["save_uid"] = key
            with getattr(self, "_slims_write_lock", self._slims_batch_lock), self.lib_db.transaction(immediate=True):
                existed = self.lib_db.get_book_by_save_op(key)
                alloc = None if existed else ld.InvoiceBatchManager(core.BASE_DIR).allocate_dkcb_range(1)
                saved = ld.save_slims_book_to_db(
                    self.lib_db, info, dkcb_alloc=alloc, source="desktop_slims_scan", copy_count=1, save_uid=key,
                )
            if alloc and alloc.get("dkcb_first"):
                info["dkcb_scanned"] = alloc["dkcb_first"]
        except Exception as e:
            self._slims_state("Lưu lỗi · thử lại", C_ROSE)
            messagebox.showerror("Lỗi lưu Kho", str(e))
            return
        self._slims_state("Đã cập nhật · không tạo trùng" if existed else "Đã lưu", C_EMERALD)
        try:
            self._refresh_slims_19_rows()
            if existed:
                messagebox.showinfo("Đã cập nhật", f"Lượt quét này đã lưu trước đó — cập nhật '{info['title']}' (ID #{saved.get('id')}), không tạo bản mới.")
            else:
                messagebox.showinfo("Đã lưu", f"Đã lưu '{info['title']}' (ĐKCB {alloc['dkcb_first']}, ID #{saved.get('id')}).")
        except Exception as e:
            messagebox.showwarning("Đã lưu · lỗi hiển thị", str(e))

    def _slims_source(self):
        return self.slims_src_seg.get() if hasattr(self, "slims_src_seg") else "Hóa đơn"

    def _get_slims_rows_for_export(self, source=None):
        from booksort.library import digitization as ld
        from booksort.library import slims_exporter as sx
        st = ld.InvoiceBatchManager(core.BASE_DIR).get_state()
        hdr_eff = {**(st.get("header") or {}), "so_so_dktq": str(st.get("so_so_dktq") or "01/NH26-27")}
        use_db = (source or self._slims_source()) == "Kho đã quét"
        if use_db:
            self.lib_db = getattr(self, "lib_db", None) or ldb.get_db()
            return sx.build_slims_from_db(
                self.lib_db,
                invoice_items=st.get("items"),
                invoice_header=hdr_eff,
                start_dkcb=int(st.get("next_dkcb_seq") or 1),
            )
        return sx.build_slims_from_invoice(items=st.get("items"), header=hdr_eff)

    def _refresh_slims_19_rows(self):
        try:
            from booksort.library import standards as lstd
            biblio_rows, copies = self._get_slims_rows_for_export()
            rep = lstd.build_yearly_19_row_report(biblio_rows)
            yr_parts = [
                f"{y['import_year']} ({y['school_year']}): {y['titles_count']} đầu / {y['copies_count']} bản ({y['total_amount_vnd']:,} đ)"
                for y in rep.get("by_year", [])
            ]
            self.slims_year_lbl.configure(text=f"Xuất từ {self._slims_source()}  ·  {len(biblio_rows)} đầu  ·  {len(copies)} bản")
            lines = [f"{'Mã':4} {'BBK':5} {'Tên dãy phân loại':40} {'Đầu':>4} {'Bản':>6}"]
            lines = yr_parts + lines
            lines.append("-" * 64)
            for r in rep.get("by_19_rows", []):
                nm = r["name"][:38]
                lines.append(f"{r['row_id']:4} {r['bbk_code']:5} {nm:40} {r['titles_count']:>4} {r['copies_count']:>6}")
            tot = rep.get("totals", {})
            lines.append("-" * 64)
            lines.append(f"{'TỔNG':51} {tot.get('titles_count', 0):>4} {tot.get('copies_count', 0):>6}")
            self.slims_19_box.configure(state="normal")
            self.slims_19_box.delete("1.0", "end")
            self.slims_19_box.insert("1.0", "\n".join(lines))
            self.slims_19_box.configure(state="disabled")

            cards_box = getattr(self, "slims_19_cards", None)
            if cards_box is not None:
                for ch in cards_box.winfo_children():
                    ch.destroy()
                non_zero = [r for r in rep.get("by_19_rows", []) if int(r.get("copies_count") or 0) > 0]
                if not non_zero:
                    ctk.CTkLabel(
                        cards_box, text="Chưa có dữ liệu phân loại theo dãy.",
                        font=ctk.CTkFont("Segoe UI", 12), text_color=C_MUTED, anchor="w",
                    ).pack(fill="x", padx=12, pady=16)
                else:
                    for r in non_zero:
                        row_c = ctk.CTkFrame(cards_box, fg_color=C_SURFACE, corner_radius=10)
                        row_c.pack(fill="x", padx=6, pady=4)
                        ctk.CTkLabel(
                            row_c, text=str(r.get("bbk_code") or r.get("row_id") or "-"),
                            font=ctk.CTkFont("Segoe UI", 11, "bold"),
                            fg_color=C_SURFACE, text_color=C_INDIGO,
                            corner_radius=8, width=44, height=24,
                        ).pack(side="left", padx=(10, 8), pady=8)
                        ctk.CTkLabel(
                            row_c, text=str(r.get("name") or ""),
                            font=ctk.CTkFont("Segoe UI", 12, "bold"), text_color=C_TEXT, anchor="w",
                        ).pack(side="left", fill="x", expand=True, padx=(0, 8), pady=8)
                        ctk.CTkLabel(
                            row_c, text=f"{r.get('titles_count', 0)} đầu · {r.get('copies_count', 0)} bản",
                            font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_INDIGO,
                        ).pack(side="right", padx=(0, 12), pady=8)
        except Exception as exc:
            self.slims_year_lbl.configure(text=f"Lỗi tải thống kê: {exc}")

    def _write_slims_export_file(self, path: str, data: bytes, title: str, ok_msg: str, open_file: bool = False):
        try:
            with open(path, "wb") as f:
                f.write(data)
        except PermissionError:
            messagebox.showerror(
                title,
                f"Không thể ghi đè tệp vì tệp đang được mở ở ứng dụng khác:\n{path}\n\nVui lòng đóng Excel / trình xem PDF rồi thử lại.",
            )
            return
        except Exception as exc:
            messagebox.showerror(title, f"Lỗi khi xuất tệp:\n{exc}")
            return
        if open_file:
            try:
                os.startfile(path)
            except Exception:
                _LOG.debug("Bỏ qua lỗi mở tệp (%s)", path, exc_info=True)
        messagebox.showinfo(title, ok_msg)

    def _slims_export_xlsx(self):
        from booksort.library import slims_exporter as sx
        source = self._slims_source()
        p = filedialog.asksaveasfilename(
            title=f"{source} · Lưu báo cáo SLiMS + 19 dãy theo năm (.xlsx)",
            defaultextension=".xlsx",
            initialfile="SLiMS_BaoCao_19Day_TheoNam.xlsx",
            filetypes=[("Excel Workbook", "*.xlsx")],
        )
        if not p:
            return
        biblio_rows, dkcb_rows = self._get_slims_rows_for_export(source)
        data = sx.export_slims_xlsx_bytes(biblio_rows, dkcb_rows, include_19_row_sheet=True)
        self._write_slims_export_file(p, data, "Xuất Excel SLiMS", f"Đã lưu file Excel 3 sheet:\n{p}")

    def _slims_export_maubmmoi_xlsx(self):
        from booksort.library import slims_exporter as sx
        source = self._slims_source()
        p = filedialog.asksaveasfilename(
            title=f"{source} · Lưu bảng liệt kê 31 cột mẫu MAUBMMOI (.xlsx)",
            defaultextension=".xlsx",
            initialfile="MAUBMMOI_BangLietKeSach_31Cot.xlsx",
            filetypes=[("Excel Workbook", "*.xlsx")],
        )
        if not p:
            return
        biblio_rows, _ = self._get_slims_rows_for_export(source)
        data = sx.export_maubmmoi_xlsx_bytes(biblio_rows)
        self._write_slims_export_file(p, data, "Xuất Mẫu 31 cột", f"Đã lưu {len(biblio_rows)} đầu sách theo mẫu MAUBMMOI:\n{p}")

    def _slims_export_marc21(self):
        from booksort.library import standards as lstd
        source = self._slims_source()
        p = filedialog.asksaveasfilename(
            title=f"{source} · Lưu file chuẩn MARC21 (.mrk)",
            defaultextension=".mrk",
            initialfile="booksort_marc21.mrk",
            filetypes=[("MARC21 Text", "*.mrk"), ("Text", "*.txt")],
        )
        if not p:
            return
        biblio_rows, _ = self._get_slims_rows_for_export(source)
        data = lstd.export_marc21_bytes(biblio_rows)
        self._write_slims_export_file(p, data, "Xuất MARC21", f"Đã lưu {len(biblio_rows)} biểu ghi MARC21:\n{p}")

    def _slims_export_labels_pdf(self):
        from booksort.library import digitization as ld
        source = self._slims_source()
        p = filedialog.asksaveasfilename(
            title=f"{source} · Lưu Nhãn gáy & Mã vạch ĐKCB (.pdf)",
            defaultextension=".pdf",
            initialfile="NhanGay_MaVach_SLiMS.pdf",
            filetypes=[("PDF Document", "*.pdf")],
        )
        if not p:
            return
        _, dkcb_rows = self._get_slims_rows_for_export(source)
        pdf_bytes = ld.generate_spine_labels_pdf(dkcb_rows[:120])
        self._write_slims_export_file(p, pdf_bytes, "In Nhãn gáy PDF", f"Đã tạo file PDF nhãn gáy:\n{p}", open_file=True)

    # ============================ ĐIỀU HƯỚNG & SỰ KIỆN UI ============================
    def _open_statistics_window(self):
        """Mở cửa sổ Thống kê trạm phân loại (chỉ đọc, không thao tác phần cứng)."""
        if getattr(self, "demo", False):
            return
        existing = getattr(self, "_stats_window", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            existing.focus_force()
            return
        try:
            from booksort.ui.statistics_window import StatisticsWindow
            scans_dir = getattr(core, "SCANS_DIR", os.path.join(core.BASE_DIR, "scans"))
            self._stats_window = StatisticsWindow(
                self.root,
                demo=False,
                db_getter=ldb.get_db,
                scans_dir=scans_dir,
                on_close=lambda: setattr(self, "_stats_window", None),
            )
        except Exception as exc:
            _LOG.debug("Không mở được cửa sổ thống kê: %s", exc, exc_info=True)

    def _switch_page(self, key):
        self._active_page = key
        titles = {"operate": "Vận hành", "monitor": "Giám sát", "hardware": "Phần cứng",
                  "ai": "AI & Dạy học", "inventory": "Kiểm kê",
                  "slims": "Số hóa & SLiMS"}
        self.page_title_lbl.configure(text=titles.get(key, "Vận hành"))
        for k, btn in self.nav_btns.items():
            if k == key:
                btn.configure(fg_color="#12332F", text_color=C_INDIGO)
            else:
                btn.configure(fg_color="transparent", text_color=C_MUTED)
        if hasattr(self, "refined_nav_btns"):
            for k, btn in self.refined_nav_btns.items():
                if k == key:
                    btn.configure(fg_color=C_CARD, text_color=C_INDIGO)
                else:
                    btn.configure(fg_color="transparent", text_color=C_MUTED)
        for k, page in self.pages.items():
            if k == key:
                page.grid(row=0, column=0, sticky="nsew")
                getattr(page, "_parent_frame", page).tkraise()
            else:
                page.grid_remove()
        if hasattr(self, "btn_scan_top") and hasattr(self, "btn_conv_top"):
            if key == "operate":
                if not self.btn_scan_top.winfo_ismapped():
                    self.btn_scan_top.pack(side="right", padx=(8, 0), after=self._top_cluster_sep)
            else:
                if self.btn_scan_top.winfo_ismapped():
                    self.btn_scan_top.pack_forget()
        if hasattr(self, "ref_btn_scan") and hasattr(self, "ref_btn_conv"):
            if key == "operate":
                if not self.ref_btn_scan.winfo_ismapped():
                    self.ref_btn_scan.pack(side="right", padx=(8, 0), after=self._ref_cluster_sep)
            else:
                if self.ref_btn_scan.winfo_ismapped():
                    self.ref_btn_scan.pack_forget()
        if key == "operate":
            self._last_preview_fid = -1
        elif key == "monitor":
            self.pages[key].refresh(self, time.monotonic())
        elif key == "inventory":
            self._refresh_inventory()
        elif key == "slims":
            self._last_preview_fid = -1
            self._refresh_slims_19_rows()

    def _bind_hotkeys(self):
        def _is_typing(e, block_btn: bool = False):
            w = getattr(e, "widget", None)
            if isinstance(w, (tk.Entry, tk.Text, ttk.Combobox, tk.Spinbox)):
                return True
            if block_btn and isinstance(w, (tk.Button, ttk.Button)):
                return True
            return False

        def _on_op():
            return getattr(self, "_active_page", "operate") == "operate"

        held = set()

        def release(e):
            held.discard(str(e.keysym).lower())

        def dispatch(e, key):
            if _is_typing(e, block_btn=True) or getattr(e, "state", 0) & 0x000C:
                return
            token = str(e.keysym).lower()
            if token in held:
                return "break"
            held.add(token)
            if key == "space":
                if _on_op():
                    self._ui_manual_scan()
                elif self._active_page == "slims":
                    self._slims_scan_camera()
            elif _on_op():
                if key == "return":
                    self.label_last(None)
                else:
                    self._manual_route({"1": "M1R", "2": "M2R", "p": "MPASS", "r": "REJECT_REV"}[key])
            return "break"

        self.root.bind("<KeyRelease>", release, add="+")
        self.root.bind("<FocusOut>", lambda _e: held.clear(), add="+")
        for sequence in ("1", "2", "p", "P", "r", "R", "<space>", "<Return>"):
            _k = sequence.strip("<>").lower()
            self.root.bind(sequence, lambda e, key=_k: dispatch(e, key))

    def _manual_route(self, command):
        if (not getattr(self, "_station_connected", False) or self._operator_locked()
                or getattr(self, "_active_page", "") not in ("operate", "hardware")):
            return False
        # Manual routes have different firmware semantics from automatic FIFO jobs.
        if command == "M1R":
            return self.send_cmd("M1R") is not False
        if command == "M2R":
            return self.send_cmd("M2R") is not False
        if command == "MPASS":
            return self.send_cmd("MPASS") is not False
        if command in ("REJECT_REV", "CONV_REV"):
            return self.send_cmd(command) is not False
        return False

    def _ui_manual_scan(self):
        if (self._active_page == "operate" and not self._operator_locked()
                and self._camera_is_live(time.monotonic())):
            self.manual_scan()

    @staticmethod
    def _short_bin_name(raw_name: str, fallback: str) -> str:
        s = re.sub(r"^Ngăn\s*\d+\s*[-–:]\s*", "", str(raw_name or "").strip()).strip()
        s = s or fallback
        return (s[:13] + "…") if len(s) > 14 else s

    @staticmethod
    def _parse_manual_bin_code(raw_val: str) -> str:
        tok = str(raw_val or "").split("·", 1)[0].strip().upper()
        return tok if tok in ("1R", "2R", "PASS") else "1R"

    def _update_bin_button_labels(self):
        b = self.current_bins
        if getattr(self, "active_mode", "mode1") == "mode6" and hasattr(core, "normalize_class_quota_rules"):
            with getattr(self, "_quota_lock", nullcontext()):
                cr = core.normalize_class_quota_rules(getattr(self, "class_rules", None))
            bc = cr.get("bin_classes") or {}
            c1 = bc.get("1R") or cr["active_class"]
            c2 = bc.get("2R") or cr["active_class"]
            c3 = bc.get("PASS") or cr["active_class"]
            td1, tt1, _ = core._class_quota_totals(cr, c1) if hasattr(core, "_class_quota_totals") else (0, 0, "")
            td2, tt2, _ = core._class_quota_totals(cr, c2) if hasattr(core, "_class_quota_totals") else (0, 0, "")
            td3, tt3, _ = core._class_quota_totals(cr, c3) if hasattr(core, "_class_quota_totals") else (0, 0, "")
            if hasattr(self, "btn_1r"):
                self.btn_1r.configure(text=f"1R · Lớp {c1} {td1}/{tt1} [1]")
                self.btn_2r.configure(text=f"2R · Lớp {c2} {td2}/{tt2} [2]")
                self.btn_pass.configure(text=f"PASS · Lớp {c3} {td3}/{tt3} [P]")
            s1_m, s2_m, s3_m = f"Lớp {c1}", f"Lớp {c2}", f"Lớp {c3}"
        else:
            s1_m = self._short_bin_name(b["1R"][0], "1R")
            s2_m = self._short_bin_name(b["2R"][0], "2R")
            s3_m = self._short_bin_name(b["PASS"][0], "PASS")
            if hasattr(self, "btn_1r"):
                self.btn_1r.configure(text=f"1R · {s1_m} [1]")
                self.btn_2r.configure(text=f"2R · {s2_m} [2]")
                self.btn_pass.configure(text=f"PASS · {s3_m} [P]")
        if hasattr(self, "manual_bin_menu"):
            cur_code = self._parse_manual_bin_code(self.manual_bin_menu.get())
            opts = [f"1R · {s1_m}", f"2R · {s2_m}", f"PASS · {s3_m}"]
            self.manual_bin_menu.configure(values=opts)
            chosen = next((o for o in opts if o.startswith(cur_code + " ")), opts[0])
            self.manual_bin_menu.set(chosen)
        m5_card = getattr(self, "_m5_ai_card", None)
        if m5_card is not None:
            if getattr(self, "active_mode", "mode1") == "mode5":
                m5_card.grid()
            else:
                m5_card.grid_remove()
        if hasattr(self, "_refresh_mode_rule_bar"):
            self._refresh_mode_rule_bar()

    def _on_mode_changed(self, selected_name):
        lbl_map = getattr(self, "_mode_label_to_key", {})
        if selected_name in lbl_map:
            self.active_mode = lbl_map[selected_name]
        else:
            for k, m in core.MODES.items():
                if m["name"] == selected_name:
                    self.active_mode = k
                    break
        self._update_bin_button_labels()
        lbl_sync = self._mode_key_to_label.get(self.active_mode, self.current_mode["name"])
        if hasattr(self, "mode_menu"):
            try:
                self.mode_menu.set(lbl_sync)
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:3478)", __name__, exc_info=True)
        if hasattr(self, "ref_mode_menu"):
            try:
                self.ref_mode_menu.set(lbl_sync)
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:3483)", __name__, exc_info=True)
        if hasattr(self, "_refresh_mode5_ui"):
            self._refresh_mode5_ui()
        if hasattr(self, "_refresh_mode6_ui"):
            self._refresh_mode6_ui()
        m5_card = getattr(self, "_m5_ai_card", None)
        if m5_card is not None:
            if getattr(self, "active_mode", "mode1") == "mode5":
                m5_card.grid()
            else:
                m5_card.grid_remove()
        if hasattr(self, "_refresh_mode_rule_bar"):
            self._refresh_mode_rule_bar()
        if hasattr(self, "_refresh_ai_pill"):
            ModernBookSortApp._refresh_ai_pill(self)
        self._save_config()
        if getattr(self, "cloud_provider", "gemini") == "openrouter" and getattr(self, "openrouter_api_key", ""):
            eff_or = ModernBookSortApp._effective_openrouter_model(self)
            threading.Thread(
                target=gv.prewarm_openrouter_connection,
                args=(self.openrouter_api_key, eff_or),
                daemon=True,
            ).start()
        threading.Thread(target=self._retrain_ml, daemon=True).start()
        self.log_ai(f"Chuyển chế độ: {selected_name}")

    def _on_roi_changed(self, val):
        rev = {
            "Tự động bám sách": "auto",
            "Tách nền ΔLab (Chính xác)": "bg_sub",
            "Trung tâm 84%": "center",
            "Toàn khung 96%": "full",
        }
        self.roi_mode = rev.get(val, "auto")
        self.smooth_box = None
        self.tracking_active = False
        self._save_config()

    def _capture_bg_reference(self):
        frame, _ = self._get_frame()
        if frame is None or getattr(frame, "size", 0) == 0:
            messagebox.showwarning("Chụp nền trống", "Camera chưa sẵn sàng hoặc chưa có khung hình.")
            return
        try:
            self._bg_ref_frame = frame.copy()
            ok, buf = cv2.imencode(".jpg", self._bg_ref_frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
            if ok:
                with open(self._bg_ref_path, "wb") as f:
                    f.write(buf.tobytes())
            self.roi_mode = "bg_sub"
            if hasattr(self, "roi_menu"):
                self.roi_menu.set("Tách nền ΔLab (Chính xác)")
            self.smooth_box = None
            self.tracking_active = False
            self._save_config()
            self.log_ai("[ROI] Đã lưu ảnh nền băng tải trống & bật chế độ Tách nền ΔLab.")
        except Exception as exc:
            messagebox.showerror("Chụp nền trống", str(exc))

    def _on_scan_zone_changed(self, val):
        rev = {
            "Nửa dưới (Dưới→Trên)": "bottom",
            "Nửa trên (Trên→Dưới)": "top",
            "Nửa trái (Trái→Phải)": "left",
            "Nửa phải (Phải→Trái)": "right",
            "Toàn khung (Tắt khóa)": "full",
        }
        self.scan_zone = rev.get(val, "bottom")
        self.smooth_box = None
        self.tracking_active = False
        self._save_config()
        self.log_ai(f"[ROI] Đã đặt Vùng Quét Trạm 1: {val}")

    def _filter_hardware_report(self, payload):
        info = dict(payload) if isinstance(payload, dict) else {}
        editing = getattr(self, "_debounce_jobs", {})
        recently_sent = getattr(self, "_setting_guard_until", {})
        now = time.monotonic()
        for key, field in (("conveyor_speed", "spd"), ("reject_rev_ms", "rej"),
                           ("sweep_hold", "sweep"), ("sensor_debounce_ms", "flt"),
                           ("s1_delay_ms", "sdly"), ("s2_delay_ms", "sdly")):
            if key in editing or now < recently_sent.get(key, 0):
                info.pop(field, None)
        if any(key.startswith("ang_") for key in editing):
            info.pop("limits", None)
        return info

    def _debounce_ui(self, key: str, delay_ms: int, fn):
        jobs = getattr(self, "_debounce_jobs", None)
        if jobs is None:
            jobs = {}
            self._debounce_jobs = jobs
        root = getattr(self, "root", None)
        if root is None:
            fn()
            return
        old = jobs.get(key)
        if old is not None:
            try:
                root.after_cancel(old)
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:3570)", __name__, exc_info=True)
        def commit():
            jobs.pop(key, None)
            self.__dict__.setdefault("_setting_guard_until", {})[key] = time.monotonic() + .5
            fn()

        jobs[key] = root.after(delay_ms, commit)

    def _on_delay_slider(self, val):
        ms = int(round(val))
        if ms == getattr(self, "capture_delay_ms", 180):
            return
        self.capture_delay_ms = ms
        self.delay_lbl.configure(text=f"{self.capture_delay_ms} ms")
        self._debounce_ui("capture_delay", 250, self._save_config)

    def _on_speed_slider(self, val):
        spd = int(round(val))
        if spd == getattr(self, "conveyor_speed", 68):
            return
        self.conveyor_speed = spd
        self.spd_lbl.configure(text=f"{self.conveyor_speed} ({int(self.conveyor_speed*100/255)}%)")
        self._debounce_ui("conveyor_speed", 250, lambda v=spd: (self.send_cmd(f"SPEED:{v}"), self._save_config()))

    def _on_stop_capture_toggle(self):
        self.stop_to_capture = bool(self.sw_stop_capture.get())
        self._save_config()
        if hasattr(self, "log_ai"):
            st_lbl = "BẬT (Dừng chụp chống rolling shutter)" if self.stop_to_capture else "TẮT (Chụp liên tục)"
            self.log_ai(f"[Băng tải] Stop & Go: {st_lbl}")

    def _on_settle_slider(self, val):
        ms = min(800, max(40, int(round(val))))
        if ms == getattr(self, "stop_settle_ms", 140):
            return
        self.stop_settle_ms = ms
        if hasattr(self, "settle_lbl"):
            self.settle_lbl.configure(text=f"{self.stop_settle_ms} ms")
        self._debounce_ui("stop_settle", 250, self._save_config)

    def _has_cloud_key(self) -> bool:
        return bool(str(getattr(self, "openrouter_api_key", "") or "").strip() or str(getattr(self, "gemini_api_key", "") or "").strip())

    def _active_cloud_label(self) -> str:
        if getattr(self, "cloud_provider", "gemini") == "openrouter" and getattr(self, "openrouter_api_key", ""):
            return f"OR: {self._effective_openrouter_model()}"
        return str(getattr(self, "gemini_model", gv.DEFAULT_GEMINI_MODEL))

    def _short_cloud_label(self, raw_lbl: str = None) -> str:
        lbl = str(raw_lbl if raw_lbl is not None else self._active_cloud_label() or "").strip()
        is_or = lbl.startswith("OR: ")
        if is_or:
            lbl = lbl[4:].strip()
        if "/" in lbl:
            lbl = lbl.split("/", 1)[1]
        if is_or:
            lbl = f"OR:{lbl}"
        return (lbl[:21] + "…") if len(lbl) > 22 else lbl

    def _sync_roi_menu_state(self):
        if not hasattr(self, "roi_menu"):
            return
        is_cloud = (getattr(self, "ai_engine", "hybrid") == "gemini")
        try:
            self.roi_menu.configure(state="disabled" if is_cloud else "normal")
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:3631)", __name__, exc_info=True)
        if hasattr(self, "roi_hint_lbl"):
            self.roi_hint_lbl.configure(
                text="Chế độ Cloud luôn chụp toàn Vùng Trạm 1 (bỏ qua Vùng ROI)" if is_cloud else ""
            )

    def _refresh_ai_pill(self):
        has_ck = self._has_cloud_key()
        full_lbl = self._active_cloud_label()
        short_lbl = self._short_cloud_label(full_lbl)
        if self.ai_engine == "hybrid":
            self.ui_q.put(("ai_pill", (f"Hybrid ({short_lbl})", C_EMERALD if has_ck else C_AMBER)))
        elif self.ai_engine == "gemini":
            self.ui_q.put(("ai_pill", (f"Cloud: {short_lbl}", C_SKY if has_ck else C_AMBER)))
        else:
            self.ui_q.put(("ai_pill", ("AI: Siêu Tốc (Offline)", C_EMERALD)))
        if hasattr(self, "gemini_detail_lbl"):
            self.gemini_detail_lbl.configure(
                text=f"Cloud: {full_lbl}" if has_ck else "Cloud: Chưa có API Key",
                text_color=C_SKY if has_ck else C_MUTED,
            )

    def _on_cloud_model_changed(self, _val=None):
        self._save_config()
        self._gemini_fail_streak = 0
        self._gemini_cooldown_until = 0.0
        gv.reset_model_cooldowns()
        self._refresh_ai_pill()
        self.log_ai(f"[Cloud] Đã chọn model Cloud: {self._active_cloud_label()}")

    def _on_cloud_provider_changed(self, val):
        self.cloud_provider = "openrouter" if "OpenRouter" in str(val) else "gemini"
        self._gemini_fail_streak = 0
        self._gemini_cooldown_until = 0.0
        gv.reset_model_cooldowns()
        self._save_config()
        lbl = self._active_cloud_label()
        self.log_ai(f"[Cloud] Đã chọn Cloud chính: {'OpenRouter' if self.cloud_provider == 'openrouter' else 'Google Gemini'} ({lbl})")
        self._refresh_ai_pill()

    def _toggle_or_key_visibility(self):
        self._show_or_key = not getattr(self, "_show_or_key", False)
        self.or_key_entry.configure(show="" if self._show_or_key else "•")
        if hasattr(self, "btn_show_orkey"):
            self.btn_show_orkey.configure(text="Ẩn" if self._show_or_key else "Hiện")

    def _toggle_gbooks_key_visibility(self):
        self._show_gbooks_key = not getattr(self, "_show_gbooks_key", False)
        self.gbooks_key_entry.configure(show="" if self._show_gbooks_key else "•")
        if hasattr(self, "btn_show_gbkey"):
            self.btn_show_gbkey.configure(text="Ẩn" if self._show_gbooks_key else "Hiện")

    def _toggle_drive_token_visibility(self):
        self._show_drive_token = not getattr(self, "_show_drive_token", False)
        self.drive_token_entry.configure(show="" if self._show_drive_token else "•")
        if hasattr(self, "btn_show_dtoken"):
            self.btn_show_dtoken.configure(text="Ẩn" if self._show_drive_token else "Hiện")

    def _on_engine_changed(self, val):
        self._gemini_fail_streak = 0
        self._gemini_cooldown_until = 0.0
        lbl = self._active_cloud_label()
        if "Hybrid" in val:
            self.ai_engine = "hybrid"
            self.log_ai(f"[Hybrid] Đã bật chế độ HYBRID: EasyOCR siêu tốc → Tự cứu bằng Cloud ({lbl}) khi mờ/rỗng")
            if not self.models_ready.is_set():
                self._ensure_ocr_loaded_async()
        elif "Gemini" in val or "Cloud" in val:
            self.ai_engine = "gemini"
            self.log_ai(f"[Cloud] Đã chuyển sang động cơ Cloud Vision ({lbl})")
        else:
            self.ai_engine = "fast"
            self.log_ai("[AI] Đã chuyển sang động cơ AI Cục Bộ Siêu Tốc (Offline)")
            if not self.models_ready.is_set():
                self._ensure_ocr_loaded_async()
        self._sync_roi_menu_state()
        self._refresh_ai_pill()
        self._save_config()

    def _toggle_api_key_visibility(self):
        self._show_api_key = not self._show_api_key
        self.api_key_entry.configure(show="" if self._show_api_key else "•")
        if hasattr(self, "btn_show_gkey"):
            self.btn_show_gkey.configure(text="Ẩn" if self._show_api_key else "Hiện")

    def save_gemini_settings(self):
        self._save_config()
        self._gemini_fail_streak = 0
        self._gemini_cooldown_until = 0.0
        gv.reset_model_cooldowns()
        self._refresh_ai_pill()
        if getattr(self, "cloud_provider", "gemini") == "openrouter" and getattr(self, "openrouter_api_key", ""):
            k = self.openrouter_api_key
            masked = ("*" * max(4, len(k) - 4)) + k[-4:]
            self.gemini_detail_lbl.configure(text=f"Đã lưu OpenRouter ({masked}) • {self.openrouter_model}", text_color=C_EMERALD)
            self.log_ai(f"[OK] Đã lưu cấu hình Cloud: OpenRouter ({masked}) • Model {self.openrouter_model}")
        elif self.gemini_api_key:
            masked = ("*" * max(4, len(self.gemini_api_key) - 4)) + self.gemini_api_key[-4:]
            self.gemini_detail_lbl.configure(text=f"Đã lưu Gemini ({masked}) • {self.gemini_model}", text_color=C_EMERALD)
            self.log_ai(f"[OK] Đã lưu cấu hình Cloud: Gemini ({masked}) • Model {self.gemini_model}")
        elif getattr(self, "google_books_api_key", ""):
            self.gemini_detail_lbl.configure(text="Đã lưu Google Books API Key (chưa có Cloud Vision Key)", text_color=C_SKY)
            self.log_ai("[OK] Đã lưu Google Books API Key")
        else:
            self.gemini_detail_lbl.configure(text="Chưa có API Key", text_color=C_AMBER)

    def check_available_models(self):
        if self._checking_models:
            return
        self._save_config()
        if not self.gemini_api_key:
            self.gemini_detail_lbl.configure(text="Vui lòng nhập API Key trước khi quét", text_color=C_ROSE)
            return
        self._checking_models = True
        self.btn_scan_models.configure(state="disabled", text="...")
        self.gemini_detail_lbl.configure(text="Đang quét toàn bộ model Gemini khả dụng...", text_color=C_SKY)
        api_key = self.gemini_api_key
        timeout = min(self.gemini_timeout, 8.0)

        def _worker():
            try:
                res = gv.check_available_gemini_models(api_key, timeout=timeout)
            except Exception as e:
                res = {"ok": False, "available": [], "results": [], "fastest": "", "error": str(e)}
            self.ui_q.put(("models_checked", res))

        try:
            from booksort.vision.slims_bg_worker import get_slims_bg_pool
            if not get_slims_bg_pool().submit_callable(_worker):
                threading.Thread(target=_worker, daemon=True).start()
        except Exception:
            threading.Thread(target=_worker, daemon=True).start()

    def test_gemini_connection(self):
        self.save_gemini_settings()
        if not self.gemini_api_key:
            self.gemini_detail_lbl.configure(text="Vui lòng nhập API Key trước", text_color=C_ROSE)
            return
        self.gemini_detail_lbl.configure(text=f"Đang kiểm tra kết nối ({self.gemini_model})...", text_color=C_SKY)

        def _worker():
            sample = np.full((240, 320, 3), 240, dtype=np.uint8)
            cv2.putText(sample, "TOAN 10", (40, 130), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (20, 20, 20), 3)
            res = gv.classify_image_with_gemini(
                sample, api_key=self.gemini_api_key, mode_key=self.active_mode,
                custom_rules=dict(self.custom_rules), model_name=self.gemini_model,
                timeout=self.gemini_timeout, roi_mode="full", default_bin=self.default_bin,
            )
            if res.get("ok"):
                msg = f"Kết nối OK ({res.get('t_api_ms', 0)}ms) • Test: {res['bin']}"
                self.ui_q.put(("gemini_detail", (msg, C_EMERALD)))
                self.log_ai(f"[OK] Test Gemini Vision thành công: {msg}")
            else:
                err = res.get("error") or res.get("via") or "Lỗi kết nối"
                self.ui_q.put(("gemini_detail", (f"Lỗi: {err[:70]}", C_ROSE)))
                self.log_ai(f"[LỖI] Test Gemini Vision thất bại: {err}")

        try:
            from booksort.vision.slims_bg_worker import get_slims_bg_pool
            if not get_slims_bg_pool().submit_callable(_worker):
                threading.Thread(target=_worker, daemon=True).start()
        except Exception:
            threading.Thread(target=_worker, daemon=True).start()

    def test_openrouter_connection(self):
        self._save_config()
        if not getattr(self, "openrouter_api_key", ""):
            self.gemini_detail_lbl.configure(text="Vui lòng nhập OpenRouter API Key trước", text_color=C_ROSE)
            return
        om = getattr(self, "openrouter_model", gv.DEFAULT_OPENROUTER_MODEL)
        self.gemini_detail_lbl.configure(text=f"Đang kiểm tra OpenRouter ({om})...", text_color=C_SKY)

        def _worker():
            sample = np.full((240, 320, 3), 240, dtype=np.uint8)
            cv2.putText(sample, "TOAN 10", (40, 130), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (20, 20, 20), 3)
            res = gv.classify_image_with_openrouter(
                sample, api_key=self.openrouter_api_key, mode_key=self.active_mode,
                custom_rules=dict(self.custom_rules), model_name=om,
                timeout=self.gemini_timeout, roi_mode="full", default_bin=self.default_bin,
            )
            if res.get("ok"):
                msg = f"OpenRouter OK ({res.get('t_api_ms', 0)}ms) • {om} • Test: {res['bin']}"
                self.ui_q.put(("gemini_detail", (msg, C_EMERALD)))
                self.log_ai(f"[OK] Test OpenRouter Vision thành công: {msg}")
            else:
                err = res.get("error") or res.get("via") or "Lỗi kết nối"
                self.ui_q.put(("gemini_detail", (f"Lỗi OR: {err[:65]}", C_ROSE)))
                self.log_ai(f"[LỖI] Test OpenRouter Vision thất bại: {err}")

        try:
            from booksort.vision.slims_bg_worker import get_slims_bg_pool
            if not get_slims_bg_pool().submit_callable(_worker):
                threading.Thread(target=_worker, daemon=True).start()
        except Exception:
            threading.Thread(target=_worker, daemon=True).start()

    def test_book_lookup(self):
        self._save_config()
        q = self.manual_entry.get().strip() if hasattr(self, "manual_entry") else ""
        if not q:
            q = "Ngữ văn 10"
        self.log_ai(f"[Tra cứu] Đang tra cứu Google Books + kiểm chứng PPDVN cho: '{q}'...")

        def _worker():
            meta = blookup.lookup_book_metadata(
                q, google_books_api_key=self.google_books_api_key, cache=self.book_cache
            )
            if meta.get("found"):
                badge = "PPDVN" if meta.get("ppdvn_verified") else "Google Books"
                srcs = "+".join(meta.get("sources") or [])
                price_str = f" | Giá: {meta['price']} {meta['currency']}" if meta.get("price") else ""
                isbn_str = f" | ISBN: {meta['isbn']}" if meta.get("isbn") else ""
                pub_str = f" | {meta['publisher']}" if meta.get("publisher") else ""
                self.log_ai(f"[{badge} | {srcs}] {meta['title'][:60]}{pub_str}{isbn_str}{price_str}")
                self.ui_q.put(("gemini_detail", (f"Tra cứu OK [{badge}]: {meta['publisher'] or meta['title'][:40]}", C_EMERALD)))
            else:
                err = meta.get("error") or "Không tìm thấy trên Google Books / PPDVN"
                self.log_ai(f"[CẢNH BÁO] Không tìm thấy '{q}': {err}")
                self.ui_q.put(("gemini_detail", (f"Không thấy '{q}' ({err[:55]})", C_AMBER)))

        try:
            from booksort.vision.slims_bg_worker import get_slims_bg_pool
            if not get_slims_bg_pool().submit_callable(_worker):
                threading.Thread(target=_worker, daemon=True).start()
        except Exception:
            threading.Thread(target=_worker, daemon=True).start()

    @staticmethod
    def _station_excerpt(value, limit):
        line = " ".join(str(value or "").split())
        return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"

    def _size_station_preview(self, event):
        scale = self.refined_cam_label._get_widget_scaling()
        width = max(16, int(min(event.width, event.height * 16 / 9) / scale))
        size = (width, max(1, min(round(width * 9 / 16), int(event.height / scale))))
        if size == getattr(self, "_station_image_size", None):
            return
        self._station_image_size = size
        if getattr(self, "_station_camera_state", None) != "live":
            self._ref_blank_img.configure(size=size)
        self._last_preview_fid = -1

    def _update_station_camera(self, now):
        stamp = self.latest_frame_ts or 0
        live = self._camera_is_live(now)
        state = "live" if live else ("stale" if self.cam_run and stamp else "off")
        if state == getattr(self, "_station_camera_state", None):
            return
        self._station_camera_state = state
        if live:
            self._camera_hint.place_forget()
        else:
            self._camera_heading.configure(text="Camera ngừng cập nhật" if state == "stale" else "Chưa có hình từ camera")
            self._camera_hint.place(relwidth=1, relheight=1)
            self._camera_hint.lift()
        self._sync_scan_buttons()
        if hasattr(self, "_slims_camera_btn"):
            for btn in (self._slims_camera_btn, self._slims_add_btn):
                btn.configure(state="normal" if live else "disabled")
            self.slims_cam_label.configure(text="" if live else "Chờ hình mới")
            if not live:
                self.slims_cam_label.configure(image=self._slims_blank_img)
                self._cur_slims_cam_img = None
            self._last_preview_fid = -1

    def _sync_scan_buttons(self):
        enabled = getattr(self, "_station_camera_state", "") == "live" and not self._operator_locked()
        if hasattr(self, "btn_scan_top"):
            self.btn_scan_top.configure(state="normal" if enabled else "disabled")
        if hasattr(self, "ref_btn_scan"):
            self.ref_btn_scan.configure(state="normal" if enabled else "disabled",
                                        fg_color=C_INDIGO if enabled else C_SURFACE, text_color_disabled=C_MUTED)

    def _update_station_conveyor(self, connected, running):
        with self._operator_lock():
            pending = getattr(self, "_operator_pending", None)
            uncertain = getattr(self, "_operator_uncertain", False)
            fault = getattr(self, "_operator_fault", False)
            can_route = connected and not self._operator_locked()
        stop = bool(running or pending or uncertain or fault)
        if hasattr(self, "ref_esp_pill"):
            label = ("Chưa nối" if not connected else "Lỗi" if fault else "Chờ chạy" if pending and pending[0]
                     else "Chờ dừng" if pending else "Chờ tin" if uncertain else "Đã nối")
            self.ref_esp_pill.configure(text="ESP32 · " + label,
                                        text_color=C_MUTED if not connected else C_ROSE if fault else
                                        C_AMBER if pending or uncertain else C_EMERALD)
        for key in ("ref_btn_conv", "btn_conv_top"):
            btn = getattr(self, key, None)
            if btn is not None:
                btn.configure(state="normal" if (connected or running) and (stop or can_route) else "disabled",
                              text="Dừng băng tải" if stop else "Chạy băng tải",
                              command=self._ui_conv_off if stop else self.toggle_conveyor,
                              text_color=C_INK,
                              text_color_disabled=C_MUTED,
                              fg_color=C_ROSE if stop else (C_EMERALD if connected else C_SURFACE),
                              hover_color=C_ROSE_H if stop else C_EMERALD_H,
                              border_width=2 if stop else 0,
                              border_color="#FFE4E6" if stop else C_EMERALD)
        for key in ("btn_1r", "btn_2r", "btn_pass", "btn_rev", "btn_hw_reverse", "btn_hw_reject"):
            if hasattr(self, key):
                getattr(self, key).configure(state="normal" if can_route else "disabled")
        if hasattr(self, "btn_hw_conv_on"):
            self.btn_hw_conv_on.configure(state="normal" if can_route and not running else "disabled")
        if hasattr(self, "btn_hw_conv_off"):
            self.btn_hw_conv_off.configure(state="normal" if connected or running else "disabled")
        for button in getattr(self, "_station_manual_buttons", []):
            button.configure(state="normal" if can_route else "disabled")
        self._sync_scan_buttons()

    def _render_refined_recent_list(self):
        box = getattr(self, "_refined_recent_list", None)
        if box is None:
            return
        items = getattr(self, "_refined_recent_items", [])
        if not items:
            if not hasattr(self, "_recent_placeholder"):
                self._recent_placeholder = ctk.CTkLabel(
                    box, text="Lịch sử sẽ hiện sau lần quét đầu tiên.",
                    font=ctk.CTkFont("Segoe UI", 13), text_color=C_MUTED, anchor="w")
            self._recent_placeholder.pack(fill="x", pady=12)
        elif hasattr(self, "_recent_placeholder"):
            self._recent_placeholder.pack_forget()
        rows = self.__dict__.setdefault("_recent_rows", [])
        for i, scan in enumerate(items):
            route = scan.get("feedback") or scan["bin"]
            title = self._station_excerpt(scan.get("text"), 25) or "Chưa đọc được tên"
            name = {"REJECT": "Trả lại", "STOP": "Dừng"}.get(route, route)
            mark = ""
            if scan.get("feedback"):
                mark = "Đúng " if route == scan["bin"] else "Đã sửa "
            if i == len(rows):
                rows.append(ctk.CTkButton(box, anchor="w", corner_radius=8, height=28,
                                          font=ctk.CTkFont("Segoe UI", 12), text_color=C_TEXT,
                                          hover_color=C_HOVER))
            row = rows[i]
            row.configure(text=f"{mark}#{scan['id']}   {title}   ·   {name}",
                          fg_color=C_HOVER if scan is self._displayed_scan else C_SURFACE,
                          command=lambda selected=scan: self._review_scan(selected))
            if not row.winfo_manager():
                row.pack(fill="x", pady=1)
        for row in rows[len(items):]:
            row.pack_forget()

    def _push_refined_recent(self, scan):
        if scan.get("bin") != "EMPTY":
            items = getattr(self, "_refined_recent_items", [])
            for old in items:
                if old["id"] == scan["id"] and old.get("feedback"):
                    scan["feedback"] = old["feedback"]
                    break
            self._refined_recent_items = [scan] + [item for item in items if item["id"] != scan["id"]][:4]

    def _review_scan(self, scan):
        self._review_pinned = True
        self._refresh_operator_controls()
        latest = getattr(self, "_latest_result", None)
        self._follow_latest.configure(text=f"Về #{latest['id']}" if latest else "Về mới nhất", state="normal")
        self._display_result(scan)

    def _resume_live_result(self):
        self._review_pinned = False
        self._refresh_operator_controls()
        self._follow_latest.configure(text="Đang theo dõi", state="disabled")
        if self._latest_result is not None:
            self._display_result(self._latest_result)

    def _show_feedback_state(self):
        if not hasattr(self, "_feedback_header"):
            return
        scan = self._displayed_scan
        code = scan.get("feedback") if scan else None
        prompt = f"Chỉ sửa nhãn #{scan['id']} · không gạt sách" if scan else "Chưa có lượt"
        if scan and scan["bin"] == "EMPTY":
            prompt = "Trống · không ghi nhãn"
        self._feedback_header.configure(text=f"Đã xác nhận #{scan['id']}  ·  {code}" if code else prompt,
                                        text_color=C_EMERALD if code else C_MUTED)
        self._render_refined_recent_list()

    def _detail_text(self, scan):
        raw = str(scan.get("text") or "").strip()
        title = core.canonicalize_ocr_title(raw) if raw else ""
        lines = [title or "Chưa đọc được tên", "",
                 f"Ngăn đề xuất    {scan.get('bin_name') or scan['bin']}  [{scan['bin']}]",
                 f"Trạng thái    {self._route_text(scan)}",
                 f"Nhãn xác nhận    {scan.get('feedback') or 'Chưa có'}",
                 f"Phương pháp    {scan.get('via') or '—'}",
                 f"Tin cậy    {scan.get('conf', 0):.0%}",
                 f"Thời gian xử lý    {scan.get('t_cmd', 0)} ms"]
        if scan.get("ocr_ms") is not None:
            lines.append(f"OCR nội bộ    {scan['ocr_ms']} ms")
        if scan.get("note"):
            lines.extend(["", "Ghi chú", str(scan["note"])])
        if raw and raw != title:
            lines.extend(["", "Văn bản gốc", raw])
        return "\n".join(lines)

    def _open_result_detail(self):
        scan = self._displayed_scan
        if not scan:
            return
        previous = getattr(self, "_detail_window", None)
        if previous and previous.winfo_exists():
            previous.destroy()
        window = self._detail_window = ctk.CTkToplevel(self.root, fg_color=C_CARD)
        window.title(f"BookSort AI · Lượt #{scan['id']}")
        window.geometry("460x360")
        window.transient(self.root)
        window.bind("<Escape>", lambda _event: window.destroy())
        ctk.CTkLabel(window, text=f"Lượt #{scan['id']}   ·   Thông tin tại lúc mở",
                     text_color=C_TEXT, font=ctk.CTkFont("Segoe UI", 15, "bold"),
                     anchor="w").pack(fill="x", padx=16, pady=(12, 4))
        content = ctk.CTkTextbox(window, wrap="word", fg_color=C_SURFACE, text_color=C_TEXT,
                                 font=ctk.CTkFont("Segoe UI", 14))
        content.pack(fill="both", expand=True, padx=16, pady=(4, 16))
        content.insert("1.0", self._detail_text(scan))
        content.configure(state="disabled")

    def _display_result(self, s):
        same_scan = self._displayed_scan is s
        self._displayed_scan = s
        if s["bin"] == "REJECT":
            b_txt = "NGOÀI QUY TẮC [ĐI LÙI]" if s.get("is_book_rule") else "VẬT LẠ [ĐI LÙI]"
            self.bin_badge.configure(text=b_txt, fg_color=C_ROSE, text_color=C_INK)
        elif s["bin"] == "STOP":
            self.bin_badge.configure(text="DỪNG BĂNG TẢI [STOP]", fg_color=C_ROSE, text_color=C_INK)
        elif s["bin"] == "EMPTY":
            self.bin_badge.configure(text="Băng tải trống [BỎ QUA]", fg_color=C_SURFACE, text_color=C_TEXT)
        else:
            b_col = C_SKY if s["bin"] == "1R" else (C_AMBER if s["bin"] == "2R" else C_EMERALD)
            b_name = s.get("bin_name") or s["bin"]
            self.bin_badge.configure(text=f"{b_name} [{s['bin']}]", fg_color=b_col, text_color=C_INK)
        clean_title = core.canonicalize_ocr_title(s["text"]) if s.get("text") else ""
        self.res_title_lbl.configure(text=clean_title or "(Không đọc thấy chữ)")
        note_lbl = getattr(self, "res_note_lbl", None)
        note_s = str(s.get("note") or "").strip()
        if note_lbl is not None:
            note_lbl.configure(text=note_s)
        if hasattr(self, "ref_title_lbl"):
            self.ref_title_lbl.configure(text=self._station_excerpt(clean_title, 44) or ("Không có sách" if s["bin"] == "EMPTY" else "Chưa đọc được tên"))
        if hasattr(self, "ref_note_lbl"):
            self.ref_note_lbl.configure(text=self._station_excerpt(note_s, 72))
        if hasattr(self, "ref_bin_banner"):
            if s["bin"] == "REJECT":
                self.ref_bin_banner.configure(text="Trả lại (Đi lùi)", fg_color=C_ROSE, text_color=C_INK)
            elif s["bin"] == "STOP":
                self.ref_bin_banner.configure(text="Dừng băng tải", fg_color=C_ROSE, text_color=C_INK)
            elif s["bin"] == "EMPTY":
                self.ref_bin_banner.configure(text="Băng tải trống", fg_color=C_SURFACE, text_color=C_MUTED)
            else:
                b_col = C_SKY if s["bin"] == "1R" else (C_AMBER if s["bin"] == "2R" else C_EMERALD)
                b_name = s.get("bin_name") or s["bin"]
                self.ref_bin_banner.configure(text=self._station_excerpt(str(b_name or s["bin"]), 34), fg_color=C_SURFACE, text_color=b_col)
        self.conf_bar.set(max(0.0, min(1.0, s["conf"])))
        self.conf_bar.configure(progress_color=C_EMERALD if s["conf"] >= 0.7 else (C_AMBER if s["conf"] >= 0.4 else C_ROSE))
        via_vn = _friendly_via_label(s.get("via", ""))
        self.res_meta_lbl.configure(text=f"Tin cậy: {s['conf']:.0%}  •  {s['t_cmd']} ms  •  {via_vn}")
        if hasattr(self, "_scan_details"):
            self._scan_details.configure(text=f"Độ tin cậy {s['conf']:.0%}   •   {s['t_cmd']} ms   •   {via_vn[:20]}")
            for button in self._feedback_buttons:
                button.configure(state="disabled" if s["bin"] == "EMPTY" else "normal")
        meta = s.get("metadata") or {}
        subject = str(meta.get("subject") or "")
        grade = str(meta.get("grade") or "")
        state = self._route_text(s)
        if s.get("queued") and s.get("op_id") in self._station_outcomes:
            s["_final_ack"] = state
        mode = str(s.get("mode_key", "")).replace("mode", "Chế độ ")
        info = " • ".join(x for x in (mode, subject, "Lớp " + grade if grade.isdigit() else grade) if x)
        self.ref_note_lbl.configure(text=self._station_excerpt(info, 42))
        pinned = getattr(self, "_review_pinned", False)
        self._result_header.configure(text=("ĐANG XEM" if pinned else "KẾT QUẢ") + f"  #{s['id']}")
        self._result_button.configure(state="normal")
        self._result_ack.configure(text=state, text_color=C_EMERALD if state == "ESP đã xác nhận" else
                                   C_ROSE if state in ("Lỗi gửi", "ESP báo lỗi", "Cần kiểm tra") else C_MUTED)
        if not same_scan:
            self._update_cover(s.get("review_crop"))
        self._show_feedback_state()

    def _update_cover(self, crop):
        image = None
        if getattr(crop, "size", 0):
            try:
                pic = Image.fromarray(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB))
                pic.thumbnail((104, 120))
                image = ctk.CTkImage(pic, size=(max(1, pic.width//2), max(1, pic.height//2)))
            except (cv2.error, ValueError, TypeError):
                _LOG.warning("Không hiển thị được bìa", exc_info=True)
        if image is None:
            # CTkLabel may keep the last Tk image after configure(image=None).
            self._cover_preview.configure(image=None, text="—")
            self._cover_preview._label.configure(image="")
        else:
            self._cover_preview.configure(image=image, text="")

    def _route_error(self, op):
        kind = getattr(self, "_station_reasons", {}).get(op)
        return {"send": "Lỗi gửi", "esp": "ESP báo lỗi"}.get(kind, "Cần kiểm tra")

    def _route_text(self, scan):
        if scan["bin"] not in ("1R", "2R", "PASS"):
            return {"EMPTY": "Trống", "STOP": "Yêu cầu dừng", "REJECT": "Trả lại"}.get(scan["bin"], "")
        if not scan.get("queued"):
            return "Chưa gửi lệnh"
        if scan.get("_final_ack"):
            return scan["_final_ack"]
        state = self._station_outcomes.get(scan.get("op_id"), ("pending", None))[0]
        return {"done": "ESP đã xác nhận", "failed": self._route_error(scan.get("op_id"))}.get(state, "Chưa xác nhận")

    def _record_station_event(self, text):
        self._station_events.append(time.strftime("%H:%M:%S ") + text[:22])
        del self._station_events[:-3]

    def _track_station_scan(self, scan):
        op = scan.get("op_id")
        if not op or not scan.get("queued"):
            return
        early = self._station_early.pop(op, None)
        if early is not None:
            self._station_outcome(early)
        elif op not in self._station_outcomes:
            stamp = scan.get("submitted_at") or time.monotonic()
            self._station_pending[op] = stamp
            if stamp <= self._station_reset_at:
                self._station_outcome((op, False, self._station_reset_at, "RESET"))

    def _expire_station_routes(self, now, reset=False):
        if reset:
            self._station_reset_at = now
        cutoff = now if reset else now - resolve_app_route_ttl_s(self)
        for op, stamp in list(self._station_pending.items()):
            if stamp <= cutoff:
                self._station_outcome((op, False, now, "RESET" if reset else "TIMEOUT"))

    def _station_outcome(self, payload):
        op, ok, ended = payload[:3]
        reason = payload[3] if len(payload) > 3 else ""
        if op in self._station_outcomes:
            return
        with self.scans_lock:
            scan = next((x for x in reversed(self.history) if x.get("op_id") == op), None)
        if self._station_pending.pop(op, None) is None and scan is None:
            # A very fast reply can arrive before the AI thread appends history.
            self._station_early.setdefault(op, payload)
            if len(self._station_early) > 100:
                del self._station_early[next(iter(self._station_early))]
            return
        start = scan.get("trigger_at") if scan else None
        elapsed = round((ended-start)*1000) if start and ended >= start else None
        self._station_outcomes[op] = ("done" if ok else "failed", elapsed)
        if len(self._station_outcomes) > 500:
            expired = next(iter(self._station_outcomes))
            del self._station_outcomes[expired]
            getattr(self, "_station_reasons", {}).pop(expired, None)
        if not ok:
            reasons = self.__dict__.setdefault("_station_reasons", {})
            reasons[op] = ("send" if reason in ("SERIAL_WRITE_FAIL", "SEND_FAILED") else
                           "esp" if reason == "OP_FAIL" or reason.startswith("DONE_") else "unknown")
        self._station_revision += 1
        self._record_station_event(("Xong " if ok else self._route_error(op) + " ") + ("#" + str(scan["id"]) if scan else op[:6]))
        if self._displayed_scan and self._displayed_scan.get("op_id") == op:
            self._displayed_scan["_final_ack"] = "ESP đã xác nhận" if ok else self._route_error(op)
            self._display_result(self._displayed_scan)

    def _inventory_exceptions(self):
        with self.scans_lock:
            return [s for s in reversed(self.history)
                    if s.get("mode_key") == "mode4" and s.get("bin") in ("1R", "2R", "PASS")
                    and (s.get("queued") is False or
                         self._station_outcomes.get(s.get("op_id"), (None,))[0] == "failed")]

    def _show_inventory_exceptions(self):
        rows = self._inventory_exceptions()
        panel = ctk.CTkToplevel(self.root)
        panel.title("Kiểm kê · Lượt chưa xác nhận")
        panel.geometry("640x380")
        panel.transient(self.root)
        ctk.CTkLabel(panel, text="Đối chiếu ngăn thực tế trước khi quét lại · Trong lịch sử phiên",
                     text_color=C_AMBER).pack(padx=12, pady=10)
        box = ctk.CTkTextbox(panel)
        box.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        for scan in rows:
            reason = "Chưa xếp lệnh" if not scan.get("queued") else self._route_error(scan.get("op_id"))
            box.insert("end", f"#{scan['id']}   {scan['bin']}   {reason}   {scan.get('text') or 'Chưa rõ tên'}\n")
        box.configure(state="disabled")

    def _render_refined_inventory_cards(self, total_all: int = 0):
        box = getattr(self, "inv_refined_cards", None)
        if box is None:
            return
        for ch in box.winfo_children():
            ch.destroy()
        non_zero = []
        for subj, counts in sorted(self.inventory.data.items()):
            g10 = int(counts.get("10", 0) or 0)
            g11 = int(counts.get("11", 0) or 0)
            g12 = int(counts.get("12", 0) or 0)
            g_other = int(counts.get("Khác", 0) or 0)
            tot = g10 + g11 + g12 + g_other
            if tot > 0:
                non_zero.append((subj, g10, g11, g12, g_other, tot))
        if not non_zero:
            ctk.CTkLabel(
                box, text="Chưa có sách nào trong tủ sách. Khi bạn quét hoặc nhập sách, từng môn học sẽ hiện gọn tại đây.",
                font=ctk.CTkFont("Segoe UI", 13), text_color=C_MUTED, anchor="w", wraplength=540, justify="left",
            ).pack(fill="x", padx=16, pady=24)
            return
        for subj, g10, g11, g12, g_other, tot in non_zero:
            card = ctk.CTkFrame(box, fg_color=C_SURFACE, corner_radius=12, border_width=1, border_color=C_BORDER)
            card.pack(fill="x", padx=8, pady=5)
            ctk.CTkLabel(
                card, text=subj, font=ctk.CTkFont("Segoe UI", 13, "bold"),
                text_color=C_TEXT, anchor="w",
            ).pack(side="left", padx=(14, 10), pady=12)
            ctk.CTkLabel(
                card, text=f"{tot} cuốn", font=ctk.CTkFont("Segoe UI", 12, "bold"),
                fg_color=C_SURFACE, text_color=C_INDIGO, corner_radius=8, padx=10, pady=4,
            ).pack(side="right", padx=(6, 12), pady=10)
            parts = []
            if g10: parts.append(f"Lớp 10: {g10}")
            if g11: parts.append(f"Lớp 11: {g11}")
            if g12: parts.append(f"Lớp 12: {g12}")
            if g_other: parts.append(f"Khác: {g_other}")
            if parts:
                ctk.CTkLabel(
                    card, text="  •  ".join(parts), font=ctk.CTkFont("Segoe UI", 11),
                    text_color=C_MUTED,
                ).pack(side="right", padx=6, pady=12)

    def _switch_to_classic_quick(self):
        if hasattr(self, "web_ui_mode_seg"):
            try:
                self.web_ui_mode_seg.set("Đầy đủ (Số liệu)")
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:3966)", __name__, exc_info=True)
        self._on_web_ui_mode_change("Đầy đủ (Số liệu)")

    def _apply_app_ui_mode(self):
        if getattr(self, "_review_pinned", False):
            self._resume_live_result()
        is_classic = (getattr(self, "app_ui_mode", "refined") == "classic")
        if is_classic:
            if hasattr(self, "refined_header"):
                self.refined_header.grid_remove()
            if hasattr(self, "sidebar"):
                self.sidebar.grid(row=0, column=0, sticky="nsew")
            if hasattr(self, "classic_topbar"):
                self.classic_topbar.grid(row=0, column=0, sticky="ew", padx=18, pady=(12, 6))
            if hasattr(self, "pages_container"):
                self.pages_container.grid(row=1, column=0, sticky="nsew", padx=18, pady=(4, 16))
            if hasattr(self, "operate_refined_view"):
                self.operate_refined_view.grid_remove()
            if hasattr(self, "operate_classic_view"):
                self.operate_classic_view.grid(row=0, column=0, sticky="nsew")
            if hasattr(self, "inv_refined_cards"):
                self.inv_refined_cards.grid_remove()
            if hasattr(self, "inv_tree_wrap"):
                self.inv_tree_wrap.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
            if hasattr(self, "slims_19_cards"):
                self.slims_19_cards.grid_remove()
            if hasattr(self, "slims_19_box"):
                self.slims_19_box.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 12))
        else:
            if hasattr(self, "sidebar"):
                self.sidebar.grid_remove()
            if hasattr(self, "classic_topbar"):
                self.classic_topbar.grid_remove()
            if hasattr(self, "refined_header"):
                self.refined_header.grid(row=0, column=0, sticky="ew", padx=24, pady=(16, 10))
            if hasattr(self, "pages_container"):
                self.pages_container.grid(row=1, column=0, sticky="nsew", padx=24, pady=(4, 20))
            if hasattr(self, "operate_classic_view"):
                self.operate_classic_view.grid_remove()
            if hasattr(self, "operate_refined_view"):
                self.operate_refined_view.grid(row=0, column=0, sticky="nsew")
            if hasattr(self, "inv_tree_wrap"):
                self.inv_tree_wrap.grid_remove()
            if hasattr(self, "inv_refined_cards"):
                self.inv_refined_cards.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
            if hasattr(self, "slims_19_box"):
                self.slims_19_box.grid_remove()
            if hasattr(self, "slims_19_cards"):
                self.slims_19_cards.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 12))
        self._last_preview_fid = -1

    def _on_web_ui_mode_change(self, val: str):
        mode = "classic" if "Đầy đủ" in str(val or "") else "refined"
        self.web_ui_mode = mode
        self.app_ui_mode = mode
        self._apply_app_ui_mode()
        self._save_config()
        label = "Đầy đủ (Số liệu)" if mode == "classic" else "Tinh gọn (Sang trọng)"
        try:
            self.log_ai(f"[Dashboard] Đã chuyển chế độ giao diện App & Web sang: {label}")
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:4025)", __name__, exc_info=True)

    def save_drive_settings(self):
        self._save_config()
        if not hasattr(self, "drive_detail_lbl"):
            return
        if self.drive_sync_enabled and self.drive_webhook_url:
            msg = f"Đã lưu Drive Cache: tự tải sau {int(self.drive_idle_delay_sec)}s rảnh & xóa cache"
            self.drive_detail_lbl.configure(text=msg, text_color=C_EMERALD)
            self.log_ai(f"[Drive] {msg}")
        elif self.drive_webhook_url:
            self.drive_detail_lbl.configure(text="Đã lưu Webhook (đang tắt tự đồng bộ)", text_color=C_AMBER)
        else:
            self.drive_detail_lbl.configure(text="Chưa nhập URL Apps Script Webhook", text_color=C_AMBER)

    def test_drive_connection(self):
        self._save_config()
        url = getattr(self, "drive_webhook_url", "")
        token = getattr(self, "drive_webhook_token", "")
        if hasattr(self, "drive_detail_lbl"):
            self.drive_detail_lbl.configure(text="Đang kiểm tra kết nối Drive Webhook...", text_color=C_SKY)

        def _worker():
            res = dsync.test_drive_webhook(url, token=token, timeout=12.0)
            if res.get("ok"):
                fname = res.get("folder_name") or "Google Drive"
                msg = f"Kết nối Drive OK • Thư mục: {fname}"
                self.ui_q.put(("drive_detail", (msg, C_EMERALD)))
                self.log_ai(f"[OK] {msg}")
                du = getattr(self, "drive_uploader", None)
                if du is not None and self.drive_sync_enabled:
                    du._wake.set()
            else:
                err = str(res.get("error") or "Lỗi kết nối")
                self.ui_q.put(("drive_detail", (f"Lỗi: {err[:70]}", C_ROSE)))
                self.log_ai(f"[LỖI] Test Drive Webhook thất bại: {err}")

        try:
            from booksort.vision.slims_bg_worker import get_slims_bg_pool
            if not get_slims_bg_pool().submit_callable(_worker):
                threading.Thread(target=_worker, daemon=True).start()
        except Exception:
            threading.Thread(target=_worker, daemon=True).start()

    def _open_drive_script(self):
        p = dsync.APPS_SCRIPT_PATH
        if not os.path.isfile(p):
            messagebox.showwarning("Drive Script", f"Không tìm thấy file:\n{p}")
            return
        try:
            if hasattr(os, "startfile"):
                os.startfile(p)
            else:
                messagebox.showinfo("Drive Script", f"Mở file sau và dán lên script.google.com:\n{p}")
        except Exception:
            messagebox.showinfo("Drive Script", f"Mở file sau và dán lên script.google.com:\n{p}")

    def _save_servo_limits(self):
        s1c, s1o = int(round(self.s1_c.get())), int(round(self.s1_o.get()))
        s2c, s2o = int(round(self.s2_c.get())), int(round(self.s2_o.get()))
        sw_ms = int(getattr(self, "sweep_hold_ms", 380))
        d1 = min(2000, max(0, int(getattr(self, "sensor1_delay_ms", 0))))
        d2 = min(2000, max(0, int(getattr(self, "sensor2_delay_ms", 0))))
        self.sensor1_delay_ms = d1
        self.sensor2_delay_ms = d2
        self.config.update(
            servo1_close=s1c, servo1_open=s1o, servo2_close=s2c, servo2_open=s2o,
            sweep_hold_ms=sw_ms, sensor1_delay_ms=d1, sensor2_delay_ms=d2,
        )
        self._save_config()
        self.send_cmd(f"SET_LIMITS:{s1c},{s1o},{s2c},{s2o}")
        self.send_cmd(f"SWEEP_HOLD:{sw_ms}")
        self.send_cmd(f"SET_DELAYS:{d1},{d2}")
        self.log_esp(f"[ESP] Đã lưu Flash ESP32: S1({s1c},{s1o}) S2({s2c},{s2o}) | Giữ gạt={sw_ms}ms | Trễ CB=({d1},{d2})ms")

    def _save_sensor_delays(self):
        d1 = min(2000, max(0, int(getattr(self, "sensor1_delay_ms", 0))))
        d2 = min(2000, max(0, int(getattr(self, "sensor2_delay_ms", 0))))
        self.sensor1_delay_ms = d1
        self.sensor2_delay_ms = d2
        self.config.update(sensor1_delay_ms=d1, sensor2_delay_ms=d2)
        self._save_config()
        self.send_cmd(f"SET_DELAYS:{d1},{d2}")
        self.log_esp(f"[ESP] Đã lưu Flash trễ cảm biến: CB1={d1}ms, CB2={d2}ms")

    def _save_mode3_rules(self):
        for k, ent in self.m3_entries.items():
            self.custom_rules[k] = ent.get().strip()
        self._apply_custom_rules(self.custom_rules)
        self._save_config()
        self._update_bin_button_labels()
        self.log_ai("[Mode 3] Đã cập nhật quy tắc Mode 3!")

    def _apply_mode3_preset(self, preset: dict, label: str = ""):
        if hasattr(self, "m3_entries"):
            for k, ent in self.m3_entries.items():
                val = str((preset or {}).get(k, "") or "")
                ent.delete(0, "end")
                if val:
                    ent.insert(0, val)
        self.custom_rules.update({k: str((preset or {}).get(k, "") or "").strip() for k in ("bin1_name", "bin1_desc", "bin2_name", "bin2_desc", "bin3_name", "bin3_desc", "extra_prompt")})
        self._apply_custom_rules(self.custom_rules)
        self._save_config()
        self._update_bin_button_labels()
        self.log_ai(f"[Mode 3] Đã áp dụng mẫu quy tắc nhanh: {label or 'Mode 3'}")

    def _on_mode_rule_action(self):
        mk = getattr(self, "active_mode", "mode1")
        if mk == "mode4":
            self._switch_page("inventory")
        elif mk == "mode3":
            self._switch_page("ai")
            ep_ent = (getattr(self, "m3_entries", None) or {}).get("extra_prompt")
            if ep_ent is not None and hasattr(ep_ent, "_entry"):
                try:
                    ep_ent._entry.focus_set()
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:4142)", __name__, exc_info=True)

    def _refresh_mode_rule_bar(self):
        bar = getattr(self, "mode_rule_bar", None)
        lbl = getattr(self, "mode_rule_lbl", None)
        btn = getattr(self, "btn_mode_rule_act", None)
        btn_row = getattr(self, "_op_btn_row", None)
        if bar is None or lbl is None or btn_row is None:
            return
        mk = getattr(self, "active_mode", "mode1")
        if mk in ("mode5", "mode6"):
            if bar.winfo_manager():
                bar.pack_forget()
            return
        if mk == "mode1":
            txt = "Đang chạy: 1R = Lớp 10  •  2R = Lớp 11  •  PASS = Lớp 12  •  Khác & vật lạ = Đi lùi"
            act_txt = ""
        elif mk == "mode2":
            txt = "Đang chạy: 1R = Tự nhiên  •  2R = Xã hội  •  PASS = Truyện & Khác  •  Vật lạ = Đi lùi"
            act_txt = ""
        elif mk == "mode3":
            b = self.current_bins
            n1 = self._short_bin_name(b["1R"][0], "1R")
            n2 = self._short_bin_name(b["2R"][0], "2R")
            n3 = self._short_bin_name(b["PASS"][0], "PASS")
            ep = str((getattr(self, "custom_rules", None) or {}).get("extra_prompt") or "").strip()
            ep_part = f"  •  Lưu ý: {(ep[:42] + '…') if len(ep) > 43 else ep}" if ep else ""
            txt = f"Tùy chỉnh: 1R = {n1}  •  2R = {n2}  •  PASS = {n3}{ep_part}"
            act_txt = "Sửa quy tắc"
        elif mk == "mode4":
            inv = getattr(self, "inventory", None)
            tot_cnt = 0
            if inv is not None and isinstance(getattr(inv, "data", None), dict):
                tot_cnt = sum(sum(int(v or 0) for v in gmap.values()) for gmap in inv.data.values() if isinstance(gmap, dict))
            txt = f"Kiểm kê tự động: 10 → 1R  •  11 → 2R  •  12 & Khác → PASS   |   Đã đếm: {tot_cnt} cuốn"
            act_txt = "Mở bảng"
        else:
            txt, act_txt = "", ""
        lbl.configure(text=txt)
        if hasattr(self, "ref_rule_lbl"):
            try:
                self.ref_rule_lbl.configure(text=txt.replace("Đang chạy:", "Quy tắc:"))
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:4185)", __name__, exc_info=True)
        if btn is not None:
            if act_txt:
                btn.configure(text=act_txt)
                if not btn.winfo_manager():
                    btn.pack(side="right", padx=(4, 8), pady=4)
            elif btn.winfo_manager():
                btn.pack_forget()
        if not bar.winfo_manager():
            bar.pack(fill="x", padx=12, pady=(10, 0), before=getattr(self, "_op_manual_hdr", btn_row))

    def _refresh_mode5_ui(self):
        sr = getattr(self, "subject_rules", getattr(core, "DEFAULT_SUBJECT_RULES", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học", "bin3_subject": "Toán"}))
        s1 = sr.get("bin1_subject", "Vật Lí")
        s2 = sr.get("bin2_subject", "Hóa Học")
        s3 = sr.get("bin3_subject", "Toán")
        for w_name, val in (("m5_op_b1", s1), ("m5_op_b2", s2), ("m5_op_b3", s3), ("m5_ai_b1", s1), ("m5_ai_b2", s2), ("m5_ai_b3", s3)):
            w = getattr(self, w_name, None)
            if w is not None and w.get() != val:
                w.set(val)
        qb = getattr(self, "m5_quick_bar", None)
        btn_row = getattr(self, "_op_btn_row", None)
        if qb is not None and btn_row is not None:
            if getattr(self, "active_mode", "mode1") == "mode5":
                if not qb.winfo_manager():
                    qb.pack(fill="x", padx=12, pady=(10, 0), before=getattr(self, "_op_manual_hdr", btn_row))
            else:
                if qb.winfo_manager():
                    qb.pack_forget()
        m5_card = getattr(self, "_m5_ai_card", None)
        if m5_card is not None:
            if getattr(self, "active_mode", "mode1") == "mode5":
                m5_card.grid()
            else:
                m5_card.grid_remove()
        if hasattr(self, "_refresh_mode_rule_bar"):
            self._refresh_mode_rule_bar()

    def _on_m5_subject_changed(self, slot: str, val: str):
        cur = (
            core.normalize_subject_rules(getattr(self, "subject_rules", None))
            if hasattr(core, "normalize_subject_rules")
            else dict(getattr(self, "subject_rules", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học", "bin3_subject": "Toán"}))
        )
        other_tok = getattr(core, "SUBJECT_MODE_PASS_OTHER", "Các môn khác")
        old_val = cur.get(slot)
        nxt = dict(cur)
        nxt[slot] = val
        if val != other_tok:
            for k in ("bin1_subject", "bin2_subject", "bin3_subject"):
                if k != slot and nxt.get(k) == val:
                    if old_val and old_val != val and not (k in ("bin1_subject", "bin2_subject") and old_val == other_tok):
                        nxt[k] = old_val
                    else:
                        used = {nxt.get(x) for x in ("bin1_subject", "bin2_subject", "bin3_subject") if x != k}
                        fb = next(
                            (c for c in ("Vật Lí", "Hóa Học", "Toán", "Ngữ Văn", "Tiếng Anh", "Sinh Học", "Lịch Sử", "Địa Lí") if c not in used),
                            other_tok if k == "bin3_subject" else "Vật Lí",
                        )
                        nxt[k] = fb
        sr = self._apply_subject_rules(nxt)
        self._save_config()
        self._update_bin_button_labels()
        self._refresh_mode5_ui()
        threading.Thread(target=self._retrain_ml, daemon=True).start()
        self.log_ai(f"[Mode 5] 1R: {sr['bin1_subject']} | 2R: {sr['bin2_subject']} | PASS: {sr['bin3_subject']} | Khác: Đi lùi")

    def _save_mode5_rules(self):
        b1 = self.m5_ai_b1.get().strip() if hasattr(self, "m5_ai_b1") else "Vật Lí"
        b2 = self.m5_ai_b2.get().strip() if hasattr(self, "m5_ai_b2") else "Hóa Học"
        b3 = self.m5_ai_b3.get().strip() if hasattr(self, "m5_ai_b3") else "Toán"
        sr = self._apply_subject_rules({"bin1_subject": b1, "bin2_subject": b2, "bin3_subject": b3})
        self._save_config()
        self._update_bin_button_labels()
        self._refresh_mode5_ui()
        threading.Thread(target=self._retrain_ml, daemon=True).start()
        self.log_ai(f"[Mode 5] Đã lưu: 1R={sr['bin1_subject']} | 2R={sr['bin2_subject']} | PASS={sr['bin3_subject']} | Khác=Đi lùi")

    def _refresh_mode6_ui(self):
        with getattr(self, "_quota_lock", nullcontext()):
            cr = (
                core.normalize_class_quota_rules(getattr(self, "class_rules", None))
                if hasattr(core, "normalize_class_quota_rules")
                else copy.deepcopy(getattr(core, "DEFAULT_CLASS_QUOTA_RULES", {}))
            )
        ac = cr.get("active_class", "10/1")
        cls_map = cr.get("classes", {})
        cls_names = list(cls_map.keys()) or ["10/1"]
        cc = cls_map.get(ac, {})
        dm = (cr.get("done") or {}).get(ac, {})
        s1, t1 = cc.get("bin1_subject", "Vật Lí"), int(cc.get("bin1_target", 3) or 0)
        s2, t2 = cc.get("bin2_subject", "Hóa Học"), int(cc.get("bin2_target", 4) or 0)
        s3, t3 = cc.get("bin3_subject", "Toán"), int(cc.get("bin3_target", 6) or 0)
        d1, d2, d3 = int(dm.get(s1, 0) or 0), int(dm.get(s2, 0) or 0), int(dm.get(s3, 0) or 0)

        for menu_name in ("m6_op_cls", "m6_ai_cls"):
            m = getattr(self, menu_name, None)
            if m is not None:
                m.configure(values=cls_names)
                if m.get() != ac:
                    m.set(ac)

        sum_lbl = getattr(self, "m6_op_summary_lbl", None)
        if sum_lbl is not None:
            bc = cr.get("bin_classes") or {}
            c1 = bc.get("1R") or ac
            c2 = bc.get("2R") or ac
            c3 = bc.get("PASS") or ac
            td1, tt1, _ = core._class_quota_totals(cr, c1) if hasattr(core, "_class_quota_totals") else (0, 0, "")
            td2, tt2, _ = core._class_quota_totals(cr, c2) if hasattr(core, "_class_quota_totals") else (0, 0, "")
            td3, tt3, _ = core._class_quota_totals(cr, c3) if hasattr(core, "_class_quota_totals") else (0, 0, "")
            sum_lbl.configure(
                text=f"Tự động 3 lớp:  1R → {c1} ({td1}/{tt1})  •  2R → {c2} ({td2}/{tt2})  •  PASS → {c3} ({td3}/{tt3})  •  Đủ hết→Lùi"
            )

        prog_lbl = getattr(self, "m6_ai_progress_lbl", None)
        if prog_lbl is not None:
            tot_d = d1 + d2 + d3
            tot_t = t1 + t2 + t3
            prog_lbl.configure(
                text=f"Tiến độ lớp {ac} (Khối {cc.get('grade') or '?'}): {s1} {d1}/{t1}  •  {s2} {d2}/{t2}  •  {s3} {d3}/{t3}   |   Tổng: {tot_d}/{tot_t} cuốn"
            )

        for w_name, val in (("m6_ai_b1", s1), ("m6_ai_b2", s2), ("m6_ai_b3", s3)):
            w = getattr(self, w_name, None)
            if w is not None and w.get() != val:
                w.set(val)
        for e_name, val in (("m6_ai_t1", t1), ("m6_ai_t2", t2), ("m6_ai_t3", t3)):
            e = getattr(self, e_name, None)
            if e is not None:
                root = getattr(self, "root", None)
                focused = root.focus_get() if root is not None else None
                inner = getattr(e, "_entry", e)
                if focused is None or focused not in (e, inner):
                    if e.get().strip() != str(val):
                        e.delete(0, "end")
                        e.insert(0, str(val))
        sw = getattr(self, "m6_strict_grade_sw", None)
        if sw is not None:
            if cr.get("strict_grade", True):
                sw.select()
            else:
                sw.deselect()

        tree = getattr(self, "m6_tree", None)
        if tree is not None:
            for item in tree.get_children():
                tree.delete(item)
            for cname, cfg in cls_map.items():
                cdm = (cr.get("done") or {}).get(cname, {})
                cs1, ct1 = cfg["bin1_subject"], int(cfg["bin1_target"])
                cs2, ct2 = cfg["bin2_subject"], int(cfg["bin2_target"])
                cs3, ct3 = cfg["bin3_subject"], int(cfg["bin3_target"])
                cd1, cd2, cd3 = int(cdm.get(cs1, 0) or 0), int(cdm.get(cs2, 0) or 0), int(cdm.get(cs3, 0) or 0)
                c_label = f"{cname} *" if cname == ac else cname
                tree.insert("", "end", iid=cname, values=(
                    c_label, cfg.get("grade") or "-",
                    f"{cs1} ({cd1}/{ct1})", f"{cs2} ({cd2}/{ct2})", f"{cs3} ({cd3}/{ct3})",
                    f"{cd1 + cd2 + cd3}/{ct1 + ct2 + ct3}",
                ))
            if tree.exists(ac):
                try:
                    tree.selection_set(ac)
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:4348)", __name__, exc_info=True)

        qb6 = getattr(self, "m6_quick_bar", None)
        btn_row = getattr(self, "_op_btn_row", None)
        if qb6 is not None and btn_row is not None:
            if getattr(self, "active_mode", "mode1") == "mode6":
                if not qb6.winfo_manager():
                    qb6.pack(fill="x", padx=12, pady=(10, 0), before=getattr(self, "_op_manual_hdr", btn_row))
            else:
                if qb6.winfo_manager():
                    qb6.pack_forget()
        m5_card = getattr(self, "_m5_ai_card", None)
        if m5_card is not None:
            if getattr(self, "active_mode", "mode1") == "mode5":
                m5_card.grid()
            else:
                m5_card.grid_remove()
        if hasattr(self, "_refresh_mode_rule_bar"):
            self._refresh_mode_rule_bar()

    def _on_m6_class_changed(self, class_name: str):
        with getattr(self, "_quota_lock", nullcontext()):
            cr = core.normalize_class_quota_rules(getattr(self, "class_rules", None))
            cname = str(class_name or "").strip().rstrip(" *")
            if cname in cr["classes"]:
                cr["active_class"] = cname
            self._apply_class_rules(cr)
        self._save_config()
        self._update_bin_button_labels()
        self._refresh_mode6_ui()
        threading.Thread(target=self._retrain_ml, daemon=True).start()
        cc = cr["classes"][cr["active_class"]]
        self.log_ai(
            f"[Mode 6] Chuyển lớp {cr['active_class']}: 1R={cc['bin1_subject']} ({cc['bin1_target']}) | "
            f"2R={cc['bin2_subject']} ({cc['bin2_target']}) | PASS={cc['bin3_subject']} ({cc['bin3_target']})"
        )

    def _on_m6_tree_select(self, _event=None):
        tree = getattr(self, "m6_tree", None)
        if tree is None:
            return
        sel = tree.selection()
        if sel:
            self._on_m6_class_changed(sel[0])

    def _save_mode6_rules(self):
        def _parse_qty(ent, fb):
            try:
                return max(0, min(9999, int(float(ent.get().strip()))))
            except Exception:
                return fb
        with getattr(self, "_quota_lock", nullcontext()):
            cr = core.normalize_class_quota_rules(getattr(self, "class_rules", None))
            ac = self.m6_ai_cls.get().strip() if hasattr(self, "m6_ai_cls") else cr["active_class"]
            if ac not in cr["classes"]:
                ac = cr["active_class"]
            b1 = self.m6_ai_b1.get().strip() if hasattr(self, "m6_ai_b1") else "Vật Lí"
            b2 = self.m6_ai_b2.get().strip() if hasattr(self, "m6_ai_b2") else "Hóa Học"
            b3 = self.m6_ai_b3.get().strip() if hasattr(self, "m6_ai_b3") else "Toán"
            t1 = _parse_qty(getattr(self, "m6_ai_t1", None), cr["classes"][ac]["bin1_target"])
            t2 = _parse_qty(getattr(self, "m6_ai_t2", None), cr["classes"][ac]["bin2_target"])
            t3 = _parse_qty(getattr(self, "m6_ai_t3", None), cr["classes"][ac]["bin3_target"])
            cr["active_class"] = ac
            cr["strict_grade"] = bool(self.m6_strict_grade_sw.get()) if hasattr(self, "m6_strict_grade_sw") else True
            cr["is_sample_template"] = False
            cr["classes"][ac] = {
                "grade": core.parse_class_grade(ac) or cr["classes"][ac].get("grade", ""),
                "bin1_subject": b1, "bin1_target": t1,
                "bin2_subject": b2, "bin2_target": t2,
                "bin3_subject": b3, "bin3_target": t3,
            }
            norm_cr = self._apply_class_rules(cr)
        self._save_config()
        self._update_bin_button_labels()
        self._refresh_mode6_ui()
        threading.Thread(target=self._retrain_ml, daemon=True).start()
        cc = norm_cr["classes"][norm_cr["active_class"]]
        self.log_ai(
            f"[Mode 6] Đã lưu lớp {norm_cr['active_class']}: 1R={cc['bin1_subject']}({cc['bin1_target']}) | "
            f"2R={cc['bin2_subject']}({cc['bin2_target']}) | PASS={cc['bin3_subject']}({cc['bin3_target']})"
        )

    def _add_m6_class(self):
        ent = getattr(self, "m6_new_cls_entry", None)
        cname = ent.get().strip()[:32] if ent is not None else ""
        if not cname:
            self.log_ai("[Mode 6] Vui lòng nhập tên lớp mới (VD: 10/4, 11/1...)")
            return
        with getattr(self, "_quota_lock", nullcontext()):
            cr = core.normalize_class_quota_rules(getattr(self, "class_rules", None))
            cur_cc = cr["classes"].get(cr["active_class"], {})
            if cname not in cr["classes"]:
                cr["classes"][cname] = {
                    "grade": core.parse_class_grade(cname),
                    "bin1_subject": cur_cc.get("bin1_subject", "Vật Lí"), "bin1_target": int(cur_cc.get("bin1_target", 3)),
                    "bin2_subject": cur_cc.get("bin2_subject", "Hóa Học"), "bin2_target": int(cur_cc.get("bin2_target", 4)),
                    "bin3_subject": cur_cc.get("bin3_subject", "Toán"), "bin3_target": int(cur_cc.get("bin3_target", 6)),
                }
                cr["done"][cname] = {}
            cr["active_class"] = cname
            cr["is_sample_template"] = False
            self._apply_class_rules(cr)
        if ent is not None:
            ent.delete(0, "end")
        self._save_config()
        self._update_bin_button_labels()
        self._refresh_mode6_ui()
        self.log_ai(f"[Mode 6] Đã thêm & chuyển sang lớp {cname}")

    def _delete_m6_class(self):
        with getattr(self, "_quota_lock", nullcontext()):
            cr = core.normalize_class_quota_rules(getattr(self, "class_rules", None))
            if len(cr["classes"]) <= 1:
                self.log_ai("[Mode 6] Cần giữ lại ít nhất 1 lớp trong bảng định mức")
                return
            ac = cr["active_class"]
            cr["classes"].pop(ac, None)
            cr["done"].pop(ac, None)
            cr["active_class"] = next(iter(cr["classes"]))
            cr["is_sample_template"] = False
            norm_cr = self._apply_class_rules(cr)
        self._save_config()
        self._update_bin_button_labels()
        self._refresh_mode6_ui()
        self.log_ai(f"[Mode 6] Đã xóa lớp {ac}, chuyển sang lớp {norm_cr['active_class']}")

    def _reset_m6_active_done(self):
        with getattr(self, "_quota_lock", nullcontext()):
            cr = core.normalize_class_quota_rules(getattr(self, "class_rules", None))
            for cname, cc in cr["classes"].items():
                cr["done"][cname] = {
                    cc["bin1_subject"]: 0,
                    cc["bin2_subject"]: 0,
                    cc["bin3_subject"]: 0,
                }
            self._apply_class_rules(cr)
        self._save_config()
        self._update_bin_button_labels()
        self._refresh_mode6_ui()
        self.log_ai("[Mode 6] Đã đặt lại tiến độ cả 3 lớp về 0 cuốn")

    def _export_m6_csv(self):
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")], initialfile="dinh_muc_chia_lop_mode6.csv")
        if not path:
            return
        with getattr(self, "_quota_lock", nullcontext()):
            cr_snap = copy.deepcopy(getattr(self, "class_rules", None))
        core.export_class_rules_csv(cr_snap, path)
        messagebox.showinfo("Xuất CSV Mode 6", f"Đã xuất bảng định mức theo lớp tại:\n{path}")

    def _import_m6_csv(self):
        path = filedialog.askopenfilename(filetypes=[("CSV", "*.csv")])
        if not path:
            return
        try:
            with getattr(self, "_quota_lock", nullcontext()):
                imp = core.import_class_rules_csv(path, existing_rules=getattr(self, "class_rules", None))
                self._apply_class_rules(imp)
            self._save_config()
            self._update_bin_button_labels()
            self._refresh_mode6_ui()
            self.log_ai(f"[Mode 6] Đã nhập CSV định mức ({len(imp['classes'])} lớp)")
        except Exception as e:
            messagebox.showerror("Lỗi nhập CSV", str(e))

    def _add_manual_sample(self):
        txt = self.manual_entry.get().strip()
        if not txt:
            return
        code = self._parse_manual_bin_code(self.manual_bin_menu.get())
        mk = getattr(self, "active_mode", "mode1")
        self.store.add(txt, code, src="user", mode_key=mk)
        try:
            ldb.get_db().upsert_learned(txt, code, source="user", mode_key=mk)
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:4515)", __name__, exc_info=True)
        self.manual_entry.delete(0, "end")
        self.log_ai(f"[Dạy mẫu] Đã dạy mẫu ({mk.upper()}): '{txt}' -> {code}")
        threading.Thread(target=self._retrain_ml, daemon=True).start()

    def seed_cover_sample(self, img_bgr, title: str, bin_code: str, mode_key: str = None, db=None, scans_dir: str = None) -> dict:
        """Nạp trực tiếp 1 mẫu ảnh bìa + nhãn vào Bộ nhớ Thị giác, LearnStore và SQLite."""
        clean_t = str(title or "").strip()
        if not clean_t or img_bgr is None or getattr(img_bgr, "size", 0) == 0:
            return {"ok": False, "error": "Thiếu tên sách hoặc ảnh bìa hợp lệ"}
        code = bin_code if bin_code in ("1R", "2R", "PASS") else "PASS"
        mk = str(mode_key or getattr(self, "active_mode", "mode1") or "mode1").strip().lower()
        target_scans = scans_dir or getattr(core, "SCANS_DIR", os.path.join(core.BASE_DIR, "scans"))
        os.makedirs(target_scans, exist_ok=True)
        import uuid as _uuid_seed
        fname = f"seed_{int(time.time() * 1000)}_{_uuid_seed.uuid4().hex[:6]}.jpg"
        abs_p = os.path.join(target_scans, fname)
        rel_p = f"scans/{fname}"
        ok_enc, jbuf = cv2.imencode(".jpg", img_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        if not ok_enc:
            return {"ok": False, "error": "Không mã hóa được ảnh JPEG"}
        with open(abs_p, "wb") as fh:
            fh.write(jbuf.tobytes())

        tight = core.VisualCoverBank.extract_tight_book_crop(img_bgr, scan_zone="full")
        if tight is None and min(img_bgr.shape[:2]) >= 110:
            tight = img_bgr
        vis_ok = False
        cb = getattr(self, "cover_bank", None)
        if cb is not None and tight is not None:
            vis_ok = bool(cb.add_cover(tight, clean_t, conf=0.99, scan_path=rel_p))
        if hasattr(self, "_store_vision_cache") and tight is not None:
            try:
                self._store_vision_cache(tight, code, clean_t, "Mẫu bìa đã nạp", 0.99, mode=mk)
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:4549)", __name__, exc_info=True)
        store = getattr(self, "store", None)
        if store is not None and hasattr(store, "add"):
            store.add(clean_t, code, src="user", mode_key=mk)
        target_db = db
        if target_db is None and os.environ.get("BOOKSORT_DISABLE_REAL_DB_LOG") != "1":
            try:
                target_db = ldb.get_db()
            except Exception:
                target_db = None
        if target_db is not None:
            try:
                target_db.upsert_learned(clean_t, code, source="user", mode_key=mk)
                subj, gr = core.detect_subject_and_grade(clean_t)
                target_db.ensure_seed_book({
                    "title": clean_t,
                    "subject": subj,
                    "grade": gr,
                    "default_bin": code,
                    "source": "seed_cover",
                    "cover_image": rel_p,
                    "total_copies": 1,
                    "available_copies": 1,
                })
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:4574)", __name__, exc_info=True)
        if hasattr(self, "_retrain_ml") and getattr(self, "ml", None) is not None and getattr(self, "store", None) is not None:
            threading.Thread(target=self._retrain_ml, daemon=True).start()
        return {"ok": True, "title": clean_t, "bin": code, "mode_key": mk, "image_path": rel_p, "visual_added": vis_ok}

    def _seed_cover_from_file(self):
        txt = self.manual_entry.get().strip() if hasattr(self, "manual_entry") else ""
        if not txt:
            messagebox.showwarning("Nạp mẫu bìa", "Vui lòng nhập Tên sách vào ô phía trên trước khi chọn ảnh bìa.")
            return
        fp = filedialog.askopenfilename(
            title="Chọn ảnh bìa sách cần nạp mẫu",
            filetypes=[("Ảnh bìa", "*.jpg *.jpeg *.png *.webp *.bmp")],
        )
        if not fp:
            return
        try:
            raw = np.fromfile(fp, dtype=np.uint8)
            im = cv2.imdecode(raw, cv2.IMREAD_COLOR)
        except Exception:
            im = None
        if im is None or getattr(im, "size", 0) == 0:
            messagebox.showerror("Nạp mẫu bìa", "Không đọc được tệp ảnh đã chọn.")
            return
        code = self._parse_manual_bin_code(self.manual_bin_menu.get())
        res = self.seed_cover_sample(im, txt, code, mode_key=getattr(self, "active_mode", "mode1"))
        if res.get("ok"):
            self.manual_entry.delete(0, "end")
            self.log_ai(f"[Seed Cover] Đã nạp mẫu bìa từ tệp '{txt}' -> {code} (ORB={'OK' if res.get('visual_added') else 'nhỏ'})")
            messagebox.showinfo("Nạp mẫu bìa", f"Đã nạp thành công mẫu bìa:\n{txt} -> {code}")
        else:
            messagebox.showerror("Nạp mẫu bìa", res.get("error", "Không nạp được mẫu bìa"))

    def _seed_cover_from_camera(self):
        txt = self.manual_entry.get().strip() if hasattr(self, "manual_entry") else ""
        if not txt:
            messagebox.showwarning("Chụp bìa từ Camera", "Vui lòng nhập Tên sách vào ô phía trên trước khi chụp mẫu.")
            return
        frame, _ = self._get_frame()
        if frame is None or getattr(frame, "size", 0) == 0:
            messagebox.showwarning("Chụp bìa từ Camera", "Camera chưa sẵn sàng hoặc chưa có khung hình.")
            return
        sz = getattr(self, "scan_zone", "full")
        zf = float(getattr(self, "scan_zone_frac", 0.52))
        tight = core.VisualCoverBank.extract_tight_book_crop(frame, scan_zone=sz, zone_frac=zf)
        if tight is None:
            zx, zy, zw, zh = core.get_scan_zone_rect(frame, sz, zf)
            tight = frame[zy:zy + zh, zx:zx + zw] if sz in ("bottom", "top", "left", "right") else frame
        code = self._parse_manual_bin_code(self.manual_bin_menu.get())
        res = self.seed_cover_sample(tight, txt, code, mode_key=getattr(self, "active_mode", "mode1"))
        if res.get("ok"):
            self.manual_entry.delete(0, "end")
            self.log_ai(f"[Seed Cover] Đã chụp & nạp mẫu bìa '{txt}' -> {code} (ORB={'OK' if res.get('visual_added') else 'nhỏ'})")
            messagebox.showinfo("Nạp mẫu bìa", f"Đã chụp & nạp mẫu bìa:\n{txt} -> {code}")
        else:
            messagebox.showerror("Chụp bìa từ Camera", res.get("error", "Không nạp được mẫu bìa"))

    # ============================ LOGS ============================
    def _init_log_tags(self):
        tb = getattr(getattr(self, "log_box", None), "_textbox", None)
        if tb is None:
            return
        try:
            # Tk Text widget chỉ nhận spacing1/spacing3; lmargin1/lmargin2 là tùy chọn của tag_config
            tb.configure(spacing1=2, spacing3=4)
            for tag_n, kw in {
                "ts": {"foreground": "#8AA0C0", "font": ("Consolas", 10), "lmargin1": 4, "lmargin2": 14},
                "b_1r": {"foreground": "#38BDF8", "font": ("Segoe UI", 10, "bold")},
                "b_2r": {"foreground": "#FBBF24", "font": ("Segoe UI", 10, "bold")},
                "b_pass": {"foreground": "#34D399", "font": ("Segoe UI", 10, "bold")},
                "b_rej": {"foreground": "#FB7185", "font": ("Segoe UI", 10, "bold")},
                "b_err": {"foreground": "#F43F5E", "font": ("Segoe UI", 10, "bold")},
                "b_warn": {"foreground": "#F59E0B", "font": ("Segoe UI", 10, "bold")},
                "b_ok": {"foreground": "#10B981", "font": ("Segoe UI", 10, "bold")},
                "b_hw": {"foreground": "#818CF8", "font": ("Segoe UI", 10, "bold")},
                "b_sys": {"foreground": "#A9BBD6", "font": ("Segoe UI", 10, "bold")},
                "msg_bold": {"foreground": C_TEXT, "font": ("Segoe UI", 11, "bold"), "lmargin1": 4, "lmargin2": 14},
                "msg_norm": {"foreground": "#DCE6F5", "font": ("Consolas", 10), "lmargin1": 4, "lmargin2": 14},
                "msg_dim": {"foreground": "#A9BBD6", "font": ("Segoe UI", 10), "lmargin1": 4, "lmargin2": 14},
            }.items():
                tb.tag_config(tag_n, **kw)
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:4656)", __name__, exc_info=True)

    def log_ai(self, msg):
        self.ui_q.put(("log", ("ai", f"{time.strftime('%H:%M:%S')}  {msg}")))

    def log_esp(self, msg):
        self.ui_q.put(("log", ("esp", f"{time.strftime('%H:%M:%S')}  {msg}")))
        try:
            log_path = os.path.join(core.BASE_DIR, "esp_serial.log")
            with _ESP_LOG_LOCK:
                try:
                    if os.path.exists(log_path) and os.path.getsize(log_path) >= _ESP_LOG_MAX_BYTES:
                        os.replace(log_path, log_path + ".1")
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:4670)", __name__, exc_info=True)
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}\n")
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:4674)", __name__, exc_info=True)

    def _on_log_tab_changed(self, val):
        alias = {
            "AI Python": "Sách",
            "Kết quả": "Sách",
            "ESP32": "Băng tải",
            "Phần cứng": "Băng tải",
        }
        self._active_log_tab = alias.get(val, val)
        self._render_log_box(force_scroll=True)

    def _toggle_log_detail(self):
        self._log_detail_mode = not getattr(self, "_log_detail_mode", False)
        btn = getattr(self, "btn_log_detail", None)
        if btn is not None:
            if self._log_detail_mode:
                btn.configure(text="Kỹ thuật", fg_color="#1D3556", hover_color=C_INDIGO, text_color="#C7D2FE")
            else:
                btn.configure(text="Dễ hiểu", fg_color="#0D2E26", hover_color="#16413C", text_color="#6EE7B7")
        self._render_log_box(force_scroll=True)

    def _filtered_log_events(self):
        events = (getattr(self, "_log_buf", None) or {}).get("events") or []
        tab = getattr(self, "_active_log_tab", "Tất cả")
        detail_mode = bool(getattr(self, "_log_detail_mode", False))
        out = []
        for e in events:
            if not detail_mode and not e.get("show_in_friendly", True):
                continue
            cat = e.get("category", "sys")
            src = e.get("source", "ai")
            if tab in ("Sách", "Kết quả") and cat != "scan":
                continue
            if tab in ("Băng tải", "Phần cứng") and not (cat == "hw" or src == "esp"):
                continue
            if tab == "Cảnh báo" and cat != "warn":
                continue
            out.append(e)
        return out

    def _copy_log(self):
        shown = self._filtered_log_events()
        detail_mode = bool(getattr(self, "_log_detail_mode", False))
        lines = []
        for e in shown[-150:]:
            cnt_s = f" (x{e['count']})" if e.get("count", 1) > 1 else ""
            if detail_mode:
                lines.append(f"{e['ts']}  {e['raw']}{cnt_s}")
            else:
                det_s = f" ({e['detail']})" if e.get("detail") else ""
                lbl = e.get("pill_label") or e.get("badge", "").strip("[]")
                lines.append(f"{e['ts']}  [{lbl}] {e['title']}{cnt_s}{det_s}")
        txt = "\n".join(lines) or "(Nhật ký trống)"
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(txt)
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:4732)", __name__, exc_info=True)

    def _clear_log(self):
        buf = getattr(self, "_log_buf", None)
        if isinstance(buf, dict):
            buf.setdefault("ai", []).clear()
            buf.setdefault("esp", []).clear()
            buf.setdefault("events", []).clear()
        self._render_log_box(force_scroll=True)

    def _render_log_cards(self, shown):
        cards_frame = getattr(self, "log_cards_frame", None)
        if cards_frame is None:
            return
        for child in list(cards_frame.winfo_children()):
            try:
                child.destroy()
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:4750)", __name__, exc_info=True)
        try:
            cards_frame._parent_canvas.yview_moveto(0.0)
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:4754)", __name__, exc_info=True)

        fonts = getattr(self, "_log_card_fonts", None)
        if not isinstance(fonts, dict):
            fonts = {
                "pill": ctk.CTkFont("Segoe UI", 10, "bold"),
                "cnt": ctk.CTkFont("Segoe UI", 9, "bold"),
                "ts": ctk.CTkFont("Segoe UI", 10),
                "title": ctk.CTkFont("Segoe UI", 11, "bold"),
                "detail": ctk.CTkFont("Segoe UI", 10),
            }
            self._log_card_fonts = fonts

        try:
            cur_w = int(cards_frame.winfo_width() or 0)
        except Exception:
            cur_w = 0
        wrap_w = max(240, min(330, cur_w - 64)) if cur_w > 180 else 260

        if not shown:
            empty_card = ctk.CTkFrame(
                cards_frame, fg_color="#0E182A", border_width=1, border_color=C_BORDER, corner_radius=11,
            )
            empty_card.pack(fill="x", padx=2, pady=4)
            ctk.CTkLabel(
                empty_card, text="Sẵn sàng hoạt động", font=fonts["title"], text_color="#DCE6F5",
                anchor="w", justify="left", wraplength=wrap_w,
            ).pack(fill="x", padx=12, pady=(10, 2))
            ctk.CTkLabel(
                empty_card, text="Đặt sách lên băng tải hoặc nhấn Space để quét thử.",
                font=fonts["detail"], text_color="#A9BBD6", anchor="w", justify="left", wraplength=wrap_w,
            ).pack(fill="x", padx=12, pady=(0, 10))
            return

        recent = list(reversed(shown[-25:]))
        for e in recent:
            card = ctk.CTkFrame(
                cards_frame, fg_color="#101A2C", border_width=1, border_color=C_BORDER, corner_radius=11,
            )
            card.pack(fill="x", padx=2, pady=(0, 6))

            ctk.CTkFrame(
                card, width=3, corner_radius=2, fg_color=e.get("accent", "#8AA0C0"),
            ).pack(side="left", fill="y", padx=(6, 0), pady=7)

            body_fr = ctk.CTkFrame(card, fg_color="transparent")
            body_fr.pack(side="left", fill="both", expand=True, padx=(8, 10), pady=7)

            meta_row = ctk.CTkFrame(body_fr, fg_color="transparent")
            meta_row.pack(fill="x")
            ctk.CTkLabel(
                meta_row,
                text=e.get("pill_label") or e.get("badge", "").strip("[]") or "Hệ thống",
                fg_color=e.get("pill_bg", C_BORDER),
                text_color=e.get("pill_fg", "#D3DEF0"),
                corner_radius=6, padx=7, pady=1, font=fonts["pill"],
            ).pack(side="left")

            cnt_v = int(e.get("count", 1) or 1)
            if cnt_v > 1:
                ctk.CTkLabel(
                    meta_row, text=f"x{cnt_v}", fg_color="#22375A", text_color="#D3DEF0",
                    corner_radius=6, padx=6, pady=1, font=fonts["cnt"],
                ).pack(side="left", padx=(6, 0))

            ctk.CTkLabel(
                meta_row, text=e.get("ts", ""), text_color="#8AA0C0", font=fonts["ts"],
            ).pack(side="right")

            ctk.CTkLabel(
                body_fr, text=e.get("title", ""), font=fonts["title"], text_color=C_TEXT,
                anchor="w", justify="left", wraplength=wrap_w,
            ).pack(fill="x", pady=(4, 0))

            if e.get("detail"):
                ctk.CTkLabel(
                    body_fr, text=e["detail"], font=fonts["detail"], text_color="#A9BBD6",
                    anchor="w", justify="left", wraplength=wrap_w,
                ).pack(fill="x", pady=(2, 0))

        if len(shown) > 25:
            ctk.CTkLabel(
                cards_frame,
                text=f"Hiển thị 25 hoạt động mới nhất (tổng {len(shown)}) — bật Kỹ thuật để xem toàn bộ",
                font=fonts["detail"], text_color="#8AA0C0", anchor="center", wraplength=wrap_w,
            ).pack(fill="x", padx=6, pady=(2, 6))

    def _render_log_box(self, force_scroll: bool = False):
        shown = self._filtered_log_events()
        cnt_lbl = getattr(self, "log_count_lbl", None)
        if cnt_lbl is not None:
            cnt_lbl.configure(text=f"({len(shown)})")

        detail_mode = bool(getattr(self, "_log_detail_mode", False))
        cards = getattr(self, "log_cards_frame", None)
        lb = getattr(self, "log_box", None)

        if not detail_mode and cards is not None:
            if lb is not None:
                lb.grid_remove()
            cards.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 12))
            self._render_log_cards(shown)
            return

        if cards is not None:
            cards.grid_remove()
        if lb is None:
            return
        lb.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 12))

        tb = getattr(lb, "_textbox", None)
        at_bottom = True
        if tb is not None and not force_scroll:
            try:
                _, y1 = tb.yview()
                at_bottom = (y1 >= 0.96)
            except Exception:
                at_bottom = True

        lb.configure(state="normal")
        lb.delete("1.0", "end")
        if not shown:
            empty_msg = "Chưa có hoạt động nào. Bấm 'Chạy băng tải' hoặc nhấn phím Space để quét thử sách."
            if tb is not None:
                tb.insert("end", empty_msg, ("msg_dim",))
            else:
                lb.insert("end", empty_msg)
            lb.configure(state="disabled")
            return

        slice_ev = shown[-150:]
        for idx, e in enumerate(slice_ev):
            if idx > 0:
                if tb is not None:
                    tb.insert("end", "\n")
                else:
                    lb.insert("end", "\n")
            cnt_s = f" (x{e['count']})" if e.get("count", 1) > 1 else ""
            if tb is not None:
                tb.insert("end", f"{e['ts']} ", ("ts",))
                tb.insert("end", f"{e['badge']} ", (e.get("badge_tag", "b_sys"),))
                body_txt = f"{e['raw']}{cnt_s}" if detail_mode else f"{e['title']}{cnt_s}"
                body_tag = "msg_bold" if (not detail_mode and e.get("category") in ("scan", "warn")) else "msg_norm"
                tb.insert("end", body_txt, (body_tag,))
                if not detail_mode and e.get("detail"):
                    tb.insert("end", f"\n    {e['detail']}", ("msg_dim",))
            else:
                body_txt = e["raw"] if detail_mode else e["title"]
                det_s = f"\n    {e['detail']}" if (not detail_mode and e.get("detail")) else ""
                lb.insert("end", f"{e['ts']} {e['badge']} {body_txt}{cnt_s}{det_s}")
        if at_bottom or force_scroll:
            lb.see("end")
        lb.configure(state="disabled")

    # ============================ POLL UI (THREAD-SAFE) ============================
    def _poll_ui(self):
        if getattr(self, "_closing", False):
            return
        need_log_render = False
        dirty_result = dirty_stats = dirty_inventory = False
        # Drain telemetry in order. Only repaint the final visible snapshot in this batch.
        def paint_latest():
            nonlocal dirty_result
            if dirty_result:
                dirty_result = False
                if self._review_pinned:
                    self._render_refined_recent_list()
                    self._follow_latest.configure(text="Về #" + str(self._latest_result["id"]))
                else:
                    self._display_result(self._latest_result)

        paint_deadline = time.perf_counter() + .012
        try:
            for _ in range(128):
                if getattr(self, "_closing", False):
                    break
                if time.perf_counter() > paint_deadline:
                    break
                kind, payload = self.ui_q.get_nowait()
                if dirty_result and kind in ("call", "badge"):
                    paint_latest()
                if kind == "route_outcome":
                    self._station_outcome(payload)
                elif kind == "station_reset":
                    self._expire_station_routes(payload, reset=True)
                elif kind == "station_motion":
                    motion, stamp, full_status, session = payload
                    if self._station_connected and session == getattr(self, "_serial_connect_seq", 0):
                        with self._operator_lock():
                            was_fault = self._operator_fault
                            if full_status or motion == "FAULT":
                                self._operator_fault = motion == "FAULT"
                            if motion not in ("PAUSED",) and not getattr(self, "_micro_stop_active", False):
                                self._accept_conveyor_status(motion not in ("STOPPED", "FAULT"), stamp, session)
                            fault_changed = self._operator_fault != was_fault
                        if fault_changed:
                            self._refresh_operator_controls()
                        if full_status:
                            self._station_status_at = stamp
                        status = {"PAUSED": "Tạm dừng chụp", "REVERSE": "Đang đảo chiều",
                                  "FORWARD": "Đang chạy tiến", "STOPPED": "Đã dừng",
                                  "FAULT": "Lỗi · đã dừng"}.get(motion, "Chưa rõ chiều chạy")
                        if status != self._station_motion:
                            self._record_station_event(status)
                        self._station_motion = status
                elif kind == "log":
                    tab, line = payload
                    buf = getattr(self, "_log_buf", None)
                    if not isinstance(buf, dict):
                        buf = {"ai": [], "esp": [], "events": []}
                        self._log_buf = buf
                    buf.setdefault(tab, []).append(line)
                    if len(buf[tab]) > 400:
                        del buf[tab][:-400]
                    events = buf.setdefault("events", [])
                    entry = format_friendly_log_entry(tab, line, bins_dict=getattr(self, "current_bins", None))
                    now_m = time.monotonic()
                    entry["mono"] = now_m
                    entry["count"] = 1
                    if (
                        events
                        and entry.get("dedup_key")
                        and events[-1].get("dedup_key") == entry["dedup_key"]
                        and (now_m - float(events[-1].get("mono", 0.0))) <= 10.0
                    ):
                        events[-1]["count"] = int(events[-1].get("count", 1)) + 1
                        events[-1]["ts"] = entry["ts"]
                        events[-1]["mono"] = now_m
                    else:
                        events.append(entry)
                        if len(events) > 500:
                            del events[:-500]
                    need_log_render = True
                elif kind == "esp_pill":
                    txt, col, connected = payload
                    self.pill_esp.configure(text=txt, text_color=col)
                    if hasattr(self, "ref_esp_pill"):
                        if not connected or not getattr(self, "_station_connected", False):
                            self._monitor_queues = [None, None]
                            self._q1 = self._q2 = "—"
                            self.pill_fifo.configure(text="FIFO   1R: —  |  2R: —")
                            self._monitor_running = None
                            with self._operator_lock():
                                self._operator_pending = None
                                self._operator_uncertain = bool(connected)
                                self._operator_fault = False
                            self._station_motion = ""
                            self._station_status_at = 0.0
                            self._record_station_event("Đã nối ESP32" if connected else "Chưa nối ESP32")
                            self.sensor_flash_until = dict.fromkeys(self.sensor_flash_until, 0.0)
                        self._station_connected = connected
                        self._update_station_conveyor(connected, self.conveyor_running)
                    self.btn_connect.configure(text="Ngắt kết nối" if connected else "Kết nối",
                                               fg_color=C_ROSE if connected else C_INDIGO)
                elif kind == "ocr_device":
                    self._ocr_device.configure(text=payload[0], text_color=payload[1])
                elif kind == "ai_pill":
                    self.pill_ai.configure(text=payload[0], text_color=payload[1])
                elif kind == "gemini_detail":
                    if hasattr(self, "gemini_detail_lbl"):
                        self.gemini_detail_lbl.configure(text=payload[0], text_color=payload[1])
                elif kind == "drive_detail":
                    if hasattr(self, "drive_detail_lbl"):
                        self.drive_detail_lbl.configure(text=payload[0], text_color=payload[1])
                elif kind == "models_checked":
                    self._checking_models = False
                    if hasattr(self, "btn_scan_models"):
                        self.btn_scan_models.configure(state="normal", text="Quét")
                    res = payload if isinstance(payload, dict) else {}
                    avail = list(res.get("available") or [])
                    fastest = res.get("fastest") or (avail[0] if avail else "")
                    if res.get("ok") and avail:
                        self.gemini_model_box.configure(values=avail)
                        if self.gemini_model not in avail and fastest:
                            self.gemini_model = fastest
                            self.gemini_model_var.set(fastest)
                            self._save_config()
                        note = f"Tìm thấy {len(avail)} model khả dụng • Nhanh nhất: {fastest}"
                        self.gemini_detail_lbl.configure(text=note, text_color=C_EMERALD)
                        self.log_ai(f"[OK] {note}")
                    else:
                        err = res.get("error") or "Không tìm thấy model khả dụng"
                        self.gemini_detail_lbl.configure(text=f"Lỗi quét: {err[:65]}", text_color=C_ROSE)
                        self.log_ai(f"[LỖI] Quét model thất bại: {err}")
                elif kind == "fifo":
                    if getattr(self, "_station_connected", False):
                        for index, value in enumerate(payload[:2]):
                            if value is not None:
                                self._monitor_queues[index] = value
                    else:
                        continue
                    if payload[0] is not None: self._q1 = payload[0]
                    if payload[1] is not None: self._q2 = payload[1]
                    self.pill_fifo.configure(text=f"FIFO   1R: {self._q1}  |  2R: {self._q2}")
                elif kind == "conv":
                    running = bool(payload)
                    if not self._station_connected or self._monitor_running is running:
                        continue
                    self._monitor_running = running
                    self._update_station_conveyor(True, running)
                    if hasattr(self, "btn_hw_conv_on") and hasattr(self, "btn_hw_conv_off"):
                        self.btn_hw_conv_on.configure(border_width=2 if running else 0, border_color=C_TEXT)
                        self.btn_hw_conv_off.configure(border_width=0 if running else 2, border_color=C_TEXT)
                elif kind == "hw_status":
                    info = self._filter_hardware_report(payload)
                    pol = info.get("pol")
                    if pol in ("HIGH", "LOW") and hasattr(self, "btn_pol_high") and hasattr(self, "btn_pol_low"):
                        self.btn_pol_high.configure(fg_color=C_INDIGO if pol == "HIGH" else C_SURFACE)
                        self.btn_pol_low.configure(fg_color=C_INDIGO if pol == "LOW" else C_SURFACE)
                    if "spd" in info and hasattr(self, "spd_slider") and hasattr(self, "spd_lbl"):
                        spd = max(0, min(255, int(info["spd"])))
                        self.conveyor_speed = spd
                        self.spd_lbl.configure(text=f"{spd} ({int(spd*100/255)}%)")
                        self.spd_slider.set(spd)
                    if "sweep" in info and hasattr(self, "sweep_hold_slider") and hasattr(self, "sweep_hold_lbl"):
                        sw = max(150, min(5000, int(info["sweep"])))
                        self.sweep_hold_ms = sw
                        self.sweep_hold_lbl.configure(text=f"{sw} ms")
                        self.sweep_hold_slider.set(sw)
                    if "rej" in info and hasattr(self, "rej_ms_slider") and hasattr(self, "rej_ms_lbl"):
                        rj = max(800, min(10000, int(info["rej"])))
                        self.reject_rev_ms = rj
                        self.rej_ms_lbl.configure(text=f"{rj} ms")
                        self.rej_ms_slider.set(rj)
                    if "sdly" in info and isinstance(info["sdly"], (list, tuple)) and len(info["sdly"]) >= 2:
                        d1 = max(0, min(2000, int(info["sdly"][0])))
                        d2 = max(0, min(2000, int(info["sdly"][1])))
                        self.sensor1_delay_ms = d1
                        self.sensor2_delay_ms = d2
                        if hasattr(self, "s1_delay_lbl") and hasattr(self, "s1_delay_slider"):
                            self.s1_delay_lbl.configure(text=f"{d1} ms")
                            self.s1_delay_slider.set(d1)
                        if hasattr(self, "s2_delay_lbl") and hasattr(self, "s2_delay_slider"):
                            self.s2_delay_lbl.configure(text=f"{d2} ms")
                            self.s2_delay_slider.set(d2)
                    if "limits" in info and all(hasattr(self, k) for k in ("s1_c", "s1_o", "s2_c", "s2_o")):
                        lvals = info["limits"]
                        for sl, val in zip((self.s1_c, self.s1_o, self.s2_c, self.s2_o), lvals):
                            sl.set(val)
                    if "flt" in info and hasattr(self, "debounce_lbl") and hasattr(self, "debounce_slider"):
                        flt = max(5, min(200, int(info["flt"])))
                        self.sensor_debounce_ms = flt
                        self.debounce_lbl.configure(text=f"{flt} ms")
                        self.debounce_slider.set(flt)
                    if "rfid" in info and isinstance(info["rfid"], dict):
                        r_ready = bool(info["rfid"].get("ready"))
                        r_en = bool(info["rfid"].get("enabled"))
                        self.rfid_ready = r_ready
                        self.rfid_enabled = r_en
                        if hasattr(self, "rfid_status_lbl"):
                            last_uid = getattr(self, "last_rfid_uid", "") or "—"
                            if r_ready and r_en:
                                r_txt, r_col = f"RFID MFRC522: Sẵn sàng | UID: {last_uid}", C_EMERALD
                            elif r_ready and not r_en:
                                r_txt, r_col = f"RFID MFRC522: Đang tắt | UID: {last_uid}", C_AMBER
                            else:
                                r_txt, r_col = f"RFID MFRC522: Chưa kết nối | UID: {last_uid}", C_ROSE
                            self.rfid_status_lbl.configure(text=r_txt, text_color=r_col)
                    if "door" in info and isinstance(info["door"], dict) and hasattr(self, "door_status_lbl"):
                        d_open = bool(info["door"].get("open"))
                        self.door_status_lbl.configure(
                            text=f"Cửa trước (GPIO 10): {'Đang mở' if d_open else 'Đang đóng'}",
                            text_color=C_EMERALD if d_open else C_MUTED,
                        )
                elif kind == "door_state":
                    d_open = bool((payload or {}).get("open"))
                    if hasattr(self, "door_status_lbl"):
                        self.door_status_lbl.configure(
                            text=f"Cửa trước (GPIO 10): {'Đang mở' if d_open else 'Đang đóng'}",
                            text_color=C_EMERALD if d_open else C_MUTED,
                        )
                elif kind == "rfid_scan":
                    uid = str((payload or {}).get("uid") or "").strip().upper()
                    if uid:
                        self.last_rfid_uid = uid
                        tag = None
                        try:
                            tag = ldb.get_db().get_rfid_tag(uid)
                        except Exception:
                            tag = None
                        if isinstance(tag, dict) and tag.get("tag_type") == "borrower":
                            cnt = int(tag.get("active_loan_count") or 0)
                            loan_note = f"Đang mượn {cnt} cuốn" if cnt > 0 else "Chưa mượn cuốn nào"
                            b_txt = f"Học sinh: {tag.get('borrower_name') or uid} ({tag.get('borrower_class') or '—'}) — {loan_note}"
                            if hasattr(self, "rfid_status_lbl"):
                                self.rfid_status_lbl.configure(text=f"RFID: {b_txt}", text_color=C_EMERALD)
                            if hasattr(self, "bin_badge"):
                                self.bin_badge.configure(text=b_txt, fg_color=C_EMERALD, text_color=C_INK)
                        elif isinstance(tag, dict):
                            bk_t = tag.get("book_title") or uid
                            sh_loc = tag.get("shelf_location") or "Chưa ghi vị trí kệ"
                            r_msg = f"RFID: {bk_t} → {sh_loc}"
                            if hasattr(self, "rfid_status_lbl"):
                                self.rfid_status_lbl.configure(text=r_msg, text_color=C_EMERALD)
                            if hasattr(self, "bin_badge"):
                                self.bin_badge.configure(text=f"Vị trí: {sh_loc}", fg_color=C_EMERALD, text_color=C_INK)
                        else:
                            if hasattr(self, "rfid_status_lbl"):
                                self.rfid_status_lbl.configure(
                                    text=f"Thẻ học sinh mới: {uid} (Chưa đăng ký)",
                                    text_color=C_SKY,
                                )
                            if hasattr(self, "bin_badge"):
                                self.bin_badge.configure(text=f"Thẻ mới: {uid}", fg_color=C_SKY, text_color=C_INK)
                        tap_cb = getattr(self, "_rfid_mgr_on_tap", None)
                        mgr_win = getattr(self, "_rfid_mgr_win", None)
                        if callable(tap_cb) and mgr_win is not None:
                            try:
                                if mgr_win.winfo_exists():
                                    tap_cb(uid, tag)
                            except Exception:
                                pass
                elif kind == "call":
                    if callable(payload):
                        try:
                            payload()
                        except Exception:
                            _LOG.debug("Bỏ qua lỗi UI callback", exc_info=True)
                elif kind == "badge":
                    self.bin_badge.configure(text=payload[0], fg_color=payload[1], text_color="#FFFFFF")
                elif kind == "result":
                    if self._latest_result and payload["id"] <= self._latest_result["id"]:
                        continue  # Ignore a replay, including feedback already counted.
                    self._track_station_scan(payload)
                    self._latest_result = payload
                    self._push_refined_recent(payload)
                    self._record_station_event("Quét #" + str(payload["id"]))
                    dirty_result = True
                elif kind == "stats":
                    dirty_stats = True
                elif kind == "refresh_inv":
                    dirty_inventory = True
                elif kind == "refresh_mode6":
                    if hasattr(self, "_update_bin_button_labels"):
                        self._update_bin_button_labels()
                    if hasattr(self, "_refresh_mode6_ui"):
                        self._refresh_mode6_ui()
                elif kind == "sensor_flash":
                    self.sensor_flash_until[payload] = time.monotonic() + 1.0
                elif kind == "cameras_found":
                    cams, auto_open = payload
                    self._scanning_cameras = False
                    if hasattr(self, "btn_refresh_cams"):
                        self.btn_refresh_cams.configure(state="normal", text="Tải lại")
                    self.available_cameras = list(cams or [])
                    if self.available_cameras:
                        labels = [c["label"] for c in self.available_cameras]
                        self.cam_menu.configure(values=labels)
                        saved_idx = cam_utils.parse_camera_source(self.cam_entry.get(), default=0)
                        matched = next((c for c in self.available_cameras if c["index"] == saved_idx), None)
                        chosen = matched or self.available_cameras[0]
                        self.cam_var.set(chosen["label"])
                        self.log_ai(f"[Camera] Tìm thấy {len(labels)} camera khả dụng: {', '.join(labels)}")
                        if auto_open and self.current_cam_idx != chosen["index"] and getattr(self, "_opening_cam_idx", None) != chosen["index"]:
                            self.open_camera()
                    else:
                        self.cam_menu.configure(values=["Không có camera khả dụng"])
                        self.log_ai("[CẢNH BÁO] Không phát hiện thấy camera nào đang khả dụng")
                elif kind == "serial_closed":
                    if self.ser is payload:
                        self.disconnect_serial()
        except queue.Empty:
            pass
        except Exception:
            _LOG.exception("Không cập nhật được sự kiện UI")
        if getattr(self, "_closing", False):
            return
        paint_latest()
        if dirty_stats:
            self._refresh_stats()
        if dirty_inventory:
            self._refresh_inventory()
        if need_log_render:
            self._render_log_box()

        now = time.monotonic()
        if (now - float(getattr(self, "_last_ext_sync_ts", 0.0) or 0.0)) >= 1.5:
            self._last_ext_sync_ts = now
            self._sync_external_changes()
        for k, pill in self.s_pills.items():
            active = now < self.sensor_flash_until.get(k, 0.0)
            pill.configure(fg_color=C_EMERALD if active else C_SURFACE,
                           text_color=C_INK if active else C_MUTED)

        self._expire_operator_request(now)
        if now >= self._next_station_expiry:
            self._next_station_expiry = now + 1
            if self._station_pending:
                self._expire_station_routes(now)
        if hasattr(self, "_camera_hint"):
            self._update_station_camera(now)
        if self._active_page == "monitor":
            self.pages["monitor"].refresh(self, now)
        elif self._active_page == "inventory":
            tracker = get_route_tracker(self)
            with tracker.lock:
                n = len(tracker.inventory_pending)
            inv_version = (self._station_revision, self._total_scans_count)
            if inv_version != getattr(self, "_inv_review_version", None):
                self._inv_review_version = inv_version
                failed = len(self._inventory_exceptions())
                self._inv_review_button.configure(text=f"Cần kiểm tra · {failed}", state="normal" if failed else "disabled")
            if n != getattr(self, "_last_inv_pending", None):
                self._pending_inv_label.configure(text=f"Chờ ESP32: {n}")
                self._last_inv_pending = n
        self._poll_job = self.root.after(45 if self.ui_q.empty() else 5, self._poll_ui)

    def on_close(self):
        if getattr(self, "_closing", False):
            return
        self._closing = True
        self._conveyor_user_stopped = True
        if getattr(self, "ser", None) is not None:
            _stop_thr = threading.Thread(target=lambda: self._write_serial_cmd_sync("CONV_OFF"), daemon=True)
            _stop_thr.start()
            _stop_thr.join(timeout=0.5)
        self._invalidate_pending_captures()
        for job_attr in ("_poll_job", "_preview_job"):
            jid = getattr(self, job_attr, None)
            if jid is not None:
                try:
                    self.root.after_cancel(jid)
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:5136)", __name__, exc_info=True)
                setattr(self, job_attr, None)
        for jid in list(getattr(self, "_debounce_jobs", {}).values()):
            try:
                self.root.after_cancel(jid)
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:5142)", __name__, exc_info=True)
        lock = getattr(self, "_pending_timers_lock", None)
        timers = getattr(self, "_pending_timers", None)
        if lock is not None and timers is not None:
            with lock:
                preload = getattr(self, "_preload_timer", None)
                if preload is not None:
                    preload.cancel()
                for tm in list(timers):
                    try:
                        tm.cancel()
                    except Exception:
                        _LOG.debug("Bỏ qua lỗi (%s:5151)", __name__, exc_info=True)
                timers.clear()
        stats_win = getattr(self, "_stats_window", None)
        if stats_win is not None:
            try:
                stats_win.close()
            except Exception:
                _LOG.debug("Bỏ qua lỗi khi đóng cửa sổ thống kê", exc_info=True)
            self._stats_window = None
        self._save_config()
        bc = getattr(self, "book_cache", None)
        if bc is not None and hasattr(bc, "flush"):
            try:
                bc.flush()
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:5159)", __name__, exc_info=True)
        cp = getattr(self, "_cloud_pool", None)
        if cp is not None:
            try:
                cp.shutdown(wait=False, cancel_futures=True)
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:5165)", __name__, exc_info=True)
        du = getattr(self, "drive_uploader", None)
        if du is not None:
            du.stop()
        for q_name in ("trigger_q", "_serial_tx_q", "_capture_q"):
            q = getattr(self, q_name, None)
            if q is not None:
                try:
                    q.put_nowait(None)
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:5180)", __name__, exc_info=True)
        self.close_camera()
        self.disconnect_serial()
        try:
            from booksort.web import server_app as dashboard_server
            dashboard_server.stop_dashboard_server()
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:5187)", __name__, exc_info=True)
        try:
            phone_cam.stop_phone_cam_servers()
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:5191)", __name__, exc_info=True)
        # Tiếp tục xử lý sự kiện Tk trong lúc đợi lượt quét cuối ghi xong.
        def drain_workers():
            for attr in ("_serial_close_thread", "_cam_release_thread", "_tx_thread",
                         "_capture_thread", "_ai_thread"):
                worker = getattr(self, attr, None)
                if worker is not None:
                    worker.join(timeout=5.0 if attr == "_ai_thread" else 1.5)
            if getattr(self, "_io_thread", None) is not None:
                self._io_q.put(None)
                self._io_thread.join(timeout=2.0)
            from booksort.vision.slims_bg_worker import get_slims_bg_pool
            if hasattr(self, "_slims_jobs"):
                self._slims_jobs.shutdown(wait=False, cancel_futures=True)
            get_slims_bg_pool().shutdown(wait=False)

        self.root.withdraw()
        drain = threading.Thread(target=drain_workers, name="BookSortShutdown")
        drain.start()

        def finish():
            if drain.is_alive():
                self.root.after(50, finish)
                return
            try:
                ldb.close_shared_db()
            finally:
                self.root.destroy()

        finish()


def run_modern_app():
    root = ctk.CTk()
    ModernBookSortApp(root)
    root.mainloop()


if __name__ == "__main__":
    run_modern_app()
