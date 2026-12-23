# -*- coding: utf-8 -*-
"""
benchmark_slims_scaling.py - Kiểm thử & tối ưu SLiMS theo quy mô tăng dần (20 -> 50 -> 100 -> 200 cuốn)
với giám sát ngân sách cứng OpenRouter (<= $1.40).

Hỗ trợ 2 chế độ:
  1. --stage ablation : So sánh tốc độ & độ chính xác Full SLiMS giữa các model OpenRouter trên cùng tập 20 cuốn.
  2. --stage scale    : Chạy quy mô tăng dần (--n 20|50|100|200, --concurrency 1|4) đo Avg/P50/P95 latency,
                        throughput (cuốn/phút), độ chính xác từng trường và chi phí USD thực tế.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import json
import os
import random
import re
import sys
import tempfile
import threading
import time

import cv2
import numpy as np
import requests

from booksort.data import book_lookup as blookup
from booksort.vision import gemini_vision as gv
from booksort.library import digitization as ld
from booksort.core.shelf_locator import resolve_shelf_location

from benchmark_slims_full_20 import (
    BASE_DIR,
    author_matches,
    clean_tiki_title,
    norm_text,
    publisher_matches,
    title_matches,
)
import logging

_LOG = logging.getLogger(__name__)

IMG_CACHE_DIR = os.path.join(BASE_DIR, "scratch_scaling_cache")
os.makedirs(IMG_CACHE_DIR, exist_ok=True)


def get_openrouter_usage(or_key: str) -> tuple[float, float]:
    """Trả về (total_usage_usd, total_credits_usd) từ OpenRouter /api/v1/credits."""
    if not or_key:
        return 0.0, 0.0
    try:
        r = requests.get(
            "https://openrouter.ai/api/v1/credits",
            headers={"Authorization": f"Bearer {or_key}"},
            timeout=10,
        )
        if r.status_code == 200:
            d = (r.json() or {}).get("data") or {}
            return float(d.get("total_usage") or 0.0), float(d.get("total_credits") or 0.0)
    except (requests.RequestException, ValueError, TypeError, KeyError):
        _LOG.debug("Bỏ qua lỗi (%s:62)", __name__, exc_info=True)
    return 0.0, 0.0


def _dl_cached_img(url: str, fname: str):
    p = os.path.join(IMG_CACHE_DIR, fname)
    if os.path.isfile(p):
        im = cv2.imread(p)
        if im is not None and min(im.shape[:2]) >= 90 and float(im.std()) >= 22.0:
            return im
    try:
        r = requests.get(url, timeout=12, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        if r.status_code != 200 or len(r.content) < 5000:
            return None
        arr = np.frombuffer(r.content, dtype=np.uint8)
        im = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if im is None or min(im.shape[:2]) < 90 or float(im.std()) < 22.0:
            return None
        cv2.imwrite(p, im)
        return im
    except (requests.RequestException, OSError, cv2.error, ValueError, TypeError):
        return None


def _load_seed_covers_pool(rng: random.Random) -> list[dict]:
    manifest_p = os.path.join(BASE_DIR, "seed_covers", "manifest.json")
    pool: list[dict] = []
    if not os.path.isfile(manifest_p):
        return pool
    with open(manifest_p, "r", encoding="utf-8") as f:
        raw = json.load(f)
    entries = raw if isinstance(raw, list) else (raw.get("items") or [] if isinstance(raw, dict) else [])
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        rel = str(entry.get("path") or entry.get("file") or "").strip()
        ttl = str(entry.get("title") or entry.get("clean_title") or "").strip()
        if not rel or not ttl or norm_text(ttl) in ("truyen", "khac", "sach") or "man hinh" in norm_text(ttl):
            continue
        full_p = os.path.join(BASE_DIR, rel)
        if not os.path.isfile(full_p):
            full_p = os.path.join(BASE_DIR, "seed_covers", os.path.basename(rel))
        if not os.path.isfile(full_p):
            continue
        nt = norm_text(ttl)
        is_sgk_vn = bool(re.search(r"\b(1[0-2]|[1-9])\b", nt)) and any(
            k in nt for k in (
                "toan", "ngu van", "tieng viet", "vat li", "vat ly", "hoa hoc", "sinh hoc",
                "lich su", "dia li", "dia ly", "tieng anh", "tin hoc", "cong nghe",
                "dao duc", "tu nhien", "khoa hoc", "giao duc", "hoat dong", "am nhac", "mi thuat",
            )
        )
        pool.append({
            "source": "HanhTrangSo",
            "expected_title": ttl,
            "expected_author": "",
            "expected_publisher": "Nhà xuất bản Giáo dục Việt Nam" if is_sgk_vn else "",
            "expected_publishers": ["Nhà xuất bản Giáo dục Việt Nam"] if is_sgk_vn else [],
            "local_path": full_p,
        })
    rng.shuffle(pool)
    return pool


def _load_benchmark_dataset_pool(rng: random.Random) -> list[dict]:
    """Lấy ảnh bìa sạch (rot_0, rot_p15, rot_m15) từ benchmark_dataset/manifest.json."""
    manifest_p = os.path.join(BASE_DIR, "benchmark_dataset", "manifest.json")
    pool: list[dict] = []
    if not os.path.isfile(manifest_p):
        return pool
    with open(manifest_p, "r", encoding="utf-8") as f:
        raw = json.load(f)
    for entry in (raw if isinstance(raw, list) else []):
        if not isinstance(entry, dict):
            continue
        cond = str(entry.get("condition") or "")
        if cond not in ("rot_0", "rot_p15", "rot_m15", "normal", ""):
            continue
        fn = str(entry.get("file") or "").strip()
        lbl = str(entry.get("expected_label") or "").strip()
        m = re.match(r"^A book cover for\s+([^;]+)", lbl, flags=re.IGNORECASE)
        ttl = m.group(1).strip() if m else lbl.split(";")[0].strip()
        if not fn or not ttl or len(ttl) < 3:
            continue
        if any(k in ttl.lower() for k in ("notebook", "album", "colouring book", "journal")):
            continue
        full_p = os.path.join(BASE_DIR, "benchmark_dataset", fn)
        if os.path.isfile(full_p):
            pool.append({
                "source": "BenchmarkDS",
                "expected_title": ttl,
                "expected_author": "",
                "expected_publisher": "",
                "expected_publishers": [],
                "local_path": full_p,
            })
    rng.shuffle(pool)
    return pool


def _fetch_openlibrary_pool(rng: random.Random, target_count: int = 35) -> list[dict]:
    queries = [
        "computer science algorithms",
        "world history",
        "organic chemistry",
        "classic literature",
        "astronomy astrophysics",
        "psychology cognition",
        "machine learning",
        "physics mechanics",
        "economics finance",
        "biology genetics",
    ]
    rng.shuffle(queries)
    raw_cands: list[dict] = []
    for q in queries:
        try:
            r = requests.get(
                "https://openlibrary.org/search.json",
                params={"q": q, "limit": 12, "fields": "title,author_name,publisher,cover_i,cover_edition_key,first_publish_year"},
                timeout=15,
                headers={"User-Agent": "BookSortAI/1.0"},
            )
            if r.status_code == 200:
                for doc in (r.json().get("docs") or []):
                    cid = doc.get("cover_i")
                    ttl = str(doc.get("title") or "").strip()
                    aus = doc.get("author_name") or []
                    pubs = doc.get("publisher") or []
                    if cid and ttl and aus and pubs:
                        raw_cands.append({
                            "source": "OpenLibrary",
                            "expected_title": ttl,
                            "expected_author": str(aus[0]).strip(),
                            "expected_publisher": str(pubs[0]).strip(),
                            "expected_publishers": [str(p).strip() for p in pubs[:50] if str(p).strip()],
                            "cover_edition_key": str(doc.get("cover_edition_key") or "").strip(),
                            "url": f"https://covers.openlibrary.org/b/id/{cid}-L.jpg",
                            "cid": str(cid),
                        })
        except (requests.RequestException, ValueError, TypeError, KeyError):
            _LOG.debug("Bỏ qua lỗi (%s:203)", __name__, exc_info=True)
    rng.shuffle(raw_cands)
    out: list[dict] = []
    seen: set[str] = set()
    for it in raw_cands:
        nt = norm_text(it["expected_title"])[:28]
        if not nt or nt in seen:
            continue
        im = _dl_cached_img(it["url"], f"ol_{it['cid']}.jpg")
        if im is None:
            continue
        cek = it.get("cover_edition_key") or ""
        if cek:
            try:
                ed_r = requests.get(f"https://openlibrary.org/books/{cek}.json", timeout=5, headers={"User-Agent": "BookSortAI/1.0"})
                if ed_r.status_code == 200:
                    ed_pubs = [str(p).strip() for p in (ed_r.json().get("publishers") or []) if str(p).strip()]
                    if ed_pubs:
                        it["expected_publishers"] = ed_pubs + [p for p in it["expected_publishers"] if p not in ed_pubs]
                        it["expected_publisher"] = ed_pubs[0]
            except (requests.RequestException, ValueError, TypeError, KeyError):
                _LOG.debug("Bỏ qua lỗi (%s:224)", __name__, exc_info=True)
        it["img"] = im
        out.append(it)
        seen.add(nt)
        if len(out) >= target_count:
            break
    return out


def _fetch_google_books_vn_pool(rng: random.Random, gb_key: str, target_count: int = 25) -> list[dict]:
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
    ]
    rng.shuffle(gb_queries)
    raw_cands: list[dict] = []
    for q in gb_queries:
        try:
            params = {"q": q, "maxResults": 12, "printType": "books", "langRestrict": "vi"}
            if gb_key:
                params["key"] = gb_key
            r = requests.get("https://www.googleapis.com/books/v1/volumes", params=params, timeout=10)
            if r.status_code == 200:
                for v in (r.json().get("items") or []):
                    vid = str(v.get("id") or "")
                    vi = v.get("volumeInfo") or {}
                    ttl = str(vi.get("title") or "").strip()
                    aus = [str(a).strip() for a in (vi.get("authors") or []) if str(a).strip()]
                    pub = str(vi.get("publisher") or "").strip()
                    il = vi.get("imageLinks") or {}
                    thumb = str(il.get("thumbnail") or il.get("smallThumbnail") or "").strip()
                    if (
                        vid and ttl and aus and pub and thumb.startswith("http")
                        and norm_text(aus[0]) != norm_text(pub)
                        and ("nha xuat ban" in norm_text(pub) or "nxb" in norm_text(pub) or any(
                            k in norm_text(pub) for k in ("kim dong", "nha nam", "tre", "van hoc", "lao dong", "the gioi", "thanh nien", "phu nu", "tong hop", "tri thuc", "hoi nha van")
                        ))
                    ):
                        hi_thumb = thumb.replace("http://", "https://").replace("&edge=curl", "").replace("zoom=1", "zoom=2")
                        raw_cands.append({
                            "source": "GoogleBooks",
                            "expected_title": ttl,
                            "expected_author": aus[0],
                            "expected_publisher": pub,
                            "expected_publishers": [pub],
                            "url": hi_thumb,
                            "fallback_url": thumb.replace("http://", "https://"),
                            "vid": vid,
                        })
        except (requests.RequestException, ValueError, TypeError, KeyError):
            _LOG.debug("Bỏ qua lỗi (%s:282)", __name__, exc_info=True)
    rng.shuffle(raw_cands)
    out: list[dict] = []
    seen: set[str] = set()
    for it in raw_cands:
        nt = norm_text(clean_tiki_title(it["expected_title"]))[:28]
        if not nt or nt in seen:
            continue
        im = _dl_cached_img(it["url"], f"gb_{it['vid']}.jpg")
        if im is None:
            im = _dl_cached_img(it["fallback_url"], f"gb_{it['vid']}.jpg")
        if im is None:
            continue
        it["img"] = im
        out.append(it)
        seen.add(nt)
        if len(out) >= target_count:
            break
    return out


def gather_scaling_dataset(n: int, gb_key: str, seed: int = 20261208) -> list[dict]:
    """Tạo bộ kiểm thử đa nguồn đủ N cuốn không trùng lặp (SeedCovers + GoogleBooks + OpenLibrary + BenchmarkDS)."""
    rng = random.Random(seed)
    items: list[dict] = []
    seen: set[str] = set()

    # Tỷ lệ cân bằng: ~40% Hành trang số/SeedCovers, ~25% GoogleBooks VN, ~25% OpenLibrary, ~10% BenchmarkDS
    n_ol = max(6, min(35, int(n * 0.25)))
    n_gb = max(6, min(25, int(n * 0.25)))
    n_hts = max(6, int(n * 0.45))

    ol_pool = _fetch_openlibrary_pool(rng, target_count=n_ol)
    gb_pool = _fetch_google_books_vn_pool(rng, gb_key=gb_key, target_count=n_gb)
    hts_pool = _load_seed_covers_pool(rng)
    bds_pool = _load_benchmark_dataset_pool(rng)

    def _add_from(pool: list[dict], limit: int):
        added = 0
        for it in pool:
            nt = norm_text(clean_tiki_title(it["expected_title"]))[:28]
            if not nt or nt in seen:
                continue
            if "img" not in it and it.get("local_path"):
                im = cv2.imread(it["local_path"])
                if im is None or min(im.shape[:2]) < 90:
                    continue
                it["img"] = im
            items.append(it)
            seen.add(nt)
            added += 1
            if added >= limit or len(items) >= n:
                break

    _add_from(hts_pool, n_hts)
    _add_from(gb_pool, n_gb)
    _add_from(ol_pool, n_ol)
    if len(items) < n:
        _add_from(hts_pool, n - len(items))
    if len(items) < n:
        _add_from(bds_pool, n - len(items))

    rng.shuffle(items)
    return items[:n]


def run_one_book(book: dict, cfg: dict, gb_key: str, cache_obj: blookup.BookMetadataCache) -> dict:
    t0 = time.perf_counter()
    err = ""
    info: dict = {}

    def _vision_cb(im):
        return gv.extract_slims_metadata(im, cfg=cfg, timeout=15.0)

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
            timeout=3.5,
            cache=cache_obj,
            author=str(author or "").strip(),
        )
        if web_res and web_res.get("found"):
            return web_res
        off_res = blookup.lookup_offline_catalog(q_clean, cache=cache_obj)
        if off_res and "vn_catalog" in (off_res.get("sources") or []):
            return None
        if off_res and off_res.get("found"):
            out_fast = dict(off_res)
            if out_fast.get("authors") and not out_fast.get("author"):
                out_fast["author"] = ", ".join(str(a) for a in out_fast["authors"] if a)
            return out_fast
        return None

    def _web_enrich_cb(im, init_fields):
        return gv.enrich_slims_with_web_search(im, initial_fields=init_fields, cfg=cfg, timeout=12.0)

    try:
        info = ld.digitize_book_image(
            img_bgr=book["img"],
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
    except (requests.RequestException, OSError, RuntimeError, ValueError, TypeError, KeyError, cv2.error) as exc:
        err = str(exc)

    ms = int((time.perf_counter() - t0) * 1000)
    pred_title = str(info.get("title") or "").strip()
    pred_author = str(info.get("author") or "").strip()
    pred_co = str(info.get("co_authors") or "").strip()
    pred_pub = str(info.get("publisher") or "").strip()
    pred_year = str(info.get("publish_year") or "").strip()
    pred_ddc = str(info.get("ddc") or "").strip()
    pred_bbk = str(info.get("bbk_code") or "").strip()
    pred_cutter = str(info.get("title_cutter") or "").strip()
    pred_shelf = str(info.get("resolved_shelf") or info.get("shelf_location") or "").strip()
    has_slims = bool(isinstance(info.get("slims_record"), dict) and info["slims_record"])
    has_isbd = bool(str(info.get("isbd_card") or "").strip())
    has_marc = bool(str(info.get("marc21_mrk") or "").strip())

    ok_title, title_sim = title_matches(book["expected_title"], pred_title, publisher_hint=book.get("expected_publisher", ""))
    ok_author, auth_note = author_matches(book.get("expected_author", ""), pred_author, pred_co)
    ok_pub, pub_note = publisher_matches(book.get("expected_publishers") or book.get("expected_publisher", ""), pred_pub)
    ok_cat = bool(pred_ddc and pred_bbk and pred_cutter and pred_shelf and has_slims and has_isbd and has_marc)
    full_pass = bool(ok_title and ok_author and ok_pub and ok_cat)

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

    return {
        "source": book["source"],
        "expected_title": book["expected_title"],
        "predicted_title": pred_title,
        "ok_title": ok_title,
        "expected_author": book.get("expected_author", ""),
        "predicted_author": pred_author,
        "ok_author": ok_author,
        "expected_publisher": book.get("expected_publisher", ""),
        "predicted_publisher": pred_pub,
        "ok_publisher": ok_pub,
        "publish_year": pred_year,
        "ddc": pred_ddc,
        "shelf_location": pred_shelf,
        "ok_catalog": ok_cat,
        "full_pass": full_pass,
        "vision_via": str(info.get("vision_via") or ""),
        "web_used": bool(info.get("web_match_info") and "Web" in str((info.get("web_match_info") or {}).get("source") or "")),
        "latency_ms": ms,
        "status": "PASS" if full_pass else ("FAIL:" + "|".join(fail_reasons)),
    }


def evaluate_batch(
    books: list[dict],
    model_id: str,
    provider: str,
    concurrency: int,
    base_cfg: dict,
    gb_key: str,
    or_key: str,
    baseline_usage: float,
    budget_limit_session: float,
    out_csv: str,
) -> dict:
    cfg = dict(base_cfg)
    cfg["cloud_provider"] = provider
    if model_id:
        cfg["slims_openrouter_model"] = model_id
        cfg["openrouter_model"] = model_id

    tmp_cache_dir = tempfile.mkdtemp(prefix="slims_cold_cache_")
    cache_obj = blookup.BookMetadataCache(path=os.path.join(tmp_cache_dir, "cold_cache.json"))

    u0, _ = get_openrouter_usage(or_key)
    t_wall0 = time.perf_counter()
    results: list[dict] = []
    lock = threading.Lock()
    stop_flag = {"stop": False}

    def _worker(idx: int, b: dict) -> dict | None:
        if stop_flag["stop"]:
            return None
        res = run_one_book(b, cfg, gb_key, cache_obj)
        res["idx"] = idx
        with lock:
            if len(results) % 10 == 9:
                cur_u, _ = get_openrouter_usage(or_key)
                if cur_u > 0 and (cur_u - baseline_usage) >= budget_limit_session:
                    stop_flag["stop"] = True
        return res

    if concurrency <= 1:
        for i, b in enumerate(books, 1):
            if stop_flag["stop"]:
                break
            r = _worker(i, b)
            if r:
                results.append(r)
    else:
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futs = [pool.submit(_worker, i, b) for i, b in enumerate(books, 1)]
            for fut in as_completed(futs):
                r = fut.result()
                if r:
                    results.append(r)

    results.sort(key=lambda x: x["idx"])
    wall_s = max(0.01, time.perf_counter() - t_wall0)
    u1, _ = get_openrouter_usage(or_key)
    batch_cost = max(0.0, u1 - u0) if (u1 > 0 and u0 > 0) else 0.0
    session_cost = max(0.0, u1 - baseline_usage) if (u1 > 0 and baseline_usage > 0) else 0.0

    if out_csv and results:
        fields = ["idx"] + [k for k in results[0].keys() if k != "idx"]
        with open(out_csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(results)

    n = max(1, len(results))
    lats = sorted(r["latency_ms"] for r in results)
    p50 = lats[len(lats) // 2] if lats else 0
    p95 = lats[min(len(lats) - 1, int(len(lats) * 0.95))] if lats else 0
    avg_ms = sum(lats) // n
    summary = {
        "model": model_id or cfg.get("gemini_model", ""),
        "provider": provider,
        "concurrency": concurrency,
        "n": len(results),
        "title_ok": sum(1 for r in results if r["ok_title"]),
        "author_ok": sum(1 for r in results if r["ok_author"]),
        "pub_ok": sum(1 for r in results if r["ok_publisher"]),
        "year_ok": sum(1 for r in results if r["publish_year"]),
        "cat_ok": sum(1 for r in results if r["ok_catalog"]),
        "full_pass": sum(1 for r in results if r["full_pass"]),
        "avg_ms": avg_ms,
        "p50_ms": p50,
        "p95_ms": p95,
        "wall_s": round(wall_s, 2),
        "throughput_bpm": round(len(results) / (wall_s / 60.0), 1),
        "batch_usd": round(batch_cost, 5),
        "session_usd": round(session_cost, 5),
        "total_usage_usd": round(u1, 5),
        "budget_stopped": stop_flag["stop"],
    }
    try:
        import shutil
        shutil.rmtree(tmp_cache_dir, ignore_errors=True)
    except OSError:
        _LOG.debug("Bỏ qua lỗi (%s:562)", __name__, exc_info=True)
    return summary


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=("ablation", "scale"), required=True)
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--provider", choices=("openrouter", "gemini"), default="openrouter")
    ap.add_argument("--model", default="google/gemini-2.5-flash-lite")
    ap.add_argument(
        "--models",
        default="google/gemini-2.5-flash-lite,google/gemini-3.1-flash-lite,qwen/qwen3-vl-30b-a3b-instruct",
    )
    ap.add_argument("--budget-session-usd", type=float, default=1.35)
    ap.add_argument("--seed", type=int, default=20261208)
    ap.add_argument("--out-prefix", default="benchmark_scaling")
    args = ap.parse_args()

    cfg = gv.load_app_config()
    gb_key = str(cfg.get("google_books_api_key") or "").strip()
    or_key = str(cfg.get("openrouter_api_key") or "").strip()

    baseline_u, total_cred = get_openrouter_usage(or_key)
    print(f"OpenRouter usage truoc khi chay: ${baseline_u:.4f} / ${total_cred:.2f} (Tran chi tieu phien: ${args.budget_session_usd:.2f})")

    books = gather_scaling_dataset(args.n, gb_key=gb_key, seed=args.seed)
    print(f"Da chuan bi {len(books)} cuon sach (seed={args.seed})")

    if args.stage == "ablation":
        models = [m.strip() for m in args.models.split(",") if m.strip()]
        rows_sum = []
        for idx, mod in enumerate(models, 1):
            cur_u, _ = get_openrouter_usage(or_key)
            if cur_u > 0 and (cur_u - baseline_u) >= args.budget_session_usd:
                print("DUNG AN TOAN: Da cham tran ngan sach OpenRouter!")
                break
            out_csv = os.path.join(BASE_DIR, f"{args.out_prefix}_ablation_{idx}.csv")
            s = evaluate_batch(
                books=books,
                model_id=mod,
                provider=args.provider,
                concurrency=args.concurrency,
                base_cfg=cfg,
                gb_key=gb_key,
                or_key=or_key,
                baseline_usage=baseline_u,
                budget_limit_session=args.budget_session_usd,
                out_csv=out_csv,
            )
            rows_sum.append(s)
            print(
                f"[Ablation] {mod:34s} | Full: {s['full_pass']}/{s['n']} ({s['full_pass']*100/max(1,s['n']):.1f}%) | "
                f"T:{s['title_ok']} A:{s['author_ok']} P:{s['pub_ok']} Y:{s['year_ok']} C:{s['cat_ok']} | "
                f"Avg={s['avg_ms']}ms P50={s['p50_ms']}ms P95={s['p95_ms']}ms | "
                f"Throughput={s['throughput_bpm']} books/min | Batch=${s['batch_usd']:.5f} (Session=${s['session_usd']:.5f})"
            )
        sum_csv = os.path.join(BASE_DIR, f"{args.out_prefix}_ablation_summary.csv")
        if rows_sum:
            with open(sum_csv, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(rows_sum[0].keys()))
                w.writeheader()
                w.writerows(rows_sum)
            print("Da luu bang ablation:", sum_csv)
    else:
        out_csv = os.path.join(BASE_DIR, f"{args.out_prefix}_{len(books)}.csv")
        s = evaluate_batch(
            books=books,
            model_id=args.model,
            provider=args.provider,
            concurrency=args.concurrency,
            base_cfg=cfg,
            gb_key=gb_key,
            or_key=or_key,
            baseline_usage=baseline_u,
            budget_limit_session=args.budget_session_usd,
            out_csv=out_csv,
        )
        print(
            f"[Scale n={s['n']}, c={s['concurrency']}] Model={s['model']} | "
            f"Full={s['full_pass']}/{s['n']} ({s['full_pass']*100/max(1,s['n']):.1f}%) | "
            f"T:{s['title_ok']} A:{s['author_ok']} P:{s['pub_ok']} Y:{s['year_ok']} C:{s['cat_ok']} | "
            f"Avg={s['avg_ms']}ms P50={s['p50_ms']}ms P95={s['p95_ms']}ms | "
            f"Wall={s['wall_s']}s ({s['throughput_bpm']} books/min) | "
            f"Batch=${s['batch_usd']:.5f} | TotalOR=${s['total_usage_usd']:.5f}"
        )
        print("Da luu chi tiet:", out_csv)


if __name__ == "__main__":
    main()
