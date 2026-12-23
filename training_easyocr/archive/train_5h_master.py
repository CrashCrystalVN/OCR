"""
Pipeline tự huấn luyện (v2 - Sạch & Kiểm định Thực tế) cho BookSortAI:
- Giai đoạn 1 (~3 giờ = 10,800s):
  + Lọc dữ liệu sạch tiếng Việt/SGK (loại nhãn tiếng Anh lỗi hoa thường), kết hợp crop đa nguồn
    + sinh 2,400 ảnh chữ tiếng Việt & huy hiệu số lớp (10/11/12) giả lập camera băng tải.
  + Kiểm định trực tiếp trên ảnh thật (64 ảnh scans/ + 25 SGK + 240 Val huy hiệu/tiếng Việt).
- Giai đoạn 2 (~1.5 giờ = 5,400s):
  + Mở rộng CoverCNN lên 3 nhánh (Mode 1 khối lớp + Mode 2 nhóm môn + Mode 5 14 môn học).
  + Bổ sung dữ liệu ảnh thật từ DB + Google Books + seed_covers, train chống nền băng tải xanh/mờ/cắt mép.
"""
import difflib
import glob
import json
import os
import random
import re
import shutil
import sqlite3
import sys
import time
import unicodedata

import cv2
import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFont

try:
    import torch
    import torch.nn as nn
    from torch.utils.data import DataLoader, Dataset, WeightedRandomSampler
    from torchvision.models import MobileNet_V3_Small_Weights, mobilenet_v3_small
    _HAS_TORCH = True
except ImportError:
    torch = None
    _HAS_TORCH = False

    class _DummyNN:
        class Module:
            pass
    nn = _DummyNN()
    DataLoader = Dataset = WeightedRandomSampler = object
    MobileNet_V3_Small_Weights = None
    mobilenet_v3_small = None

sys.path.insert(0, os.getcwd())
from booksort.ocr import core as core
try:
    import easyocr
except ImportError:
    easyocr = None
try:
    from training_easyocr.train_cover_cnn import augment_conveyor_bgr, bgr_to_tensor
except ImportError:
    def augment_conveyor_bgr(img, *a, **k):
        return img

    def bgr_to_tensor(img):
        return img

TOTAL_BUDGET_S = 14400  # 4.0 giờ còn lại
PHASE1_BUDGET_S = 7200   # 2.0 giờ cho EasyOCR (tinh chỉnh nhẹ chống tụt ảnh thật)
PHASE2_BUDGET_S = 7200   # 2.0 giờ cho CoverCNN 3-head (Mode 1/2/5)

DATA_DIR = os.path.join(os.getcwd(), "training_easyocr")
CROPS_DIR = os.path.join(DATA_DIR, "crops")
RUN_DIR = os.path.join(DATA_DIR, "runs", "5h_master_v3")
SYN_TRAIN_DIR = os.path.join(RUN_DIR, "syn_train")
SYN_VAL_DIR = os.path.join(RUN_DIR, "syn_val")
EXTRA_CROPS_DIR = os.path.join(DATA_DIR, "runs", "5h_master", "extra_crops")
EXTRA_GT_PATH = os.path.join(DATA_DIR, "runs", "5h_master", "gt_extra.txt")

OCR_BASE = os.path.join(DATA_DIR, "latin_g2_finetuned.pth")
OCR_BACKUP = os.path.join(DATA_DIR, "backups_before_5h", "latin_g2_finetuned.pth")
OCR_BEST_V2 = os.path.join(RUN_DIR, "latin_g2_5h_v2_best.pth")

CNN_BASE = os.path.join(DATA_DIR, "cover_mobilenetv3.pth")
CNN_BEST_V2 = os.path.join(RUN_DIR, "cover_mobilenetv3_5h_v2_best.pth")

SUBJECT_LABELS = list(core.SUBJECT_MODE_CHOICES) + [core.SUBJECT_MODE_PASS_OTHER]


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.split())


def load_gb_key() -> str:
    for p in ("secrets.local.json", "config.json"):
        if os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as fh:
                    k = str(json.load(fh).get("google_books_api_key") or "").strip()
                if k:
                    return k
            except (OSError, json.JSONDecodeError, ValueError, TypeError, AttributeError) as exc:
                print(f"[WARN] Không đọc được key từ {p}: {exc}")
    return ""


def get_vn_fonts() -> list[str]:
    candidates = [
        "arialbd.ttf", "arial.ttf", "arialbi.ttf",
        "timesbd.ttf", "times.ttf", "tahomabd.ttf", "tahoma.ttf",
        "segoeuib.ttf", "segoeui.ttf", "verdanab.ttf", "verdana.ttf",
        "calibrib.ttf", "calibri.ttf", "georgiab.ttf", "georgia.ttf",
        "bahnschrift.ttf",
    ]
    out = []
    for fn in candidates:
        p = os.path.join("C:/Windows/Fonts", fn)
        if os.path.isfile(p):
            out.append(p)
    return out or [os.path.join("C:/Windows/Fonts", "arial.ttf")]


def is_clean_vn_or_sgk_label(label: str) -> bool:
    s = str(label or "").strip()
    if not s or len(s) > 42:
        return False
    if re.fullmatch(r"(10|11|12|[1-9])", s):
        return True
    # Chỉ loại từ bị lỗi hoa/thường lộn xộn kiểu 'PRInCIPLES', 'MoI', còn lại giữ cả sách Việt lẫn sách Anh sạch
    for w in s.split():
        if len(w) >= 3 and any(c.islower() for c in w) and any(c.isupper() for c in w[1:]):
            return False
    return core.count_alpha_chars(s) >= 2


def generate_synthetic_vn_dataset(out_dir: str, gt_path: str, n_badges: int, n_sgk: int, n_lit: int, valid_chars: set[str], seed: int):
    os.makedirs(out_dir, exist_ok=True)
    if os.path.exists(gt_path):
        lines = [l for l in open(gt_path, encoding="utf-8") if "\t" in l]
        if len(lines) >= (n_badges + n_sgk + n_lit) * 0.8:
            return gt_path

    rng = random.Random(seed)
    fonts = get_vn_fonts()
    sgk_texts = [
        "TOÁN", "TOÁN 10", "TOÁN 11", "TOÁN 12", "Toán 10", "Toán 11", "Toán 12",
        "NGỮ VĂN", "NGỮ VĂN 10", "NGỮ VĂN 11", "NGỮ VĂN 12", "Ngữ văn 10", "Ngữ văn 11", "Ngữ văn 12",
        "VẬT LÍ", "VẬT LÍ 10", "VẬT LÍ 11", "VẬT LÍ 12", "Vật lí 10", "Vật lí 11", "Vật lí 12",
        "HÓA HỌC", "HÓA HỌC 10", "HÓA HỌC 11", "HÓA HỌC 12", "Hóa học 10", "Hóa học 11", "Hóa học 12",
        "SINH HỌC", "SINH HỌC 10", "SINH HỌC 11", "SINH HỌC 12", "Sinh học 10", "Sinh học 11", "Sinh học 12",
        "LỊCH SỬ", "LỊCH SỬ 10", "LỊCH SỬ 11", "LỊCH SỬ 12", "Lịch sử 10", "Lịch sử 11", "Lịch sử 12",
        "ĐỊA LÍ", "ĐỊA LÍ 10", "ĐỊA LÍ 11", "ĐỊA LÍ 12", "Địa lí 10", "Địa lí 11", "Địa lí 12",
        "TIẾNG ANH", "TIẾNG ANH 10", "TIẾNG ANH 11", "TIẾNG ANH 12", "Tiếng Anh 10", "Tiếng Anh 11",
        "TIN HỌC 10", "TIN HỌC 11", "TIN HỌC 12", "CÔNG NGHỆ 10", "CÔNG NGHỆ 11", "CÔNG NGHỆ 12",
        "GIÁO DỤC KINH TẾ", "VÀ PHÁP LUẬT", "GIÁO DỤC QUỐC PHÒNG", "HOẠT ĐỘNG TRẢI NGHIỆM",
        "KẾT NỐI TRI THỨC", "CHÂN TRỜI SÁNG TẠO", "CÁNH DIỀU", "TẬP MỘT", "TẬP HAI",
        "SÁCH GIÁO KHOA", "NHÀ XUẤT BẢN", "GIÁO DỤC VIỆT NAM", "CHUYÊN ĐỀ HỌC TẬP",
    ]
    lit_texts = [
        "Mắt Biếc", "Tôi Thấy Hoa Vàng", "Trên Cỏ Xanh", "Số Đỏ", "Chí Phèo", "Tắt Đèn",
        "Dế Mèn Phiêu Lưu Ký", "Đất Rừng Phương Nam", "Lão Hạc", "Vợ Nhặt", "Rừng Xà Nu",
        "Chiếc Thuyền Ngoài Xa", "Hai Đứa Trẻ", "Chữ Người Tử Tù", "Truyện Kiều",
        "Nhà Giả Kim", "Hoàng Tử Bé", "Tuổi Trẻ Đáng Giá", "Đắc Nhân Tâm", "Cà Phê Cùng Tony",
        "Cho Tôi Xin Một Vé", "Đi Tuổi Thơ", "Cô Gái Đến Từ Hôm Qua", "Kính Vạn Hoa",
        "Nguyễn Nhật Ánh", "Vũ Trọng Phụng", "Nam Cao", "Tô Hoài", "NXB Trẻ", "Nhã Nam",
        "Tiểu Thuyết", "Tập Truyện Ngắn", "Bồi Dưỡng Học Sinh Giỏi", "Luyện Thi THPT",
    ]
    badge_bg_colors = [
        (235, 95, 25), (220, 45, 35), (245, 130, 32), (25, 115, 210), (30, 150, 95), (185, 50, 140),
    ]
    lines = []
    idx = 0

    def _save_sample(pil_im: Image.Image, label: str):
        nonlocal idx
        clean_lb = "".join(c for c in label if c in valid_chars).strip()
        if not clean_lb:
            return
        bgr = cv2.cvtColor(np.array(pil_im), cv2.COLOR_RGB2BGR)
        # Hiệu ứng camera băng tải
        if rng.random() < 0.55:
            ang = rng.uniform(-9.0, 9.0)
            h0, w0 = bgr.shape[:2]
            M = cv2.getRotationMatrix2D((w0 * 0.5, h0 * 0.5), ang, 1.0)
            bgr = cv2.warpAffine(bgr, M, (w0, h0), borderMode=cv2.BORDER_REPLICATE)
        if rng.random() < 0.38:
            k = rng.choice([3, 5])
            bgr = cv2.GaussianBlur(bgr, (k, 1) if rng.random() < 0.5 else (1, k), 0)
        if rng.random() < 0.45:
            # Lóa nhẹ vùng chữ
            h0, w0 = bgr.shape[:2]
            gx, gy = rng.randint(0, w0 - 1), rng.randint(0, h0 - 1)
            mask = np.zeros((h0, w0), dtype=np.float32)
            cv2.circle(mask, (gx, gy), max(10, int(min(h0, w0) * rng.uniform(0.3, 0.7))), 1.0, -1)
            mask = cv2.GaussianBlur(mask, (21, 21), 0)[..., None]
            bgr = np.clip(bgr.astype(np.float32) + mask * rng.uniform(45.0, 110.0), 0, 255).astype(np.uint8)
        fn = f"syn_{idx:05d}.png"
        cv2.imwrite(os.path.join(out_dir, fn), bgr)
        lines.append(f"{fn}\t{clean_lb}\n")
        idx += 1

    # 1. Huy hiệu số lớp (10 / 11 / 12) trên vòng tròn màu
    for _ in range(n_badges):
        lb = rng.choice(["10", "11", "12"])
        sz = rng.randint(58, 92)
        bg_outer = (rng.randint(40, 230), rng.randint(80, 230), rng.randint(120, 245))
        im = Image.new("RGB", (sz, sz), bg_outer)
        draw = ImageDraw.Draw(im)
        col_circle = rng.choice(badge_bg_colors)
        pad = rng.randint(4, 10)
        draw.ellipse([pad, pad, sz - pad, sz - pad], fill=col_circle, outline=(255, 255, 255), width=2)
        fnt = ImageFont.truetype(rng.choice(fonts), int(sz * rng.uniform(0.42, 0.55)))
        bb = draw.textbbox((0, 0), lb, font=fnt)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        draw.text(((sz - tw) / 2 - bb[0], (sz - th) / 2 - bb[1]), lb, font=fnt, fill=(255, 255, 255))
        _save_sample(im, lb)

    # 2. Text SGK & Văn học VN
    for count, pool in ((n_sgk, sgk_texts), (n_lit, lit_texts)):
        for _ in range(count):
            lb = rng.choice(pool)
            fsize = rng.randint(24, 44)
            fnt = ImageFont.truetype(rng.choice(fonts), fsize)
            tmp = Image.new("RGB", (10, 10))
            bb = ImageDraw.Draw(tmp).textbbox((0, 0), lb, font=fnt)
            tw, th = max(20, bb[2] - bb[0]), max(16, bb[3] - bb[1])
            px, py = rng.randint(8, 22), rng.randint(6, 16)
            dark_bg = rng.random() < 0.45
            if dark_bg:
                bg = (rng.randint(15, 110), rng.randint(35, 145), rng.randint(60, 195))
                fg = (rng.randint(225, 255), rng.randint(225, 255), rng.randint(215, 255))
            else:
                bg = (rng.randint(195, 250), rng.randint(195, 250), rng.randint(190, 248))
                fg = (rng.randint(10, 65), rng.randint(10, 65), rng.randint(15, 85))
            im = Image.new("RGB", (tw + px * 2, th + py * 2), bg)
            draw = ImageDraw.Draw(im)
            draw.text((px - bb[0], py - bb[1]), lb, font=fnt, fill=fg)
            _save_sample(im, lb)

    with open(gt_path, "w", encoding="utf-8") as f:
        f.writelines(lines)
    return gt_path


class CleanOCRDataset(Dataset):
    def __init__(self, sources: list[tuple[str, str, bool]], valid_chars: set[str], augment: bool = False):
        self.items = []
        self.augment = augment
        for gt_file, img_dir, filter_vn in sources:
            if not gt_file or not os.path.exists(gt_file):
                continue
            with open(gt_file, "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.rstrip("\n").split("\t", 1)
                    if len(parts) != 2:
                        continue
                    fn, label = parts
                    label = "".join(c for c in label if c in valid_chars).strip()
                    if not label:
                        continue
                    if filter_vn and not is_clean_vn_or_sgk_label(label):
                        continue
                    p = os.path.join(img_dir, fn)
                    if os.path.exists(p):
                        self.items.append((p, label))

    def __len__(self):
        return len(self.items)

    def _augment(self, img: np.ndarray) -> np.ndarray:
        if random.random() < 0.50:
            alpha = random.uniform(0.78, 1.22)
            beta = random.uniform(-22.0, 22.0)
            img = np.clip(img.astype(np.float32) * alpha + beta, 0, 255).astype(np.uint8)
        if random.random() < 0.25:
            k = random.choice([3, 5])
            img = cv2.GaussianBlur(img, (k, 1) if random.random() < 0.5 else (1, k), 0)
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


def ocr_collate_fn(batch):
    tensors, labels = zip(*batch)
    max_w = max(t.shape[2] for t in tensors)
    padded = torch.zeros(len(tensors), 1, 64, max_w, dtype=torch.float32)
    for i, t in enumerate(tensors):
        padded[i, :, :, : t.shape[2]] = t
    return padded, list(labels)


def eval_real_benchmark(reader, val_syn_loader, model, converter, device, sgk_items, scan_imgs):
    # 1. Exact-match trên Val Synthetic Badges & VN
    model.eval()
    v_ok = v_tot = 0
    with torch.no_grad():
        for imgs, labels in val_syn_loader:
            imgs = imgs.to(device)
            text_for_pred = torch.LongTensor(imgs.size(0), 26).fill_(0).to(device)
            preds = model(imgs, text_for_pred)
            _, preds_index = preds.max(2)
            preds_np = preds_index.cpu().numpy()
            chars = converter.character
            for seq, gt in zip(preds_np, labels):
                out_ch, prev = [], 0
                for idx in seq:
                    if idx != 0 and idx != prev and idx < len(chars):
                        out_ch.append(chars[idx])
                    prev = idx
                if "".join(out_ch).strip() == gt.strip():
                    v_ok += 1
                v_tot += 1
    syn_acc = v_ok / max(1, v_tot)

    # 2. Đọc thực tế trên 25 SGK chuẩn
    sgk_ok = 0
    for it in sgk_items:
        t = norm(" ".join(reader.readtext(it["img"], detail=0, paragraph=True)))
        gt = norm(it["gt"])
        ws = [w for w in gt.split() if len(w) >= 2]
        if sum(1 for w in ws if w in t) >= max(1, len(ws) // 2) or difflib.SequenceMatcher(None, gt, t).ratio() >= 0.50:
            sgk_ok += 1
    sgk_acc = sgk_ok / max(1, len(sgk_items))

    # 3. Đọc thực tế trên 64 ảnh chụp băng tải scans/
    scans_ok = 0
    for im in scan_imgs:
        res = reader.readtext(im, detail=0, paragraph=False, canvas_size=640)
        txt = " ".join(res).strip()
        if core.count_alpha_chars(txt) >= 4 or core.fast_rule_2servo(txt, "mode1") is not None:
            scans_ok += 1
    scans_acc = scans_ok / max(1, len(scan_imgs))

    score = 0.45 * scans_acc + 0.35 * sgk_acc + 0.20 * syn_acc
    return score, scans_acc, sgk_acc, syn_acc, scans_ok, sgk_ok, v_ok, v_tot


def run_phase1_easyocr(budget_s: int):
    print(f"=== GIAI DOAN 1 (V2 SACH): EASYOCR TRAINING ({budget_s}s) ===", flush=True)
    t_p1 = time.time()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    reader = easyocr.Reader(["vi", "en"], gpu=(device.type == "cuda"), quantize=False, verbose=False)
    model = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
    init_p = OCR_BACKUP if os.path.exists(OCR_BACKUP) else OCR_BASE
    if os.path.exists(init_p):
        model.load_state_dict(torch.load(init_p, map_location=device, weights_only=True))
        print(f"[P1-INIT] Nap checkpoint sach tu {init_p}", flush=True)
    model = model.to(device)
    valid_chars = set(reader.character)
    converter = reader.converter

    syn_train_gt = generate_synthetic_vn_dataset(SYN_TRAIN_DIR, os.path.join(RUN_DIR, "gt_syn_train.txt"), 260, 280, 180, valid_chars, seed=101)
    syn_val_gt = generate_synthetic_vn_dataset(SYN_VAL_DIR, os.path.join(RUN_DIR, "gt_syn_val.txt"), 80, 100, 60, valid_chars, seed=999)

    train_ds = CleanOCRDataset(
        [
            (os.path.join(DATA_DIR, "gt_train.txt"), CROPS_DIR, True),
            (EXTRA_GT_PATH, EXTRA_CROPS_DIR, True),
            (syn_train_gt, SYN_TRAIN_DIR, False),
        ],
        valid_chars,
        augment=True,
    )
    val_syn_ds = CleanOCRDataset([(syn_val_gt, SYN_VAL_DIR, False)], valid_chars, augment=False)
    print(f"[P1-DATA] Clean train={len(train_ds)} | Val syn={len(val_syn_ds)}", flush=True)

    # Dùng DataLoader shuffle tự nhiên (75% ảnh thật + 25% huy hiệu/text VN) để giữ phân phối camera
    train_loader = DataLoader(train_ds, batch_size=32, shuffle=True, num_workers=0, collate_fn=ocr_collate_fn)
    val_syn_loader = DataLoader(val_syn_ds, batch_size=32, shuffle=False, num_workers=0, collate_fn=ocr_collate_fn)

    # Nạp bộ kiểm định thật vào RAM một lần
    seed_rows = [x for x in json.load(open("seed_covers/manifest.json", encoding="utf-8")) if x.get("source") == "nxbgd"]
    sgk_items = []
    for it in seed_rows[55:80]:
        im = cv2.imread(it["path"])
        if im is not None:
            sgk_items.append({"img": im, "gt": it["clean_title"].split("-")[0].strip()})
    scan_paths = sorted(
        p for p in (glob.glob("firebase_hosting/scans/*.jpg") + glob.glob("firebase_hosting/scans/*.png"))
        if not os.path.basename(p).startswith("compare_")
    )
    scan_imgs = [cv2.imread(p) for p in scan_paths]
    scan_imgs = [im for im in scan_imgs if im is not None]

    criterion = nn.CTCLoss(zero_infinity=True).to(device)
    feat = getattr(model, "FeatureExtraction", None)
    if feat is not None:
        for p in feat.parameters():
            p.requires_grad = False
    optimizer = torch.optim.AdamW(filter(lambda p: p.requires_grad, model.parameters()), lr=2.0e-5, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=20, eta_min=3.0e-6)
    scaler = torch.amp.GradScaler("cuda", enabled=(device.type == "cuda"))

    base_sc, b_scans, b_sgk, b_syn, sc_ok0, sgk_ok0, v_ok0, v_tot0 = eval_real_benchmark(
        reader, val_syn_loader, model, converter, device, sgk_items, scan_imgs
    )
    best_sc = base_sc
    torch.save(model.state_dict(), OCR_BEST_V2)
    print(f"[P1-Ep 000] BASELINE score={base_sc:.4f} | scans={b_scans:.1%} ({sc_ok0}/{len(scan_imgs)}) | sgk={b_sgk:.1%} ({sgk_ok0}/{len(sgk_items)}) | syn={b_syn:.1%} ({v_ok0}/{v_tot0})", flush=True)

    epoch = 0
    unfrozen = False
    improved = False
    no_imp_evals = 0
    while (time.time() - t_p1) < budget_s:
        epoch += 1
        if not unfrozen and epoch > 6:
            unfrozen = True
            if feat is not None:
                for p in feat.parameters():
                    p.requires_grad = True
            optimizer = torch.optim.AdamW([
                {"params": feat.parameters(), "lr": 5.0e-6} if feat is not None else {"params": []},
                {"params": [p for n, p in model.named_parameters() if not n.startswith("FeatureExtraction.")], "lr": 1.5e-5},
            ], weight_decay=1e-4)
            scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=40, eta_min=1.5e-6)
            print(f"[P1-Ep {epoch:03d}] Mo khoa CNN (cnn=5e-6, rnn=1.5e-5, BatchNorm kept eval)", flush=True)

        model.train()
        # Giữ mọi BatchNorm2d ở chế độ eval() để không phá hỏng running_mean/var của ảnh camera thật
        for mod in model.modules():
            if isinstance(mod, nn.BatchNorm2d):
                mod.eval()
        tot_loss = 0.0
        steps = 0
        for imgs, labels in train_loader:
            if (time.time() - t_p1) >= budget_s:
                break
            imgs = imgs.to(device)
            text, length = converter.encode(labels, batch_max_length=48)
            text, length = text.to(device), length.to(device)
            bs = imgs.size(0)
            optimizer.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", enabled=(device.type == "cuda")):
                preds = model(imgs, text)
                preds_size = torch.IntTensor([preds.size(1)] * bs).to(device)
                preds_log = preds.float().log_softmax(2).permute(1, 0, 2)
                loss = criterion(preds_log, text, preds_size, length)
            scaler.scale(loss).backward()
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            scaler.step(optimizer)
            scaler.update()
            tot_loss += float(loss.item())
            steps += 1
        scheduler.step()

        # Chấm kiểm định thực tế mỗi 2 epoch
        if epoch % 2 == 0 or (time.time() - t_p1) >= budget_s:
            sc, sc_a, sg_a, sy_a, sc_n, sg_n, sy_n, sy_t = eval_real_benchmark(
                reader, val_syn_loader, model, converter, device, sgk_items, scan_imgs
            )
            el = int(time.time() - t_p1)
            mark = ""
            if sc > best_sc and sg_a >= (b_sgk - 0.04) and sc_a >= b_scans:
                best_sc = sc
                improved = True
                no_imp_evals = 0
                torch.save(model.state_dict(), OCR_BEST_V2)
                mark = " *SAVED*"
            else:
                no_imp_evals += 1
            print(f"[P1-Ep {epoch:03d} | {el:5d}s/{budget_s}s] loss={tot_loss/max(1,steps):.4f} | sc={sc:.4f} | scans={sc_a:.1%} ({sc_n}/{len(scan_imgs)}) | sgk={sg_a:.1%} ({sg_n}/{len(sgk_items)}) | syn={sy_a:.1%} ({sy_n}/{sy_t}){mark}", flush=True)
            if no_imp_evals >= 12 and epoch >= 16:
                print(f"[P1-EARLY-NEXT] {no_imp_evals} lan danh gia khong vuot best -> chuyen som sang Phase 2.", flush=True)
                break

    if improved and best_sc > base_sc:
        shutil.copy2(OCR_BEST_V2, OCR_BASE)
        print(f"[P1-DONE] Cap nhat {OCR_BASE} ({base_sc:.4f} -> {best_sc:.4f})", flush=True)
    else:
        print(f"[P1-DONE] Giu nguyen baseline ({base_sc:.4f}), best_v2={best_sc:.4f}", flush=True)


class CoverCNNModelV2(nn.Module):
    def __init__(self, num_subjects: int = len(SUBJECT_LABELS), pretrained: bool = True):
        super().__init__()
        weights = MobileNet_V3_Small_Weights.DEFAULT if pretrained else None
        bb = mobilenet_v3_small(weights=weights)
        in_f = bb.classifier[0].in_features
        bb.classifier = nn.Identity()
        self.backbone = bb
        self.shared = nn.Sequential(nn.Linear(in_f, 256), nn.Hardswish(), nn.Dropout(0.25))
        self.head_grade = nn.Linear(256, 4)
        self.head_group = nn.Linear(256, 3)
        self.head_subject = nn.Linear(256, num_subjects)

    def forward(self, x):
        f = self.shared(self.backbone(x))
        return self.head_grade(f), self.head_group(f), self.head_subject(f)


class ExpandedCoverDatasetV2(Dataset):
    def __init__(self, samples: list[tuple[np.ndarray, int, int, int]], repeats: int = 1, is_train: bool = True):
        self.samples = samples
        self.repeats = repeats
        self.is_train = is_train

    def __len__(self):
        return len(self.samples) * self.repeats

    def __getitem__(self, idx):
        im, gr, gp, sb = self.samples[idx % len(self.samples)]
        aug = augment_conveyor_bgr(im, is_train=self.is_train)
        return bgr_to_tensor(aug), torch.tensor(gr, dtype=torch.long), torch.tensor(gp, dtype=torch.long), torch.tensor(sb, dtype=torch.long)


def infer_subject_idx(title: str) -> int:
    fixed = core.fix_ocr_typos(str(title or ""))
    subj = core._detect_subject_scored(core.normalize(fixed), core.text_compact(fixed))
    if subj in core.SUBJECT_MODE_CHOICES:
        return SUBJECT_LABELS.index(subj)
    return len(SUBJECT_LABELS) - 1  # Các môn khác


def run_phase2_cover_cnn(budget_s: int):
    print(f"=== GIAI DOAN 2 (V2 3-HEAD MODE 1/2/5): COVER-CNN TRAINING ({budget_s}s) ===", flush=True)
    t_p2 = time.time()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    samples = []
    manifest_p = os.path.join(os.getcwd(), "seed_covers", "manifest.json")
    if os.path.exists(manifest_p):
        for it in json.load(open(manifest_p, encoding="utf-8")):
            im = cv2.imread(it["path"])
            if im is not None:
                ttl = str(it.get("clean_title") or it.get("title") or "")
                sb = infer_subject_idx(ttl)
                samples.append((im, int(it["grade_idx"]), int(it["group_idx"]), sb))

    # Bổ sung từ DB booksort_library.db
    if os.path.exists("booksort_library.db"):
        try:
            con = sqlite3.connect("booksort_library.db", timeout=2.0)
            rows = list(con.execute(
                "SELECT ocr_text, image_path FROM scans WHERE ocr_conf >= 0.90 AND image_path != '' ORDER BY id DESC LIMIT 300"
            ))
            con.close()
            for txt, ip in rows:
                if not os.path.isfile(ip) or not txt:
                    continue
                r1 = core.fast_rule_2servo(str(txt), "mode1")
                r2 = core.fast_rule_2servo(str(txt), "mode2")
                sb = infer_subject_idx(str(txt))
                if not r1 and not r2 and sb == len(SUBJECT_LABELS) - 1:
                    continue
                im = cv2.imread(ip)
                if im is None:
                    continue
                ng = core.extract_non_green_book_crop(im)
                crop = ng if ng is not None else im
                gr_idx = {"1R": 0, "2R": 1, "PASS": 2, "REJECT": 3}.get(r1[0] if r1 else "REJECT", 3)
                gp_idx = {"1R": 0, "2R": 1, "PASS": 2}.get(r2[0] if r2 else "PASS", 2)
                samples.append((crop, gr_idx, gp_idx, sb))
        except (sqlite3.Error, OSError, cv2.error, ValueError, TypeError, RuntimeError) as exc:
            print(f"[WARN] Bỏ qua mẫu bìa lỗi: {exc}")

    print(f"[P2-DATA] Tong mau bia 3-head (Mode 1/2/5): {len(samples)}", flush=True)
    train_ds = ExpandedCoverDatasetV2(samples, repeats=14, is_train=True)
    val_clean = ExpandedCoverDatasetV2(samples, repeats=1, is_train=False)
    val_aug = ExpandedCoverDatasetV2(samples, repeats=2, is_train=True)
    train_loader = DataLoader(train_ds, batch_size=32, shuffle=True, num_workers=0)
    val_clean_ldr = DataLoader(val_clean, batch_size=32, shuffle=False, num_workers=0)
    val_aug_ldr = DataLoader(val_aug, batch_size=32, shuffle=False, num_workers=0)

    warm = os.path.exists(CNN_BASE)
    model = CoverCNNModelV2(num_subjects=len(SUBJECT_LABELS), pretrained=not warm).to(device)
    if warm:
        ck = torch.load(CNN_BASE, map_location=device, weights_only=True)
        model.load_state_dict(ck.get("state_dict", ck), strict=False)

    crit = nn.CrossEntropyLoss(label_smoothing=0.05)
    opt = torch.optim.AdamW(model.parameters(), lr=1.5e-4, weight_decay=1e-4)

    def _eval(ldr):
        model.eval()
        g_ok = m_ok = s_ok = n = 0
        with torch.no_grad():
            for x, yg, ym, ys in ldr:
                x, yg, ym, ys = x.to(device), yg.to(device), ym.to(device), ys.to(device)
                og, om, osb = model(x)
                g_ok += int((og.argmax(1) == yg).sum().item())
                m_ok += int((om.argmax(1) == ym).sum().item())
                s_ok += int((osb.argmax(1) == ys).sum().item())
                n += x.size(0)
        return g_ok / max(1, n), m_ok / max(1, n), s_ok / max(1, n)

    ga0, ma0, sa0 = _eval(val_clean_ldr)
    gaa0, maa0, saa0 = _eval(val_aug_ldr)
    best_sc = 0.0
    print(f"[P2-Ep 000] BASE clean={ga0:.1%}/{ma0:.1%}/{sa0:.1%} | bg_aug={gaa0:.1%}/{maa0:.1%}/{saa0:.1%}", flush=True)

    ep = 0
    while (time.time() - t_p2) < budget_s:
        ep += 1
        model.train()
        tot_loss = 0.0
        steps = 0
        for x, yg, ym, ys in train_loader:
            if (time.time() - t_p2) >= budget_s:
                break
            x, yg, ym, ys = x.to(device), yg.to(device), ym.to(device), ys.to(device)
            opt.zero_grad(set_to_none=True)
            og, om, osb = model(x)
            loss = crit(og, yg) + crit(om, ym) + crit(osb, ys)
            loss.backward()
            opt.step()
            tot_loss += float(loss.item())
            steps += 1

        ga, ma, sa = _eval(val_clean_ldr)
        gaa, maa, saa = _eval(val_aug_ldr)
        sc = (ga + ma + sa) / 3.0 * 0.35 + (gaa + maa + saa) / 3.0 * 0.65
        el = int(time.time() - t_p2)
        mark = ""
        if sc > best_sc and ga >= 0.96 and ma >= 0.96:
            best_sc = sc
            torch.save({
                "state_dict": model.state_dict(),
                "grade_acc": ga, "group_acc": ma, "subject_acc": sa,
                "aug_grade_acc": gaa, "aug_group_acc": maa, "aug_subject_acc": saa,
            }, CNN_BEST_V2)
            mark = " *SAVED*"
        if ep % 2 == 0 or mark or (time.time() - t_p2) >= budget_s:
            print(f"[P2-Ep {ep:03d} | {el:5d}s/{budget_s}s] loss={tot_loss/max(1,steps):.4f} | clean={ga:.1%}/{ma:.1%}/{sa:.1%} | aug={gaa:.1%}/{maa:.1%}/{saa:.1%}{mark}", flush=True)

    if os.path.exists(CNN_BEST_V2):
        shutil.copy2(CNN_BEST_V2, CNN_BASE)
        print(f"[P2-DONE] Cap nhat {CNN_BASE} (best_sc={best_sc:.4f})", flush=True)


def main():
    os.makedirs(RUN_DIR, exist_ok=True)
    t_all = time.time()
    print(f"[START V2] Bat dau huan luyen {TOTAL_BUDGET_S}s (~4.5 tieng) luc {time.strftime('%Y-%m-%d %H:%M:%S')}", flush=True)
    run_phase1_easyocr(PHASE1_BUDGET_S)
    rem = max(300, TOTAL_BUDGET_S - int(time.time() - t_all))
    run_phase2_cover_cnn(min(PHASE2_BUDGET_S, rem))
    print(f"[ALL DONE V2] Hoan tat sau {int(time.time() - t_all)}s!", flush=True)


if __name__ == "__main__":
    main()
