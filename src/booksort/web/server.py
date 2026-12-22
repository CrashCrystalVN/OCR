# -*- coding: utf-8 -*-
"""WSGI server helper: defaults to Waitress, falling back to Werkzeug only when requested."""

from __future__ import annotations

import logging
import os
import threading
from typing import Any

from werkzeug.serving import make_server

_LOG = logging.getLogger(__name__)


def create_wsgi_server(host: str, port: int, app: Any, threads: int = 8) -> tuple[Any, str]:
    """Create a threaded WSGI server (Waitress by default, Werkzeug if BOOKSORT_USE_WERKZEUG=1)."""
    use_werkzeug = str(os.environ.get("BOOKSORT_USE_WERKZEUG") or "").strip() == "1"
    if not use_werkzeug:
        try:
            from waitress.server import create_server as waitress_create_server

            srv = waitress_create_server(app, host=host, port=port, threads=max(4, int(threads)))
            return srv, "waitress"
        except ImportError:
            _LOG.warning("Waitress is not installed; falling back to Werkzeug dev server.")
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    return make_server(host, port, app, threaded=True), "werkzeug"


def run_server_forever(srv: Any, backend: str) -> None:
    """Run either a Waitress or Werkzeug server until interrupted or closed."""
    if backend == "waitress":
        srv.run()
    else:
        srv.serve_forever()


def shutdown_server(srv: Any) -> None:
    """Stop either a Waitress or Werkzeug server cleanly."""
    if srv is None:
        return
    if hasattr(srv, "close") and not hasattr(srv, "serve_forever"):
        try:
            srv.close()
        except OSError:
            _LOG.debug("Ignoring Waitress close error", exc_info=True)
        return
    if hasattr(srv, "shutdown"):
        try:
            srv.shutdown()
        except OSError:
            _LOG.debug("Ignoring WSGI shutdown error", exc_info=True)
    if hasattr(srv, "server_close"):
        try:
            srv.server_close()
        except OSError:
            _LOG.debug("Ignoring WSGI server_close error", exc_info=True)


def start_server_thread(srv: Any, backend: str) -> threading.Thread:
    """Start WSGI server in a daemon thread."""
    t = threading.Thread(target=run_server_forever, args=(srv, backend), daemon=True, name=f"web-{backend}")
    t.start()
    return t
