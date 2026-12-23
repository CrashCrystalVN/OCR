#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""station_stats.py - Thống kê trạm phân loại (BookSort AI).

Module chỉ ĐỌC dữ liệu từ SQLite (bảng scans, system_events, books) qua
``db._connect()`` và trả về một dict JSON thuần. Không ghi, không đọc ảnh,
không trả về ``metadata_json`` thô.

Hợp đồng dữ liệu (shared contract):
    report(db, period="day", start="", end="", q="", bin_filter="",
           page=1, per_page=30) -> dict
    export_bytes(db, fmt, **same_filters) -> bytes

Quy ước phân loại mỗi lượt quét (theo system_events.category = STATION_STATS):
    - khớp ROUTE_OK                -> "classified" (xác nhận thành công)
    - khớp ROUTE_FAIL              -> "error"       (thất bại)
    - không có outcome, station_queued == True  -> "pending" (chờ ESP)
    - không có outcome, station_queued == False -> "error"   (thất bại)
    - còn lại (kể cả khi có uid)   -> "unknown"    (không bằng chứng)
Outcome được đối chiếu theo ``metadata_json.station_route_uid`` trước, sau đó
tới ``scan_uid``; sự kiện route chỉ thuộc ``category = STATION_STATS`` và được
đối chiếu kể cả khi ``created_at`` nằm ngoài khoảng ngày lọc.

Trục môn/khối được suy ra lần lượt: metadata -> sách (subject/grade/title) ->
tiêu đề OCR (``ocr_text``).

Tiêu đề trả về của mỗi dòng (``rows[*].title``) lấy lần lượt tiêu đề sách đã
liên kết -> tiêu đề trong metadata -> ``ocr_text`` (giá trị non-empty đầu tiên).

Thời lượng quan sát của băng tải chỉ tính giữa hai mẫu chuyển động liền kề cách
nhau <= 15 giây (kể cả mẫu lặp cùng trạng thái); khoảng cách lớn hơn coi là
không xác định nên bỏ qua. Một sự kiện DISCONNECT cắt đứt tính liên tục nên
khoảng chạy bị chặn tại thời điểm ngắt. ``per_min`` chỉ đếm các lượt quét rơi
vào các khoảng chạy đã quan sát (khoảng nửa mở ``[start, end)``, lượt quét đúng
mốc STOP bị loại). Không có mẫu chuyển động -> ``running_s``,
``stopped_s`` và ``per_min`` là null (hiển thị —).
"""

import bisect
import datetime
import json
import math
import re
import unicodedata
from collections import Counter

__all__ = ["report", "export_bytes"]

PERIODS = ("hour", "day", "week", "month")
DEFAULT_PERIOD = "day"
EMPTY_METRIC = "\u2014"

ROUTE_CODES = ("ROUTE_OK", "ROUTE_FAIL")
HW_CODES = ("SENSOR_TR1", "SENSOR_1R", "SENSOR_2R", "SERVO_1", "SERVO_2", "DISCONNECT")
MOTION_CODES = ("MOTION_RUN", "MOTION_STOP")
STATION_CATEGORY = "STATION_STATS"
MOTION_GAP_MAX_S = 15

SCAN_BINS = ("1R", "2R", "PASS", "REJECT", "STOP", "EMPTY")

SUBJECT_UNKNOWN = "Khác & Truyện"
GRADE_UNKNOWN = "Khác"

_SUBJECT_CANON = (
    ("Toán", ("toan",)),
    ("Ngữ Văn", ("ngu van", "van hoc")),
    ("Tiếng Anh", ("tieng anh", "english", "anh van")),
    ("Vật Lí", ("vat li", "vat ly")),
    ("Hóa Học", ("hoa hoc",)),
    ("Sinh Học", ("sinh hoc",)),
    ("Lịch Sử", ("lich su",)),
    ("Địa Lí", ("dia li", "dia ly")),
    ("GDKT & PL", ("gdkt", "kinh te phap luat", "giao duc kinh te")),
    ("Tin Học", ("tin hoc",)),
    ("Công Nghệ", ("cong nghe",)),
    ("HĐTN & HN", ("hdtn", "trai nghiem huong nghiep")),
    ("GDQP & AN", ("gdqp", "quoc phong")),
)

_META_SUBJECT_KEYS = ("subject", "mon", "monhoc", "mon_hoc", "môn", "môn học")
_META_GRADE_KEYS = ("grade", "khoi", "khoilop", "khoi_lop", "khối", "lớp", "lop")
_META_TITLE_KEYS = ("title", "book_title", "tieu de", "tiêu đề", "ten sach", "tên sách")
_META_ROUTE_UID_KEYS = ("station_route_uid",)
_META_OCR_MS_KEYS = ("station_ocr_ms",)
_QUEUED_KEY = "station_queued"

_LOCAL_TAGS = (
    "phash", "orb", "covercnn", "visualcover", "local", "cuc bo", "bìa cục bộ",
    "fast-rule", "fast_rule", "rule", "luat", "luật", "quy tac", "quy tắc",
    "easyocr", "tesseract", "onnx",
)
_CLOUD_TAGS = (
    "openrouter", "cloud", "gemini", "gpt", "claude", "api", "remote", "dam may",
    "đám mây",
)

_BOUND_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?$"
)
_GRADE_RE = re.compile(r"lop\s*([0-9]{1,2})")
_GRADE_TOKEN_RE = re.compile(r"(?:^|\s)(\d{1,2})(?:\s|$)")


def _norm(text):
    s = unicodedata.normalize("NFD", str(text or "").lower().replace("\u0111", "d"))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = re.sub(r"[^a-z0-9\s]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _to_int(value, default=None):
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            return int(float(str(value).strip()))
        except (TypeError, ValueError, OverflowError):
            return default


def _norm_period(period):
    p = str(period or "").strip().lower()
    return p if p in PERIODS else DEFAULT_PERIOD


def _parse_bound(value, is_end):
    """Chuẩn hóa mốc ngày ISO (bao gồm cả hai đầu). Rỗng -> None. Sai -> ValueError."""
    s = str(value or "").strip()
    if not s:
        return None
    m = _BOUND_RE.match(s)
    if not m:
        raise ValueError(f"Ngày không hợp lệ: {value!r}")
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        datetime.date(y, mo, d)
    except ValueError as exc:
        raise ValueError(f"Ngày không hợp lệ: {value!r}") from exc
    hh, mm, ss = m.group(4), m.group(5), m.group(6)
    if hh is None:
        if is_end:
            return f"{y:04d}-{mo:02d}-{d:02d} 23:59:59"
        return f"{y:04d}-{mo:02d}-{d:02d} 00:00:00"
    h_i, m_i, s_i = int(hh), int(mm), int(ss or 0)
    try:
        datetime.datetime(y, mo, d, h_i, m_i, s_i)
    except ValueError as exc:
        raise ValueError(f"Thời gian không hợp lệ: {value!r}") from exc
    return f"{y:04d}-{mo:02d}-{d:02d} {h_i:02d}:{m_i:02d}:{s_i:02d}"


def _parse_dt(value):
    s = str(value or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _clean_q(value):
    s = str(value or "").strip()
    if not s:
        return ""
    return s[:120]


def _like(term):
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _clean_bin(value):
    b = str(value or "").strip().upper()
    if b == "1L":
        b = "1R"
    return b if b in SCAN_BINS else ""


def _norm_paging(page, per_page):
    try:
        p = int(page)
    except (TypeError, ValueError):
        p = 1
    try:
        pp = int(per_page)
    except (TypeError, ValueError):
        pp = 30
    return max(1, p), max(1, min(200, pp))


def _details_uid(raw):
    if isinstance(raw, dict):
        data = raw
    else:
        try:
            data = json.loads(raw or "{}")
        except (TypeError, ValueError):
            return ""
    if not isinstance(data, dict):
        return ""
    for key in ("scan_uid", "uid", "scan_id"):
        val = data.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _load_meta(raw):
    if isinstance(raw, dict):
        return raw
    try:
        obj = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return obj if isinstance(obj, dict) else {}


def _pick_meta(meta, keys):
    if not isinstance(meta, dict):
        return None
    norm_map = {}
    for k, v in meta.items():
        norm_map[_norm(k)] = v
    for key in keys:
        val = meta.get(key)
        if val is None:
            val = norm_map.get(_norm(key))
        if isinstance(val, (dict, list, tuple)):
            continue
        text = str(val or "").strip()
        if text:
            return text
    return None


def _first_nonempty(*values):
    for value in values:
        if value is None:
            continue
        text = str(value)
        if text.strip():
            return text
    return ""


def _meta_bool(meta, key):
    """Đọc cờ boolean tường minh từ metadata; None nếu vắng/không rõ ràng."""
    if not isinstance(meta, dict):
        return None
    val = meta.get(key)
    if val is None:
        target = _norm(key)
        for k, v in meta.items():
            if _norm(k) == target:
                val = v
                break
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("true", "1", "yes", "y", "on"):
            return True
        if s in ("false", "0", "no", "n", "off"):
            return False
    return None


_SUBJECT_CANON_PATTERNS = tuple(
    (
        canon,
        _norm(canon),
        tuple(re.compile(rf"(^|\s){re.escape(key)}(\s|$)") for key in keys),
    )
    for canon, keys in _SUBJECT_CANON
)


def _subject_from_value(value):
    n = _norm(value)
    if not n:
        return None
    for canon, canon_norm, patterns in _SUBJECT_CANON_PATTERNS:
        if n == canon_norm:
            return canon
        for pat in patterns:
            if pat.search(n):
                return canon
    return None


def _grade_from_value(value):
    n = _norm(value)
    if not n:
        return None
    m = _GRADE_RE.search(n)
    if m:
        g = int(m.group(1))
        return str(g) if 1 <= g <= 12 else None
    m = _GRADE_TOKEN_RE.search(n)
    if m:
        g = int(m.group(1))
        return str(g) if 1 <= g <= 12 else None
    return None


def _classify_via(via):
    n = _norm(via)
    if not n:
        return "unknown"
    if any(tag in n for tag in _LOCAL_TAGS):
        return "local"
    if any(tag in n for tag in _CLOUD_TAGS):
        return "cloud"
    return "unknown"


def _bucket_key(scanned_at, period):
    dt = _parse_dt(scanned_at)
    if dt is None:
        return None
    if period == "hour":
        return dt.strftime("%Y-%m-%dT%H")
    if period == "week":
        iso = dt.isocalendar()
        return f"{iso[0]:04d}-W{iso[1]:02d}"
    if period == "month":
        return dt.strftime("%Y-%m")
    return dt.strftime("%Y-%m-%d")


def _ordered(counter):
    return {label: int(count) for label, count in sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))}


def _motion_stats(events):
    """Trả về (running_s, stopped_s, intervals, has_motion).

    ``intervals`` là danh sách (start, end) datetime của các đoạn băng tải chạy.
    DISCONNECT cắt đứt tính liên tục: đoạn chạy bị chặn tại thời điểm ngắt.
    """
    motion = sorted(
        (str(r["created_at"] or ""), int(r["id"] or 0), str(r["code"] or ""))
        for r in events if str(r["code"] or "") in MOTION_CODES
    )
    disconnect_dts = [
        dt
        for dt in (_parse_dt(str(r["created_at"] or "")) for r in events if str(r["code"] or "") == "DISCONNECT")
        if dt is not None
    ]
    disconnect_dts.sort()
    running_s = 0
    stopped_s = 0
    intervals = []
    for (t1, _id1, c1), (t2, _id2, _c2) in zip(motion, motion[1:], strict=False):
        d1 = _parse_dt(t1)
        d2 = _parse_dt(t2)
        if d1 is None or d2 is None:
            continue
        if (d2 - d1).total_seconds() > MOTION_GAP_MAX_S:
            continue
        seg_end = d2
        idx = bisect.bisect_right(disconnect_dts, d1)
        if idx < len(disconnect_dts) and disconnect_dts[idx] < d2:
            seg_end = disconnect_dts[idx]
        delta = int((seg_end - d1).total_seconds())
        if delta <= 0:
            continue
        if c1 == "MOTION_RUN":
            running_s += delta
            intervals.append((d1, seg_end))
        else:
            stopped_s += delta
    return running_s, stopped_s, intervals, bool(motion)


def _count_in_intervals(scans, intervals):
    """Đếm lượt quét nằm trong các khoảng chạy dùng bisect trên starts đã sắp xếp.

    Khoảng là nửa mở [start, end): lượt quét trúng đúng mốc STOP (end) bị loại.
    Các khoảng chạy rời nhau và tăng dần nên chỉ cần kiểm tra khoảng gần nhất.
    """
    if not intervals:
        return 0
    ordered = sorted((start, end) for start, end in intervals)
    starts = [start for start, _end in ordered]
    count = 0
    for scan in scans:
        dt = _parse_dt(scan["scanned_at"])
        if dt is None:
            continue
        idx = bisect.bisect_right(starts, dt) - 1
        if idx >= 0 and dt < ordered[idx][1]:
            count += 1
    return count


def _mean(values):
    if not values:
        return EMPTY_METRIC
    return round(sum(values) / len(values), 1)


def _p95(values):
    """P95 theo nearest-rank."""
    if not values:
        return EMPTY_METRIC
    ordered = sorted(values)
    idx = min(len(ordered) - 1, math.ceil(len(ordered) * 0.95) - 1)
    return ordered[max(0, idx)]


def _fetch_scans(conn, where_sql, params):
    sql = (
        "SELECT id, scan_uid, scanned_at, book_id, ocr_text, bin, via, latency_ms, "
        "image_path, verified, expected_bin, metadata_json FROM scans"
        + where_sql
        + " ORDER BY scanned_at DESC, id DESC"
    )
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _build_where(start, end, qv, bf):
    clauses = []
    params = []
    if start:
        clauses.append("scanned_at >= ?")
        params.append(start)
    if end:
        clauses.append("scanned_at <= ?")
        params.append(end)
    if qv:
        like = _like(qv)
        clauses.append(
            "(ocr_text LIKE ? ESCAPE '\\' OR via LIKE ? ESCAPE '\\' OR ai_note LIKE ? ESCAPE '\\' "
            "OR metadata_json LIKE ? ESCAPE '\\' "
            "OR book_id IN (SELECT id FROM books WHERE title LIKE ? ESCAPE '\\'))"
        )
        params.extend([like, like, like, like, like])
    if bf:
        clauses.append("bin = ?")
        params.append(bf)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def _route_map(conn):
    placeholders = ",".join("?" * len(ROUTE_CODES))
    rows = conn.execute(
        "SELECT id, created_at, code, details_json FROM system_events "
        "WHERE category = ? AND code IN (%s)" % placeholders,
        [STATION_CATEGORY, *ROUTE_CODES],
    ).fetchall()
    mapping = {}
    for row in sorted(rows, key=lambda r: (r["created_at"] or "", r["id"])):
        uid = _details_uid(row["details_json"])
        if uid:
            mapping[uid] = row["code"]
    return mapping


def _station_events(conn, start, end):
    codes = tuple(HW_CODES) + tuple(MOTION_CODES)
    placeholders = ",".join("?" * len(codes))
    clauses = ["category = ?", "code IN (%s)" % placeholders]
    params = [STATION_CATEGORY, *codes]
    if start:
        clauses.append("created_at >= ?")
        params.append(start)
    if end:
        clauses.append("created_at <= ?")
        params.append(end)
    sql = "SELECT id, created_at, code FROM system_events WHERE " + " AND ".join(clauses) + " ORDER BY created_at, id"
    return conn.execute(sql, params).fetchall()


def _books_meta(conn, book_ids):
    titles, subjects, grades = {}, {}, {}
    ids = sorted({int(b) for b in book_ids if b is not None})
    if not ids:
        return titles, subjects, grades
    for start in range(0, len(ids), 900):
        chunk = ids[start : start + 900]
        placeholders = ",".join("?" * len(chunk))
        for row in conn.execute(
            "SELECT id, title, subject, grade FROM books WHERE id IN (%s)" % placeholders, chunk
        ).fetchall():
            rid = row["id"]
            titles[rid] = str(row["title"] or "")
            subjects[rid] = str(row["subject"] or "")
            grades[rid] = str(row["grade"] or "")
    return titles, subjects, grades


def _derive_axis(candidates, resolver, fallback):
    for candidate in candidates:
        found = resolver(candidate)
        if found:
            return found
    return fallback


def _compute(db, period, start, end, q, bin_filter):
    period = _norm_period(period)
    start_bound = _parse_bound(start, False)
    end_bound = _parse_bound(end, True)
    if start_bound and end_bound and start_bound > end_bound:
        start_bound, end_bound = end_bound, start_bound
    qv = _clean_q(q)
    bf = _clean_bin(bin_filter)

    def _run_queries(conn):
        where_sql, params = _build_where(start_bound, end_bound, qv, bf)
        scans_q = _fetch_scans(conn, where_sql, params)
        route_map_q = _route_map(conn)
        events_q = _station_events(conn, start_bound, end_bound)
        book_ids_q = {s["book_id"] for s in scans_q if s["book_id"] is not None}
        titles_q, book_subjects_q, book_grades_q = _books_meta(conn, book_ids_q)
        return scans_q, route_map_q, events_q, titles_q, book_subjects_q, book_grades_q

    if hasattr(db, "transaction"):
        with db.transaction() as conn:
            scans, route_map, events, titles, book_subjects, book_grades = _run_queries(conn)
    else:
        scans, route_map, events, titles, book_subjects, book_grades = _run_queries(db._connect())
    total = len(scans)

    prepared = []
    for scan in scans:
        meta = _load_meta(scan["metadata_json"])
        uid = str(scan["scan_uid"] or "").strip()
        route_uid = _pick_meta(meta, _META_ROUTE_UID_KEYS) or uid
        prepared.append((scan, meta, route_uid))

    hardware = Counter()
    for row in events:
        code = str(row["code"] or "")
        if code in HW_CODES:
            hardware[code] += 1
    running_s, stopped_s, run_intervals, has_motion = _motion_stats(events)

    bins = Counter()
    subjects = Counter()
    grades = Counter()
    sources = Counter()
    timeline = Counter()
    latencies = []
    ocr_latencies = []
    classified = pending = errors = unknown = 0
    verified = wrong = recognized = 0
    rows = []

    for scan, meta, route_uid in prepared:
        code = route_map.get(route_uid) if route_uid else None
        queued = _meta_bool(meta, _QUEUED_KEY)
        if code == "ROUTE_OK":
            status = "classified"
            classified += 1
        elif code == "ROUTE_FAIL":
            status = "error"
            errors += 1
        elif queued is True:
            status = "pending"
            pending += 1
        elif queued is False:
            status = "error"
            errors += 1
        else:
            status = "unknown"
            unknown += 1

        bin_label = str(scan["bin"] or "").strip() or EMPTY_METRIC
        bins[bin_label] += 1

        via_class = _classify_via(scan["via"])
        sources[via_class] += 1

        book_id = scan["book_id"]
        title = titles.get(book_id, "")
        ocr_text = str(scan["ocr_text"] or "")
        row_title = _first_nonempty(title, _pick_meta(meta, _META_TITLE_KEYS), ocr_text)
        subject = _derive_axis(
            (
                _pick_meta(meta, _META_SUBJECT_KEYS),
                book_subjects.get(book_id),
                title,
                ocr_text,
            ),
            _subject_from_value,
            SUBJECT_UNKNOWN,
        )
        grade = _derive_axis(
            (
                _pick_meta(meta, _META_GRADE_KEYS),
                book_grades.get(book_id),
                title,
                ocr_text,
            ),
            _grade_from_value,
            GRADE_UNKNOWN,
        )
        subjects[subject] += 1
        grades[grade] += 1

        bucket = _bucket_key(scan["scanned_at"], period)
        if bucket is not None:
            timeline[bucket] += 1

        is_verified = _to_int(scan["verified"], 0) or 0
        expected = str(scan["expected_bin"] or "").strip().upper()
        if is_verified:
            verified += 1
            if expected and str(scan["bin"] or "").upper() != expected:
                wrong += 1

        if ocr_text.strip():
            recognized += 1

        latency = _to_int(scan["latency_ms"], None)
        if latency is not None and latency > 0:
            latencies.append(latency)

        ocr_ms = _to_int(_pick_meta(meta, _META_OCR_MS_KEYS), None)
        if ocr_ms is not None and ocr_ms > 0:
            ocr_latencies.append(ocr_ms)

        rows.append(
            {
                "id": scan["id"],
                "scanned_at": scan["scanned_at"],
                "title": row_title,
                "bin": scan["bin"],
                "via": scan["via"],
                "latency_ms": scan["latency_ms"],
                "status": status,
                "image_path": scan["image_path"],
                "expected_bin": scan["expected_bin"],
                "verified": bool(is_verified),
                "subject": subject,
                "grade": grade,
                "source": via_class,
            }
        )

    avg_ms = _mean(latencies)
    p95_ms = _p95(latencies)
    ocr_avg_ms = _mean(ocr_latencies)
    ocr_p95_ms = _p95(ocr_latencies)

    if has_motion:
        running_out = int(running_s)
        stopped_out = int(stopped_s)
        in_run = _count_in_intervals(scans, run_intervals)
        per_min = round(in_run * 60.0 / running_s, 2) if running_s > 0 else EMPTY_METRIC
    else:
        running_out = EMPTY_METRIC
        stopped_out = EMPTY_METRIC
        per_min = EMPTY_METRIC

    error_pct = round(errors * 100.0 / total, 1) if total else EMPTY_METRIC
    wrong_pct = round(wrong * 100.0 / verified, 1) if verified else EMPTY_METRIC
    recognition_pct = round(recognized * 100.0 / total, 1) if total else EMPTY_METRIC

    return {
        "total": total,
        "classified": classified,
        "pending": pending,
        "errors": errors,
        "unknown": unknown,
        "verified": verified,
        "wrong": wrong,
        "error_pct": error_pct,
        "wrong_pct": wrong_pct,
        "recognized": recognized,
        "recognition_pct": recognition_pct,
        "avg_ms": avg_ms,
        "p95_ms": p95_ms,
        "ocr_avg_ms": ocr_avg_ms,
        "ocr_p95_ms": ocr_p95_ms,
        "per_min": per_min,
        "running_s": running_out,
        "stopped_s": stopped_out,
        "bins": _ordered(bins),
        "subjects": _ordered(subjects),
        "grades": _ordered(grades),
        "sources": _ordered(sources),
        "hardware": _ordered(hardware),
        "timeline": {k: int(v) for k, v in sorted(timeline.items())},
        "rows": rows,
    }


def report(db, period="day", start="", end="", q="", bin_filter="", page=1, per_page=30):
    """Tổng hợp thống kê trạm phân loại (chỉ đọc)."""
    if db is None or not hasattr(db, "_connect"):
        raise ValueError("db phải cung cấp phương thức _connect()")

    data = _compute(db, period, start, end, q, bin_filter)
    page, per_page = _norm_paging(page, per_page)
    total = data["total"]
    pages = max(1, math.ceil(total / per_page)) if total else 1
    offset = (page - 1) * per_page

    data["rows"] = data["rows"][offset : offset + per_page]
    data["page"] = page
    data["per_page"] = per_page
    data["pages"] = pages
    return data


def export_bytes(db, fmt, **same_filters):
    """Xuất toàn bộ dữ liệu khớp bộ lọc qua station_exports.render(data, fmt)."""
    if db is None or not hasattr(db, "_connect"):
        raise ValueError("db phải cung cấp phương thức _connect()")
    target = str(fmt or "").strip().lower()
    if target not in ("csv", "xlsx", "pdf"):
        raise ValueError(f"Định dạng không hỗ trợ: {fmt!r}")

    filters = dict(same_filters)
    filters.pop("page", None)
    filters.pop("per_page", None)

    data = _compute(
        db,
        filters.get("period", DEFAULT_PERIOD),
        filters.get("start", ""),
        filters.get("end", ""),
        filters.get("q", ""),
        filters.get("bin_filter", ""),
    )
    data["page"] = 1
    data["per_page"] = data["total"]
    data["pages"] = 1

    data["period"] = filters.get("period", DEFAULT_PERIOD)
    data["start"] = filters.get("start", "")
    data["end"] = filters.get("end", "")
    data["q"] = filters.get("q", "")
    data["bin_filter"] = filters.get("bin_filter", "")

    try:
        from booksort.data import station_exports as station_exports
    except ImportError as exc:
        raise RuntimeError("Cần module station_exports để xuất tệp") from exc
    return station_exports.render(data, target)
