# -*- coding: utf-8 -*-
import json
import os
import tempfile
import unittest

from booksort.web import server_app as dash
from booksort.data import drive_cache_sync as dsync
from booksort.library import db as ldb


class _FakeClock:
    def __init__(self, start: float = 100.0):
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, sec: float):
        self.now += float(sec)


class _FakeResponse:
    def __init__(self, status_code: int = 200, body=None, text: str = ""):
        self.status_code = status_code
        self._body = body
        self.text = text

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class TestDriveCacheSync(unittest.TestCase):
    def _make_scan_image(self, scans_dir: str, name: str, payload: bytes = b"JPEG_FAKE_DATA_123456") -> str:
        os.makedirs(scans_dir, exist_ok=True)
        path = os.path.join(scans_dir, name)
        with open(path, "wb") as f:
            f.write(payload)
        return path

    def test_1_idle_debounce_10s_and_reset_on_new_scan(self):
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(os.path.join(td, "lib.db"))
            try:
                scans_dir = os.path.join(td, "scans")
                img_path = self._make_scan_image(scans_dir, "20261125_173000_001.jpg")
                db.record_scan({
                    "scan_uid": "s1",
                    "scanned_at": "2026-11-25 17:30:00",
                    "ocr_text": "Toán 10 Tập 1",
                    "bin": "1R",
                    "via": "Fast-Rule",
                    "ocr_conf": 0.91,
                    "image_path": "scans/20261125_173000_001.jpg",
                })

                clk = _FakeClock(100.0)
                calls = []

                def fake_post(url, json=None, timeout=25, allow_redirects=True):
                    calls.append((url, json, allow_redirects))
                    return _FakeResponse(200, {
                        "ok": True,
                        "file_id": "DRV_001",
                        "url": "https://drive.google.com/file/d/DRV_001/view",
                        "meta_file_id": "META_001",
                        "size_bytes": json["size_bytes"],
                    })

                up = dsync.DriveCacheUploader(
                    db_getter=lambda: db,
                    scans_dir=scans_dir,
                    enabled=True,
                    webhook_url="https://script.google.com/macros/s/demo/exec",
                    idle_delay_sec=10.0,
                    delete_local=True,
                    clock_fn=clk,
                    post_fn=fake_post,
                )

                # Vừa quét xong ở t=100 -> sau 5s và 9s KHÔNG được tải (tránh nghẽn mạng)
                up.notify_scan_activity()
                clk.advance(5.0)
                r5 = up.process_once()
                self.assertEqual(r5["skipped_reason"], "waiting_idle")
                self.assertEqual(len(calls), 0)

                clk.advance(4.0)  # t=109
                r9 = up.process_once()
                self.assertEqual(r9["skipped_reason"], "waiting_idle")

                # Có lượt quét mới ở t=109 -> reset lại đồng hồ 10s
                up.notify_scan_activity()
                clk.advance(5.0)  # t=114 (< 109 + 10)
                r14 = up.process_once()
                self.assertEqual(r14["skipped_reason"], "waiting_idle")
                self.assertTrue(os.path.isfile(img_path))

                # Đủ 10s rảnh (t=119.1) -> tự động đẩy lên Drive + xóa cache cục bộ
                clk.advance(5.1)
                r_ok = up.process_once()
                self.assertEqual(r_ok["uploaded"], 1)
                self.assertEqual(r_ok["deleted"], 1)
                self.assertEqual(len(calls), 1)
                self.assertFalse(calls[0][2])  # ép allow_redirects=False để tự xác thực redirect chống SSRF
                self.assertEqual(calls[0][1]["subfolder"], "2026-11-25/1R")
                self.assertEqual(calls[0][1]["metadata"]["ocr_text"], "Toán 10 Tập 1")
                self.assertFalse(os.path.isfile(img_path))

                detail = db.list_scans()["items"][0]
                meta = json.loads(detail["metadata_json"])
                self.assertEqual(meta["drive_file_id"], "DRV_001")
                self.assertTrue(meta["local_deleted"])
            finally:
                db.close()

    def test_2_mid_batch_preemption_defers_remaining_files(self):
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(os.path.join(td, "lib.db"))
            try:
                scans_dir = os.path.join(td, "scans")
                p1 = self._make_scan_image(scans_dir, "s1.jpg", b"AAA111")
                p2 = self._make_scan_image(scans_dir, "s2.jpg", b"BBB222")
                p3 = self._make_scan_image(scans_dir, "s3.jpg", b"CCC333")
                for idx, fn in enumerate(("s1.jpg", "s2.jpg", "s3.jpg"), start=1):
                    db.record_scan({
                        "scan_uid": f"batch_{idx}",
                        "scanned_at": "2026-11-25 17:31:00",
                        "ocr_text": f"Sach {idx}",
                        "bin": "PASS",
                        "image_path": f"scans/{fn}",
                    })

                clk = _FakeClock(200.0)
                uploaded_names = []
                holder = {}

                def fake_post(url, json=None, timeout=25, allow_redirects=True):
                    uploaded_names.append(json["filename"])
                    if json["filename"] == "s1.jpg":
                        # Giả lập đang tải file 1 thì người dùng quét cuốn sách mới -> tạm dừng file 2 & 3!
                        holder["up"].notify_scan_activity()
                    return _FakeResponse(200, {
                        "ok": True,
                        "file_id": f"ID_{json['filename']}",
                        "size_bytes": json["size_bytes"],
                    })

                up = dsync.DriveCacheUploader(
                    db_getter=lambda: db,
                    scans_dir=scans_dir,
                    enabled=True,
                    webhook_url="https://script.google.com/macros/s/demo/exec",
                    idle_delay_sec=10.0,
                    delete_local=True,
                    clock_fn=clk,
                    post_fn=fake_post,
                )
                holder["up"] = up

                up.notify_scan_activity()
                clk.advance(10.5)
                r_preempt = up.process_once()
                self.assertEqual(r_preempt["uploaded"], 1)
                self.assertTrue(r_preempt["preempted"])
                self.assertEqual(uploaded_names, ["s1.jpg"])
                self.assertFalse(os.path.isfile(p1))
                self.assertTrue(os.path.isfile(p2))
                self.assertTrue(os.path.isfile(p3))

                # Sau thêm 10s rảnh mới tải tiếp s2 và s3
                clk.advance(10.5)
                r_rest = up.process_once()
                self.assertEqual(r_rest["uploaded"], 2)
                self.assertFalse(r_rest["preempted"])
                self.assertEqual(uploaded_names, ["s1.jpg", "s2.jpg", "s3.jpg"])
                self.assertFalse(os.path.isfile(p2))
                self.assertFalse(os.path.isfile(p3))
            finally:
                db.close()

    def test_3_protected_catalog_cover_and_failure_safety(self):
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(os.path.join(td, "lib.db"))
            try:
                scans_dir = os.path.join(td, "scans")
                p_cat = self._make_scan_image(scans_dir, "cat_cover.jpg", b"COVER_BYTES")
                p_err = self._make_scan_image(scans_dir, "net_fail.jpg", b"RETRY_BYTES")

                s_cat = db.record_scan({
                    "scan_uid": "cat1",
                    "scanned_at": "2026-11-25 17:32:00",
                    "ocr_text": "Vật Lí 10",
                    "bin": "1R",
                    "image_path": "scans/cat_cover.jpg",
                })
                db.save_scan_as_book(s_cat["id"])

                db.record_scan({
                    "scan_uid": "err1",
                    "scanned_at": "2026-11-25 17:32:01",
                    "ocr_text": "Ngữ Văn 10",
                    "bin": "1R",
                    "image_path": "scans/net_fail.jpg",
                })

                clk = _FakeClock(300.0)

                def fake_post(url, json=None, timeout=25, allow_redirects=True):
                    if json["filename"] == "cat_cover.jpg":
                        return _FakeResponse(200, {
                            "ok": True,
                            "file_id": "DRV_CAT_1",
                            "size_bytes": json["size_bytes"],
                        })
                    # Mô phỏng Drive trả về lỗi mạng / HTTP 500 hoặc sai size
                    return _FakeResponse(500, {"ok": False, "error": "Server error"})

                up = dsync.DriveCacheUploader(
                    db_getter=lambda: db,
                    scans_dir=scans_dir,
                    enabled=True,
                    webhook_url="https://script.google.com/macros/s/demo/exec",
                    idle_delay_sec=10.0,
                    delete_local=True,
                    clock_fn=clk,
                    post_fn=fake_post,
                )
                res = up.process_once()
                self.assertEqual(res["uploaded"], 1)
                self.assertEqual(res["deleted"], 0)
                self.assertEqual(res["protected"], 1)
                self.assertEqual(res["failed"], 1)

                # Ảnh thuộc kho sách vẫn được giữ trên máy dù đã lên Drive; ảnh lỗi giữ nguyên để thử lại
                self.assertTrue(os.path.isfile(p_cat))
                self.assertTrue(os.path.isfile(p_err))

                cat_detail = db.get_scan_detail(s_cat["id"])
                self.assertTrue(cat_detail["metadata"]["protected_by_catalog"])
                self.assertFalse(cat_detail["metadata"]["local_deleted"])
                pending = db.list_pending_drive_uploads()
                self.assertEqual([x["scan_uid"] for x in pending], ["err1"])
            finally:
                db.close()

    def test_4_size_mismatch_rejected_and_dashboard_drive_thumbnail_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(os.path.join(td, "lib.db"), base_dir=td)
            try:
                scans_dir = os.path.join(td, "scans")
                p_mis = self._make_scan_image(scans_dir, "mismatch.jpg", b"ACTUAL_16_BYTES!")

                res_bad = dsync.upload_scan_to_drive(
                    "https://script.google.com/macros/s/demo/exec",
                    p_mis,
                    {"ocr_text": "Test"},
                    post_fn=lambda url, json=None, timeout=25, allow_redirects=True: _FakeResponse(
                        200, {"ok": True, "file_id": "DRV_BAD", "size_bytes": 5}
                    ),
                )
                self.assertFalse(res_bad["ok"])
                self.assertTrue(os.path.isfile(p_mis))

                # Kiểm tra ping webhook
                ping_ok = dsync.test_drive_webhook(
                    "https://script.google.com/macros/s/demo/exec",
                    token="sec-tok",
                    post_fn=lambda url, json=None, timeout=12, allow_redirects=True: _FakeResponse(
                        200, {"ok": True, "folder_name": "BookSortAI_Training_Data"}
                    ),
                )
                self.assertTrue(ping_ok["ok"])
                self.assertEqual(ping_ok["folder_name"], "BookSortAI_Training_Data")

                # Kiểm tra Dashboard không lộ drive_webhook_token & fallback link Drive khi cache cục bộ đã xóa
                with open(os.path.join(td, "config.json"), "w", encoding="utf-8") as f:
                    json.dump({
                        "drive_sync_enabled": True,
                        "drive_webhook_url": "https://script.google.com/macros/s/secret/exec",
                        "drive_webhook_token": "SUPER_SECRET_DRIVE_TOKEN",
                        "drive_idle_delay_sec": 10,
                    }, f)
                safe_cfg = dash._sanitized_config(td)
                self.assertTrue(safe_cfg["drive_sync_enabled"])
                self.assertTrue(safe_cfg["has_drive_webhook"])
                self.assertNotIn("drive_webhook_token", safe_cfg)
                self.assertNotIn("drive_webhook_url", safe_cfg)

                sc = db.record_scan({
                    "scan_uid": "drv_only",
                    "scanned_at": "2026-11-25 17:33:00",
                    "ocr_text": "Lịch Sử 11",
                    "bin": "2R",
                    "image_path": "scans/deleted_local.jpg",
                })
                db.update_scan_metadata(sc["id"], {
                    "drive_file_id": "DRV_XYZ_999",
                    "drive_url": "https://drive.google.com/file/d/DRV_XYZ_999/view",
                    "local_deleted": True,
                }, merge=True)

                payload = dash.build_dashboard_payload(db=db)
                self.assertIn("thumbnail?id=DRV_XYZ_999", payload["recent_scans"][0]["image_url"])
                self.assertEqual(payload["recent_scans"][0]["storage_state"], "drive")

                client = dash.create_app(db=db).test_client()
                resp = client.get(f"/api/scans/{sc['id']}")
                self.assertEqual(resp.status_code, 200)
                item = resp.get_json()["item"]
                self.assertEqual(item["storage_state"], "drive")
                self.assertIn("DRV_XYZ_999", item["image_url"])
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
