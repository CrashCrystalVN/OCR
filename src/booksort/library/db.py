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

from booksort.core.paths import project_root as _project_root
BASE_DIR = os.environ.get("BOOKSORT_DATA_DIR") or _project_root()
DEFAULT_DB_PATH = os.path.join(BASE_DIR, "booksort_library.db")
BACKUPS_DIR = os.path.join(BASE_DIR, "backups")

DEFAULT_SUBJECTS = (
    "Toán", "Ngữ Văn", "Tiếng Anh", "Vật Lí", "Hóa Học", "Sinh Học",
    "Lịch Sử", "Địa Lí", "GDKT & PL", "Tin Học", "Công Nghệ",
    "HĐTN & HN", "GDQP & AN", "Khác & Truyện",
)
DEFAULT_GRADES = ("10", "11", "12")
VALID_BINS = ("1R", "2R", "PASS")
VALID_SCAN_BINS = ("1R", "2R", "PASS", "REJECT", "STOP", "EMPTY")
VALID_CONDITIONS = ("Tốt", "Cấn góc nhẹ", "Tróc bìa", "Rách / Hư hại")

SCHEMA_VERSION = 6

# Nhật ký telemetry trạm (STATION_STATS) sinh ra rất thường xuyên; phải được GIỮ LẠI khi
# DB prune `system_events` để không bị đẩy khỏi cửa sổ retention bởi lưu lượng lớn.
STATION_STATS_CATEGORY = "STATION_STATS"

_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _validate_sql_ident(name: str) -> str:
    """Kiểm tra tên bảng/cột SQLite hợp lệ để phòng ngừa ghép chuỗi ngoài danh sách an toàn."""
    s = str(name or "").strip()
    if not _SQL_IDENT_RE.fullmatch(s):
        raise ValueError(f"Định danh SQL không hợp lệ: {name!r}")
    return s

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


def now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def normalize_text(text: str) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFD", str(text).lower().replace("đ", "d"))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _compact_pattern_key(text: str) -> str:
    """Chuẩn hóa khóa bộ nhớ tự học không khoảng trắng (đồng bộ 1:1 với LearnStore.text_compact)."""
    return re.sub(r"[^a-z0-9]", "", normalize_text(text))


def fuzzy_match_score(query: str, target_text: str) -> float:
    """
    Chấm điểm khớp mờ (typo-tolerant, không phân biệt dấu) trong khoảng 0.0 -> 1.0:
      - Khớp chính xác chuỗi con -> >= 0.92
      - Sai chính tả 1-2 ký tự từng từ (VD: 'nug van', 'master marganta', 'toan 1o') -> 0.58 -> 0.90
    """
    qn = normalize_text(query)
    tn = normalize_text(target_text)
    if not qn or not tn:
        return 0.0
    if qn == tn:
        return 1.0
    if qn in tn:
        return 0.95
    q_tokens = [t for t in qn.split() if len(t) >= 2]
    t_tokens = [t for t in tn.split() if len(t) >= 2]
    if not q_tokens or not t_tokens:
        return difflib.SequenceMatcher(None, qn, tn).ratio()

    token_scores = []
    for qt in q_tokens:
        best = 0.0
        for tt in t_tokens:
            if qt == tt:
                best = 1.0
                break
            if qt in tt or tt in qt:
                best = max(best, 0.88)
            else:
                sim = difflib.SequenceMatcher(None, qt, tt).ratio()
                if sim > best:
                    best = sim
        token_scores.append(best)
    avg_tok = sum(token_scores) / len(token_scores)
    seq_sim = difflib.SequenceMatcher(None, qn, tn[: max(len(qn) + 30, 80)]).ratio()
    return round(max(avg_tok * 0.92, seq_sim), 4)


def _clean_bin(val: str, default: str = "PASS") -> str:
    b = str(val or default).strip().upper()
    if b == "1L":
        b = "1R"
    return b if b in VALID_BINS else default


def _clean_scan_bin(val: str, default: str = "PASS") -> str:
    b = str(val or default).strip().upper()
    if b == "1L":
        b = "1R"
    return b if b in VALID_SCAN_BINS else default


def _safe_int(val, default=None):
    if val is None or val == "":
        return default
    try:
        return int(float(str(val).replace(",", "").strip()))
    except Exception:
        return default


def _safe_float(val, default=0.0):
    try:
        return float(val)
    except Exception:
        return default


_parse_dkcb_code = parse_dkcb_code


def _expand_dkcb_range_str(first_code: str, range_str: str, max_items: int = 2000) -> list[str]:
    """Khôi phục các mã ĐKCB từ chuỗi Mã Đoạn cũ (vd '(00001-00003)' hoặc '(GK00001-GK00005)')."""
    return expand_dkcb_range(range_str, first_code=first_code, max_items=max_items)


def _extract_slims_dict(raw) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            obj = json.loads(raw)
            return dict(obj) if isinstance(obj, dict) else {}
        except Exception:
            return {}
    return {}


class LibraryDB:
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
            except Exception:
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
            except Exception:
                _LOG.debug("Bỏ qua lỗi đóng kết nối thread", exc_info=True)
            with self._lock:
                self._conns = [c for c in self._conns if c is not conn]

    def close(self):
        """Đóng toàn bộ kết nối SQLite đang giữ theo thread (dùng khi tắt app hoặc dọn dẹp test)."""
        with self._lock:
            for c in self._conns:
                try:
                    c.close()
                except Exception:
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
            if nested:
                conn.execute("SAVEPOINT library_nested")
            elif immediate:
                conn.execute("BEGIN IMMEDIATE")
            stack.append(frame)
            try:
                yield conn
                if nested:
                    conn.execute("RELEASE library_nested")
                else:
                    conn.commit()
            except BaseException:
                stack.pop()
                if nested and conn.in_transaction:
                    conn.execute("ROLLBACK TO library_nested")
                    conn.execute("RELEASE library_nested")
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

    # ============================ HEALTH & ADMIN ============================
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
            dst = sqlite3.connect(dest_path)
            try:
                src.backup(dst)
            finally:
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

    # ============================ BOOKS CRUD ============================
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
            except Exception:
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
            except Exception:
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
                except Exception:
                    pass
                raise
            finally:
                seq_conn.close()
        except Exception:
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
                    except Exception:
                        state_obj = {}
                    state_obj["next_dkcb_seq"] = next_seq
                    if prefix:
                        state_obj["dkcb_prefix"] = prefix
                        if isinstance(state_obj.get("header"), dict):
                            state_obj["header"]["dkcb_prefix"] = prefix
                    atomic_write_json(state_path, state_obj, indent=2, ensure_ascii=False)
        except Exception:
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
                except Exception:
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

    # ============================ SCANS CRUD ============================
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
            except Exception:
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
            except Exception:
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
            except Exception:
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
                except Exception:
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
                except Exception:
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
        except Exception:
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
            except Exception:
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
                except Exception:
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
            except Exception:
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
            except Exception as exc:
                _LOG.warning("Không thể nhập lượt quét #%s sang books: %s", r.get("id"), exc, exc_info=True)
                skipped += 1
        return {"created_titles": imported, "merged_copies": merged, "skipped": skipped}

    # ============================ INVENTORY ============================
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
        ts = now_str()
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
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:1659)", __name__, exc_info=True)

    def reset_inventory(self):
        """Đưa toàn bộ số lượng kiểm kê trong SQLite về 0 và đồng bộ lại inventory.json."""
        ts = now_str()
        with self.transaction() as conn:
            conn.execute("UPDATE inventory SET quantity = 0, updated_at = ?", (ts,))
        self.log_event("WARNING", "DB", "INVENTORY_RESET", "Đã xóa trắng bảng kiểm kê số lượng sách")
        self._mirror_inventory_json()

    # ============================ LOANS (MƯỢN - TRẢ) ============================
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
            except Exception:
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
            except Exception:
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

    # ============================ LEARNED PATTERNS ============================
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
                (pkey, str(text)[:180], _clean_bin(target_bin), str(source or "user"), mk, now_str()),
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
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:1968)", __name__, exc_info=True)

    # ============================ LEGACY SYNC (IDEMPOTENT) ============================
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
        ts = now_str()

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
                                rows.append(dict(zip(norm_header, row)))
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
            except Exception:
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
            except Exception:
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
            except Exception:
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
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:2141)", __name__, exc_info=True)

        if imported["events"] > 0:
            try:
                self.prune_old_events(keep_last=1000)
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:2147)", __name__, exc_info=True)

        return imported

    # ============================ CSV EXPORTS (UTF-8-BOM) ============================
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
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:2237)", __name__, exc_info=True)
        db.close()
