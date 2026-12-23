# -*- coding: utf-8 -*-
"""Unified Desktop + optional background Web launcher (`booksort-desktop`)."""

from __future__ import annotations

import faulthandler
import logging
import multiprocessing
import atexit
import os
import sys

from booksort.core.paths import resolve_bundle_dir, resolve_data_dir

_LOG = logging.getLogger(__name__)
_CRASH_LOG_FH = None


def main() -> None:
    global _CRASH_LOG_FH
    multiprocessing.freeze_support()
    if "--check-ocr" in sys.argv[1:]:
        from booksort.vision.local_models import run_check

        args = sys.argv[sys.argv.index("--check-ocr") + 1 :]
        if len(args) not in (1, 2):
            raise SystemExit(2)
        raise SystemExit(run_check(*args))
    if "--demo" in sys.argv[1:]:
        from booksort.ui.station_monitor import show_demo

        show_demo()
        return

    data_dir = resolve_data_dir()
    bundle_dir = resolve_bundle_dir()
    os.environ.setdefault("BOOKSORT_DATA_DIR", data_dir)

    if sys.stdout is None or sys.stderr is None:
        try:
            _CRASH_LOG_FH = open(os.path.join(data_dir, "launcher_crash.log"), "a", encoding="utf-8")  # noqa: SIM115 - kept open for stdout/stderr lifetime
            atexit.register(_CRASH_LOG_FH.close)
            if sys.stdout is None:
                sys.stdout = _CRASH_LOG_FH
            if sys.stderr is None:
                sys.stderr = _CRASH_LOG_FH
        except OSError:
            pass
    try:
        if _CRASH_LOG_FH is None:
            _CRASH_LOG_FH = open(os.path.join(data_dir, "launcher_crash.log"), "a", encoding="utf-8")  # noqa: SIM115 - kept open for faulthandler lifetime
            atexit.register(_CRASH_LOG_FH.close)
        faulthandler.enable(file=_CRASH_LOG_FH)
    except OSError:
        pass

    import customtkinter as ctk

    from booksort.runtime.process_manager import DashboardProcessManager
    from booksort.ui import desktop_app as ui
    from booksort.web import server_app as dash

    auto_start_web = str(os.environ.get("BOOKSORT_AUTO_START_WEB") or "").strip() == "1"
    dash_mgr = None
    if auto_start_web:
        dash_host = (os.environ.get("BOOKSORT_DASHBOARD_HOST") or "127.0.0.1").strip() or "127.0.0.1"
        bundled_tpl = os.path.join(bundle_dir, "web_templates")
        if str(os.environ.get("BOOKSORT_DASHBOARD_INPROCESS") or "").strip() == "1":
            dash.ensure_dashboard_running(host=dash_host, port=8080, open_browser=False)
        else:
            try:
                dash_mgr = DashboardProcessManager()
                dash_mgr.start(
                    host=dash_host,
                    port=8080,
                    data_dir=data_dir,
                    templates_dir=bundled_tpl if os.path.isdir(bundled_tpl) else "",
                )
            except (OSError, RuntimeError):
                try:
                    dash.ensure_dashboard_running(host=dash_host, port=8080, open_browser=False)
                except (OSError, ValueError):
                    _LOG.debug("Ignoring fallback dashboard start error", exc_info=True)

    try:
        from booksort.hardware import phone_cam_server as pcs

        pcs.ensure_phone_cam_running()
    except (OSError, RuntimeError):
        _LOG.debug("Ignoring background phone cam start error", exc_info=True)

    root = ctk.CTk()
    for ico in (
        os.path.join(bundle_dir, "booksort_app.ico"),
        os.path.join(data_dir, "booksort_app.ico"),
    ):
        if os.path.isfile(ico):
            try:
                root.iconbitmap(ico)
                break
            except (OSError, RuntimeError):
                _LOG.debug("Ignoring iconbitmap error", exc_info=True)

    try:
        ui.ModernBookSortApp(root)
        root.mainloop()
    finally:
        if dash_mgr is not None:
            dash_mgr.stop()


if __name__ == "__main__":
    main()
