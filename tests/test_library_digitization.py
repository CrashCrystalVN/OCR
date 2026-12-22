import os
import tempfile
import unittest

import pymupdf

from booksort.web import server_app as dashboard_server
from booksort.library import db as library_db
from booksort.library import digitization as ld


class TestLibraryDigitization(unittest.TestCase):
    def test_pillar1_batch_manager_and_reconciliation(self):
        with tempfile.TemporaryDirectory() as td:
            db = library_db.LibraryDB(db_path=os.path.join(td, "test.db"), base_dir=td)
            try:
                mgr = ld.InvoiceBatchManager(td)
                self.assertEqual(mgr.get_state()["items"], [])
                with mgr._lock:
                    mgr._state["items"] = [dict(it) for it in ld.sx.INVOICE_00013695_ITEMS]
                    mgr._state["header"] = dict(ld.sx.INVOICE_00013695_HEADER)
                    mgr._save_state_unlocked()
                st = mgr.update_settings(
                    so_so_dktq="02/NH26-27",
                    dkcb_prefix="TK",
                    next_dkcb_seq=101,
                    operation_mode="desk_scan",
                )
                self.assertEqual(st["so_so_dktq"], "02/NH26-27")
                self.assertEqual(st["dkcb_prefix"], "TK")
                self.assertEqual(st["next_dkcb_seq"], 101)
                self.assertEqual(st["operation_mode"], "desk_scan")

                # Kiểm tra nạp lại từ đĩa
                mgr2 = ld.InvoiceBatchManager(td)
                self.assertEqual(mgr2.get_state()["dkcb_prefix"], "TK")

                # Toán 10 tập 1 trên hóa đơn có qty=2 -> thêm 2 bản -> Đủ; Toán 10 tập 2 có qty=9 -> thêm 3 bản -> Thiếu 6
                db.create_book({"title": "Toán 10 tập 1", "subject": "Toán", "grade": "10", "total_copies": 2})
                db.create_book({"title": "Toán 10 tập 2", "subject": "Toán", "grade": "10", "total_copies": 3})

                rec = mgr2.reconcile_with_db(db)
                self.assertEqual(rec["summary"]["completed_titles"], 1)
                self.assertEqual(rec["summary"]["total_scanned_copies"], 5)
                by_code = {it["code"]: it for it in rec["items"]}
                self.assertEqual(by_code["G1HHXT001h26"]["status"], "Đủ")
                self.assertEqual(by_code["G1HHXT002h26"]["status"], "Thiếu 6")
            finally:
                db.close()

    def test_pillar2_isbn_validation_cip_parser_and_digitize(self):
        self.assertTrue(ld.validate_isbn13("9786040312341") or ld.validate_isbn13("978-604-0-00001-9") is False)
        # Tính check digit chuẩn cho 978604031234? -> 9786040312345 check:
        # 9*1+7*3+8*1+6*3+0*1+4*3+0*1+3*3+1*1+2*3+3*1+4*3 = 9+21+8+18+0+12+0+9+1+6+3+12 = 99 -> chk = (10-9)=1
        self.assertTrue(ld.validate_isbn13("9786040312341"))
        self.assertFalse(ld.validate_isbn13("9786040312342"))

        cip_sample = """
        Toán 10 tập 1 / Hà Huy Khoái (Tổng chủ biên), Cung Thế Anh... - H. : NXB Giáo dục Việt Nam, 2026.
        120 tr. ; 24 cm.
        ISBN 978-604-0-31234-1
        DDC 510
        """
        parsed = ld.parse_cip_text(cip_sample)
        self.assertEqual(parsed.get("title"), "Toán 10 tập 1")
        self.assertEqual(parsed.get("isbn"), "9786040312341")
        self.assertEqual(parsed.get("page_count"), "120")
        self.assertEqual(parsed.get("size_cm"), "24")
        self.assertEqual(parsed.get("publish_year"), "2026")
        self.assertEqual(parsed.get("ddc"), "510")

        dig = ld.digitize_book_image(
            img_bgr=None,
            ocr_text=cip_sample,
            invoice_items=ld.sx.INVOICE_00013695_ITEMS,
            invoice_header=ld.sx.INVOICE_00013695_HEADER,
        )
        self.assertTrue(dig["matched_invoice"])
        self.assertEqual(dig["invoice_code"], "G1HHXT001h26")
        self.assertEqual(dig["price_vnd"], 12800)
        self.assertEqual(dig["shelf_location"], "Kệ DDC 510")

    def test_pillar3_code128b_and_spine_labels_pdf(self):
        bits = ld.encode_code128b("GK00001")
        self.assertTrue(set(bits).issubset({"0", "1"}))
        # Start(11) + 7 chars(77) + Checksum(11) + Stop(13) = 112 modules
        self.assertEqual(len(bits), 112)

        sample_rows = [
            {"Số ĐKCB": f"GK{i:05d}", "Tên Sách": "Toán 10", "Tập": "Tập 1", "Mã P.Loại": "510"}
            for i in range(1, 46)
        ]
        pdf_bytes = ld.generate_spine_labels_pdf(sample_rows, max_labels=45)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        try:
            # 40 nhãn/trang -> 45 nhãn = 2 trang A4
            self.assertEqual(len(doc), 2)
            txt_p1 = doc[0].get_text()
            self.assertIn("GK00001", txt_p1)
            self.assertIn("510", txt_p1)
        finally:
            doc.close()

    def test_pillar4_dashboard_routes_quick_loan_and_opac_ddc(self):
        with tempfile.TemporaryDirectory() as td:
            db = library_db.LibraryDB(db_path=os.path.join(td, "test.db"), base_dir=td)
            try:
                mgr = ld.InvoiceBatchManager(td)
                with mgr._lock:
                    mgr._state["items"] = [dict(it) for it in ld.sx.INVOICE_00013695_ITEMS]
                    mgr._state["header"] = dict(ld.sx.INVOICE_00013695_HEADER)
                    mgr._save_state_unlocked()
                app = dashboard_server.create_app(db=db)
                client = app.test_client()

                # 1. Settings & Batch
                r_set = client.post("/api/digitize/batch/settings", json={
                    "operation_mode": "desk_scan",
                    "dkcb_prefix": "GK",
                    "so_so_dktq": "01/NH26-27",
                })
                self.assertEqual(r_set.status_code, 200)
                self.assertEqual(r_set.get_json()["settings"]["operation_mode"], "desk_scan")

                # 2. Scan CIP text & save to DB
                r_scan = client.post("/api/digitize/scan_image", json={
                    "ocr_text": "Vật lí 10 (Kết nối tri thức với cuộc sống)\nISBN 978-604-0-31234-1",
                    "save_to_db": True,
                })
                self.assertEqual(r_scan.status_code, 200)
                d_scan = r_scan.get_json()
                self.assertTrue(d_scan["digitized"]["matched_invoice"])
                self.assertIsNotNone(d_scan["saved_book"])

                # 3. OPAC public catalog trả về DDC & shelf_location
                r_pub = client.get("/api/public/catalog")
                self.assertEqual(r_pub.status_code, 200)
                items_pub = r_pub.get_json()["items"]
                self.assertGreaterEqual(len(items_pub), 1)
                self.assertEqual(items_pub[0]["ddc"], "530")
                self.assertEqual(items_pub[0]["shelf_location"], "Kệ DDC 530")

                # 4. 1-touch Quick Borrow & Return qua ISBN
                r_b = client.post("/api/loans/quick_scan", json={
                    "action": "borrow",
                    "dkcb_or_isbn": "9786040312341",
                    "borrower_name": "Nguyễn Văn An",
                    "borrower_class": "10/1",
                })
                self.assertEqual(r_b.status_code, 201)
                self.assertEqual(r_b.get_json()["loan"]["status"], "BORROWED")

                r_ret = client.post("/api/loans/quick_scan", json={
                    "action": "return",
                    "dkcb_or_isbn": "9786040312341",
                    "condition": "Tốt",
                })
                self.assertEqual(r_ret.status_code, 200)
                self.assertEqual(r_ret.get_json()["loan"]["status"], "RETURNED")

                # 5. Export Spine Labels PDF
                r_pdf = client.get("/api/export/spine_labels.pdf?source=invoice&limit=10")
                self.assertEqual(r_pdf.status_code, 200)
                self.assertEqual(r_pdf.mimetype, "application/pdf")
                self.assertTrue(r_pdf.data.startswith(b"%PDF"))
            finally:
                db.close()

    def test_digitize_book_image_with_vision_and_slims_record(self):
        import numpy as np
        dummy_img = np.zeros((100, 100, 3), dtype=np.uint8)

        def fake_vision(im):
            return {
                "ok": True,
                "via": "OpenRouter (qwen/qwen4-35b-a3b)",
                "t_api_ms": 812,
                "fields": {
                    "nhan_de": "Đại số 10",
                    "dong_tac_gia": "Trần Văn Hạo (Tổng chủ biên)",
                    "nha_xb": "Giáo Dục",
                    "nam_xb": "2006",
                    "so_trang": "176",
                    "kho_co_cm": "24",
                    "ma_pl_ddc": "512",
                    "gia_bia": "6500",
                    "mon_hoc": "Toán",
                    "lop": "10",
                    "la_sgk": True,
                },
            }

        dig = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=[],
            vision_fn=fake_vision,
            so_so_dktq="01/NH05-06",
            dkcb_code="GK00001",
        )
        self.assertTrue(dig["vision_used"])
        self.assertEqual(dig["standard_bin_13"]["code"], "N11")
        self.assertEqual(dig["slims_record"]["Nhan đề (Tên sách)"], "Đại số 10")
        self.assertEqual(dig["slims_record"]["Mã P.Loại"], "512")
        self.assertEqual(dig["slims_record"]["Số sổ ĐKTQ"], "01/NH05-06")
        self.assertEqual(dig["slims_record"]["Mã ĐKCB"], "GK00001")

    def test_slims_fixes_price_parse_title_keep_isbn_lookup_and_merge(self):
        import numpy as np
        from booksort.data import book_lookup as bl
        from booksort.library import slims_exporter as sx

        # 1. Parse giá đa định dạng
        self.assertEqual(ld._parse_price_vnd_safe("24.000 đ"), 24000)
        self.assertEqual(ld._parse_price_vnd_safe("24000.0"), 24000)
        self.assertEqual(ld._parse_price_vnd_safe("Giá bìa: 18,500đ"), 18500)

        # 2. Chống khớp nhầm lớp, tập, SBT, bộ sách
        self.assertEqual(bl._score_book_match("Toán 10", "Toán 11"), 0.0)
        self.assertEqual(bl._score_book_match("Toán 10 Tập 1", "Toán 10 Tập 2"), 0.0)
        self.assertEqual(bl._score_book_match("Toán 10", "Sách bài tập Toán 10"), 0.0)
        self.assertEqual(bl._score_book_match("Toán 10 Kết nối tri thức", "Toán 10 Chân trời sáng tạo"), 0.0)
        self.assertIsNone(sx.match_scanned_book_to_invoice("Sách bài tập Toán 10 Tập 1"))

        # 3. Không tra giá bằng ISBN thuần số
        pr_isbn = bl.lookup_official_vn_price("9786040312341")
        self.assertFalse(pr_isbn["found"])

        # 4. Giữ nguyên nhan đề từ Vision, không bị ext_meta rút gọn và truyền đủ title vào lookup_fn
        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        captured_kwargs = {}

        def _fake_lookup(q, title="", publisher="", isbn=""):
            captured_kwargs.update({"q": q, "title": title, "publisher": publisher, "isbn": isbn})
            return {"found": True, "title": "Toán 10", "author": "Hà Huy Khoái", "price_vnd": 22000}

        front_res = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=[],
            lookup_fn=_fake_lookup,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "Gemini",
                "fields": {
                    "nhan_de": "Toán 10 - Tập 1 (Kết nối tri thức)",
                    "nha_xb": "Giáo dục Việt Nam",
                    "isbn": "9786040312341",
                    "la_sgk": True,
                },
            },
        )
        self.assertEqual(captured_kwargs.get("title"), "Toán 10 - Tập 1 (Kết nối tri thức)")
        self.assertEqual(captured_kwargs.get("isbn"), "9786040312341")
        self.assertEqual(front_res["title"], "Toán 10")  # parse_title_components tách phần trước dấu '-'
        self.assertEqual(front_res["volume"], "Tập 1")
        self.assertEqual(front_res["price_vnd"], 22000)

        # 5. Gộp bìa trước + bìa sau/CIP
        base = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=[],
            vision_fn=lambda _im: {
                "ok": True,
                "via": "OpenRouter",
                "fields": {
                    "nhan_de": "Vật lí 10",
                    "tac_gia_goi_y": "Tác Giả Gợi Ý",
                    "la_sgk": True,
                },
            },
        )
        patch = ld.digitize_book_image(
            img_bgr=None,
            ocr_text="Vật lí 10 / Vũ Văn Hùng (Tổng chủ biên). - H. : NXB Giáo dục Việt Nam, 2023.\n136 tr. ; 24 cm.\nISBN 978-604-0-31234-1",
            invoice_items=[],
            vision_fn=None,
        )
        patch["price_vnd"] = 25000
        patch["price_source"] = "cover"
        merged = ld.merge_slims_scans(base, patch, so_so_dktq="01/NH26-27", dkcb_code="GK00010")
        self.assertEqual(merged["isbn"], "9786040312341")
        self.assertEqual(merged["price_vnd"], 25000)
        self.assertEqual(merged["author"], "Vũ Văn Hùng")
        self.assertEqual(merged["publish_year"], "2023")
        self.assertEqual(merged["page_count"], "136")
        self.assertEqual(merged["slims_record"]["Giá Bìa"], 25000)
        self.assertEqual(merged["slims_record"]["Tác giả chính"], "Vũ Văn Hùng")

    def test_toan11_kntt_invoice_price_and_chief_author_override_and_google_threshold(self):
        import numpy as np
        from booksort.data import book_lookup as bl

        # 1. Chặn sách tham khảo 'Học Tốt Toán 11'
        self.assertEqual(bl._score_book_match("Toán 11", "Học Tốt Toán 11"), 0.0)

        # 2. Chặn kết quả Google Books không liên quan
        class _FakeResp:
            status_code = 200
            def json(self):  # noqa: F811
                return {"items": [{"volumeInfo": {"title": "Grial 148 Tomo XXXVIII 2000", "language": "gl"}}]}

        gb_res = bl.lookup_google_books("Toán 11", get_fn=lambda *a, **kw: _FakeResp())
        self.assertFalse(gb_res["found"])

        # 3. Toán 11 Tập 1 (Kết nối tri thức) có hóa đơn 16200đ -> ưu tiên giá hóa đơn thay vì 108000đ và tác giả Hà Huy Khoái thay vì Nguyễn Bá Kim
        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        res = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=ld.sx.INVOICE_00013695_ITEMS,
            invoice_header=ld.sx.INVOICE_00013695_HEADER,
            lookup_fn=lambda q, **kw: {"found": True, "title": "Học Tốt Toán 11", "price_vnd": 108000, "author": "Nguyễn Bá Kim"},
            vision_fn=lambda _im: {
                "ok": True,
                "via": "OpenRouter",
                "fields": {
                    "nhan_de": "Toán 11",
                    "tap": "Tập một",
                    "bo_sach": "Kết nối tri thức với cuộc sống",
                    "tac_gia_goi_y": "Nguyễn Bá Kim",
                    "la_sgk": True,
                },
            },
        )
        self.assertTrue(res["matched_invoice"])
        self.assertEqual(res["price_vnd"], 16200)
        self.assertEqual(res["price_source"], "invoice")
        self.assertEqual(res["author"], "Hà Huy Khoái")
        self.assertEqual(res["author_source"], "kntt_ct2018")

    def test_cover_similarity_web_match_and_ai_web_enrich(self):
        import cv2
        import numpy as np
        from booksort.data import book_lookup as bl

        # 1. Tạo 2 ảnh bìa giả lập: xanh dương (giống ảnh chụp) và đỏ (khác bìa)
        cam_img = np.zeros((160, 120, 3), dtype=np.uint8)
        cam_img[:, :] = (200, 90, 20)  # BGR xanh dương
        cv2.rectangle(cam_img, (20, 30), (100, 60), (255, 255, 255), -1)

        blue_thumb = cam_img.copy()
        red_thumb = np.zeros((160, 120, 3), dtype=np.uint8)
        red_thumb[:, :] = (20, 30, 210)  # BGR đỏ
        _, ok_b = cv2.imencode(".jpg", blue_thumb)
        _, ok_r = cv2.imencode(".jpg", red_thumb)

        sim_blue = bl.compute_cover_similarity(cam_img, ok_b.tobytes())
        sim_red = bl.compute_cover_similarity(cam_img, ok_r.tobytes())
        self.assertGreater(sim_blue, sim_red)
        self.assertGreater(sim_blue, 0.75)

        # 2. lookup_slims_web_match chọn đúng ứng viên có bìa giống hơn và lấy đủ tác giả + đồng tác giả + số trang + khổ cỡ
        class _MockResp:
            def __init__(self, status_code, payload=None, content=b""):
                self.status_code = status_code
                self._payload = payload or {}
                self.content = content
                self.text = ""
            def json(self):  # noqa: F811
                return self._payload

        def _fake_get(url, params=None, headers=None, timeout=3.0, **kw):
            if "tiki.vn/api/v2/products?" in url:
                return _MockResp(200, {
                    "data": [
                        {"id": 101, "name": "Đắc Nhân Tâm (Bản cũ)", "original_price": 86000, "thumbnail_url": "https://img.test/red.jpg", "url_path": "dnt-old.html"},
                        {"id": 202, "name": "Đắc Nhân Tâm", "original_price": 86000, "thumbnail_url": "https://img.test/blue.jpg", "url_path": "dnt-new.html"},
                    ]
                })
            if "tiki.vn/api/v2/products/202" in url:
                return _MockResp(200, {
                    "original_price": 86000,
                    "authors": [{"name": "Dale Carnegie"}, {"name": "Nguyễn Hiến Lê"}],
                    "specifications": [{"attributes": [
                        {"code": "publisher_vn", "value": "NXB Tổng Hợp TP.HCM"},
                        {"code": "publication_date", "value": "2023-05-01"},
                        {"code": "number_of_page", "value": "320"},
                        {"code": "dimensions", "value": "14.5 x 20.5 cm"},
                        {"code": "isbn13", "value": "9786043441234"},
                    ]}],
                })
            if "red.jpg" in url:
                return _MockResp(200, content=ok_r.tobytes())
            if "blue.jpg" in url:
                return _MockResp(200, content=ok_b.tobytes())
            return _MockResp(404)

        w_res = bl.lookup_slims_web_match("Đắc Nhân Tâm", img_bgr=cam_img, get_fn=_fake_get)
        self.assertTrue(w_res["found"])
        self.assertEqual(w_res["author"], "Dale Carnegie")
        self.assertEqual(w_res["co_authors"], "Nguyễn Hiến Lê")
        self.assertEqual(w_res["page_count"], "320")
        self.assertEqual(w_res["size_cm"], "14.5 x 20.5")
        self.assertEqual(w_res["publish_year"], "2023")
        self.assertEqual(w_res["isbn"], "9786043441234")

        # 3. digitize_book_image dùng web_enrich_fn khi thiếu tác giả/đồng tác giả
        dig = ld.digitize_book_image(
            img_bgr=cam_img,
            invoice_items=[],
            vision_fn=lambda _im: {"ok": True, "via": "OpenRouter", "fields": {"nhan_de": "Đắc Nhân Tâm", "la_sgk": False}},
            lookup_fn=lambda q, **kw: None,
            web_enrich_fn=lambda _im, _init: {
                "ok": True,
                "via": "OpenRouter Web (qwen/qwen4-35b-a3b)",
                "fields": {
                    "tac_gia_chinh": "Dale Carnegie",
                    "dong_tac_gia": "Nguyễn Hiến Lê",
                    "nha_xb": "NXB Tổng Hợp TP.HCM",
                    "nam_xb": "2023",
                    "so_trang": "320",
                    "kho_co_cm": "14.5 x 20.5",
                    "gia_bia": "86000",
                    "nguon_tra_cuu": "tiki.vn",
                },
            },
        )
        self.assertEqual(dig["author"], "Dale Carnegie")
        self.assertEqual(dig["co_authors"], "Nguyễn Hiến Lê")
        self.assertEqual(dig["author_source"], "ai_web_search")
        self.assertEqual(dig["price_vnd"], 86000)
        self.assertEqual(dig["page_count"], "320")
        self.assertEqual(dig["size_cm"], "14.5 x 20.5")
        self.assertIsNotNone(dig["web_match_info"])

    def test_gdqp10_grade_merge_invoice_fast_path_and_google_filter(self):
        import numpy as np
        from booksort.data import book_lookup as bl

        # 1. Google Books chặn sách rác 'Cẩm nang pháp luật chuyên ngành quốc phòng...'
        class _FakeResp:
            status_code = 200
            def json(self):  # noqa: F811
                return {"items": [{"volumeInfo": {"title": "Cẩm nang pháp luật chuyên ngành quốc phòng và quân đội nhân dân Việt Nam"}}]}

        gb = bl.lookup_google_books("Giáo dục quốc phòng và an ninh 10", get_fn=lambda *a, **kw: _FakeResp())
        self.assertFalse(gb["found"])

        # 2. Tự ghép lop='10' vào nhan_de và fast-path hóa đơn (không gọi lookup_fn / web_enrich_fn thừa)
        called = {"lookup": 0, "web": 0}
        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        res = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=ld.sx.INVOICE_00013695_ITEMS,
            invoice_header=ld.sx.INVOICE_00013695_HEADER,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "OpenRouter",
                "fields": {
                    "nhan_de": "Giáo dục quốc phòng và an ninh",
                    "lop": "10",
                    "bo_sach": "Kết nối tri thức với cuộc sống",
                    "la_sgk": True,
                },
            },
            lookup_fn=lambda *a, **kw: called.__setitem__("lookup", called["lookup"] + 1) or None,
            web_enrich_fn=lambda *a, **kw: called.__setitem__("web", called["web"] + 1) or None,
        )
        self.assertTrue(res["matched_invoice"])
        self.assertEqual(res["invoice_code"], "G3HHXP001a26")
        self.assertEqual(res["price_vnd"], 11400)
        self.assertEqual(res["author"], "Nguyễn Thiện Minh")
        self.assertEqual(called["lookup"], 0)
        self.assertEqual(called["web"], 0)

    def test_save_slims_book_to_db_duplicate_isbn_fallback(self):
        import tempfile
        import os
        from booksort.library import db as ldb

        with tempfile.TemporaryDirectory() as tmp:
            db = ldb.LibraryDB(os.path.join(tmp, "test.db"))
            try:
                info1 = {
                    "isbn": "9786041234567",
                    "title": "Tôi thấy hoa vàng trên cỏ xanh",
                    "author": "Nguyễn Nhật Ánh",
                    "publisher": "NXB Trẻ",
                    "publish_year": "2018",
                    "price_vnd": 85000,
                    "page_count": "368",
                    "ddc": "895.922",
                    "shelf_location_detail": "Kệ K - Tầng 2 - Ô 1",
                    "slims_record": {"Nhan đề (Tên sách)": "Tôi thấy hoa vàng trên cỏ xanh"},
                    "standard_row_19": {"row_id": "D18", "bbk_code": "K"},
                }
                b1 = ld.save_slims_book_to_db(db, info1, dkcb_alloc={"dkcb_first": "VH00001", "dkcb_range": "(00001)"})
                info2 = dict(info1, slims_record=dict(info1["slims_record"]))
                b2 = ld.save_slims_book_to_db(db, info2, dkcb_alloc={"dkcb_first": "VH00002", "dkcb_range": "(00002)"})
                self.assertIsNotNone(b1["id"])
                self.assertIsNotNone(b2["id"])
                # Cùng ISBN: ghi thêm bản vật lý vào đầu sách hiện có, giữ nguyên ISBN và DKCB
                self.assertEqual(b1["id"], b2["id"])
                self.assertEqual(b2["isbn"], "9786041234567")
                self.assertEqual(b2["total_copies"], 2)
                self.assertEqual(b2["available_copies"], 2)
                import json as _json
                merged_json = b2.get("slims_json") or {}
                if isinstance(merged_json, str):
                    merged_json = _json.loads(merged_json or "{}")
                self.assertEqual(merged_json.get("Mã ĐKCB"), "VH00001")
                self.assertIn("VH00002", merged_json.get("Mã ĐKCB bổ sung", ""))
                self.assertEqual(b2["shelf_location"], "Kệ K - Tầng 2 - Ô 1")
                self.assertEqual(info2["dkcb_scanned"], "VH00002")

                # Cùng một thao tác lưu (save_uid) gửi lại không tạo thêm bản / không cộng số bản
                info_op = {
                    "save_uid": "op-test-0001",
                    "isbn": "9786047654321",
                    "title": "Sách cùng thao tác lưu",
                    "slims_record": {"Nhan đề (Tên sách)": "Sách cùng thao tác lưu"},
                }
                s1 = ld.save_slims_book_to_db(
                    db, info_op, dkcb_alloc={"dkcb_first": "VH00003", "dkcb_range": "(00003)"},
                    save_uid="op-test-0001",
                )
                info_op2 = dict(info_op, slims_record=dict(info_op["slims_record"]), price_vnd=50000)
                s2 = ld.save_slims_book_to_db(
                    db, info_op2, dkcb_alloc={"dkcb_first": "VH00004", "dkcb_range": "(00004)"},
                    save_uid="op-test-0001",
                )
                self.assertEqual(s1["id"], s2["id"])
                self.assertEqual(s2["total_copies"], 1)
                self.assertEqual(s2["available_copies"], 1)
                self.assertEqual(s2["isbn"], "9786047654321")
            finally:
                db.close()

    def test_call_lookup_fn_flex_passes_context_without_duplicate_title(self):
        calls = []

        def lookup(title, publisher="", isbn="", img_bgr=None, author="", curriculum=""):
            calls.append((title, publisher, isbn, img_bgr, author, curriculum))
            return {"found": True, "title": title}

        res = ld._call_lookup_fn_flex(
            lookup, "Toán 10", title="Toán 10", publisher="NXB GD", isbn="9786040000001",
            img_bgr="IMG", author="NXB GD", curriculum="ct2018",
        )
        self.assertTrue(res.get("found"))
        self.assertEqual(calls, [("Toán 10", "NXB GD", "9786040000001", "IMG", "NXB GD", "ct2018")])


if __name__ == "__main__":
    unittest.main()
