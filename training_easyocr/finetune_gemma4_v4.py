import copy
import json
import os
import shutil
import sys
import time

import torch
import torch.nn as nn
from torch.utils.data import DataLoader

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import pickle
import easyocr
from training_easyocr.finetune_target_65_90_92 import (
    CROPS_DIR,
    DATA_DIR,
    LABELS_4G,
    RUN_DIR,
    CropDataset,
    WidthBucketBatchSampler,
    collate_normalize_pad,
    compute_resized_width,
    eval_4groups_covers,
    eval_val_crops,
    load_gt_list,
    seed_all,
    update_ema,
)

V3_DIR = os.path.join(DATA_DIR, "gemma4_distill_v3")
V3_GT = os.path.join(V3_DIR, "gt_distill_v3.txt")
V3_TRAIN_CLEAN = os.path.join(V3_DIR, "gt_train_gemma4_clean.txt")
V2_DIR = os.path.join(DATA_DIR, "gemma4_distill_v2")
V2_GT = os.path.join(V2_DIR, "gt_distill_v2.txt")


def load_weights_into_model(model, ckpt_path: str, device):
    try:
        sd = torch.load(ckpt_path, map_location=device, weights_only=True)
    except (RuntimeError, OSError, ValueError, TypeError, pickle.UnpicklingError):
        sd = torch.load(ckpt_path, map_location=device)
    if isinstance(sd, dict) and "state_dict" in sd:
        sd = sd["state_dict"]
    clean_sd = {k.replace("module.", ""): v for k, v in sd.items()}
    model.load_state_dict(clean_sd, strict=False)


def mine_hard_examples(reader, model, pool_items: list[tuple[str, str]], device, batch_size: int = 32):
    model.eval()
    hard = []
    ds = CropDataset(pool_items, aug_mode="none")
    loader = DataLoader(ds, batch_size=batch_size, shuffle=False, num_workers=0, collate_fn=collate_normalize_pad)
    idx_offset = 0
    chars = reader.converter.character
    with torch.no_grad():
        for imgs, labels in loader:
            imgs = imgs.to(device)
            text_for_pred = torch.IntTensor(imgs.size(0), 48 + 1).fill_(0).to(device)
            with torch.amp.autocast("cuda", enabled=(device.type == "cuda")):
                preds = model(imgs, text_for_pred)
            _, preds_index = preds.max(2)
            for j, (gt_s, seq) in enumerate(zip(labels, preds_index.detach().cpu().tolist())):
                out_c = []
                prev = 0
                for c_idx in seq:
                    if c_idx != 0 and c_idx != prev and c_idx < len(chars):
                        out_c.append(chars[c_idx])
                    prev = c_idx
                pred_s = "".join(out_c).strip()
                if pred_s != str(gt_s).strip():
                    hard.append(pool_items[idx_offset + j])
            idx_offset += len(labels)
    return hard


def main():
    seed_all(202612104)
    os.makedirs(RUN_DIR, exist_ok=True)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"[V4 FINETUNE] Device: {device}", flush=True)

    reader = easyocr.Reader(["vi", "en"], gpu=(device.type == "cuda"), quantize=False)
    model = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
    model = model.to(device)
    valid_chars = set(reader.character)

    base_ckpt = os.path.join(RUN_DIR, "best_v3.pth")
    if not os.path.isfile(base_ckpt):
        base_ckpt = os.path.join(DATA_DIR, "latin_g2_finetuned.pth")
    load_weights_into_model(model, base_ckpt, device)
    print(f"[INIT] Loaded weights from {base_ckpt}", flush=True)

    val_items = load_gt_list(os.path.join(DATA_DIR, "gt_val.txt"), CROPS_DIR, valid_chars)
    train_clean = load_gt_list(V3_TRAIN_CLEAN, CROPS_DIR, valid_chars)
    distill_v2 = load_gt_list(V2_GT, V2_DIR, valid_chars, check_aspect=True)
    distill_v3 = load_gt_list(V3_GT, V3_DIR, valid_chars, check_aspect=True)

    with open(LABELS_4G, encoding="utf-8") as f:
        items_4g = [r for r in json.load(f) if r.get("ok") and r.get("title")]

    base_pool = train_clean + distill_v2 + distill_v3

    # Baseline V3 evaluation
    base_ex, base_ch = eval_val_crops(reader, model, val_items, device, batch_size=1)
    base_g4_pct, base_g4_ok, base_g4_tot = eval_4groups_covers(reader, items_4g)
    print(
        f"[V3 BASELINE] Val(BS1) Exact={base_ex:.2f}% Char={base_ch:.2f}% | 4Groups={base_g4_ok}/{base_g4_tot} ({base_g4_pct:.2f}%)",
        flush=True,
    )

    # Hard-example mining (oversample hard crops 2x)
    hard_items = mine_hard_examples(reader, model, base_pool, device, batch_size=32)
    train_pool = base_pool + hard_items
    print(
        f"[DATA] base={len(base_pool)} + hard_mined={len(hard_items)} -> total={len(train_pool)} | val={len(val_items)}",
        flush=True,
    )

    width_cache = {p: compute_resized_width(p) for p, _ in base_pool}
    ema_model = copy.deepcopy(model).to(device)
    criterion = nn.CTCLoss(zero_infinity=True).to(device)

    cnn_params = list(model.FeatureExtraction.parameters())
    head_params = list(model.SequenceModeling.parameters()) + list(model.Prediction.parameters())
    optimizer = torch.optim.AdamW(
        [
            {"params": cnn_params, "lr": 1.2e-6},
            {"params": head_params, "lr": 1.0e-5},
        ],
        weight_decay=1e-4,
    )
    epochs = 8
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=epochs, eta_min=1e-6)
    scaler = torch.amp.GradScaler("cuda", enabled=(device.type == "cuda"))

    best_rec = {
        "ep": 0,
        "ex_1": base_ex,
        "ch_1": base_ch,
        "g4_pct": base_g4_pct,
        "g4_ok": base_g4_ok,
        "g4_tot": base_g4_tot,
        "path": base_ckpt,
        "improved": False,
    }

    for ep in range(1, epochs + 1):
        t0 = time.time()
        widths = [width_cache[p] for p, _ in train_pool]
        ds = CropDataset(train_pool, aug_mode="light")
        sampler = WidthBucketBatchSampler(widths, batch_size=24)
        loader = DataLoader(ds, batch_sampler=sampler, num_workers=0, collate_fn=collate_normalize_pad)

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
            update_ema(ema_model, model, decay=0.995)
            tot_loss += float(loss.item())
            steps += 1
        scheduler.step()

        dt = time.time() - t0
        ex_1, ch_1 = eval_val_crops(reader, ema_model, val_items, device, batch_size=1)
        if ep % 2 == 0 or ep == epochs:
            orig_sd = copy.deepcopy(model.state_dict())
            model.load_state_dict(ema_model.state_dict())
            g4_pct, g4_ok, g4_tot = eval_4groups_covers(reader, items_4g)
            print(
                f"[V4 Ep {ep:02d}/{epochs}] loss={tot_loss/max(1,steps):.4f} ({dt:.1f}s) | "
                f"EMA Val(BS1) Exact={ex_1:.2f}% Char={ch_1:.2f}% | 4Groups={g4_ok}/{g4_tot} ({g4_pct:.2f}%)",
                flush=True,
            )
            ckp_p = os.path.join(RUN_DIR, f"v4_ep{ep:02d}_ema.pth")
            torch.save(copy.deepcopy(ema_model.state_dict()), ckp_p)
            rec = {
                "ep": ep,
                "ex_1": ex_1,
                "ch_1": ch_1,
                "g4_pct": g4_pct,
                "g4_ok": g4_ok,
                "g4_tot": g4_tot,
                "path": ckp_p,
                "improved": True,
            }
            if (rec["g4_pct"] + rec["ex_1"] * 0.5, rec["ch_1"]) > (
                best_rec["g4_pct"] + best_rec["ex_1"] * 0.5, best_rec["ch_1"]
            ):
                best_rec = rec
            model.load_state_dict(orig_sd)
        else:
            print(
                f"[V4 Ep {ep:02d}/{epochs}] loss={tot_loss/max(1,steps):.4f} ({dt:.1f}s) | "
                f"EMA Val(BS1) Exact={ex_1:.2f}% Char={ch_1:.2f}%",
                flush=True,
            )

    best_v4_p = os.path.join(RUN_DIR, "best_v4.pth")
    if best_rec.get("improved") and os.path.isfile(best_rec["path"]):
        shutil.copy2(best_rec["path"], best_v4_p)
        shutil.copy2(best_v4_p, os.path.join(DATA_DIR, "latin_g2_finetuned.pth"))
        export_dst = os.path.join(ROOT, "exported_ocr_model", "latin_g2_finetuned.pth")
        if os.path.isdir(os.path.dirname(export_dst)):
            shutil.copy2(best_v4_p, export_dst)
        print("[DEPLOY] Updated latin_g2_finetuned.pth in training_easyocr/ & exported_ocr_model/", flush=True)
    else:
        print("[NO IMPROVE] Kept V3 weights as best.", flush=True)

    out_summary = {"baseline_v3": {"ex_1": base_ex, "ch_1": base_ch, "g4_pct": base_g4_pct, "g4_ok": base_g4_ok, "g4_tot": base_g4_tot}, "best_v4": best_rec}
    with open(os.path.join(RUN_DIR, "v4_summary.json"), "w", encoding="utf-8") as f:
        json.dump(out_summary, f, ensure_ascii=False, indent=2)
    print(f"[DONE V4] {json.dumps(out_summary, ensure_ascii=False)}", flush=True)


if __name__ == "__main__":
    main()
