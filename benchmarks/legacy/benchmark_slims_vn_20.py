# -*- coding: utf-8 -*-
"""
benchmark_slims_vn_20.py - Kiểm thử thực chiến 20 cuốn sách XUẤT BẢN TẠI VIỆT NAM:
  - ~9 cuốn SGK Chương trình mới (CT 2018 - Lớp 10/11/12)
  - ~5 cuốn SGK Chương trình cũ (CT 2006 - Đại số, Hình học, Giải tích, Vật lí/Hóa học cũ, GDCD)
  - ~6 cuốn sách Việt Nam ngoài SGK (Sách tham khảo, Giáo trình, Văn học Việt Nam)

Đo kiểm trực tiếp qua pipeline sản phẩm (`google/gemini-3.1-flash-lite` + `RapidOCR` + `lookup_slims_web_match` + `enrich_slims_with_web_search` + `INVOICE_00013695_ITEMS`).
"""

from __future__ import annotations

import csv
import json
import os
import random
import re
import sys
import time
import unicodedata

import cv2
import numpy as np
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from booksort.ocr import core as core
from booksort.data import book_lookup as blookup
from booksort.vision import gemini_vision as gv
from booksort.library import digitization as ld
from booksort.library import slims_exporter as sx

OUT_CSV = os.path.join(ROOT, "benchmark_slims_vn_20_results.csv")
TMP_DIR = os.path.join(ROOT, "scratch_slims_vn_20")
os.makedirs(TMP_DIR, exist_ok=True)


def _strip_accents(s: str) -> str:
    s = unicodedata.normalize("NFD", str(s or "").lower().replace("đ", "d"))
    return "".join(ch for ch in s if unicodedata.category(ch) != "Mn")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", _strip_accents(s))).strip()


def _download_img(url: str, out_path: str) -> bool:
    if not url:
        return False
    try:
        r = requests.get(
            url,
            timeout=10.0,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) BookSortAI/1.0"},
        )
        if r.status_code != 200 or len(r.content) < 2500:
            return False
        arr = np.frombuffer(r.content, dtype=np.uint8)
        im = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if im is None or im.shape[0] < 80 or im.shape[1] < 60:
            return False
        cv2.imwrite(out_path, im)
        return True
    except (requests.RequestException, OSError, cv2.error, ValueError, TypeError):
        return False


def _search_tiki(query: str, limit: int = 8) -> list[dict]:
    try:
        r = requests.get(
            "https://tiki.vn/api/v2/products",
            params={"limit": limit, "q": query, "category": "8322"},
            timeout=8.0,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        if r.status_code != 200:
            return []
        return r.json().get("data") or []
    except (requests.RequestException, ValueError, TypeError, KeyError):
        return []


def _search_google_books_cover(query: str, gb_key: str = "") -> list[dict]:
    try:
        params = {"q": query, "maxResults": 6}
        if gb_key:
            params["key"] = gb_key
        r = requests.get("https://www.googleapis.com/books/v1/volumes", params=params, timeout=8.0)
        if r.status_code != 200:
            return []
        out = []
        for it in (r.json().get("items") or []):
            vi = it.get("volumeInfo") or {}
            links = vi.get("imageLinks") or {}
            thumb = links.get("thumbnail") or links.get("smallThumbnail") or ""
            if thumb:
                thumb = thumb.replace("http://", "https://").replace("&edge=curl", "")
                out.append({
                    "title": vi.get("title", ""),
                    "authors": ", ".join(vi.get("authors") or []),
                    "publisher": vi.get("publisher", ""),
                    "thumb": thumb,
                })
        return out
    except (requests.RequestException, ValueError, TypeError, KeyError):
        return []


def collect_20_vn_books(gb_key: str = "") -> list[dict]:
    rng = random.Random(20261210)
    books: list[dict] = []
    seen_titles: set[str] = set()

    # 1. 9 cuốn SGK CT 2018 (Lớp 10, 11, 12) từ Hành Trang Số (seed_covers/manifest.json)
    manifest_p = os.path.join(ROOT, "seed_covers", "manifest.json")
    if os.path.isfile(manifest_p):
        with open(manifest_p, encoding="utf-8") as f:
            manifest = json.load(f)
        hs_10_12 = [
            m for m in manifest
            if m.get("source") == "nxbgd"
            and re.search(r"\b(10|11|12)\b", str(m.get("title", "")))
            and not any(k in _norm(m.get("title", "")) for k in ("chuyen de", "bai tap"))
            and os.path.isfile(os.path.join(ROOT, m["path"]))
        ]
        rng.shuffle(hs_10_12)
        for m in hs_10_12:
            if len([b for b in books if b["expected_type"] == "ct2018"]) >= 9:
                break
            nt = _norm(m["title"])
            if nt in seen_titles:
                continue
            seen_titles.add(nt)
            books.append({
                "expected_type": "ct2018",
                "source": "HanhTrangSo_NXBGD",
                "expected_title": m["title"],
                "expected_author": "",
                "expected_publisher": "Nhà xuất bản Giáo dục Việt Nam",
                "path": os.path.join(ROOT, m["path"]),
            })

    # 2. 5 cuốn SGK CT 2006 (Đại số, Hình học, Giải tích, Vật lí cũ, Hóa học cũ, GDCD) từ Tiki / Google Books
    ct2006_queries = [
        ("Đại số 10 NXB Giáo dục", "Đại số 10"),
        ("Hình học 10 NXB Giáo dục", "Hình học 10"),
        ("Giải tích 12 NXB Giáo dục", "Giải tích 12"),
        ("Giáo dục công dân 10 NXB Giáo dục", "Giáo dục công dân 10"),
        ("Vật lí 10 Lương Duyên Bình", "Vật lí 10"),
        ("Hóa học 10 Nguyễn Xuân Trường", "Hóa học 10"),
    ]
    ct2006_got = 0
    for idx, (q, exp_t) in enumerate(ct2006_queries):
        if ct2006_got >= 5:
            break
        picked = None
        for p in _search_tiki(q, limit=6):
            nt = _norm(p.get("name", ""))
            if any(k in nt for k in ("ket noi", "chan troi", "canh dieu", "giai bai tap", "hoc tot", "sbt", "tham khao")):
                continue
            if _norm(exp_t.split()[0]) not in nt:
                continue
            thumb = p.get("thumbnail_url") or ""
            out_p = os.path.join(TMP_DIR, f"ct2006_{idx}.jpg")
            if _download_img(thumb, out_p):
                picked = {"title": p.get("name", exp_t), "path": out_p, "src": "Tiki_CT2006"}
                break
        if not picked:
            for g in _search_google_books_cover(q, gb_key=gb_key):
                nt = _norm(g["title"])
                if any(k in nt for k in ("ket noi", "chan troi", "canh dieu", "giai bai")):
                    continue
                out_p = os.path.join(TMP_DIR, f"ct2006_{idx}.jpg")
                if _download_img(g["thumb"], out_p):
                    picked = {"title": g["title"], "path": out_p, "src": "GoogleBooks_CT2006"}
                    break
        if picked:
            ct2006_got += 1
            books.append({
                "expected_type": "ct2006",
                "source": picked["src"],
                "expected_title": exp_t,
                "expected_author": "",
                "expected_publisher": "Nhà xuất bản Giáo dục Việt Nam",
                "path": picked["path"],
            })

    # 3. 6 cuốn sách Việt Nam ngoài SGK (tham khảo, giáo trình, văn học VN) từ Tiki
    non_sgk_queries = [
        "Để học tốt Ngữ văn 11",
        "Bài tập nâng cao Toán 10",
        "Mắt biếc Nguyễn Nhật Ánh",
        "Số đỏ Vũ Trọng Phụng",
        "Dế Mèn phiêu lưu ký Tô Hoài",
        "Giáo trình lập trình Python",
        "Lịch sử Việt Nam bằng tranh",
        "Ôn thi THPT Quốc gia môn Vật lí",
    ]
    rng.shuffle(non_sgk_queries)
    non_got = 0
    for idx, q in enumerate(non_sgk_queries):
        if len(books) >= 20 or non_got >= 6:
            break
        for p in _search_tiki(q, limit=5):
            name = str(p.get("name") or "").strip()
            nt = _norm(name)
            if not name or nt in seen_titles:
                continue
            thumb = p.get("thumbnail_url") or ""
            out_p = os.path.join(TMP_DIR, f"nonsgk_{idx}.jpg")
            if _download_img(thumb, out_p):
                seen_titles.add(nt)
                non_got += 1
                books.append({
                    "expected_type": "non_sgk",
                    "source": "Tiki_VN",
                    "expected_title": name,
                    "expected_author": "",
                    "expected_publisher": "",
                    "path": out_p,
                })
                break

    return books[:20]


def main():
    cfg = gv.load_app_config()
    gb_key = str(cfg.get("google_books_api_key") or "").strip()

    print("=== Thu thập 20 cuốn sách xuất bản tại Việt Nam (CT 2018, CT 2006, Ngoài SGK) ===", flush=True)
    books = collect_20_vn_books(gb_key=gb_key)
    counts = {}
    for b in books:
        counts[b["expected_type"]] = counts.get(b["expected_type"], 0) + 1
    print(f"Đã thu thập {len(books)} cuốn: {counts}", flush=True)

    def _vision_cb(im):
        return gv.extract_slims_metadata(im, cfg=cfg, timeout=15.0, grounded_web=False)

    def _local_ocr_cb(im):
        return core.rapidocr_fallback_read(im, mode_key="mode7")

    def _lookup_cb(q_str, title="", publisher="", isbn="", img_bgr=None, author="", curriculum=""):
        cache = blookup.get_default_cache()
        eff_title = str(title or q_str or "").strip()
        res = blookup.lookup_slims_web_match(
            title=eff_title, img_bgr=img_bgr, publisher=publisher, isbn=isbn,
            google_books_api_key=gb_key, timeout=2.8, cache=cache,
            author=author, curriculum=curriculum,
        )
        if res and res.get("found"):
            return res
        off = blookup.lookup_offline_catalog(str(q_str or "").strip(), cache=cache)
        return off if (off and off.get("found")) else None

    def _web_enrich_cb(im, init_fields):
        return gv.enrich_slims_with_web_search(im, initial_fields=init_fields, cfg=cfg, timeout=5.5)

    rows_out = []
    ct18_to_06 = 0
    ct06_to_18_inv = 0
    nonsgk_to_inv = 0
    latencies = []

    for i, b in enumerate(books, 1):
        im = cv2.imread(b["path"])
        t0 = time.perf_counter()
        info = ld.digitize_book_image(
            img_bgr=im,
            lookup_fn=_lookup_cb,
            invoice_items=sx.INVOICE_00013695_ITEMS,
            invoice_header=sx.INVOICE_00013695_HEADER,
            vision_fn=_vision_cb,
            web_enrich_fn=_web_enrich_cb,
            local_ocr_fn=_local_ocr_cb,
            use_cover_cache=False,
        )
        ms = int(round((time.perf_counter() - t0) * 1000))
        latencies.append(ms)

        exp_type = b["expected_type"]
        inv_hit = bool(info.get("matched_invoice"))
        mis = bool(info.get("edition_mismatch"))
        warn = str(info.get("edition_warning") or "")
        is_06_warn = "2006" in warn
        bin13 = (info.get("standard_bin_13") or {}).get("code", "")
        row19 = (info.get("standard_row_19") or {}).get("row_id", "")

        status = "PASS"
        if exp_type == "ct2018":
            if is_06_warn or mis:
                ct18_to_06 += 1
                status = "FAIL:CT2018_MARKED_CT2006"
        elif exp_type == "ct2006":
            if inv_hit:
                ct06_to_18_inv += 1
                status = "FAIL:CT2006_HIJACKED_BY_2026_INVOICE"
        elif exp_type == "non_sgk":
            if inv_hit or is_06_warn or bin13 == "N11":
                nonsgk_to_inv += 1
                status = f"FAIL:NONSGK_MISCLASSIFIED({bin13}/inv={inv_hit})"

        print(
            f"[{i:02d}/{len(books)}] {status:34s} | {exp_type:7s} | {b['source']:17s} | {ms:5d}ms | "
            f"inv={str(inv_hit):5s} mis={str(mis):5s} | {bin13}/{row19} | ddc={info.get('ddc',''):7s} | "
            f"pr={str(info.get('price_vnd','')):6s} | {info.get('title','')!r} | auth={info.get('author','')!r}",
            flush=True,
        )
        rows_out.append({
            "idx": i,
            "expected_type": exp_type,
            "source": b["source"],
            "expected_title": b["expected_title"],
            "predicted_title": info.get("title", ""),
            "author": info.get("author", ""),
            "author_source": info.get("author_source", ""),
            "publisher": info.get("publisher", ""),
            "publish_year": info.get("publish_year", ""),
            "price_vnd": info.get("price_vnd", ""),
            "ddc": info.get("ddc", ""),
            "bin13": bin13,
            "row19": row19,
            "matched_invoice": inv_hit,
            "edition_mismatch": mis,
            "edition_warning": warn,
            "vision_via": info.get("vision_via", ""),
            "latency_ms": ms,
            "status": status,
        })

    with open(OUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows_out[0].keys()))
        w.writeheader()
        w.writerows(rows_out)

    pass_cnt = sum(1 for r in rows_out if r["status"] == "PASS")
    avg_ms = sum(latencies) / max(1, len(latencies))
    print("\n=== TỔNG KẾT 20 CUỐN VIỆT NAM ===", flush=True)
    print(f"  - Đạt (không lộn CT 2006 / CT 2018 / Ngoài SGK): {pass_cnt}/{len(rows_out)} ({pass_cnt/len(rows_out)*100:.1f}%)", flush=True)
    print(f"  - CT 2018 bị nhận nhầm CT 2006: {ct18_to_06}", flush=True)
    print(f"  - CT 2006 bị hóa đơn 2026 cướp: {ct06_to_18_inv}", flush=True)
    print(f"  - Sách ngoài SGK bị ép vào N11/hóa đơn: {nonsgk_to_inv}", flush=True)
    print(f"  - Độ trễ TB: {avg_ms:.0f} ms", flush=True)
    print(f"  - CSV chi tiết: {OUT_CSV}", flush=True)


if __name__ == "__main__":
    main()
