# -*- coding: utf-8 -*-
"""Pytest isolation guard: prevents tests from mutating live workspace files or making live HTTP calls."""

import atexit
import os
import shutil
import tempfile
import urllib.parse

import pytest

# Create a dedicated temp data dir before any test module imports app modules.
_PREV_DATA_DIR = os.environ.get("BOOKSORT_DATA_DIR")
_PYTEST_DATA_DIR = tempfile.mkdtemp(prefix="booksort_pytest_")
os.environ["BOOKSORT_DATA_DIR"] = _PYTEST_DATA_DIR
os.environ.setdefault("BOOKSORT_DISABLE_CLOUD_LIVE_PUSH", "1")
os.environ.setdefault("BOOKSORT_DISABLE_REAL_DB_LOG", "1")


def _cleanup_pytest_data_dir():
    try:
        import sys
        ldb = sys.modules.get("booksort.library.db")
        if ldb is not None and hasattr(ldb, "close_shared_db"):
            ldb.close_shared_db()
        dbg = sys.modules.get("booksort.core.debug_logger")
        if dbg is not None:
            logger = getattr(dbg, "_LOGGER", None)
            if logger is not None:
                for h in list(logger.handlers):
                    try:
                        h.close()
                    except Exception:
                        pass
                    logger.removeHandler(h)
                dbg._LOGGER = None
    except Exception:
        pass
    shutil.rmtree(_PYTEST_DATA_DIR, ignore_errors=True)
    if _PREV_DATA_DIR is None:
        os.environ.pop("BOOKSORT_DATA_DIR", None)
    else:
        os.environ["BOOKSORT_DATA_DIR"] = _PREV_DATA_DIR


atexit.register(_cleanup_pytest_data_dir)


@pytest.fixture(autouse=True)
def _block_live_external_http(monkeypatch):
    """Block accidental unmocked external HTTP calls during pytest (allow loopback)."""
    if os.environ.get("BOOKSORT_ALLOW_LIVE_HTTP") == "1":
        return
    import requests.sessions

    real_send = requests.sessions.Session.send

    def _guarded_send(self, request, **kwargs):
        url = str(getattr(request, "url", "") or "")
        host = (urllib.parse.urlsplit(url).hostname or "").strip().lower()
        if host in ("", "localhost", "127.0.0.1", "::1") or host.endswith(".local"):
            return real_send(self, request, **kwargs)
        raise requests.exceptions.ConnectionError(
            f"[pytest isolation] Blocked unmocked external HTTP request to host={host}"
        )

    monkeypatch.setattr(requests.sessions.Session, "send", _guarded_send)


@pytest.fixture(autouse=True)
def _assert_global_state_restored():
    """Fail immediately if a test leaks cwd, BOOKSORT_DATA_DIR, or server_app.TEMPLATES_DIR."""
    import sys

    prev_cwd = os.getcwd()
    prev_data_dir = os.environ.get("BOOKSORT_DATA_DIR")
    server_app = sys.modules.get("booksort.web.server_app")
    prev_templates_dir = getattr(server_app, "TEMPLATES_DIR", None) if server_app is not None else None
    had_server_app = server_app is not None

    yield

    cur_cwd = os.getcwd()
    cur_data_dir = os.environ.get("BOOKSORT_DATA_DIR")
    cur_server_app = sys.modules.get("booksort.web.server_app")
    cur_templates_dir = getattr(cur_server_app, "TEMPLATES_DIR", None) if cur_server_app is not None else None

    leaks = []
    if cur_cwd != prev_cwd:
        leaks.append(f"cwd changed: {prev_cwd!r} -> {cur_cwd!r}")
        os.chdir(prev_cwd)
    if cur_data_dir != prev_data_dir:
        leaks.append(f"BOOKSORT_DATA_DIR changed: {prev_data_dir!r} -> {cur_data_dir!r}")
        if prev_data_dir is None:
            os.environ.pop("BOOKSORT_DATA_DIR", None)
        else:
            os.environ["BOOKSORT_DATA_DIR"] = prev_data_dir
    if had_server_app and cur_templates_dir != prev_templates_dir:
        leaks.append(f"server_app.TEMPLATES_DIR changed: {prev_templates_dir!r} -> {cur_templates_dir!r}")
        cur_server_app.TEMPLATES_DIR = prev_templates_dir

    if leaks:
        pytest.fail("[pytest isolation] Test leaked global state: " + "; ".join(leaks))
