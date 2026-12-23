# -*- coding: utf-8 -*-
"""Offline unit & regression tests covering all 6 SLiMS root-cause fixes (0 external HTTP)."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
import urllib.parse
from unittest.mock import patch

import numpy as np
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from booksort.data import book_lookup as bl
from booksort.vision import gemini_vision as gv
from booksort.library import digitization as ld
from booksort.library import standards as lstd
from booksort.library import slims_exporter as sx


def _url_parts(url: str) -> tuple[str, str]:
    parsed = urllib.parse.urlsplit(str(url or ""))
    return (parsed.hostname or "").lower(), parsed.path or ""


def _host_matches(url: str, domain: str) -> bool:
    host, _ = _url_parts(url)
    dom = domain.lower()
    return host == dom or host.endswith("." + dom)


class _FakeResp:
    def __init__(self, status_code: int = 200, data=None, text: str = "", headers: dict | None = None):
        self.status_code = status_code
        self._data = data if data is not None else {}
        self.text = text
        self.headers = headers or {}
        self.content = text.encode("utf-8") if isinstance(text, str) else b""

    def json(self):
        return self._data


class TestSlimsSixBugsFixes(unittest.TestCase):
    def setUp(self):
        bl._reset_provider_circuits()
        bl._reset_tiki_circuit()
        gv._MODEL_COOLDOWN_UNTIL.clear()

    def tearDown(self):
        bl._reset_provider_circuits()
        bl._reset_tiki_circuit()
        gv._MODEL_COOLDOWN_UNTIL.clear()

    # ------------------------------------------------------------------
    # Bug 1: Zero-hallucination WEB_ENRICH, snippet filtering, PPDVN/GB 429/timeout
    # ------------------------------------------------------------------
    def test_bug1_empty_or_filtered_snippets_fail_closed_zero_llm_calls(self):
        post_calls = []

        def fake_post(*args, **kwargs):
            post_calls.append((args, kwargs))
            return _FakeResp(200, {})

        cfg = {"cloud_provider": "gemini", "gemini_api_key": "test-gk", "openrouter_api_key": "test-or"}
        init = {"title": "Vật lí 10", "chuong_trinh": "ct2018", "la_sgk": True}

        r_empty = gv.enrich_slims_with_web_search(
            None, initial_fields=init, cfg=cfg, post_fn=fake_post, search_backend="auto", bypass_cache=True, snippets=[]
        )
        self.assertFalse(r_empty.get("ok"))
        self.assertEqual(r_empty.get("error"), "no_grounded_snippets")
        self.assertEqual(r_empty.get("snippet_count"), 0)

        bad_snippets = [
            {"source": "Serper", "title": "Vật lí 10", "snippet": "Giá: 17100đ", "link": "https://www.google.com/search?q=vat+li+10"},
            {"source": "Tiki", "title": "Combo 5 cuốn SGK Vật lí 10", "snippet": "Trọn bộ giá 105.000 đ", "link": "https://tiki.vn/combo-p1.html"},
            {"source": "Tiki", "title": "Toán 10 (Kết nối tri thức)", "snippet": "Giá 18.000đ", "link": "https://tiki.vn/toan-10-p2.html"},
        ]
        r_filtered = gv.enrich_slims_with_web_search(
            None, initial_fields=init, cfg=cfg, post_fn=fake_post, search_backend="auto", bypass_cache=True, snippets=bad_snippets
        )
        self.assertFalse(r_filtered.get("ok"))
        self.assertEqual(r_filtered.get("error"), "no_grounded_snippets")
        self.assertEqual(r_filtered.get("snippet_count"), 0)
        self.assertEqual(len(post_calls), 0, "Fail-closed khi không còn snippet xác thực không được gọi LLM")

    def test_bug1_sanitize_strips_hallucinations_and_accepts_tiki_formatted_price(self):
        init = {
            "title": "Vật lí 10 (Kết nối tri thức với cuộc sống)",
            "chuong_trinh": "ct2018",
            "bo_sach": "Kết nối tri thức với cuộc sống",
            "la_sgk": True,
        }
        snippets = [
            {
                "source": "Tiki",
                "title": "Vật lí 10",
                "snippet": "NXB: Giáo Dục Việt Nam | Giá: 17.100 đ | Tác giả: Vũ Văn Hùng",
                "link": "https://tiki.vn/vat-li-10-kntt-p123.html",
            },
            {
                "source": "Tiki",
                "title": "Combo SGK Lớp 10 Kết nối tri thức",
                "snippet": "Giá trọn bộ: 105.000 đ",
                "link": "https://tiki.vn/combo-10.html",
            },
        ]
        kept = gv._filter_grounded_snippets(snippets, init, bl)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["title"], "Vật lí 10")

        hallucinated_llm = {
            "tac_gia_chinh": "Phạm Redna",
            "dong_tac_gia": "Nguyễn Văn Ảo",
            "isbn": "9786040371554",
            "nguon_tra_cuu": "https://nxbgd.vn/san-pham/x",
            "gia_bia": "105000",
            "ma_pl_ddc": "530.1",
            "nha_xb": "Nhà xuất bản Giáo dục Việt Nam",
        }
        san = gv._sanitize_web_enrich_fields(hallucinated_llm, kept, init, used_live_search=False)
        self.assertEqual(san["tac_gia_chinh"], "")
        self.assertEqual(san["dong_tac_gia"], "")
        self.assertEqual(san["isbn"], "")
        self.assertEqual(san["nguon_tra_cuu"], "")
        self.assertEqual(san["gia_bia"], "")
        self.assertEqual(san["ma_pl_ddc"], "")

        san_google = gv._sanitize_web_enrich_fields(
            {"nguon_tra_cuu": "https://www.google.com/search?q=x", "gia_bia": "60000", "tac_gia_chinh": "Vũ Văn Hùng"},
            kept,
            init,
            used_live_search=False,
        )
        self.assertEqual(san_google["nguon_tra_cuu"], "")
        self.assertEqual(san_google["gia_bia"], "")
        self.assertEqual(san_google["tac_gia_chinh"], "Vũ Văn Hùng")

        def fake_post_tiki(url, headers=None, json=None, timeout=None):
            payload_json = (
                '{"tac_gia_chinh": "Phạm Redna", "dong_tac_gia": "", "dich_gia": "", '
                '"nha_xb": "NXB Giáo Dục Việt Nam", "noi_xb": "", "nam_xb": "", "so_trang": "", '
                '"kho_co_cm": "", "gia_bia": "17.100 đ", "isbn": "9786040371554", '
                '"ma_pl_ddc": "530", "nguon_tra_cuu": "https://tiki.vn/vat-li-10-kntt-p123.html"}'
            )
            return _FakeResp(200, {"candidates": [{"content": {"parts": [{"text": payload_json}]}}]})

        res = gv.enrich_slims_with_web_search(
            None,
            initial_fields=init,
            cfg={"cloud_provider": "gemini", "gemini_api_key": "test-gk"},
            post_fn=fake_post_tiki,
            search_backend="auto",
            bypass_cache=True,
            snippets=snippets,
        )
        self.assertTrue(res.get("ok"))
        # Deterministic extractor overrides hallucinated "Phạm Redna" with grounded "Vũ Văn Hùng" from snippet
        self.assertEqual(res["fields"]["tac_gia_chinh"], "Vũ Văn Hùng")
        self.assertEqual(res["fields"]["isbn"], "")
        self.assertEqual(res["fields"]["ma_pl_ddc"], "")
        self.assertEqual(res["fields"]["gia_bia"], "17100")
        self.assertEqual(res["fields"]["nguon_tra_cuu"], "https://tiki.vn/vat-li-10-kntt-p123.html")

    def test_bug1_ppdvn_and_gbooks_timeout_429_fail_closed_and_no_v3_cache(self):
        with tempfile.TemporaryDirectory() as td:
            cache = bl.BookMetadataCache(os.path.join(td, "cache.json"))
            llm_calls = []

            def fake_llm_post(*args, **kwargs):
                llm_calls.append(args)
                return _FakeResp(200, {})

            def timeout_get(*args, **kwargs):
                raise requests.exceptions.Timeout("simulated timeout")

            def resp_429_get(*args, **kwargs):
                return _FakeResp(429, {}, text="", headers={"Retry-After": "60"})

            with patch.object(bl, "get_default_cache", return_value=cache):
                # 1) Timeout trên cả PPDVN và Google Books + mạng tìm kiếm
                with patch.object(bl._HTTP_SESSION, "get", side_effect=timeout_get), \
                     patch.object(bl._VN_SEARCH_SESSION, "get", side_effect=timeout_get), \
                     patch.object(gv._GEMINI_SESSION, "post", side_effect=fake_llm_post):
                    r_pp_to = bl.lookup_ppdvn("Vật lí 10", use_cache=False)
                    r_gb_to = bl.lookup_google_books("Vật lí 10")
                    self.assertFalse(r_pp_to.get("found"))
                    self.assertFalse(r_gb_to.get("found"))

                    r_enr_to = gv.enrich_slims_with_web_search(
                        None,
                        initial_fields={"title": "Vật lí 10", "chuong_trinh": "ct2018", "la_sgk": True},
                        cfg={"cloud_provider": "gemini", "gemini_api_key": "test-gk", "serper_api_key": ""},
                        search_backend="auto",
                        bypass_cache=False,
                    )
                    self.assertFalse(r_enr_to.get("ok"))
                    self.assertEqual(r_enr_to.get("error"), "no_grounded_snippets")

                # 2) HTTP 429 trên cả PPDVN và Google Books -> breaker mở & fail-closed
                bl._reset_provider_circuits()
                bl._reset_tiki_circuit()
                with patch.object(bl._HTTP_SESSION, "get", side_effect=resp_429_get), \
                     patch.object(bl._VN_SEARCH_SESSION, "get", side_effect=resp_429_get), \
                     patch.object(gv._GEMINI_SESSION, "post", side_effect=fake_llm_post):
                    r_pp_429 = bl.lookup_ppdvn("Vật lí 10", use_cache=False)
                    r_gb_429 = bl.lookup_google_books("Vật lí 10")
                    self.assertFalse(r_pp_429.get("found"))
                    self.assertEqual(r_pp_429.get("status"), 429)
                    self.assertFalse(r_gb_429.get("found"))
                    self.assertEqual(r_gb_429.get("status"), 429)

                    r_enr_429 = gv.enrich_slims_with_web_search(
                        None,
                        initial_fields={"title": "Vật lí 10", "chuong_trinh": "ct2018", "la_sgk": True},
                        cfg={"cloud_provider": "gemini", "gemini_api_key": "test-gk", "serper_api_key": ""},
                        search_backend="auto",
                        bypass_cache=False,
                    )
                    self.assertFalse(r_enr_429.get("ok"))
                    self.assertEqual(r_enr_429.get("error"), "no_grounded_snippets")

            self.assertEqual(len(llm_calls), 0)
            v4_keys = [k for k in cache.data if str(k).startswith(("slimsweb::v4::", "slims_web::v4::", "slims_web::v3::"))]
            self.assertEqual(v4_keys, [], f"Không được cache rác dưới slims_web::v4::: {v4_keys}")
            self.assertIsNone(cache.get("slims_web::v4::vat li 10::::ct2018::::"))

    def test_bug1_no_duplicate_ppdvn_call_and_no_premature_cancel(self):
        ppdvn_calls = []

        def fake_ppdvn(query, timeout=8.0, get_fn=None, publisher="", author="", use_cache=True, max_records=3):
            ppdvn_calls.append(query)
            return {
                "ok": True,
                "found": True,
                "title": "Vật lí 10",
                "author": "Vũ Văn Hùng",
                "authors": ["Vũ Văn Hùng"],
                "publisher": "NXB Giáo Dục Việt Nam",
                "publish_year": "2022",
                "isbn": "9786040319005",
            }

        with tempfile.TemporaryDirectory() as td:
            cache = bl.BookMetadataCache(os.path.join(td, "cache.json"))
            with patch.object(bl, "get_default_cache", return_value=cache), \
                 patch.object(bl, "lookup_ppdvn", side_effect=fake_ppdvn), \
                 patch.object(bl, "search_web_snippets_serper", return_value=[]), \
                 patch.object(bl._VN_SEARCH_SESSION, "get", return_value=_FakeResp(200, {"data": [], "items": []})), \
                 patch.object(
                     gv._GEMINI_SESSION,
                     "post",
                     return_value=_FakeResp(
                         200,
                         {"candidates": [{"content": {"parts": [{"text": '{"tac_gia_chinh":"Vũ Văn Hùng","nha_xb":"NXB Giáo Dục Việt Nam","nam_xb":"2022","isbn":"9786040319005"}'}]}}]},
                     ),
                 ):
                res = gv.enrich_slims_with_web_search(
                    None,
                    initial_fields={"title": "Vật lí 10", "publisher": "NXB Giáo Dục Việt Nam", "chuong_trinh": "ct2018"},
                    cfg={"cloud_provider": "gemini", "gemini_api_key": "test-gk", "serper_api_key": "test-sk", "slims_enrich_include_ppdvn": True},
                    search_backend="auto",
                    bypass_cache=True,
                )
            self.assertTrue(res.get("ok"))
            self.assertLessEqual(len(ppdvn_calls), 1, f"lookup_ppdvn chỉ được gọi tối đa 1 lần, thực tế: {len(ppdvn_calls)}")
            self.assertEqual(len(ppdvn_calls), 1)

        # Kiểm tra vietnam_book_search không hủy pp_fut quá sớm ở mốc 0.25s khi Tiki/GBooks đã xong trước
        def slow_ppdvn(query, timeout=8.0, get_fn=None, publisher="", author="", use_cache=True, max_records=3):
            time.sleep(0.35)
            return {
                "ok": True,
                "found": True,
                "title": "Vật lí 10",
                "author": "Vũ Văn Hùng",
                "publisher": "NXB Giáo Dục Việt Nam",
                "publish_year": "2022",
                "isbn": "9786040319005",
            }

        def fast_vn_get(url, **kwargs):
            host, path = _url_parts(url)
            if (host == "tiki.vn" or host.endswith(".tiki.vn")) and path.startswith("/api/v2/products/"):
                return _FakeResp(200, {"authors": [{"name": "Vũ Văn Hùng"}], "specifications": []})
            if host == "tiki.vn" or host.endswith(".tiki.vn"):
                return _FakeResp(200, {"data": [{"id": 101, "name": "Vật lí 10", "price": 17100, "url_path": "vat-li-10"}]})
            if host == "googleapis.com" or host.endswith(".googleapis.com"):
                return _FakeResp(200, {"items": [{"volumeInfo": {"title": "Vật lí 10", "authors": ["Vũ Văn Hùng"]}}]})
            return _FakeResp(404, {})

        with patch.object(bl, "lookup_ppdvn", side_effect=slow_ppdvn), \
             patch.object(bl._VN_SEARCH_SESSION, "get", side_effect=fast_vn_get):
            snips = bl.vietnam_book_search("Vật lí 10", publisher="NXB Giáo dục Việt Nam", timeout=1.5, use_cache=False)
        sources = {s.get("source") for s in snips}
        self.assertIn("PPDVN", sources, f"pp_fut không được bị hủy sớm ở 0.25s; nhận được sources={sources}")

    # ------------------------------------------------------------------
    # Bug 2: Protect reference books from ct2006_sgk / kntt_ct2018 override
    # ------------------------------------------------------------------
    def test_bug2_reference_books_keep_cover_author_and_valid_sgk_preserved(self):
        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)

        for ref_title in ("Bồi dưỡng Đại số 10", "Bồi dưỡng Hình học 10"):
            res = ld.digitize_book_image(
                img_bgr=dummy_img,
                vision_fn=lambda _im, t=ref_title: {
                    "ok": True,
                    "via": "mock",
                    "fields": {
                        "nhan_de": t,
                        "tac_gia_chinh": "Phạm Quốc Phong",
                        "nha_xb": "NXB Đại học Quốc gia Hà Nội",
                        "chuong_trinh": "ct2006",
                        "la_sgk": False,
                    },
                },
                use_cover_cache=False,
            )
            self.assertEqual(res["author"], "Phạm Quốc Phong")
            self.assertEqual(res["author_source"], "cover")

        # Đại số 10 Nâng cao vẫn giữ Đoàn Quỳnh (ct2006_sgk)
        res_nc = ld.digitize_book_image(
            img_bgr=dummy_img,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {
                    "nhan_de": "Đại số 10 Nâng cao",
                    "nha_xb": "NXB Giáo dục Việt Nam",
                    "chuong_trinh": "ct2006",
                    "la_sgk": True,
                },
            },
            use_cover_cache=False,
        )
        self.assertEqual(res_nc["author"], "Đoàn Quỳnh")
        self.assertEqual(res_nc["author_source"], "ct2006_sgk")

        # Chuyên đề học tập Toán 10 (Kết nối tri thức) vẫn giữ Hà Huy Khoái (kntt_ct2018)
        res_cd = ld.digitize_book_image(
            img_bgr=dummy_img,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {
                    "nhan_de": "Chuyên đề học tập Toán 10",
                    "bo_sach": "Kết nối tri thức với cuộc sống",
                    "chuong_trinh": "ct2018",
                    "la_sgk": True,
                },
            },
            use_cover_cache=False,
        )
        self.assertEqual(res_cd["author"], "Hà Huy Khoái")
        self.assertEqual(res_cd["author_source"], "kntt_ct2018")

    # ------------------------------------------------------------------
    # Bug 3: Edition guard consistency for price_vnd & merge_slims_scans
    # ------------------------------------------------------------------
    def test_bug3_edition_guard_blocks_web_enrich_price_until_cover_merge(self):
        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        front = ld.digitize_book_image(
            img_bgr=dummy_img,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {
                    "nhan_de": "Giáo dục Kinh tế và Pháp luật 11",
                    "bo_sach": "Kết nối tri thức với cuộc sống",
                    "chuong_trinh": "ct2018",
                    "la_sgk": True,
                    "nam_xb": "2023",
                },
            },
            lookup_fn=lambda *a, **kw: {
                "found": True,
                "title": "Giáo dục Kinh tế và Pháp luật 11",
                "price_vnd": 26600,
                "cover_similarity": 0.22,
                "web_match_source": "Nhà Sách Tiki",
            },
            web_enrich_fn=lambda _im, _init: {
                "ok": True,
                "via": "mock_web",
                "fields": {
                    "gia_bia": "26600",
                    "so_trang": "140",
                },
            },
            use_cover_cache=False,
        )
        self.assertIn("không tự điền giá bìa", front["edition_warning"])
        self.assertEqual(front["price_vnd"], "")

        merged = ld.merge_slims_scans(
            front,
            {
                "price_vnd": 19500,
                "price_source": "cover",
                "publish_year": "2023",
                "isbn": "9786040360008",
            },
        )
        self.assertEqual(merged["price_vnd"], 19500)
        self.assertEqual(merged["price_source"], "cover")
        self.assertEqual(merged["edition_warning"], "")

    # ------------------------------------------------------------------
    # Bug 4A & 4B: Multi-subject/publisher rejection, VN author normalization, v_series lookup
    # ------------------------------------------------------------------
    def test_bug4a_rejects_multi_subject_vietjack_and_unrelated_tiki_publisher(self):
        vj_title = "Trọng tâm Lịch sử, Địa lí, Giáo dục kinh tế và pháp luật 11"
        query_title = "Giáo dục Kinh tế và Pháp luật 11"

        def fake_gb_get(*args, **kwargs):
            return _FakeResp(200, {"items": [{"volumeInfo": {"title": vj_title}, "saleInfo": {"listPrice": {"amount": 36300, "currencyCode": "VND"}}}]})

        self.assertFalse(bl.lookup_google_books(query_title, get_fn=fake_gb_get).get("found"))

        pp_html = (
            "<table><tr><th>STT</th><th>ISBN</th><th>Tên</th><th>Tác giả</th><th>Dịch</th>"
            "<th>SL</th><th>Tự XB</th><th>Đối tác</th><th>Số ĐKXB</th></tr>"
            f"<tr><td>1</td><td>9786040371554</td><td>{vj_title}</td><td>VietJack</td>"
            "<td></td><td>1</td><td></td><td>VietJack</td><td>100-2024/CXBTV/1-10/DT</td></tr></table>"
        )
        self.assertFalse(bl.lookup_ppdvn(query_title, get_fn=lambda *a, **k: _FakeResp(200, text=pp_html)).get("found"))

        # lookup_slims_web_match loại VietJack + loại Tiki NXB Dân Trí để fallback sang ứng viên kế tiếp (NXB GDVN)
        def fake_web_get(url, **kwargs):
            host, path = _url_parts(url)
            is_tiki = host == "tiki.vn" or host.endswith(".tiki.vn")
            if is_tiki and path == "/api/v2/products/111":
                return _FakeResp(
                    200,
                    {
                        "authors": [{"name": "Tác giả Lạ"}],
                        "original_price": 36300,
                        "specifications": [{"attributes": [{"code": "publisher_vn", "value": "Nhà Xuất Bản Dân Trí"}]}],
                    },
                )
            if is_tiki and path == "/api/v2/products/222":
                return _FakeResp(
                    200,
                    {
                        "authors": [{"name": "Nguyễn Thị Toan"}],
                        "original_price": 19000,
                        "specifications": [{"attributes": [{"code": "publisher_vn", "value": "NXB Giáo Dục Việt Nam"}]}],
                    },
                )
            if is_tiki and path.startswith("/api/v2/products"):
                return _FakeResp(
                    200,
                    {
                        "data": [
                            {"id": 100, "name": vj_title, "price": 36300, "original_price": 36300, "url_path": "vietjack-gdkt-11"},
                            {"id": 111, "name": "Giáo dục Kinh tế và Pháp luật 11 (Kết nối tri thức)", "price": 36000, "original_price": 36000, "url_path": "gdkt-dan-tri"},
                            {"id": 222, "name": "Giáo dục Kinh tế và Pháp luật 11 Kết nối tri thức", "price": 19000, "original_price": 19000, "url_path": "gdkt-gdvn"},
                        ]
                    },
                )
            if host == "googleapis.com" or host.endswith(".googleapis.com"):
                return _FakeResp(200, {"items": [{"volumeInfo": {"title": vj_title}}]})
            if host == "ppdvn.gov.vn" or host.endswith(".ppdvn.gov.vn"):
                return _FakeResp(200, text=pp_html)
            return _FakeResp(404, {})

        wm = bl.lookup_slims_web_match(
            "Giáo dục Kinh tế và Pháp luật 11 (Kết nối tri thức với cuộc sống)",
            curriculum="ct2018",
            get_fn=fake_web_get,
        )
        self.assertTrue(wm.get("found"))
        self.assertEqual(wm.get("publisher"), "NXB Giáo Dục Việt Nam")
        self.assertEqual(wm.get("price_vnd"), 19000)
        self.assertNotIn("vietjack", wm.get("web_match_url", "").lower())

    def test_bug4b_vn_author_normalization_and_v_series_lookup_arg(self):
        self.assertEqual(lstd.normalize_vn_author_name("Hoàng, Văn Vân"), "Hoàng Văn Vân")
        self.assertEqual(lstd.normalize_vn_author_name("Hoang, Van Van"), "Hoang Van Van")
        self.assertEqual(lstd.normalize_vn_author_name("Vân, Hoàng Văn"), "Hoàng Văn Vân")
        self.assertEqual(lstd.normalize_vn_author_name("Văn Vân Hoàng"), "Hoàng Văn Vân")
        self.assertEqual(lstd.normalize_vn_author_name("Van Van Hoang", hint_author="Hoàng Văn Vân"), "Hoàng Văn Vân")

        # An toàn: không đảo nhầm tên VN hợp lệ, tên nước ngoài, hoặc danh sách nhiều tác giả
        self.assertEqual(lstd.normalize_vn_author_name("Văn Đức Hà"), "Văn Đức Hà")
        self.assertEqual(lstd.normalize_vn_author_name("Minh Ngọc Hà"), "Minh Ngọc Hà")
        self.assertEqual(lstd.normalize_vn_author_name("Văn Tiến Dũng"), "Văn Tiến Dũng")
        self.assertEqual(lstd.normalize_vn_author_name("Paul Van Buren"), "Paul Van Buren")
        self.assertEqual(lstd.normalize_vn_author_name("Coelho, Paulo"), "Paulo Coelho")
        self.assertEqual(lstd.normalize_vn_author_name("Nguyễn Văn A, Trần Văn B"), "Nguyễn Văn A, Trần Văn B")

        self.assertEqual(lstd.extract_primary_author("Vân, Hoàng Văn"), ("Hoàng Văn Vân", ""))
        self.assertEqual(lstd.extract_primary_author("Văn Vân Hoàng"), ("Hoàng Văn Vân", ""))
        self.assertEqual(lstd.extract_primary_author("Coelho, Paulo"), ("Paulo Coelho", ""))
        self.assertEqual(lstd.extract_primary_author("Nguyễn Văn A, Trần Văn B"), ("Nguyễn Văn A", "Trần Văn B"))

        # Kiểm tra lookup_slims_web_match khôi phục tên tác giả bị đảo từ Tiki
        def fake_tiki_inverted(url, **kwargs):
            host, path = _url_parts(url)
            is_tiki = host == "tiki.vn" or host.endswith(".tiki.vn")
            if is_tiki and path == "/api/v2/products/501":
                return _FakeResp(
                    200,
                    {
                        "authors": [{"name": "Văn Vân Hoàng"}],
                        "specifications": [{"attributes": [{"code": "publisher_vn", "value": "NXB Giáo Dục Việt Nam"}]}],
                    },
                )
            if is_tiki and path.startswith("/api/v2/products"):
                return _FakeResp(
                    200,
                    {"data": [{"id": 501, "name": "Tiếng Anh 10 Global Success", "price": 50000, "url_path": "tieng-anh-10"}]},
                )
            return _FakeResp(200, {})

        wm = bl.lookup_slims_web_match(
            "Tiếng Anh 10 Global Success",
            author="Hoàng Văn Vân",
            curriculum="ct2018",
            get_fn=fake_tiki_inverted,
        )
        self.assertTrue(wm.get("found"))
        self.assertEqual(wm.get("author"), "Hoàng Văn Vân")

        # Kiểm tra digitize_book_image gắn v_series vào title gửi lookup_fn khi v_is_tb is True
        seen_titles = []
        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)

        def spy_lookup(q_str, title="", **kwargs):
            seen_titles.append(title)
            return {"found": False}

        ld.digitize_book_image(
            img_bgr=dummy_img,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {
                    "nhan_de": "Giáo dục Kinh tế và Pháp luật 11",
                    "bo_sach": "Kết nối tri thức với cuộc sống",
                    "chuong_trinh": "ct2018",
                    "la_sgk": True,
                },
            },
            lookup_fn=spy_lookup,
            use_cover_cache=False,
        )
        self.assertEqual(seen_titles, ["Giáo dục Kinh tế và Pháp luật 11 (Kết nối tri thức với cuộc sống)"])

    # ------------------------------------------------------------------
    # Bug 5: Honor cloud_provider == "gemini" + OpenRouter fallback
    # ------------------------------------------------------------------
    def test_bug5_gemini_primary_then_openrouter_fallback_on_429(self):
        cfg = {
            "cloud_provider": "gemini",
            "gemini_api_key": "gk-test-1",
            "gemini_model": "gemini-flash-lite-latest",
            "openrouter_api_key": "or-test-1",
            "slims_openrouter_model": "google/gemini-3.1-flash-lite",
            "slims_use_decision_verify": False,
        }
        dummy_img = np.zeros((64, 64, 3), dtype=np.uint8)

        # 1) extract_slims_metadata: Gemini thành công -> gọi Gemini trước, không gọi OpenRouter
        ext_urls_ok = []

        def fake_ext_ok(url, headers=None, json=None, timeout=None):
            ext_urls_ok.append((url, (json or {}).get("model", "")))
            if _url_parts(url)[0] == "generativelanguage.googleapis.com":
                return _FakeResp(200, {"candidates": [{"content": {"parts": [{"text": '{"nhan_de":"Toán 10"}'}]}}]})
            return _FakeResp(500, {})

        with patch.object(gv._GEMINI_SESSION, "post", side_effect=fake_ext_ok):
            r_ok = gv.extract_slims_metadata(dummy_img, cfg=cfg, timeout=10.0)
        self.assertTrue(r_ok.get("ok"))
        self.assertEqual(len(ext_urls_ok), 1)
        self.assertIn("gemini-flash-lite-latest", ext_urls_ok[0][0])

        # 2) extract_slims_metadata: Gemini 429 -> fallback sang OpenRouter google/gemini-3.1-flash-lite
        gv._MODEL_COOLDOWN_UNTIL.clear()
        ext_urls_fb = []

        def fake_ext_fb(url, headers=None, json=None, timeout=None):
            ext_urls_fb.append((url, (json or {}).get("model", "")))
            if _url_parts(url)[0] == "generativelanguage.googleapis.com":
                return _FakeResp(429, {})
            return _FakeResp(200, {"choices": [{"message": {"content": '{"nhan_de":"Toán 10"}'}}]})

        with patch.object(gv._GEMINI_SESSION, "post", side_effect=fake_ext_fb):
            r_fb = gv.extract_slims_metadata(dummy_img, cfg=cfg, timeout=10.0)
        self.assertTrue(r_fb.get("ok"))
        self.assertEqual(len(ext_urls_fb), 2)
        self.assertIn("gemini-flash-lite-latest", ext_urls_fb[0][0])
        self.assertTrue(_host_matches(ext_urls_fb[1][0], "openrouter.ai"))
        self.assertEqual(ext_urls_fb[1][1], "google/gemini-3.1-flash-lite")

        # 3) enrich_slims_with_web_search: Gemini trước, lỗi/429 -> fallback OpenRouter
        gv._MODEL_COOLDOWN_UNTIL.clear()
        snippets = [{"source": "Tiki", "title": "Toán 10", "snippet": "Sách giáo khoa Toán lớp 10 bộ mới do nhóm tác giả Hà Huy Khoái biên soạn đầy đủ kiến thức và bài tập.", "link": "https://tiki.vn/toan-10.html"}]
        enr_calls_ok = []

        def fake_enr_ok(url, headers=None, json=None, timeout=None):
            enr_calls_ok.append((url, (json or {}).get("model", "")))
            return _FakeResp(200, {"candidates": [{"content": {"parts": [{"text": '{"tac_gia_chinh":"Hà Huy Khoái"}'}]}}]})

        r_enr_ok = gv.enrich_slims_with_web_search(
            None,
            initial_fields={"title": "Toán 10"},
            cfg=cfg,
            post_fn=fake_enr_ok,
            search_backend="auto",
            bypass_cache=True,
            snippets=snippets,
        )
        self.assertTrue(r_enr_ok.get("ok"))
        self.assertEqual(len(enr_calls_ok), 1)
        self.assertIn("gemini-flash-lite-latest", enr_calls_ok[0][0])

        gv._MODEL_COOLDOWN_UNTIL.clear()
        enr_calls_fb = []

        def fake_enr_fb(url, headers=None, json=None, timeout=None):
            enr_calls_fb.append((url, (json or {}).get("model", "")))
            if _url_parts(url)[0] == "generativelanguage.googleapis.com":
                return _FakeResp(429, {})
            return _FakeResp(200, {"choices": [{"message": {"content": '{"tac_gia_chinh":"Hà Huy Khoái"}'}}]})

        r_enr_fb = gv.enrich_slims_with_web_search(
            None,
            initial_fields={"title": "Toán 10"},
            cfg=cfg,
            post_fn=fake_enr_fb,
            search_backend="auto",
            bypass_cache=True,
            snippets=snippets,
        )
        self.assertTrue(r_enr_fb.get("ok"))
        self.assertEqual(len(enr_calls_fb), 2)
        self.assertIn("gemini-flash-lite-latest", enr_calls_fb[0][0])
        self.assertIn("openrouter.ai", enr_calls_fb[1][0])
        self.assertEqual(enr_calls_fb[1][1], "google/gemini-3.1-flash-lite")

    # ------------------------------------------------------------------
    # Bug 6: Remove "Kinh phí" fallback when invoice omits supply_source
    # ------------------------------------------------------------------
    def test_bug6_missing_supply_source_stays_empty_and_demo_header_intact(self):
        self.assertEqual(sx.INVOICE_00013695_HEADER.get("supply_source"), "Kinh phí")

        with tempfile.TemporaryDirectory() as td:
            parsed_voucher = {
                "header": {"invoice_no": "HD999", "invoice_date": "18/12/2026", "supplier": "NXB Test"},
                "items": [{"raw_title": "Vật lí 10 (Kết nối tri thức với cuộc sống)", "code": "G1HHXL001h26", "qty": 5, "price": 17100}],
            }
            with patch.object(sx, "parse_invoice_file_bytes", return_value=parsed_voucher):
                mgr = ld.InvoiceBatchManager(td)
                st = mgr.load_voucher_file("hd999.pdf", b"%PDF-1.4", so_so_dktq="DKTQ-99")
            self.assertEqual(st["dktq_registry"]["DKTQ-99"]["supply_source"], "")

            # Reload từ file state trên đĩa cũng giữ ""
            mgr2 = ld.InvoiceBatchManager(td)
            self.assertEqual(mgr2.get_state()["header"].get("supply_source", ""), "")

        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        out = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=[
                {"raw_title": "Vật lí 10 (Kết nối tri thức với cuộc sống)", "code": "G1HHXL001h26", "qty": 5, "price": 17100},
            ],
            invoice_header={"invoice_no": "HD999", "invoice_date": "18/12/2026", "supplier": "NXB Test"},
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {"nhan_de": "Vật lí 10", "bo_sach": "Kết nối tri thức với cuộc sống", "la_sgk": True},
            },
            use_cover_cache=False,
        )
        self.assertTrue(out["matched_invoice"])
        self.assertEqual(out["supply_source"], "")
        self.assertEqual(out["slims_record"]["Nguồn C. cấp"], "")

    # ------------------------------------------------------------------
    # Challenger regression probes: CT2006 vs KNTT/CTST abbr & web_enrich co_authors
    # ------------------------------------------------------------------
    def test_bug1_ct2006_filters_abbreviated_kntt_ctst_snippets_fail_closed(self):
        post_calls = []

        def fake_post(*args, **kwargs):
            post_calls.append(args)
            return _FakeResp(
                200,
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": '{"tac_gia_chinh":"Vũ Văn Hùng","gia_bia":"17100","nguon_tra_cuu":"https://tiki.vn/vat-li-10-kntt.html"}'
                                    }
                                ]
                            }
                        }
                    ]
                },
            )

        init_06 = {"title": "Vật lí 10", "chuong_trinh": "ct2006", "la_sgk": True}
        ct18_abbr_snippets = [
            {
                "source": "Tiki",
                "title": "Vật lí 10 (KNTT)",
                "snippet": "Tác giả: Vũ Văn Hùng | Giá: 17.100 đ",
                "link": "https://tiki.vn/vat-li-10-kntt.html",
            },
            {
                "source": "Tiki",
                "title": "Vật lí 10 - CTST",
                "snippet": "Giá: 18.000 đ",
                "link": "https://tiki.vn/vat-li-10-ctst.html",
            },
        ]
        kept = gv._filter_grounded_snippets(ct18_abbr_snippets, init_06, bl)
        self.assertEqual(kept, [], f"CT2006 phải loại snippet KNTT/CTST viết tắt, nhận được: {kept}")

        res = gv.enrich_slims_with_web_search(
            None,
            initial_fields=init_06,
            cfg={"cloud_provider": "gemini", "gemini_api_key": "test-gk"},
            post_fn=fake_post,
            search_backend="auto",
            bypass_cache=True,
            snippets=ct18_abbr_snippets,
        )
        self.assertFalse(res.get("ok"))
        self.assertEqual(res.get("error"), "no_grounded_snippets")
        self.assertEqual(len(post_calls), 0)

    def test_bug1_web_enrich_preserves_first_co_author_when_primary_already_known(self):
        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        out = ld.digitize_book_image(
            img_bgr=dummy_img,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {
                    "nhan_de": "Tiếng Anh 10 Global Success",
                    "bo_sach": "Kết nối tri thức với cuộc sống",
                    "chuong_trinh": "ct2018",
                    "la_sgk": True,
                },
            },
            web_enrich_fn=lambda _im, _init: {
                "ok": True,
                "via": "mock_web",
                "fields": {
                    "tac_gia_chinh": "",
                    "dong_tac_gia": "Nguyễn Thị Chi, Lê Kim Dung",
                    "so_trang": "120",
                },
            },
            use_cover_cache=False,
        )
        self.assertEqual(out["author"], "Hoàng Văn Vân")
        self.assertEqual(out["co_authors"], "Nguyễn Thị Chi; Lê Kim Dung")

    # ------------------------------------------------------------------
    # Follow-up 4 fixes: Publisher-ISBN prefix, cross-publisher ISBN, near-dup author, Kim Dong skip
    # ------------------------------------------------------------------
    def test_isbn_matches_publisher_prefix_and_ebook_guard(self):
        self.assertFalse(gv._isbn_matches_publisher("9786044532332", "Nhà xuất bản Giáo dục Việt Nam"))
        self.assertTrue(gv._isbn_matches_publisher("9786040310927", "Nhà xuất bản Giáo dục Việt Nam"))
        self.assertFalse(gv._isbn_matches_publisher("9786042106726", "Nhà xuất bản Văn học"))
        self.assertTrue(gv._isbn_matches_publisher("9786042394062", "Nhà xuất bản Kim Đồng"))
        self.assertFalse(gv._isbn_matches_publisher("9781280394010", "Cambridge University Press"))
        self.assertTrue(gv._isbn_matches_publisher("9780521340632", "Cambridge University Press"))
        self.assertTrue(gv._isbn_matches_publisher("9781280394010", "ProQuest Ebook Central"))

    def test_cross_publisher_isbn_rejected_on_so_do_and_kept_on_kim_dong(self):
        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        out_so_do = ld.digitize_book_image(
            img_bgr=dummy_img,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {
                    "nhan_de": "Số đỏ",
                    "tac_gia_chinh": "Vũ Trọng Phụng",
                    "nha_xb": "Nhà xuất bản Văn học",
                    "la_sgk": False,
                },
            },
            lookup_fn=lambda *a, **kw: {
                "found": True,
                "title": "Số đỏ",
                "publisher": "Nhà xuất bản Kim Đồng",
                "isbn": "9786042106726",
                "web_match_source": "NXB Kim Đồng",
                "cover_similarity": 0.25,
            },
            use_cover_cache=False,
        )
        self.assertEqual(out_so_do["isbn"], "")

        out_kd = ld.digitize_book_image(
            img_bgr=dummy_img,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {
                    "nhan_de": "Đuôi ngắn, tai dài",
                    "tac_gia_chinh": "Phong Thu",
                    "nha_xb": "Nhà xuất bản Kim Đồng",
                    "la_sgk": False,
                },
            },
            lookup_fn=lambda *a, **kw: {
                "found": True,
                "title": "Đuôi ngắn, tai dài",
                "publisher": "Nhà xuất bản Kim Đồng",
                "isbn": "9786042394062",
                "web_match_source": "NXB Kim Đồng",
                "cover_similarity": 0.25,
            },
            use_cover_cache=False,
        )
        self.assertEqual(out_kd["isbn"], "9786042394062")

    def test_near_duplicate_ocr_author_not_merged_as_co_author(self):
        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        out = ld.digitize_book_image(
            img_bgr=dummy_img,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {
                    "nhan_de": "Vật lí 10",
                    "tac_gia_chinh": "Lê Văn Hùng",
                    "bo_sach": "Kết nối tri thức với cuộc sống",
                    "chuong_trinh": "ct2018",
                    "la_sgk": True,
                },
            },
            use_cover_cache=False,
        )
        self.assertEqual(out["author"], "Vũ Văn Hùng")
        self.assertNotIn("Lê Văn Hùng", out["co_authors"])
        self.assertIn("Bùi Gia Thịnh", out["co_authors"])

    def test_lookup_slims_web_match_skips_kim_dong_when_publisher_conflicts(self):
        requested_urls: list[str] = []

        def fake_get(url, **kwargs):
            requested_urls.append(str(url))
            return _FakeResp(200, {"data": [], "items": [], "products": []})

        bl.lookup_slims_web_match(
            title="Số đỏ",
            publisher="Nhà xuất bản Văn học",
            get_fn=fake_get,
        )
        self.assertFalse(
            any(_host_matches(u, "nxbkimdong.com.vn") for u in requested_urls),
            f"Không được gọi nxbkimdong.com.vn khi NXB là Văn học: {requested_urls}",
        )

    def test_sgk_rejects_de_kiem_tra_danh_gia_bam_sat_sgk(self):
        self.assertTrue(
            bl._has_book_match_conflict(
                bl._norm("Lịch sử 10 Kết nối tri thức với cuộc sống"),
                bl._norm("Sách - Đề kiểm tra, đánh giá lịch sử 10 (bám sát sgk kết nối tri thức với cuộc sống)"),
            )
        )
        self.assertTrue(
            bl._has_book_match_conflict(
                bl._norm("Vật lí 11 Kết nối tri thức với cuộc sống"),
                bl._norm("Sách - Đề Kiểm Tra, Đánh Giá Vật Lí 11 (Bám Sát SGK Kết Nối Tri Thức Với Cuộc Sống)"),
            )
        )

    def test_garbled_ocr_publisher_upgraded_from_ext_meta(self):
        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        out = ld.digitize_book_image(
            img_bgr=dummy_img,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {
                    "nhan_de": "Lập trình với Python",
                    "tac_gia_chinh": "Học viện Vietstem",
                    "nha_xb": "bai hoc quoc giaha noi",
                    "la_sgk": False,
                },
            },
            lookup_fn=lambda *a, **kw: {
                "found": True,
                "title": "Lập trình với Python",
                "publisher": "Nhà xuất bản Đại học Quốc gia Hà Nội",
                "web_match_source": "Nhà Sách Tiki",
                "cover_similarity": 0.70,
            },
            use_cover_cache=False,
        )
        self.assertEqual(out["publisher"], "Nhà xuất bản Đại học Quốc gia Hà Nội")
        # Valid different publisher MUST NOT be overwritten
        self.assertFalse(
            ld._prefer_ext_publisher_over_garbled("Nhà xuất bản Văn học", "Nhà xuất bản Kim Đồng")
        )
        # Front-cover RapidOCR CIP fragment (without real CIP fields) must not override Vision publisher
        out_cip = ld.digitize_book_image(
            img_bgr=dummy_img,
            ocr_text="nhà xuất bản bai hoc quoc giaha noi",
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {
                    "nhan_de": "Lập trình với Python",
                    "tac_gia_chinh": "Học viện Vietstem",
                    "nha_xb": "Nhà xuất bản Đại học Quốc gia Hà Nội",
                    "la_sgk": False,
                },
            },
            use_cover_cache=False,
        )
        self.assertEqual(out_cip["publisher"], "Nhà xuất bản Đại học Quốc gia Hà Nội")


if __name__ == "__main__":
    unittest.main()
