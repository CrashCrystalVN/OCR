"""
Phase 2 fix: retrain tu scratch tren 2200 mau voi augmentation.
- LR cao hon (1e-4) de thoat local minimum
- Khong dung ReduceLROnPlateau - giu LR on dinh trong epoch dau
- Luu checkpoint rieng phase2_best.pth, KHONG ghi de phase1
- Dung khi val >= 80% hoac sau 200 epochs
"""
import os, sys, time, random, cv2, numpy as np
import torch, torch.nn as nn
from torch.utils.data import Dataset, DataLoader
import easyocr

DATA_DIR   = os.path.join(os.getcwd(), "training_easyocr")
CROPS_DIR  = os.path.join(DATA_DIR, "crops")
PHASE1_CKP = os.path.join(DATA_DIR, "latin_g2_phase1.pth")   # ban sao phase 1
OUT_MODEL  = os.path.join(DATA_DIR, "latin_g2_finetuned.pth") # output cuoi
PHASE2_BEST= os.path.join(DATA_DIR, "latin_g2_phase2_best.pth")
LOG_FILE   = os.path.join(DATA_DIR, "train_phase2.log")
TARGET_ACC = 0.80
BATCH_SIZE = 32
MAX_EPOCHS = 200


def augment_crop(img_bgr):
    rng = random.random
    if rng() < 0.45:
        k = random.choice([3, 5, 7])
        img_bgr = cv2.GaussianBlur(img_bgr, (k, k), 0)
    if rng() < 0.30:
        h, w = img_bgr.shape[:2]
        cx, cy = random.randint(0, w-1), random.randint(0, h-1)
        r = random.randint(h//4, max(h//2, 10))
        mask = np.zeros((h, w), dtype=np.float32)
        cv2.circle(mask, (cx, cy), r, 1.0, -1)
        mask = cv2.GaussianBlur(mask, (0, 0), max(1, r//2))
        s = random.uniform(0.4, 0.9)
        for c in range(img_bgr.shape[2]):
            img_bgr[:,:,c] = np.clip(img_bgr[:,:,c].astype(np.float32)+mask*255*s,0,255).astype(np.uint8)
    if rng() < 0.40:
        h, w = img_bgr.shape[:2]
        for _ in range(random.randint(1, 2)):
            rw = random.randint(w//6, w//2); rh = random.randint(max(2,h//5), max(3,h//2))
            rx = random.randint(0, max(1,w-rw)); ry = random.randint(0, max(1,h-rh))
            color = random.choice([(0,100,0),(20,20,20),(200,200,200)])
            img_bgr[ry:ry+rh, rx:rx+rw] = color
    if rng() < 0.35:
        beta = random.uniform(-60, 60); alpha = random.uniform(0.7, 1.4)
        img_bgr = np.clip(img_bgr.astype(np.float32)*alpha+beta, 0, 255).astype(np.uint8)
    if rng() < 0.35:
        h, w = img_bgr.shape[:2]
        dx = random.randint(-w//8, w//8); dy = random.randint(-h//6, h//6)
        src = np.float32([[0,0],[w,0],[w,h],[0,h]])
        dst = np.float32([[max(0,dx),max(0,dy)],[min(w,w+dx),max(0,-dy)],
                          [min(w,w-dx),min(h,h-dy)],[max(0,-dx),min(h,h+dy)]])
        M = cv2.getPerspectiveTransform(src, dst)
        img_bgr = cv2.warpPerspective(img_bgr, M, (w, h), borderMode=cv2.BORDER_REPLICATE)
    if rng() < 0.25:
        noise = np.random.randint(-20, 20, img_bgr.shape, dtype=np.int16)
        img_bgr = np.clip(img_bgr.astype(np.int16)+noise, 0, 255).astype(np.uint8)
    return img_bgr


class RealCropDataset(Dataset):
    def __init__(self, gt_file, valid_chars, augment=False):
        self.items = []; self.augment = augment
        with open(gt_file, "r", encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t", 1)
                if len(parts) != 2: continue
                fn, label = parts
                label = "".join(c for c in label if c in valid_chars)
                if len(label) < 1: continue
                p = os.path.join(CROPS_DIR, fn)
                if os.path.exists(p): self.items.append((p, label))
    def __len__(self): return len(self.items)
    def __getitem__(self, idx):
        p, label = self.items[idx]
        img = cv2.imread(p)
        if img is None: img = np.zeros((64,128,3), dtype=np.uint8)
        if self.augment: img = augment_crop(img)
        img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        h, w = img.shape[:2]
        nw = max(16, min(512, int(round(w*64/max(1,h)))))
        img = cv2.resize(img, (nw, 64), interpolation=cv2.INTER_CUBIC)
        t = torch.from_numpy(img).float().unsqueeze(0)/255.0
        return (t-0.5)/0.5, label


def collate_fn(batch):
    tensors, labels = zip(*batch)
    max_w = max(t.shape[2] for t in tensors)
    padded = torch.zeros(len(tensors),1,64,max_w)
    for i,t in enumerate(tensors): padded[i,:,:,:t.shape[2]] = t
    return padded, list(labels)


def ctc_decode(preds_index_np, chars):
    out = []
    for seq in preds_index_np:
        ch=[]; prev=0
        for idx in seq:
            if idx!=0 and idx!=prev and idx<len(chars): ch.append(chars[idx])
            prev=idx
        out.append("".join(ch))
    return out


def evaluate(model, chars, loader, device):
    model.eval(); c=t=0
    with torch.no_grad():
        for imgs, labels in loader:
            imgs = imgs.to(device)
            dummy = torch.zeros(imgs.size(0),48,dtype=torch.long).to(device)
            preds = model(imgs, dummy)
            _,idx = preds.max(2)
            preds_str = ctc_decode(idx.cpu().numpy(), chars)
            for p,g in zip(preds_str, labels):
                if p.strip()==g.strip(): c+=1
                t+=1
    return (c/t if t>0 else 0.0), c, t


def main():
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    logf = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
    def log(msg):
        print(msg, flush=True); logf.write(msg+"\n")

    log(f"\n=== PHASE-2 RESTART === Device={device} | Target={TARGET_ACC:.0%} | MaxEpoch={MAX_EPOCHS}")

    reader = easyocr.Reader(["vi","en"], gpu=(device.type=="cuda"))
    model = reader.recognizer.module if hasattr(reader.recognizer,"module") else reader.recognizer

    # Dung phase1 backup neu co, neu khong thi dung weight goc
    if os.path.exists(PHASE1_CKP):
        sd = torch.load(PHASE1_CKP, map_location=device, weights_only=True)
        # Strip DataParallel "module." prefix if present
        if any(k.startswith("module.") for k in sd):
            sd = {k[len("module."):]: v for k, v in sd.items()}
        model.load_state_dict(sd)
        log(f"[OK] Loaded phase1 backup: {PHASE1_CKP}")
    else:
        log("[INFO] Khong co phase1 backup, dung weight EasyOCR goc (tieng viet)")

    model = model.to(device)
    chars = reader.character
    valid_chars = set(chars)

    train_ds = RealCropDataset(os.path.join(DATA_DIR,"gt_train.txt"), valid_chars, augment=True)
    val_ds   = RealCropDataset(os.path.join(DATA_DIR,"gt_val.txt"),   valid_chars, augment=False)
    log(f"[DATA] train={len(train_ds)}, val={len(val_ds)}")

    train_loader = DataLoader(train_ds, batch_size=BATCH_SIZE, shuffle=True,
                              num_workers=2, collate_fn=collate_fn, drop_last=False)
    val_loader   = DataLoader(val_ds,   batch_size=BATCH_SIZE, shuffle=False,
                              num_workers=2, collate_fn=collate_fn)

    criterion = nn.CTCLoss(zero_infinity=True).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-4, weight_decay=1e-4)
    # Cosine annealing: giu LR on dinh roi giam dan
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=MAX_EPOCHS, eta_min=1e-6)
    scaler = torch.amp.GradScaler("cuda", enabled=(device.type=="cuda"))

    best_acc, bc, bt = evaluate(model, chars, val_loader, device)
    log(f"[Baseline] Val={best_acc:.2%} ({bc}/{bt})")
    if best_acc >= TARGET_ACC:
        log("[DONE] Da dat muc tieu ngay tu baseline!"); return

    t_start = time.time()
    for epoch in range(1, MAX_EPOCHS+1):
        model.train()
        total_loss = steps = 0
        for imgs, labels in train_loader:
            imgs = imgs.to(device)
            text, length = reader.converter.encode(labels, batch_max_length=48)
            text = text.to(device); length = length.to(device)
            optimizer.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", enabled=(device.type=="cuda")):
                preds = model(imgs, text)
                preds_size = torch.IntTensor([preds.size(1)]*imgs.size(0)).to(device)
                preds_log = preds.float().log_softmax(2).permute(1,0,2)
                loss = criterion(preds_log, text, preds_size, length)
            scaler.scale(loss).backward()
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            scaler.step(optimizer); scaler.update()
            total_loss += float(loss.item()); steps += 1
        scheduler.step()

        acc, corr, tot = evaluate(model, chars, val_loader, device)
        elapsed = int(time.time()-t_start)
        avg_loss = total_loss/max(1,steps)
        mark = ""
        if acc > best_acc:
            best_acc = acc
            torch.save(model.state_dict(), PHASE2_BEST)
            # Dong thoi cap nhat OUT_MODEL de app su dung
            torch.save(model.state_dict(), OUT_MODEL)
            mark = " *SAVED*"
        if epoch%5==0 or mark or acc>=TARGET_ACC:
            lr = optimizer.param_groups[0]["lr"]
            log(f"[Epoch {epoch:03d}|{elapsed}s] loss={avg_loss:.4f} val={acc:.2%}({corr}/{tot}) lr={lr:.2e}{mark}")
        if acc >= TARGET_ACC:
            log(f"\n[DONE] Dat muc tieu {TARGET_ACC:.0%}! Best={best_acc:.2%} sau {epoch} epochs ({elapsed}s)")
            break
    else:
        log(f"\n[END] Het {MAX_EPOCHS} epochs. Best val = {best_acc:.2%}")

    logf.close()


if __name__ == "__main__":
    main()
