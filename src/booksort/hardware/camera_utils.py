# -*- coding: utf-8 -*-
"""
camera_utils.py - Dò tìm tự động danh sách camera đang khả dụng trên Windows (DirectShow + OpenCV).

Trả về đúng các camera đang hoạt động được (đọc được khung hình thực tế), kèm tên thiết bị thật
từ Windows DirectShow (qua pygrabber) để người dùng chọn trực tiếp mà không phải đoán chỉ số cam.
"""

import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.request

import cv2
import logging

_LOG = logging.getLogger(__name__)


def _silence_opencv_logs():
    try:
        if hasattr(cv2, "utils") and hasattr(cv2.utils, "logging"):
            cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_SILENT)
    except (AttributeError, RuntimeError, TypeError, ValueError, cv2.error):
        _LOG.debug("Bỏ qua lỗi (%s:23)", __name__, exc_info=True)


def parse_camera_source(value, default=0):
    """Phân tích nguồn camera: trả về URL stream (http/https/rtsp) nếu là IP/Phone Cam, ngược lại trả chỉ số int."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value if 0 <= value <= 99 else default
    s = str(value).strip()
    if not s:
        return default
    m_url = re.search(r"(https?://\S+|rtsp://\S+)", s, re.I)
    if m_url:
        return m_url.group(1)
    return parse_camera_index(s, default=default)


def probe_phone_cam_stream(health_url: str = "http://127.0.0.1:8444/health", timeout: float = 0.3):
    """Kiểm tra nhanh phone_cam_server.py (cùng tiến trình hoặc chạy rời) để tự thêm vào danh sách camera."""
    try:
        from booksort.hardware import phone_cam_server as pcs

        info = pcs.get_phone_cam_info()
        if info and info.get("relay") is not None:
            data = info["relay"].stats()
            stream_url = info.get("stream_url") or "http://127.0.0.1:8444/video"
            w = int(data.get("width") or 0)
            h = int(data.get("height") or 0)
            connected = bool(data.get("connected"))
            state_txt = f"{w}x{h}" if (w and h and connected) else "Chờ điện thoại"
            return {
                "index": stream_url,
                "name": f"Phone Cam ({state_txt})",
                "label": f"Phone Cam: {stream_url}",
                "width": w,
                "height": h,
                "connected": connected,
            }
    except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError):
        _LOG.debug("Bỏ qua lỗi (%s:61)", __name__, exc_info=True)
    try:
        req = urllib.request.Request(health_url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
            if not isinstance(data, dict) or data.get("service") != "booksort-phone-cam":
                return None
            stream_url = health_url.rsplit("/", 1)[0] + "/video"
            w = int(data.get("width") or 0)
            h = int(data.get("height") or 0)
            connected = bool(data.get("connected"))
            state_txt = f"{w}x{h}" if (w and h and connected) else "Chờ điện thoại"
            return {
                "index": stream_url,
                "name": f"Phone Cam ({state_txt})",
                "label": f"Phone Cam: {stream_url}",
                "width": w,
                "height": h,
                "connected": connected,
            }
    except (OSError, urllib.error.URLError, http.client.HTTPException, ValueError, TypeError, KeyError, UnicodeDecodeError):
        return None


def parse_camera_index(value, default: int = 0) -> int:
    """Trích chỉ số camera (0..99) từ chuỗi như '5: Camo', '5', hoặc số nguyên 5."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value if 0 <= value <= 99 else default
    s = str(value).strip()
    if not s:
        return default
    m = re.match(r"^\s*([0-9]{1,2})(?:\s*[:\-]|$)", s)
    if m:
        idx = int(m.group(1))
        return idx if 0 <= idx <= 99 else default
    return default


def format_camera_label(index: int, name: str = "", width: int = 0, height: int = 0) -> str:
    """Định dạng nhãn hiển thị gọn gàng cho dropdown camera: '5: Camo'."""
    clean_name = (name or "").strip()
    if not clean_name:
        return f"{index}: Camera {index}"
    return f"{index}: {clean_name}"


def list_directshow_devices() -> list:
    """
    Liệt kê danh sách (index, friendly_name) theo đúng thứ tự DirectShow trên Windows.
    An toàn khi gọi từ background thread (tự động CoInitialize / CoUninitialize).
    """
    if not sys.platform.startswith("win"):
        return []
    com_inited = False
    comtypes_mod = None
    try:
        import comtypes
        comtypes_mod = comtypes
        comtypes.CoInitialize()
        com_inited = True
    except (ImportError, OSError, RuntimeError, AttributeError):
        _LOG.debug("Bỏ qua lỗi (%s:124)", __name__, exc_info=True)

    try:
        from pygrabber.dshow_graph import FilterGraph
        names = FilterGraph().get_input_devices() or []
        return [(i, str(n).strip()) for i, n in enumerate(names)]
    except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
        return []
    finally:
        if com_inited and comtypes_mod is not None:
            try:
                comtypes_mod.CoUninitialize()
            except (OSError, RuntimeError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:137)", __name__, exc_info=True)


def detect_available_cameras(
    max_probe: int = 8,
    active_idx: int = None,
    probe_frames: bool = True,
    list_devices_fn=None,
    video_capture_fn=None,
) -> list:
    """
    Tự động phát hiện toàn bộ camera ĐANG KHẢ DỤNG (mở được và đọc được khung hình thực).

    Tham số:
      - max_probe: số chỉ số tối đa khi không có danh sách DirectShow.
      - active_idx: chỉ số camera hiện đang mở stream (bỏ qua mở lại để không làm gián đoạn preview).
      - probe_frames: True -> kiểm tra đọc frame thực tế để lọc bỏ camera ảo đang tắt (vd: OBS chưa bật).
    Trả về list dict: [{"index": int, "name": str, "label": str, "width": int, "height": int}, ...]
    """
    _silence_opencv_logs()
    devices = (list_devices_fn or list_directshow_devices)()
    if not devices:
        devices = [(i, f"Camera {i}") for i in range(max(1, int(max_probe)))]

    cap_factory = video_capture_fn
    if cap_factory is None:
        if sys.platform.startswith("win"):
            cap_factory = lambda i: cv2.VideoCapture(i, cv2.CAP_DSHOW)
        else:
            cap_factory = lambda i: cv2.VideoCapture(i)

    available = []
    for idx, name in devices:
        if active_idx is not None and idx == active_idx:
            available.append({
                "index": idx,
                "name": name,
                "label": format_camera_label(idx, name),
                "width": 0,
                "height": 0,
            })
            continue

        if not probe_frames:
            available.append({
                "index": idx,
                "name": name,
                "label": format_camera_label(idx, name),
                "width": 0,
                "height": 0,
            })
            continue

        cap = None
        try:
            cap = cap_factory(idx)
            if (cap is None or not cap.isOpened()) and video_capture_fn is None and sys.platform.startswith("win"):
                try:
                    if cap is not None:
                        cap.release()
                except (cv2.error, OSError, RuntimeError, AttributeError):
                    _LOG.debug("Bỏ qua lỗi (%s:198)", __name__, exc_info=True)
                cap = cv2.VideoCapture(idx)
            if cap is not None and cap.isOpened():
                ok, frame = False, None
                for _attempt in range(3):
                    ok, frame = cap.read()
                    if ok and frame is not None and getattr(frame, "size", 0) > 0:
                        break
                    time.sleep(0.05)
                if ok and frame is not None and getattr(frame, "size", 0) > 0:
                    h, w = frame.shape[:2]
                    available.append({
                        "index": idx,
                        "name": name,
                        "label": format_camera_label(idx, name, w, h),
                        "width": int(w),
                        "height": int(h),
                    })
        except (cv2.error, OSError, RuntimeError, ValueError, TypeError, AttributeError):
            _LOG.debug("Bỏ qua lỗi (%s:217)", __name__, exc_info=True)
        finally:
            if cap is not None:
                try:
                    cap.release()
                except (cv2.error, OSError, RuntimeError, AttributeError):
                    _LOG.debug("Bỏ qua lỗi (%s:223)", __name__, exc_info=True)

    if list_devices_fn is None and video_capture_fn is None:
        phone_cam = probe_phone_cam_stream()
        if phone_cam is not None:
            if phone_cam.get("connected"):
                available.insert(0, phone_cam)
            else:
                available.append(phone_cam)

    return available
