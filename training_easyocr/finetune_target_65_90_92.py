import copy
import difflib
import json
import os
import random
import shutil
import sys
import time
import unicodedata

import cv2
import numpy as np
import torch
import torch.nn as nn
from torch.utils.data import DataLoader, Dataset, Sampler

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import easyocr

DATA_DIR = os.path.join(ROOT, "training_easyocr")
CROPS_DIR = os.path.join(DATA_DIR, "crops")
DISTILL_DIR = os.path.join(DATA_DIR, "gemma4_distill_crops")
DISTILL_GT = os.path.join(DISTILL_DIR, "gt_distill.txt")
EXTRA_DIR = os.path.join(DATA_DIR, "runs", "5h_master", "extra_crops")
EXTRA_GT = os.path.join(DATA_DIR, "runs", "5h_master", "gt_extra.txt")
SYN_DIR = os.path.join(DATA_DIR, "runs", "5h_master_v2", "syn_train")
SYN_GT = os.path.join(DATA_DIR, "runs", "5h_master_v2", "gt_syn_train.txt")
LABELS_4G = os.path.join(DATA_DIR, "4groups", "labels_gemma4.json")

CKP_FINETUNED = os.path.join(DATA_DIR, "latin_g2_finetuned.pth")
CKP_PHASE1 = os.path.join(DATA_DIR, "latin_g2_phase1.pth")
RUN_DIR = os.path.join(DATA_DIR, "runs", "target_65_90_92")


def seed_all(seed: int = 20261209):
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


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


def load_gt_list(
    gt_file: str,
    base_dir: str,
    valid_chars: set[str],
    check_aspect: bool = False,
) -> list[tuple[str, str]]:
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
            if not (2 <= len(lbl) <= 45) or not os.path.isfile(p):
                continue
            if check_aspect:
                im = cv2.imread(p, cv2.IMREAD_GRAYSCALE)
                if im is None or im.size == 0:
                    continue
                h, w = im.shape[:2]
                if (w / max(1, h)) < (len(lbl) * 0.20):
                    continue
            items.append((p, lbl))
    return items


def compute_resized_width(path: str) -> int:
    im = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    if im is None or im.size == 0:
        return 128
    h, w = im.shape[:2]
    return max(16, min(512, int(round(w * 64.0 / max(1, h)))))


class CropDataset(Dataset):
    def __init__(self, items: list[tuple[str, str]], aug_mode: str = "none"):
        self.items = items
        self.aug_mode = aug_mode

    def __len__(self):
        return len(self.items)

    def _augment(self, img: np.ndarray) -> np.ndarray:
        if self.aug_mode == "stage_a":
            if random.random() < 0.65:
                alpha = random.uniform(0.82, 1.18)
                beta = random.uniform(-18.0, 18.0)
                img = np.clip(img.astype(np.float32) * alpha + beta, 0, 255).astype(np.uint8)
            if random.random() < 0.35:
                gamma = random.uniform(0.80, 1.25)
                lut = np.array([((i / 255.0) ** gamma) * 255.0 for i in range(256)], dtype=np.uint8)
                img = cv2.LUT(img, lut)
            if random.random() < 0.25:
                img = cv2.GaussianBlur(img, (3, 3), 0)
            if random.random() < 0.30:
                h0, w0 = img.shape[:2]
                ang = random.uniform(-2.5, 2.5)
                M = cv2.getRotationMatrix2D((w0 / 2.0, h0 / 2.0), ang, 1.0)
                img = cv2.warpAffine(img, M, (w0, h0), borderMode=cv2.BORDER_REPLICATE)
            if random.random() < 0.25:
                q = random.randint(65, 95)
                ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])
                if ok:
                    dec = cv2.imdecode(enc, cv2.IMREAD_GRAYSCALE)
                    if dec is not None:
                        img = dec
            if random.random() < 0.15:
                k = np.ones((2, 2), np.uint8)
                if random.random() < 0.5:
                    img = cv2.morphologyEx(img, cv2.MORPH_OPEN, k)
                else:
                    img = cv2.morphologyEx(img, cv2.MORPH_CLOSE, k)
        elif self.aug_mode == "light":
            if random.random() < 0.55:
                alpha = random.uniform(0.88, 1.12)
                beta = random.uniform(-12.0, 12.0)
                img = np.clip(img.astype(np.float32) * alpha + beta, 0, 255).astype(np.uint8)
            if random.random() < 0.25:
                h0, w0 = img.shape[:2]
                ang = random.uniform(-1.5, 1.5)
                M = cv2.getRotationMatrix2D((w0 / 2.0, h0 / 2.0), ang, 1.0)
                img = cv2.warpAffine(img, M, (w0, h0), borderMode=cv2.BORDER_REPLICATE)
        return img

    def __getitem__(self, idx):
        p, lbl = self.items[idx]
        img = cv2.imread(p, cv2.IMREAD_GRAYSCALE)
        if img is None or img.size == 0:
            img = np.full((64, 128), 200, dtype=np.uint8)
        if self.aug_mode != "none":
            img = self._augment(img)
        h, w = img.shape[:2]
        nw = max(16, min(512, int(round(w * 64.0 / max(1, h)))))
        img = cv2.resize(img, (nw, 64), interpolation=cv2.INTER_CUBIC)
        t = torch.from_numpy(img).float().unsqueeze(0) / 255.0
        return (t - 0.5) / 0.5, lbl


def collate_normalize_pad(batch):
    """Exact EasyOCR NormalizePAD: replicate rightmost column instead of zero-padding."""
    tensors, labels = zip(*batch)
    max_w = max(t.shape[2] for t in tensors)
    padded = torch.zeros(len(tensors), 1, 64, max_w, dtype=torch.float32)
    for i, t in enumerate(tensors):
        w = t.shape[2]
        padded[i, :, :, :w] = t
        if w < max_w:
            padded[i, :, :, w:] = t[:, :, w - 1 : w].expand(1, 64, max_w - w)
    return padded, list(labels)


class WidthBucketBatchSampler(Sampler):
    def __init__(self, widths: list[int], batch_size: int):
        self.widths = widths
        self.batch_size = batch_size

    def __iter__(self):
        noisy = [(w + random.uniform(-24.0, 24.0), i) for i, w in enumerate(self.widths)]
        noisy.sort(key=lambda x: x[0])
        ordered = [i for _, i in noisy]
        batches = [ordered[k : k + self.batch_size] for k in range(0, len(ordered), self.batch_size)]
        random.shuffle(batches)
        for b in batches:
            yield b

    def __len__(self):
        return (len(self.widths) + self.batch_size - 1) // self.batch_size


@torch.no_grad()
def eval_val_crops(
    reader,
    model,
    val_items: list[tuple[str, str]],
    device: torch.device,
    batch_size: int = 32,
) -> tuple[float, float]:
    model.eval()
    ds = CropDataset(val_items, aug_mode="none")
    loader = DataLoader(ds, batch_size=batch_size, shuffle=False, num_workers=0, collate_fn=collate_normalize_pad)
    chars = reader.converter.character
    exact = 0
    c_acc_sum = 0.0
    total = 0
    for imgs, labels in loader:
        imgs = imgs.to(device)
        text_dummy = torch.LongTensor(len(labels), 49).fill_(0).to(device)
        preds = model(imgs, text_dummy)
        _, preds_index = preds.max(2)
        for gt, seq in zip(labels, preds_index.detach().cpu().tolist()):
            out_c = []
            prev = 0
            for c_idx in seq:
                if c_idx != 0 and c_idx != prev and c_idx < len(chars):
                    out_c.append(chars[c_idx])
                prev = c_idx
            pr = "".join(out_c).strip()
            total += 1
            if pr == gt:
                exact += 1
            c_acc_sum += char_acc(gt, pr)
    return (exact / max(1, total) * 100.0), (c_acc_sum / max(1, total) * 100.0)


@torch.no_grad()
def eval_4groups_covers(reader, items_4g: list[dict]) -> tuple[float, int, int]:
    model = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
    model.eval()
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


def update_ema(ema_model: nn.Module, src_model: nn.Module, decay: float = 0.995):
    with torch.no_grad():
        for p_ema, p_src in zip(ema_model.parameters(), src_model.parameters()):
            p_ema.data.mul_(decay).add_(p_src.data, alpha=1.0 - decay)
        for b_ema, b_src in zip(ema_model.buffers(), src_model.buffers()):
            b_ema.copy_(b_src)


def train_stage(
    stage_name: str,
    reader,
    model: nn.Module,
    ema_model: nn.Module,
    train_pool: list[tuple[str, str]],
    syn_pool: list[tuple[str, str]],
    syn_per_epoch: int,
    val_items: list[tuple[str, str]],
    device: torch.device,
    epochs: int,
    lr: float,
    max_lr: float | None,
    aug_mode: str,
    batch_size: int,
    top_candidates: list[dict],
):
    criterion = nn.CTCLoss(zero_infinity=True).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    steps_per_ep = max(1, (len(train_pool) + min(syn_per_epoch, len(syn_pool)) + batch_size - 1) // batch_size)
    if max_lr is not None:
        scheduler = torch.optim.lr_scheduler.OneCycleLR(
            optimizer,
            max_lr=max_lr,
            epochs=epochs,
            steps_per_epoch=steps_per_ep,
            pct_start=0.15,
        )
        step_per_batch = True
    else:
        scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=epochs, eta_min=3e-6)
        step_per_batch = False

    scaler = torch.amp.GradScaler("cuda", enabled=(device.type == "cuda"))

    # Pre-cache widths for fast bucketed sampling
    width_cache: dict[str, int] = {}
    for p, _ in train_pool + syn_pool:
        if p not in width_cache:
            width_cache[p] = compute_resized_width(p)

    for ep in range(1, epochs + 1):
        t0 = time.time()
        epoch_items = list(train_pool)
        if syn_per_epoch > 0 and syn_pool:
            epoch_items.extend(random.sample(syn_pool, min(syn_per_epoch, len(syn_pool))))
        widths = [width_cache[p] for p, _ in epoch_items]

        ds = CropDataset(epoch_items, aug_mode=aug_mode)
        sampler = WidthBucketBatchSampler(widths, batch_size=batch_size)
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
            if step_per_batch:
                scheduler.step()
            update_ema(ema_model, model, decay=0.995)
            tot_loss += float(loss.item())
            steps += 1
        if not step_per_batch:
            scheduler.step()

        if ep % 2 == 0 or ep == epochs:
            raw_ex, raw_ch = eval_val_crops(reader, model, val_items, device, batch_size=32)
            ema_ex, ema_ch = eval_val_crops(reader, ema_model, val_items, device, batch_size=32)
            dt = time.time() - t0
            print(
                f"[{stage_name} Ep {ep:02d}/{epochs}] loss={tot_loss/max(1,steps):.4f} ({dt:.1f}s) | "
                f"RAW Exact={raw_ex:.2f}% Char={raw_ch:.2f}% | "
                f"EMA Exact={ema_ex:.2f}% Char={ema_ch:.2f}%",
                flush=True,
            )
            for tag, m_ref, ex, ch in [("raw", model, raw_ex, raw_ch), ("ema", ema_model, ema_ex, ema_ch)]:
                score = (round(ex, 4), round(ch, 4))
                ckp_file = os.path.join(RUN_DIR, f"cand_{stage_name}_ep{ep:02d}_{tag}.pth")
                if len(top_candidates) < 4 or score > top_candidates[-1]["score"]:
                    torch.save(copy.deepcopy(m_ref.state_dict()), ckp_file)
                    top_candidates.append({
                        "score": score,
                        "exact": ex,
                        "char": ch,
                        "path": ckp_file,
                        "tag": f"{stage_name}_ep{ep:02d}_{tag}",
                    })
                    top_candidates.sort(key=lambda x: x["score"], reverse=True)
                    while len(top_candidates) > 4:
                        dropped = top_candidates.pop()
                        if os.path.isfile(dropped["path"]):
                            try:
                                os.remove(dropped["path"])
                            except OSError:
                                pass
        else:
            dt = time.time() - t0
            print(f"[{stage_name} Ep {ep:02d}/{epochs}] loss={tot_loss/max(1,steps):.4f} ({dt:.1f}s)", flush=True)


def main():
    seed_all(20261209)
    os.makedirs(RUN_DIR, exist_ok=True)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"[INIT] Device: {device} ({torch.cuda.get_device_name(0) if device.type == 'cuda' else 'CPU'})", flush=True)

    reader = easyocr.Reader(["vi", "en"], gpu=(device.type == "cuda"), quantize=False)
    model = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
    valid_chars = set(reader.character)

    val_items = load_gt_list(os.path.join(DATA_DIR, "gt_val.txt"), CROPS_DIR, valid_chars)
    train_real = load_gt_list(os.path.join(DATA_DIR, "gt_train.txt"), CROPS_DIR, valid_chars)
    extra_real = load_gt_list(EXTRA_GT, EXTRA_DIR, valid_chars)
    distill_real = load_gt_list(DISTILL_GT, DISTILL_DIR, valid_chars, check_aspect=True)
    syn_pool = load_gt_list(SYN_GT, SYN_DIR, valid_chars)

    # Anti-leakage check
    val_paths = {os.path.abspath(p) for p, _ in val_items}
    for name, ds_list in [("gt_train", train_real), ("gt_extra", extra_real), ("gt_distill", distill_real), ("syn_train", syn_pool)]:
        overlap = val_paths.intersection({os.path.abspath(p) for p, _ in ds_list})
        if overlap:
            raise RuntimeError(f"Data leakage detected between gt_val and {name}: {len(overlap)} files")

    items_4g = []
    if os.path.isfile(LABELS_4G):
        with open(LABELS_4G, encoding="utf-8") as f:
            items_4g = [r for r in json.load(f) if r.get("ok") and r.get("title")]

    print(
        f"[DATA] val={len(val_items)} | gt_train={len(train_real)} | extra={len(extra_real)} | "
        f"distill_clean={len(distill_real)} | syn={len(syn_pool)} | 4groups={len(items_4g)}",
        flush=True,
    )

    # Benchmark starting checkpoint (pretrained_latin_g2 already proven strongest: 77.73% / 93.68% / 87.50%)
    pretrained_sd = copy.deepcopy(model.state_dict())
    model.load_state_dict(pretrained_sd)
    model = model.to(device)
    ex_1, ch_1 = eval_val_crops(reader, model, val_items, device, batch_size=1)
    print(f"[INIT] pretrained_latin_g2 BS1Val: Exact={ex_1:.2f}% Char={ch_1:.2f}%", flush=True)
    ema_model = copy.deepcopy(model).to(device)

    real_pool = train_real + extra_real + distill_real
    top_candidates: list[dict] = []

    print(f"\n[STAGE A] 10 epochs | real={len(real_pool)} + 350 syn/epoch | CosineLR(2.5e-5 -> 2e-6)", flush=True)
    train_stage(
        stage_name="A",
        reader=reader,
        model=model,
        ema_model=ema_model,
        train_pool=real_pool,
        syn_pool=syn_pool,
        syn_per_epoch=350,
        val_items=val_items,
        device=device,
        epochs=10,
        lr=2.5e-5,
        max_lr=None,
        aug_mode="stage_a",
        batch_size=24,
        top_candidates=top_candidates,
    )

    # Load best Stage A checkpoint before short 4-epoch real-only cooldown
    if top_candidates:
        best_a = top_candidates[0]
        print(f"\n[STAGE B] 4-epoch real cooldown from {best_a['tag']} (Exact={best_a['exact']:.2f}%, Char={best_a['char']:.2f}%)", flush=True)
        sd_a = torch.load(best_a["path"], map_location=device, weights_only=True)
        model.load_state_dict(sd_a)
        ema_model.load_state_dict(sd_a)

    train_stage(
        stage_name="B",
        reader=reader,
        model=model,
        ema_model=ema_model,
        train_pool=real_pool,
        syn_pool=[],
        syn_per_epoch=0,
        val_items=val_items,
        device=device,
        epochs=4,
        lr=1.0e-5,
        max_lr=None,
        aug_mode="light",
        batch_size=24,
        top_candidates=top_candidates,
    )

    print("\n=== TOP CHECKPOINTS EVALUATION (Val BS=1 + 4Groups 88 Covers) ===", flush=True)
    results = []
    for cand in top_candidates:
        sd = torch.load(cand["path"], map_location=device, weights_only=True)
        model.load_state_dict(sd)
        ex_b, ch_b = eval_val_crops(reader, model, val_items, device, batch_size=32)
        ex_1, ch_1 = eval_val_crops(reader, model, val_items, device, batch_size=1)
        g4_pct, g4_ok, g4_tot = eval_4groups_covers(reader, items_4g)
        meets = (ex_1 >= 65.0) and (ch_1 >= 90.0) and (g4_pct >= 92.0)
        print(
            f"  {cand['tag']:14s} | Val(BS32)={ex_b:.2f}%/{ch_b:.2f}% | "
            f"Val(BS1)={ex_1:.2f}%/{ch_1:.2f}% | 4Groups={g4_ok}/{g4_tot} ({g4_pct:.2f}%) | TARGETS_MET={meets}",
            flush=True,
        )
        results.append({
            "tag": cand["tag"],
            "path": cand["path"],
            "ex_b": ex_b,
            "ch_b": ch_b,
            "ex_1": ex_1,
            "ch_1": ch_1,
            "g4_pct": g4_pct,
            "g4_ok": g4_ok,
            "g4_tot": g4_tot,
            "meets": meets,
        })

    results.sort(key=lambda r: (r["meets"], min(r["ex_1"], 65.0) + min(r["ch_1"], 90.0) + min(r["g4_pct"], 92.0), r["ex_1"] + r["ch_1"] + r["g4_pct"]), reverse=True)
    winner = results[0]
    best_out = os.path.join(RUN_DIR, "best_winner.pth")
    shutil.copy2(winner["path"], best_out)
    with open(os.path.join(RUN_DIR, "summary.json"), "w", encoding="utf-8") as f:
        json.dump({"winner": winner, "all": results}, f, ensure_ascii=False, indent=2)
    print(f"\n[DONE] Winner: {winner['tag']} saved to {best_out}", flush=True)


if __name__ == "__main__":
    main()
