#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_app.py - Đóng gói toàn bộ dự án BookSort AI (.py) thành 1 ứng dụng Windows duy nhất
(`dist/BookSortAI/BookSortAI.exe`) và tự động tạo Shortcut có biểu tượng riêng trên Desktop.
"""

import importlib.util
import os
import subprocess
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ICO_PATH = os.path.join(BASE_DIR, "booksort_app.ico")
EXE_PATH = os.path.join(BASE_DIR, "dist", "BookSortAI", "BookSortAI.exe")


def build_exe(output_root=None):
    if not os.path.isfile(ICO_PATH):
        subprocess.run([sys.executable, os.path.join(BASE_DIR, "scripts", "generate_app_icon.py")], check=True)

    pt_dir = os.path.join(BASE_DIR, "platform-tools")
    extra_datas = []
    if os.path.isdir(pt_dir):
        extra_datas.extend(["--add-data", f"{pt_dir};platform-tools"])
    gs_path = os.path.join(BASE_DIR, "google_apps_script_drive_upload.gs")
    if os.path.isfile(gs_path):
        extra_datas.extend(["--add-data", f"{gs_path};."])
    for mdl_name in ("latin_g2_finetuned.pth", "cover_mobilenetv3.pth"):
        mdl_path = os.path.join(BASE_DIR, "training_easyocr", mdl_name)
        if os.path.isfile(mdl_path):
            extra_datas.extend(["--add-data", f"{mdl_path};training_easyocr"])

    from booksort.vision.local_models import easyocr_dir, EASYOCR_FILES
    base_weights = easyocr_dir(BASE_DIR)
    if base_weights:
        for name in EASYOCR_FILES:
            extra_datas.extend(["--add-data", f"{base_weights / name};training_easyocr/base"])
    else:
        print("EasyOCR base models missing. First run will need the model cache or a download.")

    extra_pkgs = []
    if importlib.util.find_spec("rapidocr_onnxruntime") is not None:
        extra_pkgs.extend(["--collect-data", "rapidocr_onnxruntime", "--hidden-import", "rapidocr_onnxruntime",
                           "--collect-binaries", "onnxruntime", "--hidden-import", "shapely.geometry"])
    for opt_pkg in ("pygrabber", "comtypes", "comtypes.stream"):
        try:
            available = importlib.util.find_spec(opt_pkg) is not None
        except ModuleNotFoundError:
            available = False  # Optional parent package (e.g. comtypes) is absent.
        if available:
            extra_pkgs.extend(["--hidden-import", opt_pkg])

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name", "BookSortAI",
        "--icon", ICO_PATH,
        "--add-data", f"{os.path.join(BASE_DIR, 'web_templates')};web_templates",
        "--add-data", f"{ICO_PATH};.",
        *extra_datas,
        "--collect-data", "customtkinter",
        "--collect-data", "easyocr",
        "--paths", os.path.join(BASE_DIR, "src"),
        "--collect-submodules", "cryptography",
        "--collect-submodules", "booksort",
        "--hidden-import", "PIL._tkinter_finder",
        "--hidden-import", "serial.tools.list_ports",
        "--hidden-import", "sklearn.utils._cython_blas",
        "--hidden-import", "waitress",
        "--hidden-import", "booksort.ui.launcher",
        "--hidden-import", "booksort.ui.desktop_app",
        "--hidden-import", "booksort.ocr.core",
        "--hidden-import", "booksort.web.cli",
        "--hidden-import", "booksort.web.server",
        "--hidden-import", "booksort.web.server_app",
        "--hidden-import", "booksort.library.db",
        "--hidden-import", "booksort.library.standards",
        "--hidden-import", "booksort.library.digitization",
        "--hidden-import", "booksort.library.slims_exporter",
        "--hidden-import", "booksort.library.condition_compare",
        "--hidden-import", "booksort.data.book_lookup",
        "--hidden-import", "booksort.data.firebase_sync",
        "--hidden-import", "booksort.data.drive_cache_sync",
        "--hidden-import", "booksort.data.station_events",
        "--hidden-import", "booksort.data.station_stats",
        "--hidden-import", "booksort.data.station_exports",
        "--hidden-import", "booksort.vision.gemini_vision",
        "--hidden-import", "booksort.vision.slims_fast_extract",
        "--hidden-import", "booksort.vision.cover_index",
        "--hidden-import", "booksort.hardware.camera_utils",
        "--hidden-import", "booksort.hardware.phone_cam_server",
        "--hidden-import", "booksort.core.debug_logger",
        "--hidden-import", "cryptography",
        "--hidden-import", "openpyxl",
        "--hidden-import", "pypdf",
        "--hidden-import", "pymupdf",
        "--hidden-import", "fitz",
        *extra_pkgs,
        *[x for m in (
            "imageio_ffmpeg", "pyarrow", "transformers", "datasets", "accelerate",
            "torchaudio", "pandas", "matplotlib", "trimesh", "manifold3d",
            "lxml", "huggingface_hub", "tokenizers", "safetensors", "hf_xet",
            "aiohttp", "pytest", "IPython", "jupyter",
        ) for x in ("--exclude-module", m)],
        os.path.join(BASE_DIR, "booksort_launcher.py"),
    ]
    if output_root:
        output_root = os.path.abspath(output_root)
        os.makedirs(output_root, exist_ok=False)
        cmd[3:3] = [
            "--specpath", output_root,
            "--workpath", os.path.join(output_root, "work"),
            "--distpath", os.path.join(output_root, "dist"),
        ]
    print("Dang dong goi BookSortAI.exe bang PyInstaller...")
    subprocess.run(cmd, cwd=BASE_DIR, check=True)


def create_desktop_shortcut():
    ps_get_desk = '[Environment]::GetFolderPath("Desktop")'
    real_desktop = subprocess.check_output(["powershell", "-NoProfile", "-Command", ps_get_desk], text=True).strip()
    targets = [real_desktop] if real_desktop and os.path.isdir(real_desktop) else []
    fallback = os.path.join(os.path.expanduser("~"), "Desktop")
    if os.path.isdir(fallback) and os.path.abspath(fallback) not in [os.path.abspath(x) for x in targets]:
        targets.append(fallback)

    for d_dir in targets:
        lnk_path = os.path.join(d_dir, "BookSort AI.lnk")
        ps = (
            f'$ws = New-Object -ComObject WScript.Shell; '
            f'$s = $ws.CreateShortcut("{lnk_path}"); '
            f'$s.TargetPath = "{EXE_PATH}"; '
            f'$s.WorkingDirectory = "{BASE_DIR}"; '
            f'$s.IconLocation = "{ICO_PATH},0"; '
            f'$s.Description = "BookSort AI - He thong Bang tai Phan loai Sach & Thu vien So"; '
            f'$s.Save()'
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
        print("Da tao Desktop Shortcut:", lnk_path)


if __name__ == "__main__":
    build_exe()
    if os.path.isfile(EXE_PATH):
        create_desktop_shortcut()
        print("HOAN TAT DONG GOI:", EXE_PATH)
    else:
        sys.exit(1)
