# -*- coding: utf-8 -*-
"""Blueprint for learned AI memory and library inventory matrix."""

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


def _sanitize_log_text(val: object, limit: int = 160) -> str:
    """Loại bỏ CR/LF và ký tự điều khiển trước khi ghi log để chống log injection."""
    cleaned = str(val or "").replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", cleaned).strip()
    return cleaned[:limit]


def create_inventory_blueprint(ctx, sa) -> Blueprint:
    bp = Blueprint("booksort_inventory", __name__)

    @bp.get("/api/learned")
    def api_list_learned():
        return jsonify({"items": ctx.db.list_learned()})

    @bp.delete("/api/learned/<int:pattern_id>")
    def api_delete_learned(pattern_id: int):
        if not ctx.db.delete_learned(pattern_id):
            return jsonify({"ok": False, "error": "Không tìm thấy mẫu học"}), 404
        return jsonify({"ok": True})

    @bp.post("/api/learned/seed-cover")
    def api_seed_cover_learned():
        """Nạp trước mẫu ảnh bìa + nhãn từ Web Dashboard vào SQLite, learned_books.json và kho books."""
        body = request.form if request.files else (request.get_json(silent=True) or {})
        title = str(body.get("title") or "").strip()
        target_bin = str(body.get("target_bin") or "PASS").strip().upper()
        if len(title) < 2:
            return jsonify({"ok": False, "error": "Tên sách phải có ít nhất 2 ký tự"}), 400
        if target_bin not in ("1R", "2R", "PASS"):
            return jsonify({"ok": False, "error": "Ngăn phân loại không hợp lệ (1R/2R/PASS)"}), 400
        raw_cfg = sa._load_runtime_cfg(ctx.db.base_dir)
        mk = str(body.get("mode_key") or raw_cfg.get("active_mode") or "mode1").strip().lower()
        if mk not in ("mode1", "mode2", "mode3", "mode4", "mode5", "mode6"):
            mk = "mode1"

        os.makedirs(ctx.scans_root, exist_ok=True)
        img_rel = ""
        if "image" in request.files and request.files["image"].filename:
            f = request.files["image"]
            raw = f.read()
            import cv2
            import numpy as np
            decoded = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR) if raw else None
            if decoded is None or getattr(decoded, "size", 0) == 0:
                return jsonify({"ok": False, "error": "Tệp ảnh bìa không hợp lệ"}), 400
            if (decoded.shape[0] * decoded.shape[1]) > 20_000_000:
                return jsonify({"ok": False, "error": "Ảnh bìa quá lớn (tối đa 20 MP)"}), 413
            ok_enc, jbuf = cv2.imencode(".jpg", decoded, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            if not ok_enc:
                return jsonify({"ok": False, "error": "Không mã hóa được ảnh bìa"}), 500
            fname = f"seed_{int(time.time() * 1000)}.jpg"
            abs_p = os.path.join(ctx.scans_root, fname)
            with open(abs_p, "wb") as out_fh:
                out_fh.write(jbuf.tobytes())
            img_rel = f"scans/{fname}"
        else:
            scan_id = sa._safe_int(body.get("scan_id"), 0)
            if scan_id:
                sc = ctx.db.get_scan_detail(scan_id)
                if sc and sc.get("image_path") and ctx.db._resolve_scan_image_abs(sc.get("image_path")):
                    img_rel = str(sc.get("image_path"))
        if not img_rel:
            return jsonify({"ok": False, "error": "Cần chọn ảnh bìa sách hoặc scan_id hợp lệ"}), 400

        ctx.db.upsert_learned(title, target_bin, source="web", mode_key=mk)
        subj, gr = sa.blookup.infer_subject_and_grade(title)
        book_rec = None
        try:
            book_rec = ctx.db.ensure_seed_book({
                "title": title,
                "subject": subj,
                "grade": gr,
                "default_bin": target_bin,
                "source": "seed_cover",
                "cover_image": img_rel,
                "total_copies": 1,
                "available_copies": 1,
            })
        except (sqlite3.Error, ValueError, TypeError, OSError) as exc:
            safe_title = _sanitize_log_text(title)
            safe_err = _sanitize_log_text(exc)
            _LOG.warning("Không thể lưu bản ghi seed_cover cho '%s': %s", safe_title, safe_err, exc_info=True)
            book_rec = None
        ctx.db.log_event(
            "INFO", "DB", "SEED_COVER_ADDED",
            f"Web nạp mẫu bìa '{title[:60]}' -> {target_bin} ({mk.upper()})",
            {"title": title, "target_bin": target_bin, "mode_key": mk, "image_path": img_rel},
        )
        return jsonify({
            "ok": True,
            "title": title,
            "target_bin": target_bin,
            "mode_key": mk,
            "image_path": img_rel,
            "image_url": ctx.scan_url(img_rel),
            "book_id": book_rec.get("id") if isinstance(book_rec, dict) else None,
        }), 201

    # ---------------- INVENTORY ----------------
    @bp.get("/api/inventory")
    def api_get_inventory():
        return jsonify({"items": ctx.db.get_inventory_matrix()})

    @bp.put("/api/inventory")
    def api_put_inventory():
        body = request.get_json(silent=True) or {}
        try:
            res = ctx.db.set_inventory(
                subject=body.get("subject", ""),
                grade=body.get("grade", ""),
                quantity=body.get("quantity"),
                delta=body.get("delta"),
            )
            return jsonify({"ok": True, "item": res})
        except ValueError as e:
            return jsonify({"ok": False, "error": sa._client_error(e)}), 400

    return bp
