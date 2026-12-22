# -*- coding: utf-8 -*-
"""Station live preview, conveyor route tracker, recent list, and inventory card mixin."""

from __future__ import annotations

import copy
import io
import logging
import math
import os
import queue
import re
import struct
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import cv2
import numpy as np
from PIL import Image
import customtkinter as ctk

from booksort.core.config import collect_app_config
from booksort.data import book_lookup as blookup
from booksort.data import drive_cache_sync as dsync
from booksort.hardware import camera_utils as cam_utils
from booksort.hardware import phone_cam_server as phone_cam
from booksort.hardware.route_tracker import get_route_tracker, resolve_app_route_ttl_s
from booksort.library import db as ldb
from booksort.ocr import core as core
from booksort.ui.log_formatter import (
    _LOG_PILL_STYLE,
    _friendly_bin_name,
    _friendly_via_label,
    format_friendly_log_entry,
)
from booksort.ui.theme import (
    C_AMBER, C_AMBER_H, C_BG, C_BORDER, C_CARD, C_EMERALD, C_EMERALD_H,
    C_HOVER, C_INDIGO, C_INDIGO_DK, C_INDIGO_DK_H, C_INDIGO_H, C_INK, C_MUTED,
    C_ROSE, C_ROSE_H, C_SIDEBAR, C_SKY, C_SKY_DK, C_SKY_DK_H, C_SKY_H,
    C_SURFACE, C_TEXT, MAX_HISTORY_ITEMS, PREVIEW_DISP_H, PREVIEW_DISP_W,
    PREVIEW_H, PREVIEW_W,
)
from booksort.vision import gemini_vision as gv

_LOG = logging.getLogger("booksort.ui.desktop_app")

class StationViewMixin:
    """Station live preview, conveyor route tracker, recent list, and inventory card mixin."""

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

