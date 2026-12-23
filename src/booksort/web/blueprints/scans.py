# -*- coding: utf-8 -*-
"""Blueprint for scan history, metadata editing, enrichment, verification, and save-to-book."""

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


def create_scans_blueprint(ctx, sa) -> Blueprint:
    bp = Blueprint("booksort_scans", __name__)

    def _decorate_scan(item: dict) -> dict:
        if "metadata" not in item:
            try:
                item["metadata"] = json.loads(item.get("metadata_json") or "{}")
            except (json.JSONDecodeError, TypeError, ValueError):
                item["metadata"] = {}
        meta = item["metadata"] if isinstance(item["metadata"], dict) else {}
        img_name = os.path.basename(item.get("image_path") or "")
        has_local = bool(img_name and os.path.isfile(os.path.join(ctx.scans_root, img_name)))
        drive_file_id = str(meta.get("drive_file_id") or "").strip()
        drive_url = sa._safe_drive_url(meta.get("drive_url") or "")
        if has_local:
            item["image_url"] = f"/scans/{urllib.parse.quote(img_name)}"
            item["storage_state"] = "local+drive" if drive_file_id else "local"
        elif drive_file_id:
            item["image_url"] = f"https://drive.google.com/thumbnail?id={urllib.parse.quote(drive_file_id)}&sz=w800"
            item["storage_state"] = "drive"
        else:
            item["image_url"] = ""
            item["storage_state"] = ""
        item["drive_file_id"] = drive_file_id
        item["drive_url"] = drive_url
        c = float(item.get("ocr_conf") or 0.0)
        item["ocr_conf_pct"] = round(c * 100, 1) if c <= 1.0 else round(c, 1)
        return item

    @bp.get("/api/scans")
    def api_list_scans():
        data = ctx.db.list_scans(
            q=request.args.get("q", ""),
            bin_filter=request.args.get("bin", ""),
            mode_filter=request.args.get("mode", ""),
            page=max(1, sa._safe_int(request.args.get("page"), 1)),
            per_page=max(1, min(200, sa._safe_int(request.args.get("per_page"), 30))),
        )
        data["items"] = [_decorate_scan(it) for it in data["items"]]
        return jsonify(data)

    @bp.get("/api/scans/<int:scan_id>")
    def api_get_scan_detail(scan_id: int):
        detail = ctx.db.get_scan_detail(scan_id)
        if not detail:
            return jsonify({"ok": False, "error": "Không tìm thấy lượt quét"}), 404
        return jsonify({"ok": True, "item": _decorate_scan(detail)})

    @bp.post("/api/scans/<int:scan_id>/enrich")
    def api_enrich_scan(scan_id: int):
        detail = ctx.db.get_scan_detail(scan_id)
        if not detail:
            return jsonify({"ok": False, "error": "Không tìm thấy lượt quét"}), 404
        raw_cfg = sa._load_runtime_cfg(ctx.db.base_dir)
        gkey = str(raw_cfg.get("google_books_api_key") or "").strip()
        gem_key = str(raw_cfg.get("gemini_api_key") or "").strip()
        gem_model = str(raw_cfg.get("gemini_model") or "gemini-flash-lite-latest").strip()
        cloud_prov = str(raw_cfg.get("cloud_provider") or "gemini").strip().lower()
        or_key = str(raw_cfg.get("openrouter_api_key") or "").strip()
        or_model = str(raw_cfg.get("openrouter_model") or "google/gemini-2.5-flash-lite").strip()
        img_name = os.path.basename(detail.get("image_path") or "")
        img_abs = os.path.join(ctx.scans_root, img_name) if img_name else ""
        query = (detail.get("ocr_text") or "").strip()
        dossier = sa.blookup.enrich_book_dossier(
            query=query,
            image_path=img_abs if os.path.isfile(img_abs) else "",
            google_books_api_key=gkey,
            gemini_api_key=gem_key,
            gemini_model=gem_model,
            timeout=15.0,
            cloud_provider=cloud_prov,
            openrouter_api_key=or_key,
            openrouter_model=or_model,
        )
        updated = ctx.db.update_scan_metadata(scan_id, dossier, mark_reviewed=False)
        ctx.db.log_event(
            "INFO", "DB", "SCAN_ENRICHED",
            f"Đã làm giàu hồ sơ sách lượt quét #{scan_id}: {dossier.get('title', '')[:60]}",
            {"sources": dossier.get("sources", [])},
        )
        return jsonify({"ok": True, "item": _decorate_scan(updated)})

    @bp.put("/api/scans/<int:scan_id>/metadata")
    def api_update_scan_metadata(scan_id: int):
        body = request.get_json(silent=True) or {}
        if isinstance(body, dict) and "drive_url" in body:
            body = dict(body)
            body["drive_url"] = sa._safe_drive_url(body.get("drive_url") or "")
        updated = ctx.db.update_scan_metadata(scan_id, body, merge=True, mark_reviewed=True)
        if not updated:
            return jsonify({"ok": False, "error": "Không tìm thấy lượt quét"}), 404
        ctx.db.log_event(
            "INFO", "DB", "SCAN_META_EDITED",
            f"Người kiểm duyệt đã cập nhật thông tin sách lượt quét #{scan_id}: {body.get('title', '')[:60]}",
        )
        return jsonify({"ok": True, "item": _decorate_scan(updated)})

    @bp.post("/api/scans/<int:scan_id>/save-book")
    def api_save_scan_as_book(scan_id: int):
        body = request.get_json(silent=True) or {}
        dup_action = str(body.pop("duplicate_action", "auto") or "auto")
        try:
            book = ctx.db.save_scan_as_book(scan_id, overrides=body, duplicate_action=dup_action)
            if not book:
                return jsonify({"ok": False, "error": "Không tìm thấy lượt quét"}), 404
            return jsonify({"ok": True, "book": book}), 201
        except ValueError as e:
            return jsonify({"ok": False, "error": sa._client_error(e)}), 400
        except sqlite3.IntegrityError:
            return jsonify({"ok": False, "error": "ISBN của sách bị trùng trong kho"}), 409

    @bp.patch("/api/scans/<int:scan_id>")
    def api_verify_scan(scan_id: int):
        body = request.get_json(silent=True) or {}
        exp = body.get("expected_bin")
        if not exp:
            return jsonify({"ok": False, "error": "Thiếu nhãn ngăn expected_bin (1R/2R/PASS)"}), 400
        try:
            updated = ctx.db.verify_scan(scan_id, exp, teach=bool(body.get("teach", True)))
        except ValueError as e:
            return jsonify({"ok": False, "error": sa._client_error(e)}), 400
        if not updated:
            return jsonify({"ok": False, "error": "Không tìm thấy lượt quét"}), 404
        return jsonify({"ok": True, "item": _decorate_scan(updated)})

    @bp.delete("/api/scans/<int:scan_id>")
    def api_delete_scan(scan_id: int):
        if not ctx.db.delete_scan(scan_id):
            return jsonify({"ok": False, "error": "Không tìm thấy lượt quét"}), 404
        return jsonify({"ok": True})

    return bp
