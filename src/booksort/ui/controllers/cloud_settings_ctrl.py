# -*- coding: utf-8 -*-
"""Cloud AI provider/model settings, API key visibility, diagnostics, and Drive sync mixin."""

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

class CloudSettingsMixin:
    """Cloud AI provider/model settings, API key visibility, diagnostics, and Drive sync mixin."""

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
        except tk.TclError:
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
            except (OSError, RuntimeError, ValueError, TypeError) as e:
                res = {"ok": False, "available": [], "results": [], "fastest": "", "error": str(e)}
            self.ui_q.put(("models_checked", res))

        try:
            from booksort.vision.slims_bg_worker import get_slims_bg_pool
            if not get_slims_bg_pool().submit_callable(_worker):
                threading.Thread(target=_worker, daemon=True).start()
        except (ImportError, RuntimeError, AttributeError):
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
        except (ImportError, RuntimeError, AttributeError):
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
        except (ImportError, RuntimeError, AttributeError):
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
        except (ImportError, RuntimeError, AttributeError):
            threading.Thread(target=_worker, daemon=True).start()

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
        except (ImportError, RuntimeError, AttributeError):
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
        except (OSError, AttributeError):
            messagebox.showinfo("Drive Script", f"Mở file sau và dán lên script.google.com:\n{p}")

