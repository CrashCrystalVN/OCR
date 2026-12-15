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

import book_condition_compare as bcc
from booksort.core.shelf_locator import resolve_shelf_location
from booksort.core.telemetry import build_scan_telemetry, summarize_telemetry
import logging

_LOG = logging.getLogger(__name__)

BASE_DIR = os.environ.get("BOOKSORT_DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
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

CREATE TABLE IF NOT EXISTS sync_state (
    file_key  TEXT PRIMARY KEY,
    mtime     REAL DEFAULT 0.0,
    size      INTEGER DEFAULT 0,
    synced_at TEXT NOT NULL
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
    def transaction(self):
        with self._lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def _init_schema(self):
        with self.transaction() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.execute("CREATE TABLE IF NOT EXISTS scan_tombstones (scan_uid TEXT PRIMARY KEY, deleted_at TEXT NOT NULL)")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS book_save_ops ("
                "op_key TEXT PRIMARY KEY, book_id INTEGER NOT NULL, created_at TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS dkcb_registry ("
                "dkcb TEXT PRIMARY KEY, book_id INTEGER, created_at TEXT NOT NULL)"
            )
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

    def prune_old_events(self, keep_last: int = 1000) -> int:
        """Giữ lại tối đa `keep_last` nhật ký hệ thống mới nhất để giữ DB luôn gọn nhẹ."""
        keep = max(50, int(keep_last))
        with self.transaction() as conn:
            cutoff = conn.execute(
                "SELECT id FROM system_events ORDER BY id DESC LIMIT 1 OFFSET ?",
                (keep - 1,),
            ).fetchone()
            if not cutoff:
                return 0
            cur = conn.execute("DELETE FROM system_events WHERE id < ?", (int(cutoff["id"]),))
            return int(cur.rowcount or 0)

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
        return dict(row) if row else {}

    def get_rfid_tag(self, uid: str):
        norm_uid = re.sub(r"[^0-9A-Za-z]", "", str(uid or "")).upper()
        if not norm_uid:
            return None
        today = time.strftime("%Y-%m-%d")
        with self.transaction() as conn:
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

    def list_rfid_tags(self, q: str = "", tag_type: str = "", limit: int = 200) -> list:
        q_s = str(q or "").strip()
        t_s = str(tag_type or "").strip().lower()
        sql = "SELECT * FROM rfid_tags WHERE 1=1"
        params = []
        if t_s in ("book", "borrower"):
            sql += " AND tag_type = ?"
            params.append(t_s)
        if q_s:
            like = f"%{q_s}%"
            sql += " AND (uid LIKE ? OR book_title LIKE ? OR dkcb_code LIKE ? OR shelf_location LIKE ? OR borrower_name LIKE ? OR borrower_class LIKE ? OR borrower_code LIKE ?)"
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
                    "SELECT * FROM system_events ORDER BY id DESC LIMIT ?",
                    (lim,),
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
            ql = f"%{q.strip()}%"
            where.append("(normalized_title LIKE ? OR title LIKE ? OR isbn LIKE ? OR publisher LIKE ? OR author LIKE ?)")
            params.extend([f"%{qn}%", ql, ql, ql, ql])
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

    def get_book(self, book_id: int) -> dict | None:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM books WHERE id = ?", (int(book_id),)).fetchone()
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

    def create_book(self, data: dict) -> dict:
        title = str(data.get("title") or "").strip()
        if not title:
            raise ValueError("Tên sách (title) không được để trống")
        isbn = str(data.get("isbn") or "").strip() or None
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
        if isinstance(raw_slims, dict):
            slims_json_str = json.dumps(raw_slims, ensure_ascii=False)
        elif isinstance(raw_slims, str) and raw_slims.strip():
            slims_json_str = raw_slims.strip()
        else:
            slims_json_str = "{}"
        ts = now_str()

        shelf_loc = str(data.get("shelf_location") or "").strip()
        if not shelf_loc:
            shelf_loc = resolve_shelf_location(
                title=title,
                subject=str(data.get("subject") or "").strip(),
                grade=str(data.get("grade") or "").strip(),
                category=str(data.get("category") or "").strip(),
            )["label"]

        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO books(
                    isbn, title, normalized_title, author, publisher, publish_year,
                    subject, grade, category, price_vnd, currency, default_bin,
                    ppdvn_verified, source, total_copies, available_copies,
                    condition_summary, cover_image, description, page_count,
                    language, target_audience, key_topics, notes, slims_json, shelf_location, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    isbn,
                    title,
                    normalize_text(title),
                    str(data.get("author") or "").strip(),
                    str(data.get("publisher") or "").strip(),
                    pub_year,
                    str(data.get("subject") or "Khác & Truyện").strip(),
                    str(data.get("grade") or "Khác").strip(),
                    str(data.get("category") or "").strip(),
                    price_vnd,
                    str(data.get("currency") or "VND").strip(),
                    _clean_bin(data.get("default_bin"), "PASS"),
                    1 if data.get("ppdvn_verified") else 0,
                    str(data.get("source") or "manual").strip(),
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
            self._sync_book_fts_conn(conn, new_id)
            row = conn.execute("SELECT * FROM books WHERE id = ?", (new_id,)).fetchone()
        self.log_event("INFO", "DB", "BOOK_CREATED", f"Thêm đầu sách: {title}", {"book_id": new_id, "isbn": isbn})
        self._sync_book_subject_inventory(row["subject"], row["grade"])
        return dict(row)

    def _sync_book_subject_inventory(self, subject: str, grade: str):
        """Đồng bộ tổng số bản trong bảng `books` sang bảng kiểm kê `inventory` (12 môn x 3 khối)."""
        subj = str(subject or "").strip()
        gr = str(grade or "").strip()
        if subj not in DEFAULT_SUBJECTS or gr not in DEFAULT_GRADES:
            return
        with self.transaction() as conn:
            book_sum = conn.execute(
                "SELECT COALESCE(SUM(total_copies), 0) FROM books WHERE subject = ? AND grade = ?",
                (subj, gr),
            ).fetchone()[0]
            cur = conn.execute(
                "SELECT quantity FROM inventory WHERE subject = ? AND grade = ?",
                (subj, gr),
            ).fetchone()
            inv_q = int(cur["quantity"]) if cur else 0
            if int(book_sum) > inv_q:
                conn.execute(
                    "UPDATE inventory SET quantity = ?, updated_at = ? WHERE subject = ? AND grade = ?",
                    (int(book_sum), now_str(), subj, gr),
                )
        self._mirror_inventory_json()

    def update_book(self, book_id: int, data: dict) -> dict | None:
        existing = self.get_book(book_id)
        if not existing:
            return None
        title = str(data.get("title", existing["title"]) or "").strip()
        if not title:
            raise ValueError("Tên sách (title) không được để trống")
        isbn_val = data.get("isbn", existing["isbn"])
        isbn = re.sub(r"[^0-9Xx]", "", str(isbn_val or "").strip()).upper() or None
        if isbn is None and existing.get("isbn"):
            isbn = str(existing["isbn"]).strip() or None
        total_copies = max(0, _safe_int(data.get("total_copies", existing["total_copies"]), existing["total_copies"]))
        avail_copies = max(0, min(total_copies, _safe_int(data.get("available_copies", existing["available_copies"]), existing["available_copies"])))
        price_vnd = _safe_int(data.get("price_vnd", existing["price_vnd"]), None)
        pub_year = _safe_int(data.get("publish_year", existing["publish_year"]), None)
        page_count = _safe_int(data.get("page_count", existing.get("page_count")), None)
        kt = data.get("key_topics", existing.get("key_topics", ""))
        if isinstance(kt, list):
            kt = " | ".join(str(x).strip() for x in kt if str(x).strip())

        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE books SET
                    isbn=?, title=?, normalized_title=?, author=?, publisher=?, publish_year=?,
                    subject=?, grade=?, category=?, price_vnd=?, currency=?, default_bin=?,
                    ppdvn_verified=?, total_copies=?, available_copies=?, condition_summary=?,
                    description=?, page_count=?, language=?, target_audience=?, key_topics=?,
                    notes=?, shelf_location=?, slims_json=?, updated_at=?
                WHERE id=?
                """,
                (
                    isbn,
                    title,
                    normalize_text(title),
                    str(data.get("author", existing["author"]) or "").strip(),
                    str(data.get("publisher", existing["publisher"]) or "").strip(),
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
                    (json.dumps(data.get("slims_json"), ensure_ascii=False)
                     if isinstance(data.get("slims_json"), (dict, list))
                     else str(data.get("slims_json", existing.get("slims_json", "{}")) or "{}")),
                    now_str(),
                    int(book_id),
                ),
            )
            self._sync_book_fts_conn(conn, int(book_id))
            row = conn.execute("SELECT * FROM books WHERE id = ?", (int(book_id),)).fetchone()
        self.log_event("INFO", "DB", "BOOK_UPDATED", f"Cập nhật đầu sách #{book_id}: {title}")
        self._sync_book_subject_inventory(row["subject"], row["grade"])
        return dict(row)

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
            conn.execute("DELETE FROM books WHERE id = ?", (int(book_id),))
        self.log_event("WARNING", "DB", "BOOK_DELETED", f"Xóa đầu sách #{book_id}: {existing['title']}")
        return True

    # ============================ SCANS CRUD ============================
    def record_scan(self, scan: dict) -> dict:
        ts = str(scan.get("scanned_at") or scan.get("time") or now_str())
        uid = str(scan.get("scan_uid") or scan.get("scan_id") or f"scan_{time.time_ns()}_{os.getpid()}_{uuid.uuid4().hex[:6]}")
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
                import app_gui_ocr as _bc
                det_s, det_g = _bc.detect_subject_and_grade(ocr_text)
                if (not meta_obj.get("subject") or meta_obj.get("subject") == "Khác & Truyện") and det_s and det_s != "Khác & Truyện":
                    meta_obj["subject"] = det_s
                if (not meta_obj.get("grade") or meta_obj.get("grade") == "Khác") and det_g and det_g != "Khác":
                    meta_obj["grade"] = det_g
            except Exception:
                pass
        meta_json_str = json.dumps(meta_obj, ensure_ascii=False) if meta_obj else "{}"

        with self.transaction() as conn:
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
        return dict(row) if row else {}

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
            ql = f"%{q.strip()}%"
            where.append("(ocr_text LIKE ? OR via LIKE ? OR ai_note LIKE ?)")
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
        exp = _clean_bin(expected_bin)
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
            row = conn.execute("SELECT scan_uid FROM scans WHERE id = ?", (int(scan_id),)).fetchone()
            if not row:
                return False
            uid = str(row["scan_uid"] or "").strip()
            cur = conn.execute("DELETE FROM scans WHERE id = ?", (int(scan_id),))
            if cur.rowcount > 0 and uid:
                conn.execute(
                    "INSERT OR REPLACE INTO scan_tombstones(scan_uid, deleted_at) VALUES (?, ?)",
                    (uid, now_str()),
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

    def get_book_by_save_op(self, op_key: str) -> dict | None:
        key = str(op_key or "").strip()
        if not key:
            return None
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT b.* FROM book_save_ops o JOIN books b ON b.id = o.book_id WHERE o.op_key = ?",
                (key,),
            ).fetchone()
        return dict(row) if row else None

    def link_book_save_op(self, op_key: str, book_id: int) -> None:
        key = str(op_key or "").strip()
        if not key:
            return
        with self.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO book_save_ops(op_key, book_id, created_at) VALUES (?, ?, ?)",
                (key, int(book_id), now_str()),
            )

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
                    import app_gui_ocr as _bc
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

    def save_scan_as_book(self, scan_id: int, overrides: dict = None, duplicate_action: str = "auto") -> dict | None:
        """
        Lưu 1 lượt quét vào Danh mục Đầu sách (bảng books) với cơ chế chống trùng lặp 3 tầng:
          - Nếu lượt quét `scan_id` đã từng liên kết `book_id` -> chỉ cập nhật thông tin, KHÔNG cộng đúp số lượng.
          - Nếu cùng ISBN -> cùng 1 ấn bản -> cộng +1 bản (trừ khi duplicate_action='skip_copy').
          - Nếu cùng tên sách NHƯNG KHÁC tác giả HOẶC KHÁC NXB HOẶC KHÁC bìa (pHash distance > 18)
            -> tạo ĐẦU SÁCH / ẤN BẢN MỚI riêng biệt (không gộp nhầm 2 cuốn khác bìa/tác giả!).
          - Nếu cùng tên + cùng tác giả/NXB + bìa giống nhau -> cộng +1 bản vào đầu sách hiện có.
        """
        detail = self.get_scan_detail(scan_id)
        if not detail:
            return None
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
        isbn = re.sub(r"[^0-9Xx]", "", isbn_raw).upper() or None
        img_abs = self._resolve_scan_image_abs(detail.get("image_path") or "")
        cover_phash = detail.get("cover_phash") or (bcc.compute_cover_phash(img_abs) if img_abs else "")

        nt = normalize_text(title)
        na = normalize_text(author_str)
        npub = normalize_text(publisher_str)
        edition_key = isbn or f"{nt}|{na}|{npub}"

        highlights = meta.get("cover_highlights") or []
        hl_str = " | ".join(highlights) if isinstance(highlights, list) else str(highlights)

        payload = {
            "title": title,
            "isbn": isbn,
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
        }

        # Trường hợp 1: Chính lượt quét này đã được lưu trước đó -> chỉ cập nhật thông tin, không cộng đúp!
        if detail.get("book_id") and duplicate_action != "new_edition":
            existing_self = self.get_book(detail["book_id"])
            if existing_self:
                payload["total_copies"] = existing_self["total_copies"]
                payload["available_copies"] = existing_self["available_copies"]
                book = self.update_book(existing_self["id"], payload)
                with self.transaction() as conn:
                    conn.execute(
                        "UPDATE books SET edition_key=?, cover_phash=?, subtitle=?, cover_highlights=? WHERE id=?",
                        (edition_key, cover_phash, str(meta.get("subtitle") or meta.get("edition_series") or ""), hl_str, book["id"]),
                    )
                return self.get_book(book["id"])

        # Trường hợp 2: Kiểm tra trùng ấn bản hay khác ấn bản (cùng tên nhưng khác tác giả/NXB/bìa)
        matched_book = None
        if duplicate_action != "new_edition":
            with self.transaction() as conn:
                if isbn:
                    row = conn.execute("SELECT * FROM books WHERE isbn = ? LIMIT 1", (isbn,)).fetchone()
                    if row:
                        matched_book = dict(row)
                if matched_book is None:
                    cands = [dict(r) for r in conn.execute("SELECT * FROM books WHERE normalized_title = ?", (nt,)).fetchall()]
                    for c in cands:
                        ca = normalize_text(c.get("author", ""))
                        cp = normalize_text(c.get("publisher", ""))
                        # Nếu cả 2 đều có tác giả và KHÁC nhau -> 2 cuốn sách khác tác giả -> KHÔNG gộp!
                        if na and ca and na != ca and (na not in ca and ca not in na):
                            continue
                        # Nếu cả 2 đều có NXB và KHÁC nhau -> 2 ấn bản khác NXB -> KHÔNG gộp!
                        if npub and cp and npub != cp and (npub not in cp and cp not in npub):
                            continue
                        # Không gộp hai ấn bản có ISBN hợp lệ khác nhau
                        c_isbn = re.sub(r"[^0-9Xx]", "", str(c.get("isbn") or "").strip()).upper()
                        if isbn and c_isbn and c_isbn != isbn:
                            continue
                        # Nếu cả 2 đều có pHash ảnh bìa và khoảng cách Hamming > 18 -> KHÁC bìa -> KHÔNG gộp!
                        c_phash = c.get("cover_phash") or ""
                        if cover_phash and c_phash and bcc.phash_distance(cover_phash, c_phash) > 18:
                            continue
                        matched_book = c
                        break

        if matched_book is not None:
            if duplicate_action == "skip_copy":
                payload["total_copies"] = int(matched_book["total_copies"])
                payload["available_copies"] = int(matched_book["available_copies"])
            else:
                payload["total_copies"] = int(matched_book["total_copies"]) + 1
                payload["available_copies"] = int(matched_book["available_copies"]) + 1
            book = self.update_book(matched_book["id"], payload)
        else:
            book = self.create_book(payload)

        with self.transaction() as conn:
            conn.execute(
                "UPDATE books SET edition_key=?, cover_phash=?, subtitle=?, cover_highlights=? WHERE id=?",
                (edition_key, cover_phash, str(meta.get("subtitle") or meta.get("edition_series") or ""), hl_str, book["id"]),
            )
            conn.execute(
                "UPDATE scans SET book_id = ?, cover_phash = ? WHERE id = ?",
                (book["id"], cover_phash, int(scan_id)),
            )
        return self.get_book(book["id"])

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
            before_cnt = self.health_check()["counts"]["books"]
            try:
                self.save_scan_as_book(r["id"])
                after_cnt = self.health_check()["counts"]["books"]
                if after_cnt > before_cnt:
                    imported += 1
                else:
                    merged += 1
            except Exception:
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
        try:
            inv_path = os.path.join(self.base_dir, "inventory.json")
            mat = self.get_inventory_matrix()
            out = {r["subject"]: {"10": r["g10"], "11": r["g11"], "12": r["g12"], "Khác": r["other"]} for r in mat}
            tmp = inv_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=2)
            os.replace(tmp, inv_path)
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

    def list_loans(self, status: str = "", q: str = "", borrower_rfid_uid: str = "") -> list:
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
            ql = f"%{q.strip()}%"
            where.append("(l.borrower_name LIKE ? OR l.borrower_class LIKE ? OR l.borrower_code LIKE ? OR l.borrower_rfid_uid LIKE ? OR b.title LIKE ?)")
            params.extend([ql, ql, ql, ql, ql])
        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        today = time.strftime("%Y-%m-%d")
        with self.transaction() as conn:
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
                LIMIT 200
                """,
                params,
            ).fetchall()
        return [self._annotate_loan_due(dict(r)) for r in rows]

    def get_loans_dashboard(self) -> dict:
        today = time.strftime("%Y-%m-%d")
        with self.transaction() as conn:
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

        # Nếu chọn sách mới quét trên băng tải -> tự động lưu thành đầu sách trong kho trước khi cho mượn
        if not book_id and scan_id:
            promoted = self.save_scan_as_book(scan_id)
            if not promoted:
                raise LookupError("Không tìm thấy lượt quét sách để cho mượn")
            book_id = promoted["id"]

        due_days = max(1, min(180, _safe_int(data.get("due_days"), 14)))
        borrowed_at = now_str()
        due_at = str(data.get("due_at") or "").strip() or time.strftime(
            "%Y-%m-%d", time.localtime(time.time() + due_days * 86400)
        )
        cond_before = str(data.get("condition_before") or "Tốt").strip()
        borrower_rfid_uid = re.sub(r"[^0-9A-Za-z]", "", str(data.get("borrower_rfid_uid") or "")).upper()
        borrower_code = str(data.get("borrower_code") or "").strip() or borrower_rfid_uid

        with self.transaction() as conn:
            b = conn.execute("SELECT id, title, available_copies, cover_image FROM books WHERE id = ?", (book_id,)).fetchone()
            if not b:
                raise LookupError("Không tìm thấy đầu sách")
            if int(b["available_copies"]) <= 0:
                raise ValueError(f"Đầu sách '{b['title']}' hiện đã hết bản có sẵn trong kho")
            borrow_img = str(data.get("borrow_image") or b["cover_image"] or "").strip()
            conn.execute(
                "UPDATE books SET available_copies = available_copies - 1, updated_at = ? WHERE id = ?",
                (borrowed_at, book_id),
            )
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
                exists_tag = conn.execute("SELECT 1 FROM rfid_tags WHERE uid = ?", (borrower_rfid_uid,)).fetchone()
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
        with self.transaction() as conn:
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
        with self.transaction() as conn:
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
            if total_c > 1 and cond_clean != "Tốt":
                summary_cond = f"Có bản {cond_clean} (Còn {new_avail}/{total_c} bản)"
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
        return dict(row)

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
            tmp = learn_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"known": known}, f, ensure_ascii=False, indent=2)
            os.replace(tmp, learn_path)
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

    def sync_legacy_files(self, force: bool = False) -> dict:
        """Đồng bộ an toàn từ scan_log.csv, inventory.json, learned_books.json, book_metadata_cache.json, debug_errors.log."""
        imported = {"scans": 0, "books": 0, "inventory": 0, "learned": 0, "events": 0}
        ts = now_str()

        # 1. scan_log.csv -> scans
        csv_path = os.path.join(self.base_dir, "scan_log.csv")
        if os.path.isfile(csv_path):
            try:
                with self.transaction() as conn:
                    changed, mtime, size = self._file_changed_since_sync(conn, "scan_log.csv", csv_path, force=force)
                if changed:
                    with open(csv_path, "r", encoding="utf-8-sig", errors="replace") as f:
                        rows = list(csv.DictReader(f))
                    with self.transaction() as conn:
                        tombstones = {
                            str(tr["scan_uid"] or "").strip()
                            for tr in conn.execute("SELECT scan_uid FROM scan_tombstones").fetchall()
                        }
                        for idx, r in enumerate(rows, 1):
                            uid = (r.get("scan_uid") or r.get("scan_id") or f"csv_{idx}_{r.get('time', '')}").strip()
                            if uid in tombstones:
                                continue
                            conf = _safe_float(r.get("ocr_conf"), 0.0)
                            if conf > 1.0:
                                conf /= 100.0
                            via_v = (r.get("via") or "").strip()
                            lat_v = max(0, _safe_int(r.get("t_cmd_ms") or r.get("t_ocr_ms"), 0))
                            tel = build_scan_telemetry({"via": via_v, "latency_ms": lat_v})
                            cur = conn.execute(
                                """
                                INSERT OR IGNORE INTO scans(
                                    scan_uid, scanned_at, ocr_text, bin, via, ai_note,
                                    ocr_conf, latency_ms, image_path, tier_hit, t0_ms, t1_ms, t2_ms
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    uid,
                                    (r.get("time") or ts).strip(),
                                    (r.get("ocr_text") or "").strip(),
                                    _clean_scan_bin(r.get("bin"), "PASS"),
                                    via_v,
                                    (r.get("ai_note") or "").strip(),
                                    round(conf, 4),
                                    lat_v,
                                    (r.get("image") or "").replace("\\", "/").strip(),
                                    tel["tier_hit"],
                                    tel["t0_ms"],
                                    tel["t1_ms"],
                                    tel["t2_ms"],
                                ),
                            )
                            imported["scans"] += cur.rowcount
                        self._mark_file_synced(conn, "scan_log.csv", mtime, size, ts)
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:2043)", __name__, exc_info=True)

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
        for r in self.list_loans():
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
            with db.transaction() as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:2237)", __name__, exc_info=True)
        db.close()
