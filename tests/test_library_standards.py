#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import io
import os
import tempfile
import unittest

import openpyxl

from booksort.web import server_app as dashboard_server
from booksort.library import db as ldb
from booksort.library import standards as lstd
from booksort.library import slims_exporter as sx


class TestLibraryStandards(unittest.TestCase):
    def test_19_rows_classification(self):
        self.assertEqual(len(lstd.STANDARD_19_ROWS), 19)
        self.assertEqual(len({r["row_id"] for r in lstd.STANDARD_19_ROWS}), 19)

        self.assertEqual(lstd.classify_19_rows("Toán 12 tập 1")["row_id"], "D07")
        self.assertEqual(lstd.classify_19_rows("Vật lí 10")["bbk_code"], "5")
        self.assertEqual(lstd.classify_19_rows("Hóa học 11")["row_id"], "D07")
        self.assertEqual(lstd.classify_19_rows("Sinh học 10")["row_id"], "D07")
        self.assertEqual(lstd.classify_19_rows("Chủ nghĩa Mác - Lênin")["bbk_code"], "3K")
        self.assertEqual(lstd.classify_19_rows("Y học thường thức")["bbk_code"], "61")
        self.assertEqual(lstd.classify_19_rows("Nông nghiệp đại cương")["bbk_code"], "63")
        self.assertEqual(lstd.classify_19_rows("Thể dục thể thao")["bbk_code"], "7A")
        self.assertEqual(lstd.classify_19_rows("Ngữ văn 10")["row_id"], "D14")
        self.assertEqual(lstd.classify_19_rows("Lịch sử 11")["row_id"], "D15")
        self.assertEqual(lstd.classify_19_rows("Địa lí 10")["row_id"], "D16")
        self.assertEqual(lstd.classify_19_rows("Ca dao tục ngữ Việt Nam")["bbk_code"], "K")
        self.assertEqual(lstd.classify_19_rows("Tiểu thuyết Nhà giả kim")["row_id"], "D18")
        self.assertEqual(lstd.classify_19_rows("Truyện tranh thiếu nhi Doraemon")["bbk_code"], "Đ")
        self.assertEqual(lstd.classify_19_rows("Lập trình Python cơ bản")["row_id"], "D01")

    def test_aacr2_author_isbd_and_marc21(self):
        fa = lstd.format_aacr2_author("Paulo Coelho")
        self.assertTrue(fa["is_foreign"])
        self.assertEqual(fa["formatted"], "Coelho, Paulo")
        self.assertTrue(fa["cutter"].startswith("C"))

        va = lstd.format_aacr2_author("Trần Văn Hạo")
        self.assertFalse(va["is_foreign"])
        self.assertEqual(va["formatted"], "Trần Văn Hạo")

        rec = sx.build_single_slims_record(
            {
                "title": "Nhà giả kim",
                "author": "Paulo Coelho",
                "publisher": "Văn học",
                "publish_place": "H.",
                "publish_year": "2020",
                "page_count": "225",
                "size_cm": "20",
                "ddc": "800",
                "price_vnd": 79000,
            },
            dkcb_code="VH00001",
        )
        card = lstd.format_isbd_card(rec, isbn="9786049999999")
        self.assertIn("Nhà giả kim / Paulo Coelho", card)
        self.assertIn("H. : Văn học, 2020", card)
        self.assertIn("225 tr. ; 20 cm", card)

        mrk = lstd.build_marc21_text(rec, isbn="9786049999999", bbk_code="8", row_19_id="D14")
        for tag in ("=082", "=084", "=100", "=245", "=264", "=300", "=852"):
            self.assertIn(tag, mrk)

    def test_yearly_19_row_report_and_endpoints(self):
        biblio, _ = sx.build_slims_from_invoice(
            items=sx.INVOICE_00013695_ITEMS,
            header=sx.INVOICE_00013695_HEADER,
        )
        rep = lstd.build_yearly_19_row_report(biblio)
        self.assertEqual(rep["totals"]["titles_count"], 52)
        self.assertEqual(rep["totals"]["copies_count"], 1153)
        self.assertEqual(rep["totals"]["total_amount_vnd"], 17403000)
        self.assertEqual(rep["by_year"][0]["import_year"], "2026")
        self.assertEqual(rep["by_year"][0]["school_year"], "NH26-27")

        with tempfile.TemporaryDirectory() as tmp:
            db = ldb.LibraryDB(os.path.join(tmp, "test.db"), base_dir=tmp)
            try:
                from booksort.library import digitization as ld
                mgr = ld.InvoiceBatchManager(tmp)
                with mgr._lock:
                    mgr._state["items"] = [dict(it) for it in sx.INVOICE_00013695_ITEMS]
                    mgr._state["header"] = dict(sx.INVOICE_00013695_HEADER)
                    mgr._save_state_unlocked()
                app = dashboard_server.create_app(db=db)
                client = app.test_client()

                r19 = client.get("/api/slims/standard_19_rows?source=invoice")
                self.assertEqual(r19.status_code, 200)
                j19 = r19.get_json()
                self.assertTrue(j19["ok"])
                self.assertEqual(len(j19["rows_19"]), 19)
                self.assertEqual(j19["report"]["totals"]["copies_count"], 1153)

                rmrk = client.get("/api/export/marc21.mrk?source=invoice")
                self.assertEqual(rmrk.status_code, 200)
                self.assertIn("=245", rmrk.data.decode("utf-8"))

                rxls = client.get("/api/export/slims_report_19_rows.xlsx?source=invoice")
                self.assertEqual(rxls.status_code, 200)
                wb = openpyxl.load_workbook(io.BytesIO(rxls.data))
                self.assertEqual(wb.sheetnames, ["Bien_Muc_SLiMS", "Danh_Sach_DKCB", "Thong_Ke_19_Day_Nam"])
            finally:
                db.close()

    def test_extract_primary_author_chief_editor_only(self):
        p1, c1 = lstd.extract_primary_author(
            "Nghiêm Viết Hải (Tổng Chủ biên), Đoàn Chí Kiên (Chủ biên), Ngô Gia Bắc, Hoàng Quốc Huy",
            "Hoàng Việt Hoàng; Nguyễn Đức Lộc",
        )
        self.assertEqual(p1, "Nghiêm Viết Hải")
        self.assertIn("Đoàn Chí Kiên", c1)
        self.assertIn("Ngô Gia Bắc", c1)
        self.assertIn("Hoàng Việt Hoàng", c1)
        self.assertNotIn("Tổng Chủ biên", p1)
        self.assertEqual(lstd.vn_cutter_code(p1, mode="author"), "NGH304H")

        p2, c2 = lstd.extract_primary_author("Trần Văn A, Lê Thị B (Chủ biên), Phạm C")
        self.assertEqual(p2, "Lê Thị B")
        self.assertIn("Trần Văn A", c2)
        self.assertIn("Phạm C", c2)

    def test_edition_mismatch_and_ai_author_fallback(self):
        import numpy as np
        from booksort.library import digitization as ld

        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        # 1) Sách bản 2022 giá 17000 không được bị ghi đè thành 2026 / 11400 từ hóa đơn 2026
        res_2022 = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=sx.INVOICE_00013695_ITEMS,
            invoice_header=sx.INVOICE_00013695_HEADER,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "openrouter:qwen4",
                "fields": {
                    "nhan_de": "Giáo dục quốc phòng và an ninh 10",
                    "gia_bia": "17000",
                    "nam_xb": "2022",
                    "tac_gia_goi_y": "Nguyễn Thiện Minh",
                },
            },
        )
        self.assertEqual(res_2022["price_vnd"], 17000)
        self.assertEqual(res_2022["publish_year"], "2022")
        self.assertTrue(res_2022["edition_mismatch"])
        self.assertFalse(res_2022["matched_invoice"])
        self.assertEqual(res_2022["title_cutter"], "G108d")
        self.assertEqual(res_2022["author"], "Nguyễn Thiện Minh")
        self.assertEqual(res_2022["author_source"], "ai_cover_match")

        # 2) Bìa trước không in năm XB/giá -> không được tự điền 2026 từ hóa đơn
        res_front = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=sx.INVOICE_00013695_ITEMS,
            invoice_header=sx.INVOICE_00013695_HEADER,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "openrouter:qwen4",
                "fields": {
                    "nhan_de": "Giáo dục quốc phòng và an ninh 10",
                    "gia_bia": "",
                    "nam_xb": "",
                    "tac_gia_goi_y": "Nguyễn Thiện Minh",
                },
            },
        )
        self.assertEqual(res_front["publish_year"], "")
        self.assertIn("Bìa trước không in năm XB/giá bìa", res_front["edition_warning"])
        self.assertEqual(res_front["author"], "Nguyễn Thiện Minh")

    def test_lookup_official_vn_price_mocked(self):
        from booksort.data import book_lookup as bl

        class _MockResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload

            def json(self):
                return self._payload

        def _fake_get(url, headers=None, timeout=3.5):
            if "nxbkimdong.com.vn" in url:
                return _MockResp(200, {
                    "results": [
                        {"title": "Combo 5 cuốn Dế Mèn phiêu lưu ký", "price": "250.000₫", "url": "/combo"},
                        {"title": "Dế Mèn phiêu lưu ký", "price": "54.000₫", "url": "/de-men"},
                    ]
                })
            if "nhanam.vn" in url:
                return _MockResp(200, {
                    "results": [
                        {"title": "Nhà giả kim", "price": "79.000₫", "url": "/nha-gia-kim"},
                    ]
                })
            if "tiki.vn" in url:
                return _MockResp(200, {
                    "data": [
                        {"name": "Dế Mèn phiêu lưu ký (Bìa mềm)", "original_price": 60000, "price": 45000, "author_name": "Tô Hoài", "url_path": "de-men.html"},
                    ]
                })
            return _MockResp(404, {})

        r1 = bl.lookup_official_vn_price("Dế Mèn phiêu lưu ký", publisher="NXB Kim Đồng", get_fn=_fake_get)
        self.assertTrue(r1["found"])
        self.assertEqual(r1["price_vnd"], 54000)
        self.assertEqual(r1["source"], "nxbkimdong.com.vn")

        r2 = bl.lookup_official_vn_price("Nhà giả kim", publisher="Nhã Nam", get_fn=_fake_get)
        self.assertTrue(r2["found"])
        self.assertEqual(r2["price_vnd"], 79000)
        self.assertEqual(r2["source"], "nhanam.vn")

        # Kiểm tra endpoint /api/slims/lookup_price hoạt động (chấp nhận 400 khi thiếu tên sách)
        with tempfile.TemporaryDirectory() as tmp:
            db = ldb.LibraryDB(os.path.join(tmp, "test.db"), base_dir=tmp)
            try:
                app = dashboard_server.create_app(db=db)
                client = app.test_client()
                r_bad = client.get("/api/slims/lookup_price")
                self.assertEqual(r_bad.status_code, 400)
            finally:
                db.close()

    def test_extract_primary_author_chief_editor_only_dup2(self):
        p1, c1 = lstd.extract_primary_author(
            "Nghiêm Viết Hải (Tổng Chủ biên), Đoàn Chí Kiên (Chủ biên), Ngô Gia Bắc, Hoàng Quốc Huy",
            "Hoàng Việt Hoàng; Nguyễn Đức Lộc",
        )
        self.assertEqual(p1, "Nghiêm Viết Hải")
        self.assertIn("Đoàn Chí Kiên", c1)
        self.assertIn("Ngô Gia Bắc", c1)
        self.assertIn("Hoàng Việt Hoàng", c1)
        self.assertNotIn("Tổng Chủ biên", p1)
        self.assertEqual(lstd.vn_cutter_code(p1, mode="author"), "NGH304H")

        p2, c2 = lstd.extract_primary_author("Trần Văn A, Lê Thị B (Chủ biên), Phạm C")
        self.assertEqual(p2, "Lê Thị B")
        self.assertIn("Trần Văn A", c2)
        self.assertIn("Phạm C", c2)

    def test_official_vn_cutter_table_p98_103(self):
        # Quy tắc 3: vần thuần
        self.assertEqual(lstd.vn_cutter_code("An", mode="author"), "A105")
        self.assertEqual(lstd.vn_cutter_code("Ân", mode="author"), "Â121")
        self.assertEqual(lstd.vn_cutter_code("Uyên", mode="author"), "U527")
        self.assertEqual(lstd.vn_cutter_code("Yên", mode="author"), "Y603")
        # Quy tắc 4: GI / QU (bảng phụ âm chỉ có G, không có GI)
        self.assertEqual(lstd.vn_cutter_code("Giang", mode="author"), "G106")
        self.assertEqual(lstd.vn_cutter_code("Gì", mode="author"), "G300")
        self.assertEqual(lstd.vn_cutter_code("Giáo Dục Quốc Phòng Và An Ninh 10", mode="title"), "G108d")
        self.assertEqual(lstd.vn_cutter_code("Quít", mode="author"), "QU314")
        self.assertEqual(lstd.vn_cutter_code("Quyên", mode="author"), "QU603")
        # Quy tắc 6 & 7: Tác giả Việt Nam & Trung Quốc (chữ thứ 2 IN HOA theo TÊN / chữ cuối)
        self.assertEqual(lstd.vn_cutter_code("Phạm Hùng", mode="author"), "PH104H")
        self.assertEqual(lstd.vn_cutter_code("Phạm Thế Long", mode="author"), "PH104L")
        self.assertEqual(lstd.vn_cutter_code("Nguyễn Đình Thi", mode="author"), "NG527T")
        self.assertEqual(lstd.vn_cutter_code("Trần Văn Hạo", mode="author"), "TR121H")
        self.assertEqual(lstd.vn_cutter_code("Nam Cao", mode="author"), "N104C")
        self.assertEqual(lstd.vn_cutter_code("Nắng Mai Hồng", mode="author"), "N116H")
        self.assertEqual(lstd.vn_cutter_code("Xuân Diệu", mode="author"), "X502D")
        self.assertEqual(lstd.vn_cutter_code("Lưu Bạch Vũ", mode="author"), "L566V")
        self.assertEqual(lstd.vn_cutter_code("Hàn Tuyết Dã", mode="author"), "H105D")
        # Quy tắc 11 & 13: Tên sách & Cơ quan (chữ thứ 2 viết thường)
        self.assertEqual(lstd.vn_cutter_code("Đại số 10", mode="title"), "Đ103s")
        self.assertEqual(lstd.vn_cutter_code("Bảo quản các nông cụ", mode="title"), "B108q")
        self.assertEqual(lstd.vn_cutter_code("Bảo vệ máy móc nông nghiệp", mode="title"), "B108v")
        self.assertEqual(lstd.vn_cutter_code("Viện chăn nuôi", mode="org"), "V305c")
        self.assertEqual(lstd.vn_cutter_code("Viện trồng trọt", mode="org"), "V305t")
        # Quy tắc 12: Tên viết tắt
        self.assertEqual(lstd.vn_cutter_code("C", mode="author"), "C000")
        self.assertEqual(lstd.vn_cutter_code("CB", mode="author"), "C000B")
        self.assertEqual(lstd.vn_cutter_code("Đ.X", mode="author"), "Đ000X")
        self.assertEqual(lstd.vn_cutter_code("N.K.H", mode="author"), "N000K")

    def test_save_slims_record_allocates_dkcb_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = ldb.LibraryDB(os.path.join(tmp, "test.db"), base_dir=tmp)
            try:
                app = dashboard_server.create_app(db=db)
                client = app.test_client()
                r = client.post("/api/slims/save_record", json={
                    "isbn": "9786040123456",
                    "slims_record": {
                        "Nhan đề (Tên sách)": "Đại số 10",
                        "Tác giả chính": "Nguyễn Đình Thi",
                        "Đồng tác giả": "Trần Văn Hạo",
                        "Khổ cỡ (cm)": "24",
                        "Phụ chú 1": "Bộ giáo dục và Đào tạo",
                        "Số sổ ĐKTQ": "01/NH05-06",
                        "Sách Đọc Tại Chỗ": "Có",
                        "Nhà XB": "Giáo Dục",
                        "Năm XB": "2006",
                        "Số trang": "176",
                        "Mã P.Loại": "512",
                        "Giá Bìa": "6500",
                        "Số bản": 9,
                    },
                })
                self.assertEqual(r.status_code, 200)
                j = r.get_json()
                self.assertTrue(j["ok"])
                self.assertEqual(j["allocated"]["dkcb_first"], "GK00001")
                self.assertEqual(j["allocated"]["dkcb_range"], "(00001-00009)")
                self.assertEqual(j["allocated"]["next_dkcb_seq"], 10)
                self.assertEqual(j["slims_record"]["Mã hóa tên sách"], "Đ103s")
                self.assertEqual(j["saved_book"]["title"], "Đại số 10")

                # Lưu lại cùng ISBN không được lỗi 500
                r_dup = client.post("/api/slims/save_record", json={
                    "isbn": "9786040123456",
                    "slims_record": j["slims_record"],
                })
                self.assertEqual(r_dup.status_code, 200)

                # Xuất Excel phải giữ nguyên đủ trường SLiMS & 9 bản ĐKCB
                rx = client.get("/api/export/slims.xlsx")
                self.assertEqual(rx.status_code, 200)
                wb = openpyxl.load_workbook(io.BytesIO(rx.data))
                ws1 = wb["Bien_Muc_SLiMS"]
                headers = [c.value for c in ws1[1]]
                row2 = {headers[i]: ws1.cell(row=2, column=i + 1).value for i in range(len(headers))}
                self.assertEqual(row2["Đồng tác giả"], "Trần Văn Hạo")
                self.assertEqual(row2["Khổ cỡ (cm)"], "24")
                self.assertEqual(row2["Số sổ ĐKTQ"], "01/NH05-06")
                self.assertEqual(row2["Sách Đọc Tại Chỗ"], "Có")
                self.assertEqual(row2["Số bản"], 9)
                self.assertEqual(wb["Danh_Sach_DKCB"].max_row, 10)

                # Kiểm tra /api/slims/standard_13_bins đếm đúng sách trong DB
                r13 = client.get("/api/slims/standard_13_bins")
                self.assertEqual(r13.status_code, 200)
                self.assertGreaterEqual(sum(r13.get_json()["counts"].values()), 1)
            finally:
                db.close()

    def test_extract_primary_author_chief_editor_only_dup3(self):
        p1, c1 = lstd.extract_primary_author(
            "Nghiêm Viết Hải (Tổng Chủ biên), Đoàn Chí Kiên (Chủ biên), Ngô Gia Bắc, Hoàng Quốc Huy",
            "Hoàng Việt Hoàng; Nguyễn Đức Lộc",
        )
        self.assertEqual(p1, "Nghiêm Viết Hải")
        self.assertIn("Đoàn Chí Kiên", c1)
        self.assertIn("Ngô Gia Bắc", c1)
        self.assertIn("Hoàng Việt Hoàng", c1)
        self.assertNotIn("Tổng Chủ biên", p1)
        self.assertEqual(lstd.vn_cutter_code(p1, mode="author"), "NGH304H")

        p2, c2 = lstd.extract_primary_author("Trần Văn A, Lê Thị B (Chủ biên), Phạm C")
        self.assertEqual(p2, "Lê Thị B")
        self.assertIn("Trần Văn A", c2)
        self.assertIn("Phạm C", c2)

    def test_edition_mismatch_and_ai_author_fallback_dup2(self):
        import numpy as np
        from booksort.library import digitization as ld

        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        # 1) Sách bản 2022 giá 17000 không được bị ghi đè thành 2026 / 11400 từ hóa đơn 2026
        res_2022 = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=sx.INVOICE_00013695_ITEMS,
            invoice_header=sx.INVOICE_00013695_HEADER,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "openrouter:qwen4",
                "fields": {
                    "nhan_de": "Giáo dục quốc phòng và an ninh 10",
                    "gia_bia": "17000",
                    "nam_xb": "2022",
                    "tac_gia_goi_y": "Nguyễn Thiện Minh",
                },
            },
        )
        self.assertEqual(res_2022["price_vnd"], 17000)
        self.assertEqual(res_2022["publish_year"], "2022")
        self.assertTrue(res_2022["edition_mismatch"])
        self.assertFalse(res_2022["matched_invoice"])
        self.assertEqual(res_2022["title_cutter"], "G108d")
        self.assertEqual(res_2022["author"], "Nguyễn Thiện Minh")
        self.assertEqual(res_2022["author_source"], "ai_cover_match")

        # 2) Bìa trước không in năm XB/giá -> không được tự điền 2026 từ hóa đơn
        res_front = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=sx.INVOICE_00013695_ITEMS,
            invoice_header=sx.INVOICE_00013695_HEADER,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "openrouter:qwen4",
                "fields": {
                    "nhan_de": "Giáo dục quốc phòng và an ninh 10",
                    "gia_bia": "",
                    "nam_xb": "",
                    "tac_gia_goi_y": "Nguyễn Thiện Minh",
                },
            },
        )
        self.assertEqual(res_front["publish_year"], "")
        self.assertIn("Bìa trước không in năm XB/giá bìa", res_front["edition_warning"])
        self.assertEqual(res_front["author"], "Nguyễn Thiện Minh")

    def test_lookup_official_vn_price_mocked_dup2(self):
        from booksort.data import book_lookup as bl

        class _MockResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload

            def json(self):
                return self._payload

        def _fake_get(url, headers=None, timeout=3.5):
            if "nxbkimdong.com.vn" in url:
                return _MockResp(200, {
                    "results": [
                        {"title": "Combo 5 cuốn Dế Mèn phiêu lưu ký", "price": "250.000₫", "url": "/combo"},
                        {"title": "Dế Mèn phiêu lưu ký", "price": "54.000₫", "url": "/de-men"},
                    ]
                })
            if "nhanam.vn" in url:
                return _MockResp(200, {
                    "results": [
                        {"title": "Nhà giả kim", "price": "79.000₫", "url": "/nha-gia-kim"},
                    ]
                })
            if "tiki.vn" in url:
                return _MockResp(200, {
                    "data": [
                        {"name": "Dế Mèn phiêu lưu ký (Bìa mềm)", "original_price": 60000, "price": 45000, "author_name": "Tô Hoài", "url_path": "de-men.html"},
                    ]
                })
            return _MockResp(404, {})

        r1 = bl.lookup_official_vn_price("Dế Mèn phiêu lưu ký", publisher="NXB Kim Đồng", get_fn=_fake_get)
        self.assertTrue(r1["found"])
        self.assertEqual(r1["price_vnd"], 54000)
        self.assertEqual(r1["source"], "nxbkimdong.com.vn")

        r2 = bl.lookup_official_vn_price("Nhà giả kim", publisher="Nhã Nam", get_fn=_fake_get)
        self.assertTrue(r2["found"])
        self.assertEqual(r2["price_vnd"], 79000)
        self.assertEqual(r2["source"], "nhanam.vn")

        # Kiểm tra endpoint /api/slims/lookup_price hoạt động (chấp nhận 400 khi thiếu tên sách)
        with tempfile.TemporaryDirectory() as tmp:
            db = ldb.LibraryDB(os.path.join(tmp, "test.db"), base_dir=tmp)
            try:
                app = dashboard_server.create_app(db=db)
                client = app.test_client()
                r_bad = client.get("/api/slims/lookup_price")
                self.assertEqual(r_bad.status_code, 400)
            finally:
                db.close()

    def test_extract_primary_author_chief_editor_only_dup4(self):
        p1, c1 = lstd.extract_primary_author(
            "Nghiêm Viết Hải (Tổng Chủ biên), Đoàn Chí Kiên (Chủ biên), Ngô Gia Bắc, Hoàng Quốc Huy",
            "Hoàng Việt Hoàng; Nguyễn Đức Lộc",
        )
        self.assertEqual(p1, "Nghiêm Viết Hải")
        self.assertIn("Đoàn Chí Kiên", c1)
        self.assertIn("Ngô Gia Bắc", c1)
        self.assertIn("Hoàng Việt Hoàng", c1)
        self.assertNotIn("Tổng Chủ biên", p1)
        self.assertEqual(lstd.vn_cutter_code(p1, mode="author"), "NGH304H")

        p2, c2 = lstd.extract_primary_author("Trần Văn A, Lê Thị B (Chủ biên), Phạm C")
        self.assertEqual(p2, "Lê Thị B")
        self.assertIn("Trần Văn A", c2)
        self.assertIn("Phạm C", c2)

    def test_classify_book_size(self):
        self.assertEqual(lstd.classify_book_size("11 x 16 cm")["code"], "A")
        self.assertEqual(lstd.classify_book_size("14,5 x 20,5 cm")["code"], "B")
        self.assertEqual(lstd.classify_book_size("19 x 27 cm")["code"], "C")
        self.assertEqual(lstd.classify_book_size("28 x 35 cm")["code"], "D")
        self.assertEqual(lstd.classify_book_size("38 cm")["code"], "E")
        self.assertEqual(lstd.classify_book_size("")["code"], "")

    def test_voucher_xlsx_docx_and_dktq_lookup(self):
        import zipfile
        from booksort.library import slims_exporter as sx

        # 1) Excel voucher
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Số chứng từ: CT-9988"])
        ws.append(["Ngày chứng từ: 15/11/2026"])
        ws.append(["Nhà cung cấp: NXB Giáo Dục"])
        ws.append(["Nguồn cung cấp: Ngân sách"])
        ws.append(["Số sổ ĐKTQ: 02/NH26-27"])
        ws.append(["STT", "Tên sách", "Số bản", "Đơn giá", "Thành tiền"])
        ws.append([1, "Đại số 10", 12, 18000, 216000])
        xlsx_buf = io.BytesIO()
        wb.save(xlsx_buf)
        parsed_x = sx.parse_invoice_file_bytes("chungtu.xlsx", xlsx_buf.getvalue())
        self.assertEqual(parsed_x["header"]["invoice_no"], "CT-9988")
        self.assertEqual(parsed_x["header"]["invoice_date"], "15/11/2026")
        self.assertEqual(parsed_x["header"]["supplier"], "NXB Giáo Dục")
        self.assertEqual(parsed_x["header"]["supply_source"], "Ngân sách")
        self.assertEqual(parsed_x["items"][0]["qty"], 12)

        # 2) Word (.docx) voucher
        doc_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body>"
            "<w:p><w:r><w:t>Số chứng từ: CT-DOCX-01</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Ngày 20 tháng 11 năm 2026</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Nhà cung cấp: Fahasa</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Nguồn cung cấp: Tài trợ</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Số sổ ĐKTQ: 03/NH26-27</w:t></w:r></w:p>"
            "<w:tbl>"
            "<w:tr><w:tc><w:p><w:r><w:t>Tên sách</w:t></w:r></w:p></w:tc>"
            "<w:tc><w:p><w:r><w:t>Số bản</w:t></w:r></w:p></w:tc>"
            "<w:tc><w:p><w:r><w:t>Đơn giá</w:t></w:r></w:p></w:tc></w:tr>"
            "<w:tr><w:tc><w:p><w:r><w:t>Ngữ văn 10</w:t></w:r></w:p></w:tc>"
            "<w:tc><w:p><w:r><w:t>7</w:t></w:r></w:p></w:tc>"
            "<w:tc><w:p><w:r><w:t>21000</w:t></w:r></w:p></w:tc></w:tr>"
            "</w:tbl>"
            "</w:body></w:document>"
        )
        docx_buf = io.BytesIO()
        with zipfile.ZipFile(docx_buf, "w") as zf:
            zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
        parsed_w = sx.parse_invoice_file_bytes("chungtu.docx", docx_buf.getvalue())
        self.assertEqual(parsed_w["header"]["invoice_no"], "CT-DOCX-01")
        self.assertEqual(parsed_w["header"]["invoice_date"], "20/11/2026")
        self.assertEqual(parsed_w["header"]["supplier"], "Fahasa")
        self.assertEqual(parsed_w["items"][0]["raw_title"], "Ngữ văn 10")
        self.assertEqual(parsed_w["items"][0]["qty"], 7)

        # 3) Upload + reverse lookup API by Số sổ ĐKTQ
        with tempfile.TemporaryDirectory() as tmp:
            db = ldb.LibraryDB(os.path.join(tmp, "test.db"), base_dir=tmp)
            try:
                app = dashboard_server.create_app(db=db)
                client = app.test_client()
                ru = client.post(
                    "/api/digitize/batch/upload_voucher",
                    data={"file": (io.BytesIO(xlsx_buf.getvalue()), "chungtu.xlsx")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(ru.status_code, 200)
                rl = client.get("/api/slims/lookup_dktq?so_so_dktq=02/NH26-27&title=Đại%20số%2010")
                self.assertEqual(rl.status_code, 200)
                jl = rl.get_json()
                self.assertTrue(jl["found"])
                self.assertEqual(jl["invoice_no"], "CT-9988")
                self.assertEqual(jl["invoice_date"], "15/11/2026")
                self.assertEqual(jl["supplier"], "NXB Giáo Dục")
                self.assertEqual(jl["supply_source"], "Ngân sách")
                self.assertEqual(jl["copy_count"], 12)
            finally:
                db.close()

    def test_extract_primary_author_chief_editor_only_dup5(self):
        p1, c1 = lstd.extract_primary_author(
            "Nghiêm Viết Hải (Tổng Chủ biên), Đoàn Chí Kiên (Chủ biên), Ngô Gia Bắc, Hoàng Quốc Huy",
            "Hoàng Việt Hoàng; Nguyễn Đức Lộc",
        )
        self.assertEqual(p1, "Nghiêm Viết Hải")
        self.assertIn("Đoàn Chí Kiên", c1)
        self.assertIn("Ngô Gia Bắc", c1)
        self.assertIn("Hoàng Việt Hoàng", c1)
        self.assertNotIn("Tổng Chủ biên", p1)
        self.assertEqual(lstd.vn_cutter_code(p1, mode="author"), "NGH304H")

        p2, c2 = lstd.extract_primary_author("Trần Văn A, Lê Thị B (Chủ biên), Phạm C")
        self.assertEqual(p2, "Lê Thị B")
        self.assertIn("Trần Văn A", c2)
        self.assertIn("Phạm C", c2)

    def test_edition_mismatch_and_ai_author_fallback_dup3(self):
        import numpy as np
        from booksort.library import digitization as ld

        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        # 1) Sách bản 2022 giá 17000 không được bị ghi đè thành 2026 / 11400 từ hóa đơn 2026
        res_2022 = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=sx.INVOICE_00013695_ITEMS,
            invoice_header=sx.INVOICE_00013695_HEADER,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "openrouter:qwen4",
                "fields": {
                    "nhan_de": "Giáo dục quốc phòng và an ninh 10",
                    "gia_bia": "17000",
                    "nam_xb": "2022",
                    "tac_gia_goi_y": "Nguyễn Thiện Minh",
                },
            },
        )
        self.assertEqual(res_2022["price_vnd"], 17000)
        self.assertEqual(res_2022["publish_year"], "2022")
        self.assertTrue(res_2022["edition_mismatch"])
        self.assertFalse(res_2022["matched_invoice"])
        self.assertEqual(res_2022["title_cutter"], "G108d")
        self.assertEqual(res_2022["author"], "Nguyễn Thiện Minh")
        self.assertEqual(res_2022["author_source"], "ai_cover_match")

        # 2) Bìa trước không in năm XB/giá -> không được tự điền 2026 từ hóa đơn
        res_front = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=sx.INVOICE_00013695_ITEMS,
            invoice_header=sx.INVOICE_00013695_HEADER,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "openrouter:qwen4",
                "fields": {
                    "nhan_de": "Giáo dục quốc phòng và an ninh 10",
                    "gia_bia": "",
                    "nam_xb": "",
                    "tac_gia_goi_y": "Nguyễn Thiện Minh",
                },
            },
        )
        self.assertEqual(res_front["publish_year"], "")
        self.assertIn("Bìa trước không in năm XB/giá bìa", res_front["edition_warning"])
        self.assertEqual(res_front["author"], "Nguyễn Thiện Minh")

    def test_lookup_official_vn_price_mocked_dup3(self):
        from booksort.data import book_lookup as bl

        class _MockResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload

            def json(self):
                return self._payload

        def _fake_get(url, headers=None, timeout=3.5):
            if "nxbkimdong.com.vn" in url:
                return _MockResp(200, {
                    "results": [
                        {"title": "Combo 5 cuốn Dế Mèn phiêu lưu ký", "price": "250.000₫", "url": "/combo"},
                        {"title": "Dế Mèn phiêu lưu ký", "price": "54.000₫", "url": "/de-men"},
                    ]
                })
            if "nhanam.vn" in url:
                return _MockResp(200, {
                    "results": [
                        {"title": "Nhà giả kim", "price": "79.000₫", "url": "/nha-gia-kim"},
                    ]
                })
            if "tiki.vn" in url:
                return _MockResp(200, {
                    "data": [
                        {"name": "Dế Mèn phiêu lưu ký (Bìa mềm)", "original_price": 60000, "price": 45000, "author_name": "Tô Hoài", "url_path": "de-men.html"},
                    ]
                })
            return _MockResp(404, {})

        r1 = bl.lookup_official_vn_price("Dế Mèn phiêu lưu ký", publisher="NXB Kim Đồng", get_fn=_fake_get)
        self.assertTrue(r1["found"])
        self.assertEqual(r1["price_vnd"], 54000)
        self.assertEqual(r1["source"], "nxbkimdong.com.vn")

        r2 = bl.lookup_official_vn_price("Nhà giả kim", publisher="Nhã Nam", get_fn=_fake_get)
        self.assertTrue(r2["found"])
        self.assertEqual(r2["price_vnd"], 79000)
        self.assertEqual(r2["source"], "nhanam.vn")

        # Kiểm tra endpoint /api/slims/lookup_price hoạt động (chấp nhận 400 khi thiếu tên sách)
        with tempfile.TemporaryDirectory() as tmp:
            db = ldb.LibraryDB(os.path.join(tmp, "test.db"), base_dir=tmp)
            try:
                app = dashboard_server.create_app(db=db)
                client = app.test_client()
                r_bad = client.get("/api/slims/lookup_price")
                self.assertEqual(r_bad.status_code, 400)
            finally:
                db.close()

    def test_extract_primary_author_chief_editor_only_dup6(self):
        p1, c1 = lstd.extract_primary_author(
            "Nghiêm Viết Hải (Tổng Chủ biên), Đoàn Chí Kiên (Chủ biên), Ngô Gia Bắc, Hoàng Quốc Huy",
            "Hoàng Việt Hoàng; Nguyễn Đức Lộc",
        )
        self.assertEqual(p1, "Nghiêm Viết Hải")
        self.assertIn("Đoàn Chí Kiên", c1)
        self.assertIn("Ngô Gia Bắc", c1)
        self.assertIn("Hoàng Việt Hoàng", c1)
        self.assertNotIn("Tổng Chủ biên", p1)
        self.assertEqual(lstd.vn_cutter_code(p1, mode="author"), "NGH304H")

        p2, c2 = lstd.extract_primary_author("Trần Văn A, Lê Thị B (Chủ biên), Phạm C")
        self.assertEqual(p2, "Lê Thị B")
        self.assertIn("Trần Văn A", c2)
        self.assertIn("Phạm C", c2)

    def test_classify_19_rows_literary_work_with_author(self):
        r19 = lstd.classify_19_rows("Tôi thấy hoa vàng trên cỏ xanh", ddc="895.922", author="Nguyễn Nhật Ánh")
        self.assertEqual(r19["row_id"], "D18")
        self.assertIn("Tác phẩm văn học", r19["name"])


if __name__ == "__main__":
    unittest.main()
