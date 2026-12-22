#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
booksort_launcher.py - Điểm khởi chạy hợp nhất cho ứng dụng Windows BookSort AI (BookSortAI.exe).

Khi người dùng bấm đúp vào biểu tượng BookSort AI trên Desktop:
  1. Tự động định vị thư mục dữ liệu bền vững (booksort_library.db, config.json, scans/, backups/).
  2. Chỉ khởi chạy nền máy chủ Web Database SQLite WAL tại cổng 8080 khi đặt BOOKSORT_AUTO_START_WEB=1:
     - Bản Quản Trị / Thủ Thư: http://127.0.0.1:8080/admin
     - Bản Công Khai Bạn Đọc:  http://127.0.0.1:8080/public
  3. Mở giao diện Desktop BookSort AI (CustomTkinter + Camera + EasyOCR + Gemini + ESP32).
"""

import faulthandler
import multiprocessing
import os
import sys
import logging

_LOG = logging.getLogger(__name__)
_CRASH_LOG_FH = None


def _resolve_data_dir() -> str:
    """Ưu tiên thư mục hiện tại (Working Directory của Shortcut) nếu chứa config.json hoặc booksort_library.db."""
    env_dir = os.environ.get("BOOKSORT_DATA_DIR", "").strip()
    if env_dir and os.path.isdir(env_dir):
        return os.path.abspath(env_dir)
    cwd = os.getcwd()
    if os.path.isfile(os.path.join(cwd, "booksort_library.db")) or os.path.isfile(os.path.join(cwd, "config.json")):
        return os.path.abspath(cwd)
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        # Nếu nằm trong dist/BookSortAI/ -> kiểm tra thư mục dự án cha 2 cấp
        parent2 = os.path.abspath(os.path.join(exe_dir, "..", ".."))
        if os.path.isfile(os.path.join(parent2, "booksort_library.db")) or os.path.isfile(os.path.join(parent2, "config.json")):
            return parent2
        return exe_dir
    return os.path.dirname(os.path.abspath(__file__))


def _resolve_bundle_dir() -> str:
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
    return os.path.dirname(os.path.abspath(__file__))


def main():
    multiprocessing.freeze_support()
    if "--check-ocr" in sys.argv[1:]:
        from booksort.vision.local_models import run_check
        args = sys.argv[sys.argv.index("--check-ocr")+1:]
        if len(args) not in (1, 2):
            raise SystemExit(2)
        raise SystemExit(run_check(*args))
    if "--demo" in sys.argv[1:]:
        from booksort.ui.station_monitor import show_demo
        show_demo()
        return

    data_dir = _resolve_data_dir()
    bundle_dir = _resolve_bundle_dir()
    os.environ["BOOKSORT_DATA_DIR"] = data_dir
    os.chdir(data_dir)
    global _CRASH_LOG_FH
    try:
        _CRASH_LOG_FH = open(os.path.join(data_dir, "booksort_crash.log"), "a", encoding="utf-8")
        faulthandler.enable(file=_CRASH_LOG_FH, all_threads=True)
    except Exception:
        pass

    # Nhập các module cốt lõi sau khi đã đặt BOOKSORT_DATA_DIR
    import customtkinter as ctk
    import dashboard_server as dash
    import library_db as ldb
    import ui_modern as ui

    # Đảm bảo Flask tìm đúng thư mục web_templates bên trong gói đóng gói
    bundled_tpl = os.path.join(bundle_dir, "web_templates")
    if os.path.isdir(bundled_tpl):
        dash.TEMPLATES_DIR = bundled_tpl

    # Đảm bảo SQLite WAL dùng đúng thư mục dữ liệu bền vững
    db = ldb.get_db(os.path.join(data_dir, "booksort_library.db"))
    try:
        db.sync_legacy_files()
    except Exception:
        _LOG.debug("Bỏ qua lỗi (%s:67)", __name__, exc_info=True)

    # Chỉ tự động khởi chạy nền Web Database Server nếu bật BOOKSORT_AUTO_START_WEB=1 (mặc định tắt, chỉ bật khi người dùng bấm mở Web trong app)
    dash_mgr = None
    if os.environ.get("BOOKSORT_AUTO_START_WEB", "").strip() == "1":
        try:
            from booksort.runtime.process_manager import DashboardProcessManager
            dash_host = (os.environ.get("BOOKSORT_DASHBOARD_HOST") or "127.0.0.1").strip() or "127.0.0.1"
            dash_mgr = DashboardProcessManager()
            dash_mgr.start(
                host=dash_host,
                port=8080,
                data_dir=data_dir,
                templates_dir=bundled_tpl if os.path.isdir(bundled_tpl) else "",
            )
        except Exception:
            try:
                dash_host = (os.environ.get("BOOKSORT_DASHBOARD_HOST") or "127.0.0.1").strip() or "127.0.0.1"
                dash.ensure_dashboard_running(host=dash_host, port=8080, open_browser=False)
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:87)", __name__, exc_info=True)

    # Khởi chạy sẵn Phone Cam Server nội bộ (0% GPU) để sẵn sàng kết nối điện thoại bất cứ lúc nào
    try:
        import phone_cam_server as pcs
        pcs.ensure_phone_cam_running()
    except Exception:
        _LOG.debug("Bỏ qua lỗi (%s:94)", __name__, exc_info=True)

    # Mở giao diện Desktop BookSort AI kèm icon ứng dụng
    root = ctk.CTk()
    ico_candidates = [
        os.path.join(bundle_dir, "booksort_app.ico"),
        os.path.join(data_dir, "booksort_app.ico"),
    ]
    for ico in ico_candidates:
        if os.path.isfile(ico):
            try:
                root.iconbitmap(ico)
                break
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:108)", __name__, exc_info=True)

    try:
        ui.ModernBookSortApp(root)
        root.mainloop()
    finally:
        if dash_mgr is not None:
            dash_mgr.stop()


if __name__ == "__main__":
    main()
