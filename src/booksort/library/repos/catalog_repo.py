# -*- coding: utf-8 -*-
"""Books catalog CRUD, SLiMS upsert, public catalog, and suggestion repository mixin."""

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

class CatalogRepoMixin:
    """Books catalog CRUD, SLiMS upsert, public catalog, and suggestion repository mixin."""

    def list_books(
        self, q: str = "", subject: str = "", grade: str = "", default_bin: str = "",
        ppdvn_only: bool = False, page: int = 1, per_page: int = 25,
    ) -> dict:
        where = []
        params = []
        if q:
            qn = normalize_text(q)
            ql = self._escape_like(q.strip())
            if qn:
                where.append(
                    "(normalized_title LIKE ? ESCAPE '\\' OR title LIKE ? ESCAPE '\\'"
                    " OR isbn LIKE ? ESCAPE '\\' OR publisher LIKE ? ESCAPE '\\'"
                    " OR author LIKE ? ESCAPE '\\')"
                )
                params.extend([self._escape_like(qn), ql, ql, ql, ql])
            else:
                where.append(
                    "(title LIKE ? ESCAPE '\\' OR isbn LIKE ? ESCAPE '\\'"
                    " OR publisher LIKE ? ESCAPE '\\' OR author LIKE ? ESCAPE '\\')"
                )
                params.extend([ql, ql, ql, ql])
        if subject:
            where.append("subject = ?")
            params.append(subject)
        if grade:
            where.append("grade = ?")
            params.append(grade)
        if default_bin:
            where.append("default_bin = ?")
            params.append(_clean_bin(default_bin))
        if ppdvn_only:
            where.append("ppdvn_verified = 1")

        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        page = max(1, int(page))
        per_page = max(1, min(200, int(per_page)))
        offset = (page - 1) * per_page

        with self.transaction() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM books{where_sql}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM books{where_sql} ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
                params + [per_page, offset],
            ).fetchall()
        return {
            "items": [dict(r) for r in rows],
            "total": int(total),
            "page": page,
            "per_page": per_page,
            "pages": max(1, (int(total) + per_page - 1) // per_page),
        }

    def get_book(self, book_id: int, *, conn: sqlite3.Connection | None = None) -> dict | None:
        if conn is not None:
            row = conn.execute("SELECT * FROM books WHERE id = ?", (int(book_id),)).fetchone()
            return self._annotate_loan_due(dict(row)) if row else None
        with self.transaction() as c:
            row = c.execute("SELECT * FROM books WHERE id = ?", (int(book_id),)).fetchone()
            return self._annotate_loan_due(dict(row)) if row else None

    def get_book_detail(self, book_id: int) -> dict | None:
        book = self.get_book(book_id)
        if not book:
            return None
        with self.transaction() as conn:
            loans = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM loans WHERE book_id = ? ORDER BY id DESC LIMIT 20", (int(book_id),)
                ).fetchall()
            ]
            scans = [
                dict(r) for r in conn.execute(
                    "SELECT id, scanned_at, bin, via, ocr_conf, latency_ms, image_path FROM scans WHERE book_id = ? ORDER BY id DESC LIMIT 10",
                    (int(book_id),),
                ).fetchall()
            ]
        book["loans"] = loans
        book["scans"] = scans
        return book

    def ensure_seed_book(self, data: dict) -> dict:
        """Nhiều ảnh huấn luyện cùng nhãn không làm tăng kho sách."""
        with self.transaction(immediate=True) as conn:
            row = conn.execute(
                "SELECT * FROM books WHERE source='seed_cover' AND normalized_title=? "
                "AND (isbn IS NULL OR isbn='') ORDER BY id LIMIT 1",
                (normalize_text(data["title"]),),
            ).fetchone()
            if row is not None:
                return self._annotate_loan_due(dict(row))
            return self.create_book({**data, "source": "seed_cover"}, conn=conn)

    def find_book_by_isbn(self, isbn: str, *, conn: sqlite3.Connection | None = None) -> dict | None:
        """Tìm đầu sách theo ISBN đã chuẩn hóa (loại trừ `seed_cover`)."""
        n = normalize_isbn(isbn)
        if not n:
            return None
        sql = (
            "SELECT * FROM books "
            "WHERE REPLACE(REPLACE(REPLACE(UPPER(COALESCE(isbn, '')), '-', ''), ' ', ''), '.', '') = ? "
            "AND COALESCE(source, '') != 'seed_cover' ORDER BY id ASC LIMIT 1"
        )
        if conn is not None:
            row = conn.execute(sql, (n,)).fetchone()
            return self._annotate_loan_due(dict(row)) if row else None
        with self.transaction() as c:
            row = c.execute(sql, (n,)).fetchone()
            return self._annotate_loan_due(dict(row)) if row else None

    def find_book_by_edition_key(
        self,
        data: dict,
        *,
        conn: sqlite3.Connection | None = None,
        match_partial_meta: bool = False,
    ) -> dict | None:
        """Tìm đầu sách trùng ấn bản theo edition_key / (normalized_title, author, publisher, publish_year, grade, volume, curriculum)."""
        if not isinstance(data, dict):
            return None
        slims = _extract_slims_dict(data.get("slims_json") or data.get("slims_record"))
        title = str(data.get("title") or slims.get("Nhan đề (Tên sách)") or "").strip()
        nt = normalize_text(title)
        if not nt:
            return None
        author = str(data.get("author") or slims.get("Tác giả chính") or slims.get("Đồng tác giả") or "").strip()
        publisher = str(data.get("publisher") or slims.get("Nhà XB") or "").strip()
        na = normalize_text(author)
        npub = normalize_text(publisher)
        pub_year = _safe_int(data.get("publish_year") or slims.get("Năm XB"), None)
        grade = str(data.get("grade") or "").strip()
        volume = normalize_text(data.get("volume") or slims.get("Tập") or "")
        curriculum = normalize_text(data.get("curriculum") or data.get("series") or slims.get("Tùng Thư") or "")
        q_isbn = normalize_isbn(data.get("isbn"))
        q_phash = str(data.get("cover_phash") or "").strip()
        ed_key = f"{nt}|{na}|{npub}"

        sql = (
            "SELECT * FROM books WHERE (edition_key = ? OR normalized_title = ?) "
            "AND COALESCE(source, '') != 'seed_cover' ORDER BY id ASC"
        )
        if conn is not None:
            rows = conn.execute(sql, (ed_key, nt)).fetchall()
        else:
            with self.transaction() as c:
                rows = c.execute(sql, (ed_key, nt)).fetchall()

        for row in rows:
            c = dict(row)
            if normalize_text(c.get("title") or "") != nt:
                continue
            ca = normalize_text(c.get("author") or "")
            cp = normalize_text(c.get("publisher") or "")
            if match_partial_meta:
                if na and ca and na != ca and (na not in ca and ca not in na):
                    continue
                if npub and cp and npub != cp and (npub not in cp and cp not in npub):
                    continue
            else:
                if na != ca or npub != cp:
                    continue
            c_isbn = normalize_isbn(c.get("isbn"))
            if q_isbn and c_isbn and c_isbn != q_isbn:
                continue
            c_phash = str(c.get("cover_phash") or "").strip()
            if q_phash and c_phash and bcc.phash_distance(q_phash, c_phash) > 18:
                continue
            c_slims = _extract_slims_dict(c.get("slims_json"))
            c_year = _safe_int(c.get("publish_year") or c_slims.get("Năm XB"), None)
            if pub_year is not None and c_year is not None and int(pub_year) != int(c_year):
                continue
            c_grade = str(c.get("grade") or "").strip()
            if grade and grade != "Khác" and c_grade and c_grade != "Khác" and grade != c_grade:
                continue
            c_vol = normalize_text(c_slims.get("Tập") or "")
            c_curr = normalize_text(c_slims.get("Tùng Thư") or "")
            if volume and c_vol and volume != c_vol:
                continue
            if curriculum and c_curr and curriculum != c_curr:
                continue
            return c
        return None

    def create_book(self, data: dict, *, conn: sqlite3.Connection | None = None) -> dict:
        title = str(data.get("title") or "").strip()
        if not title:
            raise ValueError("Tên sách (title) không được để trống")
        raw_isbn = str(data.get("isbn") or "").strip() or None
        isbn_clean = normalize_isbn(raw_isbn) if raw_isbn else ""
        isbn = isbn_clean or raw_isbn
        total_copies = max(0, _safe_int(data.get("total_copies"), 1))
        avail_copies = data.get("available_copies")
        avail_copies = total_copies if avail_copies in (None, "") else max(0, min(total_copies, _safe_int(avail_copies, total_copies)))
        price_vnd = _safe_int(data.get("price_vnd"), None)
        pub_year = _safe_int(data.get("publish_year"), None)
        page_count = _safe_int(data.get("page_count"), None)
        kt = data.get("key_topics") or ""
        if isinstance(kt, list):
            kt = " | ".join(str(x).strip() for x in kt if str(x).strip())
        raw_slims = data.get("slims_json")
        slims_dict = _extract_slims_dict(raw_slims)
        if isinstance(raw_slims, dict):
            slims_json_str = json.dumps(raw_slims, ensure_ascii=False)
        elif isinstance(raw_slims, str) and raw_slims.strip():
            slims_json_str = raw_slims.strip()
        else:
            slims_json_str = "{}"
        ts = now_str()
        source_val = str(data.get("source") or "manual").strip()
        author_str = str(data.get("author") or "").strip()
        publisher_str = str(data.get("publisher") or "").strip()
        edition_key = isbn or f"{normalize_text(title)}|{normalize_text(author_str)}|{normalize_text(publisher_str)}"

        shelf_loc = str(data.get("shelf_location") or "").strip()
        if not shelf_loc:
            shelf_loc = resolve_shelf_location(
                title=title,
                subject=str(data.get("subject") or "").strip(),
                grade=str(data.get("grade") or "").strip(),
                category=str(data.get("category") or "").strip(),
            )["label"]

        def _insert(c: sqlite3.Connection):
            if isbn_clean:
                row_dup = c.execute(
                    "SELECT id FROM books WHERE REPLACE(REPLACE(REPLACE(UPPER(COALESCE(isbn, '')), '-', ''), ' ', ''), '.', '') = ? LIMIT 1",
                    (isbn_clean,),
                ).fetchone()
                if row_dup:
                    raise sqlite3.IntegrityError("UNIQUE constraint failed: books.isbn")
            cur = c.execute(
                """
                INSERT INTO books(
                    isbn, edition_key, title, normalized_title, author, publisher, publish_year,
                    subject, grade, category, price_vnd, currency, default_bin,
                    ppdvn_verified, source, total_copies, available_copies,
                    condition_summary, cover_image, description, page_count,
                    language, target_audience, key_topics, notes, slims_json, shelf_location, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    isbn,
                    edition_key,
                    title,
                    normalize_text(title),
                    author_str,
                    publisher_str,
                    pub_year,
                    str(data.get("subject") or "Khác & Truyện").strip(),
                    str(data.get("grade") or "Khác").strip(),
                    str(data.get("category") or "").strip(),
                    price_vnd,
                    str(data.get("currency") or "VND").strip(),
                    _clean_bin(data.get("default_bin"), "PASS"),
                    1 if data.get("ppdvn_verified") else 0,
                    source_val,
                    total_copies,
                    avail_copies,
                    str(data.get("condition_summary") or "Tốt").strip(),
                    str(data.get("cover_image") or "").strip(),
                    str(data.get("description") or data.get("summary") or "").strip(),
                    page_count,
                    str(data.get("language") or "vi").strip(),
                    str(data.get("target_audience") or "").strip(),
                    str(kt).strip(),
                    str(data.get("notes") or "").strip(),
                    slims_json_str,
                    shelf_loc,
                    ts,
                    ts,
                ),
            )
            new_id = cur.lastrowid
            if source_val != "seed_cover" and (total_copies > 0 or slims_dict):
                synced_slims, book_codes, _ = self._sync_book_dkcb_conn(
                    c,
                    int(new_id),
                    total_copies,
                    slims_dict,
                    allocate_missing=True,
                    ensure_dkcb=bool(data.get("ensure_dkcb", True)),
                    ts=ts,
                )
                if book_codes or synced_slims != slims_dict:
                    c.execute(
                        "UPDATE books SET slims_json = ? WHERE id = ?",
                        (json.dumps(synced_slims, ensure_ascii=False), int(new_id)),
                    )
            self._sync_book_fts_conn(c, new_id)
            return c.execute("SELECT * FROM books WHERE id = ?", (new_id,)).fetchone()

        if conn is not None:
            row = _insert(conn)
        else:
            with self.transaction(immediate=True) as c:
                row = _insert(c)
        self.log_event("INFO", "DB", "BOOK_CREATED", f"Thêm đầu sách: {title}", {"book_id": row["id"], "isbn": isbn})
        self._sync_book_subject_inventory(row["subject"], row["grade"], conn=conn)
        return self._annotate_loan_due(dict(row))

    def _sync_book_subject_inventory(self, subject: str, grade: str, *, conn: sqlite3.Connection | None = None):
        """Đồng bộ tổng số bản trong bảng `books` sang bảng kiểm kê `inventory` (12 môn x 3 khối)."""
        subj = str(subject or "").strip()
        gr = str(grade or "").strip()
        if subj not in DEFAULT_SUBJECTS or gr not in DEFAULT_GRADES:
            return

        def _sync(c: sqlite3.Connection):
            book_sum = c.execute(
                "SELECT COALESCE(SUM(total_copies), 0) FROM books "
                "WHERE subject = ? AND grade = ? AND COALESCE(source, '') != 'seed_cover'",
                (subj, gr),
            ).fetchone()[0]
            cur = c.execute(
                "SELECT quantity FROM inventory WHERE subject = ? AND grade = ?",
                (subj, gr),
            ).fetchone()
            inv_q = int(cur["quantity"]) if cur else 0
            if int(book_sum) > inv_q:
                c.execute(
                    "UPDATE inventory SET quantity = ?, updated_at = ? WHERE subject = ? AND grade = ?",
                    (int(book_sum), now_str(), subj, gr),
                )

        if conn is not None:
            _sync(conn)
        else:
            with self.transaction() as c:
                _sync(c)
        self._mirror_inventory_json()

    def update_book(self, book_id: int, data: dict, *, conn: sqlite3.Connection | None = None) -> dict | None:
        def _apply(c: sqlite3.Connection):
            row = c.execute("SELECT * FROM books WHERE id = ?", (int(book_id),)).fetchone()
            if not row:
                return None
            existing = dict(row)
            title = str(data.get("title", existing["title"]) or "").strip()
            if not title:
                raise ValueError("Tên sách (title) không được để trống")
            if "isbn" in data:
                raw_isbn = str(data.get("isbn") or "").strip()
                isbn = normalize_isbn(raw_isbn) or None
            else:
                isbn = existing.get("isbn") or None
            author = str(data.get("author", existing["author"]) or "").strip()
            publisher = str(data.get("publisher", existing["publisher"]) or "").strip()
            edition_key = isbn or f"{normalize_text(title)}|{normalize_text(author)}|{normalize_text(publisher)}"
            old_total = max(0, int(existing["total_copies"] or 0))
            total_copies = max(0, _safe_int(data.get("total_copies", existing["total_copies"]), existing["total_copies"]))
            if "available_copies" in data and data.get("available_copies") not in (None, ""):
                avail_copies = max(0, min(total_copies, _safe_int(data.get("available_copies"), existing["available_copies"])))
            else:
                delta_copies = total_copies - old_total
                base_avail = int(existing["available_copies"] or 0)
                avail_copies = max(0, min(total_copies, base_avail + max(0, delta_copies)))
            price_vnd = _safe_int(data.get("price_vnd", existing["price_vnd"]), None)
            pub_year = _safe_int(data.get("publish_year", existing["publish_year"]), None)
            page_count = _safe_int(data.get("page_count", existing.get("page_count")), None)
            kt = data.get("key_topics", existing.get("key_topics", ""))
            if isinstance(kt, list):
                kt = " | ".join(str(x).strip() for x in kt if str(x).strip())

            existing_slims = _extract_slims_dict(existing.get("slims_json"))
            if "slims_json" in data:
                incoming_slims = _extract_slims_dict(data.get("slims_json"))
                slims_obj = {**existing_slims, **incoming_slims}
            else:
                slims_obj = dict(existing_slims)

            ts_now = now_str()
            if str(existing.get("source") or "") != "seed_cover":
                slims_obj, book_codes, _ = self._sync_book_dkcb_conn(
                    c,
                    int(book_id),
                    total_copies,
                    slims_obj,
                    existing_slims_obj=existing_slims,
                    allocate_missing=True,
                    ensure_dkcb=bool(data.get("ensure_dkcb", True)),
                    ts=ts_now,
                )
            else:
                book_codes = []

            if slims_obj or book_codes:
                slims_json_out = json.dumps(slims_obj, ensure_ascii=False)
            elif "slims_json" in data:
                raw_sj = data.get("slims_json")
                slims_json_out = json.dumps(raw_sj, ensure_ascii=False) if isinstance(raw_sj, (dict, list)) else str(raw_sj or "{}")
            else:
                slims_json_out = str(existing.get("slims_json", "{}") or "{}")

            c.execute(
                """
                UPDATE books SET
                    isbn=?, edition_key=?, title=?, normalized_title=?, author=?, publisher=?, publish_year=?,
                    subject=?, grade=?, category=?, price_vnd=?, currency=?, default_bin=?,
                    ppdvn_verified=?, total_copies=?, available_copies=?, condition_summary=?,
                    description=?, page_count=?, language=?, target_audience=?, key_topics=?,
                    notes=?, shelf_location=?, slims_json=?, updated_at=?
                WHERE id=?
                """,
                (
                    isbn,
                    edition_key,
                    title,
                    normalize_text(title),
                    author,
                    publisher,
                    pub_year,
                    str(data.get("subject", existing["subject"]) or "Khác & Truyện").strip(),
                    str(data.get("grade", existing["grade"]) or "Khác").strip(),
                    str(data.get("category", existing["category"]) or "").strip(),
                    price_vnd,
                    str(data.get("currency", existing["currency"]) or "VND").strip(),
                    _clean_bin(data.get("default_bin", existing["default_bin"]), "PASS"),
                    1 if data.get("ppdvn_verified", existing["ppdvn_verified"]) else 0,
                    total_copies,
                    avail_copies,
                    str(data.get("condition_summary", existing["condition_summary"]) or "Tốt").strip(),
                    str(data.get("description", existing.get("description", "")) or "").strip(),
                    page_count,
                    str(data.get("language", existing.get("language", "vi")) or "vi").strip(),
                    str(data.get("target_audience", existing.get("target_audience", "")) or "").strip(),
                    str(kt or "").strip(),
                    str(data.get("notes", existing["notes"]) or "").strip(),
                    str(data.get("shelf_location", existing.get("shelf_location", "")) or "").strip(),
                    slims_json_out,
                    ts_now,
                    int(book_id),
                ),
            )
            self._sync_book_fts_conn(c, int(book_id))
            updated_row = c.execute("SELECT * FROM books WHERE id = ?", (int(book_id),)).fetchone()
            return dict(updated_row)

        if conn is not None:
            result = _apply(conn)
        else:
            with self.transaction(immediate=True) as c:
                result = _apply(c)
        if result is None:
            return None
        self.log_event("INFO", "DB", "BOOK_UPDATED", f"Cập nhật đầu sách #{book_id}: {result['title']}")
        self._sync_book_subject_inventory(result["subject"], result["grade"], conn=conn)
        return result

    def upsert_slims_book(
        self,
        book_data: dict,
        slims_record: dict | None = None,
        *,
        copy_count: int | None = None,
        copy_mode: str = "preserve_or_grow",
        dkcb_codes: list[str] | None = None,
        save_uid: str = "",
        source: str = "slims",
        default_prefix: str = "",
    ) -> dict:
        """Dịch vụ hợp nhất lưu/gộp/cấp ĐKCB SLiMS duy nhất, chạy trọn vẹn trong 1 transaction `immediate=True`."""
        if copy_mode not in ("add", "set", "preserve_or_grow"):
            raise ValueError(f"copy_mode không hợp lệ: {copy_mode!r}")

        in_data = dict(book_data or {})
        slims_in = dict(slims_record) if isinstance(slims_record, dict) else _extract_slims_dict(in_data.get("slims_json"))
        title = str(in_data.get("title") or slims_in.get("Nhan đề (Tên sách)") or "").strip()
        if not title:
            raise ValueError("Tên sách (title) không được để trống")

        isbn_clean = normalize_isbn(in_data.get("isbn") or slims_in.get("ISBN")) or None
        op_key = str(save_uid or in_data.get("save_uid") or "").strip()
        explicit_codes = collect_dkcb_codes(dkcb_codes) if dkcb_codes else []

        def _alloc_summary(final_sj: dict, new_codes: list[str], next_seq: int, prefix: str, *, is_new: bool, is_replay: bool) -> dict:
            dk_first = str(final_sj.get("Mã ĐKCB") or "").strip()
            dk_range = str(final_sj.get("Mã Đoạn") or "").strip()
            all_codes = collect_dkcb_codes(final_sj)
            if is_new and not is_replay and all_codes:
                parsed_c = [parse_dkcb_code(c) for c in all_codes]
                if (
                    all(p is not None for p in parsed_c)
                    and all(
                        p[0] == parsed_c[0][0] and p[2] == parsed_c[0][2] and p[1] == parsed_c[0][1] + idx
                        for idx, p in enumerate(parsed_c)
                    )
                ):
                    p0 = parsed_c[0]
                    cnt_c = len(all_codes)
                    dk_range = (
                        f"({p0[1]:0{p0[2]}d}-{p0[1] + cnt_c - 1:0{p0[2]}d})"
                        if cnt_c > 1
                        else f"({p0[1]:0{p0[2]}d})"
                    )
            return {
                "dkcb_prefix": prefix,
                "dkcb_first": dk_first,
                "dkcb_range": dk_range,
                "dkcb_list": [] if is_replay else list(new_codes),
                "next_dkcb_seq": int(next_seq),
            }

        with self.transaction(immediate=True) as conn:
            cur_seq, db_prefix, _ = self._ensure_dkcb_seq_conn(conn)
            eff_prefix = str(default_prefix or "").strip().upper() or db_prefix

            # 1. Idempotency qua save_uid (book_save_ops)
            if op_key:
                existing_op = self.get_book_by_save_op(op_key, conn=conn)
                if existing_op:
                    old_op_rec = _extract_slims_dict(existing_op.get("slims_json"))
                    new_op_rec = {**old_op_rec, **slims_in}
                    for preserve_k in ("Mã ĐKCB", "Mã Đoạn", "Mã ĐKCB bổ sung", "Số bản"):
                        if old_op_rec.get(preserve_k) not in (None, ""):
                            new_op_rec[preserve_k] = old_op_rec[preserve_k]
                    upd: dict = {"title": title, "slims_json": new_op_rec}
                    for field in ("author", "publisher", "publish_year", "price_vnd", "page_count", "shelf_location", "subject", "grade"):
                        if field in in_data and in_data[field] not in (None, ""):
                            upd[field] = in_data[field]
                    existing_isbn = normalize_isbn(existing_op.get("isbn")) or None
                    if isbn_clean:
                        if existing_isbn and existing_isbn != isbn_clean:
                            raise ValueError(
                                f"ISBN conflict for save_uid {op_key!r}: existing ISBN {existing_isbn} conflicts with {isbn_clean}"
                            )
                        if not existing_isbn:
                            conflict = self.find_book_by_isbn(isbn_clean, conn=conn)
                            if conflict and int(conflict["id"]) != int(existing_op["id"]):
                                raise ValueError(
                                    f"ISBN conflict for save_uid {op_key!r}: ISBN {isbn_clean} already belongs to book {int(conflict['id'])}"
                                )
                            upd["isbn"] = isbn_clean
                    updated = self.update_book(int(existing_op["id"]), upd, conn=conn)
                    result_book = updated or existing_op
                    final_sj = _extract_slims_dict(result_book.get("slims_json"))
                    cur_seq_now, db_prefix_now, _ = self._ensure_dkcb_seq_conn(conn)
                    return {
                        "book": result_book,
                        "slims_record": final_sj,
                        "allocated": _alloc_summary(final_sj, [], cur_seq_now, db_prefix_now, is_new=False, is_replay=True),
                        "replayed": True,
                        "created": False,
                    }

            # 2. Tìm trùng theo ISBN rồi fallback edition_key trong cùng transaction immediate=True
            existing = self.find_book_by_isbn(isbn_clean, conn=conn) if isbn_clean else None
            if existing is None and not isbn_clean:
                existing = self.find_book_by_edition_key(
                    {**in_data, "title": title, "slims_json": slims_in},
                    conn=conn,
                )

            target_id = int(existing["id"]) if existing is not None else None
            for code in explicit_codes:
                owner = conn.execute("SELECT book_id FROM dkcb_registry WHERE dkcb = ?", (code,)).fetchone()
                if owner is not None and owner["book_id"] is not None and int(owner["book_id"]) != (target_id or -1):
                    raise ValueError(f"Mã ĐKCB {code} đã thuộc về đầu sách khác")

            if existing is not None:
                open_n = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM loans WHERE book_id = ? AND status IN ('BORROWED', 'OVERDUE')",
                        (target_id,),
                    ).fetchone()[0]
                )
                old_total = max(0, int(existing.get("total_copies") or 0))
                old_rec = _extract_slims_dict(existing.get("slims_json"))
                reg_codes = [
                    str(r["dkcb"]).strip().upper()
                    for r in conn.execute(
                        "SELECT dkcb FROM dkcb_registry WHERE book_id = ? ORDER BY rowid ASC",
                        (target_id,),
                    ).fetchall()
                    if str(r["dkcb"] or "").strip()
                ]
                before_codes = collect_dkcb_codes(old_rec, reg_codes)

                if copy_mode == "add":
                    req_cnt = max(1, int(copy_count or len(explicit_codes) or 1))
                    if explicit_codes:
                        overlap = len(set(explicit_codes).intersection(before_codes))
                        new_total = old_total + max(0, req_cnt - overlap)
                    else:
                        new_total = old_total + req_cnt
                elif copy_mode == "set":
                    req_cnt = max(1, int(copy_count or 1))
                    if req_cnt < open_n:
                        raise ValueError(
                            f"Không thể giảm tổng số bản ({req_cnt}) xuống dưới số đang mượn ({open_n})"
                        )
                    new_total = req_cnt
                else:  # preserve_or_grow
                    req_cnt = max(1, int(copy_count or len(explicit_codes) or 1))
                    new_total = max(old_total, req_cnt)
                    if new_total < open_n:
                        raise ValueError(
                            f"Không thể giảm tổng số bản ({new_total}) xuống dưới số đang mượn ({open_n})"
                        )

                merged_rec = {**old_rec, **slims_in}
                for key in ("Mã ĐKCB", "Mã ĐKCB bổ sung", "Mã Đoạn"):
                    if old_rec.get(key):
                        merged_rec[key] = old_rec[key]
                    else:
                        merged_rec.pop(key, None)
                if explicit_codes:
                    combined_in = collect_dkcb_codes(merged_rec, explicit_codes)
                    merged_rec["Mã ĐKCB"] = combined_in[0]
                    if len(combined_in) > 1:
                        merged_rec["Mã ĐKCB bổ sung"] = ", ".join(combined_in[1:])
                    merged_rec["Mã Đoạn"] = format_dkcb_segments(combined_in)
                merged_rec["Số bản"] = new_total
                avail_n = max(0, new_total - open_n)

                upd_payload: dict = {
                    "title": title,
                    "total_copies": new_total,
                    "available_copies": avail_n,
                    "slims_json": merged_rec,
                }
                for field in ("author", "publisher", "publish_year", "price_vnd", "page_count", "shelf_location", "subject", "grade"):
                    if field in in_data and in_data[field] is not None:
                        if in_data[field] != "" or field in ("author", "publisher"):
                            upd_payload[field] = in_data[field]
                if isbn_clean and not normalize_isbn(existing.get("isbn")):
                    upd_payload["isbn"] = isbn_clean

                updated = self.update_book(target_id, upd_payload, conn=conn)
                result_book = updated or existing
                final_sj = _extract_slims_dict(result_book.get("slims_json"))
                after_codes = collect_dkcb_codes(final_sj)
                new_codes = [c for c in after_codes if c not in before_codes]
                if op_key:
                    self.link_book_save_op(op_key, target_id, conn=conn)
                cur_seq_now, db_prefix_now, _ = self._ensure_dkcb_seq_conn(conn)
                return {
                    "book": result_book,
                    "slims_record": final_sj,
                    "allocated": _alloc_summary(final_sj, new_codes, cur_seq_now, db_prefix_now, is_new=False, is_replay=False),
                    "replayed": False,
                    "created": False,
                }

            # 3. Tạo mới đầu sách + cấp phát ĐKCB nguyên tử trong cùng transaction
            req_cnt = max(1, int(copy_count or len(explicit_codes) or 1))
            new_slims = dict(slims_in)
            for key in ("Mã ĐKCB", "Mã ĐKCB bổ sung", "Mã Đoạn"):
                if not explicit_codes:
                    new_slims.pop(key, None)
            if explicit_codes:
                new_slims["Mã ĐKCB"] = explicit_codes[0]
                if len(explicit_codes) > 1:
                    new_slims["Mã ĐKCB bổ sung"] = ", ".join(explicit_codes[1:])
                new_slims["Mã Đoạn"] = format_dkcb_segments(explicit_codes)
            new_slims["Số bản"] = req_cnt

            create_payload = {
                **in_data,
                "isbn": isbn_clean,
                "title": title,
                "total_copies": req_cnt,
                "available_copies": req_cnt,
                "slims_json": new_slims,
                "source": str(in_data.get("source") or source or "slims"),
            }
            created = self.create_book(create_payload, conn=conn)
            if op_key:
                self.link_book_save_op(op_key, int(created["id"]), conn=conn)
            final_sj = _extract_slims_dict(created.get("slims_json"))
            after_codes = collect_dkcb_codes(final_sj)
            cur_seq_now, db_prefix_now, _ = self._ensure_dkcb_seq_conn(conn)
            return {
                "book": created,
                "slims_record": final_sj,
                "allocated": _alloc_summary(final_sj, after_codes, cur_seq_now, eff_prefix or db_prefix_now, is_new=True, is_replay=False),
                "replayed": False,
                "created": True,
            }

    def delete_book(self, book_id: int) -> bool:
        existing = self.get_book(book_id)
        if not existing:
            return False
        with self.transaction() as conn:
            open_n = conn.execute(
                "SELECT COUNT(*) FROM loans WHERE book_id = ? AND status IN ('BORROWED', 'OVERDUE')",
                (int(book_id),),
            ).fetchone()[0]
            if open_n:
                raise ValueError(f"Không thể xóa đầu sách đang có {open_n} phiếu mượn mở")
            hist_n = conn.execute(
                "SELECT COUNT(*) FROM loans WHERE book_id = ?", (int(book_id),)
            ).fetchone()[0]
            if hist_n:
                raise ValueError("Không thể xóa đầu sách đã có lịch sử mượn; hãy giữ lại để bảo toàn dữ liệu")
            try:
                conn.execute("DELETE FROM books_fts WHERE book_id = ?", (int(book_id),))
            except sqlite3.OperationalError:
                _LOG.debug("Bỏ qua lỗi (%s:904)", __name__, exc_info=True)
            conn.execute("DELETE FROM dkcb_registry WHERE book_id = ?", (int(book_id),))
            conn.execute("DELETE FROM book_save_ops WHERE book_id = ?", (int(book_id),))
            conn.execute("DELETE FROM books WHERE id = ?", (int(book_id),))
        self.log_event("WARNING", "DB", "BOOK_DELETED", f"Xóa đầu sách #{book_id}: {existing['title']}")
        return True

    def get_public_catalog(
        self, q: str = "", subject: str = "", grade: str = "", available_only: bool = False
    ) -> dict:
        """
        Trả về danh mục sách công khai dành cho Bạn đọc / Học sinh (/public):
          - Kết hợp kho Đầu sách chính thức (bảng books) + các sách vừa số hóa trên băng tải (bảng scans).
          - Hỗ trợ TÌM KIẾM MỜ chịu lỗi chính tả (VD: 'nug van', 'master marganta') kèm gợi ý 'Có phải bạn muốn tìm...'.
          - KHÔNG bao giờ gán nhầm 'NXB Giáo dục Việt Nam' cho sách nước ngoài.
          - Giữ riêng 2 ấn bản nếu cùng tên nhưng KHÁC tác giả / KHÁC NXB / KHÁC bìa sách.
        """
        shelf_map = {
            "1R": "Kệ Ngăn 1 — Sách Lớp 10",
            "2R": "Kệ Ngăn 2 — Sách Lớp 11",
            "PASS": "Kệ Ngăn 3 — Sách Lớp 12",
        }
        try:
            cfg_p = os.path.join(self.base_dir, "config.json")
            if os.path.isfile(cfg_p):
                with open(cfg_p, "r", encoding="utf-8") as cf:
                    cfg_d = json.load(cf) or {}
                am = str(cfg_d.get("active_mode") or "mode1").strip().lower()
                if am == "mode4":
                    shelf_map["PASS"] = "Kệ Ngăn 3 — Lớp 12 & Sách Khác"
                elif am == "mode2":
                    shelf_map = {
                        "1R": "Kệ Ngăn 1 — Khối Tự Nhiên",
                        "2R": "Kệ Ngăn 2 — Khối Xã Hội",
                        "PASS": "Kệ Ngăn 3 — Khác & Truyện",
                    }
                elif am == "mode3":
                    cr = cfg_d.get("custom_rules") or {}
                    b1 = str(cr.get("bin1_name") or "Ngăn 1").strip()
                    b2 = str(cr.get("bin2_name") or "Ngăn 2").strip()
                    b3 = str(cr.get("bin3_name") or "Ngăn 3").strip()
                    shelf_map = {
                        "1R": f"Kệ Ngăn 1 — {b1}",
                        "2R": f"Kệ Ngăn 2 — {b2}",
                        "PASS": f"Kệ Ngăn 3 — {b3}",
                    }
                elif am == "mode5":
                    sr = cfg_d.get("subject_rules") if isinstance(cfg_d.get("subject_rules"), dict) else {}
                    s1 = str(sr.get("bin1_subject") or "Vật Lí").strip()
                    s2 = str(sr.get("bin2_subject") or "Hóa Học").strip()
                    s3 = str(sr.get("bin3_subject") or "Toán").strip()
                    p_name = "Kệ Ngăn 3 — Các môn khác" if s3 == "Các môn khác" else f"Kệ Ngăn 3 — Môn {s3} (Lớp 10–12)"
                    shelf_map = {
                        "1R": f"Kệ Ngăn 1 — Môn {s1} (Lớp 10–12)",
                        "2R": f"Kệ Ngăn 2 — Môn {s2} (Lớp 10–12)",
                        "PASS": p_name,
                    }
                elif am == "mode6":
                    cr6 = cfg_d.get("class_rules") if isinstance(cfg_d.get("class_rules"), dict) else {}
                    bc6 = cr6.get("bin_classes") if isinstance(cr6.get("bin_classes"), dict) else {}
                    c1 = str(bc6.get("1R") or "10/1").strip()
                    c2 = str(bc6.get("2R") or "10/2").strip()
                    c3 = str(bc6.get("PASS") or "10/3").strip()
                    shelf_map = {
                        "1R": f"Kệ Ngăn 1 — Lớp {c1}",
                        "2R": f"Kệ Ngăn 2 — Lớp {c2}",
                        "PASS": f"Kệ Ngăn 3 — Lớp {c3}",
                    }
        except (OSError, json.JSONDecodeError, ValueError, TypeError, AttributeError):
            _LOG.debug("Bỏ qua lỗi (%s:1204)", __name__, exc_info=True)
        with self.transaction() as conn:
            book_rows = [dict(r) for r in conn.execute("SELECT * FROM books ORDER BY updated_at DESC, id DESC").fetchall()]
            scan_rows = [dict(r) for r in conn.execute("SELECT * FROM scans ORDER BY scanned_at DESC, id DESC LIMIT 150").fetchall()]

        catalog = []
        seen_edition_keys = set()
        seen_book_ids = set()

        for b in book_rows:
            seen_book_ids.add(b["id"])
            nt = b.get("normalized_title") or normalize_text(b.get("title", ""))
            na = normalize_text(b.get("author", ""))
            npub = normalize_text(b.get("publisher", ""))
            ed_key = b.get("edition_key") or f"{nt}|{na}|{npub}"
            seen_edition_keys.add(ed_key)
            topics = [x.strip() for x in str(b.get("key_topics") or "").split("|") if x.strip()]
            highlights = [x.strip() for x in str(b.get("cover_highlights") or "").split("|") if x.strip()]
            bin_code = _clean_bin(b.get("default_bin"), "PASS")
            catalog.append({
                "uid": f"book_{b['id']}",
                "source_type": "catalog",
                "book_id": b["id"],
                "scan_id": None,
                "title": b["title"],
                "subtitle": b.get("subtitle") or "",
                "author": b.get("author") or "Chưa cập nhật tác giả",
                "publisher": b.get("publisher") or "Chưa cập nhật NXB",
                "language": b.get("language") or "vi",
                "publish_year": b.get("publish_year"),
                "page_count": b.get("page_count"),
                "isbn": b.get("isbn") or "",
                "subject": b.get("subject") or "Khác & Truyện",
                "grade": b.get("grade") or "Khác",
                "category": b.get("category") or "Sách thư viện",
                "price_vnd": b.get("price_vnd"),
                "original_price": "",
                "price_source": "catalog",
                "total_copies": int(b.get("total_copies") or 1),
                "available_copies": int(b.get("available_copies") or 0),
                "shelf_code": bin_code,
                "shelf_name": shelf_map.get(bin_code, shelf_map["PASS"]),
                "ppdvn_verified": bool(b.get("ppdvn_verified")),
                "condition": b.get("condition_summary") or "Tốt",
                "cover_image": b.get("cover_image") or "",
                "thumbnail": "",
                "summary": b.get("description") or "",
                "key_topics": topics,
                "cover_highlights": highlights,
                "target_audience": b.get("target_audience") or (
                    f"Học sinh lớp {b.get('grade')}" if b.get("grade") in ("10", "11", "12") else "Bạn đọc phổ thông"
                ),
                "updated_at": b.get("updated_at") or "",
            })

        # Bổ sung các cuốn sách vừa quét trên băng tải (gom bản quét trùng lặp cùng ấn bản, giữ riêng nếu khác tác giả/bìa)
        scan_buckets = {}
        for s in scan_rows:
            if s.get("book_id") and s["book_id"] in seen_book_ids:
                continue
            if str(s.get("bin") or "").upper() in ("REJECT", "STOP", "EMPTY"):
                continue
            try:
                m = json.loads(s.get("metadata_json") or "{}")
            except (json.JSONDecodeError, ValueError, TypeError):
                m = {}
            if m.get("is_book") is False:
                continue
            raw_title = str(m.get("title") or s.get("ocr_text") or "").strip()
            if not raw_title or len(raw_title) < 3:
                continue
            nt = normalize_text(raw_title)
            if not nt or "khong phai sach" in nt:
                continue
            nt_key = re.sub(r"^(?:sach\s+giao\s+khoa|sgk)\s+", "", nt).strip() or nt
            # Bỏ qua văn bản OCR nhiễu quá dài nếu đã có bản quét sạch hơn
            authors = m.get("authors") or []
            author_str = ", ".join(authors) if isinstance(authors, list) else str(authors or "")
            pub_str = str(m.get("publisher") or "").strip()
            bare_subjects = {
                "toan", "ngu van", "van", "hoa hoc", "hoa", "vat li", "vat ly",
                "lich su", "su", "dia li", "dia ly", "tin hoc", "cong nghe",
                "tieng anh", "giao duc quoc phong", "giao duc quoc phong va an ninh",
                "gdqp", "gdcd",
            }
            if nt_key in bare_subjects and not author_str and not pub_str and not m.get("isbn"):
                continue
            ed_key = f"{nt_key}|{normalize_text(author_str)}|{normalize_text(pub_str)}"
            if ed_key in seen_edition_keys:
                continue
            if ed_key in scan_buckets:
                scan_buckets[ed_key]["total_copies"] += 1
                scan_buckets[ed_key]["available_copies"] += 1
                continue

            cats = m.get("categories") or []
            cat_str = ", ".join(cats) if isinstance(cats, list) else str(cats or "")
            bin_code = _clean_bin(s.get("expected_bin") or s.get("bin"), "PASS")
            subj_val = m.get("subject") or ""
            grade_val = m.get("grade") or ""
            if not subj_val or subj_val == "Khác & Truyện" or not grade_val or grade_val == "Khác":
                try:
                    from booksort.ocr import core as _bc
                    det_s, det_g = _bc.detect_subject_and_grade(raw_title)
                    if (not subj_val or subj_val == "Khác & Truyện") and det_s and det_s != "Khác & Truyện":
                        subj_val = det_s
                    if (not grade_val or grade_val == "Khác") and det_g and det_g != "Khác":
                        grade_val = det_g
                except (ImportError, ValueError, TypeError, AttributeError):
                    pass
            if not grade_val or grade_val == "Khác":
                m_g = re.search(r"\b(1[0-2]|[1-9])\b", raw_title)
                if m_g:
                    grade_val = m_g.group(1)
            item_obj = {
                "uid": f"scan_{s['id']}",
                "source_type": "newly_scanned",
                "book_id": s.get("book_id"),
                "scan_id": s["id"],
                "title": raw_title,
                "subtitle": str(m.get("subtitle") or m.get("edition_series") or "").strip(),
                "author": author_str or "Chưa cập nhật tác giả",
                "publisher": pub_str or "Chưa cập nhật NXB",
                "language": str(m.get("language") or "vi"),
                "publish_year": m.get("publish_year"),
                "page_count": m.get("page_count"),
                "isbn": m.get("isbn") or "",
                "subject": subj_val or "Khác & Truyện",
                "grade": grade_val or "Khác",
                "category": cat_str or s.get("ai_note") or "Sách mới số hóa",
                "price_vnd": m.get("price_vnd"),
                "original_price": str(m.get("original_price") or ""),
                "price_source": m.get("price_source") or "catalog_ref",
                "total_copies": 1,
                "available_copies": 1,
                "shelf_code": bin_code,
                "shelf_name": shelf_map.get(bin_code, shelf_map["PASS"]),
                "ppdvn_verified": bool(m.get("ppdvn_verified")),
                "condition": m.get("cover_condition") or "Tốt",
                "cover_image": s.get("image_path") or "",
                "thumbnail": str(m.get("thumbnail") or "").strip(),
                "summary": m.get("summary") or "",
                "key_topics": m.get("key_topics") if isinstance(m.get("key_topics"), list) else [],
                "cover_highlights": m.get("cover_highlights") if isinstance(m.get("cover_highlights"), list) else [],
                "target_audience": m.get("target_audience") or (
                    f"Học sinh lớp {m.get('grade')}" if m.get("grade") in ("10", "11", "12") else "Bạn đọc phổ thông"
                ),
                "updated_at": s.get("scanned_at") or "",
            }
            scan_buckets[ed_key] = item_obj
            catalog.append(item_obj)

        # Lọc theo môn học, khối lớp, tình trạng sẵn có và TÌM KIẾM MỜ (typo-tolerant)
        q_clean = (q or "").strip()
        scored = []
        suggestions = []
        for item in catalog:
            if subject and item["subject"] != subject:
                continue
            if grade and str(item["grade"]) != str(grade):
                continue
            if available_only and item["available_copies"] <= 0:
                continue
            if q_clean:
                qn_len = len(normalize_text(q_clean))
                core_hay = f"{item['title']} {item['subtitle']} {item['author']} {item['publisher']} {item['isbn']} {item['subject']}"
                title_score = fuzzy_match_score(q_clean, core_hay)
                if qn_len <= 5:
                    # Từ khóa ngắn (VD: "ngữ", "toán"): chỉ tìm ở tên sách/tác giả/NXB/môn để tránh khớp nhầm chữ "người" trong tóm tắt sách khác
                    best_sc = title_score
                    thr = 0.62
                else:
                    full_hay = f"{core_hay} {item['summary']} {' '.join(item['key_topics'])}"
                    full_score = fuzzy_match_score(q_clean, full_hay)
                    best_sc = max(title_score, full_score * 0.90)
                    thr = 0.56
                if best_sc >= thr:
                    scored.append((best_sc, item))
                elif best_sc >= 0.44:
                    suggestions.append((best_sc, item["title"]))
            else:
                scored.append((1.0, item))

        if q_clean:
            scored.sort(key=lambda x: -x[0])
            # Nếu khớp mờ (không phải khớp chuỗi con chính xác), gợi ý tên sách chuẩn cho người dùng
            exact_hit = any(normalize_text(q_clean) in normalize_text(it["title"]) for _, it in scored)
            if not exact_hit:
                for sc_val, it in scored[:3]:
                    if it["title"] not in [t for _, t in suggestions]:
                        suggestions.append((sc_val, it["title"]))
            suggestions.sort(key=lambda x: -x[0])

        filtered = [it for _, it in scored]
        suggest_titles = []
        for _, t in suggestions:
            if t not in suggest_titles:
                suggest_titles.append(t)
            if len(suggest_titles) >= 5:
                break

        inv_matrix = self.get_inventory_matrix()
        inv_total = sum(r["total"] for r in inv_matrix)
        total_titles = len(catalog)
        total_copies = sum(x["total_copies"] for x in catalog)
        avail_copies = sum(x["available_copies"] for x in catalog)

        return {
            "updated_at": now_str(),
            "stats": {
                "total_titles": total_titles,
                "total_copies": max(total_copies, inv_total),
                "available_copies": avail_copies,
                "subjects_count": len(DEFAULT_SUBJECTS),
            },
            "items": filtered,
            "suggestions": suggest_titles,
            "inventory": inv_matrix,
        }

    def suggest_books(self, q: str, limit: int = 6) -> list:
        """Gợi ý tìm kiếm thông minh chịu lỗi chính tả khi người dùng đang gõ trên thanh search."""
        q_clean = (q or "").strip()
        if not q_clean:
            return []
        cat = self.get_public_catalog(q="")
        ranked = []
        for item in cat["items"]:
            sc = max(
                fuzzy_match_score(q_clean, item["title"]),
                fuzzy_match_score(q_clean, f"{item['title']} {item['author']} {item['publisher']}") * 0.95,
            )
            if sc >= 0.55:
                ranked.append((sc, {
                    "title": item["title"],
                    "author": item["author"],
                    "publisher": item["publisher"],
                    "subject": item["subject"],
                    "grade": item["grade"],
                    "available_copies": item["available_copies"],
                    "score": round(sc, 2),
                }))
        ranked.sort(key=lambda x: -x[0])
        return [x[1] for x in ranked[:limit]]

