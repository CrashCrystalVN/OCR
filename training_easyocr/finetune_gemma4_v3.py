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

import easyocr
from training_easyocr.finetune_target_65_90_92 import (
    CROPS_DIR,
    DATA_DIR,
    LABELS_4G,
    RUN_DIR,
    WidthBucketBatchSampler,
    CropDataset,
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


def main():
    seed_all(20261210)
    os.makedirs(RUN_DIR, exist_ok=True)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"[V3 FINETUNE] Device: {device}", flush=True)

    reader = easyocr.Reader(["vi", "en"], gpu=(device.type == "cuda"), quantize=False)
    model = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
    model = model.to(device)
    valid_chars = set(reader.character)

    val_items = load_gt_list(os.path.join(DATA_DIR, "gt_val.txt"), CROPS_DIR, valid_chars)
    train_clean = load_gt_list(V3_TRAIN_CLEAN, CROPS_DIR, valid_chars)
    distill_v2 = load_gt_list(V2_GT, V2_DIR, valid_chars, check_aspect=True)
    distill_v3 = load_gt_list(V3_GT, V3_DIR, valid_chars, check_aspect=True)

    with open(LABELS_4G, encoding="utf-8") as f:
        items_4g = [r for r in json.load(f) if r.get("ok") and r.get("title")]

    train_pool = train_clean + distill_v2 + distill_v3
    print(f"[DATA] train_clean={len(train_clean)} + v2={len(distill_v2)} + v3={len(distill_v3)} = {len(train_pool)} | val={len(val_items)}", flush=True)

    width_cache = {p: compute_resized_width(p) for p, _ in train_pool}
    ema_model = copy.deepcopy(model).to(device)
    criterion = nn.CTCLoss(zero_infinity=True).to(device)

    cnn_params = list(model.FeatureExtraction.parameters())
    head_params = list(model.SequenceModeling.parameters()) + list(model.Prediction.parameters())
    optimizer = torch.optim.AdamW(
        [
            {"params": cnn_params, "lr": 2.5e-6},
            {"params": head_params, "lr": 1.8e-5},
        ],
        weight_decay=1e-4,
    )
    epochs = 6
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=epochs, eta_min=2e-6)
    scaler = torch.amp.GradScaler("cuda", enabled=(device.type == "cuda"))

    best_rec = None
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
            update_ema(ema_model, model, decay=0.992)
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
                f"[V3 Ep {ep:02d}/{epochs}] loss={tot_loss/max(1,steps):.4f} ({dt:.1f}s) | "
                f"EMA Val(BS1) Exact={ex_1:.2f}% Char={ch_1:.2f}% | 4Groups={g4_ok}/{g4_tot} ({g4_pct:.2f}%)",
                flush=True,
            )
            ckp_p = os.path.join(RUN_DIR, f"v3_ep{ep:02d}_ema.pth")
            torch.save(copy.deepcopy(ema_model.state_dict()), ckp_p)
            rec = {"ep": ep, "ex_1": ex_1, "ch_1": ch_1, "g4_pct": g4_pct, "g4_ok": g4_ok, "g4_tot": g4_tot, "path": ckp_p}
            if best_rec is None or (rec["g4_pct"] + rec["ex_1"] * 0.5, rec["ch_1"]) > (
                best_rec["g4_pct"] + best_rec["ex_1"] * 0.5, best_rec["ch_1"]
            ):
                best_rec = rec
            model.load_state_dict(orig_sd)
        else:
            print(
                f"[V3 Ep {ep:02d}/{epochs}] loss={tot_loss/max(1,steps):.4f} ({dt:.1f}s) | "
                f"EMA Val(BS1) Exact={ex_1:.2f}% Char={ch_1:.2f}%",
                flush=True,
            )

    if best_rec:
        shutil.copy2(best_rec["path"], os.path.join(RUN_DIR, "best_v3.pth"))
        with open(os.path.join(RUN_DIR, "v3_summary.json"), "w", encoding="utf-8") as f:
            json.dump(best_rec, f, ensure_ascii=False, indent=2)
        print(f"[DONE V3] Best: {best_rec}", flush=True)


if __name__ == "__main__":
    main()
