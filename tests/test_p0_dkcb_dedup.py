# -*- coding: utf-8 -*-
"""Kiểm thử hồi quy P0 (cấp bổ sung ĐKCB & Mã Đoạn khi tăng số bản) và P1 (chống trùng Web khi thiếu ISBN & save_uid)."""

import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from booksort.web import server_app as dash
from booksort.library import db as ldb
from booksort.library import digitization as ld
from booksort.library import slims_exporter as sx
from booksort.library import dkcb_utils


class TestP0DkcbAndWebDedup(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.td.name, "test_library.db")
        self.db = ldb.LibraryDB(db_path=self.db_path, base_dir=self.td.name)
        self.app = dash.create_app(self.db)
        self.client = self.app.test_client()

    def tearDown(self):
        self.db.close()
        self.td.cleanup()

    def _dkcb_rows(self, book_id: int) -> list[str]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT dkcb FROM dkcb_registry WHERE book_id = ? ORDER BY rowid ASC",
                (int(book_id),),
            ).fetchall()
        return [r["dkcb"] for r in rows]

    def test_p0_update_book_and_put_expand_copies_allocates_dkcb_and_ma_doan(self):
        # Tạo sách ban đầu 3 bản có 3 ĐKCB GK00001..GK00003
        book = self.db.create_book({
            "title": "Toán 10 Tập 1",
            "isbn": "9786040310001",
            "author": "Hà Huy Khoái",
            "publisher": "NXB Giáo dục Việt Nam",
            "total_copies": 3,
            "available_copies": 3,
            "slims_json": {
                "Nhan đề (Tên sách)": "Toán 10 Tập 1",
                "Mã ĐKCB": "GK00001",
                "Mã ĐKCB bổ sung": "GK00002, GK00003",
                "Mã Đoạn": "(GK00001-GK00003)",
                "Số bản": 3,
            },
        })
        self.assertEqual(self._dkcb_rows(book["id"]), ["GK00001", "GK00002", "GK00003"])

        # Tăng lên 5 bản qua PUT /api/books/<id> -> tự cấp GK00004, GK00005 (bỏ qua GK00001..GK00003 đã dùng)
        resp = self.client.put(f"/api/books/{book['id']}", json={"total_copies": 5})
        self.assertEqual(resp.status_code, 200)
        updated = resp.get_json()["item"]
        self.assertEqual(updated["total_copies"], 5)
        self.assertEqual(updated["available_copies"], 5)

        reg_codes = self._dkcb_rows(book["id"])
        self.assertEqual(reg_codes, ["GK00001", "GK00002", "GK00003", "GK00004", "GK00005"])

        sj = json.loads(updated["slims_json"])
        self.assertEqual(sj["Số bản"], 5)
        self.assertEqual(sj["Mã ĐKCB"], "GK00001")
        all_codes = sx.collect_dkcb_codes(sj.get("Mã ĐKCB"), sj.get("Mã ĐKCB bổ sung"))
        self.assertEqual(all_codes, ["GK00001", "GK00002", "GK00003", "GK00004", "GK00005"])
        self.assertEqual(sj["Mã Đoạn"], "(GK00001-GK00005)")

    def test_p0_non_contiguous_dkcb_segments_and_save_slims_book_to_db_merge(self):
        b1 = ld.save_slims_book_to_db(
            self.db,
            {"title": "Sách A", "isbn": "9786040310011", "slims_record": {}},
            dkcb_alloc={"dkcb_first": "GK00001", "dkcb_list": ["GK00001", "GK00002", "GK00003"]},
            copy_count=3,
            save_uid="a-init",
        )
        # Đầu sách khác lấy GK00004 ở giữa
        ld.save_slims_book_to_db(
            self.db,
            {"title": "Sách B", "isbn": "9786040310012", "slims_record": {}},
            dkcb_alloc={"dkcb_first": "GK00004", "dkcb_list": ["GK00004"]},
            copy_count=1,
            save_uid="b-init",
        )
        # Nối thêm 2 bản GK00005, GK00006 cho Sách A -> Mã Đoạn phải cập nhật thành 2 đoạn liên tiếp
        b1_more = ld.save_slims_book_to_db(
            self.db,
            {"title": "Sách A", "isbn": "9786040310011", "slims_record": {}},
            dkcb_alloc={"dkcb_first": "GK00005", "dkcb_list": ["GK00005", "GK00006"]},
            copy_count=2,
            save_uid="a-more",
        )
        self.assertEqual(b1_more["id"], b1["id"])
        self.assertEqual(b1_more["total_copies"], 5)
        self.assertEqual(
            self._dkcb_rows(b1["id"]),
            ["GK00001", "GK00002", "GK00003", "GK00005", "GK00006"],
        )
        sj = json.loads(b1_more["slims_json"])
        self.assertEqual(sj["Số bản"], 5)
        self.assertEqual(sj["Mã Đoạn"], "(GK00001-GK00003), (GK00005-GK00006)")

    def test_p0_slims_save_record_upgrade_3_to_5_with_and_without_isbn(self):
        # 1) Có ISBN: lưu 3 bản rồi nâng lên 5 bản
        r1 = self.client.post("/api/slims/save_record", json={
            "isbn": "9786040999111",
            "slims_record": {"Nhan đề (Tên sách)": "Vật lí 10", "Tác giả chính": "Vũ Văn Hùng", "Số bản": 3},
        })
        self.assertEqual(r1.status_code, 200)
        d1 = r1.get_json()
        book_id = d1["saved_book"]["id"]
        self.assertEqual(self._dkcb_rows(book_id), ["GK00001", "GK00002", "GK00003"])

        r2 = self.client.post("/api/slims/save_record", json={
            "isbn": "9786040999111",
            "slims_record": {"Nhan đề (Tên sách)": "Vật lí 10", "Tác giả chính": "Vũ Văn Hùng", "Số bản": 5},
        })
        self.assertEqual(r2.status_code, 200)
        d2 = r2.get_json()
        self.assertEqual(d2["saved_book"]["id"], book_id)
        self.assertEqual(d2["saved_book"]["total_copies"], 5)
        self.assertEqual(self._dkcb_rows(book_id), ["GK00001", "GK00002", "GK00003", "GK00004", "GK00005"])
        self.assertEqual(d2["slims_record"]["Số bản"], 5)
        self.assertEqual(d2["slims_record"]["Mã Đoạn"], "(GK00001-GK00005)")
        self.assertEqual(self.db.list_books()["total"], 1)

        # 2) Không có ISBN và không có save_uid: lưu 3 bản rồi nâng lên 5 bản -> không tạo đầu sách thứ 2
        s1 = self.client.post("/api/slims/save_record", json={
            "slims_record": {
                "Nhan đề (Tên sách)": "Hóa học 10",
                "Tác giả chính": "Lê Kim Long",
                "Nhà XB": "NXB Giáo dục Việt Nam",
                "Năm XB": "2024",
                "Số bản": 3,
            },
        })
        self.assertEqual(s1.status_code, 200)
        b2_id = s1.get_json()["saved_book"]["id"]
        self.assertNotEqual(b2_id, book_id)
        self.assertEqual(self._dkcb_rows(b2_id), ["GK00006", "GK00007", "GK00008"])

        s2 = self.client.post("/api/slims/save_record", json={
            "slims_record": {
                "Nhan đề (Tên sách)": "Hóa học 10",
                "Tác giả chính": "Lê Kim Long",
                "Nhà XB": "NXB Giáo dục Việt Nam",
                "Năm XB": "2024",
                "Số bản": 5,
            },
        })
        self.assertEqual(s2.status_code, 200)
        sd2 = s2.get_json()
        self.assertEqual(sd2["saved_book"]["id"], b2_id)
        self.assertEqual(sd2["saved_book"]["total_copies"], 5)
        self.assertEqual(self._dkcb_rows(b2_id), ["GK00006", "GK00007", "GK00008", "GK00009", "GK00010"])
        self.assertEqual(sd2["slims_record"]["Mã Đoạn"], "(GK00006-GK00010)")
        self.assertEqual(self.db.list_books()["total"], 2)

    def test_p1_web_dedup_missing_isbn_and_save_uid_preserves_distinct_editions(self):
        # 1) Gửi 2 request POST /api/books thiếu cả isbn & save_uid với cùng đầu sách -> chỉ có 1 bản ghi
        payload_web = {
            "title": "Ngữ văn 10 Tập 1",
            "author": "Bùi Mạnh Hùng",
            "publisher": "NXB Giáo dục Việt Nam",
            "publish_year": 2023,
            "grade": "10",
            "total_copies": 3,
        }
        w1 = self.client.post("/api/books", json=payload_web)
        self.assertEqual(w1.status_code, 201)
        w2 = self.client.post("/api/books", json=payload_web)
        self.assertEqual(w2.status_code, 200)
        self.assertTrue(w2.get_json().get("deduplicated"))
        self.assertEqual(w1.get_json()["item"]["id"], w2.get_json()["item"]["id"])
        self.assertEqual(w2.get_json()["item"]["total_copies"], 3)
        self.assertEqual(self.db.list_books()["total"], 1)

        # 2) Gửi 2 request POST /api/slims/save_record thiếu cả isbn & save_uid -> không nhân đôi, không cấp thừa ĐKCB
        slims_payload = {
            "slims_record": {
                "Nhan đề (Tên sách)": "Sinh học 11",
                "Tác giả chính": "Phạm Văn Lập",
                "Nhà XB": "NXB Giáo dục Việt Nam",
                "Năm XB": "2024",
                "Số bản": 3,
            },
        }
        sr1 = self.client.post("/api/slims/save_record", json=slims_payload)
        sr2 = self.client.post("/api/slims/save_record", json=slims_payload)
        self.assertEqual(sr1.status_code, 200)
        self.assertEqual(sr2.status_code, 200)
        bid_sr = sr1.get_json()["saved_book"]["id"]
        self.assertEqual(sr2.get_json()["saved_book"]["id"], bid_sr)
        self.assertEqual(sr2.get_json()["saved_book"]["total_copies"], 3)
        self.assertEqual(len(self._dkcb_rows(bid_sr)), 3)
        self.assertEqual(sr2.get_json()["allocated"]["dkcb_list"], [])
        self.assertEqual(self.db.list_books()["total"], 2)

        # 3) Gửi 2 request POST /api/digitize/scan_image (save_to_db=True) thiếu isbn & save_uid -> không trùng, không cấp thừa
        fake_dig = {
            "title": "Địa lí 12",
            "isbn": "",
            "author": "Nguyễn Minh Tuệ",
            "publisher": "NXB Giáo dục Việt Nam",
            "publish_year": "2024",
            "slims_record": {"Nhan đề (Tên sách)": "Địa lí 12", "Số bản": 2},
        }
        with patch.object(ld, "digitize_book_image", side_effect=[dict(fake_dig, slims_record=dict(fake_dig["slims_record"])),
                                                                dict(fake_dig, slims_record=dict(fake_dig["slims_record"]))]):
            d_r1 = self.client.post("/api/digitize/scan_image", json={"ocr_text": "Địa lí 12", "save_to_db": True, "copy_count": 2})
            d_r2 = self.client.post("/api/digitize/scan_image", json={"ocr_text": "Địa lí 12", "save_to_db": True, "copy_count": 2})
        self.assertEqual(d_r1.status_code, 200)
        self.assertEqual(d_r2.status_code, 200)
        bid_dig = d_r1.get_json()["saved_book"]["id"]
        self.assertEqual(d_r2.get_json()["saved_book"]["id"], bid_dig)
        self.assertEqual(len(self._dkcb_rows(bid_dig)), 2)
        self.assertEqual(self.db.list_books()["total"], 3)

        # 4) Khác năm xuất bản (CT2006 vs CT2018) dù trùng tên/tác giả/NXB vẫn tạo đầu sách riêng hợp lệ!
        ed_2006 = self.client.post("/api/books", json={
            "title": "Vật lí 10",
            "author": "Lương Duyên Bình",
            "publisher": "NXB Giáo dục Việt Nam",
            "publish_year": 2006,
            "total_copies": 2,
        })
        ed_2018 = self.client.post("/api/books", json={
            "title": "Vật lí 10",
            "author": "Lương Duyên Bình",
            "publisher": "NXB Giáo dục Việt Nam",
            "publish_year": 2022,
            "total_copies": 2,
        })
        self.assertEqual(ed_2006.status_code, 201)
        self.assertEqual(ed_2018.status_code, 201)
        self.assertNotEqual(ed_2006.get_json()["item"]["id"], ed_2018.get_json()["item"]["id"])
        self.assertEqual(self.db.list_books()["total"], 5)

        # 5) POST /api/books có save_uid hỗ trợ idempotency qua book_save_ops
        uid_req = {"title": "Tin học 10", "save_uid": "web-op-999", "total_copies": 2}
        u1 = self.client.post("/api/books", json=uid_req)
        u2 = self.client.post("/api/books", json=uid_req)
        self.assertEqual(u1.status_code, 201)
        self.assertEqual(u2.status_code, 200)
        self.assertTrue(u2.get_json().get("replayed"))
        self.assertEqual(u1.get_json()["item"]["id"], u2.get_json()["item"]["id"])
        self.assertEqual(self.db.list_books()["total"], 6)

    def test_post_books_without_slims_json_and_put_expand_1_to_3_to_5(self):
        r1 = self.client.post("/api/books", json={
            "title": "Toán 11 Tập 1",
            "isbn": "978-604-0-31000-2",
            "total_copies": 1,
        })
        self.assertEqual(r1.status_code, 201)
        b1 = r1.get_json()["item"]
        self.assertEqual(self._dkcb_rows(b1["id"]), ["GK00001"])
        sj1 = json.loads(b1["slims_json"])
        self.assertEqual(sj1["Mã ĐKCB"], "GK00001")
        self.assertEqual(sj1["Mã Đoạn"], "(GK00001)")
        self.assertEqual(sj1["Số bản"], 1)

        r3 = self.client.put(f"/api/books/{b1['id']}", json={"total_copies": 3})
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(self._dkcb_rows(b1["id"]), ["GK00001", "GK00002", "GK00003"])
        sj3 = json.loads(r3.get_json()["item"]["slims_json"])
        self.assertEqual(sj3["Mã Đoạn"], "(GK00001-GK00003)")
        self.assertEqual(sj3["Số bản"], 3)

        r5 = self.client.put(f"/api/books/{b1['id']}", json={"total_copies": 5})
        self.assertEqual(r5.status_code, 200)
        b5 = r5.get_json()["item"]
        self.assertEqual(self._dkcb_rows(b1["id"]), ["GK00001", "GK00002", "GK00003", "GK00004", "GK00005"])
        sj5 = json.loads(b5["slims_json"])
        self.assertEqual(sj5["Mã ĐKCB"], "GK00001")
        self.assertEqual(dkcb_utils.collect_dkcb_codes(sj5), ["GK00001", "GK00002", "GK00003", "GK00004", "GK00005"])
        self.assertEqual(sj5["Mã Đoạn"], "(GK00001-GK00005)")
        self.assertEqual(sj5["Số bản"], 5)

    def test_save_scan_as_book_creates_then_merges_two_dkcb(self):
        s1 = self.db.record_scan({"ocr_text": "Lịch sử 10", "bin": "1R"})
        self.db.update_scan_metadata(s1["id"], {
            "title": "Lịch sử 10",
            "authors": ["Vũ Minh Giang"],
            "publisher": "NXB Giáo dục Việt Nam",
            "publish_year": 2024,
        })
        b1 = self.db.save_scan_as_book(s1["id"])
        self.assertEqual(b1["total_copies"], 1)
        self.assertEqual(self._dkcb_rows(b1["id"]), ["GK00001"])

        s2 = self.db.record_scan({"ocr_text": "Lịch sử 10", "bin": "1R"})
        self.db.update_scan_metadata(s2["id"], {
            "title": "Lịch sử 10",
            "authors": ["Vũ Minh Giang"],
            "publisher": "NXB Giáo dục Việt Nam",
            "publish_year": 2024,
        })
        b2 = self.db.save_scan_as_book(s2["id"])
        self.assertEqual(b2["id"], b1["id"])
        self.assertEqual(b2["total_copies"], 2)
        self.assertEqual(self._dkcb_rows(b1["id"]), ["GK00001", "GK00002"])
        sj2 = json.loads(b2["slims_json"])
        self.assertEqual(sj2["Mã ĐKCB"], "GK00001")
        self.assertEqual(sj2["Mã ĐKCB bổ sung"], "GK00002")
        self.assertEqual(sj2["Mã Đoạn"], "(GK00001-GK00002)")
        self.assertEqual(sj2["Số bản"], 2)

    def test_atomic_dkcb_rollback_on_mid_transaction_error(self):
        b_init = self.db.create_book({"title": "Sách gốc", "total_copies": 1})
        self.assertEqual(self._dkcb_rows(b_init["id"]), ["GK00001"])

        with self.db.transaction() as conn:
            seq_before = conn.execute("SELECT next_seq FROM dkcb_seq WHERE id = 1").fetchone()[0]
        self.assertEqual(seq_before, 2)

        with patch.object(self.db, "link_book_save_op", side_effect=RuntimeError("simulated mid-tx failure")):
            with self.assertRaises(RuntimeError):
                self.db.upsert_slims_book(
                    {"title": "Sách lỗi giữa chừng", "isbn": "9786040318888"},
                    slims_record={"Nhan đề (Tên sách)": "Sách lỗi giữa chừng", "Số bản": 3},
                    copy_count=3,
                    copy_mode="set",
                    save_uid="fail-op-1",
                )

        with self.db.transaction() as conn:
            seq_after = conn.execute("SELECT next_seq FROM dkcb_seq WHERE id = 1").fetchone()[0]
            reg_all = [r["dkcb"] for r in conn.execute("SELECT dkcb FROM dkcb_registry ORDER BY rowid ASC").fetchall()]
        self.assertEqual(seq_after, 2)
        self.assertEqual(reg_all, ["GK00001"])
        self.assertEqual(self.db.list_books()["total"], 1)

        # Giao dịch kế tiếp không bị nhảy cóc sequence
        b_next = self.db.create_book({"title": "Sách hợp lệ kế tiếp", "total_copies": 2})
        self.assertEqual(self._dkcb_rows(b_next["id"]), ["GK00002", "GK00003"])

    def test_slims_save_record_edit_without_copy_count_preserves_5_copies(self):
        r1 = self.client.post("/api/slims/save_record", json={
            "isbn": "9786040317777",
            "slims_record": {
                "Nhan đề (Tên sách)": "Tin học 11",
                "Tác giả chính": "Phạm Thế Long",
                "Số bản": 5,
            },
        })
        self.assertEqual(r1.status_code, 200)
        b1 = r1.get_json()["saved_book"]
        self.assertEqual(b1["total_copies"], 5)
        self.assertEqual(self._dkcb_rows(b1["id"]), ["GK00001", "GK00002", "GK00003", "GK00004", "GK00005"])

        # Sửa form SLiMS không gửi "Số bản" -> không được giảm từ 5 về 1
        r2 = self.client.post("/api/slims/save_record", json={
            "isbn": "9786040317777",
            "slims_record": {
                "Nhan đề (Tên sách)": "Tin học 11 (Bản chỉnh lý)",
                "Tác giả chính": "Phạm Thế Long",
                "Nhà XB": "NXB Giáo dục Việt Nam",
            },
        })
        self.assertEqual(r2.status_code, 200)
        d2 = r2.get_json()
        self.assertEqual(d2["saved_book"]["id"], b1["id"])
        self.assertEqual(d2["saved_book"]["total_copies"], 5)
        self.assertEqual(d2["slims_record"]["Số bản"], 5)
        self.assertEqual(self._dkcb_rows(b1["id"]), ["GK00001", "GK00002", "GK00003", "GK00004", "GK00005"])

    def test_seed_cover_repeat_does_not_duplicate_or_inflate_inventory(self):
        img = np.full((32, 32, 3), (120, 160, 200), dtype=np.uint8)
        ok_jpg, jbuf = cv2.imencode(".jpg", img)
        self.assertTrue(ok_jpg)
        img_bytes = jbuf.tobytes()

        r1 = self.client.post(
            "/api/learned/seed-cover",
            data={"title": "Toán 10", "target_bin": "1R", "image": (io.BytesIO(img_bytes), "t10_1.jpg")},
            content_type="multipart/form-data",
        )
        r2 = self.client.post(
            "/api/learned/seed-cover",
            data={"title": "Toán 10", "target_bin": "1R", "image": (io.BytesIO(img_bytes), "t10_2.jpg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 201)
        self.assertEqual(r1.get_json()["book_id"], r2.get_json()["book_id"])

        with self.db.transaction() as conn:
            seed_cnt = conn.execute("SELECT COUNT(*) FROM books WHERE source = 'seed_cover'").fetchone()[0]
            reg_cnt = conn.execute("SELECT COUNT(*) FROM dkcb_registry").fetchone()[0]
        self.assertEqual(seed_cnt, 1)
        self.assertEqual(reg_cnt, 0)

        inv_total = sum(row["total"] for row in self.db.get_inventory_matrix())
        self.assertEqual(inv_total, 0)
        biblio, dkcb = sx.build_slims_from_db(self.db)
        self.assertEqual((biblio, dkcb), ([], []))

    def test_quick_scan_finds_exact_book_via_dkcb_registry(self):
        b1 = self.db.create_book({"title": "Sách A", "total_copies": 1})
        b2 = self.db.create_book({"title": "Sách B", "total_copies": 10})
        # Đảm bảo mã GK00001 của Sách A không bị LIKE nhầm sang GK000010 của Sách B
        b2_codes = self._dkcb_rows(b2["id"])
        self.assertEqual(self._dkcb_rows(b1["id"]), ["GK00001"])
        self.assertIn("GK00010", b2_codes)
        self.assertIn("GK00002", b2_codes)

        r_b = self.client.post("/api/loans/quick_scan", json={
            "action": "borrow",
            "dkcb_or_isbn": "gk00002",
            "borrower_name": "Nguyễn Văn An",
            "borrower_class": "10A1",
        })
        self.assertEqual(r_b.status_code, 201)
        loan = r_b.get_json()["loan"]
        self.assertEqual(loan["book_id"], b2["id"])

        r_ret = self.client.post("/api/loans/quick_scan", json={
            "action": "return",
            "dkcb_or_isbn": "GK00010",
        })
        self.assertEqual(r_ret.status_code, 200)
        self.assertEqual(r_ret.get_json()["loan"]["book_id"], b2["id"])
        self.assertEqual(r_ret.get_json()["loan"]["status"], "RETURNED")


if __name__ == "__main__":
    unittest.main()
