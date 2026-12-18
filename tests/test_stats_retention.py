#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Kiểm thử việc GIỮ LẠI nhật ký telemetry trạm (STATION_STATS) khi DB prune `system_events`.

Phạm vi: chỉ hành vi retention + liệt kê nhật ký + chỉ mục của `library_db.LibraryDB`.
Không kiểm thử report/station_stats.
"""

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from library_db import LibraryDB, STATION_STATS_CATEGORY  # noqa: E402


def _ts(offset=0):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - offset))


def _make_db(tmp_path):
    return LibraryDB(db_path=str(tmp_path / "booksort_library.db"), base_dir=str(tmp_path))


def _insert_events(db, category, count, prefix="evt"):
    with db.transaction() as conn:
        for i in range(count):
            conn.execute(
                "INSERT INTO system_events(created_at, level, category, code, message, details_json) "
                "VALUES (?, ?, ?, ?, ?, '{}')",
                (_ts(100000 - i), "INFO", category, "", f"{prefix}-{i}"),
            )


def _count(db, category=None):
    with db.transaction() as conn:
        if category is None:
            return int(conn.execute("SELECT COUNT(*) FROM system_events").fetchone()[0])
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM system_events WHERE category = ?", (category,)
            ).fetchone()[0]
        )


def test_index_on_category_created_at_created_idempotently(tmp_path):
    db = _make_db(tmp_path)
    try:
        with db.transaction() as conn:
            idx = {
                r["name"]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='system_events'"
                ).fetchall()
            }
            assert "idx_events_cat_time" in idx
            cols = [
                r["name"]
                for r in conn.execute("PRAGMA index_info(idx_events_cat_time)").fetchall()
            ]
            assert cols[:2] == ["category", "created_at"]
    finally:
        db.close()

    # Mở lại trên DB đã tồn tại: tạo chỉ mục phải idempotent (không lỗi, vẫn tồn tại).
    db2 = _make_db(tmp_path)
    try:
        with db2.transaction() as conn:
            idx2 = {
                r["name"]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='system_events'"
                ).fetchall()
            }
            assert "idx_events_cat_time" in idx2
    finally:
        db2.close()


def test_prune_preserves_station_stats_beyond_1000(tmp_path):
    db = _make_db(tmp_path)
    try:
        # >1000 nhật ký thường xen kẽ 100 telemetry trạm.
        _insert_events(db, "DB", 1200, prefix="log")
        _insert_events(db, STATION_STATS_CATEGORY, 100, prefix="telemetry")
        assert _count(db) == 1300

        removed = db.prune_old_events(keep_last=1000)
        assert removed > 0

        # Nhật ký thường bị giới hạn đúng theo retention, KHÔNG tính telemetry vào mốc cắt.
        assert _count(db, "DB") == 1000
        # Toàn bộ telemetry trạm vẫn còn nguyên.
        assert _count(db, STATION_STATS_CATEGORY) == 100
    finally:
        db.close()


def test_prune_cutoff_excludes_station_stats_from_deletion(tmp_path):
    db = _make_db(tmp_path)
    try:
        # Telemetry cũ (id rất nhỏ) nằm TRƯỚC mốc cắt của nhật ký thường.
        _insert_events(db, STATION_STATS_CATEGORY, 25, prefix="old-telemetry")
        _insert_events(db, "SYSTEM", 1100, prefix="sys")

        db.prune_old_events(keep_last=1000)

        with db.transaction() as conn:
            old_telemetry = int(
                conn.execute(
                    "SELECT COUNT(*) FROM system_events WHERE category = ? AND message LIKE 'old-telemetry-%'",
                    (STATION_STATS_CATEGORY,),
                ).fetchone()[0]
            )
        # Mặc dù nằm trước cutoff, telemetry cũ không nằm trong câu lệnh xóa.
        assert old_telemetry == 25
        assert _count(db, "SYSTEM") == 1000
    finally:
        db.close()


def test_prune_returns_zero_when_only_station_stats(tmp_path):
    db = _make_db(tmp_path)
    try:
        _insert_events(db, STATION_STATS_CATEGORY, 1500, prefix="telemetry")
        assert db.prune_old_events(keep_last=1000) == 0
        assert _count(db, STATION_STATS_CATEGORY) == 1500
    finally:
        db.close()


def test_list_events_excludes_station_stats_by_default(tmp_path):
    db = _make_db(tmp_path)
    try:
        _insert_events(db, "DB", 5, prefix="normal")
        _insert_events(db, STATION_STATS_CATEGORY, 5, prefix="telemetry")

        default_rows = db.list_events()
        assert default_rows, "phải trả về nhật ký thường"
        assert all(r["category"] != STATION_STATS_CATEGORY for r in default_rows)

        explicit = db.list_events(category=STATION_STATS_CATEGORY)
        assert len(explicit) == 5
        assert all(r["category"] == STATION_STATS_CATEGORY for r in explicit)

        explicit_normal = db.list_events(category="DB")
        assert len(explicit_normal) == 5
    finally:
        db.close()


def test_log_event_auto_prune_preserves_station_stats(tmp_path):
    db = _make_db(tmp_path)
    try:
        # log_event tự prune mỗi 50 lần ghi với keep_last=1000.
        for i in range(60):
            db.log_event("INFO", STATION_STATS_CATEGORY, "STAT", f"telemetry-{i}")
        for i in range(2100):
            db.log_event("INFO", "DB", "EVT", f"normal-{i}")

        assert _count(db, STATION_STATS_CATEGORY) == 60
        # Retention thường vẫn hoạt động: nhật ký thường bị chặn quanh mốc keep_last + 1 lô tự prune.
        assert _count(db, "DB") <= 1000 + 50
    finally:
        db.close()
