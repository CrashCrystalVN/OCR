# -*- coding: utf-8 -*-
"""Kiểm thử các tối ưu tra thông tin & SLiMS (cache list, Tiki detail, timeout budget, lọc nhà sách)."""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from booksort.data import book_lookup as bl
from booksort.vision import gemini_vision as gv


class _Resp:
    status_code = 200
    text = ""

    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


class TestLookupSlimsOptimizations(unittest.TestCase):
    def test_metadata_cache_supports_list_and_negative_cache(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "cache.json")
            cache = bl.BookMetadataCache(path)
            cache.put("vn_book_search::toan 10", [{"title": "Toán 10", "source": "Tiki"}], ttl=120)
            self.assertEqual(cache.get("vn_book_search::toan 10")[0]["title"], "Toán 10")
            cache.put("vn_book_search::empty", [], ttl=60)
            self.assertEqual(cache.get("vn_book_search::empty"), [])
            cache.flush()
            cache2 = bl.BookMetadataCache(path)
            self.assertEqual(cache2.get("vn_book_search::toan 10")[0]["title"], "Toán 10")
            self.assertEqual(cache2.get("vn_book_search::empty"), [])

    def test_tiki_product_detail_cached_and_single_flight(self):
        with tempfile.TemporaryDirectory() as td:
            cache = bl.BookMetadataCache(os.path.join(td, "cache.json"))
            bl._TIKI_DETAIL_LOCKS.clear()
            hits = []
            def fake_get(url, **kwargs):
                hits.append(url)
                return _Resp({"authors": [{"name": "Nguyễn Văn A"}], "price": 50000, "specifications": []})
            with patch.object(bl, "get_default_cache", return_value=cache), \
                 patch.object(bl._HTTP_SESSION, "get", side_effect=fake_get):
                d1 = bl._fetch_tiki_product_detail(99999)
                d2 = bl._fetch_tiki_product_detail(99999)
            self.assertEqual(d1.get("author"), "Nguyễn Văn A")
            self.assertEqual(d2.get("author"), "Nguyễn Văn A")
            self.assertEqual(len(hits), 1, "Tiki detail phải được cache, không gọi mạng lần 2")

    def test_slims_extract_respects_total_timeout_budget(self):
        calls = []
        encoded = []
        def fake_encode(frame, **kwargs):
            encoded.append(kwargs.copy())
            return b"fake-jpeg-bytes", None, None
        def fake_or(frame, api_key, model_name="", timeout=25.0, grounded_web=False, post_fn=None, pre_encoded_jpeg=None):
            calls.append(("or", timeout, grounded_web, pre_encoded_jpeg))
            return {"ok": False, "fields": {}, "via": "mock", "error": "fail"}
        def fake_gm(frame, api_key, model_name="", timeout=25.0, grounded_web=False, post_fn=None, pre_encoded_jpeg=None):
            calls.append(("gm", timeout, grounded_web, pre_encoded_jpeg))
            return {"ok": False, "fields": {}, "via": "mock", "error": "fail"}
        cfg = {
            "cloud_provider": "openrouter",
            "openrouter_api_key": "or-key",
            "slims_openrouter_model": "google/gemini-3.1-flash-lite",
            "gemini_api_key": "gm-key",
            "gemini_model": "gemini-flash-lite-latest",
            "slims_use_decision_verify": False,
        }
        with patch.object(gv, "extract_slims_metadata_with_openrouter", side_effect=fake_or), \
             patch.object(gv, "extract_slims_metadata_with_gemini", side_effect=fake_gm), \
             patch.object(gv, "extract_and_encode_roi", side_effect=fake_encode):
            gv.extract_slims_metadata(object(), cfg=cfg, timeout=4.0, grounded_web=True)
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(len(encoded), 1, "Ảnh chỉ được encode 1 lần cho cả provider + retry")
        for kind, to, _gr, pre_jpeg in calls:
            self.assertLessEqual(to, 2.01, f"{kind} timeout={to} vượt ngân sách per-provider")
            self.assertGreater(to, 0.0)
            self.assertEqual(pre_jpeg, b"fake-jpeg-bytes")

    def test_slims_cover_dhash_cache_persists_to_disk(self):
        from booksort.library import digitization as ld
        with tempfile.TemporaryDirectory() as td:
            with patch.object(bl, "BOOK_CACHE_FILE", os.path.join(td, "book_metadata_cache.json")):
                ld.clear_slims_cover_cache()
                ld._store_slims_cover_cache(123456789, {"title": "Sách Persist", "author": "Tác giả B"})
                ld._flush_slims_cover_cache()
                self.assertTrue(os.path.isfile(ld._slims_cover_cache_file()))
                # Giả lập khởi động lại tiến trình: xóa RAM, nạp lại từ đĩa
                with ld._SLIMS_COVER_CACHE_LOCK:
                    ld._SLIMS_COVER_CACHE.clear()
                    ld._SLIMS_COVER_CACHE_LOADED = False
                hit = ld._lookup_slims_cover_cache(123456789)
                self.assertIsInstance(hit, dict)
                self.assertEqual(hit.get("title"), "Sách Persist")
                ld.clear_slims_cover_cache()
                self.assertFalse(os.path.exists(ld._slims_cover_cache_file()))

    def test_slims_web_match_caches_without_image(self):
        with tempfile.TemporaryDirectory() as td:
            cache = bl.BookMetadataCache(os.path.join(td, "cache.json"))
            hits = []

            class _FetchResp:
                def __init__(self, data=None, text=""):
                    self.status_code = 200
                    self._data = data or {}
                    self.text = text

                def json(self):
                    return self._data

            def fake_get(url, **kwargs):
                hits.append(url)
                if "tiki.vn/api/v2/products/777" in url:
                    return _FetchResp({"authors": [{"name": "Tác giả A"}], "price": 30000, "specifications": []})
                if "tiki.vn/api/v2/products" in url:
                    return _FetchResp({"data": [{"name": "Sách Cache Web", "id": 777, "price": 30000, "original_price": 30000, "url_path": "sach-cache", "author_name": "Tác giả A"}]})
                if "googleapis.com/books" in url:
                    return _FetchResp({"items": []})
                return _FetchResp(text="")

            with patch.object(bl._HTTP_SESSION, "get", side_effect=fake_get):
                r1 = bl.lookup_slims_web_match("Sách Cache Web", cache=cache, timeout=2.0)
                n_after_first = len(hits)
                r2 = bl.lookup_slims_web_match("Sách Cache Web", cache=cache, timeout=2.0)
            self.assertTrue(r1.get("found"))
            self.assertTrue(r2.get("found"))
            self.assertTrue(r2.get("from_cache"))
            self.assertEqual(len(hits), n_after_first, "Lần tra không ảnh phải lấy từ cache, không gọi mạng lại")

    def test_match_signature_cache_returns_isolated_dict(self):
        from booksort.library import slims_exporter as sx
        s1 = sx._match_signature("Toán 10 Kết nối tri thức")
        self.assertEqual(s1.get("subj"), "toan")
        s1["subj"] = "hacked"
        s2 = sx._match_signature("Toán 10 Kết nối tri thức")
        self.assertEqual(s2.get("subj"), "toan")

    def test_tiki_circuit_breaker_opens_after_failures(self):
        bl._reset_tiki_circuit()
        calls = []

        class _429:
            status_code = 429
            content = b""
            def json(self):
                return {}

        def fake_get(url, **kwargs):
            calls.append(url)
            return _429()

        try:
            with patch.object(bl._HTTP_SESSION, "get", side_effect=fake_get):
                bl._tiki_api_search_raw("sach test breaker", get_fn=None, cache=None)
                bl._tiki_api_search_raw("sach test breaker", get_fn=None, cache=None)
                bl._tiki_api_search_raw("sach test breaker", get_fn=None, cache=None)
            self.assertEqual(len(calls), 2, "Sau 2 lỗi liên tiếp phải mở circuit breaker, không gọi Tiki tiếp")
        finally:
            bl._reset_tiki_circuit()

    def test_external_url_safety_blocks_private_hosts(self):
        self.assertFalse(bl._is_safe_external_url("http://127.0.0.1/x.jpg"))
        self.assertFalse(bl._is_safe_external_url("http://localhost/x.jpg"))
        self.assertFalse(bl._is_safe_external_url("http://192.168.1.10/x.jpg"))
        self.assertFalse(bl._is_safe_external_url("file:///etc/passwd"))
        self.assertTrue(bl._is_safe_external_url("https://salt.tikicdn.com/cache/w1200/x.jpg"))

    def test_price_lookup_skips_unrelated_sapo_when_publisher_known(self):
        urls = []
        def fake_get(url, **kwargs):
            urls.append(url)
            if "tiki.vn" in url:
                return _Resp({"data": [{"name": "Toán 10", "price": 15000, "original_price": 15000, "id": 1, "url_path": "toan-10"}]})
            return _Resp({"results": []})
        res = bl.lookup_official_vn_price("Toán 10", publisher="NXB Giáo dục", get_fn=fake_get)
        self.assertTrue(res.get("found"))
        self.assertTrue(all("tiki.vn" in u for u in urls), f"Không nên gọi sàn không liên quan: {urls}")

    def test_google_circuit_breaker_opens_on_429_without_get_fn(self):
        bl._reset_provider_circuits()

        class _R:
            status_code = 429
            headers = {"Retry-After": "120"}
            text = ""

            def json(self):
                return {}

        calls = []

        def fake_get(*a, **kw):
            calls.append(1)
            return _R()

        try:
            with patch.object(bl._HTTP_SESSION, "get", side_effect=fake_get):
                r1 = bl.lookup_google_books("Toán 10")
                r2 = bl.lookup_google_books("Toán 11")
            self.assertFalse(r1.get("found"))
            self.assertTrue(r2.get("circuit_open"))
            self.assertEqual(len(calls), 1, "Google Books 429 phải mở breaker ngay, không gọi lần 2")
        finally:
            bl._reset_provider_circuits()

    def test_ppdvn_generic_short_query_rejects_unrelated_long_title(self):
        row = (
            "<table><tr><th>STT</th><th>ISBN</th><th>Tên</th><th>Tác giả</th><th>Dịch</th>"
            "<th>SL</th><th>Tự XB</th><th>Đối tác</th><th>Số ĐKXB</th></tr>"
            "<tr><td>1</td><td>9786040000001</td><td>Tư duy Toán 10 The Key</td><td>Tác giả A</td>"
            "<td></td><td>1</td><td></td><td>Đối tác</td><td>4413-2026/CXBTV/17-1940/GD</td></tr></table>"
        )
        class _HtmlResp:
            status_code = 200
            text = row
            headers = {}
        html_resp = _HtmlResp()
        res_short = bl.lookup_ppdvn("Toán 10", get_fn=lambda *a, **k: html_resp)
        self.assertFalse(res_short.get("found"), "Truy vấn ngắn 'Toán 10' không được tự chọn sách khác")
        res_full = bl.lookup_ppdvn("Tư duy Toán 10 The Key", get_fn=lambda *a, **k: html_resp)
        self.assertTrue(res_full.get("found"))
        self.assertEqual(res_full.get("title"), "Tư duy Toán 10 The Key")

        class _GbResp:
            status_code = 200
            headers = {}
            def json(self):
                return {"items": [{"volumeInfo": {"title": "Tư duy Toán 10 The Key"}}]}
        gb_short = bl.lookup_google_books("Toán 10", get_fn=lambda *a, **k: _GbResp())
        self.assertFalse(gb_short.get("found"))
        gb_full = bl.lookup_google_books("Tư duy Toán 10 The Key", get_fn=lambda *a, **k: _GbResp())
        self.assertTrue(gb_full.get("found"))


if __name__ == "__main__":
    unittest.main()
