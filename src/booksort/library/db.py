#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
library_db.py - Cơ sở dữ liệu quan hệ chuẩn Production (SQLite WAL + ACID + Backup)
cho Hệ thống Chuyển đổi số Thư viện & Băng tải Phân loại Sách AI (BookSort AI).

Tính năng chính:
  - SQLite chế độ WAL (Write-Ahead Logging), Foreign Keys ON, busy_timeout 5s -> đọc/ghi đồng thời an toàn
    giữa ứng dụng Desktop (ui_modern.py) và Web Database Server (dashboard_server.py).
  - 7 bảng chuẩn hóa: schema_migrations, books, scans, inventory, loans, learned_patterns, system_events.
  - Đồng bộ hai chiều an toàn với tệp cũ (scan_log.csv, inventory.json, learned_books.json,
    book_metadata_cache.json, debug_errors.log) để không mất dữ liệu lịch sử.
  - Hỗ trợ sao lưu nóng (SQLite Online Backup API) và xuất CSV chuẩn UTF-8-BOM cho Excel.
"""

import csv
import datetime
import difflib
import hashlib
import io
import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
import uuid
from contextlib import contextmanager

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
import logging

_LOG = logging.getLogger(__name__)


from booksort.library.db_common import (  # noqa: F401 - public re-exports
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
    _SQL_IDENT_RE,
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
from booksort.library.repos import (
    CatalogRepoMixin,
    DkcbRepoMixin,
    LoansRfidRepoMixin,
    ScansRepoMixin,
    SyncExportRepoMixin,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     INTEGER PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS books (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    isbn              TEXT UNIQUE,
    title             TEXT NOT NULL,
    normalized_title  TEXT NOT NULL,
    author            TEXT DEFAULT '',
    publisher         TEXT DEFAULT '',
    publish_year      INTEGER,
    subject           TEXT DEFAULT 'Khác & Truyện',
    grade             TEXT DEFAULT 'Khác',
    category          TEXT DEFAULT '',
    price_vnd         INTEGER,
    currency          TEXT DEFAULT 'VND',
    default_bin       TEXT DEFAULT 'PASS' CHECK(default_bin IN ('1R', '2R', 'PASS')),
    ppdvn_verified    INTEGER DEFAULT 0 CHECK(ppdvn_verified IN (0, 1)),
    source            TEXT DEFAULT 'manual',
    total_copies      INTEGER DEFAULT 1 CHECK(total_copies >= 0),
    available_copies  INTEGER DEFAULT 1 CHECK(available_copies >= 0),
    condition_summary TEXT DEFAULT 'Tốt',
    cover_image       TEXT DEFAULT '',
    description       TEXT DEFAULT '',
    page_count        INTEGER,
    language          TEXT DEFAULT 'vi',
    target_audience   TEXT DEFAULT '',
    key_topics        TEXT DEFAULT '',
    notes             TEXT DEFAULT '',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_books_norm_title ON books(normalized_title);
CREATE INDEX IF NOT EXISTS idx_books_subject_grade ON books(subject, grade);
CREATE INDEX IF NOT EXISTS idx_books_bin ON books(default_bin);

CREATE TABLE IF NOT EXISTS scans (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_uid     TEXT UNIQUE,
    scanned_at   TEXT NOT NULL,
    book_id      INTEGER REFERENCES books(id) ON DELETE SET NULL,
    ocr_text     TEXT DEFAULT '',
    bin          TEXT NOT NULL CHECK(bin IN ('1R', '2R', 'PASS', 'REJECT', 'STOP', 'EMPTY')),
    via          TEXT DEFAULT '',
    ai_note      TEXT DEFAULT '',
    ocr_conf     REAL DEFAULT 0.0,
    latency_ms   INTEGER DEFAULT 0,
    mode_key     TEXT DEFAULT 'mode1',
    engine       TEXT DEFAULT 'hybrid',
    image_path   TEXT DEFAULT '',
    verified     INTEGER DEFAULT 0 CHECK(verified IN (0, 1)),
    expected_bin TEXT CHECK(expected_bin IS NULL OR expected_bin IN ('1R', '2R', 'PASS')),
    metadata_json TEXT DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_scans_time ON scans(scanned_at DESC);
CREATE INDEX IF NOT EXISTS idx_scans_bin ON scans(bin);
CREATE INDEX IF NOT EXISTS idx_scans_book ON scans(book_id);

CREATE TABLE IF NOT EXISTS inventory (
    subject    TEXT NOT NULL,
    grade      TEXT NOT NULL,
    quantity   INTEGER NOT NULL DEFAULT 0 CHECK(quantity >= 0),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (subject, grade)
);

CREATE TABLE IF NOT EXISTS loans (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id          INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    borrower_name    TEXT NOT NULL,
    borrower_class   TEXT DEFAULT '',
    borrower_code    TEXT DEFAULT '',
    borrowed_at      TEXT NOT NULL,
    due_at           TEXT NOT NULL,
    returned_at      TEXT,
    status           TEXT NOT NULL DEFAULT 'BORROWED' CHECK(status IN ('BORROWED', 'RETURNED', 'OVERDUE')),
    condition_before TEXT DEFAULT 'Tốt',
    condition_after  TEXT DEFAULT '',
    notes            TEXT DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_loans_status ON loans(status);
CREATE INDEX IF NOT EXISTS idx_loans_book ON loans(book_id);

CREATE TABLE IF NOT EXISTS learned_patterns (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern_key  TEXT NOT NULL UNIQUE,
    display_text TEXT NOT NULL,
    target_bin   TEXT NOT NULL CHECK(target_bin IN ('1R', '2R', 'PASS')),
    source       TEXT DEFAULT 'user',
    mode_key     TEXT DEFAULT 'mode1',
    hits         INTEGER DEFAULT 1,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS system_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at   TEXT NOT NULL,
    level        TEXT NOT NULL DEFAULT 'INFO',
    category     TEXT NOT NULL DEFAULT 'DB',
    code         TEXT DEFAULT '',
    message      TEXT NOT NULL,
    details_json TEXT DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_events_time ON system_events(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_cat ON system_events(category);
CREATE INDEX IF NOT EXISTS idx_events_cat_time ON system_events(category, created_at DESC);

CREATE TABLE IF NOT EXISTS sync_state (
    file_key  TEXT PRIMARY KEY,
    mtime     REAL DEFAULT 0.0,
    size      INTEGER DEFAULT 0,
    synced_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dkcb_seq (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    next_seq    INTEGER NOT NULL,
    prefix      TEXT NOT NULL DEFAULT 'GK',
    digit_width INTEGER NOT NULL DEFAULT 5
);
"""


class LibraryDB(
    DkcbRepoMixin,
    CatalogRepoMixin,
    ScansRepoMixin,
    LoansRfidRepoMixin,
    SyncExportRepoMixin,
):
    """Quản lý kết nối và thao tác dữ liệu SQLite WAL chuẩn Production."""

    def __init__(self, db_path: str = DEFAULT_DB_PATH, base_dir: str = BASE_DIR):
        self.db_path = os.path.abspath(db_path)
        self.base_dir = os.path.abspath(base_dir)
        self._lock = threading.RLock()
        self._local = threading.local()
        self._conns = []
        self.started_at = time.time()
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_schema()

    def _new_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _connect(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.execute("SELECT 1")
                return conn
            except (sqlite3.Error, AttributeError):
                old_conn = conn
                self._local.conn = None
                try:
                    old_conn.close()
                except (sqlite3.Error, OSError, AttributeError):
                    pass
                with self._lock:
                    self._conns = [c for c in self._conns if c is not old_conn]
                conn = None
        conn = self._new_connection()
        self._local.conn = conn
        with self._lock:
            self._conns.append(conn)
        return conn

    def release_thread_connection(self):
        """Đóng và gỡ riêng kết nối của thread hiện tại (dùng sau mỗi request Flask)."""
        conn = getattr(self._local, "conn", None)
        self._local.conn = None
        if conn is not None:
            try:
                conn.close()
            except (sqlite3.Error, OSError, ValueError, RuntimeError, AttributeError):
                _LOG.debug("Bỏ qua lỗi đóng kết nối thread", exc_info=True)
            with self._lock:
                self._conns = [c for c in self._conns if c is not conn]

    def close(self):
        """Đóng toàn bộ kết nối SQLite đang giữ theo thread (dùng khi tắt app hoặc dọn dẹp test)."""
        with self._lock:
            for c in self._conns:
                try:
                    c.close()
                except (sqlite3.Error, OSError, ValueError, RuntimeError, AttributeError):
                    _LOG.debug("Bỏ qua lỗi (%s:311)", __name__, exc_info=True)
            self._conns.clear()
            self._local.conn = None

    @contextmanager
    def transaction(self, immediate: bool = False):
        # Giữ giao dịch hiện hữu khi các hàm lưu sách gọi lẫn nhau.
        with self._lock:
            conn = self._connect()
            nested = conn.in_transaction
            stack = getattr(self._local, "tx_stack", None)
            if stack is None:
                stack = []
                self._local.tx_stack = stack
            frame = {"pending_inventory_mirror": False, "pending_dkcb_sync": None}
            sp_name = f"library_nested_{len(stack)}"
            if nested:
                conn.execute(f"SAVEPOINT {sp_name}")
            elif immediate:
                conn.execute("BEGIN IMMEDIATE")
            stack.append(frame)
            try:
                yield conn
                if nested:
                    conn.execute(f"RELEASE {sp_name}")
                else:
                    conn.commit()
            except BaseException:
                stack.pop()
                if nested and conn.in_transaction:
                    conn.execute(f"ROLLBACK TO {sp_name}")
                    conn.execute(f"RELEASE {sp_name}")
                else:
                    conn.rollback()
                raise
            else:
                stack.pop()
                if nested:
                    if frame["pending_inventory_mirror"] and stack:
                        stack[-1]["pending_inventory_mirror"] = True
                    if frame["pending_dkcb_sync"] and stack:
                        stack[-1]["pending_dkcb_sync"] = frame["pending_dkcb_sync"]
                else:
                    if frame["pending_inventory_mirror"]:
                        self._mirror_inventory_json()
                    if frame["pending_dkcb_sync"]:
                        self._mirror_dkcb_external(frame["pending_dkcb_sync"])

    def _init_schema(self):
        with self.transaction() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.execute(
                "CREATE TABLE IF NOT EXISTS scan_tombstones ("
                "scan_uid TEXT PRIMARY KEY, deleted_at TEXT NOT NULL, row_fingerprint TEXT DEFAULT '')"
            )
            tomb_cols = {r["name"] for r in conn.execute("PRAGMA table_info(scan_tombstones)").fetchall()}
            if "row_fingerprint" not in tomb_cols:
                conn.execute("ALTER TABLE scan_tombstones ADD COLUMN row_fingerprint TEXT DEFAULT ''")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS book_save_ops ("
                "op_key TEXT PRIMARY KEY, book_id INTEGER NOT NULL, created_at TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS dkcb_registry ("
                "dkcb TEXT PRIMARY KEY, book_id INTEGER, created_at TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS dkcb_seq ("
                "id INTEGER PRIMARY KEY CHECK (id = 1), "
                "next_seq INTEGER NOT NULL, "
                "prefix TEXT NOT NULL DEFAULT 'GK', "
                "digit_width INTEGER NOT NULL DEFAULT 5)"
            )
            self._sync_dkcb_seq_init_conn(conn)
            # Nâng cấp tự động không mất dữ liệu (Schema v1 -> v2 -> v3)
            book_cols = {r["name"] for r in conn.execute("PRAGMA table_info(books)").fetchall()}
            for col_name, col_def in (
                ("description", "TEXT DEFAULT ''"),
                ("page_count", "INTEGER"),
                ("language", "TEXT DEFAULT 'vi'"),
                ("target_audience", "TEXT DEFAULT ''"),
                ("key_topics", "TEXT DEFAULT ''"),
                ("edition_key", "TEXT DEFAULT ''"),
                ("cover_phash", "TEXT DEFAULT ''"),
                ("subtitle", "TEXT DEFAULT ''"),
                ("cover_highlights", "TEXT DEFAULT ''"),
                ("slims_json", "TEXT DEFAULT '{}'"),
                ("shelf_location", "TEXT DEFAULT ''"),
            ):
                if col_name not in book_cols:
                    safe_col = _validate_sql_ident(col_name)
                    conn.execute(f"ALTER TABLE books ADD COLUMN {safe_col} {col_def}")
            scan_cols = {r["name"] for r in conn.execute("PRAGMA table_info(scans)").fetchall()}
            for col_name, col_def in (
                ("metadata_json", "TEXT DEFAULT '{}'"),
                ("cover_phash", "TEXT DEFAULT ''"),
                ("is_duplicate_scan", "INTEGER DEFAULT 0"),
                ("tier_hit", "TEXT DEFAULT ''"),
                ("t0_ms", "INTEGER DEFAULT 0"),
                ("t1_ms", "INTEGER DEFAULT 0"),
                ("t2_ms", "INTEGER DEFAULT 0"),
                ("shelf_location", "TEXT DEFAULT ''"),
            ):
                if col_name not in scan_cols:
                    safe_col = _validate_sql_ident(col_name)
                    conn.execute(f"ALTER TABLE scans ADD COLUMN {safe_col} {col_def}")
            tbl_row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='scans'").fetchone()
            if tbl_row and "REJECT" not in (tbl_row["sql"] or ""):
                cur_cols = [r["name"] for r in conn.execute("PRAGMA table_info(scans)").fetchall()]
                canonical = [
                    "id", "scan_uid", "scanned_at", "book_id", "ocr_text", "bin", "via",
                    "ai_note", "ocr_conf", "latency_ms", "mode_key", "engine", "image_path",
                    "verified", "expected_bin", "metadata_json", "cover_phash", "is_duplicate_scan",
                    "tier_hit", "t0_ms", "t1_ms", "t2_ms", "shelf_location",
                ]
                copy_cols = [c for c in canonical if c in cur_cols]
                col_csv = ", ".join(copy_cols)
                select_exprs = [
                    "CASE WHEN upper(bin) IN ('1R','2R','PASS','REJECT','STOP','EMPTY') THEN upper(bin) ELSE 'PASS' END"
                    if c == "bin" else c
                    for c in copy_cols
                ]
                conn.commit()
                conn.execute("PRAGMA foreign_keys=OFF;")
                try:
                    conn.execute("DROP TABLE IF EXISTS scans_v4")
                    conn.execute(
                        """
                        CREATE TABLE scans_v4 (
                            id                INTEGER PRIMARY KEY AUTOINCREMENT,
                            scan_uid          TEXT UNIQUE,
                            scanned_at        TEXT NOT NULL,
                            book_id           INTEGER REFERENCES books(id) ON DELETE SET NULL,
                            ocr_text          TEXT DEFAULT '',
                            bin               TEXT NOT NULL CHECK(bin IN ('1R', '2R', 'PASS', 'REJECT', 'STOP', 'EMPTY')),
                            via               TEXT DEFAULT '',
                            ai_note           TEXT DEFAULT '',
                            ocr_conf          REAL DEFAULT 0.0,
                            latency_ms        INTEGER DEFAULT 0,
                            mode_key          TEXT DEFAULT 'mode1',
                            engine            TEXT DEFAULT 'hybrid',
                            image_path        TEXT DEFAULT '',
                            verified          INTEGER DEFAULT 0 CHECK(verified IN (0, 1)),
                            expected_bin      TEXT CHECK(expected_bin IS NULL OR expected_bin IN ('1R', '2R', 'PASS')),
                            metadata_json     TEXT DEFAULT '{}',
                            cover_phash       TEXT DEFAULT '',
                            is_duplicate_scan INTEGER DEFAULT 0,
                            tier_hit          TEXT DEFAULT '',
                            t0_ms             INTEGER DEFAULT 0,
                            t1_ms             INTEGER DEFAULT 0,
                            t2_ms             INTEGER DEFAULT 0,
                            shelf_location    TEXT DEFAULT ''
                        )
                        """
                    )
                    conn.execute(f"INSERT INTO scans_v4 ({col_csv}) SELECT {', '.join(select_exprs)} FROM scans")
                    conn.execute("DROP TABLE scans")
                    conn.execute("ALTER TABLE scans_v4 RENAME TO scans")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_scans_time ON scans(scanned_at DESC)")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_scans_bin ON scans(bin)")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_scans_book ON scans(book_id)")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_scans_phash ON scans(cover_phash)")
                    conn.commit()
                finally:
                    conn.execute("PRAGMA foreign_keys=ON;")
            loan_cols = {r["name"] for r in conn.execute("PRAGMA table_info(loans)").fetchall()}
            for col_name, col_def in (
                ("borrow_image", "TEXT DEFAULT ''"),
                ("return_image", "TEXT DEFAULT ''"),
                ("compare_image", "TEXT DEFAULT ''"),
                ("damage_score", "REAL DEFAULT 0.0"),
                ("damage_regions_json", "TEXT DEFAULT '[]'"),
                ("fog_warning", "INTEGER DEFAULT 0"),
                ("borrower_rfid_uid", "TEXT DEFAULT ''"),
            ):
                if col_name not in loan_cols:
                    safe_col = _validate_sql_ident(col_name)
                    conn.execute(f"ALTER TABLE loans ADD COLUMN {safe_col} {col_def}")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_loans_borrower_rfid ON loans(borrower_rfid_uid)")

            learned_cols = {r["name"] for r in conn.execute("PRAGMA table_info(learned_patterns)").fetchall()}
            if "mode_key" not in learned_cols:
                conn.execute("ALTER TABLE learned_patterns ADD COLUMN mode_key TEXT DEFAULT 'mode1'")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_learned_mode ON learned_patterns(mode_key)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rfid_tags (
                    uid            TEXT PRIMARY KEY,
                    tag_type       TEXT DEFAULT 'borrower',
                    book_id        INTEGER,
                    book_title     TEXT DEFAULT '',
                    author         TEXT DEFAULT '',
                    dkcb_code      TEXT DEFAULT '',
                    shelf_location TEXT DEFAULT '',
                    borrower_name  TEXT DEFAULT '',
                    borrower_class TEXT DEFAULT '',
                    borrower_code  TEXT DEFAULT '',
                    notes          TEXT DEFAULT '',
                    created_at     TEXT NOT NULL,
                    updated_at     TEXT NOT NULL
                )
                """
            )
            rfid_cols = {r["name"] for r in conn.execute("PRAGMA table_info(rfid_tags)").fetchall()}
            if "borrower_code" not in rfid_cols:
                conn.execute("ALTER TABLE rfid_tags ADD COLUMN borrower_code TEXT DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_rfid_book ON rfid_tags(book_id)")

            for ver, desc in (
                (1, "Initial Smart Library relational schema (7 tables + WAL)"),
                (2, "Rich book dossier fields (summary, page_count, topics, scan metadata_json)"),
                (3, "Edition pHash deduplication, fuzzy search & loan return CV damage comparison"),
                (4, "Support REJECT/STOP/EMPTY scan outcomes & 14-subject inventory matrix"),
                (5, "Add mode_key to learned_patterns & 2-way config/learned/inventory sync"),
                (6, "Add AI tier telemetry columns (tier_hit, t0_ms, t1_ms, t2_ms) & incremental legacy sync_state"),
            ):
                cur = conn.execute("SELECT 1 FROM schema_migrations WHERE version = ?", (ver,))
                if cur.fetchone() is None:
                    conn.execute(
                        "INSERT INTO schema_migrations(version, description, applied_at) VALUES (?, ?, ?)",
                        (ver, desc, now_str()),
                    )
            # Khởi tạo sẵn ma trận kiểm kê 14 môn x 3 khối nếu chưa có
            ts = now_str()
            for subj in DEFAULT_SUBJECTS:
                for gr in DEFAULT_GRADES:
                    conn.execute(
                        "INSERT OR IGNORE INTO inventory(subject, grade, quantity, updated_at) VALUES (?, ?, 0, ?)",
                        (subj, gr, ts),
                    )
            # Chỉ mục tăng tốc tra cứu edition_key & cover_phash trên kho lớn
            conn.execute("CREATE INDEX IF NOT EXISTS idx_books_edition_key ON books(edition_key)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_scans_phash ON scans(cover_phash)")
            # Bảng tìm kiếm toàn văn FTS5 (nếu SQLite hỗ trợ) cho kho > 10.000 đầu sách
            try:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS books_fts USING fts5(
                        book_id UNINDEXED, title, normalized_title, author, publisher, subject, category, description
                    )
                    """
                )
                # Trigger đồng bộ FTS chỉ dùng hàm SQL thuần (không UDF) để mọi connection SQLite
                # (kể cả công cụ ngoài) đều INSERT/UPDATE/DELETE bảng books được.
                for trg in ("trg_books_fts_ai", "trg_books_fts_au", "trg_books_fts_ad"):
                    conn.execute(f"DROP TRIGGER IF EXISTS {trg}")
                conn.execute(
                    """
                    CREATE TRIGGER trg_books_fts_ai AFTER INSERT ON books BEGIN
                        DELETE FROM books_fts WHERE book_id = NEW.id;
                        INSERT INTO books_fts(book_id, title, normalized_title, author, publisher, subject, category, description)
                        VALUES (
                            NEW.id, COALESCE(NEW.title, ''), lower(COALESCE(NEW.title, '')),
                            COALESCE(NEW.author, ''), COALESCE(NEW.publisher, ''),
                            COALESCE(NEW.subject, ''), COALESCE(NEW.category, ''), COALESCE(NEW.description, '')
                        );
                    END
                    """
                )
                conn.execute(
                    """
                    CREATE TRIGGER trg_books_fts_au
                    AFTER UPDATE OF title, normalized_title, author, publisher, subject, category, description ON books BEGIN
                        DELETE FROM books_fts WHERE book_id = NEW.id;
                        INSERT INTO books_fts(book_id, title, normalized_title, author, publisher, subject, category, description)
                        VALUES (
                            NEW.id, COALESCE(NEW.title, ''), lower(COALESCE(NEW.title, '')),
                            COALESCE(NEW.author, ''), COALESCE(NEW.publisher, ''),
                            COALESCE(NEW.subject, ''), COALESCE(NEW.category, ''), COALESCE(NEW.description, '')
                        );
                    END
                    """
                )
                conn.execute(
                    """
                    CREATE TRIGGER trg_books_fts_ad AFTER DELETE ON books BEGIN
                        DELETE FROM books_fts WHERE book_id = OLD.id;
                    END
                    """
                )
                fts_cnt = conn.execute("SELECT COUNT(*) FROM books_fts").fetchone()[0]
                bk_cnt = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
                if bk_cnt > 0 and fts_cnt != bk_cnt:
                    self._rebuild_books_fts_conn(conn)
            except sqlite3.OperationalError:
                _LOG.debug("Bỏ qua lỗi (%s:474)", __name__, exc_info=True)

    def _sync_book_fts_conn(self, conn, book_id: int):
        try:
            conn.execute("DELETE FROM books_fts WHERE book_id = ?", (int(book_id),))
            r = conn.execute(
                "SELECT id, title, normalized_title, author, publisher, subject, category, description FROM books WHERE id = ?",
                (int(book_id),),
            ).fetchone()
            if r:
                conn.execute(
                    "INSERT INTO books_fts(book_id, title, normalized_title, author, publisher, subject, category, description) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        r["id"], r["title"] or "", r["normalized_title"] or "",
                        normalize_text(r["author"] or ""), normalize_text(r["publisher"] or ""),
                        r["subject"] or "", r["category"] or "", r["description"] or "",
                    ),
                )
        except sqlite3.OperationalError:
            _LOG.debug("Bỏ qua lỗi (%s:493)", __name__, exc_info=True)

    def _rebuild_books_fts_conn(self, conn):
        try:
            conn.execute("DELETE FROM books_fts")
            rows = conn.execute(
                "SELECT id, title, normalized_title, author, publisher, subject, category, description FROM books"
            ).fetchall()
            for r in rows:
                conn.execute(
                    "INSERT INTO books_fts(book_id, title, normalized_title, author, publisher, subject, category, description) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        r["id"], r["title"] or "", r["normalized_title"] or "",
                        normalize_text(r["author"] or ""), normalize_text(r["publisher"] or ""),
                        r["subject"] or "", r["category"] or "", r["description"] or "",
                    ),
                )
        except sqlite3.OperationalError:
            _LOG.debug("Bỏ qua lỗi (%s:511)", __name__, exc_info=True)

    def rebuild_books_fts(self) -> int:
        with self.transaction() as conn:
            self._rebuild_books_fts_conn(conn)
            try:
                return int(conn.execute("SELECT COUNT(*) FROM books_fts").fetchone()[0])
            except sqlite3.OperationalError:
                return 0

    def health_check(self) -> dict:
        t0 = time.perf_counter()
        with self.transaction() as conn:
            ver = conn.execute("SELECT sqlite_version()").fetchone()[0]
            jmode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
            counts = {}
            for tbl in ("books", "scans", "inventory", "loans", "learned_patterns", "system_events"):
                safe_tbl = _validate_sql_ident(tbl)
                counts[tbl] = conn.execute(f"SELECT COUNT(*) FROM {safe_tbl}").fetchone()[0]
            inv_sum = conn.execute("SELECT COALESCE(SUM(quantity), 0) FROM inventory").fetchone()[0]
            active_loans = conn.execute(
                "SELECT COUNT(*) FROM loans WHERE status IN ('BORROWED', 'OVERDUE')"
            ).fetchone()[0]
        ping_ms = round((time.perf_counter() - t0) * 1000, 2)
        size_bytes = os.path.getsize(self.db_path) if os.path.exists(self.db_path) else 0
        return {
            "status": "ok",
            "db_connected": True,
            "engine": "SQLite",
            "sqlite_version": ver,
            "journal_mode": str(jmode).upper(),
            "foreign_keys": bool(fk),
            "schema_version": SCHEMA_VERSION,
            "db_path": os.path.basename(self.db_path),
            "db_size_bytes": size_bytes,
            "ping_ms": ping_ms,
            "uptime_sec": int(time.time() - self.started_at),
            "counts": counts,
            "inventory_total_copies": int(inv_sum),
            "active_loans": int(active_loans),
            "checked_at": now_str(),
        }

    def get_schema_info(self) -> dict:
        with self.transaction() as conn:
            tables = []
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            for r in rows:
                name = _validate_sql_ident(r["name"])
                cnt = conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                cols = [dict(c) for c in conn.execute(f"PRAGMA table_info({name})").fetchall()]
                idxs = [dict(ix) for ix in conn.execute(f"PRAGMA index_list({name})").fetchall()]
                tables.append({
                    "name": name,
                    "row_count": cnt,
                    "columns": [
                        {"name": c["name"], "type": c["type"], "pk": bool(c["pk"]), "notnull": bool(c["notnull"])}
                        for c in cols
                    ],
                    "index_count": len(idxs),
                })
            migs = [dict(m) for m in conn.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall()]
        return {
            "health": self.health_check(),
            "tables": tables,
            "migrations": migs,
            "backups": self.list_backups(),
        }

    def prune_old_events(self, keep_last: int = 1000, keep_stats: int = 50000) -> int:
        """Giữ lại tối đa `keep_last` nhật ký hệ thống mới nhất để giữ DB luôn gọn nhẹ.

        Nhật ký telemetry trạm (STATION_STATS) được tách riêng khỏi mốc cắt (cutoff) của nhật
        ký thường và chỉ áp dụng ngưỡng an toàn rất rộng `keep_stats` để vừa bảo toàn lịch sử
        telemetry, vừa ngăn DB phình vô hạn khi chạy 24/7.
        """
        keep = max(50, int(keep_last))
        stats_keep = max(1000, int(keep_stats))
        removed = 0
        with self.transaction() as conn:
            cutoff = conn.execute(
                "SELECT id FROM system_events WHERE category <> ? ORDER BY id DESC LIMIT 1 OFFSET ?",
                (STATION_STATS_CATEGORY, keep - 1),
            ).fetchone()
            if cutoff:
                cur = conn.execute(
                    "DELETE FROM system_events WHERE category <> ? AND id < ?",
                    (STATION_STATS_CATEGORY, int(cutoff["id"])),
                )
                removed += int(cur.rowcount or 0)
            stats_cutoff = conn.execute(
                "SELECT id FROM system_events WHERE category = ? ORDER BY id DESC LIMIT 1 OFFSET ?",
                (STATION_STATS_CATEGORY, stats_keep - 1),
            ).fetchone()
            if stats_cutoff:
                cur_s = conn.execute(
                    "DELETE FROM system_events WHERE category = ? AND id < ?",
                    (STATION_STATS_CATEGORY, int(stats_cutoff["id"])),
                )
                removed += int(cur_s.rowcount or 0)
        return removed

    def log_event(self, level: str, category: str, code: str, message: str, details: dict = None):
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO system_events(created_at, level, category, code, message, details_json) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    now_str(),
                    str(level or "INFO").upper(),
                    str(category or "DB").upper(),
                    str(code or ""),
                    str(message or "")[:400],
                    json.dumps(details or {}, ensure_ascii=False),
                ),
            )
        writes = getattr(self, "_event_writes", 0) + 1
        self._event_writes = writes
        if writes % 50 == 0:
            self.prune_old_events(keep_last=1000)

    def list_events(self, category: str = "", limit: int = 120) -> list:
        try:
            lim_i = int(limit or 120)
            if lim_i <= 0:
                lim_i = 120
            lim = max(1, min(1000, lim_i))
        except (TypeError, ValueError):
            lim = 120
        with self.transaction() as conn:
            if category:
                rows = conn.execute(
                    "SELECT * FROM system_events WHERE category = ? ORDER BY id DESC LIMIT ?",
                    (category.upper(), lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM system_events WHERE category <> ? ORDER BY id DESC LIMIT ?",
                    (STATION_STATS_CATEGORY, lim),
                ).fetchall()
            return [dict(r) for r in rows]

    def backup_database(self, backups_dir: str = None) -> dict:
        target_dir = backups_dir or os.path.join(self.base_dir, "backups")
        os.makedirs(target_dir, exist_ok=True)
        fname = f"booksort_library_{time.strftime('%Y%m%d_%H%M%S')}.db"
        dest_path = os.path.join(target_dir, fname)
        with self._lock:
            src = self._new_connection()
            dst = None
            try:
                dst = sqlite3.connect(dest_path)
                src.backup(dst)
            finally:
                if dst is not None:
                    dst.close()
                src.close()
        size = os.path.getsize(dest_path)
        self.log_event("INFO", "DB", "DB_BACKUP_OK", f"Đã sao lưu nóng cơ sở dữ liệu: {fname}", {"size_bytes": size})
        return {"filename": fname, "path": dest_path, "size_bytes": size, "created_at": now_str()}

    def list_backups(self, backups_dir: str = None) -> list:
        target_dir = backups_dir or os.path.join(self.base_dir, "backups")
        if not os.path.isdir(target_dir):
            return []
        items = []
        for fn in sorted(os.listdir(target_dir), reverse=True):
            if fn.endswith(".db"):
                fp = os.path.join(target_dir, fn)
                st = os.stat(fp)
                items.append({
                    "filename": fn,
                    "size_bytes": st.st_size,
                    "created_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                })
        return items[:20]



_SHARED_DB = None
_SHARED_LOCK = threading.Lock()


def get_db(db_path: str = DEFAULT_DB_PATH, base_dir: str = BASE_DIR) -> LibraryDB:
    global _SHARED_DB
    if db_path != DEFAULT_DB_PATH or base_dir != BASE_DIR:
        return LibraryDB(db_path=db_path, base_dir=base_dir)
    with _SHARED_LOCK:
        if _SHARED_DB is None:
            _SHARED_DB = LibraryDB(db_path=db_path, base_dir=base_dir)
            _SHARED_DB.sync_legacy_files()
        return _SHARED_DB


def close_shared_db():
    """Checkpoint WAL và đóng kết nối DB dùng chung khi thoát ứng dụng."""
    global _SHARED_DB
    with _SHARED_LOCK:
        db = _SHARED_DB
        _SHARED_DB = None
    if db is not None:
        try:
            conn = db._connect()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        except (sqlite3.Error, OSError):
            _LOG.debug("Bỏ qua lỗi (%s:2237)", __name__, exc_info=True)
        db.close()
