# -*- coding: utf-8 -*-
"""Khởi chạy Web Dashboard trong tiến trình riêng biệt để giảm tranh chấp GIL với Desktop UI/Serial."""

import atexit
import logging
import multiprocessing
import os
import socket
import threading

_LOG = logging.getLogger(__name__)


def _is_port_open(host: str, port: int, timeout: float = 0.15) -> bool:
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    try:
        with socket.create_connection((probe_host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _run_dashboard_worker(host: str, port: int, data_dir: str, templates_dir: str = ""):
    """Worker chạy trong tiến trình con (spawn-safe trên Windows)."""
    if data_dir:
        os.environ["BOOKSORT_DATA_DIR"] = data_dir
        try:
            os.chdir(data_dir)
        except OSError:
            _LOG.debug("Bỏ qua lỗi (%s:27)", __name__, exc_info=True)
    logging.getLogger("werkzeug").setLevel(logging.ERROR)

    from booksort.web import server_app as dash
    from booksort.web.server import create_wsgi_server, run_server_forever

    if templates_dir and os.path.isdir(templates_dir):
        dash.TEMPLATES_DIR = templates_dir
    if not dash._is_loopback_host(host) and not dash._required_admin_pin_for_dir(data_dir):
        print("[Dashboard] Từ chối bind LAN khi chưa cấu hình BOOKSORT_ADMIN_PIN.")
        return
    app = dash.create_app()
    srv, backend = create_wsgi_server(host, int(port), app, threads=8)
    print(f"[Dashboard] Serving via {backend} at http://{host}:{port}")
    run_server_forever(srv, backend)


class DashboardProcessManager:
    """Quản lý vòng đời tiến trình con cho Web Dashboard."""

    def __init__(self, worker_fn=None):
        self._lock = threading.RLock()
        self._proc = None
        self._worker_fn = worker_fn or _run_dashboard_worker
        self._atexit_registered = False

    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.is_alive()

    def start(
        self,
        host: str = "127.0.0.1",
        port: int = 8080,
        data_dir: str = "",
        templates_dir: str = "",
        in_process: bool = False,
    ) -> str:
        url = f"http://{host}:{port}"
        if str(host or "").strip().lower() not in ("127.0.0.1", "localhost", "::1"):
            from booksort.web import server_app as _dash
            if not _dash._required_admin_pin_for_dir(data_dir):
                raise ValueError("Không thể mở dashboard ra LAN khi chưa cấu hình mã PIN quản trị (BOOKSORT_ADMIN_PIN).")
        with self._lock:
            if _is_port_open(host, port):
                return url

            if in_process or os.environ.get("BOOKSORT_DASHBOARD_INPROCESS") == "1":
                from booksort.web import server_app as dash
                dash.ensure_dashboard_running(host=host, port=port, open_browser=False)
                return url

            if self.is_running():
                return url

            ctx = multiprocessing.get_context("spawn")
            proc = ctx.Process(
                target=self._worker_fn,
                args=(host, int(port), data_dir, templates_dir),
                daemon=True,
                name="BookSortDashboard",
            )
            proc.start()
            self._proc = proc
            if not self._atexit_registered:
                atexit.register(self.stop)
                self._atexit_registered = True
            return url

    def stop(self, timeout: float = 2.0):
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is None:
            return
        try:
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=timeout)
                if proc.is_alive() and hasattr(proc, "kill"):
                    proc.kill()
                    proc.join(timeout=1.0)
            if not proc.is_alive() and hasattr(proc, "close"):
                proc.close()
        except (OSError, ValueError, RuntimeError, AttributeError):
            _LOG.debug("Bỏ qua lỗi (%s:97)", __name__, exc_info=True)
