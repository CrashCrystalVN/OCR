# -*- coding: utf-8 -*-
"""Route parity regression test: verifies all 89 Flask routes & HTTP methods stay intact."""

from __future__ import annotations

import os
import tempfile
import unittest

from booksort.library.db import LibraryDB
from booksort.web.server_app import create_app

EXPECTED_ROUTES: list[tuple[str, tuple[str, ...]]] = [
    ("/", ("GET",)),
    ("/admin", ("GET",)),
    ("/api/admin/login", ("POST",)),
    ("/api/admin/logout", ("POST",)),
    ("/api/book-search", ("GET",)),
    ("/api/books", ("GET",)),
    ("/api/books", ("POST",)),
    ("/api/books/<int:book_id>", ("DELETE",)),
    ("/api/books/<int:book_id>", ("GET",)),
    ("/api/books/<int:book_id>", ("PUT",)),
    ("/api/books/import-from-scans", ("POST",)),
    ("/api/books/lookup", ("POST",)),
    ("/api/config/mode", ("PUT",)),
    ("/api/dashboard", ("GET",)),
    ("/api/db/backup", ("POST",)),
    ("/api/db/backup/<path:filename>", ("GET",)),
    ("/api/db/schema", ("GET",)),
    ("/api/db/sync", ("POST",)),
    ("/api/digitize/batch", ("GET",)),
    ("/api/digitize/batch/settings", ("POST",)),
    ("/api/digitize/batch/upload_pdf", ("POST",)),
    ("/api/digitize/batch/upload_voucher", ("POST",)),
    ("/api/digitize/scan_image", ("POST",)),
    ("/api/events", ("GET",)),
    ("/api/export/allocations.csv", ("GET",)),
    ("/api/export/books.csv", ("GET",)),
    ("/api/export/inventory.csv", ("GET",)),
    ("/api/export/loans.csv", ("GET",)),
    ("/api/export/marc21.mrk", ("GET",)),
    ("/api/export/scans.csv", ("GET",)),
    ("/api/export/slims.csv", ("GET",)),
    ("/api/export/slims.xlsx", ("GET",)),
    ("/api/export/slims_invoice.xlsx", ("GET",)),
    ("/api/export/slims_report_19_rows.xlsx", ("GET",)),
    ("/api/export/spine_labels.pdf", ("GET",)),
    ("/api/export/statistics.<fmt>", ("GET",)),
    ("/api/firebase/sync", ("POST",)),
    ("/api/health", ("GET",)),
    ("/api/inventory", ("GET",)),
    ("/api/inventory", ("PUT",)),
    ("/api/judge/live", ("GET",)),
    ("/api/learned", ("GET",)),
    ("/api/learned/<int:pattern_id>", ("DELETE",)),
    ("/api/learned/seed-cover", ("POST",)),
    ("/api/loans", ("GET",)),
    ("/api/loans", ("POST",)),
    ("/api/loans/<int:loan_id>/capture-conveyor-camera", ("POST",)),
    ("/api/loans/<int:loan_id>/compare-return", ("POST",)),
    ("/api/loans/<int:loan_id>/return", ("POST",)),
    ("/api/loans/available-items", ("GET",)),
    ("/api/loans/borrow-photo", ("POST",)),
    ("/api/loans/dashboard", ("GET",)),
    ("/api/loans/quick_scan", ("POST",)),
    ("/api/public/catalog", ("GET",)),
    ("/api/public/cover-lookup", ("GET",)),
    ("/api/public/suggest", ("GET",)),
    ("/api/rfid/latest", ("GET",)),
    ("/api/rfid/tags", ("GET",)),
    ("/api/rfid/tags", ("POST",)),
    ("/api/rfid/tags/<uid>", ("DELETE",)),
    ("/api/rfid/tags/<uid>", ("GET",)),
    ("/api/scans", ("GET",)),
    ("/api/scans/<int:scan_id>", ("DELETE",)),
    ("/api/scans/<int:scan_id>", ("GET",)),
    ("/api/scans/<int:scan_id>", ("PATCH",)),
    ("/api/scans/<int:scan_id>/enrich", ("POST",)),
    ("/api/scans/<int:scan_id>/metadata", ("PUT",)),
    ("/api/scans/<int:scan_id>/save-book", ("POST",)),
    ("/api/shelf_locate", ("GET",)),
    ("/api/slims/lookup_dktq", ("GET",)),
    ("/api/slims/lookup_price", ("GET",)),
    ("/api/slims/parse_invoice", ("POST",)),
    ("/api/slims/save_record", ("POST",)),
    ("/api/slims/standard_13_bins", ("GET",)),
    ("/api/slims/standard_19_rows", ("GET",)),
    ("/api/slims_bg_status", ("GET",)),
    ("/api/statistics", ("GET",)),
    ("/api/telemetry", ("GET",)),
    ("/api/web-ui-mode", ("GET",)),
    ("/api/web-ui-mode", ("PUT",)),
    ("/index.html", ("GET",)),
    ("/judge", ("GET",)),
    ("/live", ("GET",)),
    ("/public", ("GET",)),
    ("/scans/<path:filename>", ("GET",)),
    ("/seed-covers/<path:filename>", ("GET",)),
    ("/statistics", ("GET",)),
    ("/stats", ("GET",)),
    ("/user", ("GET",)),
]


class TestWebRouteParity(unittest.TestCase):
    def test_all_89_routes_and_methods_match(self):
        with tempfile.TemporaryDirectory() as td:
            db = LibraryDB(os.path.join(td, "parity.db"), td)
            try:
                app = create_app(db=db)
                actual = sorted(
                    (r.rule, tuple(sorted(m for m in r.methods if m not in ("HEAD", "OPTIONS"))))
                    for r in app.url_map.iter_rules()
                    if r.endpoint != "static"
                )
                self.assertEqual(len(actual), 89)
                self.assertEqual(actual, EXPECTED_ROUTES)
            finally:
                db.close()

    def test_waitress_server_factory_smoke(self):
        from booksort.web.server import create_wsgi_server, shutdown_server

        with tempfile.TemporaryDirectory() as td:
            db = LibraryDB(os.path.join(td, "w.db"), td)
            try:
                app = create_app(db=db)
                srv, backend = create_wsgi_server("127.0.0.1", 0, app, threads=4)
                try:
                    self.assertEqual(backend, "waitress")
                finally:
                    shutdown_server(srv)
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
