# -*- coding: utf-8 -*-
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from booksort.web import server_app as dash
from booksort.library import db as ldb


class TestProductionWebDatabase(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.td.name, "test_library.db")
        self.db = ldb.LibraryDB(db_path=self.db_path, base_dir=self.td.name)
        self.app = dash.create_app(self.db)
        self.client = self.app.test_client()

    def tearDown(self):
        self.db.close()
        self.td.cleanup()

    def test_1_health_wal_and_schema_no_key_leak(self):
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        h = r.get_json()
        self.assertTrue(h["db_connected"])
        self.assertEqual(h["journal_mode"], "WAL")
        self.assertTrue(h["foreign_keys"])

        r_sc = self.client.get("/api/db/schema")
        self.assertEqual(r_sc.status_code, 200)
        table_names = {t["name"] for t in r_sc.get_json()["tables"]}
        for expected in ("books", "scans", "inventory", "loans", "learned_patterns", "system_events", "schema_migrations"):
            self.assertIn(expected, table_names)

        r_dash = self.client.get("/api/dashboard")
        self.assertEqual(r_dash.status_code, 200)
        self.assertNotIn("gemini_api_key", r_dash.get_json()["config"])

    def test_2_books_crud_duplicate_isbn_and_search(self):
        # Create
        r = self.client.post("/api/books", json={
            "title": "Toán 10 Tập 1",
            "isbn": "9786040319001",
            "publisher": "NXB Giáo dục Việt Nam",
            "subject": "Toán",
            "grade": "10",
            "price_vnd": 18500,
            "default_bin": "1R",
            "ppdvn_verified": True,
            "total_copies": 5,
        })
        self.assertEqual(r.status_code, 201)
        book_id = r.get_json()["item"]["id"]

        # Duplicate ISBN -> 409 Conflict
        r_dup = self.client.post("/api/books", json={"title": "Bản trùng", "isbn": "9786040319001"})
        self.assertEqual(r_dup.status_code, 409)

        # Search accent-insensitive
        r_q = self.client.get("/api/books?q=toan+10&ppdvn=1")
        self.assertEqual(r_q.status_code, 200)
        self.assertEqual(r_q.get_json()["total"], 1)

        # Update
        r_up = self.client.put(f"/api/books/{book_id}", json={"price_vnd": 20000, "total_copies": 6})
        self.assertEqual(r_up.status_code, 200)
        self.assertEqual(r_up.get_json()["item"]["price_vnd"], 20000)

        # Delete
        r_del = self.client.delete(f"/api/books/{book_id}")
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(self.client.get("/api/books").get_json()["total"], 0)

    def test_3_loans_stock_atomicity_and_return_condition(self):
        b = self.client.post("/api/books", json={"title": "Vật Lí 11", "total_copies": 1}).get_json()["item"]
        # Mượn 1 bản -> available_copies giảm 1 -> 0
        r_loan = self.client.post("/api/loans", json={
            "book_id": b["id"], "borrower_name": "Nguyễn Văn A", "borrower_class": "11/5",
            "condition_before": "Tốt",
        })
        self.assertEqual(r_loan.status_code, 201)
        loan_id = r_loan.get_json()["item"]["id"]
        self.assertEqual(self.db.get_book(b["id"])["available_copies"], 0)

        # Mượn thêm khi hết bản -> 400
        r_fail = self.client.post("/api/loans", json={"book_id": b["id"], "borrower_name": "Trần B"})
        self.assertEqual(r_fail.status_code, 400)

        # Trả sách kèm tình trạng bìa -> available_copies tăng lại 1
        r_ret = self.client.post(f"/api/loans/{loan_id}/return", json={"condition_after": "Cấn góc nhẹ"})
        self.assertEqual(r_ret.status_code, 200)
        self.assertEqual(r_ret.get_json()["item"]["status"], "RETURNED")
        book_after = self.db.get_book(b["id"])
        self.assertEqual(book_after["available_copies"], 1)
        self.assertEqual(book_after["condition_summary"], "Cấn góc nhẹ")

    def test_4_scans_verify_inventory_backup_and_exports(self):
        sc = self.db.record_scan({"ocr_text": "Ngữ Văn 10 Tập 1", "bin": "2R", "via": "Fast-Rule", "ocr_conf": 0.88, "latency_ms": 210})
        r_v = self.client.patch(f"/api/scans/{sc['id']}", json={"expected_bin": "1R", "teach": True})
        self.assertEqual(r_v.status_code, 200)
        self.assertTrue(r_v.get_json()["item"]["verified"])
        self.assertEqual(len(self.db.list_learned()), 1)

        # Inventory delta +1
        r_inv = self.client.put("/api/inventory", json={"subject": "Toán", "grade": "10", "delta": 3})
        self.assertEqual(r_inv.status_code, 200)
        self.assertEqual(r_inv.get_json()["item"]["quantity"], 3)

        # Online hot backup & safe download
        r_bk = self.client.post("/api/db/backup")
        self.assertEqual(r_bk.status_code, 201)
        dl_url = r_bk.get_json()["download_url"]
        with self.client.get(dl_url) as r_dl:
            self.assertEqual(r_dl.status_code, 200)
        # Path traversal blocked
        self.assertIn(self.client.get("/api/db/backup/..%2Fconfig.json").status_code, (400, 404))

        # All 4 CSV exports return 200
        for ep in ("/api/export/books.csv", "/api/export/scans.csv", "/api/export/inventory.csv", "/api/export/loans.csv"):
            resp = self.client.get(ep)
            self.assertEqual(resp.status_code, 200)

        # HTML page loads cleanly
        r_html = self.client.get("/")
        self.assertEqual(r_html.status_code, 200)
        self.assertIn("BookSort Library", r_html.get_data(as_text=True))

    def test_5_scan_dossier_enrich_save_to_books_and_learned_delete(self):
        from unittest.mock import patch
        sc = self.db.record_scan({"ocr_text": "Ngữ văn 10 Tập 1", "bin": "1R", "via": "Gemini", "ocr_conf": 0.98, "latency_ms": 1500})
        r_det = self.client.get(f"/api/scans/{sc['id']}")
        self.assertEqual(r_det.status_code, 200)

        fake_dossier = {
            "title": "Ngữ văn 10 Tập 1 - Kết nối tri thức",
            "authors": ["Bùi Mạnh Hùng"],
            "publisher": "NXB Giáo dục Việt Nam",
            "publish_year": 2024,
            "page_count": 160,
            "isbn": "9786040319999",
            "price_vnd": 21000,
            "subject": "Ngữ Văn",
            "grade": "10",
            "categories": ["Sách giáo khoa"],
            "summary": "Sách giáo khoa Ngữ văn lớp 10 tập 1 gồm các bài học về thần thoại, thơ Đường luật và nghị luận.",
            "key_topics": ["Thần thoại và sử thi", "Thơ Đường luật", "Nghị luận xã hội"],
            "target_audience": "Học sinh lớp 10 THPT",
            "cover_condition": "Bìa rõ nét",
            "ppdvn_verified": True,
            "sources": ["ppdvn", "gemini_vision"],
        }
        with patch.object(dash.blookup, "enrich_book_dossier", return_value=fake_dossier):
            r_enr = self.client.post(f"/api/scans/{sc['id']}/enrich")
            self.assertEqual(r_enr.status_code, 200)
            self.assertEqual(r_enr.get_json()["item"]["metadata"]["price_vnd"], 21000)

        # Lưu lượt quét đã làm giàu thẳng vào Danh mục Sách
        r_save = self.client.post(f"/api/scans/{sc['id']}/save-book", json={})
        self.assertEqual(r_save.status_code, 201)
        book_id = r_save.get_json()["book"]["id"]
        r_bdet = self.client.get(f"/api/books/{book_id}")
        self.assertEqual(r_bdet.status_code, 200)
        self.assertIn("thần thoại", r_bdet.get_json()["item"]["description"])

        # Dạy AI và xóa mẫu học qua API
        self.client.patch(f"/api/scans/{sc['id']}", json={"expected_bin": "1R", "teach": True})
        learned = self.client.get("/api/learned").get_json()["items"]
        self.assertEqual(len(learned), 1)
        self.assertEqual(self.client.delete(f"/api/learned/{learned[0]['id']}").status_code, 200)
        self.assertEqual(len(self.client.get("/api/learned").get_json()["items"]), 0)

    def test_6_two_web_editions_inline_meta_edit_and_vn_textbook_catalog(self):
        from unittest.mock import patch
        from booksort.data import book_lookup as blookup

        # 1. Khi tra cứu ngoài không có kết quả, enrich_book_dossier chỉ suy luận môn/lớp từ tiêu đề, KHÔNG bịa giá/ISBN/năm XB/số trang/tác giả
        with patch.object(blookup, "lookup_book_metadata", return_value={"found": False, "sources": [], "ppdvn_verified": False}):
            dossier = blookup.enrich_book_dossier("Ngữ văn 10, tập 1", gemini_api_key="")
        self.assertEqual(dossier["subject"], "Ngữ Văn")
        self.assertEqual(dossier["grade"], "10")
        self.assertIsNone(dossier["price_vnd"])
        self.assertEqual(dossier["isbn"], "")
        self.assertIsNone(dossier["publish_year"])
        self.assertIsNone(dossier["page_count"])
        self.assertEqual(dossier["authors"], [])

        # 2. Kiểm tra chỉnh sửa nhanh hồ sơ sách (PUT /api/scans/<id>/metadata) của người kiểm duyệt
        sc = self.db.record_scan({"ocr_text": "Ngữ văn 10, tập 1", "bin": "1R", "via": "Gemini", "ocr_conf": 0.98})
        r_edit = self.client.put(f"/api/scans/{sc['id']}/metadata", json={
            "title": "Ngữ văn 10, Tập 1",
            "authors": "GS. Phan Trọng Luận",
            "publisher": "NXB Giáo dục Việt Nam",
            "price_vnd": 25000,
            "isbn": "978-604-0-31086-6",
            "publish_year": 2023,
            "page_count": 168,
            "subject": "Ngữ Văn",
            "grade": "10",
            "summary": "Sách giáo khoa Ngữ văn 10 Tập 1 chuẩn Bộ GD&ĐT.",
        })
        self.assertEqual(r_edit.status_code, 200)
        edited_meta = r_edit.get_json()["item"]["metadata"]
        self.assertEqual(edited_meta["price_vnd"], 25000)
        self.assertEqual(edited_meta["isbn"], "978-604-0-31086-6")
        self.assertEqual(edited_meta["page_count"], 168)
        self.assertTrue(edited_meta["edited_by_reviewer"])

        # 3. Kiểm tra 2 phiên bản Web tách biệt:
        # Bản 1 (/admin): Cổng Quản Trị, Kiểm Duyệt & Kỹ Thuật
        r_admin = self.client.get("/admin")
        self.assertEqual(r_admin.status_code, 200)
        self.assertIn("Bản Public cho User", r_admin.get_data(as_text=True))

        # Bản 2 (/public): Cổng Tra Cứu Thư Viện Công Khai cho Bạn Đọc
        r_pub = self.client.get("/public")
        self.assertEqual(r_pub.status_code, 200)
        self.assertIn("Cổng Tra Cứu Sách Công Khai", r_pub.get_data(as_text=True))

        # API Public Catalog (/api/public/catalog) trả về sách đầy đủ, không lộ log kỹ thuật
        r_cat = self.client.get("/api/public/catalog?subject=Ngữ Văn")
        self.assertEqual(r_cat.status_code, 200)
        cat_data = r_cat.get_json()
        self.assertEqual(len(cat_data["items"]), 1)
        self.assertEqual(cat_data["items"][0]["price_vnd"], 25000)
        self.assertNotIn("latency_ms", cat_data["items"][0])

    def test_7_dedup_editions_fuzzy_search_foreign_books_and_cv_return_compare(self):
        import cv2
        import numpy as np
        from booksort.library import condition_compare as bcc
        from booksort.data import book_lookup as blookup
        from unittest.mock import patch

        # 1. Sách nước ngoài KHÔNG bao giờ bị gán nhầm 'NXB Giáo dục Việt Nam'
        with patch.object(blookup, "lookup_book_metadata", return_value={"found": False, "sources": [], "ppdvn_verified": False}):
            foreign = blookup.enrich_book_dossier("The Master and Margarita", gemini_api_key="")
        self.assertNotIn("Giáo dục", foreign.get("publisher", ""))

        # 2. Quét cùng 1 đầu sách 2 lần -> cộng số lượng bản sao; Cùng tên KHÁC tác giả -> tạo đầu sách riêng!
        s1 = self.db.record_scan({"ocr_text": "Toán 10", "bin": "1R"})
        self.db.update_scan_metadata(s1["id"], {"title": "Toán 10", "authors": ["Hà Huy Khoái"], "publisher": "NXB Giáo dục"})
        b1 = self.db.save_scan_as_book(s1["id"])
        self.assertEqual(b1["total_copies"], 1)

        # Lưu lại chính s1 -> KHÔNG cộng đúp
        b1_again = self.db.save_scan_as_book(s1["id"])
        self.assertEqual(b1_again["total_copies"], 1)

        # Quét bản sao thứ 2 (cùng tên, cùng tác giả/NXB) -> cộng thành 2 bản
        s2 = self.db.record_scan({"ocr_text": "Toán 10", "bin": "1R"})
        self.db.update_scan_metadata(s2["id"], {"title": "Toán 10", "authors": ["Hà Huy Khoái"], "publisher": "NXB Giáo dục"})
        b2 = self.db.save_scan_as_book(s2["id"])
        self.assertEqual(b2["id"], b1["id"])
        self.assertEqual(b2["total_copies"], 2)

        # Quét sách CÙNG TÊN 'Toán 10' nhưng KHÁC tác giả (Trần Nam Dũng) -> tạo ấn bản RIÊNG!
        s3 = self.db.record_scan({"ocr_text": "Toán 10", "bin": "1R"})
        self.db.update_scan_metadata(s3["id"], {"title": "Toán 10", "authors": ["Trần Nam Dũng"], "publisher": "NXB Chân trời"})
        b3 = self.db.save_scan_as_book(s3["id"])
        self.assertNotEqual(b3["id"], b1["id"])
        self.assertEqual(self.db.list_books()["total"], 2)

        # 3. Tìm kiếm mờ (chịu lỗi chính tả) & gợi ý
        s_en = self.db.record_scan({"ocr_text": "The Master and Margarita", "bin": "PASS"})
        self.db.update_scan_metadata(s_en["id"], {"title": "The Master and Margarita", "authors": ["Mikhail Bulgakov"], "publisher": "Vintage International"})
        r_fuzzy = self.client.get("/api/public/catalog?q=master+marganta")
        self.assertEqual(r_fuzzy.status_code, 200)
        self.assertGreaterEqual(len(r_fuzzy.get_json()["items"]), 1)
        r_sug = self.client.get("/api/public/suggest?q=marganta")
        self.assertEqual(r_sug.status_code, 200)
        self.assertGreaterEqual(len(r_sug.get_json()["items"]), 1)

        # 4. Tạo phiếu mượn trực tiếp từ lượt quét mới (không bị báo hết sách) + So sánh CV lúc trả (kèm phát hiện đọng sương)
        scans_dir = os.path.join(self.td.name, "scans")
        os.makedirs(scans_dir, exist_ok=True)
        # Tạo ảnh bìa gốc sắc nét có họa tiết chữ nhật & đường kẻ
        base_img = np.full((360, 260, 3), (230, 220, 200), dtype=np.uint8)
        cv2.rectangle(base_img, (25, 30), (235, 110), (40, 60, 150), -1)
        cv2.putText(base_img, "MASTER", (45, 85), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 3)
        cv2.rectangle(base_img, (40, 150), (220, 300), (80, 130, 70), 3)
        before_p = os.path.join(scans_dir, "before_book.jpg")
        cv2.imwrite(before_p, base_img)

        # Tạo ảnh lúc trả có vết bẩn/rách đen lớn ở giữa
        damaged_img = base_img.copy()
        cv2.circle(damaged_img, (130, 225), 36, (15, 15, 180), -1)
        after_p = os.path.join(scans_dir, "after_damaged.jpg")
        cv2.imwrite(after_p, damaged_img)

        # Tạo ảnh giả lập camera bị đọng sương (trắng đục, mờ, độ tương phản rất thấp)
        fog_img = cv2.GaussianBlur(base_img, (19, 19), 0)
        fog_img = np.clip(fog_img.astype(np.float32) * 0.28 + 165.0, 0, 255).astype(np.uint8)
        fog_check = bcc.detect_fog_or_blur(fog_img)
        self.assertTrue(fog_check["fog_warning"])

        # Gắn ảnh bìa gốc cho lượt quét s_en, tạo phiếu mượn trực tiếp qua scan_id, rồi gọi compare-return
        with self.db.transaction() as conn:
            conn.execute("UPDATE scans SET image_path = ? WHERE id = ?", ("scans/before_book.jpg", s_en["id"]))
        r_avail = self.client.get("/api/loans/available-items")
        self.assertEqual(r_avail.status_code, 200)
        self.assertTrue(any(x["scan_id"] == s_en["id"] for x in r_avail.get_json()["items"]))

        r_loan = self.client.post("/api/loans", json={"scan_id": s_en["id"], "borrower_name": "Lê Minh C", "borrower_class": "11/2"})
        self.assertEqual(r_loan.status_code, 201)
        loan_id = r_loan.get_json()["item"]["id"]

        with open(after_p, "rb") as fh:
            r_cmp = self.client.post(f"/api/loans/{loan_id}/compare-return", data={"image": (fh, "ret.jpg")}, content_type="multipart/form-data")
        self.assertEqual(r_cmp.status_code, 200)
        cmp_res = r_cmp.get_json()["comparison"]
        self.assertGreaterEqual(cmp_res["damage_count"], 1)
        self.assertGreater(cmp_res["damage_score"], 0.5)
        self.assertTrue(cmp_res["compare_saved"])

    def test_8_gzip_compression_fts5_indexes_and_event_pruning(self):
        import gzip

        # 1. Nén GZip tự động cho /admin (>1KB) & /api/dashboard
        r_adm = self.client.get("/admin", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r_adm.status_code, 200)
        self.assertEqual(r_adm.headers.get("Content-Encoding"), "gzip")
        raw_html = gzip.decompress(r_adm.data).decode("utf-8")
        self.assertIn("BookSort AI", raw_html)
        self.assertLess(len(r_adm.data), len(raw_html.encode("utf-8")) * 0.45)

        r_api = self.client.get("/api/dashboard", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r_api.status_code, 200)
        self.assertEqual(r_api.headers.get("Content-Encoding"), "gzip")

        # 2. Cache-Control cho ảnh tĩnh /scans/
        scans_dir = os.path.join(self.td.name, "scans")
        os.makedirs(scans_dir, exist_ok=True)
        with open(os.path.join(scans_dir, "demo_cover.jpg"), "wb") as fh:
            fh.write(b"\xff\xd8\xff\xe0demo")
        r_img = self.client.get("/scans/demo_cover.jpg")
        try:
            self.assertEqual(r_img.status_code, 200)
            self.assertIn("max-age=3600", r_img.headers.get("Cache-Control", ""))
        finally:
            r_img.close()

        # 3. Kiểm tra index mới & đồng bộ FTS5 + dọn system_events
        b = self.db.create_book({"title": "Vật lí đại cương A1", "author": "Lương Duyên Bình", "subject": "Vật lí"})
        with self.db.transaction() as conn:
            idxs = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
            self.assertIn("idx_books_edition_key", idxs)
            self.assertIn("idx_scans_phash", idxs)
            fts_row = conn.execute("SELECT title FROM books_fts WHERE book_id = ?", (b["id"],)).fetchone()
            self.assertIsNotNone(fts_row)
            self.assertIn("Vật lí", fts_row["title"])

        for i in range(60):
            self.db.log_event("INFO", "TEST", "EVT", f"Event #{i}")
        deleted = self.db.prune_old_events(keep_last=50)
        self.assertGreaterEqual(deleted, 10)
        self.assertEqual(len(self.db.list_events(limit=200)), 50)

    def test_9_librarian_web_no_slims_and_synced_config_telemetry(self):
        # 1. Web Thủ thư (/, /admin) không còn SLiMS
        for route in ("/", "/admin"):
            r_html = self.client.get(route)
            self.assertEqual(r_html.status_code, 200)
            html = r_html.get_data(as_text=True)
            self.assertNotIn('id="view-slims"', html)
            self.assertNotIn('data-view="slims"', html)
            self.assertNotIn("/api/export/slims", html)
            self.assertIn("BookSort Library", html)
            self.assertIn("Bản Public cho User", html)

        # 2. /api/dashboard trả về telemetry T0/T1/T2 và config Stop & Go + Cloud provider
        self.db.record_scan({"ocr_text": "Toán 10", "bin": "1R", "via": "Fast-Rule", "latency_ms": 180})
        r_dash = self.client.get("/api/dashboard")
        self.assertEqual(r_dash.status_code, 200)
        dash_data = r_dash.get_json()
        self.assertIn("telemetry", dash_data)
        self.assertIn("tier_counts", dash_data["telemetry"])
        self.assertIn("p50_latency_ms", dash_data["telemetry"])
        self.assertIn("p95_latency_ms", dash_data["telemetry"])
        self.assertIn("stop_to_capture", dash_data["config"])
        self.assertIn("stop_settle_ms", dash_data["config"])
        self.assertIn("cloud_provider", dash_data["config"])

        # 3. PUT /api/config/mode lưu đồng bộ Stop & Go, Cloud provider, tốc độ & Mode 6 bin_classes
        r_put = self.client.put("/api/config/mode", json={
            "active_mode": "mode6",
            "ai_engine": "hybrid",
            "cloud_provider": "openrouter",
            "stop_to_capture": False,
            "stop_settle_ms": 220,
            "conveyor_speed": 75,
            "class_rules": {
                "active_class": "10/2",
                "bin_classes": {"1R": "10/2", "2R": "10/1", "PASS": "10/3"},
                "strict_grade": True,
                "classes": {
                    "10/1": {"grade": "10", "bin1_subject": "Vật Lí", "bin1_target": 2, "bin2_subject": "Hóa Học", "bin2_target": 4, "bin3_subject": "Toán", "bin3_target": 6},
                    "10/2": {"grade": "10", "bin1_subject": "Vật Lí", "bin1_target": 4, "bin2_subject": "Hóa Học", "bin2_target": 3, "bin3_subject": "Toán", "bin3_target": 5},
                    "10/3": {"grade": "10", "bin1_subject": "Vật Lí", "bin1_target": 2, "bin2_subject": "Hóa Học", "bin2_target": 5, "bin3_subject": "Toán", "bin3_target": 4},
                },
                "done": {},
            },
        })
        self.assertEqual(r_put.status_code, 200)
        cfg = r_put.get_json()["config"]
        self.assertEqual(cfg["active_mode"], "mode6")
        self.assertEqual(cfg["cloud_provider"], "openrouter")
        self.assertFalse(cfg["stop_to_capture"])
        self.assertEqual(cfg["stop_settle_ms"], 220)
        self.assertEqual(cfg["conveyor_speed"], 75)
        self.assertEqual(cfg["class_rules"]["bin_classes"]["1R"], "10/2")

    def test_10_public_catalog_pdf_vs_real_cover_and_seed_route(self):
        import json as _json
        seed_dir = os.path.join(self.td.name, "seed_covers")
        scans_dir = os.path.join(self.td.name, "scans")
        os.makedirs(seed_dir, exist_ok=True)
        os.makedirs(scans_dir, exist_ok=True)

        with open(os.path.join(seed_dir, "tin10.png"), "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\nfake")
        with open(os.path.join(seed_dir, "manifest.json"), "w", encoding="utf-8") as fh:
            _json.dump([{
                "title": "Tin Học 10",
                "clean_title": "Tin Học 10",
                "path": "seed_covers\\tin10.png",
                "grade_name": "Lớp 10",
            }], fh, ensure_ascii=False)
        with open(os.path.join(scans_dir, "real_tin10.jpg"), "wb") as fh:
            fh.write(b"\xff\xd8\xff\xe0real")

        self.db.create_book({
            "title": "sac huung ihang mud tin hoc 10 ket noi tri thuc",
            "subject": "Tin Học",
            "grade": "10",
            "cover_image": "scans/real_tin10.jpg",
        })

        r_cat = self.client.get("/api/public/catalog")
        self.assertEqual(r_cat.status_code, 200)
        items = r_cat.get_json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["pdf_cover_url"], "/seed-covers/tin10.png")
        self.assertEqual(items[0]["real_image_url"], "/scans/real_tin10.jpg")

        r_seed = self.client.get("/seed-covers/tin10.png")
        try:
            self.assertEqual(r_seed.status_code, 200)
        finally:
            r_seed.close()
        self.assertIn(self.client.get("/seed-covers/..%2Fconfig.json").status_code, (400, 404))

    def test_11_chuyen_de_not_confused_with_sgk_and_online_cover_lookup_cache(self):
        import json as _json
        from unittest.mock import patch

        seed_dir = os.path.join(self.td.name, "seed_covers")
        os.makedirs(seed_dir, exist_ok=True)
        with open(os.path.join(seed_dir, "tin10.png"), "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\nfake")
        with open(os.path.join(seed_dir, "manifest.json"), "w", encoding="utf-8") as fh:
            _json.dump([{
                "title": "Tin Học 10",
                "clean_title": "Tin Học 10",
                "path": "seed_covers\\tin10.png",
                "grade_name": "Lớp 10",
            }], fh, ensure_ascii=False)

        # Chuyên đề Tin Học 10 KHÔNG được khớp nhầm sang bìa SGK Tin Học 10 thường
        self.assertEqual(
            dash._match_official_pdf_cover(self.td.name, "Chuyên đề học tập Tin Học 10", "Tin Học", "10"),
            "",
        )

        # Tạo scan truyện tranh chưa có bìa -> GET /api/public/cover-lookup chỉ đọc, KHÔNG mutate scan (chống CSRF/ghi trái phép)
        sc = self.db.record_scan({"ocr_text": "Doraemon Tập 1", "bin": "PASS"})
        with patch.object(dash, "_lookup_official_cover_online", return_value=("https://books.google.com/doraemon1.jpg", False)):
            r_cov = self.client.get(f"/api/public/cover-lookup?title=Doraemon+T%E1%BA%ADp+1&scan_id={sc['id']}")
        self.assertEqual(r_cov.status_code, 200)
        self.assertEqual(r_cov.get_json()["cover_url"], "https://books.google.com/doraemon1.jpg")
        with self.db.transaction() as conn:
            row_meta = conn.execute("SELECT metadata_json FROM scans WHERE id = ?", (sc["id"],)).fetchone()
        meta_after = json.loads(row_meta["metadata_json"] or "{}")
        self.assertNotIn("thumbnail", meta_after)

        r_cat = self.client.get("/api/public/catalog?q=Doraemon")
        self.assertEqual(r_cat.status_code, 200)
        cat_items = r_cat.get_json()["items"]
        self.assertEqual(len(cat_items), 1)
        self.assertFalse(cat_items[0].get("pdf_cover_url"))

    def test_12_student_rfid_loans_and_borrow_photo(self):
        import io
        import cv2
        import numpy as np

        # 1. Đăng ký thẻ học sinh RFID (có borrower_code)
        r_tag = self.client.post("/api/rfid/tags", json={
            "uid": "a1:b2:c3:d4",
            "tag_type": "borrower",
            "borrower_name": "Trần Minh Quân",
            "borrower_class": "10A2",
            "borrower_code": "HS10201",
            "notes": "Thẻ học sinh mới",
        })
        self.assertEqual(r_tag.status_code, 200)
        tag_data = r_tag.get_json()["tag"]
        self.assertEqual(tag_data["uid"], "A1B2C3D4")
        self.assertEqual(tag_data["borrower_code"], "HS10201")

        # 2. Tải ảnh bìa lúc cho mượn qua /api/loans/borrow-photo
        img = np.full((120, 90, 3), (200, 180, 160), dtype=np.uint8)
        ok_enc, buf = cv2.imencode(".jpg", img)
        self.assertTrue(ok_enc)
        r_photo = self.client.post(
            "/api/loans/borrow-photo",
            data={"image": (io.BytesIO(buf.tobytes()), "cover.jpg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(r_photo.status_code, 200)
        p_json = r_photo.get_json()
        self.assertTrue(p_json["ok"])
        self.assertTrue(p_json["image_path"].startswith("scans/borrow_upload_"))
        self.assertTrue(p_json["image_url"].startswith("/scans/"))

        # 3. Tạo 2 phiếu mượn gắn borrower_rfid_uid & borrow_image (1 BORROWED, 1 OVERDUE)
        bk1 = self.db.create_book({"title": "Vật lí 10", "total_copies": 3, "available_copies": 3})
        bk2 = self.db.create_book({"title": "Hóa học 10", "total_copies": 2, "available_copies": 2})

        r_l1 = self.client.post("/api/loans", json={
            "book_id": bk1["id"],
            "borrower_name": "Trần Minh Quân",
            "borrower_class": "10A2",
            "borrower_code": "HS10201",
            "borrower_rfid_uid": "A1B2C3D4",
            "borrow_image": p_json["image_path"],
            "due_at": "2099-12-31",
        })
        self.assertEqual(r_l1.status_code, 201)
        l1 = r_l1.get_json()["item"]

        r_l2 = self.client.post("/api/loans", json={
            "book_id": bk2["id"],
            "borrower_name": "Trần Minh Quân",
            "borrower_class": "10A2",
            "borrower_rfid_uid": "A1B2C3D4",
            "borrow_image": p_json["image_path"],
            "due_at": "2020-01-01",
        })
        self.assertEqual(r_l2.status_code, 201)
        l2 = r_l2.get_json()["item"]

        # 4. Ghi nhận sự kiện quẹt thẻ RFID và kiểm tra /api/rfid/latest trả về đủ 2 phiếu đang mượn/quá hạn
        self.db.log_event("INFO", "HARDWARE", "RFID_SCAN", "Quẹt thẻ A1B2C3D4", {"uid": "A1B2C3D4"})
        r_latest = self.client.get("/api/rfid/latest")
        self.assertEqual(r_latest.status_code, 200)
        lat = r_latest.get_json()
        self.assertGreater(lat["event_id"], 0)
        self.assertEqual(lat["uid"], "A1B2C3D4")
        self.assertEqual(lat["tag"]["active_loan_count"], 2)
        statuses = {x["id"]: x["status"] for x in lat["tag"]["active_loans"]}
        self.assertEqual(statuses[l1["id"]], "BORROWED")
        self.assertEqual(statuses[l2["id"]], "OVERDUE")
        self.assertTrue(all(x["borrow_image_url"].startswith("/scans/") for x in lat["tag"]["active_loans"]))

        # 5. Trả phiếu quá hạn -> active_loan_count giảm còn 1
        r_ret = self.client.post(f"/api/loans/{l2['id']}/return", json={"condition_after": "Tốt"})
        self.assertEqual(r_ret.status_code, 200)
        r_latest2 = self.client.get("/api/rfid/latest")
        self.assertEqual(r_latest2.get_json()["tag"]["active_loan_count"], 1)

    def test_13_loans_dashboard_and_auto_register_rfid(self):
        import datetime

        bk1 = self.db.create_book({"title": "Ngữ văn 10", "total_copies": 4, "available_copies": 4})
        bk2 = self.db.create_book({"title": "Toán 10", "total_copies": 4, "available_copies": 4})

        # 1. Lần đầu mượn thủ công có UID thẻ chưa đăng ký -> tự động lưu vào rfid_tags
        due_soon = (datetime.date.today() + datetime.timedelta(days=2)).isoformat()
        r_auto = self.client.post("/api/loans", json={
            "book_id": bk1["id"],
            "borrower_name": "Lê Bảo Ngọc",
            "borrower_class": "10A5",
            "borrower_code": "HS10509",
            "borrower_rfid_uid": "DEADBEEF",
            "due_at": due_soon,
        })
        self.assertEqual(r_auto.status_code, 201)
        tag = self.db.get_rfid_tag("DEADBEEF")
        self.assertIsNotNone(tag)
        self.assertEqual(tag["tag_type"], "borrower")
        self.assertEqual(tag["borrower_name"], "Lê Bảo Ngọc")
        self.assertEqual(tag["active_loan_count"], 1)
        self.assertTrue(tag["active_loans"][0]["is_due_soon"])
        self.assertEqual(tag["active_loans"][0]["days_left"], 2)

        # 2. Tạo thêm 1 phiếu quá hạn cho học sinh khác
        overdue_d = (datetime.date.today() - datetime.timedelta(days=5)).isoformat()
        self.db.upsert_rfid_tag(uid="CAFEBABE", tag_type="borrower", borrower_name="Phạm Anh Khoa", borrower_class="11A1", borrower_code="HS11102")
        r_ov = self.client.post("/api/loans", json={
            "book_id": bk2["id"],
            "borrower_name": "Phạm Anh Khoa",
            "borrower_class": "11A1",
            "borrower_code": "HS11102",
            "borrower_rfid_uid": "CAFEBABE",
            "due_at": overdue_d,
        })
        self.assertEqual(r_ov.status_code, 201)

        # 3. Kiểm tra /api/loans?status=DUE_SOON lọc đúng phiếu sắp đến hạn
        r_soon = self.client.get("/api/loans?status=DUE_SOON")
        self.assertEqual(r_soon.status_code, 200)
        soon_items = r_soon.get_json()["items"]
        self.assertEqual(len(soon_items), 1)
        self.assertEqual(soon_items[0]["borrower_name"], "Lê Bảo Ngọc")

        # 4. Kiểm tra /api/loans/dashboard trả về summary & danh sách học sinh đầy đủ
        r_dash = self.client.get("/api/loans/dashboard")
        self.assertEqual(r_dash.status_code, 200)
        dash = r_dash.get_json()
        self.assertTrue(dash["ok"])
        self.assertEqual(dash["summary"]["borrowed_count"], 2)
        self.assertEqual(dash["summary"]["due_soon_count"], 1)
        self.assertEqual(dash["summary"]["overdue_count"], 1)
        self.assertEqual(dash["summary"]["active_borrowers_count"], 2)
        self.assertEqual(dash["summary"]["registered_cards_count"], 2)

        # Học sinh quá hạn xếp đầu tiên
        self.assertEqual(dash["borrowers"][0]["borrower_name"], "Phạm Anh Khoa")
        self.assertEqual(dash["borrowers"][0]["status"], "OVERDUE")
        self.assertEqual(dash["borrowers"][0]["nearest_days_left"], -5)
        self.assertIn("Quá hạn 5 ngày", dash["borrowers"][0]["nearest_due_label"])
        self.assertEqual(dash["borrowers"][1]["borrower_name"], "Lê Bảo Ngọc")
        self.assertEqual(dash["borrowers"][1]["status"], "DUE_SOON")
        self.assertEqual(dash["borrowers"][1]["nearest_days_left"], 2)

    def test_60_quick_return_multiple_loans_and_delete_guard(self):
        b = self.db.create_book({"title": "Sách nhiều bản", "total_copies": 2, "available_copies": 2})
        l1 = self.db.create_loan({"book_id": b["id"], "borrower_name": "Nguyễn Văn A", "borrower_code": "HS-A"})
        l2 = self.db.create_loan({"book_id": b["id"], "borrower_name": "Trần Thị B", "borrower_code": "HS-B"})
        # Không có thông tin phân biệt -> từ chối, không được đóng nhầm phiếu đầu tiên
        r_amb = self.client.post("/api/loans/quick_scan", json={"action": "return", "book_id": b["id"]})
        self.assertEqual(r_amb.status_code, 409)
        # Trả đúng người mượn sau
        r_ret = self.client.post("/api/loans/quick_scan", json={
            "action": "return", "book_id": b["id"], "borrower_code": "HS-B",
        })
        self.assertEqual(r_ret.status_code, 200)
        self.assertEqual(r_ret.get_json()["loan"]["id"], l2["id"])
        loans = {x["id"]: x for x in self.db.list_loans()}
        self.assertEqual(loans[l1["id"]]["status"], "BORROWED")
        self.assertEqual(loans[l2["id"]]["status"], "RETURNED")
        # Không được xóa đầu sách còn phiếu mượn / đã có lịch sử mượn
        r_del = self.client.delete(f"/api/books/{b['id']}")
        self.assertEqual(r_del.status_code, 409)
        self_client = self.db.get_book(b["id"])
        self.assertIsNotNone(self_client)

    def test_61_slims_update_preserves_available_and_dkcb(self):
        r1 = self.client.post("/api/slims/save_record", json={
            "isbn": "9786040999001",
            "slims_record": {"Nhan đề (Tên sách)": "Sách SLiMS kiểm thử", "Số bản": 3},
        })
        self.assertEqual(r1.status_code, 200)
        d1 = r1.get_json()
        book_id = d1["saved_book"]["id"]
        dkcb1 = d1["allocated"]["dkcb_first"]
        self.db.create_loan({"book_id": book_id, "borrower_name": "A", "borrower_code": "A1"})
        self.db.create_loan({"book_id": book_id, "borrower_name": "B", "borrower_code": "B1"})
        r2 = self.client.post("/api/slims/save_record", json={
            "isbn": "9786040999001",
            "slims_record": {"Nhan đề (Tên sách)": "Sách SLiMS kiểm thử", "Số bản": 3},
        })
        self.assertEqual(r2.status_code, 200)
        d2 = r2.get_json()
        self.assertEqual(d2["saved_book"]["total_copies"], 3)
        self.assertEqual(d2["saved_book"]["available_copies"], 1)
        self.assertEqual(d2["allocated"]["dkcb_first"], dkcb1)
        # Không cho giảm tổng số bản xuống dưới số đang mượn
        r3 = self.client.post("/api/slims/save_record", json={
            "isbn": "9786040999001",
            "slims_record": {"Nhan đề (Tên sách)": "Sách SLiMS kiểm thử", "Số bản": 1},
        })
        self.assertEqual(r3.status_code, 400)

    def test_62_enrich_and_web_edit_reviewer_flags(self):
        sc = self.db.record_scan({"ocr_text": "Toán 10", "bin": "1R", "metadata": {"title": "Toán 10"}})
        self.db.update_scan_metadata(sc["id"], {"drive_file_id": "fid-1", "drive_url": "https://drive.example/1"}, merge=True, mark_reviewed=False)
        meta = self.db.get_scan_detail(sc["id"])["metadata"]
        self.assertEqual(meta.get("drive_file_id"), "fid-1")
        self.assertFalse(meta.get("edited_by_reviewer"))
        updated = self.db.update_scan_metadata(sc["id"], {"title": "Toán 10 mới"}, merge=True)
        self.assertEqual(updated["metadata"].get("title"), "Toán 10 mới")
        self.assertTrue(updated["metadata"].get("edited_by_reviewer"))
        self.assertTrue(updated["metadata"].get("reviewed_at"))

    def test_63_deleted_scan_tombstone_not_resurrected_by_csv_sync(self):
        csv_path = os.path.join(self.td.name, "scan_log.csv")
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            f.write("time,scan_id,ocr_text,bin,via,ocr_conf\n2026-01-01 10:00:00,uid-old-1,Sách cũ,1R,rule,0.9\n")
        self.db.sync_legacy_files(force=True)
        before = self.db.list_scans(per_page=50)["items"]
        self.assertTrue(any(x.get("scan_uid") == "uid-old-1" for x in before))
        rid = next(x["id"] for x in before if x.get("scan_uid") == "uid-old-1")
        self.assertTrue(self.db.delete_scan(rid))
        # Sửa CSV để chắc chắn sync chạy lại, nhưng không làm hồi sinh bản ghi đã xóa
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            f.write("time,scan_id,ocr_text,bin,via,ocr_conf\n2026-01-01 10:00:00,uid-old-1,Sách cũ,1R,rule,0.9\n2026-01-02 10:00:00,uid-new-2,Sách mới,2R,rule,0.8\n")
        self.db.sync_legacy_files(force=True)
        after = self.db.list_scans(per_page=50)["items"]
        uids = [x.get("scan_uid") for x in after]
        self.assertNotIn("uid-old-1", uids)
        self.assertIn("uid-new-2", uids)


if __name__ == "__main__":
    unittest.main()
