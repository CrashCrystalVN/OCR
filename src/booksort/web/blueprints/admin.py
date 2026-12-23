# -*- coding: utf-8 -*-
"""Blueprint for admin dashboard, statistics, mode config, DB backup/sync, and events."""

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


def create_admin_blueprint(ctx, sa) -> Blueprint:
    bp = Blueprint("booksort_admin", __name__)

    @bp.get("/api/dashboard")
    def api_dashboard():
        return jsonify(sa.build_dashboard_payload(ctx.db))

    # ---------------- STATION STATISTICS (mô-đun dùng chung sa.station_stats) ----------------
    def _stats_filters_from_request() -> dict:
        period = str(request.args.get("period") or "day").strip().lower() or "day"
        return {
            "period": period,
            "start": str(request.args.get("start") or "").strip(),
            "end": str(request.args.get("end") or "").strip(),
            "q": str(request.args.get("q") or "").strip(),
            "bin_filter": str(request.args.get("bin") or "").strip(),
        }

    def _stats_module_missing_response():
        if sa.station_stats is None:
            return jsonify({"ok": False, "error": "Mô-đun thống kê sa.station_stats chưa sẵn sàng"}), 503
        return None

    def _stats_public_row(row) -> dict:
        """Loại bỏ image_path thô, chỉ trả URL ảnh bìa an toàn qua endpoint quét hiện có."""
        if not isinstance(row, dict):
            return {}
        out = dict(row)
        raw = out.pop("image_path", "")
        name = os.path.basename(str(raw or "").strip())
        drive_file_id = str(out.pop("drive_file_id", "") or "").strip()
        out.pop("drive_url", None)
        if name and os.path.isfile(os.path.join(ctx.scans_root, name)):
            out["image_url"] = f"/scans/{urllib.parse.quote(name)}"
        elif drive_file_id:
            out["image_url"] = f"https://drive.google.com/thumbnail?id={urllib.parse.quote(drive_file_id)}&sz=w200"
        else:
            out["image_url"] = ""
        return out

    def _stats_public_report(filters: dict, page: int, per_page: int) -> dict:
        report = sa.station_stats.report(ctx.db, **filters, page=page, per_page=per_page)
        if isinstance(report, dict) and isinstance(report.get("rows"), list):
            report["rows"] = [_stats_public_row(r) for r in report["rows"]]
        return report

    def _stats_admin_ok() -> bool:
        """Tuân thủ đúng các kiểm tra quản trị hiện có cho trang HTML Thống kê."""
        req_pin = ctx.required_admin_pin()
        if not req_pin:
            return ctx.remote_is_local()
        got_hdr = str(request.headers.get("X-Admin-Pin") or "").strip()
        if got_hdr:
            st, _msg = ctx.verify_pin_value(got_hdr, req_pin)
            return st == 0
        return ctx.pin_session_valid(str(request.cookies.get("booksort_pin") or "").strip())

    @bp.get("/api/statistics")
    def api_statistics():
        missing = _stats_module_missing_response()
        if missing:
            return missing
        try:
            page = max(1, sa._safe_int(request.args.get("page"), 1))
            per_page = max(1, min(200, sa._safe_int(request.args.get("per_page"), 30)))
            report = _stats_public_report(_stats_filters_from_request(), page, per_page)
            return jsonify({"ok": True, "report": report})
        except ValueError as e:
            return jsonify({"ok": False, "error": sa._client_error(e)}), 400
        except (sqlite3.Error, OSError, TypeError, KeyError, AttributeError, RuntimeError):
            _LOG.warning("Không tạo được báo cáo thống kê", exc_info=True)
            return jsonify({"ok": False, "error": "Không tạo được báo cáo thống kê"}), 500

    @bp.get("/api/export/statistics.<fmt>")
    def api_export_statistics(fmt):
        missing = _stats_module_missing_response()
        if missing:
            return missing
        fmt = str(fmt or "").strip().lower()
        if fmt not in ("csv", "xlsx", "pdf"):
            return jsonify({"ok": False, "error": "Định dạng xuất không hợp lệ (chỉ hỗ trợ csv/xlsx/pdf)"}), 400
        try:
            data = sa.station_stats.export_bytes(ctx.db, fmt, **_stats_filters_from_request())
        except ValueError as e:
            return jsonify({"ok": False, "error": sa._client_error(e)}), 400
        except (sqlite3.Error, OSError, ImportError, TypeError, KeyError, AttributeError, RuntimeError):
            _LOG.warning("Không xuất được báo cáo thống kê", exc_info=True)
            return jsonify({"ok": False, "error": "Không xuất được tệp thống kê"}), 500
        if not isinstance(data, (bytes, bytearray)):
            return jsonify({"ok": False, "error": "Máy chủ trả về tệp không hợp lệ"}), 500
        mimetypes = {
            "csv": "text/csv; charset=utf-8",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "pdf": "application/pdf",
        }
        return Response(
            bytes(data),
            mimetype=mimetypes[fmt],
            headers={"Content-Disposition": f'attachment; filename="booksort_thong_ke.{fmt}"'},
        )

    @bp.put("/api/config/mode")
    def api_update_mode_config():
        """Cập nhật active_mode / ai_engine / custom_rules Mode 3 và lưu config.json để App Desktop đồng bộ theo thời gian thực."""
        body = request.get_json(silent=True) or {}
        cfg_path = os.path.join(ctx.db.base_dir, "config.json")
        raw_cfg = sa._read_json(cfg_path, {})
        if not isinstance(raw_cfg, dict):
            raw_cfg = {}

        if "active_mode" in body:
            am = str(body.get("active_mode") or "").strip().lower()
            if am not in ("mode1", "mode2", "mode3", "mode4", "mode5", "mode6"):
                return jsonify({"ok": False, "error": "Chế độ không hợp lệ (chỉ hỗ trợ mode1..mode6)"}), 400
            raw_cfg["active_mode"] = am

        if "ai_engine" in body:
            eng = str(body.get("ai_engine") or "").strip().lower()
            if eng not in ("gemini", "hybrid", "fast"):
                return jsonify({"ok": False, "error": "Động cơ AI không hợp lệ (gemini/hybrid/fast)"}), 400
            raw_cfg["ai_engine"] = eng

        if "capture_delay_ms" in body:
            try:
                raw_cfg["capture_delay_ms"] = max(0, min(2500, int(float(body.get("capture_delay_ms")))))
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "Trễ chụp không hợp lệ (0-2500 ms)"}), 400

        if "stop_to_capture" in body:
            raw_cfg["stop_to_capture"] = bool(body.get("stop_to_capture"))

        if "stop_settle_ms" in body:
            try:
                raw_cfg["stop_settle_ms"] = max(40, min(800, int(float(body.get("stop_settle_ms")))))
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "Thời gian ổn định dừng không hợp lệ (40-800 ms)"}), 400

        if "conveyor_speed" in body:
            try:
                raw_cfg["conveyor_speed"] = max(0, min(255, int(float(body.get("conveyor_speed")))))
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "Tốc độ băng tải không hợp lệ (0-255 PWM)"}), 400

        if "cloud_provider" in body:
            cp = str(body.get("cloud_provider") or "").strip().lower()
            if cp not in ("gemini", "openrouter"):
                return jsonify({"ok": False, "error": "Nhà cung cấp Cloud không hợp lệ (gemini/openrouter)"}), 400
            raw_cfg["cloud_provider"] = cp

        if isinstance(body.get("custom_rules"), dict):
            cur_cr = sa._normalize_custom_rules(raw_cfg.get("custom_rules"))
            max_lens = {"extra_prompt": 1500, "bin1_desc": 600, "bin2_desc": 600, "bin3_desc": 600}
            for k in cur_cr:
                if k in body["custom_rules"]:
                    lim = max_lens.get(k, 120)
                    cur_cr[k] = str(body["custom_rules"][k] or "").strip()[:lim]
            raw_cfg["custom_rules"] = cur_cr

        if isinstance(body.get("subject_rules"), dict):
            raw_cfg["subject_rules"] = sa._normalize_subject_rules(body.get("subject_rules"))
        if isinstance(body.get("class_rules"), dict):
            raw_cfg["class_rules"] = sa._normalize_class_quota_rules(body.get("class_rules"))
        reset_cls = str(body.get("reset_class_done") or "").strip()
        if reset_cls:
            cr_cur = sa._normalize_class_quota_rules(raw_cfg.get("class_rules"))
            if reset_cls == "__all__":
                for cn, cc in cr_cur["classes"].items():
                    cr_cur["done"][cn] = {cc["bin1_subject"]: 0, cc["bin2_subject"]: 0, cc["bin3_subject"]: 0}
            elif reset_cls in cr_cur["classes"]:
                cc = cr_cur["classes"][reset_cls]
                cr_cur["done"][reset_cls] = {cc["bin1_subject"]: 0, cc["bin2_subject"]: 0, cc["bin3_subject"]: 0}
            raw_cfg["class_rules"] = cr_cur
        del_cls = str(body.get("delete_class") or "").strip()
        if del_cls:
            cr_cur = sa._normalize_class_quota_rules(raw_cfg.get("class_rules"))
            if len(cr_cur["classes"]) > 1 and del_cls in cr_cur["classes"]:
                cr_cur["classes"].pop(del_cls, None)
                cr_cur["done"].pop(del_cls, None)
                if cr_cur["active_class"] == del_cls:
                    cr_cur["active_class"] = next(iter(cr_cur["classes"]))
                cr_cur["is_sample_template"] = False
            raw_cfg["class_rules"] = sa._normalize_class_quota_rules(cr_cur)

        try:
            from booksort.ocr import core as core
            if isinstance(raw_cfg.get("custom_rules"), dict) and os.path.abspath(ctx.db.base_dir) == os.path.abspath(core.BASE_DIR):
                cr = raw_cfg["custom_rules"]
                core.MODES["mode3"]["bins"] = {
                    "1R": (cr.get("bin1_name") or "Ngăn 1", cr.get("bin1_desc") or ""),
                    "2R": (cr.get("bin2_name") or "Ngăn 2", cr.get("bin2_desc") or ""),
                    "PASS": (cr.get("bin3_name") or "Ngăn 3", cr.get("bin3_desc") or ""),
                }
                core.MODES["mode3"]["extra_prompt"] = cr.get("extra_prompt") or ""
            if isinstance(raw_cfg.get("subject_rules"), dict) and os.path.abspath(ctx.db.base_dir) == os.path.abspath(core.BASE_DIR):
                if hasattr(core, "apply_subject_rules_to_modes"):
                    core.apply_subject_rules_to_modes(raw_cfg["subject_rules"])
            if isinstance(raw_cfg.get("class_rules"), dict) and os.path.abspath(ctx.db.base_dir) == os.path.abspath(core.BASE_DIR):
                if hasattr(core, "apply_class_rules_to_modes"):
                    core.apply_class_rules_to_modes(raw_cfg["class_rules"])
            from booksort.vision import gemini_vision as _gv_mode
            _gv_mode.save_app_config(cfg_path, raw_cfg)
            saved = True
        except (ImportError, OSError, ValueError, TypeError, AttributeError, RuntimeError):
            saved = sa._write_config_atomic_fallback(cfg_path, raw_cfg)

        if not saved:
            return jsonify({"ok": False, "error": "Không lưu được config.json"}), 500
        cfg_safe = sa._sanitized_config(ctx.db.base_dir)
        ctx.db.log_event(
            "INFO", "DB", "CONFIG_MODE_UPDATED",
            f"Web cập nhật cấu hình phân loại: {cfg_safe['active_mode'].upper()} ({cfg_safe['ai_engine']})",
            {"active_mode": cfg_safe["active_mode"], "ai_engine": cfg_safe["ai_engine"]},
        )
        try:
            sa.fbsync.schedule_judge_live_push(ctx.db)
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
            _LOG.debug("Bỏ qua lỗi (%s:1350)", __name__, exc_info=True)
        return jsonify({"ok": True, "config": cfg_safe})

    @bp.get("/api/db/schema")
    def api_db_schema():
        return jsonify(ctx.db.get_schema_info())

    @bp.post("/api/db/sync")
    def api_db_sync():
        imported = ctx.db.sync_legacy_files()
        catalog_res = ctx.db.import_scans_to_books()
        ctx.db.log_event(
            "INFO", "DB", "DB_SYNC_LEGACY",
            f"Đồng bộ & Biên mục vào kho: scans=+{imported['scans']}, đầu sách mới=+{catalog_res['created_titles']}, gộp=+{catalog_res['merged_copies']}",
            {"imported": imported, "catalog": catalog_res},
        )
        return jsonify({
            "ok": True,
            "imported": imported,
            "catalog_imported": catalog_res,
            "health": ctx.db.health_check(),
        })

    @bp.post("/api/firebase/sync")
    def api_firebase_sync():
        body = request.get_json(silent=True) or {}
        deploy_web = bool(body.get("deploy_web", True))
        res = sa.fbsync.sync_all_to_firebase(ctx.db, deploy_web=deploy_web)
        return jsonify(res), (200 if res.get("ok") else 500)

    @bp.post("/api/db/backup")
    def api_db_backup():
        info = ctx.db.backup_database(ctx.backups_root)
        return jsonify({
            "ok": True,
            "filename": info["filename"],
            "size_bytes": info["size_bytes"],
            "created_at": info["created_at"],
            "download_url": f"/api/db/backup/{urllib.parse.quote(info['filename'])}",
        }), 201

    @bp.get("/api/db/backup/<path:filename>")
    def api_download_backup(filename: str):
        safe_name = os.path.basename(filename)
        if not safe_name.endswith(".db") or safe_name != filename:
            return jsonify({"ok": False, "error": "Tên tệp không hợp lệ"}), 400
        full_p = os.path.realpath(os.path.join(ctx.backups_root, safe_name))
        if not full_p.startswith(os.path.realpath(ctx.backups_root) + os.sep) or not os.path.isfile(full_p):
            return jsonify({"ok": False, "error": "Không tìm thấy bản sao lưu"}), 404
        return send_from_directory(ctx.backups_root, safe_name, as_attachment=True)

    @bp.get("/api/events")
    def api_events():
        return jsonify({
            "items": ctx.db.list_events(
                category=request.args.get("category", ""),
                limit=max(1, min(1000, (sa._safe_int(request.args.get("limit"), 120) if sa._safe_int(request.args.get("limit"), 120) > 0 else 120))),
            )
        })

    # ---------------- EXPORTS (EXCEL UTF-8-BOM CSV) ----------------

    @bp.get("/api/export/allocations.csv")
    def export_allocations_csv():
        import csv as _csv
        import io as _io
        raw_cfg = sa._load_runtime_cfg(ctx.db.base_dir)
        cr6 = sa._normalize_class_quota_rules(raw_cfg.get("class_rules"))
        buf = _io.StringIO()
        buf.write("\ufeff")
        w = _csv.writer(buf)
        w.writerow([
            "Lop", "Khoi",
            "Ngan_1_Mon", "Ngan_1_Can", "Ngan_1_Da_Chia",
            "Ngan_2_Mon", "Ngan_2_Can", "Ngan_2_Da_Chia",
            "Ngan_3_Mon", "Ngan_3_Can", "Ngan_3_Da_Chia",
        ])
        for cname, cc in cr6.get("classes", {}).items():
            dm = (cr6.get("done") or {}).get(cname, {})
            s1, s2, s3 = cc.get("bin1_subject", ""), cc.get("bin2_subject", ""), cc.get("bin3_subject", "")
            w.writerow([sa.ldb.LibraryDB._csv_safe_cell(x) for x in [
                cname, cc.get("grade", ""),
                s1, cc.get("bin1_target", 0), int(dm.get(s1, 0) or 0),
                s2, cc.get("bin2_target", 0), int(dm.get(s2, 0) or 0),
                s3, cc.get("bin3_target", 0), int(dm.get(s3, 0) or 0),
            ]])
        return Response(
            buf.getvalue(),
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="booksort_dinh_muc_theo_lop.csv"'},
        )

    return bp
