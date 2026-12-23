import os
import sys
import glob
import json
import time
import difflib
import unicodedata
import requests
import cv2
import numpy as np
import torch

sys.path.insert(0, os.getcwd())
import easyocr
from training_easyocr.train_hanhtrangso_ram import BOOKS as HTS_BOOKS

CKP_PATH = os.path.join(os.getcwd(), "training_easyocr", "latin_g2_finetuned.pth")
LABELS_4G = os.path.join(os.getcwd(), "training_easyocr", "4groups", "labels_gemma4.json")


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.split())


def main():
    t0 = time.time()
    reader = easyocr.Reader(["vi", "en"], gpu=True)
    if os.path.exists(CKP_PATH):
        rec = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
        rec.load_state_dict(torch.load(CKP_PATH, map_location="cuda", weights_only=True))

    # 1. Hanh trang so (100 cuon SGK VN)
    sess = requests.Session()
    hts_ok = hts_tot = 0
    for title, url in HTS_BOOKS[:100]:
        try:
            r = sess.get(url, timeout=8)
            img = cv2.imdecode(np.frombuffer(r.content, dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                continue
            ocr_txt = norm(" ".join(reader.readtext(img, detail=0, paragraph=True)))
            gt = norm(title.split("(")[0].split("-")[0].strip())
            words = [w for w in gt.split() if len(w) >= 2]
            hit = sum(1 for w in words if w in ocr_txt)
            if (hit >= max(1, len(words) // 2)) or (difflib.SequenceMatcher(None, gt, ocr_txt).ratio() >= 0.50):
                hts_ok += 1
            hts_tot += 1
        except (requests.RequestException, OSError, cv2.error, RuntimeError, ValueError, TypeError):
            continue
    print(f"[1/4] Hanh trang so (SGK VN): {hts_ok}/{hts_tot} ({hts_ok/max(1,hts_tot)*100:.1f}%)", flush=True)

    # 2. OpenLibrary 4 nhom (88 cuon)
    with open(LABELS_4G, encoding="utf-8") as f:
        items_4g = [r for r in json.load(f) if r.get("ok") and r.get("title")]
    ol_ok = ol_tot = 0
    for it in items_4g:
        img = cv2.imread(it["path"])
        if img is None:
            continue
        ocr_txt = norm(" ".join(reader.readtext(img, detail=0, paragraph=True)))
        gt = norm(it["title"])
        words = [w for w in gt.split() if len(w) >= 2]
        hit = sum(1 for w in words if w in ocr_txt)
        if (hit >= max(1, len(words) // 2)) or (difflib.SequenceMatcher(None, gt, ocr_txt).ratio() >= 0.50):
            ol_ok += 1
        ol_tot += 1
    print(f"[2/4] OpenLibrary (4 nhom): {ol_ok}/{ol_tot} ({ol_ok/max(1,ol_tot)*100:.1f}%)", flush=True)

    # 3. Anh chup that bang tai (100 anh firebase_hosting/scans)
    scan_paths = sorted(
        p for p in glob.glob("firebase_hosting/scans/*.jpg")
        if not os.path.basename(p).startswith("compare_")
    )[-100:]
    sc_ok = sc_tot = 0
    for p in scan_paths:
        img = cv2.imread(p)
        if img is None:
            continue
        ocr_txt = " ".join(reader.readtext(img, detail=0, paragraph=True)).strip()
        sc_tot += 1
        if len(ocr_txt) >= 4:
            sc_ok += 1
    print(f"[3/4] Bang tai that (scans - doc duoc chu >=4 ky tu): {sc_ok}/{sc_tot} ({sc_ok/max(1,sc_tot)*100:.1f}%)", flush=True)

    # 4. HuggingFace rabiul43/Book_Covers (200 cuon stream RAM)
    hf_ok = hf_tot = 0
    try:
        from datasets import load_dataset
        ds = load_dataset("rabiul43/Book_Covers", split="train", streaming=True)
        for row in ds:
            pil_img = row.get("image")
            if pil_img is None:
                continue
            bgr = cv2.cvtColor(np.array(pil_img.convert("RGB")), cv2.COLOR_RGB2BGR)
            ocr_txt = " ".join(reader.readtext(bgr, detail=0, paragraph=True)).strip()
            hf_tot += 1
            if len(ocr_txt) >= 4:
                hf_ok += 1
            if hf_tot >= 200:
                break
    except (ImportError, OSError, cv2.error, RuntimeError, ValueError, TypeError, KeyError) as e:
        print(f"[HF warn] {e}")
    print(f"[4/4] HuggingFace Book_Covers (stream RAM - doc duoc chu): {hf_ok}/{hf_tot} ({hf_ok/max(1,hf_tot)*100:.1f}%)", flush=True)
    print(f"TONG KET ({int(time.time()-t0)}s): {hts_ok+ol_ok+sc_ok+hf_ok}/{hts_tot+ol_tot+sc_tot+hf_tot} anh dat yeu cau.")


if __name__ == "__main__":
    main()
