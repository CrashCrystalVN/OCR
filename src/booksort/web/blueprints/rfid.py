# -*- coding: utf-8 -*-
"""Blueprint for RFID reader latest event and tag CRUD."""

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


def create_rfid_blueprint(ctx, sa) -> Blueprint:
    bp = Blueprint("booksort_rfid", __name__)

    def _enrich_rfid_tag(tag_obj):
        if isinstance(tag_obj, dict) and isinstance(tag_obj.get("active_loans"), list):
            for al in tag_obj["active_loans"]:
                al["borrow_image_url"] = ctx.scan_url(al.get("borrow_image") or al.get("book_cover_image") or "")
        return tag_obj

    @bp.get("/api/rfid/latest")
    def api_rfid_latest():
        try:
            with ctx.db.transaction() as conn:
                row = conn.execute(
                    "SELECT id, created_at, details_json FROM system_events WHERE code IN ('RFID_TAP', 'RFID_SCAN') ORDER BY id DESC LIMIT 1"
                ).fetchone()
            if row:
                d = json.loads(row["details_json"] or "{}") if row["details_json"] else {}
                uid = str(d.get("uid") or "").strip().upper()
                tag = _enrich_rfid_tag(ctx.db.get_rfid_tag(uid)) if uid else None
                return jsonify({"ok": True, "event_id": int(row["id"]), "uid": uid, "ts": row["created_at"], "tag": tag})
        except (sqlite3.Error, json.JSONDecodeError, ValueError, TypeError, KeyError, AttributeError) as exc:
            _LOG.warning("Lỗi đọc sự kiện RFID mới nhất: %s", exc, exc_info=True)
        return jsonify({"ok": True, "event_id": 0, "uid": "", "ts": "", "tag": None})

    @bp.get("/api/rfid/tags")
    def api_list_rfid_tags():
        items = ctx.db.list_rfid_tags(
            q=request.args.get("q", ""),
            tag_type=request.args.get("type", ""),
            limit=max(1, min(1000, sa._safe_int(request.args.get("limit"), 200))),
        )
        return jsonify({"ok": True, "items": items})

    @bp.get("/api/rfid/tags/<uid>")
    def api_get_rfid_tag(uid):
        tag = _enrich_rfid_tag(ctx.db.get_rfid_tag(uid))
        return jsonify({"ok": True, "found": bool(tag), "tag": tag})

    @bp.post("/api/rfid/tags")
    def api_upsert_rfid_tag():
        body = request.get_json(silent=True) or {}
        uid = str(body.get("uid") or "").strip()
        if not uid:
            return jsonify({"ok": False, "error": "Thiếu UID thẻ RFID"}), 400
        try:
            tag = ctx.db.upsert_rfid_tag(
                uid=uid,
                tag_type=body.get("tag_type", "borrower"),
                book_id=body.get("book_id"),
                book_title=body.get("book_title", ""),
                author=body.get("author", ""),
                dkcb_code=body.get("dkcb_code", ""),
                shelf_location=body.get("shelf_location", ""),
                borrower_name=body.get("borrower_name", ""),
                borrower_class=body.get("borrower_class", ""),
                borrower_code=body.get("borrower_code", ""),
                notes=body.get("notes", ""),
            )
            return jsonify({"ok": True, "tag": _enrich_rfid_tag(tag)})
        except (sqlite3.Error, ValueError, TypeError, KeyError, LookupError, RuntimeError) as e:
            return jsonify({"ok": False, "error": sa._client_error(e)}), 400

    @bp.delete("/api/rfid/tags/<uid>")
    def api_delete_rfid_tag(uid):
        deleted = ctx.db.delete_rfid_tag(uid)
        return jsonify({"ok": True, "deleted": deleted})

    return bp
