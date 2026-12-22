#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Synthetic unit tests for station_stats (no real database, no writes)."""

import json
import os
import sqlite3
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from booksort.data import station_stats as station_stats  # noqa: E402

EMPTY = station_stats.EMPTY_METRIC

SCHEMA = """
CREATE TABLE scans (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_uid      TEXT,
    scanned_at    TEXT NOT NULL,
    book_id       INTEGER,
    ocr_text      TEXT DEFAULT '',
    bin           TEXT,
    via           TEXT,
    ai_note       TEXT DEFAULT '',
    ocr_conf      REAL DEFAULT 0,
    latency_ms    INTEGER DEFAULT 0,
    mode_key      TEXT DEFAULT 'mode1',
    engine        TEXT DEFAULT 'hybrid',
    image_path    TEXT DEFAULT '',
    verified      INTEGER DEFAULT 0,
    expected_bin  TEXT,
    metadata_json TEXT DEFAULT '{}'
);
CREATE TABLE books (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    title   TEXT,
    subject TEXT DEFAULT '',
    grade   TEXT DEFAULT ''
);
CREATE TABLE system_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at   TEXT NOT NULL,
    level        TEXT DEFAULT 'INFO',
    category     TEXT DEFAULT 'STATION_STATS',
    code         TEXT DEFAULT '',
    message      TEXT DEFAULT '',
    details_json TEXT DEFAULT '{}'
);
"""


class FakeDB:
    """Minimal read-only stand-in exposing _connect() like LibraryDB."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def _connect(self):
        return self.conn


def add_book(db, title="", subject="", grade=""):
    cur = db.conn.execute(
        "INSERT INTO books(title, subject, grade) VALUES (?, ?, ?)", (title, subject, grade)
    )
    db.conn.commit()
    return cur.lastrowid


def add_scan(db, at, uid=None, bin="PASS", via="", ocr="", latency=0, verified=0,
             expected=None, book_id=None, meta=None, image="/img/a.jpg"):
    cur = db.conn.execute(
        "INSERT INTO scans(scan_uid, scanned_at, book_id, ocr_text, bin, via, latency_ms, "
        "image_path, verified, expected_bin, metadata_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (uid, at, book_id, ocr, bin, via, latency, image, verified, expected,
         json.dumps(meta or {}, ensure_ascii=False)),
    )
    db.conn.commit()
    return cur.lastrowid


def add_event(db, at, code, uid=None, category="STATION_STATS"):
    details = json.dumps({"scan_uid": uid} if uid is not None else {})
    db.conn.execute(
        "INSERT INTO system_events(created_at, category, code, details_json) VALUES (?,?,?,?)",
        (at, category, code, details),
    )
    db.conn.commit()


REQUIRED_KEYS = {
    "total", "classified", "pending", "errors", "unknown", "verified", "wrong",
    "error_pct", "wrong_pct", "recognized", "recognition_pct", "avg_ms", "p95_ms",
    "ocr_avg_ms", "ocr_p95_ms", "per_min",
    "running_s", "stopped_s", "bins", "subjects", "grades", "sources", "hardware",
    "timeline", "rows", "page", "pages",
}


def statuses_by_id(report):
    return {row["id"]: row["status"] for row in report["rows"]}


def test_empty_report():
    report = station_stats.report(FakeDB())
    assert REQUIRED_KEYS <= set(report)
    assert report["total"] == 0
    assert report["running_s"] == EMPTY and report["stopped_s"] == EMPTY
    assert (report["classified"], report["pending"], report["errors"], report["unknown"]) == (0, 0, 0, 0)
    assert report["bins"] == {}
    assert report["timeline"] == {}
    assert report["avg_ms"] == EMPTY
    assert report["p95_ms"] == EMPTY
    assert report["ocr_avg_ms"] == EMPTY
    assert report["ocr_p95_ms"] == EMPTY
    assert report["per_min"] == EMPTY
    assert report["error_pct"] == EMPTY
    assert report["wrong_pct"] == EMPTY
    assert report["recognition_pct"] == EMPTY
    assert report["rows"] == []
    assert report["page"] == 1 and report["pages"] == 1


def test_classification_counts():
    db = FakeDB()
    ok = add_scan(db, "2026-12-10 10:00:00", uid="a")
    bad = add_scan(db, "2026-12-10 10:01:00", uid="b")
    wait = add_scan(db, "2026-12-10 10:02:00", uid="c", meta={"station_queued": True})
    orphan = add_scan(db, "2026-12-10 10:03:00", uid=None)
    add_event(db, "2026-12-10 10:00:30", "ROUTE_OK", uid="a")
    add_event(db, "2026-12-10 10:01:30", "ROUTE_FAIL", uid="b")

    report = station_stats.report(db)
    assert report["total"] == 4
    assert report["classified"] == 1
    assert report["errors"] == 1
    assert report["pending"] == 1
    assert report["unknown"] == 1
    assert report["error_pct"] == 25.0
    status = statuses_by_id(report)
    assert status[ok] == "classified"
    assert status[bad] == "error"
    assert status[wait] == "pending"
    assert status[orphan] == "unknown"
    assert report["classified"] + report["pending"] + report["errors"] + report["unknown"] == report["total"]


def test_queued_flags_and_uid_without_outcome():
    db = FakeDB()
    queued_true = add_scan(db, "2026-12-10 10:00:00", uid="q1", meta={"station_queued": True})
    queued_false = add_scan(db, "2026-12-10 10:01:00", uid="q2", meta={"station_queued": False})
    uid_no_outcome = add_scan(db, "2026-12-10 10:02:00", uid="q3")
    no_uid = add_scan(db, "2026-12-10 10:03:00", uid=None)

    report = station_stats.report(db)
    assert report["pending"] == 1
    assert report["errors"] == 1
    assert report["unknown"] == 2
    status = statuses_by_id(report)
    assert status[queued_true] == "pending"
    assert status[queued_false] == "error"
    assert status[uid_no_outcome] == "unknown"
    assert status[no_uid] == "unknown"


def test_route_uid_lookup_and_category_scope():
    db = FakeDB()
    via_route_uid = add_scan(db, "2026-12-10 10:00:00", uid="scan-1",
                             meta={"station_route_uid": "route-9"})
    other_category = add_scan(db, "2026-12-10 10:01:00", uid="scan-2")
    add_event(db, "2026-12-10 10:00:30", "ROUTE_OK", uid="route-9")
    add_event(db, "2026-12-10 10:01:30", "ROUTE_OK", uid="scan-2", category="OTHER")

    report = station_stats.report(db)
    status = statuses_by_id(report)
    assert status[via_route_uid] == "classified"
    assert status[other_category] == "unknown"


def test_route_matched_outside_date_range():
    db = FakeDB()
    add_scan(db, "2026-12-10 10:00:00", uid="a")
    add_event(db, "2026-12-15 09:00:00", "ROUTE_OK", uid="a")
    report = station_stats.report(db, start="2026-12-10", end="2026-12-10")
    assert report["total"] == 1
    assert report["classified"] == 1


def test_bins_sources_and_derived_axes():
    db = FakeDB()
    book_id = add_book(db, title="Toán 10", subject="Toán", grade="10")
    add_scan(db, "2026-12-10 10:00:00", uid="a", bin="1R", via="OpenRouter", book_id=book_id)
    add_scan(db, "2026-12-10 10:01:00", uid="b", bin="2R", via="pHash",
             meta={"subject": "Ngữ Văn", "grade": "11"})
    add_scan(db, "2026-12-10 10:02:00", uid="c", bin="PASS", via="")

    report = station_stats.report(db)
    assert report["bins"] == {"1R": 1, "2R": 1, "PASS": 1}
    assert report["sources"] == {"cloud": 1, "local": 1, "unknown": 1}
    assert report["subjects"]["Toán"] == 1
    assert report["subjects"]["Ngữ Văn"] == 1
    assert report["subjects"][station_stats.SUBJECT_UNKNOWN] == 1
    assert report["grades"] == {"10": 1, "11": 1, station_stats.GRADE_UNKNOWN: 1}


def test_derived_axes_from_title_and_no_metadata_leak():
    db = FakeDB()
    add_scan(db, "2026-12-10 10:00:00", uid="a", bin="PASS",
             meta={"secret": "raw-meta-value"})
    book_id = add_book(db, title="Lịch Sử 12")
    add_scan(db, "2026-12-10 10:01:00", uid="b", bin="PASS", book_id=book_id)

    report = station_stats.report(db)
    assert report["subjects"]["Lịch Sử"] == 1
    assert report["grades"]["12"] == 1
    for row in report["rows"]:
        assert "metadata_json" not in row
        assert "secret" not in row
        assert "raw-meta-value" not in str(row)


def test_recognition_latency_and_wrong_only_verified():
    db = FakeDB()
    add_scan(db, "2026-12-10 10:00:00", uid="a", ocr="hello", latency=100, verified=1,
             expected="1R", bin="2R")
    add_scan(db, "2026-12-10 10:01:00", uid="b", ocr="", latency=300, verified=0)
    add_scan(db, "2026-12-10 10:02:00", uid="c", ocr="x", latency=0, verified=1, expected="", bin="PASS")

    report = station_stats.report(db)
    assert report["recognized"] == 2
    assert report["recognition_pct"] == 66.7
    assert report["verified"] == 2
    assert report["wrong"] == 1
    assert report["wrong_pct"] == 50.0
    assert report["avg_ms"] == 200.0
    assert report["p95_ms"] == 300


def test_wrong_pct_uses_verified_denominator_and_error_pct_stays_routes():
    db = FakeDB()
    add_scan(db, "2026-12-10 10:00:00", uid="a", verified=1, expected="1R", bin="2R")
    add_scan(db, "2026-12-10 10:01:00", uid="b", verified=1, expected="1R", bin="1R")
    add_scan(db, "2026-12-10 10:02:00", uid="c", verified=1, expected="", bin="PASS")
    add_scan(db, "2026-12-10 10:03:00", uid="d", verified=0, expected="1R", bin="2R")

    report = station_stats.report(db)
    assert report["verified"] == 3
    assert report["wrong"] == 1
    assert report["wrong_pct"] == 33.3
    assert report["errors"] == 0
    assert report["error_pct"] == 0.0


def test_ocr_latency_metrics_from_metadata():
    db = FakeDB()
    add_scan(db, "2026-12-10 10:00:00", uid="a", meta={"station_ocr_ms": 100})
    add_scan(db, "2026-12-10 10:01:00", uid="b", meta={"station_ocr_ms": 300})
    add_scan(db, "2026-12-10 10:02:00", uid="c", meta={"station_ocr_ms": 0})
    add_scan(db, "2026-12-10 10:03:00", uid="d", meta={})

    report = station_stats.report(db)
    assert report["ocr_avg_ms"] == 200.0
    assert report["ocr_p95_ms"] == 300
    assert report["avg_ms"] == EMPTY


def test_ocr_derived_axes_when_no_book():
    db = FakeDB()
    add_scan(db, "2026-12-10 10:00:00", uid="a", bin="PASS", ocr="Toán 9")
    add_scan(db, "2026-12-10 10:01:00", uid="b", bin="PASS", ocr="Ngữ văn 7")
    add_scan(db, "2026-12-10 10:02:00", uid="c", bin="PASS", ocr="Tiếng Anh 10")

    report = station_stats.report(db)
    assert report["subjects"]["Toán"] == 1
    assert report["subjects"]["Ngữ Văn"] == 1
    assert report["subjects"]["Tiếng Anh"] == 1
    assert report["grades"]["9"] == 1
    assert report["grades"]["7"] == 1
    assert report["grades"]["10"] == 1
    assert station_stats.SUBJECT_UNKNOWN not in report["subjects"]


def test_motion_durations_and_per_min():
    db = FakeDB()
    add_event(db, "2026-12-10 10:00:00", "MOTION_RUN")
    add_event(db, "2026-12-10 10:00:05", "MOTION_RUN")
    add_event(db, "2026-12-10 10:00:20", "MOTION_STOP")
    add_event(db, "2026-12-10 10:00:50", "MOTION_STOP")
    add_event(db, "2026-12-10 10:01:00", "MOTION_RUN")
    for i, at in enumerate(("2026-12-10 10:00:01", "2026-12-10 10:00:06",
                            "2026-12-10 10:00:11", "2026-12-10 10:00:16")):
        add_scan(db, at, uid=f"s{i}")

    report = station_stats.report(db)
    assert report["running_s"] == 20
    assert report["stopped_s"] == 10
    assert report["per_min"] == 12.0


def test_per_min_only_counts_scans_inside_running_intervals():
    db = FakeDB()
    add_event(db, "2026-12-10 10:00:00", "MOTION_RUN")
    add_event(db, "2026-12-10 10:00:10", "MOTION_RUN")
    add_event(db, "2026-12-10 10:00:20", "MOTION_STOP")
    add_event(db, "2026-12-10 10:00:40", "MOTION_STOP")
    add_scan(db, "2026-12-10 10:00:05", uid="in")
    add_scan(db, "2026-12-10 09:00:00", uid="before")
    add_scan(db, "2026-12-10 11:00:00", uid="after")

    report = station_stats.report(db)
    assert report["total"] == 3
    assert report["running_s"] == 20
    assert report["per_min"] == 3.0


def test_disconnect_breaks_running_continuity():
    db = FakeDB()
    add_event(db, "2026-12-10 10:00:00", "MOTION_RUN")
    add_event(db, "2026-12-10 10:00:05", "DISCONNECT")
    add_event(db, "2026-12-10 10:00:10", "MOTION_RUN")

    report = station_stats.report(db)
    assert report["running_s"] == 5


def test_no_motion_samples_null_metrics():
    db = FakeDB()
    add_scan(db, "2026-12-10 10:00:00", uid="a")
    add_scan(db, "2026-12-10 10:01:00", uid="b")

    report = station_stats.report(db)
    assert report["running_s"] == EMPTY
    assert report["stopped_s"] == EMPTY
    assert report["per_min"] == EMPTY


def test_hardware_counts():
    db = FakeDB()
    add_event(db, "2026-12-10 10:00:00", "SENSOR_1R")
    add_event(db, "2026-12-10 10:00:01", "SENSOR_1R")
    add_event(db, "2026-12-10 10:00:02", "DISCONNECT")
    add_event(db, "2026-12-10 10:00:03", "MOTION_RUN")
    report = station_stats.report(db)
    assert report["hardware"] == {"SENSOR_1R": 2, "DISCONNECT": 1}


def test_timeline_periods_chronological():
    db = FakeDB()
    add_scan(db, "2026-12-10 05:00:00", uid="a")
    add_scan(db, "2026-12-10 06:30:00", uid="b")
    add_scan(db, "2026-12-11 07:00:00", uid="c")

    by_day = station_stats.report(db, period="day")
    assert by_day["timeline"] == {"2026-12-10": 2, "2026-12-11": 1}
    assert list(by_day["timeline"].keys()) == ["2026-12-10", "2026-12-11"]

    by_hour = station_stats.report(db, period="hour")
    assert by_hour["timeline"] == {"2026-12-10T05": 1, "2026-12-10T06": 1, "2026-12-11T07": 1}

    by_month = station_stats.report(db, period="month")
    assert by_month["timeline"] == {"2026-12": 3}

    by_week = station_stats.report(db, period="week")
    assert sum(by_week["timeline"].values()) == 3
    assert list(by_week["timeline"].keys()) == sorted(by_week["timeline"].keys())


def test_pagination():
    db = FakeDB()
    for i in range(5):
        add_scan(db, f"2026-12-10 10:0{i}:00", uid=f"s{i}")
    first = station_stats.report(db, page=1, per_page=2)
    assert first["pages"] == 3
    assert first["page"] == 1
    assert len(first["rows"]) == 2
    assert first["rows"][0]["scanned_at"] >= first["rows"][1]["scanned_at"]
    last = station_stats.report(db, page=3, per_page=2)
    assert len(last["rows"]) == 1
    assert station_stats.report(db, page=99, per_page=2)["rows"] == []


def test_filters_date_q_bin():
    db = FakeDB()
    add_scan(db, "2026-12-09 12:00:00", uid="a", bin="1R", ocr="alpha")
    add_scan(db, "2026-12-10 00:00:00", uid="b", bin="2R", ocr="hello world")
    add_scan(db, "2026-12-10 23:59:59", uid="c", bin="1R", ocr="beta")

    assert station_stats.report(db, start="2026-12-10", end="2026-12-10")["total"] == 2
    assert station_stats.report(db, start="2026-12-09", end="2026-12-10")["total"] == 3
    assert station_stats.report(db, q="hello")["total"] == 1
    assert station_stats.report(db, q="nomatch")["total"] == 0
    assert station_stats.report(db, bin_filter="1R")["total"] == 2
    assert station_stats.report(db, bin_filter="bogus")["total"] == 3
    assert station_stats.report(db, q="%")["total"] == 0


def test_input_validation():
    db = FakeDB()
    with pytest.raises(ValueError):
        station_stats.report(db, start="not-a-date")
    with pytest.raises(ValueError):
        station_stats.report(db, end="2026-13-40")
    with pytest.raises(ValueError):
        station_stats.report(None)

    add_scan(db, "2026-12-10 10:00:00", uid="a")
    assert station_stats.report(db, period="nonsense")["timeline"] == {"2026-12-10": 1}


def test_export_bytes_delegates_all_rows(monkeypatch):
    db = FakeDB()
    for i in range(3):
        add_scan(db, f"2026-12-10 10:0{i}:00", uid=f"s{i}")

    captured = {}

    def render(data, fmt):
        captured["data"] = data
        captured["fmt"] = fmt
        return f"{fmt}-bytes".encode("utf-8")

    import booksort.data.station_exports as _real_se
    monkeypatch.setattr(_real_se, "render", render)

    out = station_stats.export_bytes(db, "xlsx", page=2, per_page=1)
    assert out == b"xlsx-bytes"
    assert captured["fmt"] == "xlsx"
    assert len(captured["data"]["rows"]) == 3
    assert captured["data"]["page"] == 1
    assert captured["data"]["pages"] == 1

    with pytest.raises(ValueError):
        station_stats.export_bytes(db, "xml")


def test_export_requires_module(monkeypatch):
    db = FakeDB()
    add_scan(db, "2026-12-10 10:00:00", uid="a")
    import booksort.data as _bd
    monkeypatch.setitem(sys.modules, "booksort.data.station_exports", None)
    monkeypatch.delattr(_bd, "station_exports", raising=False)
    with pytest.raises(RuntimeError):
        station_stats.export_bytes(db, "csv")


def test_row_title_fallback_linked_then_metadata_then_ocr():
    db = FakeDB()
    book_id = add_book(db, title="Toán 10")
    linked = add_scan(db, "2026-12-10 10:00:00", uid="a", book_id=book_id,
                      ocr="OCR shelf", meta={"title": "Meta Title"})
    meta_only = add_scan(db, "2026-12-10 10:01:00", uid="b", ocr="OCR B",
                         meta={"title": "Meta Title B"})
    ocr_only = add_scan(db, "2026-12-10 10:02:00", uid="c", ocr="Ngữ văn 7")

    report = station_stats.report(db)
    titles = {row["id"]: row["title"] for row in report["rows"]}
    assert titles[linked] == "Toán 10"
    assert titles[meta_only] == "Meta Title B"
    assert titles[ocr_only] == "Ngữ văn 7"
    assert all(row["title"] for row in report["rows"])


def test_row_title_blank_whitespace_ocr_is_skipped():
    db = FakeDB()
    add_scan(db, "2026-12-10 10:00:00", uid="a", ocr="   ", meta={"title": "Real Title"})
    add_scan(db, "2026-12-10 10:01:00", uid="b", ocr="   ")

    report = station_stats.report(db)
    titles = {row["id"]: row["title"] for row in report["rows"]}
    assert titles[1] == "Real Title"
    assert titles[2] == ""


def test_query_matches_linked_book_title():
    db = FakeDB()
    book_id = add_book(db, title="Địa Lí 11")
    linked = add_scan(db, "2026-12-10 10:00:00", uid="a", book_id=book_id, ocr="")
    add_scan(db, "2026-12-10 10:01:00", uid="b", ocr="nomatch")

    report = station_stats.report(db, q="11")
    assert report["total"] == 1
    assert report["rows"][0]["id"] == linked


def test_count_in_intervals_half_open_excludes_end():
    scans = [
        {"scanned_at": "2026-12-10 10:00:00"},
        {"scanned_at": "2026-12-10 10:00:10"},
        {"scanned_at": "2026-12-10 10:00:20"},
    ]
    intervals = [(
        station_stats._parse_dt("2026-12-10 10:00:00"),
        station_stats._parse_dt("2026-12-10 10:00:20"),
    )]
    assert station_stats._count_in_intervals(scans, intervals) == 2


def test_scan_at_stop_boundary_excluded_from_per_min():
    db = FakeDB()
    add_event(db, "2026-12-10 10:00:00", "MOTION_RUN")
    add_event(db, "2026-12-10 10:00:10", "MOTION_RUN")
    add_event(db, "2026-12-10 10:00:20", "MOTION_STOP")
    add_scan(db, "2026-12-10 10:00:00", uid="start")
    add_scan(db, "2026-12-10 10:00:10", uid="mid")
    add_scan(db, "2026-12-10 10:00:20", uid="stop")

    report = station_stats.report(db)
    assert report["running_s"] == 20
    assert report["total"] == 3
    assert report["per_min"] == 6.0


def test_disconnect_outside_run_keeps_continuity():
    db = FakeDB()
    add_event(db, "2026-12-10 09:59:00", "DISCONNECT")
    add_event(db, "2026-12-10 10:00:00", "MOTION_RUN")
    add_event(db, "2026-12-10 10:00:10", "MOTION_RUN")

    report = station_stats.report(db)
    assert report["running_s"] == 10


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
