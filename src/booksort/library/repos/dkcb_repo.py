# -*- coding: utf-8 -*-
"""DKCB sequence allocation and external mirror repository mixin."""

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

class DkcbRepoMixin:
    """DKCB sequence allocation and external mirror repository mixin."""

    def _batch_base_dir(self) -> str:
        db_dir = os.path.dirname(self.db_path)
        if self.base_dir == BASE_DIR and db_dir and os.path.abspath(db_dir) != os.path.abspath(BASE_DIR):
            return db_dir
        return self.base_dir

    def _read_external_dkcb_sources(self) -> dict:
        """Đọc best-effort mốc ĐKCB từ dkcb_sequence.sqlite và slims_batch_state.json (nếu có)."""
        base = self._batch_base_dir()
        ext_sqlite_seq = 0
        ext_sqlite_prefix = ""
        seq_db = os.path.join(base, "dkcb_sequence.sqlite")
        if os.path.isfile(seq_db):
            try:
                sc = sqlite3.connect(seq_db, timeout=5.0)
                try:
                    cols = {r[1] for r in sc.execute("PRAGMA table_info(dkcb_seq)").fetchall()}
                    if "prefix" in cols:
                        r = sc.execute("SELECT next_seq, prefix FROM dkcb_seq WHERE name = 'dkcb'").fetchone()
                        if r:
                            ext_sqlite_seq = max(0, int(r[0] or 0))
                            ext_sqlite_prefix = str(r[1] or "").strip().upper()
                    elif "next_seq" in cols:
                        r = sc.execute("SELECT next_seq FROM dkcb_seq WHERE name = 'dkcb'").fetchone()
                        if r:
                            ext_sqlite_seq = max(0, int(r[0] or 0))
                finally:
                    sc.close()
            except (sqlite3.Error, OSError, ValueError, TypeError):
                _LOG.debug("Bỏ qua lỗi đọc dkcb_sequence.sqlite", exc_info=True)

        json_seq = 0
        json_prefix = ""
        json_rev = 0
        state_path = os.path.join(base, "slims_batch_state.json")
        if os.path.isfile(state_path):
            try:
                with open(state_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    json_seq = max(0, int(raw.get("next_dkcb_seq") or 0))
                    json_prefix = str(raw.get("dkcb_prefix") or "").strip().upper()
                    json_rev = max(0, int(raw.get("dkcb_settings_rev") or 0))
            except (OSError, json.JSONDecodeError, ValueError, TypeError):
                _LOG.debug("Bỏ qua lỗi đọc slims_batch_state.json", exc_info=True)

        return {
            "sqlite_seq": ext_sqlite_seq,
            "sqlite_prefix": ext_sqlite_prefix,
            "json_seq": json_seq,
            "json_prefix": json_prefix,
            "json_rev": json_rev,
        }

    def _sync_dkcb_seq_init_conn(self, conn: sqlite3.Connection) -> None:
        """Khởi tạo/đồng bộ bảng `dkcb_seq` trong `library.db` khi mở DB lần đầu."""
        row = conn.execute("SELECT next_seq, prefix, digit_width FROM dkcb_seq WHERE id = 1").fetchone()
        max_reg_seq = 0
        for r in conn.execute("SELECT dkcb FROM dkcb_registry").fetchall():
            parsed = parse_dkcb_code(r["dkcb"])
            if parsed and parsed[1] > max_reg_seq:
                max_reg_seq = parsed[1]
        ext = self._read_external_dkcb_sources()
        cur_lib_seq = int(row["next_seq"]) if row else 1
        cur_prefix = str(row["prefix"] or "").strip().upper() if row else ""
        cur_width = max(1, int(row["digit_width"] or 5)) if row else 5
        eff_prefix = cur_prefix or ext["json_prefix"] or ext["sqlite_prefix"] or "GK"
        eff_seq = max(1, cur_lib_seq, ext["sqlite_seq"], ext["json_seq"], max_reg_seq + 1)
        conn.execute(
            "INSERT INTO dkcb_seq(id, next_seq, prefix, digit_width) VALUES (1, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET next_seq = excluded.next_seq, prefix = excluded.prefix, digit_width = excluded.digit_width",
            (eff_seq, eff_prefix, cur_width),
        )
        if ext["json_rev"] > 0:
            conn.execute(
                "INSERT OR REPLACE INTO sync_state(file_key, mtime, size, synced_at) VALUES ('dkcb_settings_rev', ?, 0, ?)",
                (float(ext["json_rev"]), now_str()),
            )

    def _ensure_dkcb_seq_conn(self, conn: sqlite3.Connection) -> tuple[int, str, int]:
        """Đọc bộ đếm ĐKCB trong `library.db`, đồng bộ nếu bên ngoài vừa gọi `update_settings()`."""
        row = conn.execute("SELECT next_seq, prefix, digit_width FROM dkcb_seq WHERE id = 1").fetchone()
        if row is None:
            self._sync_dkcb_seq_init_conn(conn)
            row = conn.execute("SELECT next_seq, prefix, digit_width FROM dkcb_seq WHERE id = 1").fetchone()
        cur_seq = max(1, int(row["next_seq"]))
        cur_prefix = str(row["prefix"] or "GK").strip().upper() or "GK"
        cur_width = max(1, int(row["digit_width"] or 5))

        ext = self._read_external_dkcb_sources()
        if ext["json_rev"] > 0:
            rev_row = conn.execute(
                "SELECT mtime FROM sync_state WHERE file_key = 'dkcb_settings_rev'"
            ).fetchone()
            recorded_rev = int(float(rev_row["mtime"])) if rev_row and rev_row["mtime"] is not None else 0
            if ext["json_rev"] > recorded_rev:
                if ext["json_seq"] >= 1:
                    cur_seq = ext["json_seq"]
                if ext["json_prefix"]:
                    cur_prefix = ext["json_prefix"]
                conn.execute(
                    "UPDATE dkcb_seq SET next_seq = ?, prefix = ? WHERE id = 1",
                    (cur_seq, cur_prefix),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO sync_state(file_key, mtime, size, synced_at) VALUES ('dkcb_settings_rev', ?, 0, ?)",
                    (float(ext["json_rev"]), now_str()),
                )
        return cur_seq, cur_prefix, cur_width

    def _schedule_dkcb_sync(self, next_seq: int, prefix: str) -> None:
        payload = {"next_seq": max(1, int(next_seq)), "prefix": str(prefix or "GK").strip().upper() or "GK"}
        stack = getattr(self._local, "tx_stack", None)
        if stack:
            stack[-1]["pending_dkcb_sync"] = payload
            return
        self._mirror_dkcb_external(payload)

    def _mirror_dkcb_external(self, sync_info: dict) -> None:
        """Đồng bộ best-effort `dkcb_seq` ra `dkcb_sequence.sqlite` và `slims_batch_state.json` SAU KHI commit."""
        if not isinstance(sync_info, dict):
            return
        base = self._batch_base_dir()
        if not base or not os.path.isdir(base):
            return
        next_seq = max(1, int(sync_info.get("next_seq") or 1))
        prefix = str(sync_info.get("prefix") or "GK").strip().upper() or "GK"
        try:
            seq_db = os.path.join(base, "dkcb_sequence.sqlite")
            seq_conn = sqlite3.connect(seq_db, timeout=5.0, isolation_level=None)
            try:
                seq_conn.execute("PRAGMA journal_mode=WAL")
                seq_conn.execute(
                    "CREATE TABLE IF NOT EXISTS dkcb_seq (name TEXT PRIMARY KEY, next_seq INTEGER NOT NULL)"
                )
                seq_conn.execute("BEGIN IMMEDIATE")
                seq_conn.execute(
                    "INSERT INTO dkcb_seq(name, next_seq) VALUES ('dkcb', ?) "
                    "ON CONFLICT(name) DO UPDATE SET next_seq = excluded.next_seq",
                    (next_seq,),
                )
                seq_conn.execute("COMMIT")
            except Exception:
                try:
                    seq_conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                seq_conn.close()
        except (sqlite3.Error, OSError):
            _LOG.debug("Bỏ qua lỗi đồng bộ best-effort dkcb_sequence.sqlite", exc_info=True)

        try:
            from booksort.core.io_utils import atomic_write_json, file_lock
            state_path = os.path.join(base, "slims_batch_state.json")
            if os.path.isfile(state_path):
                with file_lock(state_path):
                    try:
                        with open(state_path, "r", encoding="utf-8") as f:
                            state_obj = json.load(f)
                        if not isinstance(state_obj, dict):
                            state_obj = {}
                    except (OSError, json.JSONDecodeError, ValueError, TypeError):
                        state_obj = {}
                    state_obj["next_dkcb_seq"] = next_seq
                    if prefix:
                        state_obj["dkcb_prefix"] = prefix
                        if isinstance(state_obj.get("header"), dict):
                            state_obj["header"]["dkcb_prefix"] = prefix
                    atomic_write_json(state_path, state_obj, indent=2, ensure_ascii=False)
        except (OSError, ValueError, TypeError, RuntimeError):
            _LOG.debug("Bỏ qua lỗi đồng bộ best-effort slims_batch_state.json", exc_info=True)

    def set_dkcb_sequence(
        self,
        next_seq: int | None = None,
        prefix: str | None = None,
        digit_width: int | None = None,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> dict:
        """Cập nhật bộ đếm ĐKCB trong `library.db` trong transaction (dùng cho cài đặt batch)."""
        def _apply(c: sqlite3.Connection) -> dict:
            cur_seq, cur_pref, cur_w = self._ensure_dkcb_seq_conn(c)
            eff_seq = max(1, int(next_seq)) if next_seq is not None else cur_seq
            eff_pref = re.sub(r"[^A-Za-z0-9._-]", "", str(prefix or "").strip().upper())[:6] if prefix is not None else cur_pref
            if not eff_pref:
                eff_pref = cur_pref or "GK"
            eff_w = max(1, int(digit_width)) if digit_width is not None else cur_w
            c.execute(
                "UPDATE dkcb_seq SET next_seq = ?, prefix = ?, digit_width = ? WHERE id = 1",
                (eff_seq, eff_pref, eff_w),
            )
            self._schedule_dkcb_sync(eff_seq, eff_pref)
            return {"next_seq": eff_seq, "prefix": eff_pref, "digit_width": eff_w}

        if conn is not None:
            return _apply(conn)
        with self.transaction(immediate=True) as c:
            return _apply(c)

    def _allocate_dkcb_in_conn(
        self,
        conn: sqlite3.Connection,
        copy_count: int = 1,
        prefix: str = "",
        digit_width: int = 0,
        book_id: int | None = None,
        ts: str = "",
    ) -> dict:
        """Cấp phát ĐKCB nguyên tử bên trong cùng transaction `library.db` (tự rollback nếu transaction hủy)."""
        cnt = max(1, int(copy_count or 1))
        ts_val = ts or now_str()
        cur_seq, db_prefix, db_width = self._ensure_dkcb_seq_conn(conn)
        req_prefix = str(prefix or "").strip().upper()
        eff_prefix = req_prefix or db_prefix or "GK"
        eff_width = max(1, int(digit_width or db_width or 5))
        uses_main_seq = (eff_prefix == db_prefix)

        if uses_main_seq:
            seq = max(1, cur_seq)
        else:
            max_for_pref = 0
            for r in conn.execute("SELECT dkcb FROM dkcb_registry").fetchall():
                p = parse_dkcb_code(r["dkcb"])
                if p and p[0] == eff_prefix and p[1] > max_for_pref:
                    max_for_pref = p[1]
            seq = max(1, max_for_pref + 1)

        allocated: list[str] = []
        limit_seq = seq + cnt + 5000
        while len(allocated) < cnt and seq < limit_seq:
            cand = format_dkcb_code(eff_prefix, seq, eff_width)
            seq += 1
            row = conn.execute("SELECT book_id FROM dkcb_registry WHERE dkcb = ?", (cand,)).fetchone()
            if row is not None and row["book_id"] is not None:
                continue
            if book_id is not None:
                if row is None:
                    conn.execute(
                        "INSERT INTO dkcb_registry(dkcb, book_id, created_at) VALUES (?, ?, ?)",
                        (cand, int(book_id), ts_val),
                    )
                else:
                    conn.execute(
                        "UPDATE dkcb_registry SET book_id = ? WHERE dkcb = ? AND book_id IS NULL",
                        (int(book_id), cand),
                    )
            if cand not in allocated:
                allocated.append(cand)

        if len(allocated) < cnt:
            raise RuntimeError("Không thể cấp đủ mã ĐKCB trống")

        if uses_main_seq:
            conn.execute(
                "UPDATE dkcb_seq SET next_seq = ?, prefix = ?, digit_width = ? WHERE id = 1",
                (seq, eff_prefix, eff_width),
            )
            self._schedule_dkcb_sync(seq, eff_prefix)
            next_seq_out = seq
        else:
            next_seq_out = cur_seq

        first_parsed = parse_dkcb_code(allocated[0])
        return {
            "dkcb_prefix": eff_prefix,
            "start_seq": first_parsed[1] if first_parsed else 1,
            "dkcb_first": allocated[0],
            "dkcb_list": allocated,
            "next_dkcb_seq": next_seq_out,
        }

    def _sync_book_dkcb_conn(
        self,
        conn: sqlite3.Connection,
        book_id: int,
        total_copies: int,
        slims_obj: dict,
        existing_slims_obj: dict | None = None,
        *,
        allocate_missing: bool = True,
        ensure_dkcb: bool = True,
        default_prefix: str = "",
        ts: str = "",
    ) -> tuple[dict, list[str], list[str]]:
        """Đồng bộ mã ĐKCB của đầu sách với `dkcb_registry` và tự cấp bổ sung đủ `total_copies`."""
        ts_val = ts or now_str()
        merged_slims = dict(slims_obj) if isinstance(slims_obj, dict) else {}
        old_slims = dict(existing_slims_obj) if isinstance(existing_slims_obj, dict) else {}
        cur_seq, db_prefix, db_width = self._ensure_dkcb_seq_conn(conn)

        reg_codes = [
            str(r["dkcb"]).strip().upper()
            for r in conn.execute(
                "SELECT dkcb FROM dkcb_registry WHERE book_id = ? ORDER BY rowid ASC",
                (int(book_id),),
            ).fetchall()
            if str(r["dkcb"] or "").strip()
        ]

        # Thu thập mã từ slims_json mới và cũ (bao gồm khôi phục từ Mã Đoạn nếu thiếu Mã ĐKCB bổ sung)
        candidate_sources = []
        for src_dict in (old_slims, merged_slims):
            if not src_dict:
                continue
            candidate_sources.extend(collect_dkcb_codes(src_dict))

        # Giữ Mã ĐKCB gốc làm mã đầu nếu thuộc đầu sách này
        preferred_first = str(
            old_slims.get("Mã ĐKCB") or merged_slims.get("Mã ĐKCB") or ""
        ).strip().upper()
        ordered_candidates = collect_dkcb_codes(
            preferred_first if preferred_first in candidate_sources or preferred_first in reg_codes else None,
            reg_codes,
            candidate_sources,
        )

        book_codes: list[str] = []
        reg_set = set(reg_codes)
        max_main_seq_seen = 0
        for code in ordered_candidates:
            if code in reg_set:
                book_codes.append(code)
            else:
                row_own = conn.execute("SELECT book_id FROM dkcb_registry WHERE dkcb = ?", (code,)).fetchone()
                if row_own is None:
                    conn.execute(
                        "INSERT INTO dkcb_registry(dkcb, book_id, created_at) VALUES (?, ?, ?)",
                        (code, int(book_id), ts_val),
                    )
                    book_codes.append(code)
                    reg_set.add(code)
                elif row_own["book_id"] is None:
                    conn.execute(
                        "UPDATE dkcb_registry SET book_id = ? WHERE dkcb = ? AND book_id IS NULL",
                        (int(book_id), code),
                    )
                    book_codes.append(code)
                    reg_set.add(code)
                elif int(row_own["book_id"]) == int(book_id):
                    book_codes.append(code)
                    reg_set.add(code)
                else:
                    continue
            parsed_c = parse_dkcb_code(code)
            if parsed_c and parsed_c[0] == db_prefix and parsed_c[1] > max_main_seq_seen:
                max_main_seq_seen = parsed_c[1]

        if max_main_seq_seen >= cur_seq:
            new_seq = max_main_seq_seen + 1
            conn.execute("UPDATE dkcb_seq SET next_seq = ? WHERE id = 1", (new_seq,))
            self._schedule_dkcb_sync(new_seq, db_prefix)

        newly_allocated: list[str] = []
        if allocate_missing and total_copies > len(book_codes):
            needed = total_copies - len(book_codes)
            parsed_first = parse_dkcb_code(book_codes[0]) if book_codes else None
            pref = parsed_first[0] if parsed_first else (str(default_prefix or "").strip().upper() or db_prefix)
            width = parsed_first[2] if parsed_first else db_width
            alloc = self._allocate_dkcb_in_conn(
                conn,
                copy_count=needed,
                prefix=pref,
                digit_width=width,
                book_id=int(book_id),
                ts=ts_val,
            )
            for c_norm in alloc.get("dkcb_list") or []:
                if c_norm not in book_codes:
                    book_codes.append(c_norm)
                    newly_allocated.append(c_norm)

        if book_codes:
            merged_slims["Mã ĐKCB"] = book_codes[0]
            if len(book_codes) > 1:
                merged_slims["Mã ĐKCB bổ sung"] = ", ".join(book_codes[1:])
            else:
                merged_slims.pop("Mã ĐKCB bổ sung", None)
            if newly_allocated or len(book_codes) > 1 or not str(merged_slims.get("Mã Đoạn") or "").strip():
                merged_slims["Mã Đoạn"] = format_dkcb_segments(book_codes)
            merged_slims["Số bản"] = total_copies
        elif merged_slims or old_slims:
            merged_slims["Số bản"] = total_copies

        return merged_slims, book_codes, newly_allocated

    def allocate_free_dkcb_range(self, batch_mgr=None, copy_count: int = 1, prefix: str = "", digit_width: int = 5) -> dict:
        """Cấp dải ĐKCB mới nguyên tử trong `library.db`, bỏ qua mọi mã đã tồn tại trong `dkcb_registry`."""
        cnt = max(1, int(copy_count or 1))
        eff_pref = str(prefix or "").strip().upper()
        with self.transaction(immediate=True) as conn:
            if batch_mgr is not None and not eff_pref:
                try:
                    st = batch_mgr.get_state()
                    st_pref = str(st.get("dkcb_prefix") or "").strip().upper()
                    if st_pref:
                        eff_pref = st_pref
                except (AttributeError, TypeError, ValueError, OSError, RuntimeError):
                    _LOG.debug("Bỏ qua lỗi đọc batch_mgr", exc_info=True)
            alloc = self._allocate_dkcb_in_conn(
                conn,
                copy_count=cnt,
                prefix=eff_pref,
                digit_width=digit_width,
                book_id=None,
            )
        collected = list(alloc.get("dkcb_list") or [])
        first = alloc.get("dkcb_first") or ""
        next_seq = int(alloc.get("next_dkcb_seq") or 1)
        parsed_c = [parse_dkcb_code(c) for c in collected]
        is_contiguous = (
            len(collected) == cnt
            and all(p is not None for p in parsed_c)
            and all(
                p[0] == parsed_c[0][0] and p[2] == parsed_c[0][2] and p[1] == parsed_c[0][1] + idx
                for idx, p in enumerate(parsed_c)
            )
        )
        if is_contiguous and parsed_c[0]:
            p0 = parsed_c[0]
            dk_range = (
                f"({p0[1]:0{p0[2]}d}-{p0[1] + cnt - 1:0{p0[2]}d})"
                if cnt > 1
                else f"({p0[1]:0{p0[2]}d})"
            )
        else:
            dk_range = format_dkcb_segments(collected)
        return {
            "dkcb_prefix": alloc.get("dkcb_prefix") or eff_pref or "GK",
            "start_seq": alloc.get("start_seq") or 1,
            "dkcb_first": first,
            "dkcb_range": dk_range,
            "dkcb_list": collected,
            "next_dkcb_seq": next_seq,
        }

