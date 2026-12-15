# -*- coding: utf-8 -*-
"""Mixin ghi nhật ký quét (CSV + SQLite WAL + ảnh), kiểm kê, thống kê và mở Dashboard."""

import csv
import os
import threading
import time
import webbrowser
from tkinter import filedialog, messagebox

import cv2

import app_gui_ocr as core
import book_condition_compare as bcc
import gemini_vision as gv
import library_db as ldb
from booksort.core.shelf_locator import resolve_shelf_location
import logging

_LOG = logging.getLogger(__name__)


class ScanLoggingMixin:
    """Quản lý ghi log lượt quét, làm giàu sách từ Web, kiểm kê và thống kê KPI."""

    def _open_dashboard(self):
        try:
            import dashboard_server
            url = dashboard_server.ensure_dashboard_running(open_browser=True)
            self.log_ai(f"[Dashboard] Đã mở Live Dashboard tại {url}")
        except Exception as e:
            self.log_ai(f"[CẢNH BÁO] Không mở được Dashboard: {e}")

    def _open_judge_view(self):
        try:
            import webbrowser
            import dashboard_server
            url = dashboard_server.ensure_dashboard_running(open_browser=False)
            try:
                import firebase_sync as _fbs
                _fbs.schedule_judge_live_push()
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:40)", __name__, exc_info=True)
            judge_url = f"{url}/judge"
            webbrowser.open(judge_url)
            self.log_ai(f"[Dashboard] Đã mở Màn hình Ban Giám Khảo (chỉ xem) tại {judge_url}")
        except Exception as e:
            self.log_ai(f"[CẢNH BÁO] Không mở được Màn hình BGK: {e}")

    def _io_worker(self):
        """Luồng ghi đĩa & SQLite nền giúp _ai_worker không bị nghẽn bởi JPEG/CSV/DB I/O."""
        while True:
            item = self._io_q.get()
            if item is None:
                break
            scan, crop, cover_phash = item
            self._write_scan_log_sync(scan, crop, cover_phash)

    def _append_scan_log(self, scan: dict, crop=None):
        cover_phash = bcc.compute_cover_phash_from_array(crop) if (crop is not None and getattr(crop, "size", 0) > 0) else ""
        io_q = getattr(self, "_io_q", None)
        if io_q is not None:
            crop_copy = crop.copy() if (crop is not None and getattr(crop, "size", 0) > 0) else None
            io_q.put((dict(scan), crop_copy, cover_phash))
        else:
            self._write_scan_log_sync(scan, crop, cover_phash)

    def _write_scan_log_sync(self, scan: dict, crop=None, cover_phash: str = ""):
        img_rel = ""
        try:
            ts = time.strftime("%Y%m%d_%H%M%S")
            scan_id = f"{ts}_{scan['id']:03d}"
            if crop is not None and getattr(crop, "size", 0) > 0:
                os.makedirs(core.SCANS_DIR, exist_ok=True)
                img_name = f"{scan_id}.jpg"
                cv2.imwrite(os.path.join(core.SCANS_DIR, img_name), crop, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
                img_rel = os.path.join("scans", img_name)
            row = {
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "event": "scan",
                "scan_id": scan_id,
                "ocr_text": scan.get("text", ""),
                "bin": scan.get("bin", ""),
                "via": scan.get("via", ""),
                "ai_note": scan.get("note", ""),
                "ocr_conf": round(float(scan.get("conf", 0.0)), 3),
                "ocr_frames": 1,
                "ocr_agree": 1.0,
                "t_ocr_ms": int(scan.get("t_ocr", scan.get("t_cmd", 0))),
                "t_cls_ms": int(scan.get("t_cmd_send_ms", 0)),
                "t_cmd_ms": int(scan.get("t_cmd", scan.get("t_ocr", 0))),
                "ocr_bad": 0,
                "image": img_rel,
            }
            with self.csv_lock:
                if os.path.exists(core.SCAN_LOG_FILE) and os.path.getsize(core.SCAN_LOG_FILE) >= 5 * 1024 * 1024:
                    os.replace(core.SCAN_LOG_FILE, core.SCAN_LOG_FILE + ".1")
                new_file = not os.path.exists(core.SCAN_LOG_FILE)
                with open(core.SCAN_LOG_FILE, "a", newline="", encoding="utf-8-sig") as f:
                    w = csv.writer(f)
                    if new_file:
                        w.writerow(core.CSV_HEADER)
                    w.writerow([row.get(h, "") for h in core.CSV_HEADER])
            # Ghi đồng bộ trực tiếp vào SQLite WAL (Web Database thời gian thực)
            try:
                shelf_loc = resolve_shelf_location(
                    title=row["ocr_text"],
                    category=row["ai_note"],
                )["label"] if row["bin"] in ("1R", "2R", "PASS") else ""
                rec = ldb.get_db().record_scan({
                    "scan_uid": scan_id,
                    "scanned_at": row["time"],
                    "ocr_text": row["ocr_text"],
                    "bin": row["bin"],
                    "via": row["via"],
                    "ai_note": row["ai_note"],
                    "ocr_conf": row["ocr_conf"],
                    "latency_ms": row["t_cmd_ms"],
                    "mode_key": getattr(self, "active_mode", "mode1"),
                    "engine": getattr(self, "ai_engine", "hybrid"),
                    "image_path": img_rel,
                    "cover_phash": cover_phash,
                    "tier_hit": scan.get("tier_hit", ""),
                    "t0_ms": int(scan.get("t0_ms", 0) or 0),
                    "t1_ms": int(scan.get("t1_ms", 0) or 0),
                    "t2_ms": int(scan.get("t2_ms", 0) or 0),
                    "shelf_location": shelf_loc,
                    "metadata_json": scan.get("metadata") or scan.get("metadata_json") or scan.get("search_meta") or {},
                })
                if shelf_loc and hasattr(self, "log_ai"):
                    self.log_ai(f"[Vị trí kệ] {shelf_loc}")
                if (
                    row["bin"] in ("1R", "2R", "PASS")
                    and crop is not None
                    and getattr(crop, "size", 0) > 0
                    and isinstance(rec, dict)
                    and rec.get("id")
                    and not getattr(self, "_disable_slims_bg", False)
                ):
                    try:
                        cfg_bg = gv.load_app_config()
                        has_ck = bool(
                            str(cfg_bg.get("openrouter_api_key") or "").strip()
                            or str(cfg_bg.get("gemini_api_key") or "").strip()
                        )
                        if cfg_bg.get("slims_bg_auto_enrich", True) and has_ck:
                            from booksort.vision.slims_bg_worker import get_slims_bg_pool

                            def _on_bg_done(meta: dict):
                                if hasattr(self, "log_ai"):
                                    t_s = meta.get("title") or row["ocr_text"]
                                    au_s = meta.get("author") or "—"
                                    pb_s = meta.get("publisher") or "—"
                                    ddc_s = meta.get("ddc") or "—"
                                    self.log_ai(f"[SLiMS nền] {t_s} | {au_s} | {pb_s} | DDC {ddc_s}")

                            get_slims_bg_pool().submit_scan(
                                db_scan_id=int(rec["id"]),
                                scan_uid=scan_id,
                                img_bgr=crop,
                                ocr_text=row["ocr_text"],
                                on_done=_on_bg_done,
                            )
                    except Exception:
                        _LOG.debug("Bỏ qua lỗi (%s:161)", __name__, exc_info=True)
                du = getattr(self, "drive_uploader", None)
                if du is not None:
                    du.notify_scan_activity()
                try:
                    import firebase_sync as _fbs
                    _fbs.schedule_judge_live_push(ldb.get_db())
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:169)", __name__, exc_info=True)
            except Exception as e:
                try:
                    core.dbglog.log_debug_error("ERR_SCAN_DB_WRITE", "Ghi lượt quét vào SQLite thất bại", level="WARNING", err=e)
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:174)", __name__, exc_info=True)
        except Exception as e:
            try:
                core.dbglog.log_debug_error("ERR_SCAN_LOG_WRITE", "Ghi nhật ký quét CSV/ảnh thất bại", level="WARNING", err=e)
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:179)", __name__, exc_info=True)

    def label_last(self, truth_code):
        if not self.last_scan:
            return
        code = self.last_scan["bin"] if truth_code is None else truth_code
        is_ok = (code == self.last_scan["bin"])
        with self.stats_lock:
            self.stats["ok" if is_ok else "fix"] += 1
        if self.last_scan["text"]:
            mk = getattr(self, "active_mode", "mode1")
            self.store.add(self.last_scan["text"], code, src="user", mode_key=mk)
            cb = getattr(self, "cover_bank", None)
            lcrop = getattr(self, "_last_scan_crop", None)
            if cb is not None and lcrop is not None and getattr(lcrop, "size", 0) > 0 and not gv.is_generic_book_label(self.last_scan["text"]):
                try:
                    tight_l = core.VisualCoverBank.extract_tight_book_crop(lcrop, scan_zone="full")
                    if tight_l is None and min(lcrop.shape[:2]) >= 110:
                        tight_l = lcrop
                    if tight_l is not None:
                        cb.add_cover(tight_l, self.last_scan["text"], conf=0.98)
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:201)", __name__, exc_info=True)
            if code in ("1R", "2R", "PASS"):
                try:
                    ldb.get_db().upsert_learned(self.last_scan["text"], code, source="user", mode_key=mk)
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:206)", __name__, exc_info=True)
            threading.Thread(target=self._retrain_ml, daemon=True).start()
        self.log_ai(f"[OK] Đã xác nhận '{self.last_scan['text'][:40]}' -> {code}")
        self._refresh_stats()

    # ============================ KIỂM KÊ & THỐNG KÊ ============================
    def _refresh_stats(self):
        with self.stats_lock:
            ok, fix = self.stats["ok"], self.stats["fix"]
        total_cnt = int(getattr(self, "_total_scans_count", 0) or 0)
        total_ms = int(getattr(self, "_total_cmd_ms_sum", 0) or 0)
        if total_cnt > 0:
            total = total_cnt
            avg_t = int(total_ms / total_cnt)
        else:
            with self.scans_lock:
                hist = self.history
                total = len(hist)
                avg_t = int(sum(int(x.get("t_cmd", 0) or 0) for x in hist) / total) if total else 0
        acc = f"{ok/(ok+fix):.0%}" if (ok + fix) > 0 else "--"
        self.kpi_total.configure(text=str(total))
        self.kpi_acc.configure(text=acc)
        self.kpi_time.configure(text=f"{avg_t}ms")

    def _refresh_inventory(self):
        if hasattr(self.inventory, "_load"):
            self.inventory._load()
        for item in self.inv_tree.get_children():
            self.inv_tree.delete(item)
        total_all = 0
        for subj, counts in sorted(self.inventory.data.items()):
            g10 = counts.get("10", 0)
            g11 = counts.get("11", 0)
            g12 = counts.get("12", 0)
            g_other = counts.get("Khác", 0)
            tot = g10 + g11 + g12 + g_other
            total_all += tot
            self.inv_tree.insert("", "end", values=(subj, g10, g11, g12, g_other, tot))
        self.inv_total_lbl.configure(text=f"Tổng số sách đã kiểm kê: {total_all} cuốn")
        if hasattr(self, "_render_refined_inventory_cards"):
            self._render_refined_inventory_cards(total_all)
        m5_card = getattr(self, "_m5_ai_card", None)
        if m5_card is not None:
            if getattr(self, "active_mode", "mode1") == "mode5":
                m5_card.grid()
            else:
                m5_card.grid_remove()
        if hasattr(self, "_refresh_mode_rule_bar"):
            self._refresh_mode_rule_bar()

    def _export_inventory(self):
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["Môn học", "Lớp 10", "Lớp 11", "Lớp 12", "Khác", "Tổng"])
            for item in self.inv_tree.get_children():
                w.writerow(self.inv_tree.item(item, "values"))
        messagebox.showinfo("Xuất CSV", f"Đã lưu bảng kiểm kê tại:\n{path}")

    def _clear_inventory(self):
        if messagebox.askyesno("Xác nhận", "Xóa toàn bộ dữ liệu kiểm kê hiện tại?"):
            self.inventory.reset()
            try:
                ldb.get_db().reset_inventory()
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:273)", __name__, exc_info=True)
            self._refresh_inventory()

