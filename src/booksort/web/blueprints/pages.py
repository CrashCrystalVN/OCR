# -*- coding: utf-8 -*-
"""Blueprint for HTML pages, judge live feed, seed covers, and protected scan images."""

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


def create_pages_blueprint(ctx, sa) -> Blueprint:
    bp = Blueprint("booksort_pages", __name__)

    @bp.route("/")
    @bp.route("/admin")
    @bp.route("/index.html")
    def index():
        q_ui = str(request.args.get("ui") or "").strip().lower()
        if q_ui in ("classic", "refined"):
            mode = q_ui
        else:
            cfg = sa._load_runtime_cfg(ctx.db.base_dir)
            raw_m = str(cfg.get("web_ui_mode") or "refined").strip().lower()
            mode = "classic" if raw_m == "classic" else "refined"
        return render_template("index.html", ui_mode=mode)

    @bp.route("/public")
    @bp.route("/user")
    def public_portal():
        return render_template("public.html")

    @bp.route("/judge")
    @bp.route("/live")
    def judge_portal():
        return render_template("judge.html")

    @bp.get("/api/judge/live")
    def api_judge_live():
        return jsonify(sa.build_judge_live_payload(ctx.db))


    @bp.get("/seed-covers/<path:filename>")
    def serve_seed_cover(filename):
        safe_name = os.path.basename(str(filename or ""))
        if not safe_name or safe_name != filename:
            return Response("Not Found", status=404)
        seed_root = os.path.realpath(os.path.join(ctx.db.base_dir, "seed_covers"))
        full_p = os.path.realpath(os.path.join(seed_root, safe_name))
        if not full_p.startswith(seed_root + os.sep) or not os.path.isfile(full_p):
            return Response("Not Found", status=404)
        resp = send_from_directory(seed_root, safe_name)
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    @bp.route("/statistics")
    @bp.route("/stats")
    def statistics_page():
        if not ctx.stats_admin_ok():
            return Response(
                "<!doctype html><html lang='vi'><meta charset='utf-8'>"
                "<title>Cần mã PIN Thủ thư</title>"
                "<body style='font-family:system-ui,sans-serif;background:#0b2545;color:#e8f1f8;"
                "margin:0;display:flex;min-height:100vh;align-items:center;justify-content:center;text-align:center'>"
                "<div><h1>Trang Thống kê cần đăng nhập</h1>"
                "<p>Vui lòng đăng nhập bằng mã PIN Thủ thư rồi mở lại trang Thống kê.</p>"
                "<p><a style='color:#2dd4bf' href='/admin'>Quay lại trang quản trị</a></p></div></body></html>",
                status=401,
                mimetype="text/html; charset=utf-8",
            )
        return render_template("statistics.html")

    @bp.get("/scans/<path:filename>")
    def serve_scan_image(filename: str):
        safe_name = os.path.basename(filename)
        if safe_name != filename:
            return Response("Not Found", status=404)
        req_pin = ctx.required_admin_pin()
        is_public_cover = False
        if req_pin:
            authed, auth_st = ctx.scan_auth_result(req_pin)
            if not authed:
                if auth_st == 429:
                    return Response("Too Many Requests", status=429, mimetype="text/plain")
                # Không có header PIN sai: ảnh công khai (bìa/catalog/Judge) vẫn xem được;
                # ảnh nội bộ khác thì trả 401 trước khi kiểm tra tồn tại để tránh dò tên file.
                sent_pin_header = bool(str(request.headers.get("X-Admin-Pin") or "").strip())
                if sent_pin_header or safe_name not in ctx.public_cover_names():
                    return Response("Unauthorized", status=401, mimetype="text/plain")
                is_public_cover = True
        else:
            if not ctx.remote_is_local():
                return Response("Forbidden", status=403, mimetype="text/plain")
            is_public_cover = True
        full_p = os.path.realpath(os.path.join(ctx.scans_root, safe_name))
        if not full_p.startswith(os.path.realpath(ctx.scans_root) + os.sep) or not os.path.isfile(full_p):
            return Response("Not Found", status=404)
        resp = send_from_directory(ctx.scans_root, safe_name)
        resp.headers["Cache-Control"] = "public, max-age=3600" if is_public_cover else "private, no-store"
        return resp

    return bp
