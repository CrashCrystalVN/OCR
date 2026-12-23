import os
import sys
import glob
import random
import cv2
import numpy as np

sys.path.insert(0, os.getcwd())
import easyocr

OUT_DIR = os.path.join(os.getcwd(), "training_easyocr")
CROPS_DIR = os.path.join(OUT_DIR, "crops")
os.makedirs(CROPS_DIR, exist_ok=True)

existing = []
for fn in ("gt_train.txt", "gt_val.txt"):
    p = os.path.join(OUT_DIR, fn)
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t", 1)
                if len(parts) == 2 and os.path.exists(os.path.join(CROPS_DIR, parts[0])):
                    existing.append((parts[0], parts[1]))

print(f"[1/2] Da co san {len(existing)} mau. Can mo rong len >= 2200 mau...")
crop_idx = len(existing) + 100
samples = list(existing)

if len(samples) < 2200:
    reader = easyocr.Reader(["vi", "en"], gpu=True)
    from datasets import load_dataset
    ds = load_dataset("rabiul43/Book_Covers", split="train", streaming=True)
    seen_hf = 0
    for row in ds:
        seen_hf += 1
        if seen_hf <= 300:
            continue  # bo qua 300 cuon da lay o dot 1
        pil_img = row.get("image")
        if pil_img is None:
            continue
        rgb = np.array(pil_img.convert("RGB"))
        img_bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        h_img, w_img = img_bgr.shape[:2]
        if max(h_img, w_img) > 1280:
            scale = 1280.0 / max(h_img, w_img)
            img_bgr = cv2.resize(img_bgr, (int(w_img * scale), int(h_img * scale)))
            h_img, w_img = img_bgr.shape[:2]
        try:
            results = reader.readtext(img_bgr, detail=1, paragraph=False)
        except (cv2.error, RuntimeError, ValueError, TypeError, OSError):
            continue
        for box, raw_txt, conf in results:
            if conf < 0.50:
                continue
            txt = str(raw_txt or "").strip()
            if len(txt) < 2 or len(txt) > 48:
                continue
            pts = np.array(box, dtype=np.float32)
            x1 = max(0, int(np.min(pts[:, 0])) - 2)
            y1 = max(0, int(np.min(pts[:, 1])) - 2)
            x2 = min(w_img, int(np.max(pts[:, 0])) + 2)
            y2 = min(h_img, int(np.max(pts[:, 1])) + 2)
            cw, ch = x2 - x1, y2 - y1
            if cw < 24 or ch < 14 or cw > 900 or ch > 300:
                continue
            crop = img_bgr[y1:y2, x1:x2]
            fname = f"crop_{crop_idx:06d}.jpg"
            cv2.imwrite(os.path.join(CROPS_DIR, fname), crop, [cv2.IMWRITE_JPEG_QUALITY, 95])
            samples.append((fname, txt))
            crop_idx += 1
            if len(samples) >= 2200:
                break
        if seen_hf % 100 == 0:
            print(f"  HF={seen_hf} -> {len(samples)} mau")
        if len(samples) >= 2200:
            break

random.seed(42)
random.shuffle(samples)
split_idx = max(1, int(len(samples) * 0.9))
train_samples = samples[:split_idx]
val_samples = samples[split_idx:]

with open(os.path.join(OUT_DIR, "gt_train.txt"), "w", encoding="utf-8") as f:
    for fn, t in train_samples:
        f.write(f"{fn}\t{t}\n")

with open(os.path.join(OUT_DIR, "gt_val.txt"), "w", encoding="utf-8") as f:
    for fn, t in val_samples:
        f.write(f"{fn}\t{t}\n")

print(f"[2/2] HOAN TAT MO RONG: train={len(train_samples)}, val={len(val_samples)}, tong={len(samples)}")
