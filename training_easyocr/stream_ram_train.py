"""
Stream anh bia sach truc tiep vao RAM (KHONG luu file .jpg ra o cung),
gan nhan bang google/gemma-4-26b-a4b-it (trong ngan sach $1) & train EasyOCR tren GPU.
"""
import os
import sys
import json
import time
import hashlib
import difflib
import unicodedata
import requests
import cv2
import numpy as np
import torch
import torch.nn as nn

sys.path.insert(0, os.getcwd())
import easyocr
import gemini_vision as gv

DATA_DIR = os.path.join(os.getcwd(), "training_easyocr")
CKP_PATH = os.path.join(DATA_DIR, "latin_g2_finetuned.pth")
LABELS_4G = os.path.join(DATA_DIR, "4groups", "labels_gemma4.json")

with open("secrets.local.json", encoding="utf-8") as f:
    OR_KEY = json.load(f)["openrouter_api_key"]

session = requests.Session()
session.headers.update({"User-Agent": "BookSortAI/1.0"})


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.split())


def stream_openlibrary_ram(queries, limit_imgs=120):
    """Yield (img_bgr, group) truc tiep trong RAM, khong ghi file."""
    seen = set()
    cnt = 0
    for q in queries:
        if cnt >= limit_imgs:
            break
        try:
            docs = session.get(
                "https://openlibrary.org/search.json",
                params={"q": q, "limit": 30, "fields": "cover_i"},
                timeout=10,
            ).json().get("docs") or []
        except (requests.RequestException, ValueError, TypeError, AttributeError):
            continue
        for d in docs:
            if cnt >= limit_imgs:
                break
            cid = d.get("cover_i")
            if not cid:
                continue
            try:
                r = session.get(f"https://covers.openlibrary.org/b/id/{cid}-L.jpg", timeout=8)
                if r.status_code != 200 or len(r.content) < 3000:
                    continue
                h = hashlib.md5(r.content).hexdigest()
                if h in seen:
                    continue
                img = cv2.imdecode(np.frombuffer(r.content, dtype=np.uint8), cv2.IMREAD_COLOR)
                if img is None or min(img.shape[:2]) < 90:
                    continue
                seen.add(h)
                cnt += 1
                yield img
            except (requests.RequestException, OSError, cv2.error, ValueError, TypeError):
                continue


def main():
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    reader = easyocr.Reader(["vi", "en"], gpu=(device.type == "cuda"))
    model = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
    if os.path.exists(CKP_PATH):
        model.load_state_dict(torch.load(CKP_PATH, map_location=device, weights_only=True))
    model = model.to(device)
    valid_chars = set(reader.character)
    criterion = nn.CTCLoss(zero_infinity=True).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=3e-5, weight_decay=1e-4)
    scaler = torch.amp.GradScaler("cuda", enabled=(device.type == "cuda"))

    queries = [
        "sách giáo khoa", "toán", "ngữ văn", "lịch sử", "địa lí",
        "vật lí", "hóa học", "sinh học", "tiếng anh", "tin học",
    ]
    print("[STREAM-RAM] Bat dau stream anh vao RAM + gan nhan Gemma 4 + train...", flush=True)
    batch_tensors = []
    batch_labels = []
    trained_steps = 0
    streamed_imgs = 0

    for img in stream_openlibrary_ram(queries, limit_imgs=80):
        streamed_imgs += 1
        gres = gv.classify_image_with_openrouter(
            img, api_key=OR_KEY, mode_key="mode1",
            model_name="google/gemma-4-26b-a4b-it", timeout=10.0, roi_mode="full",
        )
        gt_title = "".join(c for c in str(gres.get("title") or "").strip() if c in valid_chars)
        if not gres.get("ok") or len(gt_title) < 2:
            continue

        # Cat crop chu trong RAM bang CRAFT
        try:
            boxes, _ = reader.detect(img)
            h_img, w_img = img.shape[:2]
            for box in (boxes[0] if boxes and boxes[0] else [])[:2]:
                x1, x2, y1, y2 = max(0, int(box[0])), min(w_img, int(box[1])), max(0, int(box[2])), min(h_img, int(box[3]))
                if x2 - x1 < 24 or y2 - y1 < 14:
                    continue
                crop_g = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
                nw = max(16, min(512, int(round((x2 - x1) * 64 / max(1, (y2 - y1))))))
                crop_g = cv2.resize(crop_g, (nw, 64), interpolation=cv2.INTER_CUBIC)
                t = (torch.from_numpy(crop_g).float().unsqueeze(0) / 255.0 - 0.5) / 0.5
                batch_tensors.append(t)
                batch_labels.append(gt_title[:48])
                break
        except (cv2.error, RuntimeError, ValueError, TypeError, IndexError):
            continue

        if len(batch_tensors) >= 16:
            model.train()
            max_w = max(t.shape[2] for t in batch_tensors)
            padded = torch.zeros(len(batch_tensors), 1, 64, max_w, dtype=torch.float32).to(device)
            for i, t in enumerate(batch_tensors):
                padded[i, :, :, : t.shape[2]] = t
            text, length = reader.converter.encode(batch_labels, batch_max_length=48)
            text, length = text.to(device), length.to(device)
            optimizer.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", enabled=(device.type == "cuda")):
                preds = model(padded, text)
                preds_size = torch.IntTensor([preds.size(1)] * len(batch_tensors)).to(device)
                loss = criterion(preds.float().log_softmax(2).permute(1, 0, 2), text, preds_size, length)
            scaler.scale(loss).backward()
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            scaler.step(optimizer)
            scaler.update()
            trained_steps += 1
            print(f"  [RAM Batch {trained_steps}] imgs={streamed_imgs} | loss={float(loss.item()):.4f}", flush=True)
            batch_tensors.clear()
            batch_labels.clear()

    torch.save(model.state_dict(), CKP_PATH)
    print(f"[DONE] Streamed {streamed_imgs} anh trong RAM, trained {trained_steps} batches -> {CKP_PATH}")


if __name__ == "__main__":
    main()
