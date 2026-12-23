import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import difflib
import glob
import json
import os
import random
import re
import shutil
import sys
import time
import unicodedata

import cv2
import numpy as np
import requests
import torch
import torch.nn as nn
from torch.utils.data import DataLoader, Dataset

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import easyocr
import gemini_vision as gv

DATA_DIR = os.path.join(ROOT, "training_easyocr")
CROPS_DIR = os.path.join(DATA_DIR, "crops")
DISTILL_DIR = os.path.join(DATA_DIR, "gemma4_distill_crops")
DISTILL_GT = os.path.join(DISTILL_DIR, "gt_distill.txt")
CKP_PATH = os.path.join(DATA_DIR, "latin_g2_finetuned.pth")
CKP_BAK = os.path.join(DATA_DIR, "latin_g2_finetuned.bak.pth")
LABELS_4G = os.path.join(DATA_DIR, "4groups", "labels_gemma4.json")
TEACHER_MODEL = "google/gemma-4-26b-a4b-it"


def norm_ascii(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").lower().replace("đ", "d"))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.split())


def char_acc(gt: str, pred: str) -> float:
    if not gt and not pred:
        return 1.0
    if not gt or not pred:
        return 0.0
    return difflib.SequenceMatcher(None, gt, pred).ratio()


def load_gt_list(gt_file: str, base_dir: str, valid_chars: set[str]) -> list[tuple[str, str]]:
    items = []
    if not os.path.isfile(gt_file):
        return items
    with open(gt_file, encoding="utf-8") as f:
        for line in f:
            parts = line.rstrip("\r\n").split("\t", 1)
            if len(parts) != 2:
                continue
            p = os.path.join(base_dir, parts[0])
            lbl = "".join(c for c in parts[1].strip() if c in valid_chars)
            if len(lbl) >= 2 and os.path.isfile(p):
                items.append((p, lbl))
    return items


class CropTrainDataset(Dataset):
    def __init__(self, items: list[tuple[str, str]], augment: bool = False):
        self.items = items
        self.augment = augment

    def __len__(self):
        return len(self.items)

    def __getitem__(self, idx):
        p, lbl = self.items[idx]
        img = cv2.imread(p, cv2.IMREAD_GRAYSCALE)
        if img is None or img.size == 0:
            img = np.full((64, 128), 200, dtype=np.uint8)
        if self.augment:
            if random.random() < 0.65:
                alpha = random.uniform(0.84, 1.16)
                beta = random.uniform(-16.0, 16.0)
                img = np.clip(img.astype(np.float32) * alpha + beta, 0, 255).astype(np.uint8)
            if random.random() < 0.35:
                img = cv2.GaussianBlur(img, (3, 3), 0)
            if random.random() < 0.35:
                h0, w0 = img.shape[:2]
                ang = random.uniform(-3.5, 3.5)
                M = cv2.getRotationMatrix2D((w0 / 2.0, h0 / 2.0), ang, 1.0)
                img = cv2.warpAffine(img, M, (w0, h0), borderMode=cv2.BORDER_REPLICATE)
        h, w = img.shape[:2]
        nw = max(16, min(512, int(round(w * 64.0 / max(1, h)))))
        img = cv2.resize(img, (nw, 64), interpolation=cv2.INTER_CUBIC)
        t = torch.from_numpy(img).float().unsqueeze(0) / 255.0
        return (t - 0.5) / 0.5, lbl


def collate_fn(batch):
    tensors, labels = zip(*batch)
    max_w = max(t.shape[2] for t in tensors)
    padded = torch.zeros(len(tensors), 1, 64, max_w, dtype=torch.float32)
    for i, t in enumerate(tensors):
        w = t.shape[2]
        padded[i, :, :, :w] = t
        if w < max_w:
            padded[i, :, :, w:] = t[:, :, w - 1 : w].expand(1, 64, max_w - w)
    return padded, list(labels)


@torch.no_grad()
def eval_val_crops(reader, model, val_items: list[tuple[str, str]], device) -> tuple[float, float]:
    model.eval()
    ds = CropTrainDataset(val_items, augment=False)
    loader = DataLoader(ds, batch_size=32, shuffle=False, num_workers=0, collate_fn=collate_fn)
    exact = 0
    c_acc_sum = 0.0
    total = 0
    for imgs, labels in loader:
        imgs = imgs.to(device)
        text_dummy = torch.LongTensor(len(labels), 49).fill_(0).to(device)
        preds = model(imgs, text_dummy)
        _, preds_index = preds.max(2)
        chars = reader.converter.character
        decoded = []
        for seq in preds_index.detach().cpu().tolist():
            out_c = []
            prev = 0
            for c_idx in seq:
                if c_idx != 0 and c_idx != prev and c_idx < len(chars):
                    out_c.append(chars[c_idx])
                prev = c_idx
            decoded.append("".join(out_c))
        for gt, pr in zip(labels, decoded):
            pr_c = pr.strip()
            total += 1
            if pr_c == gt:
                exact += 1
            c_acc_sum += char_acc(gt, pr_c)
    return (exact / max(1, total) * 100.0), (c_acc_sum / max(1, total) * 100.0)


@torch.no_grad()
def eval_4groups_covers(reader, items_4g: list[dict]) -> tuple[float, int, int]:
    ok_cnt = 0
    tot = 0
    for it in items_4g:
        img = cv2.imread(it["path"])
        if img is None:
            continue
        res = reader.readtext(img, detail=0, paragraph=True)
        ocr_txt = norm_ascii(" ".join(res))
        gt_title = norm_ascii(it["title"])
        words = [w for w in gt_title.split() if len(w) >= 2]
        hit_words = sum(1 for w in words if w in ocr_txt)
        sim = difflib.SequenceMatcher(None, gt_title, ocr_txt).ratio()
        matched = (hit_words >= max(1, len(words) // 2)) or (sim >= 0.50)
        tot += 1
        if matched:
            ok_cnt += 1
    return (ok_cnt / max(1, tot) * 100.0), ok_cnt, tot


def ask_gemma4_ocr_lines(img_bgr, api_key: str) -> list[str]:
    h, w = img_bgr.shape[:2]
    if max(h, w) > 896:
        sc = 896.0 / max(h, w)
        img_bgr = cv2.resize(img_bgr, (int(w * sc), int(h * sc)), interpolation=cv2.INTER_AREA)
    ok_enc, buf = cv2.imencode(".jpg", img_bgr, [cv2.IMWRITE_JPEG_QUALITY, 86])
    if not ok_enc:
        return []
    b64 = base64.b64encode(buf.tobytes()).decode("ascii")
    payload = {
        "model": TEACHER_MODEL,
        "temperature": 0.0,
        "max_tokens": 500,
        "reasoning": {"effort": "none"},
        "response_format": {"type": "json_object"},
        "provider": {"sort": "latency", "require_parameters": True, "allow_fallbacks": True, "quantizations": ["bf16", "fp8"]},
        "messages": [
            {
                "role": "system",
                "content": (
                    "Chuyên gia OCR bìa sách tiếng Việt & tiếng Anh. Đọc chính xác NGUYÊN VĂN từng dòng chữ "
                    "in rõ trên bìa sách (tên sách, số lớp, tập, tác giả, nhà xuất bản, bộ sách) giữ đúng dấu tiếng Việt. "
                    'Chỉ trả về JSON: {"lines": ["dòng 1", "dòng 2", ...]}'
                ),
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Liệt kê các dòng chữ rõ trên bìa sách này."},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            },
        ],
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    try:
        r = requests.post(gv.OPENROUTER_API_URL, headers=headers, json=payload, timeout=18.0)
        if r.status_code >= 400:
            return []
        txt, _ = gv._extract_openrouter_text(r.json())
        d = gv._parse_json_dict_safe(txt) or {}
        lines = [str(x).strip() for x in (d.get("lines") or []) if 2 <= len(str(x).strip()) <= 64]
        return lines
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
        return []


def distill_with_gemma4(reader, api_key: str, valid_chars: set[str], target_covers: int = 72) -> list[tuple[str, str]]:
    if os.path.isfile(DISTILL_GT):
        existing = load_gt_list(DISTILL_GT, DISTILL_DIR, valid_chars)
        if len(existing) >= 80:
            print(f"[STAGE 2] Da co san {len(existing)} crop tu Gemma 4 tai {DISTILL_GT}", flush=True)
            return existing

    os.makedirs(DISTILL_DIR, exist_ok=True)
    pool_imgs = []
    for grp, lim in (("vh_vn", 20), ("tham_khao", 10), ("vh_nn", 22), ("sgk_vn", 35)):
        files = sorted(glob.glob(os.path.join(DATA_DIR, "4groups", grp, "*.jpg")))
        random.Random(20261209).shuffle(files)
        pool_imgs.extend(files[:lim])
    pool_imgs = pool_imgs[:target_covers]
    print(f"[STAGE 2] Goi Teacher {TEACHER_MODEL} dan nhan cho {len(pool_imgs)} bia sach that...", flush=True)

    teacher_map = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {}
        for p in pool_imgs:
            im = cv2.imread(p)
            if im is not None:
                futs[pool.submit(ask_gemma4_ocr_lines, im, api_key)] = (p, im)
        done_n = 0
        for fut in as_completed(futs):
            p, im = futs[fut]
            done_n += 1
            lines = fut.result() or []
            if lines:
                teacher_map[p] = (im, lines)
            if done_n % 15 == 0 or done_n == len(futs):
                print(f"  Gemma 4 progress: {done_n}/{len(futs)} ({len(teacher_map)} co nhan)", flush=True)

    distilled_pairs = []
    gt_lines_out = []
    crop_idx = 0
    for p, (im, t_lines) in teacher_map.items():
        h_im, w_im = im.shape[:2]
        dets = reader.readtext(im, detail=1, paragraph=False)
        for box, det_txt, det_conf in dets:
            det_s = str(det_txt or "").strip()
            if len(det_s) < 2:
                continue
            det_n = norm_ascii(det_s)
            best_t = ""
            best_sc = 0.0
            for tl in t_lines:
                tl_clean = "".join(c for c in tl if c in valid_chars).strip()
                if len(tl_clean) < 2:
                    continue
                tl_n = norm_ascii(tl_clean)
                sc = difflib.SequenceMatcher(None, det_n, tl_n).ratio()
                if det_n in tl_n or tl_n in det_n:
                    sc = max(sc, 0.72)
                if sc > best_sc:
                    best_sc = sc
                    best_t = tl_clean
            if best_sc >= 0.48 and best_t:
                pts = np.array(box, dtype=np.int32)
                x0 = max(0, int(pts[:, 0].min()) - 4)
                y0 = max(0, int(pts[:, 1].min()) - 3)
                x1 = min(w_im, int(pts[:, 0].max()) + 4)
                y1 = min(h_im, int(pts[:, 1].max()) + 3)
                if (x1 - x0) < 16 or (y1 - y0) < 10:
                    continue
                crop = im[y0:y1, x0:x1]
                fname = f"g4_{crop_idx:04d}.jpg"
                crop_idx += 1
                out_p = os.path.join(DISTILL_DIR, fname)
                cv2.imwrite(out_p, crop)
                distilled_pairs.append((out_p, best_t))
                gt_lines_out.append(f"{fname}\t{best_t}")

    with open(DISTILL_GT, "w", encoding="utf-8") as f:
        f.write("\n".join(gt_lines_out) + ("\n" if gt_lines_out else ""))
    print(f"[STAGE 2] Trich xuat duoc {len(distilled_pairs)} cap crop-nhan chuan tu Gemma 4.", flush=True)
    return distilled_pairs


def main():
    cfg = gv.load_app_config()
    api_key = str(cfg.get("openrouter_api_key") or "").strip()
    if not api_key:
        raise RuntimeError("Thieu openrouter_api_key trong config/secrets!")

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"[INIT] Device: {device} ({torch.cuda.get_device_name(0) if device.type == 'cuda' else 'CPU'})", flush=True)
    reader = easyocr.Reader(["vi", "en"], gpu=(device.type == "cuda"), quantize=False)
    model = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
    if os.path.isfile(CKP_PATH):
        model.load_state_dict(torch.load(CKP_PATH, map_location=device, weights_only=True))
    model = model.to(device)
    valid_chars = set(reader.character)

    val_items = load_gt_list(os.path.join(DATA_DIR, "gt_val.txt"), CROPS_DIR, valid_chars)
    train_items = load_gt_list(os.path.join(DATA_DIR, "gt_train.txt"), CROPS_DIR, valid_chars)
    items_4g = []
    if os.path.isfile(LABELS_4G):
        with open(LABELS_4G, encoding="utf-8") as f:
            items_4g = [r for r in json.load(f) if r.get("ok") and r.get("title")]

    # Stage 1: Baseline Eval
    base_exact, base_char = eval_val_crops(reader, model, val_items, device)
    base_4g_pct, base_4g_ok, base_4g_tot = eval_4groups_covers(reader, items_4g)
    print(
        f"[STAGE 1 - BASELINE] Val Crops ({len(val_items)}): Exact={base_exact:.2f}% | CharAcc={base_char:.2f}% | "
        f"4Groups Covers ({base_4g_ok}/{base_4g_tot}): {base_4g_pct:.2f}%",
        flush=True,
    )

    # Stage 2: Gemma 4 26B-A4B Distillation
    distill_items = distill_with_gemma4(reader, api_key, valid_chars, target_covers=72)
    combined_train = list(train_items) + list(distill_items) * 3
    print(f"[STAGE 3] Bat dau fine-tune tren {len(combined_train)} mau (base={len(train_items)} + 3x Gemma4={len(distill_items)*3})...", flush=True)

    if os.path.isfile(CKP_PATH):
        shutil.copy2(CKP_PATH, CKP_BAK)

    ds = CropTrainDataset(combined_train, augment=True)
    loader = DataLoader(ds, batch_size=24, shuffle=True, num_workers=0, collate_fn=collate_fn)
    criterion = nn.CTCLoss(zero_infinity=True).to(device)
    epochs = 10
    optimizer = torch.optim.AdamW(model.parameters(), lr=2.5e-5, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=epochs)
    scaler = torch.amp.GradScaler("cuda", enabled=(device.type == "cuda"))

    best_score = (base_char, base_exact)
    best_saved = False
    for ep in range(1, epochs + 1):
        model.train()
        tot_loss = 0.0
        steps = 0
        for imgs, labels in loader:
            imgs = imgs.to(device)
            text, length = reader.converter.encode(labels, batch_max_length=48)
            text, length = text.to(device), length.to(device)
            optimizer.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", enabled=(device.type == "cuda")):
                preds = model(imgs, text)
                preds_size = torch.IntTensor([preds.size(1)] * imgs.size(0)).to(device)
                loss = criterion(preds.float().log_softmax(2).permute(1, 0, 2), text, preds_size, length)
            scaler.scale(loss).backward()
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            scaler.step(optimizer)
            scaler.update()
            tot_loss += float(loss.item())
            steps += 1
        scheduler.step()
        v_ex, v_ch = eval_val_crops(reader, model, val_items, device)
        improved = (v_ch > best_score[0] + 0.02) or (abs(v_ch - best_score[0]) <= 0.02 and v_ex > best_score[1])
        tag = ""
        if improved:
            best_score = (v_ch, v_ex)
            torch.save(model.state_dict(), CKP_PATH)
            best_saved = True
            tag = " [SAVED BEST]"
        print(f"  Epoch {ep:02d}/{epochs} | loss={tot_loss/max(1,steps):.4f} | Val Exact={v_ex:.2f}% | CharAcc={v_ch:.2f}%{tag}", flush=True)

    if best_saved:
        model.load_state_dict(torch.load(CKP_PATH, map_location=device, weights_only=True))
    final_exact, final_char = eval_val_crops(reader, model, val_items, device)
    final_4g_pct, final_4g_ok, final_4g_tot = eval_4groups_covers(reader, items_4g)
    print("\n=== KET QUA FINE-TUNE GEMMA 4 -> EASYOCR ===", flush=True)
    print(f"  Val Crops Exact : {base_exact:.2f}% -> {final_exact:.2f}%", flush=True)
    print(f"  Val Crops Char  : {base_char:.2f}% -> {final_char:.2f}%", flush=True)
    print(f"  4Groups Covers  : {base_4g_ok}/{base_4g_tot} ({base_4g_pct:.2f}%) -> {final_4g_ok}/{final_4g_tot} ({final_4g_pct:.2f}%)", flush=True)


if __name__ == "__main__":
    main()
