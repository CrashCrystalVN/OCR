# -*- coding: utf-8 -*-
"""
benchmark_slims_20_random.py - Kiểm thử thực chiến pipeline SLiMS + Định vị Kệ-Tầng-Ô
trên 20 cuốn sách NGẪU NHIÊN từ 3 nguồn:
  - 8 cuốn tải trực tiếp từ Tiki API
  - 7 cuốn ngẫu nhiên từ Hành trang số (seed_covers/manifest.json)
  - 5 cuốn tải trực tiếp từ OpenLibrary API (bìa quốc tế / tiếng Anh)
"""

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

from booksort.vision import gemini_vision as gv
from booksort.core.shelf_locator import resolve_shelf_location
import logging

_LOG = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT_CSV = os.path.join(BASE_DIR, "benchmark_slims_20_random_results.csv")
TMP_DIR = os.path.join(BASE_DIR, "scratch_slims_20")
os.makedirs(TMP_DIR, exist_ok=True)


def norm_title(s: str) -> str:
    if not s:
        return ""
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", str(s))
    s = unicodedata.normalize("NFD", s.lower().replace("đ", "d"))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


_STOP = {"sach", "tap", "bo", "tai", "ban", "moi", "nxb", "the", "and", "of", "in", "a", "to", "for", "with"}


def title_matches(expected: str, predicted: str) -> tuple[bool, float]:
    ne = norm_title(expected)
    np_ = norm_title(predicted)
    if not ne or not np_:
        return False, 0.0
    if len(ne) >= 5 and (ne in np_ or np_ in ne):
        return True, 1.0
    seq = SequenceMatcher(None, ne, np_).ratio()
    toks_e = [t for t in ne.split() if t not in _STOP and len(t) >= 2]
    toks_p = set(np_.split())
    if not toks_e:
        toks_e = ne.split()
    overlap = sum(1 for t in toks_e if t in toks_p) / max(1, len(toks_e))
    score = max(seq, overlap)
    return (overlap >= 0.55 or seq >= 0.62), round(score, 3)


def _download_img(url: str, name: str):
    r = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
    if r.status_code != 200 or len(r.content) < 2000:
        return None
    arr = np.frombuffer(r.content, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None or min(img.shape[:2]) < 80:
        return None
    p = os.path.join(TMP_DIR, name)
    cv2.imwrite(p, img)
    return img


def gather_20_random_books(seed: int = 20261208) -> list[dict]:
    rng = random.Random(seed)
    items = []

    # 1. Tiki (8 cuốn ngẫu nhiên từ các nhóm sách khác nhau)
    tiki_pool = []
    for q in ("nha gia kim", "dac nhan tam", "de men phieu luu ky", "tuoi tho du doi", "sach giao khoa lop 10", "english grammar in use"):
        try:
            r = requests.get(
                "https://tiki.vn/api/v2/products",
                params={"limit": 10, "q": q},
                timeout=8,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            if r.status_code == 200:
                for p in (r.json().get("data") or []):
                    nm = str(p.get("name") or "").strip()
                    thumb = str(p.get("thumbnail_url") or "").strip()
                    if nm and thumb.startswith("http") and "cache" in thumb:
                        # lấy ảnh kích thước lớn hơn một chút nếu có thể
                        tiki_pool.append({"source": "Tiki", "expected_title": nm, "url": thumb})
        except (requests.RequestException, ValueError, TypeError, KeyError):
            _LOG.debug("Bỏ qua lỗi (%s:98)", __name__, exc_info=True)
    rng.shuffle(tiki_pool)
    seen_titles = set()
    for it in tiki_pool:
        nt = norm_title(it["expected_title"])[:25]
        if nt in seen_titles:
            continue
        img = _download_img(it["url"], f"tiki_{len(items)}.jpg")
        if img is not None:
            it["img"] = img
            items.append(it)
            seen_titles.add(nt)
        if len(items) >= 8:
            break

    # 2. Hành trang số (7 cuốn ngẫu nhiên từ seed_covers/manifest.json)
    manifest_p = os.path.join(BASE_DIR, "seed_covers", "manifest.json")
    hts_pool = []
    if os.path.isfile(manifest_p):
        with open(manifest_p, "r", encoding="utf-8") as mf:
            raw = json.load(mf)
        for entry in (raw if isinstance(raw, list) else (raw.get("items") or [] if isinstance(raw, dict) else [])):
            if not isinstance(entry, dict):
                continue
            rel = entry.get("file") or entry.get("path") or ""
            tit = entry.get("title") or ""
            if os.path.isabs(rel):
                fp = rel
            elif os.path.isfile(os.path.join(BASE_DIR, rel)):
                fp = os.path.join(BASE_DIR, rel)
            else:
                fp = os.path.join(BASE_DIR, "seed_covers", rel)
            if tit and os.path.isfile(fp):
                hts_pool.append({"source": "HanhTrangSo", "expected_title": tit, "path": fp})
    rng.shuffle(hts_pool)
    for it in hts_pool[:7]:
        img = cv2.imread(it["path"])
        if img is not None:
            it["img"] = img
            items.append(it)

    # 3. OpenLibrary (5 cuốn ngẫu nhiên bìa sách quốc tế)
    ol_pool = []
    for q in ("python programming", "clean code", "harry potter", "physics", "world history"):
        try:
            r = requests.get(
                "https://openlibrary.org/search.json",
                params={"q": q, "limit": 8},
                timeout=10,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            if r.status_code == 200:
                for doc in (r.json().get("docs") or []):
                    cid = doc.get("cover_i")
                    tit = str(doc.get("title") or "").strip()
                    if cid and tit:
                        ol_pool.append({
                            "source": "OpenLibrary",
                            "expected_title": tit,
                            "url": f"https://covers.openlibrary.org/b/id/{cid}-L.jpg",
                        })
        except (requests.RequestException, ValueError, TypeError, KeyError):
            _LOG.debug("Bỏ qua lỗi (%s:159)", __name__, exc_info=True)
    rng.shuffle(ol_pool)
    ol_added = 0
    for it in ol_pool:
        if ol_added >= 5:
            break
        img = _download_img(it["url"], f"ol_{ol_added}.jpg")
        if img is not None:
            it["img"] = img
            items.append(it)
            ol_added += 1

    return items[:20]


def main():
    cfg = gv.load_app_config()
    books = gather_20_random_books()
    print(f"Thu thập được {len(books)} cuốn sách ngẫu nhiên từ Tiki / Hành trang số / OpenLibrary.")

    rows = []
    passed = 0
    latencies = []

    for idx, bk in enumerate(books, 1):
        t0 = time.perf_counter()
        res = gv.extract_slims_metadata(bk["img"], cfg=cfg, timeout=25.0)
        ms = int((time.perf_counter() - t0) * 1000)
        latencies.append(ms)

        fields = res.get("fields") or {}
        pred_title = str(fields.get("nhan_de") or fields.get("title") or "").strip()
        shelf = resolve_shelf_location(
            title=pred_title or bk["expected_title"],
            subject=str(fields.get("mon_hoc") or fields.get("subject") or ""),
            grade=str(fields.get("lop") or fields.get("grade") or ""),
            bbk_code=str(fields.get("ma_pl_ddc") or fields.get("bbk_code") or fields.get("ddc") or ""),
            category=str(fields.get("the_loai") or fields.get("category") or ""),
        )["label"]

        ok_match, sim = title_matches(bk["expected_title"], pred_title)
        is_pass = bool(res.get("ok")) and ok_match and bool(shelf)
        if is_pass:
            passed += 1
        status = "PASS" if is_pass else "FAIL"
        print(f"[{idx:02d}/20] {status} | {bk['source']:11s} | sim={sim:.2f} | {ms:5d}ms | EXP={bk['expected_title'][:32]!r} -> PRED={pred_title[:32]!r} | {shelf} | via={res.get('via')}")
        rows.append({
            "idx": idx,
            "source": bk["source"],
            "expected_title": bk["expected_title"],
            "predicted_title": pred_title,
            "author": fields.get("tac_gia_chinh") or fields.get("author", ""),
            "publisher": fields.get("nha_xb") or fields.get("publisher", ""),
            "shelf_location": shelf,
            "similarity": sim,
            "latency_ms": ms,
            "via": res.get("via", ""),
            "error": res.get("error", ""),
            "status": status,
        })

    with open(OUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    acc = (passed * 100.0 / len(books)) if books else 0.0
    avg_ms = int(sum(latencies) / len(latencies)) if latencies else 0
    print(f"\n=== KẾT QUẢ BENCHMARK SLiMS 20 SÁCH NGẪU NHIÊN: {passed}/{len(books)} ({acc:.1f}%) | Avg latency={avg_ms}ms ===")
    return 0 if acc > 85.0 else 1


if __name__ == "__main__":
    sys.exit(main())
