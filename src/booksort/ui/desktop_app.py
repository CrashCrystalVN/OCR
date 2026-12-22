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


from booksort.ui.widgets import _TextboxEntryAdapter  # noqa: F401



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



from booksort.ui.app_state import AppState
from booksort.ui.controllers.slims_ctrl import SlimsControllerMixin
from booksort.ui.panels.ai_panel import AIPanelMixin
from booksort.ui.panels.hardware_panel import HardwarePanelMixin
from booksort.ui.panels.inventory_panel import InventoryPanelMixin
from booksort.ui.panels.operate_panel import OperatePanelMixin
from booksort.ui.panels.slims_panel import SlimsPanelMixin

class ModernBookSortApp(
    OperatePanelMixin,
    HardwarePanelMixin,
    AIPanelMixin,
    InventoryPanelMixin,
    SlimsPanelMixin,
    SlimsControllerMixin,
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
