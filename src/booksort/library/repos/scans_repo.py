# -*- coding: utf-8 -*-
"""Scan logging, verification, metadata updates, telemetry, and scan-to-book repository mixin."""

from __future__ import annotations

import csv
import datetime
import difflib
import hashlib
import io
import json
import logging
import os
import re
import sqlite3
import threading
import time
import unicodedata
import uuid

from booksort.library import condition_compare as bcc
from booksort.core.shelf_locator import resolve_shelf_location
from booksort.core.telemetry import build_scan_telemetry, summarize_telemetry
from booksort.library.dkcb_utils import (
    collect_dkcb_codes,
    expand_dkcb_range,
    format_dkcb_code,
    format_dkcb_segments,
    normalize_isbn,
    parse_dkcb_code,
)
from booksort.library.db_common import (
    BACKUPS_DIR,
    BASE_DIR,
    DEFAULT_DB_PATH,
    DEFAULT_GRADES,
    DEFAULT_SUBJECTS,
    SCHEMA_VERSION,
    STATION_STATS_CATEGORY,
    VALID_BINS,
    VALID_CONDITIONS,
    VALID_SCAN_BINS,
    _clean_bin,
    _clean_scan_bin,
    _compact_pattern_key,
    _expand_dkcb_range_str,
    _extract_slims_dict,
    _parse_dkcb_code,
    _safe_float,
    _safe_int,
    _validate_sql_ident,
    fuzzy_match_score,
    normalize_text,
    now_str,
)

_LOG = logging.getLogger("booksort.library.db")

class ScansRepoMixin:
    """Scan logging, verification, metadata updates, telemetry, and scan-to-book repository mixin."""

    def record_scan(self, scan: dict) -> dict:
        ts = str(scan.get("scanned_at") or scan.get("time") or now_str())
        uid = str(scan.get("scan_uid") or "").strip() or str(scan.get("scan_id") or "").strip()
        if not uid:
            uid = f"scan_{time.time_ns()}_{os.getpid()}_{uuid.uuid4().hex[:6]}"
        ocr_text = str(scan.get("ocr_text") or scan.get("text") or "").strip()
        bin_code = _clean_scan_bin(scan.get("bin"), "PASS")
        via = str(scan.get("via") or "").strip()
        ai_note = str(scan.get("ai_note") or scan.get("note") or "").strip()
        conf = _safe_float(scan.get("ocr_conf", scan.get("conf", 0.0)), 0.0)
        if conf > 1.0:
            conf = round(conf / 100.0, 4)
        lat_ms = max(0, _safe_int(scan.get("latency_ms", scan.get("t_cmd_ms", scan.get("t_cmd", 0))), 0))
        img_path = str(scan.get("image_path") or scan.get("image") or "").replace("\\", "/").strip()
        mode_key = str(scan.get("mode_key") or "mode1")
        engine = str(scan.get("engine") or ("openrouter" if "OpenRouter" in via else ("gemini" if "Gemini" in via else "easyocr")))
        book_id = _safe_int(scan.get("book_id"), None)

        cover_phash = str(scan.get("cover_phash") or "").strip()
        if not cover_phash and img_path:
            img_abs = self._resolve_scan_image_abs(img_path)
            cover_phash = bcc.compute_cover_phash(img_abs) if img_abs else ""

        tel = build_scan_telemetry({
            "via": via,
            "latency_ms": lat_ms,
            "tier_hit": scan.get("tier_hit", ""),
            "t0_ms": scan.get("t0_ms", 0),
            "t1_ms": scan.get("t1_ms", 0),
            "t2_ms": scan.get("t2_ms", 0),
        })

        shelf_loc = str(scan.get("shelf_location") or "").strip()
        if not shelf_loc and bin_code in ("1R", "2R", "PASS"):
            shelf_loc = resolve_shelf_location(title=ocr_text, category=ai_note)["label"]

        raw_meta = scan.get("metadata_json")
        if isinstance(raw_meta, str):
            try:
                meta_obj = json.loads(raw_meta) if raw_meta.strip() else {}
            except (json.JSONDecodeError, ValueError, TypeError):
                meta_obj = {}
        elif isinstance(raw_meta, dict):
            meta_obj = dict(raw_meta)
        else:
            meta_obj = {}
        for extra_src in (scan.get("metadata"), scan.get("search_meta")):
            if isinstance(extra_src, dict):
                for mk, mv in extra_src.items():
                    if mv not in (None, "", []):
                        meta_obj.setdefault(mk, mv)
        for mk in ("subject", "grade", "book_type", "series", "track", "volume", "publisher", "author", "authors", "language", "lookup_query"):
            mv = scan.get(mk)
            if mv not in (None, "", []):
                meta_obj.setdefault(mk, mv)
        if ocr_text and (not meta_obj.get("subject") or meta_obj.get("subject") == "Khác & Truyện" or not meta_obj.get("grade") or meta_obj.get("grade") == "Khác"):
            try:
                from booksort.ocr import core as _bc
                det_s, det_g = _bc.detect_subject_and_grade(ocr_text)
                if (not meta_obj.get("subject") or meta_obj.get("subject") == "Khác & Truyện") and det_s and det_s != "Khác & Truyện":
                    meta_obj["subject"] = det_s
                if (not meta_obj.get("grade") or meta_obj.get("grade") == "Khác") and det_g and det_g != "Khác":
                    meta_obj["grade"] = det_g
            except (ImportError, ValueError, TypeError, AttributeError):
                pass
        meta_json_str = json.dumps(meta_obj, ensure_ascii=False) if meta_obj else "{}"

        with self.transaction(immediate=True) as conn:
            tombstoned = conn.execute(
                "SELECT 1 FROM scan_tombstones WHERE scan_uid = ?", (uid,)
            ).fetchone()
            if tombstoned:
                return {}
            conn.execute(
                """
                INSERT OR IGNORE INTO scans(
                    scan_uid, scanned_at, book_id, ocr_text, bin, via, ai_note,
                    ocr_conf, latency_ms, mode_key, engine, image_path, cover_phash,
                    tier_hit, t0_ms, t1_ms, t2_ms, shelf_location, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid, ts, book_id, ocr_text, bin_code, via, ai_note, conf, lat_ms,
                    mode_key, engine, img_path, cover_phash,
                    tel["tier_hit"], tel["t0_ms"], tel["t1_ms"], tel["t2_ms"], shelf_loc,
                    meta_json_str,
                ),
            )
            row = conn.execute("SELECT * FROM scans WHERE scan_uid = ?", (uid,)).fetchone()
        return self._annotate_loan_due(dict(row)) if row else {}

    def get_telemetry_summary(self, limit: int = 500) -> dict:
        lim = max(1, min(5000, _safe_int(limit, 500)))
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT bin, via, latency_ms, tier_hit, t0_ms, t1_ms, t2_ms, scanned_at
                FROM scans
                ORDER BY id DESC
                LIMIT ?
                """,
                (lim,),
            ).fetchall()
        summary = summarize_telemetry(rows)
        summary["sample_limit"] = lim
        return summary

    def list_scans(self, q: str = "", bin_filter: str = "", mode_filter: str = "", page: int = 1, per_page: int = 30) -> dict:
        where = []
        params = []
        if q:
            ql = self._escape_like(q.strip())
            where.append("(ocr_text LIKE ? ESCAPE '\\' OR via LIKE ? ESCAPE '\\' OR ai_note LIKE ? ESCAPE '\\')")
            params.extend([ql, ql, ql])
        if bin_filter:
            where.append("bin = ?")
            params.append(_clean_scan_bin(bin_filter))
        mf = str(mode_filter or "").strip().lower()
        if mf in ("mode1", "mode2", "mode3", "mode4", "mode5", "mode6"):
            where.append("mode_key = ?")
            params.append(mf)
        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        page = max(1, int(page))
        per_page = max(1, min(200, int(per_page)))
        offset = (page - 1) * per_page

        with self.transaction() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM scans{where_sql}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM scans{where_sql} ORDER BY scanned_at DESC, id DESC LIMIT ? OFFSET ?",
                params + [per_page, offset],
            ).fetchall()
        return {
            "items": [dict(r) for r in rows],
            "total": int(total),
            "page": page,
            "per_page": per_page,
            "pages": max(1, (int(total) + per_page - 1) // per_page),
        }

    def verify_scan(self, scan_id: int, expected_bin: str, teach: bool = True) -> dict | None:
        raw_exp = str(expected_bin or "").strip().upper()
        if raw_exp not in ("1R", "2R", "PASS", "1L"):
            raise ValueError("expected_bin không hợp lệ: chỉ chấp nhận 1R, 2R hoặc PASS")
        exp = "1R" if raw_exp == "1L" else raw_exp
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM scans WHERE id = ?", (int(scan_id),)).fetchone()
            if not row:
                return None
            old_exp = str(row["expected_bin"] or "").strip().upper()
            was_verified = bool(row["verified"])
            conn.execute(
                "UPDATE scans SET expected_bin = ?, verified = 1 WHERE id = ?",
                (exp, int(scan_id)),
            )
            # Xác nhận lặp lại cùng nhãn không được cộng dồn thống kê/mẫu học nhiều lần
            repeat_same = bool(teach and was_verified and old_exp == exp)
            if teach and not repeat_same and (row["ocr_text"] or "").strip():
                mk = str(row["mode_key"] or "mode1").strip() or "mode1"
                ck = _compact_pattern_key(row["ocr_text"])
                if len(ck) >= 3:
                    pkey = f"{mk}::{ck}"
                    conn.execute(
                        """
                        INSERT INTO learned_patterns(pattern_key, display_text, target_bin, source, mode_key, hits, updated_at)
                        VALUES (?, ?, ?, 'web_verify', ?, 1, ?)
                        ON CONFLICT(pattern_key) DO UPDATE SET
                            target_bin=excluded.target_bin,
                            mode_key=excluded.mode_key,
                            hits=learned_patterns.hits + 1,
                            updated_at=excluded.updated_at
                        """,
                        (pkey, row["ocr_text"][:160], exp, mk, now_str()),
                    )
            updated = conn.execute("SELECT * FROM scans WHERE id = ?", (int(scan_id),)).fetchone()
        if teach:
            self._mirror_learned_json()
        return dict(updated)

    def delete_scan(self, scan_id: int) -> bool:
        with self.transaction() as conn:
            row = conn.execute("SELECT scan_uid, ocr_text FROM scans WHERE id = ?", (int(scan_id),)).fetchone()
            if not row:
                return False
            uid = str(row["scan_uid"] or "").strip()
            fp = self._scan_row_fingerprint(row["ocr_text"])
            cur = conn.execute("DELETE FROM scans WHERE id = ?", (int(scan_id),))
            if cur.rowcount > 0 and uid:
                conn.execute(
                    "INSERT OR REPLACE INTO scan_tombstones(scan_uid, deleted_at, row_fingerprint) VALUES (?, ?, ?)",
                    (uid, now_str(), fp),
                )
            return cur.rowcount > 0

    def get_scan_detail(self, scan_id: int) -> dict | None:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM scans WHERE id = ?", (int(scan_id),)).fetchone()
            if not row:
                return None
            item = dict(row)
            try:
                item["metadata"] = json.loads(item.get("metadata_json") or "{}")
            except (json.JSONDecodeError, ValueError, TypeError):
                item["metadata"] = {}
            linked_book = None
            if item.get("book_id"):
                b = conn.execute("SELECT * FROM books WHERE id = ?", (item["book_id"],)).fetchone()
                if b:
                    linked_book = dict(b)
            elif (item.get("ocr_text") or "").strip():
                nt = normalize_text(item["ocr_text"])
                if len(nt) >= 4:
                    b = conn.execute("SELECT * FROM books WHERE normalized_title = ? LIMIT 1", (nt,)).fetchone()
                    if b:
                        linked_book = dict(b)
            item["linked_book"] = linked_book
            return item

    def get_book_by_save_op(self, op_key: str, *, conn: sqlite3.Connection | None = None) -> dict | None:
        key = str(op_key or "").strip()
        if not key:
            return None
        sql = "SELECT b.* FROM book_save_ops o JOIN books b ON b.id = o.book_id WHERE o.op_key = ?"
        if conn is not None:
            row = conn.execute(sql, (key,)).fetchone()
            return self._annotate_loan_due(dict(row)) if row else None
        with self.transaction() as c:
            row = c.execute(sql, (key,)).fetchone()
        return self._annotate_loan_due(dict(row)) if row else None

    def link_book_save_op(self, op_key: str, book_id: int, *, conn: sqlite3.Connection | None = None) -> None:
        key = str(op_key or "").strip()
        if not key:
            return
        bid = int(book_id)

        def _link(c: sqlite3.Connection) -> None:
            row = c.execute("SELECT book_id FROM book_save_ops WHERE op_key = ?", (key,)).fetchone()
            if row is not None:
                if int(row["book_id"]) != bid:
                    raise ValueError(f"Không thể liên kết lại op_key {key!r} sang đầu sách khác")
                return
            c.execute(
                "INSERT INTO book_save_ops(op_key, book_id, created_at) VALUES (?, ?, ?)",
                (key, bid, now_str()),
            )

        if conn is not None:
            _link(conn)
        else:
            with self.transaction(immediate=True) as c:
                _link(c)

    def update_scan_metadata(self, scan_id: int, metadata: dict, merge: bool = False, mark_reviewed: bool = True) -> dict | None:
        with self.transaction() as conn:
            row = conn.execute("SELECT metadata_json, book_id FROM scans WHERE id = ?", (int(scan_id),)).fetchone()
            if not row:
                return None
            final_meta = {}
            if merge:
                try:
                    final_meta = json.loads(row["metadata_json"] or "{}")
                except (json.JSONDecodeError, ValueError, TypeError, AttributeError):
                    final_meta = {}
                for k, v in (metadata or {}).items():
                    if k == "authors" and isinstance(v, str):
                        final_meta["authors"] = [x.strip() for x in v.split(",") if x.strip()]
                    elif k == "key_topics" and isinstance(v, str):
                        final_meta["key_topics"] = [x.strip() for x in re.split(r"[|,;\n]", v) if x.strip()]
                    elif k in ("price_vnd", "publish_year", "page_count"):
                        final_meta[k] = _safe_int(v, None)
                    else:
                        final_meta[k] = v
                if mark_reviewed:
                    final_meta["edited_by_reviewer"] = True
                    final_meta["reviewed_at"] = now_str()
                    final_meta["reviewed_source"] = str((metadata or {}).get("reviewed_source") or "web")
                final_meta["updated_at"] = now_str()
            else:
                try:
                    old_meta = json.loads(row["metadata_json"] or "{}")
                    if not isinstance(old_meta, dict):
                        old_meta = {}
                except (json.JSONDecodeError, ValueError, TypeError):
                    old_meta = {}
                final_meta = dict(metadata or {})
                # Làm giàu hồ sơ không được xóa liên kết lưu trữ ảnh/cờ kiểm duyệt đã có
                for preserve_k in (
                    "drive_file_id", "drive_url", "drive_meta_file_id", "drive_subfolder",
                    "drive_uploaded_at", "drive_skipped", "local_deleted", "protected_by_catalog",
                    "edited_by_reviewer", "reviewed_at", "reviewed_source",
                ):
                    if not final_meta.get(preserve_k) and old_meta.get(preserve_k) not in (None, ""):
                        final_meta[preserve_k] = old_meta[preserve_k]

            conn.execute(
                "UPDATE scans SET metadata_json = ? WHERE id = ?",
                (json.dumps(final_meta, ensure_ascii=False), int(scan_id)),
            )
        return self.get_scan_detail(scan_id)

    def list_pending_drive_uploads(self, limit: int = 20) -> list:
        """Lấy danh sách các lượt quét còn file ảnh cục bộ và chưa được đánh dấu đã đẩy lên Drive."""
        lim = max(1, min(500, int(limit or 20)))
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM scans
                WHERE trim(coalesce(image_path, '')) != ''
                  AND coalesce(metadata_json, '') NOT LIKE '%"drive_file_id"%'
                ORDER BY id ASC
                LIMIT ?
                """,
                (lim,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_protected_image_basenames(self) -> set:
        """Tập tên file ảnh đang được dùng làm ảnh bìa kho sách hoặc ảnh đối chiếu mượn-trả (không xóa khỏi máy)."""
        protected = set()
        with self.transaction() as conn:
            for row in conn.execute(
                "SELECT cover_image FROM books WHERE trim(coalesce(cover_image, '')) != ''"
            ).fetchall():
                b = os.path.basename(str(row["cover_image"] or "").strip())
                if b:
                    protected.add(b)
            loan_cols = {
                c["name"] for c in conn.execute("PRAGMA table_info(loans)").fetchall()
            }
            img_cols = [c for c in ("borrow_image", "return_image", "compare_image") if c in loan_cols]
            if img_cols:
                sql = f"SELECT {', '.join(img_cols)} FROM loans"
                for row in conn.execute(sql).fetchall():
                    for col in img_cols:
                        b = os.path.basename(str(row[col] or "").strip())
                        if b:
                            protected.add(b)
        return protected

    def _resolve_scan_image_abs(self, image_path: str) -> str:
        if not image_path:
            return ""
        scans_root = os.path.abspath(os.path.join(self.base_dir, "scans"))
        cands = (
            image_path,
            os.path.join(self.base_dir, image_path),
            os.path.join(scans_root, os.path.basename(str(image_path))),
        )
        for raw in cands:
            try:
                cand_abs = os.path.abspath(raw)
                if os.path.isfile(cand_abs) and os.path.commonpath([scans_root, cand_abs]) == scans_root:
                    return cand_abs
            except ValueError:
                continue
        return ""

    def _save_scan_as_book_conn(
        self,
        conn: sqlite3.Connection,
        scan_id: int,
        overrides: dict = None,
        duplicate_action: str = "auto",
    ) -> tuple[dict | None, bool]:
        detail = self.get_scan_detail(scan_id)
        if not detail:
            return None, False
        meta = detail.get("metadata") or {}
        ov = overrides or {}
        title = str(ov.get("title") or meta.get("title") or detail.get("ocr_text") or "").strip()
        if not title:
            raise ValueError("Lượt quét chưa có tên sách hợp lệ để lưu vào Danh mục")

        authors = meta.get("authors") or []
        author_str = str(ov.get("author") or (", ".join(authors) if isinstance(authors, list) else str(authors))).strip()
        publisher_str = str(ov.get("publisher") or meta.get("publisher") or "").strip()
        cats = meta.get("categories") or []
        cat_str = ", ".join(cats) if isinstance(cats, list) else str(cats)
        isbn_raw = str(ov.get("isbn") or meta.get("isbn") or "").strip()
        isbn = normalize_isbn(isbn_raw) or None
        img_abs = self._resolve_scan_image_abs(detail.get("image_path") or "")
        cover_phash = detail.get("cover_phash") or (bcc.compute_cover_phash(img_abs) if img_abs else "")

        highlights = meta.get("cover_highlights") or []
        hl_str = " | ".join(highlights) if isinstance(highlights, list) else str(highlights)

        payload = {
            "title": title,
            "author": author_str,
            "publisher": publisher_str,
            "publish_year": ov.get("publish_year") or meta.get("publish_year"),
            "subject": ov.get("subject") or meta.get("subject") or "Khác & Truyện",
            "grade": ov.get("grade") or meta.get("grade") or "Khác",
            "category": ov.get("category") or cat_str or detail.get("ai_note") or "",
            "price_vnd": ov.get("price_vnd") if ov.get("price_vnd") not in (None, "") else meta.get("price_vnd"),
            "currency": meta.get("currency") or "VND",
            "default_bin": ov.get("default_bin") or detail.get("expected_bin") or detail.get("bin") or "PASS",
            "ppdvn_verified": bool(meta.get("ppdvn_verified")),
            "source": "scan_enriched" if meta else "scan",
            "total_copies": ov.get("total_copies", 1),
            "available_copies": ov.get("available_copies", 1),
            "condition_summary": meta.get("cover_condition") or "Tốt",
            "cover_image": detail.get("image_path") or "",
            "description": ov.get("description") or meta.get("summary") or "",
            "page_count": ov.get("page_count") or meta.get("page_count"),
            "language": meta.get("language") or "vi",
            "target_audience": meta.get("target_audience") or "",
            "key_topics": meta.get("key_topics") or [],
            "notes": meta.get("registration_no") and f"Số ĐKXB: {meta.get('registration_no')}" or "",
            "cover_phash": cover_phash,
        }
        if isbn is not None:
            payload["isbn"] = isbn
        elif "isbn" in ov:
            payload["isbn"] = None

        # Trường hợp 1: Chính lượt quét này đã được lưu trước đó -> chỉ cập nhật thông tin, không cộng đúp!
        if detail.get("book_id") and duplicate_action != "new_edition":
            existing_self = self.get_book(detail["book_id"], conn=conn)
            if existing_self:
                meta_author = ", ".join(authors) if isinstance(authors, list) else str(authors or "")
                if not str(ov.get("author") or "").strip() and not str(meta_author).strip():
                    payload["author"] = str(existing_self.get("author") or "")
                if not str(ov.get("publisher") or "").strip() and not str(meta.get("publisher") or "").strip():
                    payload["publisher"] = str(existing_self.get("publisher") or "")
                if not str(ov.get("isbn") or "").strip() and not str(meta.get("isbn") or "").strip():
                    payload["isbn"] = existing_self.get("isbn")
                payload["total_copies"] = existing_self["total_copies"]
                payload["available_copies"] = existing_self["available_copies"]
                book = self.update_book(existing_self["id"], payload, conn=conn)
                conn.execute(
                    "UPDATE books SET cover_phash=?, subtitle=?, cover_highlights=? WHERE id=?",
                    (cover_phash, str(meta.get("subtitle") or meta.get("edition_series") or ""), hl_str, book["id"]),
                )
                return self.get_book(book["id"], conn=conn), False

        # Trường hợp 2: Kiểm tra trùng ấn bản qua find_book_by_isbn -> find_book_by_edition_key trong cùng transaction
        matched_book = None
        if duplicate_action != "new_edition":
            if isbn:
                matched_book = self.find_book_by_isbn(isbn, conn=conn)
            if matched_book is None:
                matched_book = self.find_book_by_edition_key(
                    payload,
                    conn=conn,
                    match_partial_meta=True,
                )

        if matched_book is not None:
            if duplicate_action == "skip_copy":
                payload["total_copies"] = int(matched_book["total_copies"])
                payload["available_copies"] = int(matched_book["available_copies"])
            else:
                payload["total_copies"] = int(matched_book["total_copies"]) + 1
                payload["available_copies"] = int(matched_book["available_copies"]) + 1
            book = self.update_book(matched_book["id"], payload, conn=conn)
            was_created = False
        else:
            book = self.create_book(payload, conn=conn)
            was_created = True

        conn.execute(
            "UPDATE books SET cover_phash=?, subtitle=?, cover_highlights=? WHERE id=?",
            (cover_phash, str(meta.get("subtitle") or meta.get("edition_series") or ""), hl_str, book["id"]),
        )
        conn.execute(
            "UPDATE scans SET book_id = ?, cover_phash = ? WHERE id = ?",
            (book["id"], cover_phash, int(scan_id)),
        )
        return self.get_book(book["id"], conn=conn), was_created

    def save_scan_as_book(self, scan_id: int, overrides: dict = None, duplicate_action: str = "auto") -> dict | None:
        """
        Lưu 1 lượt quét vào Danh mục Đầu sách (bảng books) với cơ chế chống trùng lặp 3 tầng:
          - Nếu lượt quét `scan_id` đã từng liên kết `book_id` -> chỉ cập nhật thông tin, KHÔNG cộng đúp số lượng.
          - Nếu cùng ISBN -> cùng 1 ấn bản -> cộng +1 bản (trừ khi duplicate_action='skip_copy').
          - Nếu cùng tên sách NHƯNG KHÁC tác giả HOẶC KHÁC NXB HOẶC KHÁC bìa (pHash distance > 18)
            -> tạo ĐẦU SÁCH / ẤN BẢN MỚI riêng biệt (không gộp nhầm 2 cuốn khác bìa/tác giả!).
          - Nếu cùng tên + cùng tác giả/NXB + bìa giống nhau -> cộng +1 bản vào đầu sách hiện có.
        """
        with self.transaction(immediate=True) as conn:
            book, _ = self._save_scan_as_book_conn(conn, scan_id, overrides=overrides, duplicate_action=duplicate_action)
            return book

    def import_scans_to_books(self) -> dict:
        """Tự động đưa toàn bộ các lượt quét sách hợp lệ chưa lưu sang Danh mục Đầu sách (có chống trùng lặp thông minh)."""
        imported = 0
        merged = 0
        skipped = 0
        with self.transaction() as conn:
            rows = [dict(r) for r in conn.execute("SELECT id, book_id, bin, ocr_text, metadata_json FROM scans WHERE book_id IS NULL ORDER BY id ASC").fetchall()]
        for r in rows:
            if str(r.get("bin") or "").upper() in ("REJECT", "STOP", "EMPTY"):
                skipped += 1
                continue
            try:
                m = json.loads(r.get("metadata_json") or "{}")
            except (json.JSONDecodeError, ValueError, TypeError):
                m = {}
            if m.get("is_book") is False:
                skipped += 1
                continue
            title = str(m.get("title") or r.get("ocr_text") or "").strip()
            nt = normalize_text(title)
            if not nt or len(nt) < 3 or "khong phai sach" in nt:
                skipped += 1
                continue
            try:
                with self.transaction(immediate=True) as conn:
                    book, was_created = self._save_scan_as_book_conn(conn, r["id"])
                if not book:
                    skipped += 1
                elif was_created:
                    imported += 1
                else:
                    merged += 1
            except (sqlite3.Error, ValueError, TypeError, OSError, RuntimeError) as exc:
                _LOG.warning("Không thể nhập lượt quét #%s sang books: %s", r.get("id"), exc, exc_info=True)
                skipped += 1
        return {"created_titles": imported, "merged_copies": merged, "skipped": skipped}

