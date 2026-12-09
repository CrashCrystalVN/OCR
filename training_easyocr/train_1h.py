import os
import sys
import time
import cv2
import numpy as np
import torch
import torch.nn as nn
from torch.utils.data import Dataset, DataLoader
import easyocr

DATA_DIR = os.path.join(os.getcwd(), "training_easyocr")
CROPS_DIR = os.path.join(DATA_DIR, "crops")
OUT_MODEL = os.path.join(DATA_DIR, "latin_g2_finetuned.pth")
MAX_SECONDS = 3600  # 1 tieng


class RealCropDataset(Dataset):
    def __init__(self, gt_file: str, valid_chars: set[str]):
        self.items = []
        with open(gt_file, "r", encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t", 1)
                if len(parts) != 2:
                    continue
                fn, label = parts
                label = "".join(c for c in label if c in valid_chars)
                if len(label) < 1:
                    continue
                p = os.path.join(CROPS_DIR, fn)
                if os.path.exists(p):
                    self.items.append((p, label))

    def __len__(self):
        return len(self.items)

    def __getitem__(self, idx):
        p, label = self.items[idx]
        img = cv2.imread(p, cv2.IMREAD_GRAYSCALE)
        if img is None:
            img = np.zeros((64, 128), dtype=np.uint8)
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


def evaluate(model, converter, loader, device):
    model.eval()
    correct = 0
    total = 0
    with torch.no_grad():
        for imgs, labels in loader:
            imgs = imgs.to(device)
            text_for_pred = torch.LongTensor(imgs.size(0), 26).fill_(0).to(device)
            preds = model(imgs, text_for_pred)
            _, preds_index = preds.max(2)
            preds_np = preds_index.cpu().numpy()
            chars = converter.character
            preds_str = []
            for seq in preds_np:
                out_ch = []
                prev = 0
                for idx in seq:
                    if idx != 0 and idx != prev and idx < len(chars):
                        out_ch.append(chars[idx])
                    prev = idx
                preds_str.append("".join(out_ch))
            for pred, gt in zip(preds_str, labels):
                if pred.strip() == gt.strip():
                    correct += 1
                total += 1
    return (correct / total) if total > 0 else 0.0, correct, total


def main():
    t_start = time.time()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"[TRAIN] Device: {device} | Budget: {MAX_SECONDS}s (1 tieng)")

    reader = easyocr.Reader(["vi", "en"], gpu=torch.cuda.is_available())
    model = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
    model = model.to(device)
    converter = reader.converter
    valid_chars = set(reader.character)

    train_ds = RealCropDataset(os.path.join(DATA_DIR, "gt_train.txt"), valid_chars)
    val_ds = RealCropDataset(os.path.join(DATA_DIR, "gt_val.txt"), valid_chars)
    print(f"[TRAIN] Dataset: train={len(train_ds)}, val={len(val_ds)}")

    train_loader = DataLoader(train_ds, batch_size=32, shuffle=True, num_workers=2, collate_fn=collate_fn, drop_last=False)
    val_loader = DataLoader(val_ds, batch_size=32, shuffle=False, num_workers=2, collate_fn=collate_fn)

    criterion = nn.CTCLoss(zero_infinity=True).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-4, weight_decay=1e-4)
    scaler = torch.amp.GradScaler("cuda", enabled=(device.type == "cuda"))

    best_acc, c0, tot0 = evaluate(model, converter, val_loader, device)
    print(f"[EPOCH 0 - Baseline] Val Exact-Match: {best_acc:.2%} ({c0}/{tot0})")
    torch.save(model.state_dict(), OUT_MODEL)

    epoch = 0
    while (time.time() - t_start) < MAX_SECONDS:
        epoch += 1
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

        acc, corr, tot = evaluate(model, converter, val_loader, device)
        elapsed = int(time.time() - t_start)
        avg_loss = total_loss / max(1, steps)
        mark = ""
        if acc >= best_acc:
            best_acc = acc
            torch.save(model.state_dict(), OUT_MODEL)
            mark = " *SAVED*"
        if epoch % 5 == 0 or mark or (time.time() - t_start) >= MAX_SECONDS:
            print(f"[Epoch {epoch:03d} | {elapsed:4d}s/{MAX_SECONDS}s] loss={avg_loss:.4f} | val={acc:.2%} ({corr}/{tot}){mark}", flush=True)

    print(f"[DONE] Hoan tat train {int(time.time() - t_start)}s | Best Val Exact-Match: {best_acc:.2%} | Model: {OUT_MODEL}")


if __name__ == "__main__":
    main()
