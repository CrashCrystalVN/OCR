# -*- coding: utf-8 -*-
"""
benchmark_slims_full_20.py - Kiểm thử thực chiến chế độ SLiMS ĐẦY ĐỦ (Full SLiMS Cataloging)
trên 20 cuốn sách NGẪU NHIÊN từ 3 nguồn:
  - 8 cuốn tải trực tiếp từ Tiki API (+ product detail API để lấy ground-truth tác giả, NXB)
  - 6 cuốn ngẫu nhiên từ Hành trang số (seed_covers/manifest.json)
  - 6 cuốn tải trực tiếp từ OpenLibrary API (kèm author_name, publisher, first_publish_year)

Đánh giá đầy đủ các trường biên mục SLiMS theo đúng luồng `ui_modern.py:_run_slims_scan_async`:
  - `library_digitization.digitize_book_image`
  - `gemini_vision.extract_slims_metadata`
  - `book_lookup.lookup_slims_web_match` (+ `lookup_offline_catalog` fallback)
  - `gemini_vision.enrich_slims_with_web_search`
  - `booksort.core.shelf_locator.resolve_shelf_location`
"""

from __future__ import annotations

import csv
from difflib import SequenceMatcher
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

from booksort.data import book_lookup as blookup
from booksort.vision import gemini_vision as gv
from booksort.library import digitization as ld
from booksort.core.shelf_locator import resolve_shelf_location
import logging

_LOG = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT_CSV = os.path.join(BASE_DIR, "benchmark_slims_full_20_results.csv")
TMP_DIR = os.path.join(BASE_DIR, "scratch_slims_full_20")
os.makedirs(TMP_DIR, exist_ok=True)


def _strip_accents(s: str) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFD", str(s).lower().replace("đ", "d"))
    return "".join(ch for ch in s if unicodedata.category(ch) != "Mn")


def norm_text(s: str) -> str:
    if not s:
        return ""
    s = str(s).replace("&", " va ")
    s = _strip_accents(s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def clean_tiki_title(s: str) -> str:
    """Loại bỏ tiền tố/hậu tố thương mại trên Tiki để lấy nhan đề lõi khách quan."""
    t = str(s or "").strip()
    t = re.sub(
        r"^\s*(?:combo\s+)?(?:sách|sach)\s*(?:văn học kinh điển|công nghệ thông tin|khoa học diệu kì|lịch sử việt nam bằng tranh|nhiệm vụ khoa học kỳ bí|tâm lý học|kinh tế)?\s*[-–:.]\s*",
        "",
        t,
        flags=re.IGNORECASE,
    )
    t = re.sub(r"^\s*giáo\s*trình\s+", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", t)
    # Cắt hậu tố kiểu "- Nhã Nam", "- NXB Trẻ", ": Tái Bản..."
    t = re.sub(
        r"\s*[-–]\s*(?:nhã nam|nha nam|nxb\b.*|tái bản.*|tai ban.*|bìa cứng.*|bia cung.*|tặng kèm.*|tang kem.*|bản quyền.*|ban quyen.*)$",
        "",
        t,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", t).strip()


_TITLE_STOP = {
    "sach", "tap", "bo", "tai", "ban", "moi", "nxb", "combo", "bia", "cung", "mem",
    "the", "and", "of", "in", "a", "an", "to", "for", "with", "edition", "book",
}


def title_matches(expected: str, predicted: str, publisher_hint: str = "") -> tuple[bool, float]:
    ne = norm_text(clean_tiki_title(expected)) or norm_text(expected)
    np_ = norm_text(clean_tiki_title(predicted)) or norm_text(predicted)
    if publisher_hint:
        nh = norm_text(publisher_hint)
        if nh and ne.startswith(nh + " "):
            ne = ne[len(nh) + 1:].strip()
    if not ne or not np_:
        return False, 0.0
    if len(ne) >= 5 and (ne in np_ or np_ in ne):
        return True, 1.0
    seq = SequenceMatcher(None, ne, np_).ratio()
    toks_e = [t for t in ne.split() if t not in _TITLE_STOP and len(t) >= 2]
    toks_p = set(np_.split())
    if not toks_e:
        toks_e = ne.split()
    overlap = sum(1 for t in toks_e if t in toks_p) / max(1, len(toks_e))
    score = max(seq, overlap)
    return (overlap >= 0.65 or seq >= 0.65), round(score, 3)


def _norm_author(s: str) -> str:
    t = norm_text(s)
    # Bỏ chức danh / vai trò biên soạn nếu có
    t = re.sub(r"\b(tong chu bien|chu bien|tac gia|bien soan|dich gia|nhieu tac gia|et al)\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def author_matches(expected_gt: str, pred_author: str, pred_co: str = "") -> tuple[bool, str]:
    pa = _norm_author(pred_author)
    pco = _norm_author(pred_co)
    combined_pred = f"{pa} {pco}".strip()
    if not pa:
        return False, "empty_author"
    # Loại trừ trường hợp nhầm tên NXB thành tác giả
    if any(k in pa for k in ("nha xuat ban", "nxb ", "education", "publishing", "university press")) and len(pa.split()) <= 6:
        return False, "publisher_as_author"

    if not expected_gt or norm_text(expected_gt) in ("nhieu tac gia", "unknown", "none", "dang cap nhat", "khong ro", ""):
        # Không có GT tác giả cụ thể (vd Hành trang số manifest hoặc Tiki ghi 'none'): yêu cầu tên tác giả hợp lệ >= 2 từ
        return (len(pa.split()) >= 2), ("ok_nonempty" if len(pa.split()) >= 2 else "too_short")

    eg = _norm_author(expected_gt)
    if not eg:
        return (len(pa.split()) >= 2), "ok_nonempty"
    if eg in combined_pred or pa in eg:
        return True, "exact_or_contains"

    toks_e = [t for t in eg.split() if len(t) >= 2]
    toks_p = set(combined_pred.split())
    if not toks_e:
        return False, "empty_gt_tokens"
    overlap = sum(1 for t in toks_e if t in toks_p) / len(toks_e)
    # Chấp nhận viết tắt tên (vd "J.K. Rowling" vs "Rowling" hoặc "J K Rowling")
    last_e = toks_e[-1]
    if overlap >= 0.5 or (len(last_e) >= 4 and last_e in toks_p):
        return True, f"overlap={overlap:.2f}"
    if SequenceMatcher(None, eg, pa).ratio() >= 0.68:
        return True, "fuzzy"
    return False, f"mismatch({pred_author!r} vs {expected_gt!r})"


def _norm_publisher(s: str) -> str:
    t = norm_text(s)
    replacements = (
        ("nha xuat ban", "nxb"),
        ("nha xb", "nxb"),
        ("giao duc viet nam", "gdvn"),
        ("giao duc vn", "gdvn"),
        ("dai hoc quoc gia", "dhqg"),
        ("dai hoc su pham", "dhsp"),
        ("thanh pho ho chi minh", "tphcm"),
        ("tp hcm", "tphcm"),
        ("tp ho chi minh", "tphcm"),
        ("ha noi", "hn"),
        ("university press", "up"),
        ("publishing house", "pub"),
        ("publishing", "pub"),
        ("publishers", "pub"),
        ("press", "p"),
    )
    for old, new in replacements:
        t = t.replace(old, new)
    # Bỏ từ nối chung chung
    toks = [w for w in t.split() if w not in ("nxb", "cong", "ty", "tnhh", "sach", "va", "books", "pub", "the", "of", "inc", "ltd")]
    return " ".join(toks).strip() or t.strip()


def publisher_matches(expected_gt: str | list[str], pred_pub: str) -> tuple[bool, str]:
    pp = _norm_publisher(pred_pub)
    if not str(pred_pub or "").strip():
        return False, "empty_publisher"
    candidates = [expected_gt] if isinstance(expected_gt, str) else list(expected_gt or [])
    candidates = [str(c).strip() for c in candidates if str(c).strip() and norm_text(c) not in ("khong co", "dang cap nhat", "none")]
    if not candidates:
        return True, "ok_nonempty"
    for cand in candidates:
        ep = _norm_publisher(cand)
        if not ep:
            continue
        if ep in pp or pp in ep:
            return True, "contains"
        toks_e = set(ep.split())
        toks_p = set(pp.split())
        if toks_e and toks_p:
            overlap = len(toks_e & toks_p) / max(1, min(len(toks_e), len(toks_p)))
            if overlap >= 0.5:
                return True, f"overlap={overlap:.2f}"
        if SequenceMatcher(None, ep, pp).ratio() >= 0.65:
            return True, "fuzzy"
    return False, f"mismatch({pred_pub!r} vs {candidates[0]!r})"


def _download_img(url: str, name: str):
    try:
        r = requests.get(url, timeout=12, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        if r.status_code != 200 or len(r.content) < 5000:
            return None
        arr = np.frombuffer(r.content, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None or min(img.shape[:2]) < 90 or float(img.std()) < 22.0:
            return None
        p = os.path.join(TMP_DIR, name)
        cv2.imwrite(p, img)
        return img
    except (requests.RequestException, OSError, cv2.error, ValueError, TypeError):
        return None


def _fetch_tiki_detail(pid: int) -> tuple[str, list[str]]:
    """Lấy (author, [manufacturer/NXB, publisher_vn/phát hành]) ground-truth từ Tiki product detail API."""
    try:
        r = requests.get(
            f"https://tiki.vn/api/v2/products/{pid}",
            timeout=8,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
        )
        if r.status_code != 200:
            return "", []
        d = r.json()
        authors = [
            str(a.get("name") or "").strip()
            for a in (d.get("authors") or [])
            if isinstance(a, dict) and str(a.get("name") or "").strip()
            and norm_text(str(a.get("name") or "")) not in ("none", "khong co", "dang cap nhat")
        ]
        author_str = ", ".join(authors)
        nxb_str = ""
        dist_str = ""
        for spec in (d.get("specifications") or []):
            for attr in (spec.get("attributes") or []):
                code = str(attr.get("code") or "")
                val = str(attr.get("value") or "").strip()
                if not val or norm_text(val) in ("khong co", "dang cap nhat", "none"):
                    continue
                if code == "manufacturer" and not nxb_str:
                    nxb_str = val
                elif code == "publisher_vn" and not dist_str:
                    dist_str = val
        pubs = [p for p in (nxb_str, dist_str) if p]
        return author_str, pubs
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
        return "", []


def gather_20_random_books(gb_key: str = "") -> list[dict]:
    rng = random.SystemRandom()
    items: list[dict] = []
    seen_titles: set[str] = set()

    # 1. Tiki (8 cuốn ngẫu nhiên từ nhiều thể loại)
    tiki_queries = [
        "sách văn học kinh điển",
        "sách kinh tế quản trị",
        "sách khoa học vũ trụ",
        "sách lịch sử việt nam",
        "sách tâm lý học",
        "sách thiếu nhi hay",
        "sách học tiếng anh",
        "sách lập trình công nghệ",
    ]
    rng.shuffle(tiki_queries)
    tiki_pool: list[dict] = []
    for q in tiki_queries:
        try:
            r = requests.get(
                "https://tiki.vn/api/v2/products",
                params={"limit": 12, "q": q},
                timeout=8,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            )
            if r.status_code == 200:
                for p in (r.json().get("data") or []):
                    pid = p.get("id")
                    nm = str(p.get("name") or "").strip()
                    thumb = str(p.get("thumbnail_url") or "").strip()
                    if pid and nm and thumb.startswith("http"):
                        # Nâng độ phân giải thumbnail Tiki nếu có w280 -> w750
                        hi_thumb = re.sub(r"/cache/\d+x\d+/", "/cache/w750/", thumb)
                        tiki_pool.append({
                            "source": "Tiki",
                            "pid": int(pid),
                            "expected_title": nm,
                            "url": hi_thumb,
                            "fallback_url": thumb,
                        })
        except (requests.RequestException, ValueError, TypeError, KeyError):
            _LOG.debug("Bỏ qua lỗi (%s:294)", __name__, exc_info=True)

    rng.shuffle(tiki_pool)
    for it in tiki_pool:
        nt = norm_text(clean_tiki_title(it["expected_title"]))[:28]
        if not nt or nt in seen_titles:
            continue
        au_gt, pubs_gt = _fetch_tiki_detail(it["pid"])
        if not au_gt or not pubs_gt:
            continue
        if norm_text(it["expected_title"]).startswith("combo "):
            continue
        img = _download_img(it["url"], f"tiki_{len(items)}.jpg")
        if img is None:
            img = _download_img(it["fallback_url"], f"tiki_{len(items)}.jpg")
        if img is None:
            continue
        it["expected_author"] = au_gt
        it["expected_publisher"] = pubs_gt[0]
        it["expected_publishers"] = pubs_gt
        it["expected_year"] = ""
        it["img"] = img
        items.append(it)
        seen_titles.add(nt)
        if len(items) >= 8:
            break

    # 1b. Fallback Google Books (sách Việt Nam có NXB chính thống) nếu Tiki trả HTML/rate-limit
    if len(items) < 8:
        gb_queries = [
            "inpublisher:Trẻ",
            "inpublisher:Kim Đồng",
            "inpublisher:Văn Học",
            "inpublisher:Lao Động",
            "inpublisher:Thế Giới",
            "inpublisher:Tổng Hợp",
            "inpublisher:Thanh Niên",
            "inpublisher:Phụ Nữ",
            "inpublisher:Hội Nhà Văn",
            "inpublisher:Tri Thức",
            "inpublisher:Đà Nẵng",
            "inpublisher:Khoa Học",
            "inpublisher:Công Thương",
            "inpublisher:Thông Tin",
            "inpublisher:Chính Trị",
            "inpublisher:Bách Khoa",
        ]
        rng.shuffle(gb_queries)
        gb_pool: list[dict] = []
        for q in gb_queries:
            try:
                params = {"q": q, "maxResults": 12, "printType": "books", "langRestrict": "vi"}
                if gb_key:
                    params["key"] = gb_key
                r = requests.get("https://www.googleapis.com/books/v1/volumes", params=params, timeout=10)
                if r.status_code == 200:
                    for v in (r.json().get("items") or []):
                        vi = v.get("volumeInfo") or {}
                        ttl = str(vi.get("title") or "").strip()
                        aus = [str(a).strip() for a in (vi.get("authors") or []) if str(a).strip()]
                        pub = str(vi.get("publisher") or "").strip()
                        il = vi.get("imageLinks") or {}
                        thumb = str(il.get("thumbnail") or il.get("smallThumbnail") or "").strip()
                        if (
                            ttl and aus and pub and thumb.startswith("http")
                            and norm_text(aus[0]) != norm_text(pub)
                            and ("nha xuat ban" in norm_text(pub) or "nxb" in norm_text(pub) or any(k in norm_text(pub) for k in ("kim dong", "nha nam", "tre", "van hoc", "lao dong", "the gioi", "thanh nien", "phu nu", "tong hop")))
                        ):
                            hi_thumb = thumb.replace("http://", "https://").replace("&edge=curl", "").replace("zoom=1", "zoom=2")
                            gb_pool.append({
                                "source": "GoogleBooks",
                                "expected_title": ttl,
                                "expected_author": aus[0],
                                "expected_publisher": pub,
                                "expected_publishers": [pub],
                                "expected_year": str(vi.get("publishedDate") or "")[:4],
                                "url": hi_thumb,
                                "fallback_url": thumb.replace("http://", "https://"),
                            })
            except (requests.RequestException, ValueError, TypeError, KeyError):
                _LOG.debug("Bỏ qua lỗi (%s:374)", __name__, exc_info=True)
        rng.shuffle(gb_pool)
        pub_counts: dict[str, int] = {}
        for it in gb_pool:
            nt = norm_text(clean_tiki_title(it["expected_title"]))[:28]
            npub = norm_text(it["expected_publisher"])
            if not nt or nt in seen_titles or (npub and pub_counts.get(npub, 0) >= 2):
                continue
            img = _download_img(it["url"], f"gb_{len(items)}.jpg")
            if img is None:
                img = _download_img(it["fallback_url"], f"gb_{len(items)}.jpg")
            if img is None:
                continue
            it["img"] = img
            items.append(it)
            seen_titles.add(nt)
            if npub:
                pub_counts[npub] = pub_counts.get(npub, 0) + 1
            if len(items) >= 8:
                break

    # 2. Hành trang số (6 cuốn ngẫu nhiên từ seed_covers/manifest.json)
    manifest_p = os.path.join(BASE_DIR, "seed_covers", "manifest.json")
    hts_pool: list[dict] = []
    if os.path.isfile(manifest_p):
        with open(manifest_p, "r", encoding="utf-8") as f:
            raw = json.load(f)
        entries = raw if isinstance(raw, list) else (raw.get("items") or [] if isinstance(raw, dict) else [])
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            rel = str(entry.get("path") or entry.get("file") or "").strip()
            ttl = str(entry.get("title") or entry.get("clean_title") or "").strip()
            if not rel or not ttl or norm_text(ttl) in ("truyen", "khac", "sach"):
                continue
            full_p = os.path.join(BASE_DIR, rel)
            if not os.path.isfile(full_p):
                full_p = os.path.join(BASE_DIR, "seed_covers", os.path.basename(rel))
            if os.path.isfile(full_p):
                nt_hts = norm_text(ttl)
                is_sgk_vn = bool(re.search(r"\b(1[0-2]|[1-9])\b", nt_hts)) and any(
                    k in nt_hts for k in (
                        "toan", "ngu van", "tieng viet", "vat li", "vat ly", "hoa hoc", "sinh hoc",
                        "lich su", "dia li", "dia ly", "tieng anh", "tin hoc", "cong nghe",
                        "dao duc", "tu nhien", "khoa hoc", "giao duc", "hoat dong", "am nhac", "mi thuat",
                    )
                )
                hts_pool.append({
                    "source": "HanhTrangSo",
                    "expected_title": ttl,
                    "expected_author": "",
                    "expected_publisher": "Nhà xuất bản Giáo dục Việt Nam" if is_sgk_vn else "",
                    "expected_year": "",
                    "local_path": full_p,
                })
    rng.shuffle(hts_pool)
    hts_added = 0
    for it in hts_pool:
        nt = norm_text(it["expected_title"])[:28]
        if not nt or nt in seen_titles:
            continue
        img = cv2.imread(it["local_path"])
        if img is None or min(img.shape[:2]) < 90:
            continue
        it["img"] = img
        items.append(it)
        seen_titles.add(nt)
        hts_added += 1
        if hts_added >= 6:
            break

    # 3. OpenLibrary (6 cuốn ngẫu nhiên đa dạng chủ đề)
    ol_queries = [
        "computer science algorithms",
        "world history",
        "organic chemistry",
        "classic literature",
        "astronomy astrophysics",
        "psychology cognition",
    ]
    rng.shuffle(ol_queries)
    ol_pool: list[dict] = []
    for q in ol_queries:
        try:
            r = requests.get(
                "https://openlibrary.org/search.json",
                params={"q": q, "limit": 12, "fields": "title,author_name,publisher,cover_i,cover_edition_key,first_publish_year"},
                timeout=18,
                headers={"User-Agent": "BookSortAI/1.0"},
            )
            if r.status_code == 200:
                for doc in (r.json().get("docs") or []):
                    cid = doc.get("cover_i")
                    ttl = str(doc.get("title") or "").strip()
                    aus = doc.get("author_name") or []
                    pubs = doc.get("publisher") or []
                    if cid and ttl and aus and pubs:
                        ol_pool.append({
                            "source": "OpenLibrary",
                            "expected_title": ttl,
                            "expected_author": str(aus[0]).strip(),
                            "expected_publisher": str(pubs[0]).strip(),
                            "expected_publishers": [str(p).strip() for p in pubs[:50] if str(p).strip()],
                            "cover_edition_key": str(doc.get("cover_edition_key") or "").strip(),
                            "expected_year": str(doc.get("first_publish_year") or "").strip(),
                            "url": f"https://covers.openlibrary.org/b/id/{cid}-L.jpg",
                        })
        except (requests.RequestException, ValueError, TypeError, KeyError):
            _LOG.debug("Bỏ qua lỗi (%s:482)", __name__, exc_info=True)

    rng.shuffle(ol_pool)
    ol_added = 0
    for it in ol_pool:
        nt = norm_text(it["expected_title"])[:28]
        if not nt or nt in seen_titles:
            continue
        img = _download_img(it["url"], f"ol_{ol_added}.jpg")
        if img is None:
            continue
        cek = it.get("cover_edition_key") or ""
        if cek:
            try:
                ed_r = requests.get(f"https://openlibrary.org/books/{cek}.json", timeout=6, headers={"User-Agent": "BookSortAI/1.0"})
                if ed_r.status_code == 200:
                    ed_pubs = [str(p).strip() for p in (ed_r.json().get("publishers") or []) if str(p).strip()]
                    if ed_pubs:
                        it["expected_publishers"] = ed_pubs + [p for p in it["expected_publishers"] if p not in ed_pubs]
                        it["expected_publisher"] = ed_pubs[0]
            except (requests.RequestException, ValueError, TypeError, KeyError):
                _LOG.debug("Bỏ qua lỗi (%s:503)", __name__, exc_info=True)
        it["img"] = img
        items.append(it)
        seen_titles.add(nt)
        ol_added += 1
        if len(items) >= 20 or ol_added >= 8:
            break

    rng.shuffle(items)
    return items[:20]


def run_full_slims_pipeline(img_bgr, cfg: dict, gb_key: str) -> dict:
    """Chạy đúng pipeline SLiMS đầy đủ như `ui_modern.py:_run_slims_scan_async`."""
    cache = blookup.get_default_cache()

    def _vision_cb(im):
        return gv.extract_slims_metadata(im, cfg=cfg, timeout=25.0)

    def _lookup_cb(q_str, title="", publisher="", isbn="", img_bgr=None, author=""):
        q_clean = str(q_str or "").strip()
        eff_title = str(title or "").strip()
        if not eff_title and q_clean and not re.sub(r"[\s\-Xx]", "", q_clean).isdigit():
            eff_title = q_clean
        web_res = blookup.lookup_slims_web_match(
            title=eff_title,
            img_bgr=img_bgr,
            publisher=str(publisher or "").strip(),
            isbn=str(isbn or "").strip(),
            google_books_api_key=gb_key,
            timeout=4.0,
            cache=cache,
            author=str(author or "").strip(),
        )
        if web_res and web_res.get("found"):
            return web_res
        off_res = blookup.lookup_offline_catalog(q_clean, cache=cache)
        if off_res and "vn_catalog" in (off_res.get("sources") or []):
            return None
        if off_res and off_res.get("found"):
            out_fast = dict(off_res)
            if out_fast.get("authors") and not out_fast.get("author"):
                out_fast["author"] = ", ".join(str(a) for a in out_fast["authors"] if a)
            return out_fast
        return None

    def _web_enrich_cb(im, init_fields):
        return gv.enrich_slims_with_web_search(im, initial_fields=init_fields, cfg=cfg, timeout=15.0)

    info = ld.digitize_book_image(
        img_bgr=img_bgr,
        lookup_fn=_lookup_cb,
        invoice_items=None,
        invoice_header=None,
        vision_fn=_vision_cb,
        so_so_dktq="01/NH26-27",
        dkcb_prefix="GK",
        next_dkcb_seq=1,
        copy_count=1,
        web_enrich_fn=_web_enrich_cb,
    )
    loc = resolve_shelf_location(
        title=info.get("title") or "",
        subject=info.get("subject") or "",
        grade=info.get("grade") or "",
        bbk_code=info.get("bbk_code") or "",
        category=info.get("category") or "",
    )
    info["resolved_shelf"] = loc.get("label") or ""
    return info


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    cfg = gv.load_app_config()
    gb_key = str(cfg.get("google_books_api_key") or "").strip()

    print("=== Thu thập 20 cuốn sách ngẫu nhiên từ Tiki/GoogleBooks, Hành trang số, OpenLibrary ===")
    books = gather_20_random_books(gb_key=gb_key)
    print(f"Đã thu thập: {len(books)} cuốn "
          f"(Tiki={sum(1 for b in books if b['source']=='Tiki')}, "
          f"GoogleBooks={sum(1 for b in books if b['source']=='GoogleBooks')}, "
          f"HanhTrangSo={sum(1 for b in books if b['source']=='HanhTrangSo')}, "
          f"OpenLibrary={sum(1 for b in books if b['source']=='OpenLibrary')})")
    if len(books) < 20:
        print(f"CẢNH BÁO: Chỉ thu thập được {len(books)}/20 cuốn.")

    rows = []
    cnt_title = cnt_author = cnt_pub = cnt_year = cnt_cat = cnt_full = 0
    total_ms = 0

    for idx, b in enumerate(books, 1):
        t0 = time.perf_counter()
        err = ""
        info: dict = {}
        try:
            info = run_full_slims_pipeline(b["img"], cfg, gb_key)
        except (requests.RequestException, OSError, RuntimeError, ValueError, TypeError, KeyError, cv2.error) as exc:
            err = str(exc)
        ms = int((time.perf_counter() - t0) * 1000)
        total_ms += ms

        pred_title = str(info.get("title") or "").strip()
        pred_author = str(info.get("author") or "").strip()
        pred_co = str(info.get("co_authors") or "").strip()
        pred_pub = str(info.get("publisher") or "").strip()
        pred_year = str(info.get("publish_year") or "").strip()
        pred_ddc = str(info.get("ddc") or "").strip()
        pred_bbk = str(info.get("bbk_code") or "").strip()
        pred_cutter = str(info.get("title_cutter") or "").strip()
        pred_shelf = str(info.get("resolved_shelf") or info.get("shelf_location") or "").strip()
        has_slims_rec = bool(isinstance(info.get("slims_record"), dict) and info["slims_record"])
        has_isbd = bool(str(info.get("isbd_card") or "").strip())
        has_marc = bool(str(info.get("marc21_mrk") or "").strip())

        ok_title, title_sim = title_matches(b["expected_title"], pred_title, publisher_hint=b.get("expected_publisher", ""))
        ok_author, auth_note = author_matches(b.get("expected_author", ""), pred_author, pred_co)
        ok_pub, pub_note = publisher_matches(b.get("expected_publishers") or b.get("expected_publisher", ""), pred_pub)
        ok_cat = bool(pred_ddc and pred_bbk and pred_cutter and pred_shelf and has_slims_rec and has_isbd and has_marc)
        full_pass = bool(ok_title and ok_author and ok_pub and ok_cat)

        cnt_title += int(ok_title)
        cnt_author += int(ok_author)
        cnt_pub += int(ok_pub)
        cnt_year += int(bool(pred_year))
        cnt_cat += int(ok_cat)
        cnt_full += int(full_pass)

        fail_reasons = []
        if not ok_title:
            fail_reasons.append(f"title({title_sim})")
        if not ok_author:
            fail_reasons.append(f"author({auth_note})")
        if not ok_pub:
            fail_reasons.append(f"pub({pub_note})")
        if not ok_cat:
            fail_reasons.append("catalog_incomplete")
        if err:
            fail_reasons.append(f"err={err[:40]}")

        status = "PASS" if full_pass else ("FAIL:" + "|".join(fail_reasons))
        via = str(info.get("vision_via") or "")
        print(
            f"[{idx:02d}/20] {status[:24]:24s} | {b['source']:11s} | "
            f"T:{'OK' if ok_title else 'NO'} A:{'OK' if ok_author else 'NO'} P:{'OK' if ok_pub else 'NO'} C:{'OK' if ok_cat else 'NO'} | "
            f"{ms:5d}ms | {pred_title[:32]!r} | Au={pred_author[:22]!r} | NXB={pred_pub[:22]!r}"
        )

        rows.append({
            "idx": idx,
            "source": b["source"],
            "expected_title": b["expected_title"],
            "predicted_title": pred_title,
            "title_sim": title_sim,
            "ok_title": ok_title,
            "expected_author": b.get("expected_author", ""),
            "predicted_author": pred_author,
            "co_authors": pred_co,
            "author_source": info.get("author_source", ""),
            "ok_author": ok_author,
            "expected_publisher": b.get("expected_publisher", ""),
            "predicted_publisher": pred_pub,
            "ok_publisher": ok_pub,
            "publish_year": pred_year,
            "ddc": pred_ddc,
            "bbk_code": pred_bbk,
            "shelf_location": pred_shelf,
            "ok_catalog": ok_cat,
            "vision_via": via,
            "latency_ms": ms,
            "status": status,
        })

    with open(OUT_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["idx", "status"])
        w.writeheader()
        w.writerows(rows)

    n = max(1, len(rows))
    print("\n=== TỔNG KẾT FULL SLiMS BENCHMARK (20 CUỐN NGẪU NHIÊN) ===")
    print(f"  - Nhan đề (Title):      {cnt_title}/{n} ({cnt_title * 100.0 / n:.1f}%)")
    print(f"  - Tác giả (Author):     {cnt_author}/{n} ({cnt_author * 100.0 / n:.1f}%)")
    print(f"  - Nhà XB (Publisher):   {cnt_pub}/{n} ({cnt_pub * 100.0 / n:.1f}%)")
    print(f"  - Năm XB (Year filled): {cnt_year}/{n} ({cnt_year * 100.0 / n:.1f}%)")
    print(f"  - Biên mục DDC/BBK/Kệ:  {cnt_cat}/{n} ({cnt_cat * 100.0 / n:.1f}%)")
    print(f"  - FULL SLiMS PASS:      {cnt_full}/{n} ({cnt_full * 100.0 / n:.1f}%)")
    print(f"  - Độ trễ trung bình:    {total_ms // n} ms")
    print(f"  - Đã lưu chi tiết:      {OUT_CSV}")


if __name__ == "__main__":
    main()
