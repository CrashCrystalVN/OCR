import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import difflib
import glob
import json
import os
import random
import sys
import time

import cv2
import numpy as np
import requests
import torch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import easyocr
from rapidocr_onnxruntime import RapidOCR
import gemini_vision as gv
from training_easyocr.distill_gemma4_easyocr import ask_gemma4_ocr_lines, norm_ascii
from training_easyocr.finetune_target_65_90_92 import char_acc, collate_normalize_pad, CropDataset, load_gt_list

DATA_DIR = os.path.join(ROOT, "training_easyocr")
OUT_DIR = os.path.join(DATA_DIR, "gemma4_distill_v3")
OUT_GT = os.path.join(OUT_DIR, "gt_distill_v3.txt")
CLEAN_TRAIN_GT = os.path.join(OUT_DIR, "gt_train_gemma4_clean.txt")
TEACHER_MODEL = "google/gemma-4-26b-a4b-it"


def get_openrouter_spend(api_key: str) -> float:
    try:
        r = requests.get("https://openrouter.ai/api/v1/auth/key", headers={"Authorization": f"Bearer {api_key}"}, timeout=10)
        if r.status_code == 200:
            data = r.json().get("data", {})
            budgets = data.get("budgets") or []
            if budgets and "spend_usd" in budgets[0]:
                return float(budgets[0]["spend_usd"])
            if "usage" in data:
                return float(data["usage"])
    except (requests.RequestException, ValueError, TypeError, KeyError, IndexError):
        pass
    return -1.0


def ask_gemma4_crop_text(crop_bgr, api_key: str) -> str:
    h, w = crop_bgr.shape[:2]
    if h < 48:
        sc = 48.0 / max(1, h)
        crop_bgr = cv2.resize(crop_bgr, (int(w * sc), 48), interpolation=cv2.INTER_CUBIC)
    ok_enc, buf = cv2.imencode(".jpg", crop_bgr, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok_enc:
        return ""
    b64 = base64.b64encode(buf.tobytes()).decode("ascii")
    payload = {
        "model": TEACHER_MODEL,
        "temperature": 0.0,
        "max_tokens": 80,
        "reasoning": {"effort": "none"},
        "response_format": {"type": "json_object"},
        "provider": {"sort": "latency", "require_parameters": True, "allow_fallbacks": True},
        "messages": [
            {
                "role": "system",
                "content": (
                    "Chuyên gia OCR. Đọc chính xác NGUYÊN VĂN dòng chữ trong ảnh crop (giữ nguyên hoa/thường và dấu tiếng Việt). "
                    'Nếu ảnh mờ không đọc được hoặc chỉ là hình vẽ, trả về {"text": ""}. Chỉ trả JSON: {"text": "..."}'
                ),
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Đọc nguyên văn dòng chữ trong ảnh này."},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            },
        ],
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    try:
        r = requests.post(gv.OPENROUTER_API_URL, headers=headers, json=payload, timeout=15.0)
        if r.status_code >= 400:
            return ""
        txt, _ = gv._extract_openrouter_text(r.json())
        d = gv._parse_json_dict_safe(txt) or {}
        return str(d.get("text") or "").strip()
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
        return ""


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    cfg = gv.load_app_config()
    api_key = str(cfg.get("openrouter_api_key") or "").strip()
    if not api_key:
        raise RuntimeError("Missing openrouter_api_key")

    start_spend = get_openrouter_spend(api_key)
    print(f"[BUDGET] Start OpenRouter spend_usd = ${start_spend:.4f} (cap +$0.95)", flush=True)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    reader = easyocr.Reader(["vi", "en"], gpu=(device.type == "cuda"), quantize=False)
    rapid = RapidOCR(use_cls=False)
    valid_chars = set(reader.character)

    # 1. Distill ALL remaining unseen 4groups/sgk_vn covers (excluding labels_gemma4.json and gemma4_distill_v2 pool)
    with open(os.path.join(DATA_DIR, "4groups", "labels_gemma4.json"), encoding="utf-8") as f:
        used_4g = {os.path.abspath(r["path"]) for r in json.load(f)}
    all_sgk = sorted(glob.glob(os.path.join(DATA_DIR, "4groups", "sgk_vn", "*.jpg")))
    unseen_sgk = [p for p in all_sgk if os.path.abspath(p) not in used_4g]
    random.Random(20261209).shuffle(unseen_sgk)
    # Skip first 80 already distilled in gemma4_distill_v2
    pool_covers = unseen_sgk[80:]
    print(f"[STEP 1] Distilling {len(pool_covers)} remaining unseen sgk_vn covers with Gemma 4...", flush=True)

    cover_lines = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {}
        for p in pool_covers:
            im = cv2.imread(p)
            if im is not None:
                futs[pool.submit(ask_gemma4_ocr_lines, im, api_key)] = (p, im)
        done = 0
        for fut in as_completed(futs):
            p, im = futs[fut]
            done += 1
            lines = fut.result() or []
            if lines:
                cover_lines[p] = (im, lines)
            if done % 40 == 0 or done == len(futs):
                print(f"  Covers Gemma 4: {done}/{len(futs)} ({len(cover_lines)} ok)", flush=True)

    # Extract RapidOCR boxes on those covers and align with Gemma 4 lines (or direct crop verify)
    v3_lines = []
    uncertain_crops = []
    c_idx = 0
    for p, (im, t_lines) in cover_lines.items():
        h_im, w_im = im.shape[:2]
        r_res, _ = rapid(im)
        for item in (r_res or []):
            if len(item) < 3:
                continue
            box, r_txt, _r_conf = item[0], str(item[1]).strip(), float(item[2])
            if len(r_txt) < 2:
                continue
            pts = np.array(box, dtype=np.int32)
            x0 = max(0, int(pts[:, 0].min()) - 4)
            y0 = max(0, int(pts[:, 1].min()) - 3)
            x1 = min(w_im, int(pts[:, 0].max()) + 4)
            y1 = min(h_im, int(pts[:, 1].max()) + 3)
            if (x1 - x0) < 16 or (y1 - y0) < 10:
                continue
            crop = im[y0:y1, x0:x1]

            r_n = norm_ascii(r_txt)
            best_t, best_sc = "", 0.0
            for tl in t_lines:
                tl_c = "".join(c for c in tl if c in valid_chars).strip()
                if not (2 <= len(tl_c) <= 45):
                    continue
                sc = difflib.SequenceMatcher(None, r_n, norm_ascii(tl_c)).ratio()
                if sc > best_sc:
                    best_sc = sc
                    best_t = tl_c
            fname = f"g4v3_{c_idx:04d}.jpg"
            c_idx += 1
            out_p = os.path.join(OUT_DIR, fname)
            if best_sc >= 0.72 and best_t:
                cv2.imwrite(out_p, crop)
                v3_lines.append(f"{fname}\t{best_t}")
            elif best_sc >= 0.40 and len(uncertain_crops) < 250:
                cv2.imwrite(out_p, crop)
                uncertain_crops.append((fname, out_p, crop))

    if uncertain_crops:
        print(f"[STEP 1b] Direct Gemma 4 crop labeling on {len(uncertain_crops)} uncertain cover crops...", flush=True)
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = {pool.submit(ask_gemma4_crop_text, cr, api_key): (fn, op) for fn, op, cr in uncertain_crops}
            for fut in as_completed(futs):
                fn, op = futs[fut]
                lbl = "".join(c for c in (fut.result() or "") if c in valid_chars).strip()
                if 2 <= len(lbl) <= 45:
                    v3_lines.append(f"{fn}\t{lbl}")
                else:
                    try:
                        os.remove(op)
                    except OSError:
                        pass

    with open(OUT_GT, "w", encoding="utf-8") as f:
        f.write("\n".join(v3_lines) + ("\n" if v3_lines else ""))
    print(f"[STEP 1 DONE] Saved {len(v3_lines)} clean crops to {OUT_GT}", flush=True)

    # 2. Clean noisy labels in gt_train.txt using pretrained_latin_g2 agreement + Gemma 4 crop audit
    spend_mid = get_openrouter_spend(api_key)
    print(f"[BUDGET] Mid OpenRouter spend_usd = ${spend_mid:.4f} (used ${max(0.0, spend_mid - start_spend):.4f})", flush=True)

    model = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
    model = model.to(device).eval()
    train_items = load_gt_list(os.path.join(DATA_DIR, "gt_train.txt"), os.path.join(DATA_DIR, "crops"), valid_chars)

    from torch.utils.data import DataLoader
    ds = CropDataset(train_items, aug_mode="none")
    loader = DataLoader(ds, batch_size=32, shuffle=False, num_workers=0, collate_fn=collate_normalize_pad)
    chars = reader.converter.character

    clean_rows = []
    suspects = []
    idx = 0
    with torch.no_grad():
        for imgs, labels in loader:
            imgs = imgs.to(device)
            preds = model(imgs, torch.LongTensor(len(labels), 49).fill_(0).to(device))
            _, pi = preds.max(2)
            for gt, seq in zip(labels, pi.cpu().tolist()):
                out_c = []
                prev = 0
                for c_idx_t in seq:
                    if c_idx_t != 0 and c_idx_t != prev and c_idx_t < len(chars):
                        out_c.append(chars[c_idx_t])
                    prev = c_idx_t
                pr = "".join(out_c).strip()
                p_item, lbl_item = train_items[idx]
                rel = os.path.basename(p_item)
                if char_acc(gt, pr) >= 0.75:
                    clean_rows.append(f"{rel}\t{lbl_item}")
                else:
                    suspects.append((p_item, rel, lbl_item))
                idx += 1

    print(f"[STEP 2] gt_train agreement: {len(clean_rows)} clean, {len(suspects)} suspects for Gemma 4 audit", flush=True)
    random.Random(20261209).shuffle(suspects)
    suspects_cap = suspects[:450]
    fixed_cnt = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {}
        for p_item, rel, old_lbl in suspects_cap:
            im = cv2.imread(p_item)
            if im is not None:
                futs[pool.submit(ask_gemma4_crop_text, im, api_key)] = (rel, old_lbl)
        done = 0
        for fut in as_completed(futs):
            rel, old_lbl = futs[fut]
            done += 1
            new_lbl = "".join(c for c in (fut.result() or "") if c in valid_chars).strip()
            if 2 <= len(new_lbl) <= 45:
                clean_rows.append(f"{rel}\t{new_lbl}")
                if new_lbl != old_lbl:
                    fixed_cnt += 1
            if done % 100 == 0 or done == len(futs):
                print(f"  Gemma 4 audit: {done}/{len(futs)} (fixed {fixed_cnt})", flush=True)

    with open(CLEAN_TRAIN_GT, "w", encoding="utf-8") as f:
        f.write("\n".join(clean_rows) + ("\n" if clean_rows else ""))

    end_spend = get_openrouter_spend(api_key)
    print(f"[DONE] Saved {len(clean_rows)} Gemma4-verified gt_train rows ({fixed_cnt} relabeled) to {CLEAN_TRAIN_GT}", flush=True)
    print(f"[BUDGET] End OpenRouter spend_usd = ${end_spend:.4f} (total used = ${max(0.0, end_spend - start_spend):.4f})", flush=True)


if __name__ == "__main__":
    main()
