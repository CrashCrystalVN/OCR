# -*- coding: utf-8 -*-
"""Student RFID tags and loans/return/comparison dashboard repository mixin."""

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

class LoansRfidRepoMixin:
    """Student RFID tags and loans/return/comparison dashboard repository mixin."""

    def upsert_rfid_tag(
        self,
        uid: str,
        tag_type: str = "borrower",
        book_id: int = None,
        book_title: str = "",
        author: str = "",
        dkcb_code: str = "",
        shelf_location: str = "",
        borrower_name: str = "",
        borrower_class: str = "",
        borrower_code: str = "",
        notes: str = "",
        force_change_type: bool = False,
    ) -> dict:
        norm_uid = re.sub(r"[^0-9A-Za-z]", "", str(uid or "")).upper()
        if not norm_uid:
            raise ValueError("UID thẻ RFID không hợp lệ")
        eff_type = "borrower" if str(tag_type or "borrower").strip().lower() in ("borrower", "student", "reader", "hoc_sinh") else "book"
        eff_title = str(book_title or "").strip()
        eff_author = str(author or "").strip()
        eff_shelf = str(shelf_location or "").strip()
        eff_dkcb = str(dkcb_code or "").strip()
        eff_bname = str(borrower_name or "").strip()
        eff_bclass = str(borrower_class or "").strip()
        eff_bcode = str(borrower_code or "").strip()
        eff_notes = str(notes or "").strip()
        eff_book_id = int(book_id) if book_id is not None and str(book_id).strip().isdigit() else None

        with self.transaction() as conn:
            if eff_book_id is not None:
                brow = conn.execute("SELECT title, author, shelf_location FROM books WHERE id = ?", (eff_book_id,)).fetchone()
                if brow:
                    eff_title = eff_title or str(brow["title"] or "")
                    eff_author = eff_author or str(brow["author"] or "")
                    eff_shelf = eff_shelf or str(brow["shelf_location"] or "")
            now = now_str()
            existing_tag = conn.execute("SELECT tag_type FROM rfid_tags WHERE uid = ?", (norm_uid,)).fetchone()
            if existing_tag and existing_tag["tag_type"] != eff_type and not bool(force_change_type):
                raise ValueError(
                    f"Thẻ RFID {norm_uid} đã đăng ký loại '{existing_tag['tag_type']}', không được ghi đè thành '{eff_type}'"
                )
            conn.execute(
                """
                INSERT INTO rfid_tags(
                    uid, tag_type, book_id, book_title, author, dkcb_code, shelf_location,
                    borrower_name, borrower_class, borrower_code, notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(uid) DO UPDATE SET
                    tag_type=excluded.tag_type,
                    book_id=excluded.book_id,
                    book_title=excluded.book_title,
                    author=excluded.author,
                    dkcb_code=excluded.dkcb_code,
                    shelf_location=excluded.shelf_location,
                    borrower_name=excluded.borrower_name,
                    borrower_class=excluded.borrower_class,
                    borrower_code=excluded.borrower_code,
                    notes=excluded.notes,
                    updated_at=excluded.updated_at
                """,
                (
                    norm_uid, eff_type, eff_book_id, eff_title, eff_author, eff_dkcb,
                    eff_shelf, eff_bname, eff_bclass, eff_bcode, eff_notes, now, now,
                ),
            )
            row = conn.execute("SELECT * FROM rfid_tags WHERE uid = ?", (norm_uid,)).fetchone()
        return self._annotate_loan_due(dict(row)) if row else {}

    def get_rfid_tag(self, uid: str):
        norm_uid = re.sub(r"[^0-9A-Za-z]", "", str(uid or "")).upper()
        if not norm_uid:
            return None
        today = time.strftime("%Y-%m-%d")
        with self.transaction(immediate=True) as conn:
            conn.execute(
                "UPDATE loans SET status='OVERDUE' WHERE status='BORROWED' AND substr(due_at, 1, 10) < ?",
                (today,),
            )
            row = conn.execute("SELECT * FROM rfid_tags WHERE uid = ?", (norm_uid,)).fetchone()
            if not row:
                return None
            out = dict(row)
            if out.get("tag_type") == "borrower":
                bcode_up = str(out.get("borrower_code") or "").strip().upper()
                if bcode_up:
                    active_rows = conn.execute(
                        """
                        SELECT l.*, b.title AS book_title, b.isbn AS book_isbn, b.cover_image AS book_cover_image
                        FROM loans l
                        JOIN books b ON b.id = l.book_id
                        WHERE l.status IN ('BORROWED', 'OVERDUE')
                          AND (UPPER(l.borrower_rfid_uid) = ? OR UPPER(l.borrower_code) = ? OR UPPER(l.borrower_code) = ?)
                        ORDER BY CASE l.status WHEN 'OVERDUE' THEN 0 ELSE 1 END, l.id DESC
                        """,
                        (norm_uid, norm_uid, bcode_up),
                    ).fetchall()
                else:
                    active_rows = conn.execute(
                        """
                        SELECT l.*, b.title AS book_title, b.isbn AS book_isbn, b.cover_image AS book_cover_image
                        FROM loans l
                        JOIN books b ON b.id = l.book_id
                        WHERE l.status IN ('BORROWED', 'OVERDUE')
                          AND (UPPER(l.borrower_rfid_uid) = ? OR UPPER(l.borrower_code) = ?)
                        ORDER BY CASE l.status WHEN 'OVERDUE' THEN 0 ELSE 1 END, l.id DESC
                        """,
                        (norm_uid, norm_uid),
                    ).fetchall()
                out["active_loans"] = [self._annotate_loan_due(dict(r)) for r in active_rows]
                out["active_loan_count"] = len(out["active_loans"])
            elif out.get("book_id"):
                brow = conn.execute(
                    "SELECT title, author, publisher, shelf_location, available_copies, total_copies FROM books WHERE id = ?",
                    (int(out["book_id"]),),
                ).fetchone()
                if brow:
                    out["book_title"] = out.get("book_title") or str(brow["title"] or "")
                    out["author"] = out.get("author") or str(brow["author"] or "")
                    out["shelf_location"] = out.get("shelf_location") or str(brow["shelf_location"] or "")
                    out["available_copies"] = brow["available_copies"]
                    out["total_copies"] = brow["total_copies"]
                lrow = conn.execute(
                    "SELECT id, borrower_name, borrower_class, borrowed_at, due_at, status FROM loans WHERE book_id = ? AND status IN ('BORROWED', 'OVERDUE') ORDER BY id DESC LIMIT 1",
                    (int(out["book_id"]),),
                ).fetchone()
                if lrow:
                    out["active_loan"] = dict(lrow)
            return out

    @staticmethod
    def _escape_like(term: str) -> str:
        s = str(term or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"%{s}%"

    def list_rfid_tags(self, q: str = "", tag_type: str = "", limit: int = 200) -> list:
        q_s = str(q or "").strip()
        t_s = str(tag_type or "").strip().lower()
        sql = "SELECT * FROM rfid_tags WHERE 1=1"
        params = []
        if t_s in ("book", "borrower"):
            sql += " AND tag_type = ?"
            params.append(t_s)
        if q_s:
            like = self._escape_like(q_s)
            sql += (
                " AND (uid LIKE ? ESCAPE '\\' OR book_title LIKE ? ESCAPE '\\'"
                " OR dkcb_code LIKE ? ESCAPE '\\' OR shelf_location LIKE ? ESCAPE '\\'"
                " OR borrower_name LIKE ? ESCAPE '\\' OR borrower_class LIKE ? ESCAPE '\\'"
                " OR borrower_code LIKE ? ESCAPE '\\')"
            )
            params.extend([like, like, like, like, like, like, like])
        sql += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, min(1000, int(limit or 200))))
        with self.transaction() as conn:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
            for it in rows:
                if it.get("tag_type") == "borrower":
                    u = str(it.get("uid") or "").upper()
                    bc = str(it.get("borrower_code") or "").strip().upper()
                    if bc:
                        cnt = conn.execute(
                            "SELECT COUNT(*) FROM loans WHERE status IN ('BORROWED', 'OVERDUE') AND (UPPER(borrower_rfid_uid) = ? OR UPPER(borrower_code) = ? OR UPPER(borrower_code) = ?)",
                            (u, u, bc),
                        ).fetchone()[0]
                    else:
                        cnt = conn.execute(
                            "SELECT COUNT(*) FROM loans WHERE status IN ('BORROWED', 'OVERDUE') AND (UPPER(borrower_rfid_uid) = ? OR UPPER(borrower_code) = ?)",
                            (u, u),
                        ).fetchone()[0]
                    it["active_loan_count"] = int(cnt or 0)
            return rows

    def delete_rfid_tag(self, uid: str) -> bool:
        norm_uid = re.sub(r"[^0-9A-Za-z]", "", str(uid or "")).upper()
        if not norm_uid:
            return False
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM rfid_tags WHERE uid = ?", (norm_uid,))
            return int(cur.rowcount or 0) > 0

    @staticmethod
    def _annotate_loan_due(loan_dict: dict) -> dict:
        if not isinstance(loan_dict, dict):
            return loan_dict
        st = str(loan_dict.get("status") or "BORROWED").upper()
        due_str = str(loan_dict.get("due_at") or "")[:10]
        days_left = None
        if st != "RETURNED" and len(due_str) == 10:
            try:
                due_d = datetime.date.fromisoformat(due_str)
                days_left = (due_d - datetime.date.today()).days
            except (ValueError, TypeError):
                days_left = None
        is_overdue = bool(st == "OVERDUE" or (st != "RETURNED" and days_left is not None and days_left < 0))
        if is_overdue and st == "BORROWED":
            st = "OVERDUE"
            loan_dict["status"] = "OVERDUE"
        is_due_soon = bool(st != "RETURNED" and days_left is not None and 0 <= days_left <= 3)
        if st == "RETURNED":
            due_label = "Đã trả"
        elif days_left is None:
            due_label = "Đang mượn"
        elif days_left < 0:
            due_label = f"Quá hạn {abs(days_left)} ngày"
        elif days_left == 0:
            due_label = "Hạn hôm nay"
        else:
            due_label = f"Còn {days_left} ngày"
        loan_dict["days_left"] = days_left
        loan_dict["is_overdue"] = is_overdue
        loan_dict["is_due_soon"] = is_due_soon
        loan_dict["due_label"] = due_label
        return loan_dict

    def list_loans(self, status: str = "", q: str = "", borrower_rfid_uid: str = "", limit: int | None = 200) -> list:
        where = []
        params = []
        if status:
            where.append("l.status = ?")
            params.append(status.upper())
        rfid_clean = re.sub(r"[^0-9A-Za-z]", "", str(borrower_rfid_uid or "")).upper()
        if rfid_clean:
            where.append("(UPPER(l.borrower_rfid_uid) = ? OR UPPER(l.borrower_code) = ?)")
            params.extend([rfid_clean, rfid_clean])
        if q:
            ql = self._escape_like(q.strip())
            where.append(
                "(l.borrower_name LIKE ? ESCAPE '\\' OR l.borrower_class LIKE ? ESCAPE '\\'"
                " OR l.borrower_code LIKE ? ESCAPE '\\' OR l.borrower_rfid_uid LIKE ? ESCAPE '\\'"
                " OR b.title LIKE ? ESCAPE '\\')"
            )
            params.extend([ql, ql, ql, ql, ql])
        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        limit_sql = ""
        query_params = list(params)
        if limit is not None:
            limit_sql = "LIMIT ?"
            query_params.append(max(1, int(limit)))
        today = time.strftime("%Y-%m-%d")
        with self.transaction(immediate=True) as conn:
            # Tự động đánh dấu quá hạn nếu due_at < hôm nay
            conn.execute(
                "UPDATE loans SET status='OVERDUE' WHERE status='BORROWED' AND substr(due_at, 1, 10) < ?",
                (today,),
            )
            rows = conn.execute(
                f"""
                SELECT l.*, b.title AS book_title, b.isbn AS book_isbn, b.subject AS book_subject, b.grade AS book_grade, b.cover_image AS book_cover_image
                FROM loans l
                JOIN books b ON b.id = l.book_id
                {where_sql}
                ORDER BY CASE l.status WHEN 'OVERDUE' THEN 0 WHEN 'BORROWED' THEN 1 ELSE 2 END, l.id DESC
                {limit_sql}
                """,
                query_params,
            ).fetchall()
        return [self._annotate_loan_due(dict(r)) for r in rows]

    def get_loans_dashboard(self) -> dict:
        today = time.strftime("%Y-%m-%d")
        with self.transaction(immediate=True) as conn:
            conn.execute(
                "UPDATE loans SET status='OVERDUE' WHERE status='BORROWED' AND substr(due_at, 1, 10) < ?",
                (today,),
            )
            tags = [
                dict(r)
                for r in conn.execute("SELECT * FROM rfid_tags WHERE tag_type = 'borrower' ORDER BY updated_at DESC").fetchall()
            ]
            loan_rows = [
                self._annotate_loan_due(dict(r))
                for r in conn.execute(
                    """
                    SELECT l.*, b.title AS book_title, b.isbn AS book_isbn, b.cover_image AS book_cover_image
                    FROM loans l
                    JOIN books b ON b.id = l.book_id
                    ORDER BY l.id DESC
                    """
                ).fetchall()
            ]

        borrowers_map: dict[str, dict] = {}
        code_to_uid: dict[str, str] = {}
        for t in tags:
            uid = re.sub(r"[^0-9A-Za-z]", "", str(t.get("uid") or "")).upper()
            if not uid:
                continue
            bcode = str(t.get("borrower_code") or "").strip().upper()
            if bcode:
                code_to_uid[bcode] = uid
            borrowers_map[f"uid:{uid}"] = {
                "uid": uid,
                "borrower_name": str(t.get("borrower_name") or "").strip(),
                "borrower_class": str(t.get("borrower_class") or "").strip(),
                "borrower_code": str(t.get("borrower_code") or uid).strip(),
                "notes": str(t.get("notes") or "").strip(),
                "has_rfid": True,
                "active_count": 0,
                "overdue_count": 0,
                "due_soon_count": 0,
                "total_loans_count": 0,
                "nearest_due_at": "",
                "nearest_days_left": None,
                "nearest_due_label": "Chưa mượn sách",
                "status": "CLEAR",
                "active_loans": [],
            }

        borrowed_count = 0
        due_soon_count = 0
        overdue_count = 0
        returned_count = 0

        for l in loan_rows:
            st = str(l.get("status") or "BORROWED").upper()
            if st == "RETURNED":
                returned_count += 1
            else:
                borrowed_count += 1
                if l.get("is_overdue"):
                    overdue_count += 1
                elif l.get("is_due_soon"):
                    due_soon_count += 1

            l_uid = re.sub(r"[^0-9A-Za-z]", "", str(l.get("borrower_rfid_uid") or "")).upper()
            l_code = str(l.get("borrower_code") or "").strip().upper()
            if l_uid and f"uid:{l_uid}" in borrowers_map:
                key = f"uid:{l_uid}"
            elif l_code and l_code in code_to_uid:
                key = f"uid:{code_to_uid[l_code]}"
            elif l_uid:
                key = f"uid:{l_uid}"
            else:
                bname_k = normalize_text(l.get("borrower_name") or "")
                bcls_k = normalize_text(l.get("borrower_class") or "")
                key = f"name:{bname_k}|{bcls_k}"

            if key not in borrowers_map:
                borrowers_map[key] = {
                    "uid": l_uid,
                    "borrower_name": str(l.get("borrower_name") or "").strip(),
                    "borrower_class": str(l.get("borrower_class") or "").strip(),
                    "borrower_code": str(l.get("borrower_code") or l_uid).strip(),
                    "notes": "",
                    "has_rfid": bool(l_uid),
                    "active_count": 0,
                    "overdue_count": 0,
                    "due_soon_count": 0,
                    "total_loans_count": 0,
                    "nearest_due_at": "",
                    "nearest_days_left": None,
                    "nearest_due_label": "Đã trả hết",
                    "status": "CLEAR",
                    "active_loans": [],
                }
            entry = borrowers_map[key]
            entry["total_loans_count"] += 1
            if not entry["borrower_name"] and l.get("borrower_name"):
                entry["borrower_name"] = str(l.get("borrower_name") or "").strip()
            if not entry["borrower_class"] and l.get("borrower_class"):
                entry["borrower_class"] = str(l.get("borrower_class") or "").strip()
            if st != "RETURNED":
                entry["active_count"] += 1
                if l.get("is_overdue"):
                    entry["overdue_count"] += 1
                elif l.get("is_due_soon"):
                    entry["due_soon_count"] += 1
                entry["active_loans"].append(l)

        for entry in borrowers_map.values():
            if entry["active_loans"]:
                entry["active_loans"].sort(
                    key=lambda x: (x["days_left"] if x.get("days_left") is not None else 99999, x.get("id", 0))
                )
                nearest = entry["active_loans"][0]
                entry["nearest_due_at"] = str(nearest.get("due_at") or "")
                entry["nearest_days_left"] = nearest.get("days_left")
                entry["nearest_due_label"] = str(nearest.get("due_label") or "")
                if entry["overdue_count"] > 0:
                    entry["status"] = "OVERDUE"
                elif entry["due_soon_count"] > 0:
                    entry["status"] = "DUE_SOON"
                else:
                    entry["status"] = "BORROWED"
            else:
                entry["status"] = "CLEAR"
                entry["nearest_due_label"] = "Đã trả hết" if entry["total_loans_count"] > 0 else "Chưa mượn sách"

        prio = {"OVERDUE": 0, "DUE_SOON": 1, "BORROWED": 2, "CLEAR": 3}
        borrowers = sorted(
            borrowers_map.values(),
            key=lambda e: (
                prio.get(e["status"], 9),
                e["nearest_days_left"] if e["nearest_days_left"] is not None else 99999,
                e["borrower_name"].lower(),
            ),
        )
        summary = {
            "borrowed_count": borrowed_count,
            "due_soon_count": due_soon_count,
            "overdue_count": overdue_count,
            "returned_count": returned_count,
            "active_borrowers_count": sum(1 for e in borrowers if e["active_count"] > 0),
            "registered_cards_count": len(tags),
        }
        return {"summary": summary, "borrowers": borrowers}

    def list_lendable_items(self) -> list:
        """
        Trả về TẤT CẢ các đầu sách có thể cho mượn ngay:
          1. Đầu sách trong bảng `books` còn `available_copies > 0`.
          2. Các cuốn sách hợp lệ mới quét trên băng tải (`scans` chưa lưu sang `books`) — khi chọn mượn
             hệ thống tự động biên mục vào `books` và tạo phiếu mượn liền mạch!
        """
        items = []
        seen_norms = set()
        with self.transaction() as conn:
            books = [dict(r) for r in conn.execute("SELECT * FROM books WHERE available_copies > 0 ORDER BY updated_at DESC").fetchall()]
            scans = [dict(r) for r in conn.execute("SELECT * FROM scans WHERE book_id IS NULL ORDER BY id DESC LIMIT 100").fetchall()]
        for b in books:
            seen_norms.add(b.get("normalized_title") or normalize_text(b["title"]))
            items.append({
                "kind": "book",
                "book_id": b["id"],
                "scan_id": None,
                "title": b["title"],
                "author": b.get("author") or "",
                "publisher": b.get("publisher") or "",
                "available_copies": int(b["available_copies"]),
                "total_copies": int(b["total_copies"]),
                "cover_image": b.get("cover_image") or "",
                "label": f"{b['title']} (còn {b['available_copies']}/{b['total_copies']} bản)",
            })
        for s in scans:
            if str(s.get("bin") or "").upper() in ("REJECT", "STOP", "EMPTY"):
                continue
            try:
                m = json.loads(s.get("metadata_json") or "{}")
            except (json.JSONDecodeError, ValueError, TypeError):
                m = {}
            if m.get("is_book") is False:
                continue
            title = str(m.get("title") or s.get("ocr_text") or "").strip()
            nt = normalize_text(title)
            if not nt or len(nt) < 3 or "khong phai sach" in nt or nt in seen_norms:
                continue
            seen_norms.add(nt)
            items.append({
                "kind": "scan",
                "book_id": None,
                "scan_id": s["id"],
                "title": title,
                "author": ", ".join(m.get("authors") or []) if isinstance(m.get("authors"), list) else "",
                "publisher": m.get("publisher") or "",
                "available_copies": 1,
                "total_copies": 1,
                "cover_image": s.get("image_path") or "",
                "label": f"[Mới quét #{s['id']}] {title} (tự nhập kho khi cho mượn)",
            })
        return items

    def get_loan(self, loan_id: int) -> dict | None:
        with self.transaction() as conn:
            row = conn.execute(
                """
                SELECT l.*, b.title AS book_title, b.isbn AS book_isbn, b.cover_image AS book_cover_image
                FROM loans l
                JOIN books b ON b.id = l.book_id
                WHERE l.id = ?
                """,
                (int(loan_id),),
            ).fetchone()
            return self._annotate_loan_due(dict(row)) if row else None

    def create_loan(self, data: dict) -> dict:
        book_id = _safe_int(data.get("book_id"), None)
        scan_id = _safe_int(data.get("scan_id"), None)
        borrower = str(data.get("borrower_name") or "").strip()
        if not borrower or (not book_id and not scan_id):
            raise ValueError("Cần chọn đầu sách (hoặc lượt quét) và nhập họ tên người mượn")

        due_days = max(1, min(180, _safe_int(data.get("due_days"), 14)))
        borrowed_at = now_str()
        due_at = str(data.get("due_at") or "").strip() or time.strftime(
            "%Y-%m-%d", time.localtime(time.time() + due_days * 86400)
        )
        cond_before = str(data.get("condition_before") or "Tốt").strip()
        borrower_rfid_uid = re.sub(r"[^0-9A-Za-z]", "", str(data.get("borrower_rfid_uid") or "")).upper()
        borrower_code = str(data.get("borrower_code") or "").strip() or borrower_rfid_uid

        with self.transaction(immediate=True) as conn:
            # Nếu chọn sách mới quét trên băng tải -> tự động lưu thành đầu sách trong kho trước khi cho mượn
            if not book_id and scan_id:
                promoted = self.save_scan_as_book(scan_id)
                if not promoted:
                    raise LookupError("Không tìm thấy lượt quét sách để cho mượn")
                book_id = promoted["id"]
            b = conn.execute("SELECT id, title, available_copies, cover_image FROM books WHERE id = ?", (book_id,)).fetchone()
            if not b:
                raise LookupError("Không tìm thấy đầu sách")
            if int(b["available_copies"]) <= 0:
                raise ValueError(f"Đầu sách '{b['title']}' hiện đã hết bản có sẵn trong kho")
            borrow_img = str(data.get("borrow_image") or b["cover_image"] or "").strip()
            upd = conn.execute(
                "UPDATE books SET available_copies = available_copies - 1, updated_at = ? WHERE id = ? AND available_copies > 0",
                (borrowed_at, book_id),
            )
            if upd.rowcount != 1:
                raise ValueError(f"Đầu sách '{b['title']}' hiện đã hết bản có sẵn trong kho")
            cur = conn.execute(
                """
                INSERT INTO loans(
                    book_id, borrower_name, borrower_class, borrower_code, borrower_rfid_uid,
                    borrowed_at, due_at, status, condition_before, borrow_image, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'BORROWED', ?, ?, ?)
                """,
                (
                    book_id,
                    borrower,
                    str(data.get("borrower_class") or "").strip(),
                    borrower_code,
                    borrower_rfid_uid,
                    borrowed_at,
                    due_at,
                    cond_before,
                    borrow_img,
                    str(data.get("notes") or "").strip(),
                ),
            )
            loan_id = cur.lastrowid
            if borrower_rfid_uid:
                exists_tag = conn.execute("SELECT tag_type FROM rfid_tags WHERE uid = ?", (borrower_rfid_uid,)).fetchone()
                if exists_tag and exists_tag["tag_type"] != "borrower":
                    raise ValueError(f"UID thẻ {borrower_rfid_uid} đã gắn cho loại '{exists_tag['tag_type']}', không phải thẻ học sinh")
                if not exists_tag:
                    conn.execute(
                        """
                        INSERT INTO rfid_tags(
                            uid, tag_type, borrower_name, borrower_class, borrower_code, notes, created_at, updated_at
                        ) VALUES (?, 'borrower', ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            borrower_rfid_uid,
                            borrower,
                            str(data.get("borrower_class") or "").strip(),
                            borrower_code,
                            str(data.get("notes") or "").strip(),
                            borrowed_at,
                            borrowed_at,
                        ),
                    )
            row = conn.execute(
                "SELECT l.*, b.title AS book_title FROM loans l JOIN books b ON b.id = l.book_id WHERE l.id = ?",
                (loan_id,),
            ).fetchone()
        self.log_event("INFO", "DB", "LOAN_CREATED", f"Cho mượn '{b['title']}' → {borrower}", {"loan_id": loan_id})
        return self._annotate_loan_due(dict(row))

    def save_loan_comparison(
        self,
        loan_id: int,
        return_image: str,
        compare_image: str,
        damage_score: float,
        regions: list,
        fog_warning: bool,
    ) -> dict | None:
        with self.transaction(immediate=True) as conn:
            existing_l = conn.execute("SELECT status FROM loans WHERE id = ?", (int(loan_id),)).fetchone()
            if not existing_l:
                return None
            if existing_l["status"] == "RETURNED":
                raise ValueError("Phiếu mượn đã trả xong, không thể cập nhật ảnh đối chứng")
            cur = conn.execute(
                """
                UPDATE loans
                SET return_image=?, compare_image=?, damage_score=?, damage_regions_json=?, fog_warning=?
                WHERE id=?
                """,
                (
                    str(return_image or ""),
                    str(compare_image or ""),
                    float(damage_score or 0.0),
                    json.dumps(regions or [], ensure_ascii=False),
                    1 if fog_warning else 0,
                    int(loan_id),
                ),
            )
            if cur.rowcount == 0:
                return None
        return self.get_loan(loan_id)

    def return_loan(self, loan_id: int, condition_after: str = "Tốt", notes: str = "") -> dict | None:
        ts = now_str()
        with self.transaction(immediate=True) as conn:
            loan = conn.execute("SELECT * FROM loans WHERE id = ?", (int(loan_id),)).fetchone()
            if not loan:
                return None
            if loan["status"] == "RETURNED":
                raise ValueError("Phiếu mượn này đã được trả trước đó")
            conn.execute(
                "UPDATE loans SET status='RETURNED', returned_at=?, condition_after=?, notes=? WHERE id=?",
                (ts, str(condition_after or "Tốt").strip(), str(notes or loan["notes"] or "").strip(), int(loan_id)),
            )
            book_row = conn.execute(
                "SELECT total_copies, available_copies FROM books WHERE id = ?", (loan["book_id"],)
            ).fetchone()
            total_c = int(book_row["total_copies"]) if book_row else 1
            new_avail = min(total_c, (int(book_row["available_copies"]) if book_row else 0) + 1)
            cond_clean = str(condition_after or "Tốt").strip()
            if cond_clean not in VALID_CONDITIONS:
                cond_clean = "Tốt"
            has_other_damaged = False
            if total_c > 1 and cond_clean == "Tốt":
                dmg_row = conn.execute(
                    "SELECT COUNT(*) AS c FROM loans WHERE book_id = ? AND status = 'RETURNED' AND condition_after != 'Tốt' AND id != ?",
                    (loan["book_id"], int(loan_id)),
                ).fetchone()
                has_other_damaged = bool(dmg_row and int(dmg_row["c"] or 0) > 0)
            if total_c > 1 and (cond_clean != "Tốt" or has_other_damaged):
                prev_book_cond = conn.execute(
                    "SELECT condition_summary FROM books WHERE id = ?", (loan["book_id"],)
                ).fetchone()
                summary_cond = (
                    f"Có bản {cond_clean} (Còn {new_avail}/{total_c} bản)"
                    if cond_clean != "Tốt"
                    else str((prev_book_cond["condition_summary"] if prev_book_cond else "") or "Có bản hư hại")
                )
            else:
                summary_cond = cond_clean
            conn.execute(
                """
                UPDATE books
                SET available_copies = MIN(total_copies, available_copies + 1),
                    condition_summary = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (summary_cond, ts, loan["book_id"]),
            )
            row = conn.execute(
                "SELECT l.*, b.title AS book_title FROM loans l JOIN books b ON b.id = l.book_id WHERE l.id = ?",
                (int(loan_id),),
            ).fetchone()
        self.log_event(
            "INFO", "DB", "LOAN_RETURNED",
            f"Trả sách phiếu #{loan_id} (tình trạng: {condition_after})",
            {"loan_id": loan_id, "condition_before": loan["condition_before"], "condition_after": condition_after},
        )
        return self._annotate_loan_due(dict(row))

