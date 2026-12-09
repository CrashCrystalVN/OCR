import os
import sys
import json
import cv2
import unicodedata
import difflib

sys.path.insert(0, os.getcwd())
import easyocr

with open("training_easyocr/4groups/labels_gemma4.json", encoding="utf-8") as f:
    items = [r for r in json.load(f) if r.get("ok") and r.get("title")]

reader = easyocr.Reader(["vi", "en"], gpu=True)

def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.split())

by_group = {}
for it in items:
    g = it["group"]
    by_group.setdefault(g, {"ok": 0, "tot": 0})
    img = cv2.imread(it["path"])
    if img is None:
        continue
    res = reader.readtext(img, detail=0, paragraph=True)
    ocr_txt = norm(" ".join(res))
    gt_title = norm(it["title"])
    # Check if key words of title appear in OCR text or similarity >= 0.5
    words = [w for w in gt_title.split() if len(w) >= 2]
    hit_words = sum(1 for w in words if w in ocr_txt)
    sim = difflib.SequenceMatcher(None, gt_title, ocr_txt).ratio()
    matched = (hit_words >= max(1, len(words) // 2)) or (sim >= 0.50)
    by_group[g]["tot"] += 1
    if matched:
        by_group[g]["ok"] += 1

print("=== KET QUA EASYOCR TREN 4 NHOM (BASELINE) ===")
for g, st in by_group.items():
    acc = (st["ok"] / st["tot"] * 100) if st["tot"] else 0.0
    print(f"  {g:12s}: {acc:5.1f}% ({st['ok']}/{st['tot']})")
