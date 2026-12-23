# -*- coding: utf-8 -*-
"""
booksort/vision/slims_bg_worker.py - Pool biên mục Full SLiMS 37 trường chạy nền (4 luồng song song).

Cho phép luồng băng tải chính phân loại & gạt sách thời gian thực (< 1,5s) trong khi tự động
đẩy ảnh đã chụp vào hàng đợi nền để hoàn thiện hồ sơ biên mục SLiMS và lưu vào SQLite WAL.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import re
import sqlite3
import threading
import time
from typing import Callable
import logging

_LOG = logging.getLogger(__name__)


def _default_digitize(img_bgr, ocr_text: str = "") -> dict:
    from booksort.data import book_lookup as blookup
    from booksort.vision import gemini_vision as gv
    from booksort.library import digitization as ld

    cfg = gv.load_app_config()
    has_cloud = bool(str(cfg.get("openrouter_api_key") or "").strip() or str(cfg.get("gemini_api_key") or "").strip())
    gb_key = str(cfg.get("google_books_api_key") or "").strip()

    def _vision_cb(im):
        if not has_cloud:
            return None
        return gv.extract_slims_metadata(im, cfg=cfg, timeout=15.0, grounded_web=False)

    def _local_ocr_cb(im):
        try:
            from booksort.ocr import core as core
            if hasattr(core, "rapidocr_fallback_read"):
                return core.rapidocr_fallback_read(im, mode_key="mode7")
        except (ImportError, RuntimeError, ValueError, TypeError, OSError, AttributeError):
            _LOG.debug("Bỏ qua lỗi _local_ocr_cb", exc_info=True)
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
        if not has_cloud:
            return None
        return gv.enrich_slims_with_web_search(im, initial_fields=init_fields, cfg=cfg, timeout=3.5)

    _batch_dktq = ""
    _batch_prefix = ""
    _batch_seq = 1
    try:
        import os as _os
        _st = ld.InvoiceBatchManager(_os.environ.get("BOOKSORT_DATA_DIR") or __import__("booksort.core.paths", fromlist=["project_root"]).project_root()).get_state()
        _batch_dktq = str(_st.get("so_so_dktq") or "").strip()
        _batch_prefix = str(_st.get("dkcb_prefix") or "").strip()
        _batch_seq = max(1, int(_st.get("next_dkcb_seq") or 1))
    except (ImportError, OSError, ValueError, TypeError, AttributeError, KeyError):
        _LOG.debug("Bỏ qua lỗi đọc InvoiceBatchManager", exc_info=True)

    return ld.digitize_book_image(
        img_bgr=img_bgr,
        ocr_text=ocr_text,
        lookup_fn=_lookup_cb,
        invoice_items=None,
        invoice_header=None,
        vision_fn=_vision_cb if has_cloud else None,
        so_so_dktq=_batch_dktq,
        dkcb_prefix=_batch_prefix,
        next_dkcb_seq=_batch_seq,
        copy_count=1,
        web_enrich_fn=_web_enrich_cb if has_cloud else None,
        use_cover_cache=True,
        local_ocr_fn=_local_ocr_cb if (not str(ocr_text or "").strip() and not has_cloud) else None,
        parallel_web_enrich=True,
    )


def _default_db_getter():
    from booksort.library import db as ldb
    return ldb.get_db()


class BackgroundSlimsPool:
    """ThreadPool có giới hạn để biên mục Full SLiMS bất đồng bộ mà không chặn băng tải."""

    def __init__(
        self,
        max_workers: int = 6,
        max_pending: int = 96,
        digitize_fn: Callable = None,
        db_getter: Callable = None,
    ):
        self.max_workers = max(1, min(6, int(max_workers or 4)))
        self.max_pending = max(4, int(max_pending or 64))
        self._digitize_fn = digitize_fn or _default_digitize
        self._db_getter = db_getter or _default_db_getter
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="slims-bg")
        self._closed = False
        self._queued = 0
        self._in_flight = 0
        self._completed = 0
        self._failed = 0
        self._dropped = 0
        self._total_ms = 0
        self._last_title = ""
        self._last_error = ""

    def get_stats(self) -> dict:
        with self._lock:
            done_n = max(1, self._completed)
            return {
                "max_workers": self.max_workers,
                "max_pending": self.max_pending,
                "queued": self._queued,
                "in_flight": self._in_flight,
                "completed": self._completed,
                "failed": self._failed,
                "dropped": self._dropped,
                "avg_ms": int(self._total_ms / done_n) if self._completed > 0 else 0,
                "last_title": self._last_title,
                "last_error": self._last_error,
                "closed": self._closed,
            }

    def submit_callable(self, fn: Callable) -> bool:
        """Đưa một tác vụ SLiMS thủ công vào cùng pool có giới hạn."""
        with self._lock:
            if self._closed or (self._queued + self._in_flight) >= self.max_pending:
                self._dropped += 1
                return False
            self._queued += 1

        def _run():
            with self._lock:
                self._queued = max(0, self._queued - 1)
                self._in_flight += 1
            try:
                fn()
            finally:
                with self._lock:
                    self._in_flight = max(0, self._in_flight - 1)

        try:
            self._pool.submit(_run)
            return True
        except (RuntimeError, ValueError, TypeError, OSError):
            with self._lock:
                self._queued = max(0, self._queued - 1)
                self._dropped += 1
            return False

    def submit_scan(
        self,
        db_scan_id: int,
        scan_uid: str,
        img_bgr,
        ocr_text: str = "",
        on_done: Callable[[dict], None] | None = None,
    ) -> bool:
        """Đẩy 1 lượt quét băng tải vào hàng đợi biên mục Full SLiMS chạy nền (non-blocking)."""
        if img_bgr is None or getattr(img_bgr, "size", 0) == 0:
            return False
        with self._lock:
            if self._closed or (self._queued + self._in_flight) >= self.max_pending:
                self._dropped += 1
                return False
            try:
                img_copy = img_bgr.copy()
            except (MemoryError, AttributeError, ValueError, TypeError) as exc:
                self._dropped += 1
                _LOG.warning("Bỏ qua tác vụ SLiMS nền %s: không thể sao chép ảnh (%s)", scan_uid, exc)
                return False
            self._queued += 1

        def _worker():
            t0 = time.perf_counter()
            with self._lock:
                self._queued = max(0, self._queued - 1)
                self._in_flight += 1
            try:
                info = self._digitize_fn(img_copy, ocr_text=ocr_text) or {}
                ms = int((time.perf_counter() - t0) * 1000)
                shelf_detail = str(info.get("shelf_location_detail") or info.get("shelf_location") or "").strip()
                raw_meta = {
                    "title": str(info.get("title") or "").strip(),
                    "author": str(info.get("author") or "").strip(),
                    "co_authors": str(info.get("co_authors") or "").strip(),
                    "publisher": str(info.get("publisher") or "").strip(),
                    "publish_year": str(info.get("publish_year") or "").strip(),
                    "ddc": str(info.get("ddc") or "").strip(),
                    "bbk_code": str(info.get("bbk_code") or "").strip(),
                    "isbn": str(info.get("isbn") or "").strip(),
                    "price_vnd": info.get("price_vnd") or "",
                    "shelf_location_detail": shelf_detail,
                    "slims_record": info.get("slims_record") if isinstance(info.get("slims_record"), dict) else {},
                    "isbd_card": str(info.get("isbd_card") or ""),
                    "marc21_mrk": str(info.get("marc21_mrk") or ""),
                }
                # Không gửi giá trị rỗng/None vào merge=True để tránh xóa trắng metadata đang có trong DB.
                meta = {k: v for k, v in raw_meta.items() if v not in ("", None, {})}
                has_meaningful = bool(
                    meta.get("title") or meta.get("author") or meta.get("publisher")
                    or meta.get("isbn") or meta.get("price_vnd")
                )
                meta["slims_latency_ms"] = ms
                meta["slims_enriched"] = has_meaningful
                meta["scan_uid"] = scan_uid
                if meta.get("author") or meta.get("co_authors"):
                    meta["authors"] = ", ".join(x for x in (meta.get("author", ""), meta.get("co_authors", "")) if x)

                db = self._db_getter()
                if db is not None and int(db_scan_id or 0) > 0:
                    db.update_scan_metadata(int(db_scan_id), meta, merge=True, mark_reviewed=False)
                    if shelf_detail:
                        try:
                            with db.transaction() as conn:
                                conn.execute(
                                    "UPDATE scans SET shelf_location = ? WHERE id = ?",
                                    (shelf_detail, int(db_scan_id)),
                                )
                        except (sqlite3.Error, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                            _LOG.debug("Bỏ qua lỗi (%s:217)", __name__, exc_info=True)

                with self._lock:
                    self._completed += 1
                    self._total_ms += ms
                    self._last_title = meta.get("title") or str(ocr_text or "")
                    self._last_error = ""

                if on_done is not None:
                    try:
                        on_done(meta)
                    except (RuntimeError, ValueError, TypeError, KeyError, AttributeError, OSError):
                        _LOG.debug("Bỏ qua lỗi (%s:230)", __name__, exc_info=True)
            except (sqlite3.Error, RuntimeError, ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
                with self._lock:
                    self._failed += 1
                    self._last_error = str(exc)[:200]
            finally:
                with self._lock:
                    self._in_flight = max(0, self._in_flight - 1)

        try:
            self._pool.submit(_worker)
            return True
        except (RuntimeError, ValueError, TypeError, OSError):
            with self._lock:
                self._queued = max(0, self._queued - 1)
                self._dropped += 1
            return False

    def shutdown(self, wait: bool = False):
        with self._lock:
            self._closed = True
        try:
            self._pool.shutdown(wait=wait, cancel_futures=not wait)
        except (RuntimeError, OSError, TypeError):
            _LOG.debug("Bỏ qua lỗi (%s:252)", __name__, exc_info=True)


_GLOBAL_LOCK = threading.Lock()
_GLOBAL_POOL: BackgroundSlimsPool | None = None


def get_slims_bg_pool() -> BackgroundSlimsPool:
    global _GLOBAL_POOL
    with _GLOBAL_LOCK:
        if _GLOBAL_POOL is None or _GLOBAL_POOL.get_stats().get("closed"):
            _GLOBAL_POOL = BackgroundSlimsPool(max_workers=6, max_pending=96)
        return _GLOBAL_POOL
