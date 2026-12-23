# -*- coding: utf-8 -*-
"""Blueprint for admin PIN login/logout and web UI mode toggle."""

from __future__ import annotations

import csv
import gzip
import hmac
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import statistics
import threading
import time
import unicodedata
import urllib.parse

from flask import Blueprint, Response, jsonify, render_template, request, send_from_directory

_LOG = logging.getLogger(__name__)


def create_auth_blueprint(ctx, sa) -> Blueprint:
    bp = Blueprint("booksort_auth", __name__)

    @bp.post("/api/admin/login")
    def api_admin_login():
        if not ctx.origin_allowed():
            return jsonify({"ok": False, "error": "Nguồn yêu cầu không hợp lệ (Origin bị từ chối)"}), 403
        req_pin = ctx.required_admin_pin()
        if not req_pin:
            return jsonify({"ok": True, "pin_required": False}), 200
        body = request.get_json(silent=True) or {}
        got = str(request.headers.get("X-Admin-Pin") or body.get("pin") or "").strip()
        st, err_msg = ctx.verify_pin_value(got, req_pin)
        if st:
            return jsonify({"ok": False, "error": err_msg}), st
        tok = ctx.create_pin_session()
        resp = jsonify({"ok": True})
        secure_cookie = bool(request.is_secure) or str(os.environ.get("BOOKSORT_HTTPS") or "").strip() == "1"
        resp.set_cookie(
            "booksort_pin", tok,
            max_age=ctx.pin_session_ttl,
            httponly=True,
            samesite="Strict",
            secure=secure_cookie,
            path="/",
        )
        return resp

    @bp.post("/api/admin/logout")
    def api_admin_logout():
        tok = str(request.cookies.get("booksort_pin") or "").strip()
        ctx.revoke_pin_session(tok)
        resp = jsonify({"ok": True})
        resp.delete_cookie("booksort_pin", path="/")
        return resp

    @bp.get("/api/web-ui-mode")
    def api_get_web_ui_mode():
        cfg = sa._load_runtime_cfg(ctx.db.base_dir)
        raw_m = str(cfg.get("web_ui_mode") or "refined").strip().lower()
        mode = "classic" if raw_m == "classic" else "refined"
        return jsonify({"ok": True, "mode": mode})

    @bp.put("/api/web-ui-mode")
    def api_set_web_ui_mode():
        body = request.get_json(silent=True) or {}
        mode = str(body.get("mode") or "").strip().lower()
        if mode not in ("refined", "classic"):
            return jsonify({"ok": False, "error": "Chế độ không hợp lệ (chỉ hỗ trợ refined / classic)"}), 400
        cfg_path = os.path.join(ctx.db.base_dir, "config.json")
        raw_cfg = sa._read_json(cfg_path, {})
        if not isinstance(raw_cfg, dict):
            raw_cfg = {}
        raw_cfg["web_ui_mode"] = mode
        try:
            from booksort.vision import gemini_vision as gv
            gv.save_app_config(cfg_path, raw_cfg)
        except (ImportError, OSError, ValueError, TypeError, RuntimeError):
            if not sa._write_config_atomic_fallback(cfg_path, raw_cfg):
                return jsonify({"ok": False, "error": "Không lưu được config.json"}), 500
        return jsonify({"ok": True, "mode": mode})

    return bp
