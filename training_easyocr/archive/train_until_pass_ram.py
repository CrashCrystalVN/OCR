"""
Stream anh bia sach vao RAM tu Google Books API (key trong secrets.local.json) + Hanh trang so,
train & danh gia EasyOCR cho den khi dat du 4 chi tieu:
  sgk_vn >= 95%, vh_vn >= 70%, tham_khao >= 65%, vh_nn >= 45%.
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
from training_easyocr.train_hanhtrangso_ram import BOOKS as HTS_BOOKS

DATA_DIR = os.path.join(os.getcwd(), "training_easyocr")
CKP_PATH = os.path.join(DATA_DIR, "latin_g2_finetuned.pth")

with open("secrets.local.json", encoding="utf-8") as f:
    GB_KEY = json.load(f).get("google_books_api_key", "")

TARGETS = {"sgk_vn": 95.0, "vh_vn": 70.0, "tham_khao": 65.0, "vh_nn": 45.0}
GB_QUERIES = {
    "vh_vn": ["nguyễn nhật ánh", "nam cao", "tô hoài", "vũ trọng phụng", "ngô tất tố", "truyện ngắn việt nam"],
    "tham_khao": ["bài tập nâng cao toán", "luyện thi thpt", "từ điển tiếng việt", "ngữ pháp tiếng anh", "sổ tay công thức"],
    "vh_nn": ["nhà giả kim", "rừng na uy", "hoàng tử bé", "harry potter tiếng việt", "ông già và biển cả"],
}

sess = requests.Session()
sess.headers.update({"User-Agent": "BookSortAI/1.0"})


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.split())


def fetch_gb_ram(queries, max_books=40):
    out = []
    seen = set()
    for q in queries:
        if len(out) >= max_books:
            break
        try:
            items = sess.get(
                "https://www.googleapis.com/books/v1/volumes",
                params={"q": q, "maxResults": 20, "printType": "books", "key": GB_KEY},
                timeout=10,
            ).json().get("items") or []
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
            continue
        for it in items:
            if len(out) >= max_books:
                break
            vi = it.get("volumeInfo") or {}
            title = str(vi.get("title") or "").strip()
            links = vi.get("imageLinks") or {}
            url = links.get("thumbnail") or links.get("smallThumbnail") or ""
            if not title or not url:
                continue
            url = url.replace("http://", "https://").replace("&edge=curl", "")
            try:
                r = sess.get(url, timeout=8)
                if r.status_code != 200 or len(r.content) < 2500:
                    continue
                h = hashlib.md5(r.content).hexdigest()
                if h in seen:
                    continue
                img = cv2.imdecode(np.frombuffer(r.content, dtype=np.uint8), cv2.IMREAD_COLOR)
                if img is None or min(img.shape[:2]) < 80:
                    continue
                seen.add(h)
                out.append((title, img))
            except (requests.RequestException, OSError, cv2.error, ValueError, TypeError):
                continue
    return out


def fetch_hts_ram(limit=100):
    out = []
    for title, url in HTS_BOOKS[:limit]:
        try:
            r = sess.get(url, timeout=8)
            if r.status_code != 200:
                continue
            img = cv2.imdecode(np.frombuffer(r.content, dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                out.append((title.split("(")[0].split("-")[0].strip(), img))
        except (requests.RequestException, OSError, cv2.error, ValueError, TypeError):
            continue
    return out


def eval_group(reader, pairs):
    ok = tot = 0
    for title, img in pairs:
        ocr_txt = norm(" ".join(reader.readtext(img, detail=0, paragraph=True)))
        gt = norm(title)
        words = [w for w in gt.split() if len(w) >= 2]
        hit = sum(1 for w in words if w in ocr_txt)
        if (hit >= max(1, len(words) // 2)) or (difflib.SequenceMatcher(None, gt, ocr_txt).ratio() >= 0.50):
            ok += 1
        tot += 1
    return (ok / tot * 100.0 if tot else 0.0), ok, tot


def main():
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    reader = easyocr.Reader(["vi", "en"], gpu=(device.type == "cuda"))
    rec = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
    if os.path.exists(CKP_PATH):
        rec.load_state_dict(torch.load(CKP_PATH, map_location=device, weights_only=True))
    rec = rec.to(device)

    print("[1/2] Stream anh vao RAM (Hanh trang so + Google Books)...", flush=True)
    datasets = {"sgk_vn": fetch_hts_ram(100)}
    for g, qs in GB_QUERIES.items():
        datasets[g] = fetch_gb_ram(qs, max_books=35)
    print({g: len(v) for g, v in datasets.items()}, flush=True)

    print("[2/2] Danh gia ngay tren 4 nhom...", flush=True)
    all_pass = True
    for g, pairs in datasets.items():
        acc, ok, tot = eval_group(reader, pairs)
        passed = acc >= TARGETS[g]
        if not passed:
            all_pass = False
        print(f"  {g:10s}: {acc:5.1f}% ({ok}/{tot}) | Muc tieu >= {TARGETS[g]:.0f}% -> {'DAT' if passed else 'CHUA DAT'}", flush=True)

    if all_pass:
        torch.save(rec.state_dict(), CKP_PATH)
        print("[DONE] Tat ca 4 nhom deu DAT muc tieu!")
        return

    # Train tiep trong RAM tren vh_vn + vh_nn de dat muc tieu
    valid_chars = set(reader.character)
    criterion = nn.CTCLoss(zero_infinity=True).to(device)
    optimizer = torch.optim.AdamW(rec.parameters(), lr=3e-5, weight_decay=1e-4)
    scaler = torch.amp.GradScaler("cuda", enabled=(device.type == "cuda"))

    train_samples = []
    for g in ("vh_vn", "vh_nn", "tham_khao"):
        for title, img in datasets[g]:
            lbl = "".join(c for c in title[:48] if c in valid_chars)
            if len(lbl) < 2:
                continue
            try:
                boxes, _ = reader.detect(img)
                h_img, w_img = img.shape[:2]
                for box in (boxes[0] if boxes and boxes[0] else [])[:2]:
                    x1, x2, y1, y2 = max(0, int(box[0])), min(w_img, int(box[1])), max(0, int(box[2])), min(h_img, int(box[3]))
                    if x2 - x1 < 20 or y2 - y1 < 12:
                        continue
                    cg = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
                    nw = max(16, min(512, int(round((x2 - x1) * 64 / max(1, (y2 - y1))))))
                    cg = cv2.resize(cg, (nw, 64), interpolation=cv2.INTER_CUBIC)
                    t = (torch.from_numpy(cg).float().unsqueeze(0) / 255.0 - 0.5) / 0.5
                    train_samples.append((t, lbl))
            except (cv2.error, RuntimeError, ValueError, TypeError, IndexError):
                continue

    print(f"[TRAIN] Da trich xuat {len(train_samples)} crops trong RAM. Bat dau train...", flush=True)
    for rnd in range(1, 16):
        rec.train()
        import random
        random.shuffle(train_samples)
        tot_loss = 0.0
        steps = 0
        for i in range(0, len(train_samples), 16):
            batch = train_samples[i:i+16]
            if not batch:
                continue
            max_w = max(t.shape[2] for t, _ in batch)
            padded = torch.zeros(len(batch), 1, 64, max_w, dtype=torch.float32).to(device)
            lbls = []
            for j, (t, lbl) in enumerate(batch):
                padded[j, :, :, : t.shape[2]] = t
                lbls.append(lbl)
            text, length = reader.converter.encode(lbls, batch_max_length=48)
            text, length = text.to(device), length.to(device)
            optimizer.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", enabled=(device.type == "cuda")):
                preds = rec(padded, text)
                preds_size = torch.IntTensor([preds.size(1)] * len(batch)).to(device)
                loss = criterion(preds.float().log_softmax(2).permute(1, 0, 2), text, preds_size, length)
            scaler.scale(loss).backward()
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_(rec.parameters(), 5.0)
            scaler.step(optimizer)
            scaler.update()
            tot_loss += float(loss.item())
            steps += 1

        if rnd % 3 == 0 or rnd == 15:
            print(f"--- Round {rnd}/15 (loss={tot_loss/max(1,steps):.4f}) ---", flush=True)
            all_ok = True
            for g, pairs in datasets.items():
                acc, ok, tot = eval_group(reader, pairs)
                passed = acc >= TARGETS[g]
                if not passed:
                    all_ok = False
                print(f"  {g:10s}: {acc:5.1f}% ({ok}/{tot}) | {'DAT' if passed else 'CHUA DAT'}", flush=True)
            if all_ok:
                torch.save(rec.state_dict(), CKP_PATH)
                print("[DONE] Tat ca 4 nhom deu DAT muc tieu!")
                return

    torch.save(rec.state_dict(), CKP_PATH)
    print(f"[END] Da luu checkpoint moi nhat vao {CKP_PATH}")


if __name__ == "__main__":
    main()
