# -*- coding: utf-8 -*-
"""Blueprint for public catalog, book CRUD, metadata lookup, and search."""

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


_COVER_LOOKUP_SEM = threading.BoundedSemaphore(4)
_COVER_RATE_LOCK = threading.Lock()
_COVER_RATE_HITS: dict[str, list[float]] = {}
_COVER_RATE_LIMIT = 30
_COVER_RATE_WINDOW_S = 60.0


def _cover_lookup_rate_ok(remote: str) -> bool:
    now_m = time.monotonic()
    with _COVER_RATE_LOCK:
        if len(_COVER_RATE_HITS) >= 512 and remote not in _COVER_RATE_HITS:
            stale = [k for k, ts in _COVER_RATE_HITS.items() if not ts or (now_m - max(ts)) >= _COVER_RATE_WINDOW_S]
            for k in stale:
                _COVER_RATE_HITS.pop(k, None)
            if len(_COVER_RATE_HITS) >= 512:
                _COVER_RATE_HITS.pop(next(iter(_COVER_RATE_HITS)), None)
        hits = [t for t in _COVER_RATE_HITS.get(remote, []) if (now_m - t) < _COVER_RATE_WINDOW_S]
        if len(hits) >= _COVER_RATE_LIMIT:
            _COVER_RATE_HITS[remote] = hits
            return False
        hits.append(now_m)
        _COVER_RATE_HITS[remote] = hits
        return True


def create_catalog_blueprint(ctx, sa) -> Blueprint:
    bp = Blueprint("booksort_catalog", __name__)

    @bp.get("/api/public/catalog")
    def api_public_catalog():
        data = ctx.db.get_public_catalog(
            q=request.args.get("q", ""),
            subject=request.args.get("subject", ""),
            grade=request.args.get("grade", ""),
            available_only=request.args.get("available", "") in ("1", "true"),
        )
        for it in data["items"]:
            img_name = os.path.basename(it.get("cover_image") or "")
            real_img_url = (
                f"/scans/{urllib.parse.quote(img_name)}"
                if (img_name and os.path.isfile(os.path.join(ctx.scans_root, img_name)))
                else ""
            )
            pdf_cover_url = sa._match_official_pdf_cover(
                ctx.db.base_dir,
                it.get("title", ""),
                it.get("subject", ""),
                it.get("grade", ""),
            )
            if not pdf_cover_url:
                thumb = str(it.get("thumbnail") or "").strip()
                if thumb.startswith(("http://", "https://")) and not any(pm in thumb for pm in sa._POISONED_COVER_MARKERS) and not sa._is_generic_subject_only(sa._clean_cover_query(it.get("title", ""))):
                    pdf_cover_url = sa._safe_cover_url(thumb)
            if "thumbnail" in it:
                it["thumbnail"] = sa._safe_cover_url(it.get("thumbnail") or "")
            it["real_image_url"] = real_img_url
            it["pdf_cover_url"] = pdf_cover_url
            it["image_url"] = pdf_cover_url or real_img_url
            from booksort.library import slims_exporter as _sx
            _ddc = _sx.infer_ddc_code(it.get("title", ""), it.get("subject", ""))
            it["ddc"] = _ddc
            it["shelf_location"] = f"Kệ DDC {_ddc}" if _ddc else "Kệ tổng hợp"
        return jsonify(data)

    @bp.get("/api/public/suggest")
    def api_public_suggest():
        q = request.args.get("q", "")
        return jsonify({"items": ctx.db.suggest_books(q, limit=6)})

    @bp.get("/api/public/cover-lookup")
    def api_public_cover_lookup():
        title = str(request.args.get("title") or "").strip()
        author = str(request.args.get("author") or "").strip()
        raw_isbn = str(request.args.get("isbn") or "").strip()
        isbn = sa._norm_isbn(raw_isbn) or "" if raw_isbn else ""
        if len(sa._norm_vn_text(title)) < 3 or sa._norm_vn_text(title) == "khac truyen":
            return jsonify({"ok": True, "cover_url": "", "cached": True})
        remote = str(request.remote_addr or "unknown").strip() or "unknown"
        if not _cover_lookup_rate_ok(remote):
            return jsonify({"ok": False, "error": "Quá nhiều yêu cầu tra cứu bìa sách, vui lòng thử lại sau"}), 429
        if not _COVER_LOOKUP_SEM.acquire(blocking=False):
            return jsonify({"ok": False, "error": "Hệ thống đang bận tra cứu bìa sách"}), 503
        try:
            # GET chỉ đọc: tuyệt đối không ghi DB/không mutate scan từ endpoint công khai.
            cover_url, was_cached = sa._lookup_official_cover_online(ctx.db.base_dir, title, author=author, isbn=isbn)
        finally:
            _COVER_LOOKUP_SEM.release()
        return jsonify({"ok": True, "cover_url": cover_url, "cached": was_cached})

    @bp.post("/api/books/import-from-scans")
    def api_import_scans_to_books():
        res = ctx.db.import_scans_to_books()
        ctx.db.log_event("INFO", "DB", "IMPORT_SCANS_BOOKS", f"Nhập sách từ Nhật ký quét: {res}", res)
        return jsonify({"ok": True, "result": res})

    @bp.get("/api/books")
    def api_list_books():
        return jsonify(
            ctx.db.list_books(
                q=request.args.get("q", ""),
                subject=request.args.get("subject", ""),
                grade=request.args.get("grade", ""),
                default_bin=request.args.get("bin", ""),
                ppdvn_only=request.args.get("ppdvn", "") in ("1", "true"),
                page=max(1, sa._safe_int(request.args.get("page"), 1)),
                per_page=max(1, min(200, sa._safe_int(request.args.get("per_page"), 25))),
            )
        )

    @bp.get("/api/books/<int:book_id>")
    def api_get_book(book_id: int):
        item = ctx.db.get_book_detail(book_id)
        if not item:
            return jsonify({"ok": False, "error": "Không tìm thấy đầu sách"}), 404
        img_name = os.path.basename(item.get("cover_image") or "")
        item["image_url"] = (
            f"/scans/{urllib.parse.quote(img_name)}"
            if (img_name and os.path.isfile(os.path.join(ctx.scans_root, img_name)))
            else ""
        )
        return jsonify({"ok": True, "item": item})

    @bp.post("/api/books")
    def api_create_book():
        body = request.get_json(silent=True) or {}
        save_uid = str(body.get("save_uid") or "").strip()
        try:
            with ctx.db.transaction(immediate=True) as conn:
                if save_uid:
                    existing_op = ctx.db.get_book_by_save_op(save_uid, conn=conn)
                    if existing_op:
                        return jsonify({"ok": True, "item": existing_op, "deduplicated": True, "replayed": True}), 200
                isbn_val = sa._norm_isbn(body.get("isbn"))
                if not isbn_val:
                    existing_ed = ctx.db.find_book_by_edition_key(body, conn=conn)
                    if existing_ed:
                        upd = {}
                        for k in (
                            "author", "publisher", "publish_year", "subject", "grade", "category",
                            "price_vnd", "page_count", "description", "notes", "shelf_location",
                        ):
                            if k in body and body.get(k) not in (None, ""):
                                upd[k] = body[k]
                        if "total_copies" in body and body.get("total_copies") not in (None, ""):
                            req_total = max(0, sa._safe_int(body.get("total_copies"), existing_ed["total_copies"]))
                            if req_total > int(existing_ed.get("total_copies") or 0):
                                upd["total_copies"] = req_total
                        if "slims_json" in body and isinstance(body.get("slims_json"), dict):
                            old_sj = sa.ldb._extract_slims_dict(existing_ed.get("slims_json"))
                            upd["slims_json"] = {**old_sj, **body["slims_json"]}
                        book = ctx.db.update_book(int(existing_ed["id"]), upd, conn=conn) if upd else existing_ed
                        if save_uid and book:
                            ctx.db.link_book_save_op(save_uid, int(book["id"]), conn=conn)
                        return jsonify({"ok": True, "item": book, "deduplicated": True}), 200
                book = ctx.db.create_book(body, conn=conn)
                if save_uid and book:
                    ctx.db.link_book_save_op(save_uid, int(book["id"]), conn=conn)
                return jsonify({"ok": True, "item": book}), 201
        except ValueError as e:
            return jsonify({"ok": False, "error": sa._client_error(e)}), 400
        except sqlite3.IntegrityError:
            return jsonify({"ok": False, "error": "Mã ISBN này đã tồn tại trong cơ sở dữ liệu"}), 409

    @bp.put("/api/books/<int:book_id>")
    def api_update_book(book_id: int):
        body = request.get_json(silent=True) or {}
        try:
            book = ctx.db.update_book(book_id, body)
            if not book:
                return jsonify({"ok": False, "error": "Không tìm thấy đầu sách"}), 404
            return jsonify({"ok": True, "item": book})
        except ValueError as e:
            return jsonify({"ok": False, "error": sa._client_error(e)}), 400
        except sqlite3.IntegrityError:
            return jsonify({"ok": False, "error": "Mã ISBN bị trùng với đầu sách khác"}), 409

    @bp.delete("/api/books/<int:book_id>")
    def api_delete_book(book_id: int):
        try:
            if not ctx.db.delete_book(book_id):
                return jsonify({"ok": False, "error": "Không tìm thấy đầu sách"}), 404
        except ValueError as e:
            return jsonify({"ok": False, "error": sa._client_error(e)}), 409
        return jsonify({"ok": True})

    @bp.post("/api/books/lookup")
    def api_lookup_book():
        body = request.get_json(silent=True) or {}
        query = str(body.get("query") or "").strip()
        if not query:
            return jsonify({"ok": False, "error": "Vui lòng nhập tên sách hoặc ISBN để tra cứu"}), 400
        raw_cfg = sa._load_runtime_cfg(ctx.db.base_dir)
        gkey = str(raw_cfg.get("google_books_api_key") or "").strip()
        meta = sa.blookup.lookup_book_metadata(query, google_books_api_key=gkey)
        return jsonify({"ok": True, "meta": meta})

    @bp.get("/api/book-search")
    def api_vietnam_book_search():
        q = str(request.args.get("q") or "").strip()
        if not q:
            return jsonify({"ok": False, "error": "Thiếu tham số ?q="}), 400
        pub = str(request.args.get("publisher") or "").strip()
        auth = str(request.args.get("author") or "").strip()
        curr = str(request.args.get("curriculum") or "").strip()
        try:
            limit = max(1, min(10, int(request.args.get("limit") or 5)))
        except (ValueError, TypeError):
            limit = 5
        nocache = str(request.args.get("nocache") or "").strip().lower() in ("1", "true", "yes")
        t_s = time.time()
        res = sa.blookup.vietnam_book_search(
            title=q,
            publisher=pub,
            author=auth,
            curriculum=curr,
            timeout=1.8,
            max_results=limit,
            use_cache=not nocache,
        )
        return jsonify({
            "ok": True,
            "query": q,
            "elapsed_ms": int((time.time() - t_s) * 1000),
            "count": len(res),
            "results": res,
        })

    return bp
