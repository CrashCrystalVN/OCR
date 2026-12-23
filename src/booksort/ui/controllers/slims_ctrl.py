# -*- coding: utf-8 -*-
"""SLiMS async scan, save, and export controller."""

from __future__ import annotations

import logging
import os
import queue
import re
import sqlite3
import threading
import zipfile
import time
import tkinter as tk
from tkinter import filedialog, messagebox
import webbrowser

import customtkinter as ctk
import cv2
import numpy as np
from PIL import Image, ImageTk

from booksort.core import telemetry as _telemetry
from booksort.data import book_lookup as blookup
from booksort.hardware import camera_utils as cam_utils
from booksort.hardware.esp32_protocol import SERIAL_CRITICAL_CMDS as _SERIAL_CRITICAL_CMDS
from booksort.library import db as ldb
from booksort.library import digitization as ldig
from booksort.library import slims_exporter as sx
from booksort.library import standards as lstd
from booksort.ocr import core
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import copy
from tkinter import ttk
from booksort.ui.widgets import _TextboxEntryAdapter
from booksort.ui.theme import (
    C_AMBER, C_AMBER_H, C_BG, C_BORDER, C_CARD, C_EMERALD, C_EMERALD_H,
    C_HOVER, C_INDIGO, C_INDIGO_DK, C_INDIGO_DK_H, C_INDIGO_H, C_INK, C_MUTED,
    C_ROSE, C_ROSE_H, C_SIDEBAR, C_SKY, C_SKY_DK, C_SKY_DK_H, C_SKY_H,
    C_SURFACE, C_TEXT, PREVIEW_DISP_H, PREVIEW_DISP_W, PREVIEW_H, PREVIEW_W,
)
from booksort.vision import gemini_vision as gv

_LOG = logging.getLogger(__name__)

_EXTRA_VOUCHER_ERRORS: list[type[BaseException]] = [zipfile.BadZipFile]
try:
    from pypdf.errors import PyPdfError as _PyPdfError
    _EXTRA_VOUCHER_ERRORS.append(_PyPdfError)
except ImportError:
    pass
try:
    from openpyxl.utils.exceptions import InvalidFileException as _InvalidXlsxError
    _EXTRA_VOUCHER_ERRORS.append(_InvalidXlsxError)
except ImportError:
    pass
_VOUCHER_LOAD_ERRORS = (
    OSError, ValueError, TypeError, KeyError, RuntimeError, UnicodeError,
    *_EXTRA_VOUCHER_ERRORS,
)


class SlimsControllerMixin:
    def _slims_scan_camera(self):
        self._submit_slims_camera(False)

    def _slims_merge_camera(self):
        self._submit_slims_camera(isinstance(getattr(self, "_last_slims_info", None), dict))

    def _submit_slims_camera(self, merge):
        lock = getattr(self, "_slims_batch_lock", None)
        if lock is not None:
            with lock:
                inflight = int(getattr(self, "_slims_inflight", 0) or 0)
        else:
            inflight = int(getattr(self, "_slims_inflight", 0) or 0)
        if inflight >= 8:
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
            except (tk.TclError, AttributeError):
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
                    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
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
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error, cv2.error, AttributeError) as exc:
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
                self._slims_inflight = max(0, self._slims_inflight - 1)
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
        except _VOUCHER_LOAD_ERRORS as e:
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
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, RuntimeError) as e:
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
        except (tk.TclError, OSError, ValueError, TypeError, KeyError, RuntimeError) as e:
            messagebox.showwarning("Đã lưu · lỗi hiển thị", str(e))

    def _slims_source(self):
        return self.slims_src_seg.get() if hasattr(self, "slims_src_seg") else "Hóa đơn"

    def _get_slims_rows_for_export(self, source=None):
        from booksort.library import digitization as ld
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
        except (tk.TclError, sqlite3.Error, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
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
        except (OSError, UnicodeError, ValueError) as exc:
            messagebox.showerror(title, f"Lỗi khi xuất tệp:\n{exc}")
            return
        if open_file:
            try:
                os.startfile(path)
            except (OSError, AttributeError):
                _LOG.debug("Bỏ qua lỗi mở tệp (%s)", path, exc_info=True)
        messagebox.showinfo(title, ok_msg)

    def _slims_export_xlsx(self):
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
