# -*- coding: utf-8 -*-
"""Explicit application context holding shared DB, paths, auth/rate-limit state, and cover caches."""

from __future__ import annotations

from dataclasses import dataclass, field
import hmac
import ipaddress
import logging
import os
import secrets
import threading
import time
from typing import Any, Callable
import urllib.parse

from flask import request

_LOG = logging.getLogger(__name__)


@dataclass
class WebAppContext:
    """Explicit state container injected into every Flask Blueprint (replaces implicit closures)."""

    db: Any
    load_runtime_cfg: Callable[[str], dict]
    scans_root: str = ""
    backups_root: str = ""
    pin_fail_lock: threading.Lock = field(default_factory=threading.Lock)
    pin_fails: dict[str, list[float]] = field(default_factory=dict)
    pin_fails_max: int = 1024
    pin_sessions_lock: threading.Lock = field(default_factory=threading.Lock)
    pin_sessions: dict[str, float] = field(default_factory=dict)
    pin_sessions_max: int = 256
    pin_session_ttl: int = 12 * 3600
    cover_cache_lock: threading.Lock = field(default_factory=threading.Lock)
    cover_rebuild_lock: threading.Lock = field(default_factory=threading.Lock)
    cover_public_cache: dict[str, Any] = field(default_factory=lambda: {"ts": 0.0, "names": set()})
    pin_cfg_lock: threading.Lock = field(default_factory=threading.Lock)
    pin_cfg_cache: dict[str, Any] = field(default_factory=lambda: {"key": None, "pin": ""})

    def __post_init__(self) -> None:
        if not self.scans_root:
            self.scans_root = os.path.join(self.db.base_dir, "scans")
        if not self.backups_root:
            self.backups_root = os.path.join(self.db.base_dir, "backups")

    @staticmethod
    def scan_url(rel_or_abs: str) -> str:
        name = os.path.basename(rel_or_abs or "")
        return f"/scans/{urllib.parse.quote(name)}" if name else ""

    def required_admin_pin(self) -> str:
        env_pin = str(os.environ.get("BOOKSORT_ADMIN_PIN") or "").strip()
        if env_pin:
            return env_pin
        cfg_paths = (
            os.path.join(self.db.base_dir, "config.json"),
            os.path.join(self.db.base_dir, "secrets.local.json"),
        )
        key_parts = []
        for cp in cfg_paths:
            try:
                key_parts.append((cp, os.path.getmtime(cp)))
            except OSError:
                key_parts.append((cp, 0.0))
        cache_key = tuple(key_parts)
        with self.pin_cfg_lock:
            if self.pin_cfg_cache["key"] == cache_key:
                return str(self.pin_cfg_cache["pin"] or "")
        raw_cfg = self.load_runtime_cfg(self.db.base_dir)
        pin = str(raw_cfg.get("admin_pin") or "").strip()
        with self.pin_cfg_lock:
            self.pin_cfg_cache["key"] = cache_key
            self.pin_cfg_cache["pin"] = pin
        return pin

    @staticmethod
    def remote_is_local() -> bool:
        remote = str(request.remote_addr or "").strip()
        return remote in ("", "127.0.0.1", "::1", "::ffff:127.0.0.1")

    def pin_session_valid(self, tok: str) -> bool:
        if not tok:
            return False
        now_s = time.time()
        with self.pin_sessions_lock:
            exp = self.pin_sessions.get(tok)
            if not exp:
                return False
            if exp < now_s:
                self.pin_sessions.pop(tok, None)
                return False
            return True

    def create_pin_session(self) -> str:
        tok = secrets.token_urlsafe(32)
        now_s = time.time()
        with self.pin_sessions_lock:
            for k in [k for k, v in self.pin_sessions.items() if v < now_s]:
                self.pin_sessions.pop(k, None)
            while len(self.pin_sessions) >= self.pin_sessions_max:
                oldest_tok = min(self.pin_sessions, key=lambda k: self.pin_sessions[k])
                self.pin_sessions.pop(oldest_tok, None)
            self.pin_sessions[tok] = now_s + self.pin_session_ttl
        return tok

    def revoke_pin_session(self, tok: str) -> None:
        if tok:
            with self.pin_sessions_lock:
                self.pin_sessions.pop(tok, None)

    def pin_locked(self, remote: str, now_m: float) -> bool:
        with self.pin_fail_lock:
            fails = [t for t in self.pin_fails.get(remote, []) if (now_m - t) < 60.0]
            if fails:
                self.pin_fails[remote] = fails
            else:
                self.pin_fails.pop(remote, None)
            return len(fails) >= 8

    def verify_pin_value(self, got: str, req_pin: str) -> tuple[int, str]:
        """Verify PIN with shared rate limiting for login, header auth, and /scans."""
        remote = str(request.remote_addr or "local").strip() or "local"
        now_m = time.monotonic()
        if self.pin_locked(remote, now_m):
            return 429, "Quá nhiều lần nhập sai mã PIN, vui lòng thử lại sau 60s"
        if not got or not hmac.compare_digest(got.encode("utf-8"), req_pin.encode("utf-8")):
            with self.pin_fail_lock:
                if remote not in self.pin_fails and len(self.pin_fails) >= self.pin_fails_max:
                    stale = [
                        k for k, ts in self.pin_fails.items()
                        if not ts or (now_m - max(ts)) >= 60.0
                    ]
                    for k in stale:
                        self.pin_fails.pop(k, None)
                    while len(self.pin_fails) >= self.pin_fails_max:
                        oldest_ip = min(self.pin_fails, key=lambda k: max(self.pin_fails[k]) if self.pin_fails[k] else 0.0)
                        self.pin_fails.pop(oldest_ip, None)
                lst = [t for t in self.pin_fails.get(remote, []) if (now_m - t) < 60.0]
                lst.append(now_m)
                self.pin_fails[remote] = lst
            return 401, "Mã PIN Thủ thư không đúng"
        with self.pin_fail_lock:
            self.pin_fails.pop(remote, None)
        return 0, ""

    def scan_auth_result(self, req_pin: str) -> tuple[bool, int]:
        if not req_pin:
            return True, 200
        got_hdr = str(request.headers.get("X-Admin-Pin") or "").strip()
        if got_hdr:
            st, _msg = self.verify_pin_value(got_hdr, req_pin)
            return (st == 0), st
        return self.pin_session_valid(str(request.cookies.get("booksort_pin") or "").strip()), 200

    @staticmethod
    def _extract_hostname(raw_host: str) -> str:
        raw = str(raw_host or "").strip()
        if not raw or "," in raw or any(ch.isspace() or ord(ch) < 32 for ch in raw):
            return ""
        try:
            parsed = urllib.parse.urlsplit(f"//{raw}")
            if parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
                return ""
            _ = parsed.port  # validate port range / syntax
            host = (parsed.hostname or "").strip().lower()
        except ValueError:
            return ""
        return host

    @staticmethod
    def _is_ip_literal(hostname: str) -> bool:
        try:
            ipaddress.ip_address(hostname)
            return True
        except ValueError:
            return False

    def host_allowed(self, allow_ip_literals: bool = False) -> bool:
        """Allow loopback hosts, BOOKSORT_ALLOWED_HOSTS, and (only when PIN is set) raw IP literals."""
        hostname = self._extract_hostname(str(request.host or ""))
        if not hostname:
            return False
        allowed = {"127.0.0.1", "localhost", "::1"}
        extra_raw = str(os.environ.get("BOOKSORT_ALLOWED_HOSTS") or "")
        for item in extra_raw.split(","):
            cand = self._extract_hostname(item)
            if cand and cand != "*":
                allowed.add(cand)
        if hostname in allowed:
            return True
        if allow_ip_literals and self._is_ip_literal(hostname):
            return True
        return False

    @staticmethod
    def origin_allowed() -> bool:
        sec_fetch = str(request.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch == "cross-site":
            return False
        origin = str(request.headers.get("Origin") or "").strip()
        if not origin:
            return True
        if origin.lower() == "null":
            return False
        try:
            parsed = urllib.parse.urlsplit(origin)
            if parsed.scheme.lower() not in ("http", "https"):
                return False
            if parsed.username or parsed.password:
                return False
            return parsed.netloc.lower() == str(request.host or "").strip().lower()
        except ValueError:
            return False

    def public_cover_names(self) -> set[str]:
        """Filenames allowed without PIN: book covers + recent catalog/Judge scan photos."""
        with self.cover_cache_lock:
            if (time.monotonic() - float(self.cover_public_cache.get("ts") or 0.0)) < 60.0:
                return set(self.cover_public_cache.get("names") or set())
        with self.cover_rebuild_lock:
            with self.cover_cache_lock:
                if (time.monotonic() - float(self.cover_public_cache.get("ts") or 0.0)) < 60.0:
                    return set(self.cover_public_cache.get("names") or set())
            names: set[str] = set()
            try:
                with self.db.transaction() as conn:
                    for r in conn.execute("SELECT cover_image FROM books WHERE COALESCE(cover_image,'') <> ''").fetchall():
                        nm = os.path.basename(str(r["cover_image"] or "").strip())
                        if nm:
                            names.add(nm)
                    for r in conn.execute(
                        "SELECT image_path FROM scans ORDER BY scanned_at DESC, id DESC LIMIT 150"
                    ).fetchall():
                        nm = os.path.basename(str(r["image_path"] or "").strip())
                        if nm:
                            names.add(nm)
            except Exception as exc:  # noqa: BLE001 - preserve graceful fallback if DB read fails transiently
                _LOG.debug("Không lấy được danh sách ảnh công khai (%s)", exc, exc_info=True)
            with self.cover_cache_lock:
                self.cover_public_cache["ts"] = time.monotonic()
                self.cover_public_cache["names"] = names
            return set(names)

    def stats_admin_ok(self) -> bool:
        """Check whether the current request is authorized to view admin-only statistics."""
        req_pin = self.required_admin_pin()
        if not req_pin:
            return self.remote_is_local()
        got_hdr = str(request.headers.get("X-Admin-Pin") or "").strip()
        if got_hdr:
            st, _msg = self.verify_pin_value(got_hdr, req_pin)
            return st == 0
        return self.pin_session_valid(str(request.cookies.get("booksort_pin") or "").strip())
