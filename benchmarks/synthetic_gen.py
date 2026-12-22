#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sinh tất định bộ 16 ảnh bìa tổng hợp (không bản quyền) cho benchmark CI/regression."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

SYNTHETIC_SPECS: list[dict[str, Any]] = [
    {"id": 1, "file": "syn_01_toan10_kntt.png", "bg": (235, 245, 255), "accent": (22, 92, 185), "title": "Toán 10", "series": "Kết nối tri thức", "expected_bin": "1R", "expected_curriculum": "ct2018", "expected_series": "kntt", "expected_isbn": "9786040310118", "expected_price_vnd": 19000, "rotate": 0, "is_book": True},
    {"id": 2, "file": "syn_02_vatli10_kntt.png", "bg": (218, 240, 248), "accent": (12, 118, 152), "title": "Vật lí 10", "series": "Kết nối tri thức", "expected_bin": "1R", "expected_curriculum": "ct2018", "expected_series": "kntt", "expected_isbn": "9786040310927", "expected_price_vnd": 18000, "rotate": 0, "is_book": True},
    {"id": 3, "file": "syn_03_nguvan10_ctst.png", "bg": (255, 242, 232), "accent": (196, 86, 32), "title": "Ngữ văn 10", "series": "Chân trời sáng tạo", "expected_bin": "1R", "expected_curriculum": "ct2018", "expected_series": "ctst", "expected_isbn": "9786040320117", "expected_price_vnd": 20000, "rotate": 0, "is_book": True},
    {"id": 4, "file": "syn_04_vatli10_ct2006.png", "bg": (232, 238, 244), "accent": (55, 84, 118), "title": "Vật lí 10", "series": "NXB Giáo dục (2006)", "expected_bin": "1R", "expected_curriculum": "ct2006", "expected_series": "", "expected_isbn": "", "expected_price_vnd": 11000, "rotate": 0, "is_book": True},
    {"id": 5, "file": "syn_05_hoahoc11_kntt.png", "bg": (232, 248, 238), "accent": (28, 132, 74), "title": "Hóa học 11", "series": "Kết nối tri thức", "expected_bin": "2R", "expected_curriculum": "ct2018", "expected_series": "kntt", "expected_isbn": "", "expected_price_vnd": 19000, "rotate": 15, "is_book": True},
    {"id": 6, "file": "syn_06_lichsu11_cd.png", "bg": (250, 240, 224), "accent": (150, 92, 34), "title": "Lịch sử 11", "series": "Cánh Diều", "expected_bin": "2R", "expected_curriculum": "ct2018", "expected_series": "canh_dieu", "expected_isbn": "", "expected_price_vnd": 17000, "rotate": -15, "is_book": True},
    {"id": 7, "file": "syn_07_sinhhoc11_ct2006.png", "bg": (236, 246, 234), "accent": (64, 126, 48), "title": "Sinh học 11", "series": "NXB Giáo dục (2006)", "expected_bin": "2R", "expected_curriculum": "ct2006", "expected_series": "", "expected_isbn": "", "expected_price_vnd": 13500, "rotate": 0, "is_book": True},
    {"id": 8, "file": "syn_08_diali11_rot90.png", "bg": (238, 244, 252), "accent": (46, 98, 168), "title": "Địa lí 11", "series": "Kết nối tri thức", "expected_bin": "2R", "expected_curriculum": "ct2018", "expected_series": "kntt", "expected_isbn": "", "expected_price_vnd": 16000, "rotate": 90, "is_book": True},
    {"id": 9, "file": "syn_09_toan12_kntt.png", "bg": (244, 236, 252), "accent": (110, 52, 168), "title": "Toán 12", "series": "Kết nối tri thức", "expected_bin": "PASS", "expected_curriculum": "ct2018", "expected_series": "kntt", "expected_isbn": "", "expected_price_vnd": 22000, "rotate": 0, "is_book": True},
    {"id": 10, "file": "syn_10_tienganh12.png", "bg": (252, 236, 242), "accent": (176, 44, 96), "title": "Tiếng Anh 12", "series": "Global Success", "expected_bin": "PASS", "expected_curriculum": "ct2018", "expected_series": "global_success", "expected_isbn": "", "expected_price_vnd": 25000, "rotate": 0, "is_book": True},
    {"id": 11, "file": "syn_11_tinhoc12_cd.png", "bg": (230, 242, 250), "accent": (24, 78, 138), "title": "Tin học 12", "series": "Cánh Diều", "expected_bin": "PASS", "expected_curriculum": "ct2018", "expected_series": "canh_dieu", "expected_isbn": "", "expected_price_vnd": 21000, "rotate": -15, "is_book": True},
    {"id": 12, "file": "syn_12_giaitich12_ct2006.png", "bg": (236, 238, 244), "accent": (72, 86, 128), "title": "Giải tích 12", "series": "NXB Giáo dục (2006)", "expected_bin": "PASS", "expected_curriculum": "ct2006", "expected_series": "", "expected_isbn": "", "expected_price_vnd": 14000, "rotate": 0, "is_book": True},
    {"id": 13, "file": "syn_13_toan10_dark.png", "bg": (38, 48, 66), "accent": (96, 172, 236), "title": "Toán 10", "series": "Chân trời sáng tạo", "expected_bin": "1R", "expected_curriculum": "ct2018", "expected_series": "ctst", "expected_isbn": "", "expected_price_vnd": 18000, "rotate": 0, "is_book": True},
    {"id": 14, "file": "syn_14_nguvan12_kntt.png", "bg": (254, 248, 228), "accent": (176, 120, 28), "title": "Ngữ văn 12", "series": "Kết nối tri thức", "expected_bin": "PASS", "expected_curriculum": "ct2018", "expected_series": "kntt", "expected_isbn": "", "expected_price_vnd": 20000, "rotate": 15, "is_book": True},
    {"id": 15, "file": "syn_15_blank_object.png", "bg": (180, 180, 180), "accent": (180, 180, 180), "title": "", "series": "", "expected_bin": "REJECT", "expected_curriculum": "", "expected_series": "", "expected_isbn": "", "expected_price_vnd": 0, "rotate": 0, "is_book": False},
    {"id": 16, "file": "syn_16_empty_belt.png", "bg": (245, 245, 245), "accent": (245, 245, 245), "title": "", "series": "", "expected_bin": "EMPTY", "expected_curriculum": "", "expected_series": "", "expected_isbn": "", "expected_price_vnd": 0, "rotate": 0, "is_book": False},
]


def _load_font(size: int) -> ImageFont.ImageFont:
    for cand in (
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        if Path(cand).is_file():
            try:
                return ImageFont.truetype(cand, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def render_cover(spec: dict[str, Any], size: tuple[int, int] = (320, 440)) -> Image.Image:
    w, h = size
    img = Image.new("RGB", (w, h), spec["bg"])
    draw = ImageDraw.Draw(img)
    if spec.get("is_book"):
        draw.rectangle([18, 18, w - 18, h - 18], outline=spec["accent"], width=4)
        draw.rectangle([18, 18, w - 18, 118], fill=spec["accent"])
        title_font = _load_font(34)
        sub_font = _load_font(18)
        draw.text((34, 48), spec["title"], fill=(255, 255, 255), font=title_font)
        draw.text((34, 150), spec["series"], fill=spec["accent"], font=sub_font)
        if spec.get("expected_isbn"):
            draw.text((34, h - 78), f"ISBN: {spec['expected_isbn']}", fill=(40, 40, 40), font=sub_font)
        if spec.get("expected_price_vnd"):
            draw.text((34, h - 50), f"Gia bia: {spec['expected_price_vnd']}d", fill=(40, 40, 40), font=sub_font)
    elif spec["expected_bin"] == "REJECT":
        # Smooth non-book rectangle object on neutral background
        draw.rectangle([90, 120, 230, 320], fill=(120, 130, 140))

    rot = int(spec.get("rotate") or 0)
    if rot:
        img = img.rotate(rot, expand=True, fillcolor=(235, 235, 235))
    return img


def generate_synthetic_dataset(out_dir: Path) -> list[dict[str, Any]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, Any]] = []
    for spec in SYNTHETIC_SPECS:
        img = render_cover(spec)
        target = out_dir / spec["file"]
        img.save(target, format="PNG")
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        manifest.append(
            {
                "id": spec["id"],
                "file": spec["file"],
                "sha256": digest,
                "source": "synthetic_pil_v1",
                "condition": f"rot_{spec['rotate']}",
                "is_book": bool(spec["is_book"]),
                "expected_bin": spec["expected_bin"],
                "expected_title": spec["title"],
                "expected_curriculum": spec["expected_curriculum"],
                "expected_series": spec["expected_series"],
                "expected_isbn": spec["expected_isbn"],
                "expected_price_vnd": spec["expected_price_vnd"],
                "ocr_hint": " | ".join(
                    p for p in (spec["title"], spec["series"], f"ISBN: {spec['expected_isbn']}" if spec["expected_isbn"] else "", f"Giá bìa: {spec['expected_price_vnd']}đ" if spec["expected_price_vnd"] else "") if p
                ),
            }
        )
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate deterministic synthetic mini benchmark dataset.")
    ap.add_argument("--out-dir", default=str(Path(__file__).resolve().parent / "results" / "synthetic_tmp"))
    args = ap.parse_args()
    items = generate_synthetic_dataset(Path(args.out_dir))
    print(f"Generated {len(items)} synthetic benchmark covers in {args.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
