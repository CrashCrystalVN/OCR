"""
Huấn luyện mạng phân loại bìa sách trực tiếp MobileNetV3-Small (CoverCNN):
- Dự đoán đồng thời 2 nhánh:
  1) grade_idx: 0=Lớp 10, 1=Lớp 11, 2=Lớp 12, 3=Khác
  2) group_idx: 0=Tự nhiên, 1=Xã hội, 2=Khác & Truyện
- Dữ liệu: seed_covers/manifest.json (188 bìa chuẩn) + Data Augmentation mô phỏng băng tải
  (xoay 0/90/180/270, nghiêng +-18 độ, lóa sáng, mờ chuyển động, cắt mép).
"""
import json
import os
import random
import time
import cv2
import numpy as np
import torch
import torch.nn as nn
from torch.utils.data import Dataset, DataLoader
from torchvision.models import mobilenet_v3_small, MobileNet_V3_Small_Weights

MANIFEST_PATH = os.path.join(os.getcwd(), "seed_covers", "manifest.json")
OUT_PATH = os.path.join(os.getcwd(), "training_easyocr", "cover_mobilenetv3.pth")


class CoverCNNModel(nn.Module):
    def __init__(self, pretrained: bool = True):
        super().__init__()
        weights = MobileNet_V3_Small_Weights.DEFAULT if pretrained else None
        backbone = mobilenet_v3_small(weights=weights)
        in_feat = backbone.classifier[0].in_features
        backbone.classifier = nn.Identity()
        self.backbone = backbone
        self.shared = nn.Sequential(
            nn.Linear(in_feat, 256),
            nn.Hardswish(),
            nn.Dropout(0.25),
        )
        self.head_grade = nn.Linear(256, 4)
        self.head_group = nn.Linear(256, 3)

    def forward(self, x):
        f = self.shared(self.backbone(x))
        return self.head_grade(f), self.head_group(f)


def augment_conveyor_bgr(img: np.ndarray, is_train: bool = True) -> np.ndarray:
    h, w = img.shape[:2]
    if is_train:
        # 1. Xoay 0/90/180/270 ngẫu nhiên giống sách đặt trên băng tải
        rot = random.choice([None, cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_180, cv2.ROTATE_90_COUNTERCLOCKWISE])
        if rot is not None:
            img = cv2.rotate(img, rot)
            h, w = img.shape[:2]

        # 2. Cắt giữ một phần 60-90% mép bìa mô phỏng sách mới thò vào vùng chụp
        if random.random() < 0.30 and h >= 60 and w >= 60:
            frac_h = random.uniform(0.62, 0.92)
            frac_w = random.uniform(0.62, 0.92)
            nh, nw = max(32, int(h * frac_h)), max(32, int(w * frac_w))
            y0 = random.choice([0, max(0, h - nh), random.randint(0, max(0, h - nh))])
            x0 = random.choice([0, max(0, w - nw), random.randint(0, max(0, w - nw))])
            img = img[y0:y0 + nh, x0:x0 + nw]
            h, w = img.shape[:2]

        # 3. Đặt bìa lệch mép lên nền băng tải xanh lá đậm (giống camera thực tế)
        if random.random() < 0.35:
            bg_h, bg_w = max(240, int(h * random.uniform(1.15, 1.65))), max(240, int(w * random.uniform(1.15, 1.65)))
            bg_col = (random.randint(18, 45), random.randint(70, 110), random.randint(8, 30))
            canvas = np.full((bg_h, bg_w, 3), bg_col, dtype=np.uint8)
            nh, nw = min(h, int(bg_h * random.uniform(0.58, 0.88))), min(w, int(bg_w * random.uniform(0.58, 0.88)))
            sub = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)
            py = random.randint(0, max(0, bg_h - nh))
            px = random.randint(0, max(0, bg_w - nw))
            canvas[py:py + nh, px:px + nw] = sub
            img = canvas
            h, w = img.shape[:2]

        # 4. Nghiêng +-18 độ + crop nhẹ
        if random.random() < 0.7:
            ang = random.uniform(-18.0, 18.0)
            sc = random.uniform(0.86, 1.04)
            M = cv2.getRotationMatrix2D((w * 0.5, h * 0.5), ang, sc)
            img = cv2.warpAffine(img, M, (w, h), borderMode=cv2.BORDER_REPLICATE)

        # 5. Thêm vệt lóa sáng giả lập bìa bóng dưới đèn
        if random.random() < 0.45:
            gx = random.randint(int(w * 0.15), int(w * 0.85))
            gy = random.randint(int(h * 0.15), int(h * 0.85))
            rw = random.randint(max(12, int(w * 0.12)), max(20, int(w * 0.35)))
            rh = random.randint(max(12, int(h * 0.08)), max(20, int(h * 0.25)))
            mask = np.zeros((h, w), dtype=np.float32)
            cv2.ellipse(mask, (gx, gy), (rw, rh), random.uniform(0, 180), 0, 360, 1.0, -1)
            mask = cv2.GaussianBlur(mask, (31, 31), 0)[..., None]
            intensity = random.uniform(90.0, 175.0)
            img = np.clip(img.astype(np.float32) + mask * intensity, 0, 255).astype(np.uint8)

        # 6. Thay đổi sáng/tương phản & motion blur theo chiều chạy băng tải
        if random.random() < 0.6:
            alpha = random.uniform(0.75, 1.25)
            beta = random.uniform(-25.0, 25.0)
            img = np.clip(img.astype(np.float32) * alpha + beta, 0, 255).astype(np.uint8)
        if random.random() < 0.40:
            k = random.choice([3, 5, 7])
            ksize = (k, 1) if random.random() < 0.5 else (1, k)
            img = cv2.GaussianBlur(img, ksize, 0)

    resized = cv2.resize(img, (192, 192), interpolation=cv2.INTER_AREA)
    return resized


def bgr_to_tensor(img_192: np.ndarray) -> torch.Tensor:
    rgb = cv2.cvtColor(img_192, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    normed = (rgb - mean) / std
    return torch.from_numpy(normed.transpose(2, 0, 1))


class CoverDataset(Dataset):
    def __init__(self, items, repeats: int = 16, is_train: bool = True):
        self.samples = []
        for it in items:
            im = cv2.imread(it["path"])
            if im is None:
                continue
            self.samples.append((im, int(it["grade_idx"]), int(it["group_idx"])))
        self.repeats = repeats if is_train else 1
        self.is_train = is_train

    def __len__(self):
        return len(self.samples) * self.repeats

    def __getitem__(self, idx):
        im, gr, gp = self.samples[idx % len(self.samples)]
        aug = augment_conveyor_bgr(im, is_train=self.is_train)
        return bgr_to_tensor(aug), torch.tensor(gr, dtype=torch.long), torch.tensor(gp, dtype=torch.long)


def main():
    t0 = time.time()
    with open(MANIFEST_PATH, encoding="utf-8") as f:
        items = json.load(f)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    train_ds = CoverDataset(items, repeats=16, is_train=True)
    val_ds = CoverDataset(items, repeats=1, is_train=False)
    val_aug_ds = CoverDataset(items, repeats=2, is_train=True)
    train_loader = DataLoader(train_ds, batch_size=32, shuffle=True, num_workers=0)
    val_loader = DataLoader(val_ds, batch_size=32, shuffle=False, num_workers=0)
    val_aug_loader = DataLoader(val_aug_ds, batch_size=32, shuffle=False, num_workers=0)

    warm = os.path.exists(OUT_PATH)
    model = CoverCNNModel(pretrained=not warm).to(device)
    if warm:
        try:
            ck = torch.load(OUT_PATH, map_location=device, weights_only=True)
            model.load_state_dict(ck.get("state_dict", ck))
            print(f"[INIT] Warm-start tu {OUT_PATH}")
        except Exception as exc:
            print(f"[WARN] Không thể warm-start từ {OUT_PATH}: {exc}")
    crit = nn.CrossEntropyLoss(label_smoothing=0.05)
    opt = torch.optim.AdamW(model.parameters(), lr=2e-4 if warm else 3e-4, weight_decay=1e-4)
    n_epochs = 12 if warm else 18
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=n_epochs)

    best_score = 0.0
    for ep in range(1, n_epochs + 1):
        model.train()
        tot_loss = 0.0
        for x, yg, ym in train_loader:
            x, yg, ym = x.to(device), yg.to(device), ym.to(device)
            opt.zero_grad(set_to_none=True)
            og, om = model(x)
            loss = crit(og, yg) + crit(om, ym)
            loss.backward()
            opt.step()
            tot_loss += float(loss.item())
        sched.step()

        model.eval()
        def _eval(ldr):
            g_ok = m_ok = n_tot = 0
            with torch.no_grad():
                for x, yg, ym in ldr:
                    x, yg, ym = x.to(device), yg.to(device), ym.to(device)
                    og, om = model(x)
                    g_ok += int((og.argmax(1) == yg).sum().item())
                    m_ok += int((om.argmax(1) == ym).sum().item())
                    n_tot += x.size(0)
            return g_ok / max(1, n_tot), m_ok / max(1, n_tot)

        ga, ma = _eval(val_loader)
        ga_a, ma_a = _eval(val_aug_loader)
        sc = 0.2 * (ga + ma) + 0.3 * (ga_a + ma_a)
        mark = ""
        if sc >= best_score:
            best_score = sc
            torch.save({"state_dict": model.state_dict(), "grade_acc": ga, "group_acc": ma, "aug_grade_acc": ga_a, "aug_group_acc": ma_a}, OUT_PATH)
            mark = " *SAVED*"
        print(f"[Ep {ep:02d}] loss={tot_loss/max(1,len(train_loader)):.4f} | clean={ga:.1%}/{ma:.1%} | bg_aug={ga_a:.1%}/{ma_a:.1%}{mark}", flush=True)

    print(f"[DONE] CoverCNN train {time.time()-t0:.1f}s | Best={best_score:.1%} -> {OUT_PATH}")


if __name__ == "__main__":
    main()
