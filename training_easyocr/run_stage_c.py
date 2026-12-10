import copy
import json
import os
import random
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
    EXTRA_DIR,
    EXTRA_GT,
    LABELS_4G,
    RUN_DIR,
    SYN_DIR,
    SYN_GT,
    WidthBucketBatchSampler,
    CropDataset,
    char_acc,
    collate_normalize_pad,
    compute_resized_width,
    eval_4groups_covers,
    eval_val_crops,
    load_gt_list,
    seed_all,
    update_ema,
)

DISTILL_V2_DIR = os.path.join(DATA_DIR, "gemma4_distill_v2")
DISTILL_V2_GT = os.path.join(DISTILL_V2_DIR, "gt_distill_v2.txt")


@torch.no_grad()
def filter_clean_real(reader, model, items: list[tuple[str, str]], device: torch.device, min_char_acc: float = 0.55) -> list[tuple[str, str]]:
    model.eval()
    ds = CropDataset(items, aug_mode="none")
    loader = DataLoader(ds, batch_size=32, shuffle=False, num_workers=0, collate_fn=collate_normalize_pad)
    chars = reader.converter.character
    kept = []
    idx = 0
    for imgs, labels in loader:
        imgs = imgs.to(device)
        preds = model(imgs, torch.LongTensor(len(labels), 49).fill_(0).to(device))
        _, pi = preds.max(2)
        for gt, seq in zip(labels, pi.cpu().tolist()):
            out_c = []
            prev = 0
            for c_idx in seq:
                if c_idx != 0 and c_idx != prev and c_idx < len(chars):
                    out_c.append(chars[c_idx])
                prev = c_idx
            pr = "".join(out_c).strip()
            if char_acc(gt, pr) >= min_char_acc:
                kept.append(items[idx])
            idx += 1
    return kept


def main():
    seed_all(20261209)
    os.makedirs(RUN_DIR, exist_ok=True)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"[STAGE C INIT] Device: {device}", flush=True)

    reader = easyocr.Reader(["vi", "en"], gpu=(device.type == "cuda"), quantize=False)
    model = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
    model = model.to(device)
    valid_chars = set(reader.character)

    val_items = load_gt_list(os.path.join(DATA_DIR, "gt_val.txt"), CROPS_DIR, valid_chars)
    train_real = load_gt_list(os.path.join(DATA_DIR, "gt_train.txt"), CROPS_DIR, valid_chars)
    extra_real = load_gt_list(EXTRA_GT, EXTRA_DIR, valid_chars)
    distill_v2 = load_gt_list(DISTILL_V2_GT, DISTILL_V2_DIR, valid_chars, check_aspect=True)
    syn_pool = load_gt_list(SYN_GT, SYN_DIR, valid_chars)

    with open(LABELS_4G, encoding="utf-8") as f:
        items_4g = [r for r in json.load(f) if r.get("ok") and r.get("title")]

    # Clean noisy auto-labels in gt_train & extra using pretrained_latin_g2 agreement
    clean_train = filter_clean_real(reader, model, train_real, device, min_char_acc=0.55)
    clean_extra = filter_clean_real(reader, model, extra_real, device, min_char_acc=0.55)
    print(
        f"[CLEAN] gt_train: {len(clean_train)}/{len(train_real)} | "
        f"extra: {len(clean_extra)}/{len(extra_real)} | distill_v2: {len(distill_v2)}",
        flush=True,
    )

    real_pool = clean_train + clean_extra + (distill_v2 * 3)
    width_cache = {p: compute_resized_width(p) for p, _ in (real_pool + syn_pool)}

    ema_model = copy.deepcopy(model).to(device)
    criterion = nn.CTCLoss(zero_infinity=True).to(device)

    cnn_params = list(model.FeatureExtraction.parameters())
    head_params = list(model.SequenceModeling.parameters()) + list(model.Prediction.parameters())
    optimizer = torch.optim.AdamW(
        [
            {"params": cnn_params, "lr": 3.0e-6},
            {"params": head_params, "lr": 2.0e-5},
        ],
        weight_decay=1e-4,
    )
    epochs = 6
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=epochs, eta_min=2e-6)
    scaler = torch.amp.GradScaler("cuda", enabled=(device.type == "cuda"))

    best_record = None
    for ep in range(1, epochs + 1):
        t0 = time.time()
        ep_items = list(real_pool) + random.sample(syn_pool, min(200, len(syn_pool)))
        widths = [width_cache[p] for p, _ in ep_items]
        ds = CropDataset(ep_items, aug_mode="light")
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
            # Evaluate EMA on 4groups
            orig_sd = copy.deepcopy(model.state_dict())
            model.load_state_dict(ema_model.state_dict())
            g4_pct, g4_ok, g4_tot = eval_4groups_covers(reader, items_4g)
            meets = (ex_1 >= 65.0) and (ch_1 >= 90.0) and (g4_pct >= 92.0)
            print(
                f"[C Ep {ep:02d}/{epochs}] loss={tot_loss/max(1,steps):.4f} ({dt:.1f}s) | "
                f"EMA Val(BS1) Exact={ex_1:.2f}% Char={ch_1:.2f}% | "
                f"4Groups={g4_ok}/{g4_tot} ({g4_pct:.2f}%) | TARGETS_MET={meets}",
                flush=True,
            )
            ckp_p = os.path.join(RUN_DIR, f"stage_c_ep{ep:02d}_ema.pth")
            torch.save(copy.deepcopy(ema_model.state_dict()), ckp_p)
            rec = {"ep": ep, "ex_1": ex_1, "ch_1": ch_1, "g4_pct": g4_pct, "g4_ok": g4_ok, "g4_tot": g4_tot, "meets": meets, "path": ckp_p}
            if best_record is None or (rec["meets"], rec["g4_pct"], rec["ex_1"], rec["ch_1"]) > (
                best_record["meets"], best_record["g4_pct"], best_record["ex_1"], best_record["ch_1"]
            ):
                best_record = rec
            model.load_state_dict(orig_sd)
        else:
            print(
                f"[C Ep {ep:02d}/{epochs}] loss={tot_loss/max(1,steps):.4f} ({dt:.1f}s) | "
                f"EMA Val(BS1) Exact={ex_1:.2f}% Char={ch_1:.2f}%",
                flush=True,
            )

    if best_record:
        shutil.copy2(best_record["path"], os.path.join(RUN_DIR, "best_stage_c.pth"))
        with open(os.path.join(RUN_DIR, "stage_c_summary.json"), "w", encoding="utf-8") as f:
            json.dump(best_record, f, ensure_ascii=False, indent=2)
        print(f"[DONE STAGE C] Best: {best_record}", flush=True)


if __name__ == "__main__":
    main()
