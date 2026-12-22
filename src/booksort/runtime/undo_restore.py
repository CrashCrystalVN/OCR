#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
undo_restore.py - Khôi phục toàn bộ dự án BookSort AI về đúng trạng thái trước đợt tối ưu 2026-11-24.
Chạy trực tiếp hoặc nhấp đúp UNDO_RESTORE.bat nếu muốn quay lại bản gốc.
"""

import os
import shutil
import subprocess
import sys

from booksort.core.paths import project_root as _project_root
BASE_DIR = _project_root()
SNAP_DIR = os.path.join(BASE_DIR, "backups", "snapshot_pre_opt_20261124")


def restore_snapshot(rebuild_exe: bool = False) -> dict:
    if not os.path.isdir(SNAP_DIR):
        raise FileNotFoundError(f"Không tìm thấy thư mục sao lưu: {SNAP_DIR}")

    # Tắt tiến trình BookSortAI.exe nếu đang mở để tránh khóa file DB / code
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/IM", "BookSortAI.exe"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )

    restored = []
    for root, _, files in os.walk(SNAP_DIR):
        rel_dir = os.path.relpath(root, SNAP_DIR)
        for fn in files:
            src = os.path.join(root, fn)
            dst_dir = BASE_DIR if rel_dir == "." else os.path.join(BASE_DIR, rel_dir)
            os.makedirs(dst_dir, exist_ok=True)
            dst = os.path.join(dst_dir, fn)
            shutil.copy2(src, dst)
            restored.append(os.path.relpath(dst, BASE_DIR).replace("\\", "/"))

    if rebuild_exe and os.path.exists(os.path.join(BASE_DIR, "build_app.py")):
        subprocess.run([sys.executable, os.path.join(BASE_DIR, "build_app.py")], check=True)

    return {"ok": True, "snapshot": SNAP_DIR, "restored_count": len(restored), "files": sorted(restored)}


if __name__ == "__main__":
    do_build = "--no-build" not in sys.argv
    info = restore_snapshot(rebuild_exe=do_build)
    print(f"DA KHOI PHUC {info['restored_count']} TEP VE BAN GOC TRUOC TOI UU!")
