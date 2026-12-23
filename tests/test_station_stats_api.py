#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Contract tests for the station statistics report.

Covers the shared contract of ``station_stats.report`` / ``station_stats.export_bytes``
and the HTTP surface exposed by ``dashboard_server.create_app(db)``:

    GET /statistics                     -> rendered HTML page (filters, export links, scripts)
    GET /api/statistics                 -> JSON report (the ONLY JSON surface)
    GET /api/export/statistics.csv
    GET /api/export/statistics.xlsx
    GET /api/export/statistics.pdf

Contract highlights exercised here:

* ``report`` returns every documented key; ``bins/subjects/grades/sources/hardware/
  timeline`` are label -> integer counts and the timeline is chronological.
* Counts follow the shared meaning: ``classified`` is a confirmed success, ``pending``
  awaits the ESP, ``errors`` failed, ``unknown`` has no evidence, ``recognized`` is a
  non-blank OCR sample and ``wrong`` counts verified mismatches only.  A metric with no
  data is rendered as an em dash (``—``) — never fake data.
* The **private** report (``station_stats.report``) exposes ``image_path`` for each row,
  while the **public** JSON surface (``/api/statistics``) exposes ``image_url`` instead
  and omits ``image_path`` entirely.
* ``export_bytes`` spans every matching page in ``csv``/``xlsx``/``pdf``; the CSV carries
  a summary plus the detail rows, the XLSX stores the history in a real worksheet and the
  PDF text separates runs with NBSP (normalised here before matching).

Every test builds a throwaway synthetic :class:`library_db.LibraryDB` inside a
temporary directory so nothing touches real library data.  Tests only need the
application modules to be importable; they never modify them.
"""

import datetime
import io
import math
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
import uuid
import xml.etree.ElementTree as ET
import zipfile
import zlib

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from booksort.web import server_app as dashboard_server  # noqa: E402
from booksort.library import db as ldb  # noqa: E402
from booksort.data import station_stats as station_stats  # noqa: E402


REQUIRED_KEYS = (
    "total", "classified", "pending", "errors", "unknown", "verified", "wrong",
    "error_pct", "recognized", "recognition_pct", "avg_ms", "p95_ms", "per_min",
    "running_s", "stopped_s", "bins", "subjects", "grades", "sources", "hardware",
    "timeline", "rows", "page", "pages",
)
COUNT_MAPS = ("bins", "subjects", "grades", "sources", "hardware", "timeline")

# Fields shared by every row plus the format-specific image reference.
ROW_CORE_KEYS = (
    "id", "scanned_at", "title", "bin", "via", "latency_ms", "status",
    "expected_bin", "verified",
)
PRIVATE_ROW_KEYS = ROW_CORE_KEYS + ("image_path",)   # station_stats.report()
PUBLIC_ROW_KEYS = ROW_CORE_KEYS + ("image_url",)     # GET /api/statistics

EXPORT_MAGIC = {
    "xlsx": b"PK",
    "pdf": b"%PDF",
}

_VI_DIACRITICS = re.compile(
    "["
    "àáảãạâầấậẩẫăằắặẳẵ"
    "èéẻẽẹêềếệểễ"
    "ìíỉĩị"
    "òóỏõọôồốổỗộơờớởỡợ"
    "ùúủũụưừứửữự"
    "ỳýỷỹỵđ"
    "ÀÁẢÃẠÂẦẤẬẨẪĂẰẮẶẲẴ"
    "ÈÉẺẼẸÊỀẾỆỂỄ"
    "ÌÍỈĨỊ"
    "ÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢ"
    "ÙÚỦŨỤƯỪỨỬỮỰ"
    "ỲÝỶỸỴĐ"
    "]"
)


def _xlsx_sheet_text(data: bytes) -> dict:
    """Return ``{sheet_name: "all cell text"}`` for a real .xlsx workbook.

    Cells that reference the shared-string table are resolved so the returned text
    reflects what a reader actually sees inside each worksheet (the scan history).
    """
    sheets: dict = {}
    with zipfile.ZipFile(io.BytesIO(bytes(data))) as zf:
        names = zf.namelist()
        shared = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root:
                shared.append(
                    "".join((t.text or "") for t in si.iter() if t.tag.endswith("}t"))
                )
        sheet_names = []
        if "xl/workbook.xml" in names:
            wb = ET.fromstring(zf.read("xl/workbook.xml"))
            sheet_names = [
                el.get("name") or "" for el in wb.iter() if el.tag.endswith("}sheet")
            ]
        idx = 0
        for member in sorted(n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)):
            idx += 1
            root = ET.fromstring(zf.read(member))
            cells = []
            for cell in root.iter():
                if not cell.tag.endswith("}c"):
                    continue
                ctype = cell.get("t") or ""
                value = None
                for child in cell:
                    if child.tag.endswith("}v"):
                        value = child.text
                    elif child.tag.endswith("}is"):
                        value = "".join(
                            (t.text or "") for t in child.iter() if t.tag.endswith("}t")
                        )
                if value is None:
                    continue
                if ctype == "s":
                    try:
                        cells.append(shared[int(value)])
                    except (ValueError, IndexError):
                        pass
                else:
                    cells.append(value)
            name = sheet_names[idx - 1] if idx - 1 < len(sheet_names) else os.path.basename(member)
            sheets[name or f"sheet{idx}"] = " ".join(cells)
    return sheets


def _pdf_text(data: bytes) -> str:
    """Best-effort text extraction from a PDF with NBSP normalisation.

    Content streams are flate-decoded when possible; non-breaking spaces (the
    separator a PDF text layer uses between runs) are folded to plain spaces so an
    ordinary ``in`` comparison works.
    """
    raw = bytes(data)
    try:
        try:
            import pymupdf as fitz  # PyMuPDF >= 1.24
        except ImportError:
            import fitz  # PyMuPDF < 1.24

        doc = fitz.open(stream=raw, filetype="pdf")
        try:
            extracted = "\n".join(page.get_text() for page in doc)
        finally:
            doc.close()
        if extracted.strip():
            return re.sub(r"[ \t]+", " ", extracted.replace("\xa0", " "))
    except Exception:
        pass
    chunks = []
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, flags=re.S):
        blob = match.group(1)
        try:
            blob = zlib.decompress(blob)
        except Exception:
            pass
        chunks.append(blob)
    body = b"\n".join(chunks) if chunks else raw
    text = body.decode("latin-1", "replace")
    text = re.sub(r"\\([nrtbf()\\])", r"\1", text)
    text = text.replace("\xa0", " ")  # fold NBSP before matching
    return re.sub(r"[ \t]+", " ", text)


class StationStatsTestBase(unittest.TestCase):
    """Shared fixture: isolated LibraryDB + Flask test client per test."""

    def setUp(self):
        # A LAN client is only denied when no admin PIN is configured. Make the
        # test hermetic regardless of the developer/CI environment.
        self._saved_pin = os.environ.pop("BOOKSORT_ADMIN_PIN", None)
        self.tmpdir = tempfile.mkdtemp(prefix="station_stats_test_")
        self.db_path = os.path.join(self.tmpdir, "booksort_library.db")
        self.db = ldb.LibraryDB(db_path=self.db_path, base_dir=self.tmpdir)
        self.app = dashboard_server.create_app(self.db)
        self.app.testing = True
        self.client = self.app.test_client()

    def tearDown(self):
        try:
            self.db.close()
        finally:
            shutil.rmtree(self.tmpdir, ignore_errors=True)
            if self._saved_pin is not None:
                os.environ["BOOKSORT_ADMIN_PIN"] = self._saved_pin

    # ------------------------------- helpers -------------------------------
    def add_scan(self, title="", bin_code="PASS", scanned_at=None, via="Fast-Rule",
                 latency_ms=120, image_path="", metadata=None):
        rec = self.db.record_scan({
            "scan_uid": uuid.uuid4().hex,
            "ocr_text": title,
            "bin": bin_code,
            "scanned_at": scanned_at or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "via": via,
            "latency_ms": latency_ms,
            "image_path": image_path,
            "metadata_json": metadata or {},
        })
        self.assertTrue(rec, "record_scan phải trả về bản ghi vừa tạo")
        return rec

    def mark_verified(self, scan_id, expected_bin):
        return self.db.verify_scan(scan_id, expected_bin, teach=False)

    def report(self, **kwargs):
        return station_stats.report(self.db, **kwargs)

    @staticmethod
    def _extract(payload):
        """Accept either the bare report dict or ``{"ok": ..., "report": {...}}``."""
        if isinstance(payload, dict) and isinstance(payload.get("report"), dict):
            return payload["report"]
        return payload

    def assert_report_shape(self, rep, row_keys=PRIVATE_ROW_KEYS, forbidden_row_keys=()):
        self.assertIsInstance(rep, dict)
        for key in REQUIRED_KEYS:
            self.assertIn(key, rep, f"thiếu khóa '{key}' trong báo cáo")
        for key in COUNT_MAPS:
            self.assertIsInstance(rep[key], dict, f"{key} phải là ánh xạ nhãn -> số nguyên")
            for value in rep[key].values():
                self.assertIsInstance(value, int)
        self.assertIsInstance(rep["rows"], list)
        self.assertIsInstance(rep["page"], int)
        self.assertIsInstance(rep["pages"], int)
        for row in rep["rows"]:
            self.assertIsInstance(row, dict)
            for key in row_keys:
                self.assertIn(key, row, f"thiếu trường '{key}' trong rows")
            for key in forbidden_row_keys:
                self.assertNotIn(key, row, f"trường '{key}' không được lộ trong rows công khai")

    # ------------------------------- tests ---------------------------------
    def test_report_exposes_contract_shape(self):
        self.add_scan(title="Toán 10 tập 1", bin_code="PASS", latency_ms=100)
        rep = self.report()
        # The private report keeps the raw image_path per row.
        self.assert_report_shape(rep, row_keys=PRIVATE_ROW_KEYS)
        self.assertTrue(all("image_path" in row for row in rep["rows"]))

    def test_report_counts_match_seeded_scans(self):
        first = self.add_scan(title="Toán 10 tập 1", bin_code="PASS",
                              scanned_at="2026-01-10 08:00:00", via="Fast-Rule", latency_ms=100)
        second = self.add_scan(title="Ngữ Văn 11", bin_code="1R",
                               scanned_at="2026-01-11 09:00:00", via="Gemini", latency_ms=200)
        self.add_scan(title="", bin_code="2R",
                      scanned_at="2026-01-12 10:00:00", via="", latency_ms=0)

        # One confirmed-correct scan and one confirmed-wrong (misclassified) scan.
        self.mark_verified(first["id"], "PASS")
        self.mark_verified(second["id"], "PASS")

        rep = self.report(period="day")

        self.assertEqual(rep["total"], 3)
        self.assertEqual(rep["recognized"], 2)  # two non-blank OCR samples
        self.assertEqual(rep["verified"], 2)
        self.assertEqual(rep["wrong"], 1)  # ONLY verified scans can be wrong
        self.assertEqual(sum(rep["bins"].values()), 3)
        self.assertEqual(rep["rows"] and len(rep["rows"]), 3)

    def test_empty_database_reports_dashes_for_null_metrics(self):
        rep = self.report(period="day")
        self.assert_report_shape(rep, row_keys=PRIVATE_ROW_KEYS)
        self.assertEqual(rep["total"], 0)
        self.assertEqual(rep["rows"], [])
        self.assertEqual(rep["verified"], 0)
        self.assertEqual(rep["recognized"], 0)
        # Nothing to average -> null metric rendered as an em dash, never fake data.
        self.assertEqual(rep["avg_ms"], "—")
        self.assertEqual(rep["p95_ms"], "—")

    def test_api_statistics_returns_public_json_report(self):
        self.add_scan(title="Vật Lí 12", bin_code="2R", latency_ms=150)
        resp = self.client.get("/api/statistics")
        self.assertEqual(resp.status_code, 200)
        payload = resp.get_json()
        self.assertIsNotNone(payload)
        self.assertTrue(payload.get("ok", True))
        rep = self._extract(payload)
        # The public surface exposes image_url and never leaks image_path.
        self.assert_report_shape(rep, row_keys=PUBLIC_ROW_KEYS, forbidden_row_keys=("image_path",))
        self.assertEqual(rep["total"], 1)

    def test_statistics_route_returns_html_page(self):
        self.add_scan(title="Hóa Học 11", bin_code="PASS", latency_ms=90)
        resp = self.client.get("/statistics")
        self.assertEqual(resp.status_code, 200)
        ctype = str(resp.headers.get("Content-Type") or "").lower()
        self.assertIn("text/html", ctype)
        self.assertNotIn("application/json", ctype)

        page = resp.get_data(as_text=True)
        page_lower = page.lower()
        self.assertTrue(("<!doctype html" in page_lower) or ("<html" in page_lower))

        # Rendered Vietnamese heading.
        headings = re.findall(r"<h[1-3][^>]*>(.*?)</h[1-3]>", page, flags=re.S | re.I)
        self.assertTrue(headings, "trang thống kê phải có tiêu đề <h1>/<h2>/<h3>")
        heading_text = re.sub(r"<[^>]+>", " ", " ".join(headings))
        self.assertTrue(_VI_DIACRITICS.search(heading_text), "tiêu đề phải là tiếng Việt có dấu")

        # Filters for the shared query parameters.
        for field in ("start", "end", "period"):
            self.assertIn(field, page_lower, f"trang thống kê phải có bộ lọc '{field}'")
        self.assertTrue(
            re.search(r'name=["\'](q|bin|bin_filter|keyword)["\']', page, flags=re.I),
            "trang thống kê phải có ô lọc từ khóa / ngăn",
        )

        # Export links for every supported format.
        for fmt in ("csv", "xlsx", "pdf"):
            self.assertIn(f"/api/export/statistics.{fmt}", page)

        # Client-side behaviour is wired through a script.
        self.assertIn("<script", page_lower)

    def test_date_filter_is_inclusive_on_both_ends(self):
        self.add_scan(title="Ngoài trước", bin_code="PASS", scanned_at="2026-01-31 23:59:59")
        self.add_scan(title="Biên đầu", bin_code="PASS", scanned_at="2026-02-01 00:00:00")
        self.add_scan(title="Biên cuối", bin_code="PASS", scanned_at="2026-02-28 23:59:59")
        self.add_scan(title="Ngoài sau", bin_code="PASS", scanned_at="2026-03-01 00:00:00")

        rep = self.report(period="day", start="2026-02-01", end="2026-02-28")
        self.assertEqual(rep["total"], 2)
        titles = {row["title"] for row in rep["rows"]}
        self.assertIn("Biên đầu", titles)
        self.assertIn("Biên cuối", titles)

        # A blank range means "all time".
        self.assertEqual(self.report(period="day")["total"], 4)

    def test_title_search_filters_rows(self):
        self.add_scan(title="Toán 10 tập 1", bin_code="PASS")
        self.add_scan(title="Ngữ Văn 11 tập 2", bin_code="1R")

        rep = self.report(period="day", q="Toán")
        self.assertEqual(rep["total"], 1)
        # Strict title check: the report must surface the exact OCR title.
        self.assertEqual(rep["rows"][0]["title"], "Toán 10 tập 1")

        empty = self.report(period="day", q="Không tồn tại")
        self.assertEqual(empty["total"], 0)
        self.assertEqual(empty["rows"], [])

    def test_bin_filter_filters_rows(self):
        self.add_scan(title="A", bin_code="PASS")
        self.add_scan(title="B", bin_code="1R")
        self.add_scan(title="C", bin_code="1R")

        rep = self.report(period="day", bin_filter="1R")
        self.assertEqual(rep["total"], 2)
        self.assertTrue(all(row["bin"] == "1R" for row in rep["rows"]))

    def test_pagination_reports_pages_and_slices_rows(self):
        for i in range(5):
            self.add_scan(title=f"Sách {i}", bin_code="PASS",
                          scanned_at=f"2026-04-0{i + 1} 08:00:00")

        first = self.report(period="day", page=1, per_page=2)
        self.assertEqual(first["total"], 5)
        self.assertEqual(first["page"], 1)
        self.assertEqual(first["pages"], math.ceil(5 / 2))
        self.assertEqual(len(first["rows"]), 2)

        second = self.report(period="day", page=2, per_page=2)
        self.assertEqual(second["page"], 2)
        self.assertEqual(len(second["rows"]), 2)
        first_ids = {row["id"] for row in first["rows"]}
        second_ids = {row["id"] for row in second["rows"]}
        self.assertFalse(first_ids & second_ids, "các trang phải trả về các dòng khác nhau")

    def test_export_matches_seeded_rows_in_every_format(self):
        self.add_scan(title="Toán 10 tập 1", bin_code="PASS", via="Fast-Rule", latency_ms=100)
        self.add_scan(title="Ngữ Văn 11", bin_code="1R", via="Gemini", latency_ms=250)

        # --- CSV: a summary block plus the detail rows. ---
        csv_resp = self.client.get("/api/export/statistics.csv")
        self.assertEqual(csv_resp.status_code, 200)
        csv_bytes = csv_resp.get_data()
        self.assertTrue(csv_bytes)
        csv_text = csv_bytes.decode("utf-8-sig", errors="replace")
        self.assertIn("Toán 10 tập 1", csv_text)
        self.assertIn("Ngữ Văn 11", csv_text)
        self.assertTrue(
            re.search(r"(tổng|total|summary|cộng)", csv_text, flags=re.I),
            "CSV phải kèm phần tổng hợp (summary) chứ không chỉ bảng chi tiết",
        )

        # --- XLSX: read the real worksheet, not just the zip signature. ---
        xlsx_resp = self.client.get("/api/export/statistics.xlsx")
        self.assertEqual(xlsx_resp.status_code, 200)
        xlsx_bytes = xlsx_resp.get_data()
        self.assertTrue(xlsx_bytes.startswith(EXPORT_MAGIC["xlsx"]))
        sheets = _xlsx_sheet_text(xlsx_bytes)
        self.assertTrue(sheets, "XLSX phải chứa ít nhất một worksheet")
        history_text = " ".join(sheets.values())
        self.assertIn("Toán 10 tập 1", history_text)
        self.assertIn("Ngữ Văn 11", history_text)

        # --- PDF: normalise NBSP before matching the embedded text. ---
        pdf_resp = self.client.get("/api/export/statistics.pdf")
        self.assertEqual(pdf_resp.status_code, 200)
        pdf_bytes = pdf_resp.get_data()
        self.assertTrue(pdf_bytes.startswith(EXPORT_MAGIC["pdf"]))
        pdf_text = _pdf_text(pdf_bytes)
        self.assertIn("Toán 10 tập 1", pdf_text)
        self.assertIn("Ngữ Văn 11", pdf_text)

    def test_export_ignores_pagination_but_honours_filters(self):
        for i in range(5):
            self.add_scan(title=f"Mục {i}", bin_code="PASS",
                          scanned_at=f"2026-05-0{i + 1} 08:00:00")

        # Even when only one page is requested, the export spans all matching rows.
        resp = self.client.get("/api/export/statistics.csv", query_string={"page": 1, "per_page": 2})
        self.assertEqual(resp.status_code, 200)
        text = resp.get_data().decode("utf-8-sig", errors="replace")
        for i in range(5):
            self.assertIn(f"Mục {i}", text)

        # And it still respects a title filter.
        filtered = station_stats.export_bytes(self.db, "csv", q="Mục 3")
        self.assertIsInstance(filtered, (bytes, bytearray))
        filtered_text = bytes(filtered).decode("utf-8-sig", errors="replace")
        self.assertIn("Mục 3", filtered_text)
        self.assertNotIn("Mục 1", filtered_text)

    def test_export_bytes_returns_bytes_for_supported_formats(self):
        self.add_scan(title="Sách xuất", bin_code="PASS")
        for fmt in ("csv", "xlsx", "pdf"):
            data = station_stats.export_bytes(self.db, fmt)
            self.assertIsInstance(data, (bytes, bytearray), f"{fmt} phải trả về bytes")
            self.assertTrue(data)

    def test_lan_export_requires_pin_for_lan_clients(self):
        lan = {"REMOTE_ADDR": "10.20.30.40"}
        self.add_scan(title="Sách LAN", bin_code="PASS")

        # The export surfaces carry the full scan history -> LAN clients are blocked
        # while no admin PIN is configured.
        for path in (
            "/api/export/statistics.csv",
            "/api/export/statistics.xlsx",
            "/api/export/statistics.pdf",
        ):
            denied = self.client.get(path, environ_base=lan)
            self.assertEqual(denied.status_code, 403, f"{path} phải chặn LAN khi chưa đặt PIN")

        # Loopback (the local operator) keeps full access.
        self.assertEqual(self.client.get("/api/statistics").status_code, 200)
        self.assertEqual(self.client.get("/api/export/statistics.csv").status_code, 200)

    def test_unsafe_image_path_is_omitted_not_leaked(self):
        outside = os.path.join(self.tmpdir, "private", "top_secret_cover.jpg")
        traversal = "..\\..\\windows\\system32\\config\\sam.jpg"
        self.add_scan(title="Ảnh ngoài thư mục scans", bin_code="PASS", image_path=outside)
        self.add_scan(title="Ảnh duyệt ngược", bin_code="PASS", image_path=traversal)

        resp = self.client.get("/api/statistics")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)

        self.assertNotIn(outside, body)
        self.assertNotIn(outside.replace("\\", "/"), body)
        self.assertNotIn(traversal, body)
        self.assertNotIn(traversal.replace("\\", "/"), body)
        self.assertNotIn(self.tmpdir, body)

        rep = self._extract(resp.get_json())
        for row in rep["rows"]:
            # Public rows never expose image_path; image_url is a safe relative path.
            self.assertNotIn("image_path", row)
            image_url = str(row.get("image_url") or "")
            self.assertFalse(os.path.isabs(image_url), "image_url không được là đường dẫn tuyệt đối")
            self.assertNotIn("..", image_url, "image_url không được chứa đường dẫn duyệt ngược")
            self.assertNotIn(self.tmpdir, image_url)

    def test_report_reflects_scan_written_by_separate_connection(self):
        self.add_scan(title="Trước khi chèn ngoài", bin_code="PASS")
        baseline = self.report(period="day")["total"]

        # A second, independent SQLite connection (WAL) writes a scan behind the
        # LibraryDB object; the report must read live data, never a stale cache.
        external = sqlite3.connect(self.db_path, timeout=10.0)
        try:
            external.execute(
                "INSERT INTO scans(scan_uid, scanned_at, ocr_text, bin, via, latency_ms, verified) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "external-" + uuid.uuid4().hex,
                    datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "Sách chèn từ kết nối ngoài",
                    "PASS",
                    "Fast-Rule",
                    140,
                    0,
                ),
            )
            external.commit()
        finally:
            external.close()

        rep = self.report(period="day")
        self.assertEqual(rep["total"], baseline + 1)
        self.assertIn("Sách chèn từ kết nối ngoài", {row["title"] for row in rep["rows"]})

        api_rep = self._extract(self.client.get("/api/statistics").get_json())
        self.assertEqual(api_rep["total"], baseline + 1)

    def test_timeline_is_chronological_mapping(self):
        self.add_scan(title="D1", bin_code="PASS", scanned_at="2026-06-01 08:00:00")
        self.add_scan(title="D2", bin_code="PASS", scanned_at="2026-06-02 08:00:00")
        self.add_scan(title="D3", bin_code="PASS", scanned_at="2026-06-03 08:00:00")

        rep = self.report(period="day")
        self.assertIsInstance(rep["timeline"], dict)
        self.assertTrue(rep["timeline"])

        keys = [str(k) for k in rep["timeline"].keys()]
        if all(re.match(r"^\d{4}-\d{2}", key) for key in keys):
            self.assertEqual(keys, sorted(keys), "timeline phải được sắp xếp theo thời gian")

    def test_period_accepts_all_supported_granularities(self):
        self.add_scan(title="Nhịp thời gian", bin_code="PASS")
        for period in ("hour", "day", "week", "month"):
            rep = self.report(period=period)
            for key in REQUIRED_KEYS:
                self.assertIn(key, rep, f"thiếu khóa '{key}' khi period={period}")
            self.assertIsInstance(rep["total"], int)


if __name__ == "__main__":
    unittest.main(verbosity=2)
