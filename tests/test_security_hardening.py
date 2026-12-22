# -*- coding: utf-8 -*-
"""Kiểm thử bảo mật web, khóa liên tiến trình, FTS trigger, Drive sync và an toàn firmware."""

import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from booksort.web import server_app as dash
from booksort.data import drive_cache_sync as dsync
from booksort.vision import gemini_vision as gv
from booksort.library import db as ldb
from booksort.core.io_utils import atomic_write_json, file_lock


class TestDashboardSecurity(unittest.TestCase):
    def _new_app(self, td, pin=""):
        db = ldb.LibraryDB(db_path=os.path.join(td, "lib.db"), base_dir=td)
        if pin:
            gv.save_app_config(os.path.join(td, "config.json"), {"admin_pin": pin})
        app = dash.create_app(db)
        return db, app

    def test_sensitive_pii_endpoints_require_pin_and_login_cookie(self):
        with tempfile.TemporaryDirectory() as td:
            db, app = self._new_app(td, pin="2468")
            try:
                sc_dir = os.path.join(td, "scans")
                os.makedirs(sc_dir, exist_ok=True)
                with open(os.path.join(sc_dir, "borrow_upload_1.jpg"), "wb") as fh:
                    fh.write(b"\xff\xd8\xff\xe0demo")
                client = app.test_client()
                for path in (
                    "/api/rfid/latest", "/api/rfid/tags", "/api/books", "/api/inventory", "/api/events",
                    "/api/book-search?q=toan", "/api/slims/standard_13_bins", "/api/digitize/batch",
                ):
                    self.assertEqual(client.get(path).status_code, 401, path)
                self.assertEqual(client.get("/api/public/catalog").status_code, 200)
                self.assertEqual(client.get("/api/public/cover-lookup?title=Toan%2010").status_code, 200)
                self.assertEqual(client.get("/scans/borrow_upload_1.jpg").status_code, 401)

                # Đăng nhập: cookie HttpOnly session token, không phải PIN gốc
                r_login = client.post("/api/admin/login", json={"pin": "2468"})
                self.assertEqual(r_login.status_code, 200)
                set_cookie = r_login.headers.get("Set-Cookie", "")
                self.assertIn("HttpOnly", set_cookie)
                self.assertIn("SameSite=Strict", set_cookie)
                ck = client.get_cookie("booksort_pin")
                self.assertIsNotNone(ck)
                self.assertNotEqual(ck.value, "2468")

                self.assertEqual(client.get("/api/books").status_code, 200)
                r_img = client.get("/scans/borrow_upload_1.jpg")
                self.assertEqual(r_img.status_code, 200)
                r_img.close()

                # Ghi bằng cookie phải kèm X-Requested-With + Origin hợp lệ (chống CSRF)
                self.assertEqual(client.post("/api/books", json={"title": "Sách A"}).status_code, 403)
                self.assertEqual(
                    client.post("/api/books", json={"title": "Sách A"}, headers={"X-Requested-With": "BookSortAI", "Origin": "http://evil.example"}).status_code,
                    403,
                )
                ok = client.post("/api/books", json={"title": "Sách A"}, headers={"X-Requested-With": "BookSortAI", "Origin": "http://localhost"})
                self.assertEqual(ok.status_code, 201)

                # PIN header vẫn hoạt động cho API client và không cần CSRF header
                api_client = app.test_client()
                self.assertEqual(
                    api_client.post("/api/books", json={"title": "Sách B"}, headers={"X-Admin-Pin": "2468"}).status_code,
                    201,
                )
                self.assertEqual(
                    api_client.get("/api/export/books.csv", headers={"X-Admin-Pin": "2468"}).status_code,
                    200,
                )
                self.assertEqual(
                    api_client.get("/api/slims/standard_13_bins", headers={"X-Admin-Pin": "2468"}).status_code,
                    200,
                )

                # Logout thu hồi session
                self.assertEqual(client.post("/api/admin/logout", headers={"X-Requested-With": "BookSortAI"}).status_code, 200)
                self.assertEqual(client.get("/api/books").status_code, 401)
            finally:
                db.close()

    def test_no_pin_blocks_lan_access_but_allows_loopback(self):
        with tempfile.TemporaryDirectory() as td:
            db, app = self._new_app(td, pin="")
            try:
                client = app.test_client()
                lan = {"REMOTE_ADDR": "192.168.1.50"}
                self.assertEqual(client.get("/api/books", environ_base=lan).status_code, 403)
                self.assertEqual(client.post("/api/books", json={"title": "X"}, environ_base=lan).status_code, 403)
                self.assertEqual(client.get("/api/books").status_code, 200)
            finally:
                db.close()

    def test_origin_and_host_rebinding_protection_without_and_with_pin(self):
        with tempfile.TemporaryDirectory() as td:
            db, app = self._new_app(td, pin="")
            try:
                client = app.test_client()
                # Cross-origin / null / cross-site writes blocked even when no PIN is configured
                self.assertEqual(
                    client.post("/api/digitize/scan_image", json={}, headers={"Origin": "https://evil.example"}).status_code,
                    403,
                )
                self.assertEqual(
                    client.post("/api/db/backup", headers={"Origin": "https://evil.example"}).status_code,
                    403,
                )
                self.assertEqual(
                    client.post("/api/db/backup", headers={"Origin": "null"}).status_code,
                    403,
                )
                self.assertEqual(
                    client.post("/api/db/backup", headers={"Sec-Fetch-Site": "cross-site"}).status_code,
                    403,
                )
                backups_dir = os.path.join(td, "backups")
                self.assertFalse(os.path.isdir(backups_dir) and os.listdir(backups_dir))

                # DNS rebinding / foreign Host blocked even on loopback without PIN
                for bad_host in ("evil.example", "evil.example:8080", "127.0.0.1.evil.example:8080", "192.168.1.50:8080", "[::1]@evil.example"):
                    self.assertEqual(
                        client.get("/api/books", headers={"Host": bad_host}).status_code,
                        403,
                        bad_host,
                    )
                self.assertEqual(client.get("/api/public/catalog", headers={"Host": "evil.example"}).status_code, 403)

                # Legitimate loopback Host + matching Origin still work
                self.assertEqual(client.get("/api/books", headers={"Host": "127.0.0.1:8080"}).status_code, 200)
                self.assertEqual(
                    client.post(
                        "/api/db/backup",
                        headers={"Host": "127.0.0.1:8080", "Origin": "http://127.0.0.1:8080"},
                    ).status_code,
                    201,
                )
            finally:
                db.close()

        with tempfile.TemporaryDirectory() as td:
            db, app = self._new_app(td, pin="2468")
            try:
                client = app.test_client()
                hdr = {"X-Admin-Pin": "2468"}
                # With PIN set, raw LAN IP literals work, unknown domain names stay blocked
                self.assertEqual(client.get("/api/books", headers={**hdr, "Host": "192.168.1.50:8080"}).status_code, 200)
                self.assertEqual(client.get("/api/books", headers={**hdr, "Host": "rebind.evil.example:8080"}).status_code, 403)
                # Explicit reverse-proxy domain works when configured via BOOKSORT_ALLOWED_HOSTS
                with patch.dict(os.environ, {"BOOKSORT_ALLOWED_HOSTS": "library.local"}, clear=False):
                    self.assertEqual(client.get("/api/books", headers={**hdr, "Host": "library.local"}).status_code, 200)
                    self.assertEqual(client.get("/api/books", headers={**hdr, "Host": "other.local"}).status_code, 403)
            finally:
                db.close()

    def test_scan_auth_rate_limit_and_judge_image_whitelist(self):
        with tempfile.TemporaryDirectory() as td:
            db, app = self._new_app(td, pin="2468")
            try:
                sc_dir = os.path.join(td, "scans")
                os.makedirs(sc_dir, exist_ok=True)
                with open(os.path.join(sc_dir, "judge_scan_1.jpg"), "wb") as fh:
                    fh.write(b"\xff\xd8\xff\xe0judge")
                db.record_scan({"scan_uid": "s1", "ocr_text": "Sach Judge", "bin": "1R", "image_path": "scans/judge_scan_1.jpg"})
                client = app.test_client()
                # Ảnh scan thuộc payload Judge gần đây được xem công khai khi bật PIN
                r_pub = client.get("/scans/judge_scan_1.jpg")
                self.assertEqual(r_pub.status_code, 200)
                r_pub.close()
                # Tên file không công khai trả 401 (không lộ tồn tại qua 404)
                self.assertEqual(client.get("/scans/private_missing_xyz.jpg").status_code, 401)
                # Thử PIN sai qua header trên /scans phải bị rate-limit như các API khác
                for _ in range(8):
                    rr = client.get("/scans/judge_scan_1.jpg", headers={"X-Admin-Pin": "0000"})
                    self.assertEqual(rr.status_code, 401)
                    rr.close()
                r_lim = client.get("/scans/judge_scan_1.jpg", headers={"X-Admin-Pin": "0000"})
                self.assertEqual(r_lim.status_code, 429)
                r_lim.close()
            finally:
                db.close()

    def test_cover_lookup_get_has_no_side_effect(self):
        with tempfile.TemporaryDirectory() as td:
            db, app = self._new_app(td, pin="")
            try:
                sc = db.record_scan({"ocr_text": "Doraemon Tap 1", "bin": "PASS"})
                client = app.test_client()
                with patch.object(dash, "_lookup_official_cover_online", return_value=("https://example.com/cover.jpg", False)):
                    r = client.get(f"/api/public/cover-lookup?title=Doraemon+Tap+1&scan_id={sc['id']}")
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.get_json()["cover_url"], "https://example.com/cover.jpg")
                with db.transaction() as conn:
                    meta = json.loads(conn.execute("SELECT metadata_json FROM scans WHERE id=?", (sc["id"],)).fetchone()["metadata_json"] or "{}")
                self.assertNotIn("thumbnail", meta)
            finally:
                db.close()

    def test_cover_url_safety_blocks_private_and_internal_hosts(self):
        for bad in (
            "http://127.0.0.1/x.jpg", "http://localhost/x.jpg", "http://192.168.1.2/x.jpg",
            "http://172.16.0.1/x.jpg", "http://[::1]/x.jpg", "http://0.0.0.0/x.jpg",
            "http://[::ffff:127.0.0.1]/x.jpg", "http://2130706433/x.jpg", "http://127.1/x.jpg",
            "http://0x7f000001/x.jpg", "http://169.254.169.254/latest/meta-data", "file:///etc/passwd",
        ):
            self.assertEqual(dash._safe_cover_url(bad), "", bad)
        fake_public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.190.46", 0))]
        with patch("socket.getaddrinfo", return_value=fake_public):
            self.assertEqual(
                dash._safe_cover_url("http://books.google.com/books/content?id=1"),
                "https://books.google.com/books/content?id=1",
            )
            self.assertEqual(
                dash._safe_cover_url("https://salt.tikicdn.com/cache/w1200/x.jpg"),
                "https://salt.tikicdn.com/cache/w1200/x.jpg",
            )
        with patch("socket.getaddrinfo", side_effect=socket.gaierror("DNS fail")):
            self.assertEqual(dash._safe_cover_url("https://books.google.com/books/content?id=1"), "")

    def test_web_templates_escape_dynamic_html_and_offline_chart(self):
        web_root = os.path.join(ROOT, "web_templates")
        for name in ("index.html", "index_classic.html"):
            with open(os.path.join(web_root, name), "r", encoding="utf-8") as fh:
                html = fh.read()
            self.assertIn("esc(s.image_url)", html, name)
            self.assertIn("esc(coverUrl)", html, name)
            self.assertIn("pickM6Class(this.dataset.cls)", html, name)
            self.assertIn("fillRfidCardForm(this.dataset.uid", html, name)
            self.assertIn("typeof Chart", html, name)
            self.assertIn("authBlocked", html, name)
            for mode_key in ("mode1", "mode2", "mode3", "mode4", "mode5", "mode6"):
                self.assertIn(f'data-mode="{mode_key}"', html, name)
            self.assertNotRegex(html, r"""on(?:click|change|input|submit)="[^"]*'\$\{""", name)
        with open(os.path.join(web_root, "public.html"), "r", encoding="utf-8") as fh:
            pub = fh.read()
        self.assertNotIn("Còn ' + it.available_copies", pub)
        self.assertNotRegex(pub, r'<td class="mono">\$\{r\.g10\}</td>')

    def test_operation_mode_save_keeps_secrets_out_of_config(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_p = os.path.join(td, "config.json")
            gv.save_app_config(cfg_p, {"gemini_api_key": "AIzaSecret123", "operation_mode": "conveyor"})
            db, app = self._new_app(td, pin="")
            try:
                r = app.test_client().post("/api/digitize/batch/settings", json={"operation_mode": "desk_scan"})
                self.assertEqual(r.status_code, 200)
                with open(cfg_p, "r", encoding="utf-8") as fh:
                    raw_cfg = fh.read()
                self.assertIn("desk_scan", raw_cfg)
                self.assertNotIn("AIzaSecret123", raw_cfg)
                with open(os.path.join(td, "secrets.local.json"), "r", encoding="utf-8") as fh:
                    sec_cfg = json.load(fh)
                self.assertEqual(sec_cfg.get("gemini_api_key"), "AIzaSecret123")
            finally:
                db.close()

    def test_security_headers_and_event_limit_clamp(self):
        with tempfile.TemporaryDirectory() as td:
            db, app = self._new_app(td, pin="")
            try:
                client = app.test_client()
                r = client.get("/admin")
                self.assertEqual(r.status_code, 200)
                self.assertIn("default-src 'self'", r.headers.get("Content-Security-Policy", ""))
                self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
                self.assertEqual(r.headers.get("Referrer-Policy"), "no-referrer")
                for i in range(8):
                    db.log_event("INFO", "TEST", "EVT", f"event {i}")
                r_ev = client.get("/api/events?limit=-1")
                self.assertEqual(r_ev.status_code, 200)
                self.assertLessEqual(len(r_ev.get_json()["items"]), 1000)
                self.assertGreaterEqual(len(r_ev.get_json()["items"]), 5)
            finally:
                db.close()


class TestDataIntegrity(unittest.TestCase):
    def test_json_file_lock_is_serial_and_atomic(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "state.json")
            order = []
            def worker(name):
                with file_lock(path):
                    order.append(name + "-in")
                    time.sleep(0.05)
                    order.append(name + "-out")
            t1 = threading.Thread(target=worker, args=("A",))
            t2 = threading.Thread(target=worker, args=("B",))
            t1.start(); t2.start(); t1.join(2); t2.join(2)
            self.assertEqual(len(order), 4)
            self.assertNotEqual(order[1], order[2], "Khóa phải ngăn 2 luồng vào vùng găng cùng lúc")
            self.assertTrue(atomic_write_json(path, {"ok": True, "n": 2}, indent=2))
            with open(path, "r", encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), {"ok": True, "n": 2})

    def test_fts_triggers_sync_on_raw_sql_update_and_delete(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(db_path=os.path.join(td, "lib.db"), base_dir=td)
            try:
                b = db.create_book({"title": "Sách Cũ", "author": "Lương Duyên Bình"})
                # Kết nối sqlite3 thuần bên ngoài (không đăng ký UDF) phải ghi/xóa được bình thường
                conn = sqlite3.connect(db.db_path)
                conn.row_factory = sqlite3.Row
                conn.execute("UPDATE books SET title = ? WHERE id = ?", ("Sách Mới", b["id"]))
                conn.commit()
                row = conn.execute("SELECT title, normalized_title FROM books_fts WHERE book_id = ?", (b["id"],)).fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row["title"], "Sách Mới")
                self.assertEqual(row["normalized_title"], "sách mới")
                conn.execute("DELETE FROM books WHERE id = ?", (b["id"],))
                conn.commit()
                self.assertIsNone(conn.execute("SELECT 1 FROM books_fts WHERE book_id = ?", (b["id"],)).fetchone())
                conn.close()
            finally:
                db.close()

    def test_firebase_cloud_loan_payload_masks_pii(self):
        from booksort.data import firebase_sync as fbs
        masked = fbs._mask_loan_pii({
            "id": 1, "borrower_name": "Nguyễn Văn An", "borrower_code": "HS001",
            "borrower_class": "10A1", "borrower_phone": "0901234567",
            "borrower_rfid_uid": "A1B2C3D4", "notes": "Học sinh mượn bù",
            "borrow_image": "scans/borrow_secret.jpg", "return_image": "scans/return_secret.jpg",
            "compare_image": "scans/compare_secret.jpg", "book_id": 5,
        })
        self.assertEqual(masked["id"], 1)
        self.assertEqual(masked["book_id"], 5)
        self.assertEqual(masked["borrower_code"], "***")
        self.assertEqual(masked["borrower_class"], "***")
        self.assertEqual(masked["borrower_phone"], "***")
        self.assertEqual(masked["borrower_rfid_uid"], "***")
        self.assertEqual(masked["notes"], "")
        self.assertEqual(masked["borrow_image"], "")
        self.assertEqual(masked["return_image"], "")
        self.assertEqual(masked["compare_image"], "")
        self.assertNotIn("Nguyễn Văn An", masked["borrower_name"])
        self.assertTrue(masked["borrower_name"].endswith("***"))

    def test_sync_to_firestore_batches_writes_and_masks_loans(self):
        from booksort.data import firebase_sync as fbs
        from types import SimpleNamespace

        db = SimpleNamespace(
            get_public_catalog=lambda: {
                "stats": {"total_titles": 1, "total_copies": 1, "available_copies": 1, "subjects_count": 1},
                "inventory": [{"row": "10", "col": "A", "count": 1}],
                "items": [{"uid": "u1", "title": "Toán 10", "cover_image": "scans/cover.jpg"}],
            },
            list_books=lambda per_page=200, page=1: {"items": ([{"id": 7, "title": "Toán 10"}] if page == 1 else [])},
            list_loans=lambda *, limit: [{
                "id": 9, "book_id": 7, "borrower_name": "Nguyễn Văn An",
                "borrower_rfid_uid": "RFID123", "notes": "Ghi chú", "borrow_image": "scans/borrow.jpg",
            }],
        )
        patch_resp = SimpleNamespace(status_code=200, text="")
        post_calls = []

        def fake_post(url, headers=None, json=None, timeout=None):
            post_calls.append((url, json))
            return SimpleNamespace(
                status_code=200,
                text="",
                json=lambda: {"writeResults": [{}] * len((json or {}).get("writes", []))},
            )

        with patch.object(fbs, "_get_firebase_cli_access_token", return_value="tok"), \
                patch.object(fbs.requests, "patch", return_value=patch_resp), \
                patch.object(fbs.requests, "post", side_effect=fake_post):
            res = fbs.sync_to_firestore(db=db, project_id="proj-test")

        self.assertTrue(res["ok"])
        self.assertEqual(len(post_calls), 1)
        self.assertTrue(post_calls[0][0].endswith(":batchWrite"))
        writes = post_calls[0][1]["writes"]
        self.assertEqual(len(writes), 4)
        names = [w["update"]["name"] for w in writes]
        self.assertTrue(any(n.endswith("/library_meta/inventory") for n in names))
        self.assertTrue(any(n.endswith("/public_catalog/u1") for n in names))
        self.assertTrue(any(n.endswith("/books/book_7") for n in names))
        self.assertTrue(any(n.endswith("/loans/loan_9") for n in names))
        loan_write = next(w for w in writes if w["update"]["name"].endswith("/loans/loan_9"))
        loan_fields = loan_write["update"]["fields"]
        self.assertNotIn("Nguyễn Văn An", str(loan_fields))
        self.assertNotIn("RFID123", str(loan_fields))
        self.assertEqual(res["synced_docs"], 5)

    def test_drive_db_update_failure_keeps_local_image(self):
        class _Clock:
            def __init__(self, t=100.0): self.t = t
            def __call__(self): return self.t
            def advance(self, dt): self.t += dt
        class _Resp:
            def __init__(self, code, data): self.status_code = code; self._data = data
            def json(self): return self._data

        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(os.path.join(td, "lib.db"), base_dir=td)
            try:
                scans_dir = os.path.join(td, "scans")
                os.makedirs(scans_dir, exist_ok=True)
                img_path = os.path.join(scans_dir, "20261125_173000_001.jpg")
                with open(img_path, "wb") as f:
                    f.write(b"JPEG_DATA")
                db.record_scan({
                    "scan_uid": "s1", "scanned_at": "2026-11-25 17:30:00", "ocr_text": "Toán 10",
                    "bin": "1R", "via": "Fast-Rule", "ocr_conf": 0.9, "image_path": "scans/20261125_173000_001.jpg",
                })
                clk = _Clock()
                def fake_post(url, json=None, timeout=25, allow_redirects=True):
                    return _Resp(200, {"ok": True, "file_id": "DRV_1", "url": "https://drive/x", "meta_file_id": "M1"})
                up = dsync.DriveCacheUploader(
                    db_getter=lambda: db, scans_dir=scans_dir, enabled=True,
                    webhook_url="https://script.google.com/macros/s/demo/exec",
                    idle_delay_sec=0.0, delete_local=True, clock_fn=clk, post_fn=fake_post,
                )
                with patch.object(db, "update_scan_metadata", side_effect=RuntimeError("db down")):
                    with self.assertRaises(RuntimeError):
                        up.process_once()
                self.assertTrue(os.path.isfile(img_path), "Ảnh local phải còn nguyên khi cập nhật DB thất bại")
            finally:
                db.close()


class TestFirmwareAndProtocolSafety(unittest.TestCase):
    def test_serial_checksum_roundtrip_and_rejects_tampering(self):
        import importlib.util as _ilu
        _spec = _ilu.spec_from_file_location("esp32_protocol_test", os.path.join(ROOT, "src", "booksort", "hardware", "esp32_protocol.py"))
        _mod = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        decode_serial_cmd, encode_serial_cmd = _mod.decode_serial_cmd, _mod.encode_serial_cmd
        for cmd in ("PING", "STATUS", "CONV_ON", "SET_SPEED:120", "1R"):
            wire = encode_serial_cmd(cmd)
            ok, payload = decode_serial_cmd(wire)
            self.assertTrue(ok, wire)
            self.assertEqual(payload, cmd)
        wire = encode_serial_cmd("CONV_ON")
        tampered = wire[:-1] + ("0" if wire[-1] != "0" else "1")
        ok, _ = decode_serial_cmd(tampered)
        self.assertFalse(ok)
        self.assertFalse(decode_serial_cmd("CONV_ON")[0])

    def test_firmware_has_jam_stop_estop_heartbeat_and_checksum(self):
        with open(os.path.join(ROOT, "esp32_firmware", "hw_pins.h"), "r", encoding="utf-8") as f:
            pins = f.read()
        with open(os.path.join(ROOT, "esp32_firmware", "esp32_firmware.ino"), "r", encoding="utf-8") as f:
            ino = f.read()
        with open(os.path.join(ROOT, "src", "booksort", "hardware", "serial_mixin.py"), "r", encoding="utf-8") as f:
            mixin = f.read()
        with open(os.path.join(ROOT, "src", "booksort", "hardware", "servo_calibrator.py"), "r", encoding="utf-8") as f:
            calib = f.read()
        self.assertIn("PIN_ESTOP", pins)
        self.assertIn("pinMode(PIN_ESTOP, INPUT_PULLUP)", ino)
        self.assertIn("ERR:BAD_CHECKSUM", ino)
        self.assertIn("lastHostCmdMs", ino)
        self.assertIn("HOST_LINK_TIMEOUT_MS", ino)
        self.assertIn('triggerSafetyStop("JAM_TR1")', ino)
        self.assertIn('triggerSafetyStop("JAM_1R")', ino)
        self.assertIn('triggerSafetyStop("JAM_2R")', ino)
        self.assertIn('triggerSafetyStop("HOST_LINK_TIMEOUT")', ino)
        self.assertIn("triggerSafetyStop(", ino)
        self.assertIn('if (cmd == "RESET") {', ino)
        self.assertNotIn('if (cmd == "RESET" || cmd == "ESTOP")', ino)
        self.assertIn('triggerSafetyStop("ESTOP_CMD")', ino)
        self.assertIn("encode_serial_cmd", mixin)
        self.assertIn("_serial_heartbeat", mixin)
        self.assertIn("encode_serial_cmd", calib)
        self.assertIn("_heartbeat_thread", calib)

    def test_shared_csrf_include_used_by_templates(self):
        inc = os.path.join(ROOT, "web_templates", "_csrf_fetch.html")
        self.assertTrue(os.path.isfile(inc))
        for name in ("index.html", "index_classic.html", "judge.html", "public.html"):
            with open(os.path.join(ROOT, "web_templates", name), "r", encoding="utf-8") as fh:
                txt = fh.read()
            self.assertIn('{% include "_csrf_fetch.html" %}', txt, name)
            self.assertNotIn("__booksortFetchWrapped", txt, name)


if __name__ == "__main__":
    unittest.main()
