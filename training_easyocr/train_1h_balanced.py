"""
Huấn luyện EasyOCR cân bằng (Chống Catastrophic Forgetting) trong tối đa 1 giờ:
1. Dùng WeightedRandomSampler giữ cân bằng giữa nhãn ngắn (10/11/12) và chữ dài tiếng Việt.
2. Đóng băng CNN FeatureExtraction ở 5 epoch đầu để bảo toàn khả năng đọc font nghệ thuật/chữ mảnh.
3. Augment nhẹ (độ sáng, tương phản, blur) giả lập điều kiện băng tải.
4. Chọn checkpoint theo điểm trung bình (0.5 * short_acc + 0.5 * long_acc) + Early Stopping 8 epoch.
"""
import os
import time
import cv2
import numpy as np
import torch
import torch.nn as nn
from torch.utils.data import Dataset, DataLoader, WeightedRandomSampler
import easyocr

DATA_DIR = os.path.join(os.getcwd(), "training_easyocr")
CROPS_DIR = os.path.join(DATA_DIR, "crops")
BASE_MODEL = os.path.join(DATA_DIR, "latin_g2_finetuned.pth")
OUT_DIR = os.path.join(DATA_DIR, "runs", "balanced_1h")
OUT_MODEL = os.path.join(OUT_DIR, "latin_g2_balanced_best.pth")
MAX_SECONDS = 3600
FREEZE_CNN_EPOCHS = 5
PATIENCE = 8


class BalancedCropDataset(Dataset):
    def __init__(self, gt_file: str, valid_chars: set[str], augment: bool = False):
        self.items = []
        self.augment = augment
        with open(gt_file, "r", encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t", 1)
                if len(parts) != 2:
                    continue
                fn, label = parts
                label = "".join(c for c in label if c in valid_chars).strip()
                if len(label) < 1:
                    continue
                p = os.path.join(CROPS_DIR, fn)
                if os.path.exists(p):
                    self.items.append((p, label))

    def __len__(self):
        return len(self.items)

    def _augment(self, img: np.ndarray) -> np.ndarray:
        if np.random.rand() < 0.45:
            alpha = float(np.random.uniform(0.82, 1.18))
            beta = float(np.random.uniform(-18.0, 18.0))
            img = np.clip(img.astype(np.float32) * alpha + beta, 0, 255).astype(np.uint8)
        if np.random.rand() < 0.25:
            k = int(np.random.choice([3, 5]))
            img = cv2.GaussianBlur(img, (k, 1), 0)
        return img

    def __getitem__(self, idx):
        p, label = self.items[idx]
        img = cv2.imread(p, cv2.IMREAD_GRAYSCALE)
        if img is None:
            img = np.zeros((64, 128), dtype=np.uint8)
        if self.augment:
            img = self._augment(img)
        h, w = img.shape[:2]
        new_h = 64
        new_w = max(16, min(512, int(round(w * (new_h / max(1, h))))))
        img = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_CUBIC)
        tensor = torch.from_numpy(img).float().unsqueeze(0) / 255.0
        tensor = (tensor - 0.5) / 0.5
        return tensor, label


def collate_fn(batch):
    tensors, labels = zip(*batch)
    max_w = max(t.shape[2] for t in tensors)
    padded = torch.zeros(len(tensors), 1, 64, max_w, dtype=torch.float32)
    for i, t in enumerate(tensors):
        padded[i, :, :, : t.shape[2]] = t
    return padded, list(labels)


def build_balanced_sampler(dataset: BalancedCropDataset) -> WeightedRandomSampler:
    short_idx = [i for i, (_, lb) in enumerate(dataset.items) if len(lb) <= 4]
    long_idx = [i for i, (_, lb) in enumerate(dataset.items) if len(lb) >= 5]
    n_short = max(1, len(short_idx))
    n_long = max(1, len(long_idx))
    weights = []
    for _, lb in dataset.items:
        weights.append((1.0 / n_short) if len(lb) <= 4 else (1.0 / n_long))
    return WeightedRandomSampler(weights, num_samples=len(dataset), replacement=True)


def evaluate_dual(model, converter, loader, device):
    model.eval()
    short_ok = short_tot = 0
    long_ok = long_tot = 0
    with torch.no_grad():
        for imgs, labels in loader:
            imgs = imgs.to(device)
            text_for_pred = torch.LongTensor(imgs.size(0), 26).fill_(0).to(device)
            preds = model(imgs, text_for_pred)
            _, preds_index = preds.max(2)
            preds_np = preds_index.cpu().numpy()
            chars = converter.character
            for seq, gt in zip(preds_np, labels):
                out_ch = []
                prev = 0
                for idx in seq:
                    if idx != 0 and idx != prev and idx < len(chars):
                        out_ch.append(chars[idx])
                    prev = idx
                pred = "".join(out_ch).strip()
                gt_s = gt.strip()
                if len(gt_s) <= 4:
                    short_tot += 1
                    if pred == gt_s:
                        short_ok += 1
                else:
                    long_tot += 1
                    if pred == gt_s:
                        long_ok += 1

    s_acc = (short_ok / short_tot) if short_tot > 0 else 0.0
    l_acc = (long_ok / long_tot) if long_tot > 0 else 0.0
    tot = short_tot + long_tot
    all_acc = ((short_ok + long_ok) / tot) if tot > 0 else 0.0
    if short_tot > 0 and long_tot > 0:
        bal_score = 0.5 * s_acc + 0.5 * l_acc
    else:
        bal_score = all_acc
    return bal_score, all_acc, s_acc, l_acc, short_ok, short_tot, long_ok, long_tot


def set_cnn_trainable(model, trainable: bool):
    feat = getattr(model, "FeatureExtraction", None)
    if feat is not None:
        for p in feat.parameters():
            p.requires_grad = trainable


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    t_start = time.time()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    reader = easyocr.Reader(["vi", "en"], gpu=torch.cuda.is_available(), quantize=False)
    model = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
    if os.path.exists(BASE_MODEL):
        model.load_state_dict(torch.load(BASE_MODEL, map_location=device, weights_only=True))
        print(f"[INIT] Khoi tao tu checkpoint: {BASE_MODEL}")
    model = model.to(device)
    converter = reader.converter
    valid_chars = set(reader.character)

    train_ds = BalancedCropDataset(os.path.join(DATA_DIR, "gt_train.txt"), valid_chars, augment=True)
    val_ds = BalancedCropDataset(os.path.join(DATA_DIR, "gt_val.txt"), valid_chars, augment=False)
    print(f"[DATA] train={len(train_ds)}, val={len(val_ds)}")

    sampler = build_balanced_sampler(train_ds)
    train_loader = DataLoader(train_ds, batch_size=32, sampler=sampler, num_workers=2, collate_fn=collate_fn)
    val_loader = DataLoader(val_ds, batch_size=32, shuffle=False, num_workers=2, collate_fn=collate_fn)

    criterion = nn.CTCLoss(zero_infinity=True).to(device)
    set_cnn_trainable(model, False)
    optimizer = torch.optim.AdamW(filter(lambda p: p.requires_grad, model.parameters()), lr=1e-4, weight_decay=1e-4)
    scaler = torch.amp.GradScaler("cuda", enabled=(device.type == "cuda"))

    best_score, all0, s0, l0, sok0, st0, lok0, lt0 = evaluate_dual(model, converter, val_loader, device)
    print(f"[EPOCH 0] bal={best_score:.2%} | all={all0:.2%} | short={s0:.2%} ({sok0}/{st0}) | long={l0:.2%} ({lok0}/{lt0})")
    torch.save(model.state_dict(), OUT_MODEL)

    no_improve = 0
    epoch = 0
    unfrozen = False
    while (time.time() - t_start) < MAX_SECONDS:
        epoch += 1
        if not unfrozen and epoch > FREEZE_CNN_EPOCHS:
            unfrozen = True
            set_cnn_trainable(model, True)
            optimizer = torch.optim.AdamW(model.parameters(), lr=3e-5, weight_decay=1e-4)
            print(f"[Epoch {epoch:03d}] Mo khoa CNN FeatureExtraction voi lr=3e-5")

        model.train()
        total_loss = 0.0
        steps = 0
        for imgs, labels in train_loader:
            if (time.time() - t_start) >= MAX_SECONDS:
                break
            imgs = imgs.to(device)
            text, length = converter.encode(labels, batch_max_length=48)
            text = text.to(device)
            length = length.to(device)
            batch_size = imgs.size(0)
            optimizer.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", enabled=(device.type == "cuda")):
                preds = model(imgs, text)
                preds_size = torch.IntTensor([preds.size(1)] * batch_size).to(device)
                preds_log = preds.float().log_softmax(2).permute(1, 0, 2)
                loss = criterion(preds_log, text, preds_size, length)
            scaler.scale(loss).backward()
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            scaler.step(optimizer)
            scaler.update()
            total_loss += float(loss.item())
            steps += 1

        bal, all_a, s_a, l_a, sok, st, lok, lt = evaluate_dual(model, converter, val_loader, device)
        elapsed = int(time.time() - t_start)
        avg_loss = total_loss / max(1, steps)
        mark = ""
        if bal > best_score:
            best_score = bal
            no_improve = 0
            torch.save(model.state_dict(), OUT_MODEL)
            mark = " *SAVED*"
        else:
            no_improve += 1

        print(
            f"[Epoch {epoch:03d} | {elapsed:4d}s] loss={avg_loss:.4f} | bal={bal:.2%} | "
            f"short={s_a:.2%} ({sok}/{st}) | long={l_a:.2%} ({lok}/{lt}){mark}",
            flush=True,
        )
        if no_improve >= PATIENCE:
            print(f"[EARLY STOP] {PATIENCE} epoch lien tiep khong cai thien bal_score.")
            break

    print(f"[DONE] Best bal_score={best_score:.2%} -> {OUT_MODEL}")


if __name__ == "__main__":
    main()
