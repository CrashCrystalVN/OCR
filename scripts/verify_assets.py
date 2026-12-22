#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Kiểm tra tính toàn vẹn asset/model/benchmark theo SHA-256 (thay vì commit binary thô).

Cách dùng:
    python scripts/verify_assets.py
    python scripts/verify_assets.py --generate   # cập nhật assets_checksums.sha256
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHECKSUM_FILE = os.path.join(ROOT, "assets_checksums.sha256")
DEFAULT_ASSETS = [
    os.path.join("benchmark_dataset", "manifest.json"),
    os.path.join("seed_covers", "manifest.json"),
    os.path.join("training_easyocr", "latin_g2_finetuned.pth"),
    os.path.join("training_easyocr", "cover_mobilenetv3.pth"),
    os.path.join("exported_ocr_model", "latin_g2_finetuned_ts.pt"),
    os.path.join("exported_ocr_model", "charset.txt"),
]


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError, ValueError):
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--generate", action="store_true", help="Ghi lại checksum cho các asset đang có")
    args = ap.parse_args()

    if args.generate:
        lines = []
        for rel in DEFAULT_ASSETS:
            abs_p = os.path.join(ROOT, rel)
            if os.path.isfile(abs_p):
                lines.append(f"{sha256_file(abs_p)} *{rel.replace(os.sep, '/')}")
        with open(CHECKSUM_FILE, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines) + "\n")
        print(f"Đã ghi {len(lines)} checksum vào {CHECKSUM_FILE}")
        return 0

    if not os.path.isfile(CHECKSUM_FILE):
        print(f"Thiếu {CHECKSUM_FILE}. Chạy: python scripts/verify_assets.py --generate", file=sys.stderr)
        return 2
    bad = 0
    checked = 0
    with open(CHECKSUM_FILE, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            expected, _, rel = line.partition(" *")
            if not rel:
                expected, _, rel = line.partition("  ")
            abs_p = os.path.join(ROOT, rel)
            if not os.path.isfile(abs_p):
                print(f"[MISSING] {rel}")
                bad += 1
                continue
            got = sha256_file(abs_p)
            checked += 1
            if got.lower() != expected.lower():
                print(f"[FAIL] {rel}: expected {expected}, got {got}")
                bad += 1
            else:
                print(f"[OK] {rel}")
    print(f"Đã kiểm tra {checked} asset, lỗi={bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
