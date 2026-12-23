# -*- coding: utf-8 -*-
"""
debug_logger.py - Hệ thống chẩn đoán & báo lỗi chuyên sâu cho Phần cứng (Camera/ESP32/Cảm biến)
và AI (EasyOCR/Gemini Vision/Mạng).

Mọi lỗi đều được chuẩn hóa theo mã `[ERR_HW_*]` hoặc `[ERR_AI_*]`, kèm:
  - Thành phần bị lỗi (component)
  - Nguyên nhân cụ thể bằng tiếng Việt (cause)
  - Hướng khắc phục trực tiếp cho người vận hành (action)
  - Ghi đồng thời vào `debug_errors.log` và bảng `system_events` trong SQLite Web Database.
"""

import logging
from logging.handlers import RotatingFileHandler
import os
import re
import sqlite3
import threading

import cv2
import numpy as np

_LOG = logging.getLogger(__name__)

from booksort.core.paths import project_root as _project_root
BASE_DIR = os.environ.get("BOOKSORT_DATA_DIR") or _project_root()
DEBUG_LOG_FILE = os.path.join(BASE_DIR, "debug_errors.log")

_LOCK = threading.Lock()
_LOGGER = None

# Danh mục mã lỗi cụ thể cho Phần cứng & AI (thành phần, mức độ, nguyên nhân, hướng khắc phục)
ERROR_CATALOG = {
    # ---- PHẦN CỨNG (CAMERA, SERIAL, ESP32, CẢM BIẾN) ----
    "ERR_HW_CAM_NOT_FOUND": (
        "Camera", "ERROR",
        "Không tìm thấy thiết bị camera trên cổng đã chọn",
        "Kiểm tra lại dây cáp USB camera và bấm Quét lại camera.",
    ),
    "ERR_HW_CAM_BUSY": (
        "Camera", "WARNING",
        "Camera đang bị ứng dụng khác chiếm quyền sử dụng",
        "Đóng ứng dụng đang mở webcam (Zoom/Chrome/Camera Windows) rồi mở lại.",
    ),
    "ERR_HW_CAM_NO_FRAME": (
        "Camera", "ERROR",
        "Không nhận được khung hình từ camera khi kích quét",
        "Kiểm tra nguồn USB camera hoặc chuyển sang cổng USB khác.",
    ),
    "ERR_HW_CAM_FOG_BLUR": (
        "Camera", "WARNING",
        "Ảnh bị mờ nhòe hoặc ống kính camera bị đọng sương",
        "Lau nhẹ ống kính camera, kiểm tra đèn chiếu sáng hoặc tăng độ trễ chụp.",
    ),
    "ERR_HW_SERIAL_NOT_CONNECTED": (
        "ESP32 / Serial", "WARNING",
        "Chưa kết nối cổng COM với mạch điều khiển ESP32 (chỉ chạy mô phỏng)",
        "Cắm cáp USB ESP32, chọn đúng cổng COM và bấm Kết nối.",
    ),
    "ERR_HW_SERIAL_PERMISSION": (
        "ESP32 / Serial", "ERROR",
        "Cổng COM bị từ chối truy cập (đang bị Arduino IDE / app khác chiếm)",
        "Đóng Serial Monitor trong Arduino IDE hoặc rút cắm lại cáp USB ESP32.",
    ),
    "ERR_HW_SERIAL_WRITE_FAIL": (
        "ESP32 / Serial", "ERROR",
        "Gửi lệnh điều khiển servo xuống ESP32 thất bại (đứt kết nối USB)",
        "Kiểm tra cáp USB ESP32 và bấm Kết nối lại cổng COM.",
    ),
    "ERR_HW_SENSOR_STUCK": (
        "Cảm biến băng tải", "WARNING",
        "Cảm biến quang S1/S2 bị che liên tục quá lâu (nghi kẹt sách hoặc bụi)",
        "Kiểm tra xem có cuốn sách nào kẹt trước cảm biến hoặc lau mắt cảm biến.",
    ),
    "ERR_HW_FIFO_TIMEOUT": (
        "Băng tải / FIFO", "WARNING",
        "Sách chạy quá thời gian chờ FIFO tới vị trí gạt servo",
        "Kiểm tra tốc độ băng tải, độ căng dây đai hoặc thời gian timeout FIFO.",
    ),
    # ---- AI (EASYOCR, ROI, GEMINI VISION, MẠNG) ----
    "ERR_AI_OCR_NOT_READY": (
        "AI EasyOCR", "WARNING",
        "Mô hình EasyOCR cục bộ chưa nạp xong vào RAM/GPU",
        "Chờ 3–5 giây đến khi đèn EasyOCR báo Sẵn sàng.",
    ),
    "ERR_AI_OCR_ROI_EMPTY": (
        "AI ROI", "WARNING",
        "Không tách được khung bìa sách (vùng cắt ROI rỗng)",
        "Đặt sách nằm gọn trong vùng giữa băng tải hoặc chuyển chế độ ROI Toàn khung.",
    ),
    "ERR_AI_OCR_NOISE": (
        "AI EasyOCR", "WARNING",
        "OCR chỉ đọc ra ký tự nhiễu đơn lẻ (@, số rời) — đã tự động lọc bỏ",
        "Kiểm tra ánh sáng chống chói hoặc bật chế độ Hybrid để Gemini hỗ trợ.",
    ),
    "ERR_AI_OCR_LOW_CONF": (
        "AI EasyOCR", "WARNING",
        "Độ tin cậy nhận diện chữ thấp (chữ nhỏ, nghiêng hoặc thiếu nét)",
        "Giảm tốc độ băng tải hoặc bật chế độ Hybrid (EasyOCR + Gemini).",
    ),
    "ERR_AI_OCR_TIMEOUT_BUDGET": (
        "AI EasyOCR", "WARNING",
        "EasyOCR chạm ngưỡng thời gian tối đa (đã tự ngắt sớm để tránh trễ băng tải)",
        "Dùng kết quả tốt nhất hiện có hoặc nhường tầng Hybrid Gemini xử lý.",
    ),
    "ERR_AI_GEMINI_NO_KEY": (
        "AI Gemini Cloud", "ERROR",
        "Chưa nhập Gemini API Key trong cấu hình",
        "Vào tab Cài đặt AI → dán Gemini API Key từ Google AI Studio rồi bấm Lưu.",
    ),
    "ERR_AI_GEMINI_AUTH_401": (
        "AI Gemini Cloud", "ERROR",
        "Gemini API Key không hợp lệ hoặc đã bị thu hồi (HTTP 401/403)",
        "Kiểm tra lại API Key trong Google AI Studio và cập nhật vào Cài đặt.",
    ),
    "ERR_AI_GEMINI_QUOTA_429": (
        "AI Gemini Cloud", "WARNING",
        "Vượt giới hạn số lượt gọi miễn phí Gemini API (HTTP 429)",
        "Hệ thống tự chuyển sang EasyOCR cục bộ; chờ 1 phút hoặc dùng chế độ Hybrid.",
    ),
    "ERR_AI_GEMINI_TIMEOUT": (
        "AI Gemini Cloud", "WARNING",
        "Gemini Cloud phản hồi quá thời gian chờ (timeout mạng)",
        "Kiểm tra kết nối Internet; hệ thống tự chuyển dự phòng EasyOCR cục bộ.",
    ),
    "ERR_AI_GEMINI_BAD_JSON": (
        "AI Gemini Cloud", "WARNING",
        "Phản hồi từ Gemini không đúng định dạng JSON chuẩn",
        "Thử đổi sang model gemini-flash-lite-latest hoặc kiểm tra lại ảnh đầu vào.",
    ),
    "ERR_AI_GEMINI_BAD_REQ_400": (
        "AI Cloud", "WARNING",
        "Model Cloud không hỗ trợ tham số yêu cầu (HTTP 400)",
        "Hệ thống tự chuyển sang model dự phòng khác; kiểm tra lại model trong tab AI & Dạy học.",
    ),
    "ERR_AI_OPENROUTER_CREDIT_402": (
        "OpenRouter Cloud", "WARNING",
        "Tài khoản OpenRouter hết credit hoặc vượt hạn mức key (HTTP 402)",
        "Kiểm tra số dư tại OpenRouter hoặc chuyển sang Google Gemini / model :free.",
    ),
    "ERR_AI_NET_OFFLINE": (
        "Mạng / Cloud", "WARNING",
        "Mất kết nối Internet tới Google Cloud — đã kích hoạt chế độ Offline tạm thời",
        "Kiểm tra Wi-Fi/mạng LAN; băng tải vẫn phân loại bình thường bằng EasyOCR cục bộ.",
    ),
}


def get_debug_logger(log_path: str = None) -> logging.Logger:
    global _LOGGER
    with _LOCK:
        if _LOGGER is not None and log_path is None:
            return _LOGGER
        path = log_path or DEBUG_LOG_FILE
        logger = logging.getLogger("booksort_debug")
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        target_abs = os.path.abspath(str(path))
        if logger.handlers and log_path is not None:
            existing_match = any(
                os.path.abspath(str(getattr(h, "baseFilename", ""))) == target_abs
                for h in logger.handlers
                if isinstance(h, RotatingFileHandler)
            )
            if not existing_match:
                for h in list(logger.handlers):
                    try:
                        h.close()
                    except OSError:
                        _LOG.debug("Bỏ qua lỗi đóng handler cũ", exc_info=True)
                    logger.removeHandler(h)
        if not logger.handlers:
            try:
                handler = RotatingFileHandler(
                    path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
                )
                fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
                handler.setFormatter(fmt)
                logger.addHandler(handler)
            except OSError:
                _LOG.debug("Bỏ qua lỗi (%s:162)", __name__, exc_info=True)
        if log_path is None:
            _LOGGER = logger
        return logger


def image_quality_metrics(bgr_img) -> dict:
    """Tính nhanh độ nét (Laplacian variance) và độ sáng trung bình để chẩn đoán mờ/chói/tối."""
    if bgr_img is None or getattr(bgr_img, "size", 0) == 0:
        return {"w": 0, "h": 0, "blur_var": 0.0, "brightness": 0.0, "hint": "ảnh rỗng"}
    try:
        h, w = bgr_img.shape[:2]
        gray = cv2.cvtColor(bgr_img, cv2.COLOR_BGR2GRAY) if bgr_img.ndim == 3 else bgr_img
        blur_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        brightness = float(np.mean(gray))
        hints = []
        if blur_var < 45.0:
            hints.append("ảnh mờ/nhòe chuyển động")
        if brightness < 55.0:
            hints.append("thiếu sáng")
        elif brightness > 215.0:
            hints.append("quá sáng/chói lóa")
        return {
            "w": int(w),
            "h": int(h),
            "blur_var": round(blur_var, 1),
            "brightness": round(brightness, 1),
            "hint": ", ".join(hints) if hints else "ổn định",
        }
    except (cv2.error, ValueError, TypeError, AttributeError):
        return {"w": 0, "h": 0, "blur_var": 0.0, "brightness": 0.0, "hint": "lỗi đo ảnh"}


def _sanitize_log_fragment(val: object) -> str:
    txt = str(val or "").replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    return re.sub(r"[\x00-\x1f\x7f]+", " ", txt).strip()


def format_debug_error(code: str, message: str, **context) -> str:
    """Tạo dòng báo lỗi chuẩn hóa: `[ERR_CODE] message | k1=v1, k2=v2`."""
    safe_code = _sanitize_log_fragment(code)
    safe_msg = _sanitize_log_fragment(message)
    ctx_parts = []
    for k, v in context.items():
        if v is None or v == "":
            continue
        sval = _sanitize_log_fragment(v)
        if len(sval) > 120:
            sval = sval[:117] + "..."
        ctx_parts.append(f"{_sanitize_log_fragment(k)}={sval}")
    ctx_str = (" | " + ", ".join(ctx_parts)) if ctx_parts else ""
    return f"[{safe_code}] {safe_msg}{ctx_str}"


def log_debug_error(code: str, message: str, level: str = "ERROR", **context) -> str:
    """Ghi dòng báo lỗi vào `debug_errors.log` và trả về chuỗi gọn để hiện lên console UI."""
    line = format_debug_error(code, message, **context)
    logger = get_debug_logger()
    lvl = str(level).upper()
    if lvl == "WARNING":
        logger.warning(line)
    elif lvl == "INFO":
        logger.info(line)
    else:
        logger.error(line)
    return line


def _persist_to_db_event(level: str, category: str, code: str, message: str, details: dict):
    """Ghi sự kiện lỗi vào bảng system_events của SQLite Web Database (không chặn luồng nếu lỗi)."""
    if os.environ.get("BOOKSORT_DISABLE_REAL_DB_LOG") == "1":
        return
    try:
        from booksort.library import db as ldb
        ldb.get_db().log_event(level, category, code, message, details)
    except (ImportError, OSError, sqlite3.Error, ValueError, TypeError, RuntimeError):
        _LOG.debug("Bỏ qua lỗi (%s:231)", __name__, exc_info=True)


def report_structured_error(code: str, category: str, detail: str = "", persist_db: bool = True, **context) -> dict:
    """
    Hàm báo lỗi cụ thể chuẩn hóa cho cả Phần cứng và AI:
      - Tra cứu nguyên nhân & hướng xử lý từ ERROR_CATALOG.
      - Ghi vào `debug_errors.log` + bảng `system_events` trong SQLite.
      - Trả về dict chứa `code`, `component`, `level`, `cause`, `action`, `formatted`.
    """
    meta = ERROR_CATALOG.get(code)
    if meta:
        component, level, cause, action = meta
    else:
        component, level, cause, action = (category, "ERROR", detail or "Lỗi chưa xác định", "Kiểm tra debug_errors.log để xem chi tiết.")

    full_msg = f"{component}: {cause}" + (f" ({detail})" if detail else "") + f" → Khắc phục: {action}"
    line = log_debug_error(code, full_msg, level=level, **context)
    if persist_db:
        _persist_to_db_event(level, category, code, full_msg, dict(context, detail=detail))
    return {
        "code": code,
        "category": category,
        "component": component,
        "level": level,
        "cause": cause,
        "action": action,
        "detail": detail,
        "formatted": line,
    }


def report_hardware_error(code: str, detail: str = "", persist_db: bool = True, **context) -> dict:
    """Báo lỗi cụ thể cho phần cứng (Camera, Cổng COM/ESP32, Cảm biến băng tải, FIFO)."""
    return report_structured_error(code, "HARDWARE", detail=detail, persist_db=persist_db, **context)


def report_ai_error(code: str, detail: str = "", persist_db: bool = True, **context) -> dict:
    """Báo lỗi cụ thể cho AI (EasyOCR, ROI, Gemini Cloud, Mạng)."""
    cat = "NETWORK" if ("NET" in code or "GEMINI" in code) else "OCR"
    return report_structured_error(code, cat, detail=detail, persist_db=persist_db, **context)


def classify_gemini_http_error(status_code: int, err_text: str = "") -> str:
    """Ánh xạ mã HTTP / ngoại lệ từ Gemini/OpenRouter API sang mã lỗi cụ thể."""
    low = (err_text or "").lower()
    if status_code in (401, 403) or "api key" in low or "permission" in low:
        return "ERR_AI_GEMINI_AUTH_401"
    if status_code == 402 or "insufficient credit" in low or ("credit" in low and "402" in low):
        return "ERR_AI_OPENROUTER_CREDIT_402"
    if status_code == 429 or "quota" in low or "resource_exhausted" in low or "rate limit" in low:
        return "ERR_AI_GEMINI_QUOTA_429"
    if status_code == 400 or "not supported for this model" in low or "http 400" in low:
        return "ERR_AI_GEMINI_BAD_REQ_400"
    if status_code == 408 or "timeout" in low or "timed out" in low:
        return "ERR_AI_GEMINI_TIMEOUT"
    if "json" in low:
        return "ERR_AI_GEMINI_BAD_JSON"
    return "ERR_AI_NET_OFFLINE"
