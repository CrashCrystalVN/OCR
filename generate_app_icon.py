#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tạo biểu tượng ứng dụng BookSort AI chuẩn đa kích thước Windows (.ico)."""
import os
from PIL import Image, ImageDraw

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ICO_PATH = os.path.join(BASE_DIR, "booksort_app.ico")
PNG_PATH = os.path.join(BASE_DIR, "booksort_app.png")


def build_icon():
    size = 512
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # Nền squircle bo tròn xanh hải quân đậm (Oxford Navy)
    pad = 24
    d.rounded_rectangle([pad, pad, size - pad, size - pad], radius=112, fill=(27, 54, 93, 255))
    # Viền nhấn tinh tế
    d.rounded_rectangle([pad + 6, pad + 6, size - pad - 6, size - pad - 6], radius=106, outline=(59, 130, 246, 180), width=6)

    # Quyển sách mở cách điệu màu trắng ngà
    # Trang trái
    d.rounded_rectangle([108, 134, 248, 378], radius=20, fill=(250, 249, 246, 255))
    # Trang phải
    d.rounded_rectangle([264, 134, 404, 378], radius=20, fill=(235, 241, 248, 255))
    # Gáy sách giữa
    d.rectangle([244, 146, 268, 372], fill=(30, 64, 175, 255))

    # Các dòng chữ cách điệu trên trang sách
    for y in (176, 210, 244, 278):
        d.rounded_rectangle([134, y, 224, y + 14], radius=7, fill=(148, 163, 184, 255))
    for y in (176, 210, 244, 278):
        d.rounded_rectangle([288, y, 378, y + 14], radius=7, fill=(148, 163, 184, 255))

    # Tia quét AI OCR màu hổ phách / cam sáng cắt ngang quyển sách
    d.rounded_rectangle([76, 314, 436, 336], radius=11, fill=(245, 158, 11, 255))
    d.rounded_rectangle([96, 320, 416, 330], radius=5, fill=(254, 243, 199, 255))

    # Góc khung quét camera (4 góc màu xanh ngọc sáng)
    c = (16, 185, 129, 255)
    w = 14
    L = 44
    # Top-left
    d.rounded_rectangle([78, 92, 78 + L, 92 + w], radius=6, fill=c)
    d.rounded_rectangle([78, 92, 78 + w, 92 + L], radius=6, fill=c)
    # Top-right
    d.rounded_rectangle([434 - L, 92, 434, 92 + w], radius=6, fill=c)
    d.rounded_rectangle([434 - w, 92, 434, 92 + L], radius=6, fill=c)
    # Bottom-left
    d.rounded_rectangle([78, 420 - w, 78 + L, 420], radius=6, fill=c)
    d.rounded_rectangle([78, 420 - L, 78 + w, 420], radius=6, fill=c)
    # Bottom-right
    d.rounded_rectangle([434 - L, 420 - w, 434, 420], radius=6, fill=c)
    d.rounded_rectangle([434 - w, 420 - L, 434, 420], radius=6, fill=c)

    img.save(PNG_PATH, "PNG")
    img.save(ICO_PATH, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("Generated:", ICO_PATH)


if __name__ == "__main__":
    build_icon()
