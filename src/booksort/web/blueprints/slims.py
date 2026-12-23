# -*- coding: utf-8 -*-
"""Blueprint for SLiMS 37-field digitization, invoice batches, and MARC21/label exports."""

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
import xml.etree.ElementTree as ET
import zipfile

from flask import Blueprint, Response, jsonify, render_template, request, send_from_directory

_LOG = logging.getLogger(__name__)


def _build_voucher_parse_errors() -> tuple[type[BaseException], ...]:
    errs: list[type[BaseException]] = [
        ValueError,
        TypeError,
        KeyError,
        OSError,
        ImportError,
        RuntimeError,
        csv.Error,
        zipfile.BadZipFile,
        ET.ParseError,
    ]
    try:
        from pypdf.errors import PyPdfError as _PyPdfError
        errs.append(_PyPdfError)
    except ImportError:
        pass
    try:
        from openpyxl.utils.exceptions import InvalidFileException as _InvalidFileException
        errs.append(_InvalidFileException)
    except ImportError:
        pass
    try:
        from docx.exceptions import PythonDocxError as _PythonDocxError
        from docx.opc.exceptions import OpcError as _OpcError
        errs.extend((_PythonDocxError, _OpcError))
    except ImportError:
        pass
    return tuple(errs)


_VOUCHER_PARSE_ERRORS = _build_voucher_parse_errors()


def create_slims_blueprint(ctx, sa) -> Blueprint:
    bp = Blueprint("booksort_slims", __name__)

    @bp.post("/api/slims/parse_invoice")
    def parse_slims_invoice_pdf():
        from booksort.library import slims_exporter as sx
        pdf_bytes = b""
        if "file" in request.files and request.files["file"]:
            pdf_bytes = request.files["file"].read()
        else:
            pdf_bytes = request.get_data() or b""
        if not pdf_bytes:
            return jsonify({"ok": False, "error": "Chưa nhận được dữ liệu PDF hóa đơn"}), 400
        try:
            parsed = sx.parse_invoice_pdf_bytes(pdf_bytes)
            biblio, dkcb = sx.build_slims_from_invoice(items=parsed["items"], header=parsed["header"])
            return jsonify({
                "ok": True,
                "header": parsed["header"],
                "titles_count": len(biblio),
                "copies_count": len(dkcb),
                "biblio": biblio,
                "dkcb": dkcb,
            })
        except _VOUCHER_PARSE_ERRORS as e:
            return jsonify({"ok": False, "error": sa._client_error(e)}), 400

    # ---------------- SỐ HÓA THƯ VIỆN (4 TRỤ CỘT) ----------------
    from booksort.library import digitization as _ld
    batch_mgr = _ld.InvoiceBatchManager(ctx.db.base_dir)

    @bp.get("/api/digitize/batch")
    def api_digitize_batch():
        return jsonify({"ok": True, **batch_mgr.reconcile_with_db(ctx.db)})

    @bp.post("/api/digitize/batch/settings")
    def api_digitize_batch_settings():
        body = request.get_json(silent=True) or {}
        st = batch_mgr.update_settings(
            so_so_dktq=body.get("so_so_dktq"),
            dkcb_prefix=body.get("dkcb_prefix"),
            next_dkcb_seq=body.get("next_dkcb_seq"),
            operation_mode=body.get("operation_mode"),
            school_name=body.get("school_name"),
        )
        if body.get("next_dkcb_seq") is not None or body.get("dkcb_prefix") is not None:
            try:
                ctx.db.set_dkcb_sequence(
                    next_seq=st.get("next_dkcb_seq") if body.get("next_dkcb_seq") is not None else None,
                    prefix=st.get("dkcb_prefix") if body.get("dkcb_prefix") is not None else None,
                )
            except (sqlite3.Error, ValueError, TypeError, OSError) as exc:
                _LOG.warning("Không thể đồng bộ cài đặt ĐKCB sang library.db: %s", exc, exc_info=True)
        if body.get("operation_mode") in ("conveyor", "desk_scan"):
            cfg_p = os.path.join(ctx.db.base_dir, "config.json")
            if os.path.isfile(cfg_p):
                try:
                    from booksort.vision import gemini_vision as _gv_cfg
                    # save_app_config khóa liên tiến trình, ghi atomic và tách secret khỏi config.json
                    _gv_cfg.save_app_config(cfg_p, {"operation_mode": body["operation_mode"]})
                except (ImportError, OSError, ValueError, TypeError, RuntimeError):
                    _LOG.debug("Bỏ qua lỗi lưu operation_mode (%s:1995)", __name__, exc_info=True)
        return jsonify({"ok": True, "settings": {
            "so_so_dktq": st["so_so_dktq"],
            "dkcb_prefix": st["dkcb_prefix"],
            "next_dkcb_seq": st["next_dkcb_seq"],
            "operation_mode": st["operation_mode"],
            "school_name": st["school_name"],
        }})

    @bp.post("/api/digitize/batch/upload_pdf")
    @bp.post("/api/digitize/batch/upload_voucher")
    def api_digitize_upload_pdf():
        file_bytes = b""
        filename = "invoice.pdf"
        if "file" in request.files and request.files["file"]:
            fobj = request.files["file"]
            filename = fobj.filename or "invoice.pdf"
            file_bytes = fobj.read()
        else:
            file_bytes = request.get_data() or b""
            filename = request.args.get("filename") or request.headers.get("X-Filename") or "invoice.pdf"
        if not file_bytes:
            return jsonify({"ok": False, "error": "Chưa chọn tệp chứng từ (PDF / Excel / Word)"}), 400
        try:
            so_so = request.form.get("so_so_dktq", "") if request.form else ""
            pref = request.form.get("dkcb_prefix", "") if request.form else ""
            batch_mgr.load_voucher_file(filename, file_bytes, so_so_dktq=so_so, prefix=pref)
            return jsonify({"ok": True, **batch_mgr.reconcile_with_db(ctx.db)})
        except _VOUCHER_PARSE_ERRORS as e:
            return jsonify({"ok": False, "error": sa._client_error(e)}), 400

    @bp.get("/api/slims/lookup_dktq")
    def api_slims_lookup_dktq():
        so_so = (request.args.get("so_so_dktq") or "").strip()
        title = (request.args.get("title") or "").strip()
        if not so_so:
            return jsonify({"ok": False, "error": "Thiếu số sổ ĐKTQ"}), 400
        res = batch_mgr.lookup_by_dktq(so_so, title=title)
        return jsonify({"ok": True, **res})

    @bp.get("/api/slims/lookup_price")
    def api_slims_lookup_price():
        title = (request.args.get("title") or "").strip()
        publisher = (request.args.get("publisher") or "").strip()
        isbn = (request.args.get("isbn") or "").strip()
        if not title:
            return jsonify({"ok": False, "error": "Thiếu tên sách"}), 400
        from booksort.data import book_lookup as _bl
        res = _bl.lookup_official_vn_price(
            title,
            publisher=publisher,
            isbn=isbn,
            timeout=3.5,
            cache=_bl.get_default_cache(),
        )
        return jsonify({"ok": True, **res})

    @bp.post("/api/digitize/scan_image")
    def api_digitize_scan_image():
        import cv2 as _cv2
        import numpy as _np
        img_bgr = None
        if "file" in request.files and request.files["file"]:
            raw = request.files["file"].read()
            if raw:
                img_bgr = _cv2.imdecode(_np.frombuffer(raw, dtype=_np.uint8), _cv2.IMREAD_COLOR)
                if img_bgr is not None and (img_bgr.shape[0] * img_bgr.shape[1]) > 20_000_000:
                    return jsonify({"ok": False, "error": "Ảnh quá lớn (tối đa 20 MP)"}), 413
        body = request.get_json(silent=True) or {}
        ocr_text = (request.form.get("ocr_text", "") if request.form else "") or str(body.get("ocr_text") or "")
        save_flag = (
            (request.form.get("save_to_db", "") if request.form else "") in ("1", "true", "yes")
            or bool(body.get("save_to_db"))
        )
        st = batch_mgr.get_state()
        # Nạp cấu hình + cache 1 lần cho cả request, luôn dùng đúng thư mục dữ liệu của ctx.db
        cfg_path_shared = os.path.join(ctx.db.base_dir, "config.json")
        cache_path_shared = os.path.join(ctx.db.base_dir, "book_metadata_cache.json")
        try:
            from booksort.vision import gemini_vision as _gv_shared
            vcfg_shared = _gv_shared.load_app_config(cfg_path_shared)
        except (ImportError, OSError, ValueError, TypeError):
            vcfg_shared = {}
        try:
            from booksort.data import book_lookup as _bl_shared
            _cache_shared = _bl_shared.BookMetadataCache(cache_path_shared)
        except (ImportError, OSError, ValueError, TypeError):
            _cache_shared = None

        def _lookup_wrap(q_str: str, title: str = "", publisher: str = "", isbn: str = "", img_bgr=None, author: str = "", curriculum: str = ""):
            try:
                from booksort.data import book_lookup as _bl
                cache = _cache_shared if _cache_shared is not None else _bl.BookMetadataCache(cache_path_shared)
                gb_key = str(vcfg_shared.get("google_books_api_key") or "").strip()
                q_clean = str(q_str or "").strip()
                eff_title = str(title or "").strip()
                if not eff_title and q_clean and not re.sub(r"[\s\-Xx]", "", q_clean).isdigit():
                    eff_title = q_clean
                web_res = _bl.lookup_slims_web_match(
                    title=eff_title,
                    img_bgr=img_bgr,
                    publisher=str(publisher or "").strip(),
                    isbn=str(isbn or "").strip(),
                    google_books_api_key=gb_key,
                    timeout=3.5,
                    cache=cache,
                    author=str(author or "").strip(),
                    curriculum=str(curriculum or "").strip(),
                )
                if web_res and web_res.get("found"):
                    return web_res
                off_res = _bl.lookup_offline_catalog(q_clean, cache=cache)
                if off_res and off_res.get("found"):
                    out_fast = dict(off_res)
                    if out_fast.get("authors") and not out_fast.get("author"):
                        out_fast["author"] = ", ".join(str(a) for a in out_fast["authors"] if a)
                    return out_fast
            except (ImportError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
                _LOG.debug("Bỏ qua lỗi (%s:2102)", __name__, exc_info=True)
            return None

        use_vision_raw = (request.form.get("use_vision", "") if request.form else "") or str(body.get("use_vision") if "use_vision" in body else "1")
        use_vision = str(use_vision_raw).strip().lower() not in ("0", "false", "no")

        def _vision_wrap(im):
            try:
                from booksort.vision import gemini_vision as _gv
                has_key = bool(str(vcfg_shared.get("openrouter_api_key") or "").strip() or str(vcfg_shared.get("gemini_api_key") or "").strip())
                if not has_key:
                    return None
                return _gv.extract_slims_metadata(im, cfg=vcfg_shared, timeout=15.0, grounded_web=False)
            except (ImportError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
                return None

        def _local_ocr_wrap(im):
            try:
                from booksort.ocr import core as core
                if hasattr(core, "rapidocr_fallback_read"):
                    return core.rapidocr_fallback_read(im, mode_key="mode7")
            except (ImportError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
                _LOG.debug("Bỏ qua lỗi _local_ocr_wrap", exc_info=True)
            return None

        def _web_enrich_wrap(im, init_fields):
            try:
                from booksort.vision import gemini_vision as _gv
                has_key = bool(str(vcfg_shared.get("openrouter_api_key") or "").strip() or str(vcfg_shared.get("gemini_api_key") or "").strip())
                if not has_key:
                    return None
                return _gv.enrich_slims_with_web_search(im, initial_fields=init_fields, cfg=vcfg_shared, timeout=5.5)
            except (ImportError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
                return None

        info = _ld.digitize_book_image(
            img_bgr=img_bgr,
            ocr_text=ocr_text,
            lookup_fn=_lookup_wrap,
            invoice_items=st.get("items"),
            invoice_header=st.get("header"),
            vision_fn=_vision_wrap if (img_bgr is not None and use_vision) else None,
            so_so_dktq=str((st.get("settings") or {}).get("so_so_dktq") or st.get("so_so_dktq") or ""),
            dkcb_prefix=str(st.get("dkcb_prefix") or "GK"),
            next_dkcb_seq=int(st.get("next_dkcb_seq") or 1),
            copy_count=max(1, sa._safe_int(request.form.get("copy_count") if request.form else body.get("copy_count"), 1)),
            web_enrich_fn=_web_enrich_wrap if (img_bgr is not None and use_vision) else None,
            use_cover_cache=True,
            local_ocr_fn=_local_ocr_wrap if (img_bgr is not None and not ocr_text) else None,
        )
        def _save_slims_book(book_payload: dict, slims_rec: dict, copy_cnt: int, has_explicit_copy: bool = False, save_uid_val: str = "", default_prefix: str = "") -> dict:
            slims_in = dict(slims_rec) if isinstance(slims_rec, dict) else {}
            for preview_k in ("Mã ĐKCB", "Mã ĐKCB bổ sung", "Mã Đoạn"):
                slims_in.pop(preview_k, None)
            return ctx.db.upsert_slims_book(
                book_payload,
                slims_record=slims_in,
                copy_count=copy_cnt,
                copy_mode="set" if has_explicit_copy else "preserve_or_grow",
                save_uid=save_uid_val,
                source=str(book_payload.get("source") or "digitize_scan"),
                default_prefix=default_prefix,
            )

        saved_book = None
        if save_flag and info.get("title"):
            save_uid_scan = str(
                body.get("save_uid")
                or (request.form.get("save_uid") if request.form else "")
                or info.get("save_uid")
                or ""
            ).strip()
            has_explicit_copy = ("copy_count" in body) or bool(request.form and "copy_count" in request.form)
            cnt_scan = max(1, int((info.get("slims_record") or {}).get("Số bản") or 1))
            book_in = {
                "isbn": info.get("isbn") or None,
                "title": info["title"],
                "author": info.get("author", ""),
                "publisher": info.get("publisher", ""),
                "publish_year": int(info["publish_year"]) if str(info.get("publish_year", "")).isdigit() else None,
                "price_vnd": int(info["price_vnd"]) if str(info.get("price_vnd", "")).isdigit() else None,
                "page_count": int(info["page_count"]) if str(info.get("page_count", "")).isdigit() else None,
                "source": "digitize_scan",
            }
            try:
                upsert_res = _save_slims_book(
                    book_in,
                    info.get("slims_record") or {},
                    cnt_scan,
                    has_explicit_copy=has_explicit_copy,
                    save_uid_val=save_uid_scan,
                    default_prefix=str(st.get("dkcb_prefix") or "GK"),
                )
                saved_book = upsert_res["book"]
                info["slims_record"] = upsert_res["slims_record"]
                if upsert_res["slims_record"].get("Mã ĐKCB"):
                    info["dkcb_scanned"] = upsert_res["slims_record"]["Mã ĐKCB"]
            except ValueError as e:
                return jsonify({"ok": False, "error": sa._client_error(e)}), 400
        return jsonify({"ok": True, "digitized": info, "saved_book": saved_book})

    @bp.post("/api/slims/save_record")
    def api_slims_save_record():
        body = request.get_json(silent=True) or {}
        key = str(body.get("save_uid") or "").strip()
        return _save_slims_form(body, key)

    def _save_slims_form(body, save_uid):
        from booksort.library import slims_exporter as _sx
        rec = body.get("slims_record") if isinstance(body.get("slims_record"), dict) else body
        title = str(rec.get("Nhan đề (Tên sách)") or rec.get("title") or "").strip()
        if not title:
            return jsonify({"ok": False, "error": "Thiếu Nhan đề (Tên sách)"}), 400

        raw_copies = rec.get("Số bản") if "Số bản" in rec else body.get("copy_count")
        has_explicit_copies = raw_copies not in (None, "")
        if has_explicit_copies:
            try:
                copy_cnt = max(1, int(raw_copies))
            except (TypeError, ValueError):
                copy_cnt = 1
            copy_mode = "set"
        else:
            copy_cnt = None
            copy_mode = "preserve_or_grow"

        final_rec = dict(rec)
        raw_price = re.sub(r"[^0-9]", "", str(final_rec.get("Giá Bìa") or ""))
        raw_year = re.sub(r"[^0-9]", "", str(final_rec.get("Năm XB") or ""))
        raw_pages = re.sub(r"[^0-9]", "", str(final_rec.get("Số trang") or ""))
        author_val = str(final_rec.get("Tác giả chính") or final_rec.get("Đồng tác giả") or "").strip()
        publisher_val = str(final_rec.get("Nhà XB") or "").strip()
        pub_year_val = int(raw_year) if raw_year.isdigit() else None
        isbn_val = sa._norm_isbn(body.get("isbn"))
        if not str(final_rec.get("Mã hóa tên sách") or "").strip():
            final_rec["Mã hóa tên sách"] = _sx.make_title_cutter(title)

        book_payload = {
            "isbn": isbn_val,
            "title": title,
            "author": author_val,
            "publisher": publisher_val,
            "publish_year": pub_year_val,
            "price_vnd": int(raw_price) if raw_price.isdigit() else None,
            "page_count": int(raw_pages) if raw_pages.isdigit() else None,
            "source": "slims_form",
        }
        try:
            res = ctx.db.upsert_slims_book(
                book_payload,
                slims_record=final_rec,
                copy_count=copy_cnt,
                copy_mode=copy_mode,
                save_uid=save_uid,
                source="slims_form",
            )
        except ValueError as e:
            return jsonify({"ok": False, "error": sa._client_error(e)}), 400
        out = {
            "ok": True,
            "allocated": res["allocated"],
            "slims_record": res["slims_record"],
            "saved_book": res["book"],
        }
        if res.get("replayed"):
            out["replayed"] = True
        return jsonify(out)

    @bp.get("/api/slims/standard_13_bins")
    def api_slims_standard_13_bins():
        from booksort.library import slims_exporter as _sx
        counts = {b["code"]: 0 for b in _sx.STANDARD_13_BINS}
        try:
            with ctx.db.transaction() as conn:
                rows = conn.execute("SELECT title, subject, category FROM books LIMIT 5000").fetchall()
            for bk in rows:
                b13 = _sx.classify_standard_13_bins(
                    bk["title"] or "",
                    subject=bk["subject"] or "",
                    category=bk["category"] or "",
                )
                c = b13.get("code", "N01")
                counts[c] = counts.get(c, 0) + 1
        except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
            _LOG.debug("Bỏ qua lỗi (%s:2279)", __name__, exc_info=True)
        bins_out = [{**b, "count": counts.get(b["code"], 0)} for b in _sx.STANDARD_13_BINS]
        return jsonify({"ok": True, "bins": bins_out, "counts": counts})

    @bp.get("/api/slims/standard_19_rows")
    def api_slims_standard_19_rows():
        from booksort.library import slims_exporter as _sx
        from booksort.library import standards as _lstd
        src = str(request.args.get("source") or "invoice").strip().lower()
        year_filter = str(request.args.get("year") or "").strip()
        if src == "db":
            biblio_rows, _ = _sx.build_slims_from_db(ctx.db)
        else:
            st = batch_mgr.get_state()
            so_so = str((st.get("settings") or {}).get("so_so_dktq") or st.get("so_so_dktq") or "01/NH26-27")
            hdr_eff = {**(st.get("header") or {}), "so_so_dktq": so_so}
            biblio_rows, _ = _sx.build_slims_from_invoice(
                items=st.get("items"),
                header=hdr_eff,
            )
        if year_filter:
            filtered = []
            for r in biblio_rows:
                imp_y, sch_y = _lstd.infer_school_year(
                    str(r.get("Ngày Chứng từ") or ""),
                    str(r.get("Số sổ ĐKTQ") or ""),
                    str(r.get("Năm XB") or ""),
                )
                if year_filter in (imp_y, sch_y):
                    filtered.append(r)
            biblio_rows = filtered
        rep = _lstd.build_yearly_19_row_report(biblio_rows)
        return jsonify({"ok": True, "source": src, "report": rep, "rows_19": _lstd.STANDARD_19_ROWS})

    @bp.get("/api/export/marc21.mrk")
    def api_export_marc21_mrk():
        from booksort.library import slims_exporter as _sx
        from booksort.library import standards as _lstd
        src = str(request.args.get("source") or "invoice").strip().lower()
        if src == "db":
            biblio_rows, _ = _sx.build_slims_from_db(ctx.db)
        else:
            st = batch_mgr.get_state()
            so_so = str((st.get("settings") or {}).get("so_so_dktq") or st.get("so_so_dktq") or "01/NH26-27")
            hdr_eff = {**(st.get("header") or {}), "so_so_dktq": so_so}
            biblio_rows, _ = _sx.build_slims_from_invoice(
                items=st.get("items"),
                header=hdr_eff,
            )
        return Response(
            _lstd.export_marc21_bytes(biblio_rows),
            mimetype="text/plain; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="booksort_marc21.mrk"'},
        )

    @bp.get("/api/export/slims_report_19_rows.xlsx")
    def api_export_slims_report_19_rows_xlsx():
        from booksort.library import slims_exporter as _sx
        src = str(request.args.get("source") or "invoice").strip().lower()
        if src == "db":
            biblio_rows, dkcb_rows = _sx.build_slims_from_db(ctx.db)
        else:
            st = batch_mgr.get_state()
            so_so = str((st.get("settings") or {}).get("so_so_dktq") or st.get("so_so_dktq") or "01/NH26-27")
            hdr_eff = {**(st.get("header") or {}), "so_so_dktq": so_so}
            biblio_rows, dkcb_rows = _sx.build_slims_from_invoice(
                items=st.get("items"),
                header=hdr_eff,
            )
        return Response(
            _sx.export_slims_xlsx_bytes(biblio_rows, dkcb_rows, include_19_row_sheet=True),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="SLiMS_BaoCao_19Day_TheoNam.xlsx"'},
        )

    @bp.get("/api/export/spine_labels.pdf")
    def api_export_spine_labels_pdf():
        from booksort.library import slims_exporter as _sx
        raw_src = str(request.args.get("source") or "invoice").strip().lower()
        src = "db" if raw_src == "db" else "invoice"
        limit = sa._safe_int(request.args.get("limit"), 80)
        if limit <= 0:
            limit = 1200
        limit = min(limit, 5000)
        st = batch_mgr.get_state()
        if src == "db":
            _, dkcb_rows = _sx.build_slims_from_db(
                ctx.db,
                invoice_items=st.get("items"),
                invoice_header=st.get("header"),
                start_dkcb=int(st.get("next_dkcb_seq") or 1),
            )
        else:
            _, dkcb_rows = _sx.build_slims_from_invoice(
                items=st.get("items"),
                header=st.get("header"),
                start_dkcb=int(st.get("next_dkcb_seq") or 1),
            )
        pdf_bytes = _ld.generate_spine_labels_pdf(
            dkcb_rows,
            school_name=st.get("school_name", "THPT NGUYEN THUONG HIEN"),
            max_labels=limit,
        )
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="booksort_nhan_gay_{src}.pdf"'},
        )

    return bp
