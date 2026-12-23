# -*- coding: utf-8 -*-
"""Blueprint for circulation loans, return condition comparison, and quick scan."""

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


def create_loans_blueprint(ctx, sa) -> Blueprint:
    bp = Blueprint("booksort_loans", __name__)

    def _scan_url(rel_or_abs: str) -> str:
        name = os.path.basename(rel_or_abs or "")
        return f"/scans/{urllib.parse.quote(name)}" if (name and os.path.isfile(os.path.join(ctx.scans_root, name))) else ""

    @bp.get("/api/loans/available-items")
    def api_loans_available():
        items = ctx.db.list_lendable_items()
        for it in items:
            it["image_url"] = _scan_url(it.get("cover_image", ""))
        return jsonify({"items": items})

    @bp.get("/api/loans")
    def api_list_loans():
        req_status = str(request.args.get("status", "") or "").strip().upper()
        db_status = "" if req_status == "DUE_SOON" else req_status
        raw_limit = request.args.get("limit")
        limit_val = None
        if raw_limit not in (None, ""):
            parsed_lim = sa._safe_int(raw_limit, 0)
            if parsed_lim > 0:
                limit_val = min(parsed_lim, 5000)
        items = ctx.db.list_loans(
            status=db_status,
            q=request.args.get("q", ""),
            borrower_rfid_uid=request.args.get("borrower_rfid_uid", ""),
            limit=limit_val,
        )
        if req_status == "DUE_SOON":
            items = [l for l in items if l.get("is_due_soon")]
        for l in items:
            l["borrow_image_url"] = _scan_url(l.get("borrow_image") or l.get("book_cover_image") or "")
            l["return_image_url"] = _scan_url(l.get("return_image", ""))
            l["compare_image_url"] = _scan_url(l.get("compare_image", ""))
            try:
                l["damage_regions"] = json.loads(l.get("damage_regions_json") or "[]")
            except (json.JSONDecodeError, TypeError, ValueError):
                l["damage_regions"] = []
        return jsonify({"items": items})

    @bp.get("/api/loans/dashboard")
    def api_loans_dashboard():
        dash_data = ctx.db.get_loans_dashboard()
        for b in dash_data.get("borrowers", []):
            for al in b.get("active_loans", []):
                al["borrow_image_url"] = _scan_url(al.get("borrow_image") or al.get("book_cover_image") or "")
        return jsonify({"ok": True, **dash_data})

    @bp.post("/api/loans")
    def api_create_loan():
        body = request.get_json(silent=True) or {}
        try:
            loan = ctx.db.create_loan(body)
            return jsonify({"ok": True, "item": loan}), 201
        except LookupError as e:
            return jsonify({"ok": False, "error": sa._client_error(e, "Không tìm thấy dữ liệu")}), 404
        except ValueError as e:
            return jsonify({"ok": False, "error": sa._client_error(e)}), 400

    @bp.post("/api/loans/borrow-photo")
    def api_loan_borrow_photo():
        """
        Chụp hoặc tải ảnh bìa sách lúc cho mượn để làm mốc đối chứng hư hại (CV) khi trả sách.
        Hỗ trợ: multipart upload ('image'), JSON {'source': 'latest_scan'}, hoặc JSON {'source': 'camera'}.
        """
        os.makedirs(ctx.scans_root, exist_ok=True)
        ts_id = int(time.time() * 1000)
        if "image" in request.files and request.files["image"].filename:
            f = request.files["image"]
            ext = os.path.splitext(f.filename or "")[1].lower()
            if ext not in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
                return jsonify({"ok": False, "error": "Định dạng ảnh không hợp lệ (chỉ hỗ trợ JPG, PNG, WEBP, BMP)"}), 400
            import cv2
            import numpy as np
            raw = f.read()
            decoded = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR) if raw else None
            if decoded is None or getattr(decoded, "size", 0) == 0:
                return jsonify({"ok": False, "error": "Tệp tải lên không phải ảnh hợp lệ"}), 400
            if (decoded.shape[0] * decoded.shape[1]) > 20_000_000:
                return jsonify({"ok": False, "error": "Ảnh quá lớn (tối đa 20 MP)"}), 413
            ok_enc, jbuf = cv2.imencode(".jpg", decoded, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            if not ok_enc:
                return jsonify({"ok": False, "error": "Không mã hóa được ảnh tải lên"}), 500
            fname = f"borrow_upload_{ts_id}.jpg"
            out_abs = os.path.join(ctx.scans_root, fname)
            with open(out_abs, "wb") as out_fh:
                out_fh.write(jbuf.tobytes())
            rel = f"scans/{fname}"
            return jsonify({"ok": True, "image_path": rel, "image_url": _scan_url(rel)})

        body = request.get_json(silent=True) or {}
        source = str(body.get("source") or "camera").strip().lower()
        if source == "latest_scan":
            latest = ctx.db.list_scans(page=1, per_page=5)["items"]
            for s in latest:
                rel = s.get("image_path") or ""
                if rel and ctx.db._resolve_scan_image_abs(rel):
                    return jsonify({"ok": True, "image_path": rel, "image_url": _scan_url(rel), "scan_id": s.get("id")})
            return jsonify({"ok": False, "error": "Chưa có ảnh quét gần nhất trên băng tải"}), 404

        raw_cfg = sa._read_json(os.path.join(ctx.db.base_dir, "config.json"), {})
        cam_src = sa.cam_utils.parse_camera_source(raw_cfg.get("cam_idx"), default=0)
        cap = None
        try:
            import cv2
        except ImportError as e:
            return jsonify({"ok": False, "error": sa._client_error(e, "Lỗi chụp ảnh lúc mượn")}), 500
        try:
            if isinstance(cam_src, int) and os.name == "nt":
                cap = cv2.VideoCapture(cam_src, cv2.CAP_DSHOW)
            else:
                cap = cv2.VideoCapture(cam_src)
            if not cap.isOpened():
                return jsonify({
                    "ok": False,
                    "camera_busy": True,
                    "error": f"Camera băng tải ({cam_src}) đang được ứng dụng Băng tải sử dụng. Hãy quét sách trên băng tải rồi bấm 'Lấy ảnh quét mới nhất' hoặc tải ảnh bìa lên!",
                }), 409
            frame = None
            for _ in range(5):
                ok_f, fr = cap.read()
                if ok_f and fr is not None and fr.size > 0:
                    frame = fr
            if frame is None:
                return jsonify({
                    "ok": False,
                    "camera_busy": True,
                    "error": "Không lấy được khung hình từ camera băng tải (camera đang bận).",
                }), 409
            fname = f"borrow_cam_{ts_id}.jpg"
            out_abs = os.path.join(ctx.scans_root, fname)
            sa.bcc._imwrite_unicode(out_abs, frame)
            rel = f"scans/{fname}"
            return jsonify({"ok": True, "image_path": rel, "image_url": _scan_url(rel)})
        except (cv2.error, OSError, ValueError, TypeError, AttributeError, RuntimeError) as e:
            return jsonify({"ok": False, "error": sa._client_error(e, "Lỗi chụp ảnh lúc mượn")}), 500
        finally:
            if cap is not None:
                try:
                    cap.release()
                except (OSError, RuntimeError, AttributeError):
                    pass

    @bp.post("/api/loans/<int:loan_id>/compare-return")
    def api_compare_return_loan(loan_id: int):
        """
        So sánh ảnh bìa sách Lúc Mượn vs Lúc Trả (từ lượt quét băng tải mới nhất hoặc ảnh tải lên),
        có chống nhiễu đọng sương camera (CLAHE dehaze) và khoanh khung đỏ vùng hư hại.
        """
        loan = ctx.db.get_loan(loan_id)
        if not loan:
            return jsonify({"ok": False, "error": "Không tìm thấy phiếu mượn"}), 404
        if str(loan.get("status") or "").upper() == "RETURNED":
            return jsonify({"ok": False, "error": "Phiếu mượn đã trả xong, không thể đối chứng lại"}), 409

        before_rel = loan.get("borrow_image") or loan.get("book_cover_image") or ""
        before_abs = ctx.db._resolve_scan_image_abs(before_rel)
        if not before_abs:
            return jsonify({"ok": False, "error": "Phiếu mượn chưa có ảnh bìa gốc lúc mượn để so sánh"}), 400

        os.makedirs(ctx.scans_root, exist_ok=True)
        after_abs = ""
        after_rel = ""

        if "image" in request.files and request.files["image"].filename:
            f = request.files["image"]
            ext = os.path.splitext(f.filename or "")[1].lower()
            if ext not in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
                return jsonify({"ok": False, "error": "Định dạng ảnh không hợp lệ (chỉ hỗ trợ JPG, PNG, WEBP, BMP)"}), 400
            import cv2
            import numpy as np
            raw = f.read()
            decoded = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR) if raw else None
            if decoded is None or getattr(decoded, "size", 0) == 0:
                return jsonify({"ok": False, "error": "Tệp tải lên không phải ảnh hợp lệ"}), 400
            if (decoded.shape[0] * decoded.shape[1]) > 20_000_000:
                return jsonify({"ok": False, "error": "Ảnh quá lớn (tối đa 20 MP)"}), 413
            ok_enc, jbuf = cv2.imencode(".jpg", decoded, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            if not ok_enc:
                return jsonify({"ok": False, "error": "Không mã hóa được ảnh tải lên"}), 500
            fname = f"return_loan_{loan_id}_{int(time.time() * 1000)}.jpg"
            after_abs = os.path.join(ctx.scans_root, fname)
            with open(after_abs, "wb") as out_fh:
                out_fh.write(jbuf.tobytes())
            after_rel = f"scans/{fname}"
        else:
            body = request.get_json(silent=True) or {}
            scan_id = sa._safe_int(body.get("scan_id"), 0)
            if scan_id > 0:
                sc = ctx.db.get_scan_detail(scan_id)
                if sc:
                    after_rel = sc.get("image_path") or ""
                    after_abs = ctx.db._resolve_scan_image_abs(after_rel)
                if not after_abs:
                    return jsonify({"ok": False, "error": f"Không tìm thấy ảnh hợp lệ cho lượt quét #{scan_id}"}), 404
            else:
                latest = ctx.db.list_scans(page=1, per_page=5)["items"]
                for s in latest:
                    cand = ctx.db._resolve_scan_image_abs(s.get("image_path") or "")
                    if cand:
                        after_rel = s.get("image_path") or ""
                        after_abs = cand
                        break

        if not after_abs:
            return jsonify({"ok": False, "error": "Chưa có ảnh lúc trả (hãy quét sách trên băng tải hoặc chọn tệp ảnh trả)"}), 400

        cmp_name = f"compare_loan_{loan_id}_{int(time.time() * 1000)}.jpg"
        cmp_abs = os.path.join(ctx.scans_root, cmp_name)
        cmp_rel = f"scans/{cmp_name}"

        res = sa.bcc.compare_book_condition(before_abs, after_abs, out_compare_path=cmp_abs)
        if not res.get("ok"):
            return jsonify({"ok": False, "error": res.get("error", "Lỗi so sánh ảnh")}), 500

        ctx.db.save_loan_comparison(
            loan_id=loan_id,
            return_image=after_rel,
            compare_image=cmp_rel if res.get("compare_saved") else "",
            damage_score=res["damage_score"],
            regions=res["regions"],
            fog_warning=res["fog_warning"],
        )
        res["compare_image_url"] = _scan_url(cmp_rel)
        res["borrow_image_url"] = _scan_url(before_rel)
        res["return_image_url"] = _scan_url(after_rel)
        return jsonify({"ok": True, "comparison": res})

    @bp.post("/api/loans/<int:loan_id>/capture-conveyor-camera")
    def api_capture_conveyor_camera(loan_id: int):
        """
        Chụp ảnh trực tiếp từ camera băng tải (cam_idx trong config.json) và so sánh ngay với ảnh lúc mượn.
        Nếu app desktop đang chiếm camera -> trả về camera_busy=True để Web tự chuyển sang chế độ Chờ băng tải tự động.
        """
        loan = ctx.db.get_loan(loan_id)
        if not loan:
            return jsonify({"ok": False, "error": "Không tìm thấy phiếu mượn"}), 404
        if str(loan.get("status") or "").upper() == "RETURNED":
            return jsonify({"ok": False, "error": "Phiếu mượn đã trả xong, không thể đối chứng lại"}), 409
        before_rel = loan.get("borrow_image") or loan.get("book_cover_image") or ""
        before_abs = ctx.db._resolve_scan_image_abs(before_rel)
        if not before_abs:
            return jsonify({"ok": False, "error": "Phiếu mượn chưa có ảnh bìa gốc lúc mượn để so sánh"}), 400

        raw_cfg = sa._read_json(os.path.join(ctx.db.base_dir, "config.json"), {})
        cam_src = sa.cam_utils.parse_camera_source(raw_cfg.get("cam_idx"), default=0)

        cap = None
        try:
            import cv2
        except ImportError as e:
            return jsonify({"ok": False, "error": sa._client_error(e, "Lỗi chụp từ camera băng tải")}), 500
        try:
            if isinstance(cam_src, int) and os.name == "nt":
                cap = cv2.VideoCapture(cam_src, cv2.CAP_DSHOW)
            else:
                cap = cv2.VideoCapture(cam_src)
            if not cap.isOpened():
                return jsonify({
                    "ok": False,
                    "camera_busy": True,
                    "error": f"Camera băng tải ({cam_src}) đang được ứng dụng Băng tải sử dụng. Hãy đặt sách lên băng tải — chế độ Chờ Băng Tải Tự Động sẽ tự nhận ảnh và so sánh ngay!",
                }), 409
            frame = None
            for _ in range(5):
                ok_f, fr = cap.read()
                if ok_f and fr is not None and fr.size > 0:
                    frame = fr
            if frame is None:
                return jsonify({
                    "ok": False,
                    "camera_busy": True,
                    "error": "Không lấy được khung hình từ camera băng tải (camera đang bận). Hãy đặt sách chạy qua băng tải để tự động so sánh!",
                }), 409

            os.makedirs(ctx.scans_root, exist_ok=True)
            ts_id = int(time.time() * 1000)
            after_name = f"return_cam_loan_{loan_id}_{ts_id}.jpg"
            after_abs = os.path.join(ctx.scans_root, after_name)
            after_rel = f"scans/{after_name}"
            sa.bcc._imwrite_unicode(after_abs, frame)

            cmp_name = f"compare_loan_{loan_id}_{ts_id}.jpg"
            cmp_abs = os.path.join(ctx.scans_root, cmp_name)
            cmp_rel = f"scans/{cmp_name}"

            res = sa.bcc.compare_book_condition(before_abs, after_abs, out_compare_path=cmp_abs)
            if not res.get("ok"):
                return jsonify({"ok": False, "error": res.get("error", "Lỗi so sánh ảnh")}), 500

            ctx.db.save_loan_comparison(
                loan_id=loan_id,
                return_image=after_rel,
                compare_image=cmp_rel if res.get("compare_saved") else "",
                damage_score=res["damage_score"],
                regions=res["regions"],
                fog_warning=res["fog_warning"],
            )
            res["compare_image_url"] = _scan_url(cmp_rel)
            res["borrow_image_url"] = _scan_url(before_rel)
            res["return_image_url"] = _scan_url(after_rel)
            return jsonify({"ok": True, "comparison": res})
        except (cv2.error, sqlite3.Error, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as e:
            return jsonify({"ok": False, "error": sa._client_error(e, "Lỗi chụp từ camera băng tải")}), 500
        finally:
            if cap is not None:
                try:
                    cap.release()
                except (OSError, RuntimeError, AttributeError):
                    pass

    @bp.post("/api/loans/<int:loan_id>/return")
    def api_return_loan(loan_id: int):
        body = request.get_json(silent=True) or {}
        try:
            loan = ctx.db.return_loan(
                loan_id,
                condition_after=body.get("condition_after", "Tốt"),
                notes=body.get("notes", ""),
            )
            if not loan:
                return jsonify({"ok": False, "error": "Không tìm thấy phiếu mượn"}), 404
            return jsonify({"ok": True, "item": loan})
        except ValueError as e:
            return jsonify({"ok": False, "error": sa._client_error(e)}), 400

    @bp.post("/api/loans/quick_scan")
    def api_loans_quick_scan():
        body = request.get_json(silent=True) or {}
        action = str(body.get("action") or "borrow").strip().lower()
        code_or_q = str(body.get("dkcb_or_isbn") or body.get("isbn") or body.get("title") or "").strip()
        book_id = sa._safe_int(body.get("book_id"), None)

        if not book_id and code_or_q:
            with ctx.db.transaction() as conn:
                row_dk = conn.execute(
                    "SELECT b.id FROM dkcb_registry r JOIN books b ON b.id = r.book_id "
                    "WHERE UPPER(r.dkcb) = ? AND COALESCE(b.source, '') != 'seed_cover' LIMIT 1",
                    (code_or_q.upper(),),
                ).fetchone()
                if row_dk:
                    book_id = int(row_dk["id"])
                if not book_id and re.fullmatch(r"[0-9Xx\s\-\.]{10,20}", code_or_q):
                    isbn_match = ctx.db.find_book_by_isbn(code_or_q, conn=conn)
                    if isbn_match:
                        book_id = int(isbn_match["id"])
                if not book_id:
                    row = conn.execute(
                        "SELECT id FROM books WHERE COALESCE(source, '') != 'seed_cover' "
                        "AND LOWER(title) LIKE ? ORDER BY id DESC LIMIT 1",
                        (f"%{code_or_q.lower()}%",),
                    ).fetchone()
                    if row:
                        book_id = int(row["id"])
                if not book_id and sa.parse_dkcb_code(code_or_q) is not None:
                    # Khớp Số ĐKCB (vd GK00001) từ danh sách hóa đơn đang kích hoạt nếu chưa lưu registry
                    from booksort.library import slims_exporter as _sx
                    from booksort.library import digitization as _ld_inv
                    st = _ld_inv.InvoiceBatchManager(ctx.db.base_dir).get_state()
                    _, dkcb_rows = _sx.build_slims_from_invoice(
                        st.get("items"), st.get("header"), start_dkcb=int(st.get("next_dkcb_seq") or 1)
                    )
                    hit_dkcb = next((d for d in dkcb_rows if d["Số ĐKCB"].upper() == code_or_q.upper()), None)
                    if hit_dkcb:
                        b2 = conn.execute(
                            "SELECT id FROM books WHERE COALESCE(source, '') != 'seed_cover' AND LOWER(title) = ? LIMIT 1",
                            (hit_dkcb["Tên Sách"].lower(),),
                        ).fetchone()
                        if b2:
                            book_id = int(b2["id"])

        if not book_id:
            return jsonify({"ok": False, "error": f"Không tìm thấy đầu sách khớp '{code_or_q}'"}), 404

        if action == "return":
            with ctx.db.transaction() as conn:
                open_loans = [dict(r) for r in conn.execute(
                    "SELECT id, borrower_name, borrower_code, status FROM loans "
                    "WHERE book_id = ? AND status IN ('BORROWED', 'OVERDUE') ORDER BY id ASC",
                    (book_id,),
                ).fetchall()]
            if not open_loans:
                return jsonify({"ok": False, "error": "Không có phiếu đang mượn cho đầu sách này"}), 404
            chosen = None
            req_loan_id = sa._safe_int(body.get("loan_id"), None)
            req_code = str(body.get("borrower_code") or "").strip()
            req_name = str(body.get("borrower_name") or "").strip().lower()
            if req_loan_id:
                chosen = next((x for x in open_loans if int(x["id"]) == int(req_loan_id)), None)
            elif req_code:
                chosen = next((x for x in open_loans if str(x.get("borrower_code") or "").strip() == req_code), None)
            elif req_name:
                chosen = next((x for x in open_loans if str(x.get("borrower_name") or "").strip().lower() == req_name), None)
            if chosen is None and len(open_loans) == 1:
                chosen = open_loans[0]
            if chosen is None:
                return jsonify({
                    "ok": False,
                    "error": "Có nhiều phiếu đang mở cho đầu sách này; cần chọn loan_id hoặc borrower_code/borrower_name",
                    "open_loans": open_loans,
                }), 409
            ret = ctx.db.return_loan(int(chosen["id"]), condition_after=str(body.get("condition") or "Tốt"))
            return jsonify({"ok": True, "action": "return", "loan": ret})

        try:
            loan = ctx.db.create_loan({
                "book_id": book_id,
                "borrower_name": str(body.get("borrower_name") or "").strip(),
                "borrower_class": str(body.get("borrower_class") or "").strip(),
                "borrower_code": str(body.get("borrower_code") or "").strip(),
                "condition_before": str(body.get("condition") or "Tốt").strip(),
            })
            return jsonify({"ok": True, "action": "borrow", "loan": loan}), 201
        except (ValueError, LookupError) as e:
            return jsonify({"ok": False, "error": sa._client_error(e)}), 400

    return bp
