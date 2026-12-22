import os
import sys
import json
import time
import difflib
import unicodedata
import cv2
import torch
import torch.nn as nn
from torch.utils.data import Dataset, DataLoader

sys.path.insert(0, os.getcwd())
import easyocr

DATA_DIR = os.path.join(os.getcwd(), "training_easyocr")
CROPS_DIR = os.path.join(DATA_DIR, "crops")
CKP_PATH = os.path.join(DATA_DIR, "latin_g2_finetuned.pth")
LABELS_4G = os.path.join(DATA_DIR, "4groups", "labels_gemma4.json")


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.split())


class CleanCropDataset(Dataset):
    def __init__(self, items, valid_chars):
        self.items = []
        for p, lbl in items:
            lbl = "".join(c for c in lbl if c in valid_chars)
            if len(lbl) >= 2 and os.path.exists(p):
                self.items.append((p, lbl))

    def __len__(self):
        return len(self.items)

    def __getitem__(self, idx):
        p, lbl = self.items[idx]
        img = cv2.imread(p, cv2.IMREAD_GRAYSCALE)
        if img is None:
            img = cv2.UMat(64, 128, cv2.CV_8UC1).get()
        h, w = img.shape[:2]
        nw = max(16, min(512, int(round(w * 64 / max(1, h)))))
        img = cv2.resize(img, (nw, 64), interpolation=cv2.INTER_CUBIC)
        t = torch.from_numpy(img).float().unsqueeze(0) / 255.0
        return (t - 0.5) / 0.5, lbl


def collate_fn(batch):
    tensors, labels = zip(*batch)
    max_w = max(t.shape[2] for t in tensors)
    padded = torch.zeros(len(tensors), 1, 64, max_w, dtype=torch.float32)
    for i, t in enumerate(tensors):
        padded[i, :, :, : t.shape[2]] = t
    return padded, list(labels)


def eval_4groups(reader, items_4g):
    by_group = {}
    for it in items_4g:
        g = it["group"]
        by_group.setdefault(g, {"ok": 0, "tot": 0})
        img = cv2.imread(it["path"])
        if img is None:
            continue
        res = reader.readtext(img, detail=0, paragraph=True)
        ocr_txt = norm(" ".join(res))
        gt_title = norm(it["title"])
        words = [w for w in gt_title.split() if len(w) >= 2]
        hit_words = sum(1 for w in words if w in ocr_txt)
        sim = difflib.SequenceMatcher(None, gt_title, ocr_txt).ratio()
        matched = (hit_words >= max(1, len(words) // 2)) or (sim >= 0.50)
        by_group[g]["tot"] += 1
        if matched:
            by_group[g]["ok"] += 1
    return {g: (st["ok"] / st["tot"] * 100 if st["tot"] else 0.0, st["ok"], st["tot"]) for g, st in by_group.items()}


def main():
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    reader = easyocr.Reader(["vi", "en"], gpu=(device.type == "cuda"))
    model = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
    if os.path.exists(CKP_PATH):
        model.load_state_dict(torch.load(CKP_PATH, map_location=device, weights_only=True))
    model = model.to(device)
    valid_chars = set(reader.character)

    with open(LABELS_4G, encoding="utf-8") as f:
        items_4g = [r for r in json.load(f) if r.get("ok") and r.get("title")]

    train_items = []
    with open(os.path.join(DATA_DIR, "gt_train.txt"), encoding="utf-8") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t", 1)
            if len(parts) == 2:
                train_items.append((os.path.join(CROPS_DIR, parts[0]), parts[1]))

    ds = CleanCropDataset(train_items, valid_chars)
    loader = DataLoader(ds, batch_size=32, shuffle=True, num_workers=2, collate_fn=collate_fn)
    criterion = nn.CTCLoss(zero_infinity=True).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=3e-5, weight_decay=1e-4)
    scaler = torch.amp.GradScaler("cuda", enabled=(device.type == "cuda"))

    print(f"[TRAIN] Bat dau fine-tune nhe 8 epochs tren {len(ds)} mau anh that...")
    for epoch in range(1, 9):
        model.train()
        tot_loss = 0.0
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
        print(f"  Epoch {epoch}/8 | loss={tot_loss / max(1, len(loader)):.4f}", flush=True)

    torch.save(model.state_dict(), CKP_PATH)
    stats = eval_4groups(reader, items_4g)
    print("=== KET QUA SAU TRAIN TIEP ===")
    for g, (acc, ok, tot) in stats.items():
        print(f"  {g:12s}: {acc:5.1f}% ({ok}/{tot})")


if __name__ == "__main__":
    main()
