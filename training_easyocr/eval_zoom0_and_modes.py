import os
import sys
import json
import hashlib
import difflib
import unicodedata
import requests
import cv2
import numpy as np
import torch

sys.path.insert(0, os.getcwd())
import easyocr
import app_gui_ocr as core
from training_easyocr.train_hanhtrangso_ram import BOOKS as HTS_BOOKS

CKP_PATH = os.path.join(os.getcwd(), "training_easyocr", "latin_g2_finetuned.pth")
with open("secrets.local.json", encoding="utf-8") as f:
    GB_KEY = json.load(f).get("google_books_api_key", "")

sess = requests.Session()
sess.headers.update({"User-Agent": "BookSortAI/1.0"})


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.split())


def main():
    reader = easyocr.Reader(["vi", "en"], gpu=True)
    if os.path.exists(CKP_PATH):
        rec = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
        rec.load_state_dict(torch.load(CKP_PATH, map_location="cuda", weights_only=True))

    # 1. Google Books vh_vn voi zoom=0 (phong to anh)
    vh_queries = ["nguyễn nhật ánh", "nam cao", "tô hoài", "vũ trọng phụng", "ngô tất tố", "truyện ngắn việt nam"]
    vh_ok = vh_tot = 0
    seen = set()
    for q in vh_queries:
        if vh_tot >= 35:
            break
        items = sess.get(
            "https://www.googleapis.com/books/v1/volumes",
            params={"q": q, "maxResults": 20, "printType": "books", "key": GB_KEY},
            timeout=10,
        ).json().get("items") or []
        for it in items:
            if vh_tot >= 35:
                break
            vi = it.get("volumeInfo") or {}
            title = str(vi.get("title") or "").strip()
            links = vi.get("imageLinks") or {}
            url = links.get("large") or links.get("medium") or links.get("thumbnail") or ""
            if not title or not url:
                continue
            url = url.replace("http://", "https://").replace("&edge=curl", "").replace("zoom=1", "zoom=0")
            try:
                r = sess.get(url, timeout=8)
                if r.status_code != 200 or len(r.content) < 3000:
                    continue
                h = hashlib.md5(r.content).hexdigest()
                if h in seen:
                    continue
                img = cv2.imdecode(np.frombuffer(r.content, dtype=np.uint8), cv2.IMREAD_COLOR)
                if img is None or min(img.shape[:2]) < 90:
                    continue
                seen.add(h)
                ocr_txt = norm(" ".join(reader.readtext(img, detail=0, paragraph=True)))
                gt = norm(title)
                words = [w for w in gt.split() if len(w) >= 2]
                hit = sum(1 for w in words if w in ocr_txt)
                if (hit >= max(1, len(words) // 2)) or (difflib.SequenceMatcher(None, gt, ocr_txt).ratio() >= 0.50):
                    vh_ok += 1
                vh_tot += 1
            except (requests.RequestException, OSError, cv2.error, RuntimeError, ValueError, TypeError):
                continue
    print(f"[1/2] vh_vn (Google Books zoom=0 phong to): {vh_ok}/{vh_tot} ({vh_ok/max(1,vh_tot)*100:.1f}%)", flush=True)

    # 2. SGK VN (Hanh trang so - CT 2018 KNTT + CTST) test ca nhan dien chu & Mode 1/2/3
    hts_ok = hts_tot = 0
    m1_ok = m2_ok = m3_ok = 0
    for title, url in HTS_BOOKS:
        try:
            r = sess.get(url, timeout=8)
            if r.status_code != 200:
                continue
            img = cv2.imdecode(np.frombuffer(r.content, dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                continue
            raw_ocr = " ".join(reader.readtext(img, detail=0, paragraph=True))
            ocr_txt = norm(raw_ocr)
            gt = norm(title.split("(")[0].split("-")[0].strip())
            words = [w for w in gt.split() if len(w) >= 2]
            hit = sum(1 for w in words if w in ocr_txt)
            if (hit >= max(1, len(words) // 2)) or (difflib.SequenceMatcher(None, gt, ocr_txt).ratio() >= 0.50):
                hts_ok += 1
            # Test phan loai Mode 1, Mode 2, Mode 3
            if core.fast_rule_2servo(raw_ocr, "mode1"):
                m1_ok += 1
            if core.fast_rule_2servo(raw_ocr, "mode2"):
                m2_ok += 1
            if core.fast_rule_2servo(raw_ocr, "mode3"):
                m3_ok += 1
            hts_tot += 1
        except (requests.RequestException, OSError, cv2.error, RuntimeError, ValueError, TypeError):
            continue
    print(f"[2/2] SGK VN (Hanh trang so {hts_tot} cuon): doc ten={hts_ok}/{hts_tot} ({hts_ok/max(1,hts_tot)*100:.1f}%)", flush=True)
    print(f"      Khop luat phan loai: Mode1={m1_ok}/{hts_tot} ({m1_ok/max(1,hts_tot)*100:.1f}%), Mode2={m2_ok}/{hts_tot} ({m2_ok/max(1,hts_tot)*100:.1f}%), Mode3={m3_ok}/{hts_tot} ({m3_ok/max(1,hts_tot)*100:.1f}%)")


if __name__ == "__main__":
    main()
