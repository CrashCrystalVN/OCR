# -*- coding: utf-8 -*-
"""Kiểm thử che PII/UID sự kiện Firebase, phân trang _list_all_pages và _inline_template_includes."""

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from booksort.data import firebase_sync as fbs


class TestFirebasePiiPagination(unittest.TestCase):
    def test_mask_event_pii_masks_rfid_uid_and_details_json(self):
        ev_tap = {
            "id": 1,
            "code": "RFID_TAP",
            "message": "Quét thẻ RFID UID=A1B2C3D4",
            "details_json": json.dumps(
                {
                    "uid": "A1B2C3D4",
                    "rfid_uid": "A1B2C3D4",
                    "borrower_rfid_uid": "DEADBEEF",
                    "borrower": "Nguyễn Văn An",
                    "borrower_name": "Trần Thị Bình",
                    "student_name": "Lê Văn Cường",
                    "student_id": "HS202601",
                    "phone": "0901234567",
                    "reader": "ESP32_FRONT",
                },
                ensure_ascii=False,
            ),
        }
        masked = fbs._mask_event_pii(ev_tap)
        for secret in (
            "A1B2C3D4",
            "DEADBEEF",
            "Nguyễn Văn An",
            "Trần Thị Bình",
            "Lê Văn Cường",
            "HS202601",
            "0901234567",
        ):
            self.assertNotIn(secret, masked["message"], secret)
            self.assertNotIn(secret, masked["details_json"], secret)

        details = json.loads(masked["details_json"])
        self.assertEqual(details["uid"], "***")
        self.assertEqual(details["rfid_uid"], "***")
        self.assertEqual(details["borrower_rfid_uid"], "***")
        self.assertEqual(details["student_id"], "***")
        self.assertEqual(details["phone"], "***")
        self.assertEqual(details["reader"], "ESP32_FRONT")
        self.assertTrue(details["borrower"].endswith("***"))
        self.assertTrue(details["borrower_name"].endswith("***"))
        self.assertTrue(details["student_name"].endswith("***"))

        ev_scan = {
            "id": 2,
            "code": "RFID_SCAN",
            "message": "Đã quét thẻ E1F20304 tại cổng",
            "details_json": json.dumps({"uid": "E1F20304"}),
        }
        masked_scan = fbs._mask_event_pii(ev_scan)
        self.assertNotIn("E1F20304", masked_scan["message"])
        self.assertNotIn("E1F20304", masked_scan["details_json"])

        ev_loan = {
            "id": 3,
            "code": "LOAN_CREATED",
            "message": "Cho mượn 'Toán 10' → Nguyễn Văn An",
            "details_json": json.dumps({"loan_id": 9, "borrower_name": "Nguyễn Văn An"}, ensure_ascii=False),
        }
        masked_loan = fbs._mask_event_pii(ev_loan)
        self.assertNotIn("Nguyễn Văn An", masked_loan["message"])
        self.assertNotIn("Nguyễn Văn An", masked_loan["details_json"])

    def test_list_all_pages_handles_per_page_50_across_multiple_pages(self):
        all_rows = [{"id": i} for i in range(1, 126)]

        def fetch_with_pages(page: int):
            per_page = 50
            start = (page - 1) * per_page
            return {
                "items": all_rows[start : start + per_page],
                "total": len(all_rows),
                "page": page,
                "per_page": per_page,
                "pages": 3,
            }

        got = fbs._list_all_pages(fetch_with_pages)
        self.assertEqual(len(got), 125)
        self.assertEqual([x["id"] for x in got], list(range(1, 126)))

        # Trường hợp không có khóa 'pages', chỉ có 'per_page': 50 và tổng chẵn 100
        seen_pages = []

        def fetch_no_pages_key(page: int):
            seen_pages.append(page)
            per_page = 50
            start = (page - 1) * per_page
            return {"items": all_rows[:100][start : start + per_page], "per_page": per_page}

        got2 = fbs._list_all_pages(fetch_no_pages_key)
        self.assertEqual(len(got2), 100)
        self.assertEqual(seen_pages, [1, 2, 3])

        # Trường hợp có 'pages': 2 với 100 phần tử -> dừng đúng ở trang 2
        seen_exact = []

        def fetch_exact_pages(page: int):
            seen_exact.append(page)
            per_page = 50
            start = (page - 1) * per_page
            return {"items": all_rows[:100][start : start + per_page], "per_page": per_page, "pages": 2}

        got3 = fbs._list_all_pages(fetch_exact_pages)
        self.assertEqual(len(got3), 100)
        self.assertEqual(seen_exact, [1, 2])

    def test_inline_template_includes_whitespace_and_path_traversal_guard(self):
        csrf_path = os.path.join(fbs.CODE_DIR, "web_templates", "_csrf_fetch.html")
        with open(csrf_path, "r", encoding="utf-8") as fh:
            csrf_content = fh.read().strip()

        raw = (
            "<head>\n"
            "  {%  include  '_csrf_fetch.html'  %}\n"
            '  {% include "../firebase.json" %}\n'
            '  {% include "sub/_csrf_fetch.html" %}\n'
            '  {% include "_nonexistent_123.html" %}\n'
            "</head>"
        )
        out = fbs._inline_template_includes(raw)
        self.assertIn(csrf_content, out)
        self.assertNotIn("_csrf_fetch.html'  %}", out)
        self.assertIn('{% include "../firebase.json" %}', out)
        self.assertIn('{% include "sub/_csrf_fetch.html" %}', out)
        self.assertIn('{% include "_nonexistent_123.html" %}', out)

    def test_admin_cloud_shim_computes_dynamic_pages(self):
        self.assertIn("Math.ceil(list.length / perPage)", fbs.ADMIN_CLOUD_SHIM_SCRIPT)
        self.assertNotIn("pages: 1}", fbs.ADMIN_CLOUD_SHIM_SCRIPT)


if __name__ == "__main__":
    unittest.main()
