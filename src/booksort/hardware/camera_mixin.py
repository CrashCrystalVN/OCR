# -*- coding: utf-8 -*-
"""Mixin điều khiển Camera USB / Phone Cam và vòng lặp Preview cho ModernBookSortApp."""

import threading
import time
import tkinter as tk
from tkinter import messagebox

import cv2
import customtkinter as ctk
import numpy as np
from PIL import Image

from booksort.ocr import core as core
from booksort.hardware import camera_utils as cam_utils
from booksort.core import debug_logger as dbglog
from booksort.hardware import phone_cam_server as phone_cam
from booksort.ui.theme import (
    C_AMBER,
    C_BG,
    C_BORDER,
    C_CARD,
    C_EMERALD,
    C_HOVER,
    C_INDIGO,
    C_INDIGO_H,
    C_MUTED,
    C_SKY,
    C_SURFACE,
    C_TEXT,
    PREVIEW_DISP_H,
    PREVIEW_DISP_W,
    PREVIEW_H,
    PREVIEW_STALE_SEC,
    PREVIEW_W,
    STALE_FRAME_SEC,
)
import logging

_LOG = logging.getLogger(__name__)


class CameraPreviewMixin:
    """Quản lý camera USB/PhoneRelay, luồng đọc khung hình và hiển thị preview ROI."""

    def _on_camera_selected(self, choice):
        if choice and "Không có" not in str(choice):
            self.cam_var.set(str(choice))
            self.open_camera()

    def refresh_cameras(self, auto_open: bool = False):
        if self._scanning_cameras:
            return
        self._scanning_cameras = True
        if hasattr(self, "btn_refresh_cams"):
            self.btn_refresh_cams.configure(state="disabled", text="...")
        self.log_ai("[Camera] Đang tự động dò danh sách camera đang khả dụng...")
        active_idx = self.current_cam_idx

        def _worker():
            try:
                cams = cam_utils.detect_available_cameras(active_idx=active_idx)
            except (cv2.error, OSError, RuntimeError, ValueError, TypeError):
                cams = []
            self.ui_q.put(("cameras_found", (cams, auto_open)))

        threading.Thread(target=_worker, daemon=True).start()

    def _open_phone_cam_dialog(self):
        """Khởi chạy Phone Cam Server nội bộ (0% GPU) và mở hộp thoại lấy link cho điện thoại."""
        try:
            info = phone_cam.ensure_phone_cam_running()
        except (OSError, RuntimeError, ValueError, ImportError) as e:
            messagebox.showerror("Phone Cam", f"Không khởi chạy được máy chủ Phone Cam:\n{e}")
            return

        urls = info.get("phone_urls") or []
        main_url = urls[0] if urls else "https://127.0.0.1:8443/"
        stream_url = info.get("stream_url") or "http://127.0.0.1:8444/video"
        http_port = info.get("http_port", 8444)

        win = ctk.CTkToplevel(self.root)
        win.title("Kết nối Camera Điện Thoại (0% GPU)")
        win.geometry("540x430")
        win.resizable(False, False)
        win.configure(fg_color=C_BG)
        win.transient(self.root)

        card = ctk.CTkFrame(win, fg_color=C_CARD, corner_radius=12, border_width=1, border_color=C_BORDER)
        card.pack(fill="both", expand=True, padx=14, pady=14)

        ctk.CTkLabel(
            card, text="Dùng Camera Điện Thoại qua USB ADB hoặc Wi-Fi (0% GPU)",
            font=ctk.CTkFont("Segoe UI", 14, "bold"), text_color=C_TEXT,
        ).pack(anchor="w", padx=16, pady=(14, 4))
        ctk.CTkLabel(
            card,
            text="• Cách 1 (USB Android — Khuyên dùng, 1 bấm): Cắm cáp USB bật 'Gỡ lỗi USB', bấm nút xanh dương bên dưới.\n• Cách 2 (Wi-Fi / Hotspot laptop): Mở Safari/Chrome trên điện thoại truy cập link dưới đây:",
            font=ctk.CTkFont("Segoe UI", 12), text_color=C_MUTED, justify="left", wraplength=480,
        ).pack(anchor="w", padx=16, pady=(0, 8))

        url_box = ctk.CTkFrame(card, fg_color=C_SURFACE, corner_radius=8)
        url_box.pack(fill="x", padx=16, pady=(0, 6))
        url_ent = ctk.CTkEntry(url_box, border_width=0, fg_color="transparent", font=ctk.CTkFont("Consolas", 13, "bold"), text_color=C_SKY)
        url_ent.insert(0, main_url)
        url_ent.configure(state="readonly")
        url_ent.pack(side="left", fill="x", expand=True, padx=10, pady=6)

        def _copy_url():
            win.clipboard_clear()
            win.clipboard_append(main_url)
            status_lbl.configure(text=f"Đã sao chép: {main_url}", text_color=C_SKY)

        ctk.CTkButton(url_box, text="Sao chép", width=80, corner_radius=7, fg_color=C_INDIGO, command=_copy_url).pack(side="right", padx=6, pady=4)

        tok_q = f"?t={info.get('auth_token', '')}" if info.get("auth_token") else ""
        ctk.CTkLabel(
            card,
            text=f"• Nếu dùng Mobile Hotspot của laptop: mở https://192.168.137.1:{info.get('https_port', 8443)}/{tok_q}\n• Nếu trình duyệt báo chứng chỉ tự ký: chọn Nâng cao → Tiếp tục truy cập.",
            font=ctk.CTkFont("Segoe UI", 11), text_color=C_MUTED, justify="left", wraplength=480,
        ).pack(anchor="w", padx=16, pady=(0, 10))

        def _use_phone_cam_now():
            label = f"Phone Cam: {stream_url}"
            vals = list(self.cam_menu.cget("values") or [])
            if label not in vals:
                self.cam_menu.configure(values=[label] + vals)
            self.cam_var.set(label)
            self.open_camera()

        def _run_adb_1click():
            btn_adb.configure(state="disabled", text="Đang kết nối ADB USB...")
            status_lbl.configure(text="Đang kiểm tra cáp USB Android & mở cầu nối ADB...", text_color=C_SKY)

            def _worker():
                res = phone_cam.setup_adb_usb_tunnel(http_port=http_port, open_on_phone=True)

                def _apply():
                    if not win.winfo_exists():
                        return
                    btn_adb.configure(state="normal", text="Kết nối USB Android (ADB 1-Click)")
                    if res.get("ok"):
                        _use_phone_cam_now()
                        note = "Đã mở sẵn trang Camera trên điện thoại!" if res.get("opened_on_phone") else f"Hãy mở {res.get('phone_url')} trên Chrome điện thoại."
                        status_lbl.configure(
                            text=f"ADB USB ({res.get('serial')}) thông qua! {note}",
                            text_color=C_EMERALD,
                        )
                    else:
                        status_lbl.configure(text=f"Cảnh báo: {res.get('error')}", text_color=C_AMBER)

                self.ui_q.put(("call", _apply))

            threading.Thread(target=_worker, daemon=True).start()

        btn_adb = ctk.CTkButton(
            card,
            text="Kết nối USB Android (ADB 1-Click)",
            height=38,
            corner_radius=9,
            fg_color=C_INDIGO,
            hover_color=C_INDIGO_H,
            font=ctk.CTkFont("Segoe UI", 13, "bold"),
            command=_run_adb_1click,
        )
        btn_adb.pack(fill="x", padx=16, pady=(0, 10))

        status_lbl = ctk.CTkLabel(
            card,
            text="Đang chờ điện thoại bấm Bắt đầu truyền Camera...",
            font=ctk.CTkFont("Segoe UI", 12, "bold"),
            text_color=C_AMBER,
            wraplength=480,
            justify="left",
        )
        status_lbl.pack(anchor="w", padx=16, pady=(2, 10))

        btns = ctk.CTkFrame(card, fg_color="transparent")
        btns.pack(fill="x", padx=16, pady=(0, 14))

        ctk.CTkButton(
            btns,
            text="Dùng Phone Cam ngay",
            height=36,
            corner_radius=9,
            fg_color=C_EMERALD,
            font=ctk.CTkFont("Segoe UI", 13, "bold"),
            command=lambda: (_use_phone_cam_now(), win.destroy()),
        ).pack(side="left", fill="x", expand=True, padx=(0, 8))
        ctk.CTkButton(btns, text="Đóng", width=90, height=36, corner_radius=9, fg_color=C_SURFACE, hover_color=C_HOVER, command=win.destroy).pack(side="right")

        def _poll_status():
            if not win.winfo_exists():
                return
            st = info["relay"].stats()
            if st["connected"]:
                status_lbl.configure(
                    text=f"Đang nhận từ điện thoại: {st['width']}×{st['height']} • {st['fps']} FPS ({st['kb']} KB)",
                    text_color=C_EMERALD,
                )
            win.after(900, _poll_status)

        _poll_status()

    def open_camera(self):
        if getattr(self, "_closing", False):
            return
        raw_src = self.cam_entry.get().strip() if hasattr(self, "cam_entry") else ""
        src = cam_utils.parse_camera_source(raw_src, default=0)
        self._save_config()
        self.close_camera()
        with self.cam_lock:
            seq = int(getattr(self, "_cam_open_seq", 0)) + 1
            self._cam_open_seq = seq
            self._opening_cam_idx = src
        cams_snap = list(getattr(self, "available_cameras", []))

        def _open_cam_worker():
            rel_t = getattr(self, "_cam_release_thread", None)
            if rel_t is not None and rel_t is not threading.current_thread():
                try:
                    if rel_t.is_alive():
                        rel_t.join(timeout=0.8)
                except RuntimeError:
                    _LOG.debug("Bỏ qua lỗi (%s:217)", __name__, exc_info=True)
            cap = None
            try:
                if isinstance(src, str):
                    p_info = phone_cam.get_phone_cam_info()
                    if p_info and (src == p_info.get("stream_url") or "127.0.0.1:8444" in src):
                        cap = phone_cam.PhoneRelayCapture(p_info["relay"])
                    else:
                        cap = cv2.VideoCapture(src)
                        if cap.isOpened():
                            try:
                                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                            except (cv2.error, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                                _LOG.debug("Bỏ qua lỗi (%s:230)", __name__, exc_info=True)
                else:
                    cap = cv2.VideoCapture(src, cv2.CAP_DSHOW)
                    if not cap.isOpened():
                        try:
                            cap.release()
                        except (cv2.error, OSError, RuntimeError, AttributeError):
                            _LOG.debug("Bỏ qua lỗi giải phóng cap DSHOW (%s)", __name__, exc_info=True)
                        cap = cv2.VideoCapture(src)
                    if cap.isOpened():
                        for prop, val in (
                            (cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG")),
                            (cv2.CAP_PROP_FRAME_WIDTH, 1280),
                            (cv2.CAP_PROP_FRAME_HEIGHT, 720),
                            (cv2.CAP_PROP_FPS, 30),
                            (cv2.CAP_PROP_BUFFERSIZE, 1),
                        ):
                            try:
                                cap.set(prop, val)
                            except (cv2.error, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                                _LOG.debug("Bỏ qua lỗi (%s:246)", __name__, exc_info=True)
            except (cv2.error, OSError, RuntimeError, ValueError, TypeError, AttributeError) as e:
                if cap is not None:
                    try:
                        cap.release()
                    except (cv2.error, OSError, RuntimeError, AttributeError):
                        _LOG.debug("Bỏ qua lỗi giải phóng cap khi lỗi mở (%s)", __name__, exc_info=True)
                with self.cam_lock:
                    stale_err = seq != getattr(self, "_cam_open_seq", seq)
                    if not stale_err:
                        self._opening_cam_idx = None
                if not stale_err:
                    self.log_ai(f"Không mở được Camera {src}: {e}")
                return

            opened = cap is not None and cap.isOpened()
            loop_done = threading.Event()
            with self.cam_lock:
                stale = getattr(self, "_closing", False) or seq != self._cam_open_seq
                if not stale:
                    self._opening_cam_idx = None
                    if opened:
                        self.cap = cap
                        self.current_cam_idx = src
                        self._last_preview_fid = -1
                        self.latest_frame_ts = 0.0
                        self.cam_run = True
                        self._cam_loop_done = loop_done
            if stale or not opened:
                if cap is not None:
                    try:
                        cap.release()
                    except (cv2.error, OSError, RuntimeError, AttributeError):
                        _LOG.debug("Bỏ qua lỗi giải phóng cap stale (%s)", __name__, exc_info=True)
                if not stale:
                    self.log_ai(f"Không mở được Camera {src}")
                return
            threading.Thread(target=self._cam_loop, args=(cap, loop_done), daemon=True).start()
            cam_name = next((c["label"] for c in cams_snap if c["index"] == src), f"Camera {src}")
            self.log_ai(f"[Camera] Đã mở {cam_name}")

        threading.Thread(target=_open_cam_worker, daemon=True).start()

    def close_camera(self):
        with self.cam_lock:
            self._cam_open_seq = int(getattr(self, "_cam_open_seq", 0)) + 1
            self._opening_cam_idx = None
            self.cam_run = False
            self.current_cam_idx = None
            self.latest_frame = None
            self.latest_frame_ts = 0.0
            old_cap = self.cap
            self.cap = None
            loop_done = getattr(self, "_cam_loop_done", None)
            self._cam_loop_done = None
            if getattr(self, "_frame_ready", None) is not None:
                self._frame_ready.notify_all()
        if old_cap is not None:
            def _release_bg(c, ev):
                # Đợi vòng đọc _cam_loop thoát khỏi cap.read() trước khi release() để tránh crash DirectShow
                if ev is not None:
                    ev.wait(timeout=1.5)
                try:
                    c.release()
                except (cv2.error, OSError, RuntimeError, ValueError, AttributeError):
                    _LOG.debug("Bỏ qua lỗi (%s:294)", __name__, exc_info=True)

            t_rel = threading.Thread(target=_release_bg, args=(old_cap, loop_done), daemon=True)
            self._cam_release_thread = t_rel
            t_rel.start()

    def _cam_loop(self, cap, loop_done=None):
        fail_streak = 0
        try:
            while self.cam_run and self.cap is cap:
                try:
                    ok, frame = cap.read()
                except (cv2.error, OSError, RuntimeError, ValueError, TypeError, AttributeError) as e:
                    dbglog.log_debug_error("ERR_HW_CAM_READ", "Lỗi đọc khung hình từ camera", err=e)
                    break
                if ok and frame is not None:
                    fail_streak = 0
                    with self.cam_lock:
                        if not self.cam_run or self.cap is not cap:
                            return
                        self.latest_frame = frame
                        self.latest_frame_ts = time.monotonic()
                        self.frame_id += 1
                        if getattr(self, "_frame_ready", None) is not None:
                            self._frame_ready.notify_all()
                else:
                    if isinstance(cap, phone_cam.PhoneRelayCapture):
                        time.sleep(0.03)
                        continue
                    fail_streak += 1
                    if fail_streak >= 65 and self.cam_run and self.cap is cap:
                        self.log_ai("[Camera] Mất tín hiệu, đang tự kết nối lại...")
                        dbglog.log_debug_error("ERR_HW_CAM_STALL", "Camera mất tín hiệu liên tiếp, thử mở lại")
                        if getattr(self, "root", None) is not None:
                            try:
                                def reopen():
                                    if self.cap is cap and self.cam_run and not self._closing:
                                        self.open_camera()
                                self.ui_q.put(("call", lambda: self.root.after(600, reopen)))
                            except (RuntimeError, AttributeError, ValueError, TypeError):
                                _LOG.debug("Bỏ qua lỗi (%s:323)", __name__, exc_info=True)
                        break
                    time.sleep(0.03)
        finally:
            if loop_done is not None:
                loop_done.set()

    def _camera_is_live(self, now):
        stamp = getattr(self, "latest_frame_ts", 0.0) or 0.0
        return bool(getattr(self, "cam_run", False) and self.latest_frame is not None
                    and stamp > 0 and 0 <= now - stamp <= STALE_FRAME_SEC)

    def _fresh_slims_frame(self):
        with self.cam_lock:
            if not self._camera_is_live(time.monotonic()) or not getattr(self.latest_frame, "size", 0):
                return None, "Camera chưa có hình mới. Kiểm tra kết nối hoặc chọn ảnh từ tệp."
            key = (self.frame_id, self.latest_frame_ts)
            if key == getattr(self, "_last_slims_frame_key", None):
                return None, "Khung hình này đã được gửi. Chờ hình mới trước khi quét tiếp."
            frame = self.latest_frame.copy()
            self._last_slims_frame_key = key
            return frame, ""

    def _camera_sample(self, after_id=None, timeout=0.0, not_before=0.0, *, timestamp_only=False):
        """Snapshot pixels, sequence and timestamp under the same camera lock."""
        with self.cam_lock:
            if getattr(self, "_frame_ready", None) is None:
                self._frame_ready = threading.Condition(self.cam_lock)
            session = getattr(self, "_cam_open_seq", 0)

            def changed():
                return session != getattr(self, "_cam_open_seq", 0)

            def ready():
                return (self.latest_frame is not None
                        and (after_id is None or self.frame_id > after_id)
                        and float(getattr(self, "latest_frame_ts", 0.0) or 0.0) >= not_before)

            if timeout > 0 and not ready():
                self._frame_ready.wait_for(
                    lambda: changed() or not self.cam_run or ready(), timeout=timeout)
            if changed() or not ready():
                return None, after_id or 0, 0.0
            pixels = None if timestamp_only else self.latest_frame.copy()
            return pixels, self.frame_id, float(getattr(self, "latest_frame_ts", 0.0) or 0.0)

    def _get_frame(self):
        return self._camera_sample()[:2]

    def _get_frame_after(self, old_id, timeout=0.3):
        return self._camera_sample(after_id=old_id, timeout=timeout)[:2]

    def _update_preview(self):
        if getattr(self, "_closing", False):
            return
        try:
            now = time.monotonic()
            with self.cam_lock:
                cur_fid = int(getattr(self, "frame_id", 0))
                has_frame = self.latest_frame is not None
                last_ts = float(getattr(self, "latest_frame_ts", 0.0) or 0.0)
                is_live_snap = bool(
                    getattr(self, "cam_run", False)
                    and has_frame
                    and last_ts > 0.0
                    and 0.0 <= (now - last_ts) <= STALE_FRAME_SEC
                )

            if now - self.fps_last_time >= 1.0:
                last_fps_fid = int(getattr(self, "_last_fps_fid", 0))
                self.live_fps = max(0, cur_fid - last_fps_fid)
                self._last_fps_fid = cur_fid
                self.fps_last_time = now
                if getattr(self, "ai_engine", "hybrid") == "gemini":
                    roi_lbl = "Toàn T1 (Cloud)"
                else:
                    roi_lbl = {"auto": "Tự động", "bg_sub": "Tách nền ΔLab", "center": "Trung tâm", "full": "Toàn khung"}.get(self.roi_mode, "Tự động")
                zone_lbl = {
                    "bottom": "Dưới",
                    "top": "Trên",
                    "left": "Trái",
                    "right": "Phải",
                }.get(getattr(self, "scan_zone", "full"), "")
                z_part = f" · T1:{zone_lbl}" if zone_lbl else ""
                stale_part = (
                    "  •  Mất cam"
                    if (getattr(self, "cam_run", False) and last_ts > 0.0 and (now - last_ts) > PREVIEW_STALE_SEC)
                    else ""
                )
                self.cam_meta_lbl.configure(
                    text=f"ROI: {roi_lbl}{z_part} • {self.capture_delay_ms}ms • {self.live_fps} FPS{stale_part}"
                )
                if hasattr(self, "slims_cam_meta_lbl"):
                    self.slims_cam_meta_lbl.configure(text=f"{self.live_fps} FPS" if is_live_snap else "Mất hình")

            sz = getattr(self, "scan_zone", "full")
            zf = float(getattr(self, "scan_zone_frac", 0.52))
            zone_sig = (sz, round(zf, 2), self.roi_mode, getattr(self, "ai_engine", "hybrid"))
            need_draw = (
                has_frame
                and self._active_page in ("operate", "slims")
                and (self._active_page != "slims" or (getattr(self, "_slims_cam_visible", True)
                     and is_live_snap))
                and (cur_fid != getattr(self, "_last_preview_fid", -1) or zone_sig != getattr(self, "_last_preview_zone_sig", None))
            )
            if need_draw:
                frame, drawn_fid = self._get_frame()
            else:
                frame, drawn_fid = None, cur_fid

            if frame is not None:
                H, W = frame.shape[:2]
                scale = min(PREVIEW_W / float(max(1, W)), PREVIEW_H / float(max(1, H)))
                new_w = max(1, int(round(W * scale)))
                new_h = max(1, int(round(H * scale)))
                if getattr(self, "_last_prev_dims", None) != (new_w, new_h):
                    self._last_prev_dims = (new_w, new_h)
                    self.smooth_box = None
                    self.tracking_active = False

                prev = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_AREA)
                zx, zy, zw, zh = core.get_scan_zone_rect(prev, sz, zf)

                if self._active_page == "operate" and sz in ("bottom", "top", "left", "right"):
                    cv2.rectangle(prev, (zx + 2, zy + 2), (max(zx + 3, zx + zw - 3), max(zy + 3, zy + zh - 3)), (94, 212, 110), 2)
                    lbl_y = max(18, zy + 18) if (zy + 22) < new_h else max(14, new_h - 6)
                    cv2.putText(prev, "TRAM 1", (zx + 8, lbl_y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (94, 212, 110), 2)

                if self._active_page == "operate" and self.roi_mode in ("auto", "bg_sub") and getattr(self, "ai_engine", "hybrid") != "gemini":
                    self._preview_tick = int(getattr(self, "_preview_tick", 0)) + 1
                    if self._preview_tick % 2 == 1 or self.smooth_box is None:
                        if self.roi_mode == "bg_sub" and getattr(self, "_bg_ref_frame", None) is not None:
                            box = core.find_book_roi_bg_sub(prev, self._bg_ref_frame, scan_zone=sz, zone_frac=zf)
                            if box is None:
                                box = core.find_book_roi_fast(prev, self.smooth_box, scan_zone=sz, zone_frac=zf)
                        else:
                            box = core.find_book_roi_fast(prev, self.smooth_box, scan_zone=sz, zone_frac=zf)
                        if box is not None:
                            self.lost_frames = 0
                            if self.smooth_box is None:
                                self.smooth_box = list(box)
                            else:
                                ox, oy, ow, oh = [float(v) for v in self.smooth_box]
                                nx, ny, nw, nh = [float(v) for v in box]
                                ix0, iy0 = max(ox, nx), max(oy, ny)
                                ix1, iy1 = min(ox + ow, nx + nw), min(oy + oh, ny + nh)
                                inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
                                union = max(1.0, ow * oh + nw * nh - inter)
                                if (inter / union) < 0.30:
                                    self.smooth_box = list(box)
                                else:
                                    self.smooth_box = [0.25 * o + 0.75 * n for o, n in zip(self.smooth_box, box, strict=True)]
                        else:
                            self.lost_frames = int(getattr(self, "lost_frames", 0)) + 1
                            if self.lost_frames > 2:
                                self.tracking_active = False
                                self.smooth_box = None
                                self.tracked_roi_full = None
                    if self.smooth_box is not None:
                        bx, by, bw, bh = [int(v) for v in self.smooth_box]
                        self.tracking_active = True
                        self.tracked_roi_full = (int(bx * W / new_w), int(by * H / new_h),
                                                 int(bw * W / new_w), int(bh * H / new_h))
                        cv2.rectangle(prev, (bx, by), (bx + bw, by + bh), (241, 102, 99), 2)
                elif self._active_page == "operate":
                    self.tracking_active = False
                    self.tracked_roi_full = None
                    if sz in ("bottom", "top", "left", "right"):
                        if self.roi_mode == "center":
                            ux, uy, uw, uh = (zx + int(zw * 0.08), zy + int(zh * 0.08), max(1, int(zw * 0.84)), max(1, int(zh * 0.84)))
                            cv2.rectangle(prev, (ux, uy), (ux + uw, uy + uh), (241, 102, 99), 2)
                    else:
                        ux, uy, uw, uh = core.center_roi(prev) if self.roi_mode == "center" else (8, 8, max(1, new_w - 16), max(1, new_h - 16))
                        cv2.rectangle(prev, (ux, uy), (ux + uw, uy + uh), (241, 102, 99), 2)

                canvas = np.full((PREVIEW_H, PREVIEW_W, 3), (20, 14, 11), dtype=np.uint8)
                ox = (PREVIEW_W - new_w) // 2
                oy = (PREVIEW_H - new_h) // 2
                canvas[oy:oy + new_h, ox:ox + new_w] = prev

                rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
                pil_rgb = Image.fromarray(rgb)
                if self._active_page == "slims" and hasattr(self, "slims_cam_label"):
                    s_img = ctk.CTkImage(pil_rgb, size=getattr(self, "_slims_preview_size", (240, 135)))
                    self.slims_cam_label.configure(image=s_img)
                    self._cur_slims_cam_img = s_img
                else:
                    if getattr(self, "app_ui_mode", "refined") == "refined" and hasattr(self, "refined_cam_label"):
                        r_img = ctk.CTkImage(pil_rgb, size=getattr(self, "_station_image_size", (680, 382)))
                        self.refined_cam_label.configure(image=r_img)
                        self._cur_ref_cam_img = r_img
                    else:
                        img = ctk.CTkImage(pil_rgb, size=(PREVIEW_DISP_W, PREVIEW_DISP_H))
                        self.cam_label.configure(image=img)
                        self._cur_cam_img = img
                self._last_preview_fid = drawn_fid
                self._last_preview_zone_sig = zone_sig
        except (cv2.error, OSError, RuntimeError, ValueError, TypeError, AttributeError, tk.TclError):
            _LOG.debug("Bỏ qua lỗi (%s:478)", __name__, exc_info=True)
        finally:
            if not getattr(self, "_closing", False) and getattr(self, "root", None) is not None:
                self._preview_job = self.root.after(40, self._update_preview)
