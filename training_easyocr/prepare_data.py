import os
import sys
import glob
import random
import cv2
import numpy as np

sys.path.insert(0, os.getcwd())
import app_gui_ocr as core
import easyocr

OUT_DIR = os.path.join(os.getcwd(), "training_easyocr")
CROPS_DIR = os.path.join(OUT_DIR, "crops")
os.makedirs(CROPS_DIR, exist_ok=True)

print("[1/3] Khoi tao EasyOCR (GPU CUDA)...")
reader = easyocr.Reader(["vi", "en"], gpu=True)

samples = []
crop_idx = 0


def process_image(img_bgr, source_tag: str, max_crops: int = 8):
    global crop_idx
    if img_bgr is None or img_bgr.size == 0:
        return 0
    h_img, w_img = img_bgr.shape[:2]
    if max(h_img, w_img) > 1280:
        scale = 1280.0 / max(h_img, w_img)
        img_bgr = cv2.resize(img_bgr, (int(w_img * scale), int(h_img * scale)))
        h_img, w_img = img_bgr.shape[:2]

    try:
        results = reader.readtext(img_bgr, detail=1, paragraph=False)
    except (cv2.error, RuntimeError, ValueError, TypeError, OSError):
        return 0

    added = 0
    for box, raw_txt, conf in results:
        if added >= max_crops:
            break
        if conf < 0.45:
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
        added += 1
    return added


print("[2/3] Trich xuat dong chu tu anh chup that bang tai (firebase_hosting/scans)...")
scan_imgs = sorted(
    p for p in glob.glob("firebase_hosting/scans/*.jpg")
    if not os.path.basename(p).startswith("compare_")
)
for i, p in enumerate(scan_imgs):
    img = cv2.imread(p)
    process_image(img, "scans", max_crops=8)
    if (i + 1) % 200 == 0:
        print(f"  scans: {i+1}/{len(scan_imgs)} -> {len(samples)} crops")

print("[2b/3] Trich xuat dong chu tu benchmark_dataset...")
bench_imgs = sorted(glob.glob("benchmark_dataset/*.jpg"))
for p in bench_imgs:
    img = cv2.imread(p)
    process_image(img, "bench", max_crops=6)

print(f"  Tong crops tu anh noi bo: {len(samples)}")

print("[3/3] Tai them anh bia sach that tu HuggingFace (rabiul43/Book_Covers)...")
try:
    from datasets import load_dataset
    ds = load_dataset("rabiul43/Book_Covers", split="train", streaming=True)
    hf_cnt = 0
    for row in ds:
        pil_img = row.get("image")
        if pil_img is None:
            continue
        rgb = np.array(pil_img.convert("RGB"))
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        process_image(bgr, "hf", max_crops=5)
        hf_cnt += 1
        if hf_cnt >= 300:
            break
        if hf_cnt % 100 == 0:
            print(f"  HF: {hf_cnt}/300 -> {len(samples)} crops")
except (ImportError, OSError, cv2.error, RuntimeError, ValueError, TypeError, KeyError) as e:
    print(f"  [Canh bao] Bo qua HF neu loi mang: {e}")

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

print(f"HOAN TAT CHUAN BI DU LIEU: train={len(train_samples)}, val={len(val_samples)}, tong={len(samples)}")
