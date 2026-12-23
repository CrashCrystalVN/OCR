# -*- coding: utf-8 -*-
"""Inventory matrix, learned patterns, legacy file sync, and CSV export repository mixin."""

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
)
from booksort.library import db as _db

_LOG = logging.getLogger("booksort.library.db")

class SyncExportRepoMixin:
    """Inventory matrix, learned patterns, legacy file sync, and CSV export repository mixin."""

    def get_inventory_matrix(self) -> list:
        with self.transaction() as conn:
            rows = conn.execute("SELECT subject, grade, quantity, updated_at FROM inventory").fetchall()
        by_subj = {}
        for r in rows:
            s = r["subject"]
            by_subj.setdefault(s, {"subject": s, "g10": 0, "g11": 0, "g12": 0, "other": 0, "total": 0})
            g = str(r["grade"])
            q = int(r["quantity"])
            if g == "10":
                by_subj[s]["g10"] += q
            elif g == "11":
                by_subj[s]["g11"] += q
            elif g == "12":
                by_subj[s]["g12"] += q
            else:
                by_subj[s]["other"] += q
            by_subj[s]["total"] += q
        result = list(by_subj.values())
        result.sort(key=lambda x: (-x["total"], x["subject"]))
        return result

    def set_inventory(self, subject: str, grade: str, quantity: int = None, delta: int = None) -> dict:
        subj = str(subject or "").strip()
        gr = str(grade or "").strip()
        if not subj or not gr:
            raise ValueError("Thiếu môn học hoặc khối lớp")
        ts = _db.now_str()
        with self.transaction() as conn:
            cur = conn.execute(
                "SELECT quantity FROM inventory WHERE subject = ? AND grade = ?", (subj, gr)
            ).fetchone()
            old_q = int(cur["quantity"]) if cur else 0
            if delta is not None:
                new_q = max(0, old_q + int(delta))
            else:
                new_q = max(0, int(quantity or 0))
            conn.execute(
                """
                INSERT INTO inventory(subject, grade, quantity, updated_at) VALUES (?, ?, ?, ?)
                ON CONFLICT(subject, grade) DO UPDATE SET quantity=excluded.quantity, updated_at=excluded.updated_at
                """,
                (subj, gr, new_q, ts),
            )
        self._mirror_inventory_json()
        return {"subject": subj, "grade": gr, "quantity": new_q, "updated_at": ts}

    def _mirror_inventory_json(self):
        """Đồng bộ ngược ra inventory.json để app desktop và dashboard luôn nhất quán."""
        stack = getattr(self._local, "tx_stack", None)
        if stack:
            stack[-1]["pending_inventory_mirror"] = True
            return
        try:
            inv_path = os.path.join(self.base_dir, "inventory.json")
            mat = self.get_inventory_matrix()
            out = {r["subject"]: {"10": r["g10"], "11": r["g11"], "12": r["g12"], "Khác": r["other"]} for r in mat}
            from booksort.core.io_utils import atomic_write_json
            atomic_write_json(inv_path, out, indent=2)
        except (OSError, sqlite3.Error, ValueError, TypeError):
            _LOG.debug("Bỏ qua lỗi (%s:1659)", __name__, exc_info=True)

    def reset_inventory(self):
        """Đưa toàn bộ số lượng kiểm kê trong SQLite về 0 và đồng bộ lại inventory.json."""
        ts = _db.now_str()
        with self.transaction() as conn:
            conn.execute("UPDATE inventory SET quantity = 0, updated_at = ?", (ts,))
        self.log_event("WARNING", "DB", "INVENTORY_RESET", "Đã xóa trắng bảng kiểm kê số lượng sách")
        self._mirror_inventory_json()

    def list_learned(self, mode_key: str = "") -> list:
        mf = str(mode_key or "").strip().lower()
        with self.transaction() as conn:
            if mf in ("mode1", "mode2", "mode3", "mode4", "mode5", "mode6"):
                rows = conn.execute(
                    "SELECT * FROM learned_patterns WHERE mode_key = ? ORDER BY updated_at DESC, id DESC LIMIT 300",
                    (mf,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM learned_patterns ORDER BY updated_at DESC, id DESC LIMIT 300").fetchall()
            return [dict(r) for r in rows]

    def upsert_learned(self, text: str, target_bin: str, source: str = "user", mode_key: str = "mode1"):
        ck = _compact_pattern_key(text)
        if len(ck) < 3:
            return
        mk = str(mode_key or "mode1").strip().lower() or "mode1"
        pkey = f"{mk}::{ck}"
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO learned_patterns(pattern_key, display_text, target_bin, source, mode_key, hits, updated_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(pattern_key) DO UPDATE SET
                    display_text=excluded.display_text,
                    target_bin=excluded.target_bin,
                    source=excluded.source,
                    mode_key=excluded.mode_key,
                    hits=learned_patterns.hits + 1,
                    updated_at=excluded.updated_at
                """,
                (pkey, str(text)[:180], _clean_bin(target_bin), str(source or "user"), mk, _db.now_str()),
            )
        self._mirror_learned_json()

    def retract_user_pattern(self, text, previous, mode_key):
        key = f"{mode_key.strip().lower()}::{_compact_pattern_key(text)}"
        with self.transaction() as conn:
            changed = conn.execute(
                "DELETE FROM learned_patterns WHERE pattern_key=? AND target_bin=? AND source='user'",
                (key, previous),
            ).rowcount
        if changed:
            self._mirror_learned_json()

    def delete_learned(self, pattern_id: int) -> bool:
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM learned_patterns WHERE id = ?", (int(pattern_id),))
            ok = cur.rowcount > 0
        if ok:
            self._mirror_learned_json()
        return ok

    def _mirror_learned_json(self):
        """Đồng bộ 2 chiều từ SQLite learned_patterns ra learned_books.json cho ứng dụng Desktop."""
        try:
            learn_path = os.path.join(self.base_dir, "learned_books.json")
            with self.transaction() as conn:
                rows = conn.execute("SELECT * FROM learned_patterns ORDER BY updated_at DESC").fetchall()
            known = {}
            now_t = time.time()
            for r in rows:
                mk = str(r["mode_key"] or "mode1").strip() or "mode1"
                ck = _compact_pattern_key(r["display_text"] or r["pattern_key"])
                jkey = f"{mk}::{ck}" if ck else str(r["pattern_key"])
                known[jkey] = {
                    "text": r["display_text"],
                    "bin": r["target_bin"],
                    "src": r["source"],
                    "mode": mk,
                    "hits": int(r["hits"] or 1),
                    "t": now_t,
                }
            from booksort.core.io_utils import atomic_write_json
            atomic_write_json(learn_path, {"known": known})
        except (OSError, sqlite3.Error, ValueError, TypeError):
            _LOG.debug("Bỏ qua lỗi (%s:1968)", __name__, exc_info=True)

    def _file_changed_since_sync(self, conn, file_key: str, path: str, force: bool = False) -> tuple:
        if not os.path.isfile(path):
            return (False, 0.0, 0)
        try:
            st = os.stat(path)
            mtime = round(float(st.st_mtime), 6)
            size = int(st.st_size)
        except OSError:
            return (False, 0.0, 0)
        if force:
            return (True, mtime, size)
        row = conn.execute("SELECT mtime, size FROM sync_state WHERE file_key = ?", (file_key,)).fetchone()
        if row is not None and abs(float(row["mtime"] or 0.0) - mtime) < 1e-6 and int(row["size"] or 0) == size:
            return (False, mtime, size)
        return (True, mtime, size)

    @staticmethod
    def _mark_file_synced(conn, file_key: str, mtime: float, size: int, ts: str):
        conn.execute(
            "INSERT OR REPLACE INTO sync_state(file_key, mtime, size, synced_at) VALUES (?, ?, ?, ?)",
            (file_key, float(mtime), int(size), ts),
        )

    @staticmethod
    def _scan_row_fingerprint(ocr_text: str) -> str:
        norm = str(ocr_text or "").strip()
        return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _csv_row_uid_suffix(row: dict) -> str:
        payload = json.dumps(sorted(row.items()), ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]

    def sync_legacy_files(self, force: bool = False) -> dict:
        """Đồng bộ an toàn từ scan_log.csv, inventory.json, learned_books.json, book_metadata_cache.json, debug_errors.log."""
        imported = {"scans": 0, "books": 0, "inventory": 0, "learned": 0, "events": 0}
        ts = _db.now_str()

        # 1. scan_log.csv.1 then scan_log.csv -> scans (each file independently tracked)
        scan_log_path = os.path.join(self.base_dir, "scan_log.csv")
        for file_key, csv_path in (
            ("scan_log.csv.1", scan_log_path + ".1"),
            ("scan_log.csv", scan_log_path),
        ):
            if not os.path.isfile(csv_path):
                continue
            try:
                with self.transaction() as conn:
                    changed, mtime, size = self._file_changed_since_sync(conn, file_key, csv_path, force=force)
                if not changed:
                    continue
                rows = None
                try:
                    with open(csv_path, "r", encoding="utf-8-sig", errors="strict", newline="") as f:
                        parsed_rows = list(csv.reader(f, strict=True))
                except UnicodeDecodeError:
                    _LOG.warning("Bỏ qua %s: lỗi mã hóa UTF-8", file_key)
                except csv.Error:
                    _LOG.warning("Bỏ qua %s: lỗi định dạng CSV", file_key)
                else:
                    if not parsed_rows or not parsed_rows[0]:
                        _LOG.warning("Bỏ qua %s: thiếu dòng tiêu đề", file_key)
                    else:
                        norm_header = []
                        seen_headers = set()
                        header_ok = True
                        for col in parsed_rows[0]:
                            key = str(col).strip().lower()
                            if not key or key in seen_headers:
                                header_ok = False
                                break
                            seen_headers.add(key)
                            norm_header.append(key)
                        if not header_ok:
                            _LOG.warning("Bỏ qua %s: tiêu đề trống hoặc trùng lặp", file_key)
                        elif not (seen_headers & {"scan_id", "scan_uid", "ocr_text", "bin"}):
                            _LOG.warning("Bỏ qua %s: thiếu cột nhận dạng hoặc nội dung scan", file_key)
                        else:
                            width = len(norm_header)
                            rows = []
                            row_ok = True
                            for row in parsed_rows[1:]:
                                if not row or all(str(cell).strip() == "" for cell in row):
                                    continue
                                if len(row) != width:
                                    _LOG.warning("Bỏ qua %s: số cột dòng không khớp tiêu đề", file_key)
                                    row_ok = False
                                    break
                                rows.append(dict(zip(norm_header, row, strict=True)))
                            if not row_ok:
                                rows = None
                if rows is not None:
                    added = 0
                    with self.transaction(immediate=True) as conn:
                        tombstones = {
                            str(tr["scan_uid"] or "").strip()
                            for tr in conn.execute("SELECT scan_uid FROM scan_tombstones").fetchall()
                        }
                        for idx, r in enumerate(rows, 1):
                            explicit_uid = str(r.get("scan_uid") or "").strip() or str(r.get("scan_id") or "").strip()
                            conf = _safe_float(r.get("ocr_conf"), 0.0)
                            if conf > 1.0:
                                conf /= 100.0
                            via_v = (r.get("via") or "").strip()
                            lat_v = max(0, _safe_int(r.get("t_cmd_ms") or r.get("t_ocr_ms"), 0))
                            tel = build_scan_telemetry({"via": via_v, "latency_ms": lat_v})
                            mode_v = str(r.get("mode_key") or "").strip() or "mode1"
                            engine_v = str(r.get("engine") or "").strip() or "hybrid"
                            row_time = (r.get("time") or ts).strip()
                            row_text = (r.get("ocr_text") or "").strip()
                            row_bin = _clean_scan_bin(r.get("bin"), "PASS")
                            if explicit_uid:
                                uid = explicit_uid
                            else:
                                base_uid = str(f"csv_{idx}_{r.get('time', '')}").strip()
                                existing = conn.execute(
                                    "SELECT ocr_text FROM scans WHERE scan_uid = ?",
                                    (base_uid,),
                                ).fetchone()
                                if existing is not None:
                                    if str(existing["ocr_text"] or "").strip() == row_text:
                                        uid = base_uid
                                    else:
                                        uid = f"{base_uid}_{self._csv_row_uid_suffix(r)}"
                                elif base_uid in tombstones:
                                    tomb_row = conn.execute(
                                        "SELECT row_fingerprint FROM scan_tombstones WHERE scan_uid = ?",
                                        (base_uid,),
                                    ).fetchone()
                                    tomb_fp = str((tomb_row["row_fingerprint"] if tomb_row else "") or "").strip()
                                    if not tomb_fp or tomb_fp == self._scan_row_fingerprint(row_text):
                                        uid = base_uid
                                    else:
                                        uid = f"{base_uid}_{self._csv_row_uid_suffix(r)}"
                                else:
                                    uid = base_uid
                            if uid in tombstones:
                                continue
                            cur = conn.execute(
                                """
                                INSERT OR IGNORE INTO scans(
                                    scan_uid, scanned_at, ocr_text, bin, via, ai_note,
                                    ocr_conf, latency_ms, image_path, tier_hit, t0_ms, t1_ms, t2_ms,
                                    mode_key, engine
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    uid,
                                    row_time,
                                    row_text,
                                    row_bin,
                                    via_v,
                                    (r.get("ai_note") or "").strip(),
                                    round(conf, 4),
                                    lat_v,
                                    (r.get("image") or "").replace("\\", "/").strip(),
                                    tel["tier_hit"],
                                    tel["t0_ms"],
                                    tel["t1_ms"],
                                    tel["t2_ms"],
                                    mode_v,
                                    engine_v,
                                ),
                            )
                            added += cur.rowcount
                        self._mark_file_synced(conn, file_key, mtime, size, ts)
                    imported["scans"] += added
            except (OSError, sqlite3.Error, ValueError, TypeError):
                _LOG.debug("Bỏ qua lỗi (%s:2078)", __name__, exc_info=True)

        # 2. inventory.json -> inventory (chỉ cập nhật ô có giá trị > 0 khi DB đang 0)
        inv_path = os.path.join(self.base_dir, "inventory.json")
        if os.path.isfile(inv_path):
            try:
                with self.transaction() as conn:
                    changed, mtime, size = self._file_changed_since_sync(conn, "inventory.json", inv_path, force=force)
                if changed:
                    with open(inv_path, "r", encoding="utf-8") as f:
                        inv = json.load(f)
                    if isinstance(inv, dict):
                        with self.transaction() as conn:
                            for subj, grades in inv.items():
                                if not isinstance(grades, dict):
                                    continue
                                for gr, q in grades.items():
                                    qv = max(0, _safe_int(q, 0))
                                    cur = conn.execute(
                                        "SELECT quantity FROM inventory WHERE subject=? AND grade=?", (subj, str(gr))
                                    ).fetchone()
                                    if cur is None:
                                        conn.execute(
                                            "INSERT INTO inventory(subject, grade, quantity, updated_at) VALUES (?, ?, ?, ?)",
                                            (subj, str(gr), qv, ts),
                                        )
                                        imported["inventory"] += 1
                                    elif qv > 0 and int(cur["quantity"]) == 0:
                                        conn.execute(
                                            "UPDATE inventory SET quantity=?, updated_at=? WHERE subject=? AND grade=?",
                                            (qv, ts, subj, str(gr)),
                                        )
                                        imported["inventory"] += 1
                            self._mark_file_synced(conn, "inventory.json", mtime, size, ts)
            except (OSError, sqlite3.Error, json.JSONDecodeError, ValueError, TypeError):
                _LOG.debug("Bỏ qua lỗi (%s:2078)", __name__, exc_info=True)

        # 4. learned_books.json -> learned_patterns
        learn_path = os.path.join(self.base_dir, "learned_books.json")
        if os.path.isfile(learn_path):
            try:
                with self.transaction() as conn:
                    changed, mtime, size = self._file_changed_since_sync(conn, "learned_books.json", learn_path, force=force)
                if changed:
                    with open(learn_path, "r", encoding="utf-8") as f:
                        raw = json.load(f)
                    known = raw.get("known", {}) if isinstance(raw, dict) else {}
                    with self.transaction() as conn:
                        for k, v in known.items():
                            if not isinstance(v, dict):
                                continue
                            # Operational outcomes must never be imported as PASS labels.
                            if str(v.get("bin", "")).strip().upper() in ("REJECT", "STOP", "EMPTY"):
                                continue
                            txt = str(v.get("text") or k).strip()
                            raw_k = str(k)
                            mk = str(v.get("mode") or (raw_k.split("::", 1)[0] if "::" in raw_k else "") or "mode1").strip().lower() or "mode1"
                            ck = _compact_pattern_key(txt)
                            pk = f"{mk}::{ck}" if ck else normalize_text(txt)
                            if not pk:
                                continue
                            cur = conn.execute(
                                """
                                INSERT OR IGNORE INTO learned_patterns(pattern_key, display_text, target_bin, source, mode_key, hits, updated_at)
                                VALUES (?, ?, ?, ?, ?, 1, ?)
                                """,
                                (pk, txt[:180], _clean_bin(v.get("bin"), "PASS"), str(v.get("src") or "user"), mk, ts),
                            )
                            imported["learned"] += cur.rowcount
                        self._mark_file_synced(conn, "learned_books.json", mtime, size, ts)
            except (OSError, sqlite3.Error, json.JSONDecodeError, ValueError, TypeError):
                _LOG.debug("Bỏ qua lỗi (%s:2111)", __name__, exc_info=True)

        # 5. debug_errors.log -> system_events (đồng bộ 60 dòng mới nhất chưa có)
        dbg_path = os.path.join(self.base_dir, "debug_errors.log")
        if os.path.isfile(dbg_path):
            try:
                with self.transaction() as conn:
                    changed, mtime, size = self._file_changed_since_sync(conn, "debug_errors.log", dbg_path, force=force)
                if changed:
                    with open(dbg_path, "r", encoding="utf-8", errors="replace") as f:
                        lines = [ln.strip() for ln in f.readlines()[-60:] if ln.strip()]
                    with self.transaction() as conn:
                        existing_msgs = {
                            r["message"]
                            for r in conn.execute("SELECT message FROM system_events ORDER BY id DESC LIMIT 300").fetchall()
                        }
                        for ln in lines:
                            if ln in existing_msgs:
                                continue
                            cat = "HARDWARE" if "ERR_HW_" in ln else ("NETWORK" if "ERR_NET_" in ln else ("OCR" if ("ERR_OCR_" in ln or "ERR_ROI_" in ln) else "SYSTEM"))
                            lvl = "ERROR" if "| ERROR" in ln else ("WARNING" if "| WARNING" in ln else "INFO")
                            mcode = re.search(r"\[(ERR_[A-Z0-9_]+)\]", ln)
                            code = mcode.group(1) if mcode else ""
                            conn.execute(
                                "INSERT INTO system_events(created_at, level, category, code, message, details_json) VALUES (?, ?, ?, ?, ?, '{}')",
                                (ln[:19] if len(ln) >= 19 and ln[4] == "-" else ts, lvl, cat, code, ln[:400]),
                            )
                            imported["events"] += 1
                        self._mark_file_synced(conn, "debug_errors.log", mtime, size, ts)
            except (OSError, sqlite3.Error, ValueError, TypeError):
                _LOG.debug("Bỏ qua lỗi (%s:2141)", __name__, exc_info=True)

        if imported["events"] > 0:
            try:
                self.prune_old_events(keep_last=1000)
            except (sqlite3.Error, OSError, ValueError, TypeError):
                _LOG.debug("Bỏ qua lỗi (%s:2147)", __name__, exc_info=True)

        return imported

    @staticmethod
    def _csv_safe_cell(val):
        if isinstance(val, str):
            stripped = val.lstrip(" ")
            if stripped.startswith(("=", "+", "-", "@", "\t", "\r")):
                return "'" + val
        return val

    def export_books_csv(self) -> bytes:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["ID", "ISBN", "Tên sách", "Tác giả", "Nhà xuất bản", "Năm XB", "Môn học", "Khối lớp", "Thể loại", "Giá (VND)", "Ngăn mặc định", "Xác thực PPDVN", "Tổng bản", "Còn trong kho", "Tình trạng", "Cập nhật"])
        with self.transaction() as conn:
            for r in conn.execute("SELECT * FROM books ORDER BY id DESC").fetchall():
                w.writerow([self._csv_safe_cell(x) for x in [
                    r["id"], r["isbn"] or "", r["title"], r["author"], r["publisher"], r["publish_year"] or "",
                    r["subject"], r["grade"], r["category"], r["price_vnd"] or "", r["default_bin"],
                    "PPDVN" if r["ppdvn_verified"] else "Chưa", r["total_copies"], r["available_copies"],
                    r["condition_summary"], r["updated_at"],
                ]])
        return ("\ufeff" + buf.getvalue()).encode("utf-8")

    def export_scans_csv(self) -> bytes:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["ID", "Mã quét", "Thời gian", "Chế độ", "Nội dung OCR", "Ngăn dự đoán", "Ngăn xác nhận", "Nguồn AI", "Ghi chú", "Độ rõ (%)", "Độ trễ (ms)", "Ảnh"])
        with self.transaction() as conn:
            for r in conn.execute("SELECT * FROM scans ORDER BY scanned_at DESC, id DESC").fetchall():
                c = round(float(r["ocr_conf"] or 0) * 100, 1)
                w.writerow([self._csv_safe_cell(x) for x in [
                    r["id"], r["scan_uid"], r["scanned_at"], r["mode_key"] or "mode1", r["ocr_text"], r["bin"], r["expected_bin"] or "",
                    r["via"], r["ai_note"], c, r["latency_ms"], r["image_path"],
                ]])
        return ("\ufeff" + buf.getvalue()).encode("utf-8")

    def export_inventory_csv(self) -> bytes:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Môn học", "Lớp 10", "Lớp 11", "Lớp 12", "Khác", "Tổng cộng"])
        grand = 0
        for r in self.get_inventory_matrix():
            grand += r["total"]
            w.writerow([self._csv_safe_cell(x) for x in [r["subject"], r["g10"], r["g11"], r["g12"], r["other"], r["total"]]])
        w.writerow(["TỔNG KHO THƯ VIỆN", "", "", "", "", grand])
        return ("\ufeff" + buf.getvalue()).encode("utf-8")

    def export_loans_csv(self) -> bytes:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["ID", "Tên sách", "ISBN", "Người mượn", "Lớp", "Mã thẻ", "Ngày mượn", "Hạn trả", "Ngày trả", "Trạng thái", "Tình trạng khi mượn", "Tình trạng khi trả", "Ghi chú"])
        for r in self.list_loans(limit=None):
            w.writerow([self._csv_safe_cell(x) for x in [
                r["id"], r["book_title"], r["book_isbn"] or "", r["borrower_name"], r["borrower_class"],
                r["borrower_code"], r["borrowed_at"], r["due_at"], r["returned_at"] or "",
                r["status"], r["condition_before"], r["condition_after"], r["notes"],
            ]])
        return ("\ufeff" + buf.getvalue()).encode("utf-8")

