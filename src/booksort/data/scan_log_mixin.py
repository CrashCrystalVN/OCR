# -*- coding: utf-8 -*-
"""Mixin ghi nhật ký quét (CSV + SQLite WAL + ảnh), kiểm kê, thống kê và mở Dashboard."""

import csv
import hashlib
import io
import json
import sqlite3
import tempfile
import uuid
import os
import threading
import time
from time import monotonic as _monotonic
from contextlib import nullcontext
from tkinter import filedialog, messagebox

import cv2

from booksort.ocr import core as core
from booksort.library import condition_compare as bcc
from booksort.vision import gemini_vision as gv
from booksort.library import db as ldb
from booksort.core.shelf_locator import resolve_shelf_location
import logging

_LOG = logging.getLogger(__name__)

_SCAN_LOG_ROTATE_BYTES = 5 * 1024 * 1024
_ROTATE_NEGATIVE_COOLDOWN = 30.0


def _rotated_log_is_synced(path):
    """Only an already-synced .1 may be replaced by a new rotation."""
    if not os.path.isfile(path):
        return True
    try:
        st = os.stat(path)
        mtime = round(float(st.st_mtime), 6)
        size = int(st.st_size)
        with ldb.get_db().transaction() as conn:
            row = conn.execute(
                "SELECT mtime, size FROM sync_state WHERE file_key = ?",
                ("scan_log.csv.1",),
            ).fetchone()
        if row is None:
            return False
        return (
            abs(float(row["mtime"] or 0.0) - mtime) < 1e-6
            and int(row["size"] or 0) == size
        )
    except (sqlite3.Error, OSError, ValueError, TypeError, RuntimeError, KeyError, AttributeError):
        return False


def _encode_csv_rows(rows, header, bom):
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(header)
    for r in rows:
        writer.writerow([_csv_safe(v) for v in r])
    data = buf.getvalue().encode("utf-8")
    return (b"\xef\xbb\xbf" + data) if bom else data


def _atomic_replace_bytes(path, data):
    directory = os.path.dirname(os.path.abspath(path)) or "."
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix=os.path.basename(path) + ".", suffix=".tmp", delete=False) as f:
            temp_path = f.name
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, path)
        temp_path = None
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def _normalize_header(header):
    normalized = {}
    for name in header:
        key = name.strip().lower()
        if not key:
            raise ValueError("CSV header has an empty column")
        if key in normalized:
            raise ValueError(f"CSV header has duplicate column: {name}")
        normalized[key] = name
    return normalized


def _read_existing_csv(path):
    with open(path, "rb") as f:
        raw = f.read()
    had_bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    if not text.strip():
        raise ValueError("CSV header missing")
    try:
        parsed = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as exc:
        raise ValueError("CSV is malformed") from exc
    if not parsed or not parsed[0]:
        raise ValueError("CSV header missing")
    header = parsed[0]
    normalized = _normalize_header(header)
    if "bin" not in normalized or not ({"scan_id", "scan_uid"} & set(normalized)):
        raise ValueError("CSV header is not a compatible scan log")
    rows = []
    for row in parsed[1:]:
        if not row or all(cell == "" for cell in row):
            continue
        if len(row) != len(header):
            raise ValueError("CSV row width does not match the header")
        rows.append(row)
    return raw, had_bom, header, normalized, rows


def _rotated_archive_uids(path):
    """Return explicit row UIDs, or None when the archive is not safely verifiable."""
    try:
        _raw, _had_bom, header, normalized, rows = _read_existing_csv(path)
    except (OSError, UnicodeError, csv.Error, ValueError):
        return None
    uid_name = normalized.get("scan_uid")
    alias_name = normalized.get("scan_id")
    if uid_name is None and alias_name is None:
        return None
    uid_index = header.index(uid_name) if uid_name is not None else None
    alias_index = header.index(alias_name) if alias_name is not None else None
    uids = []
    for row in rows:
        uid = ""
        if uid_index is not None and uid_index < len(row):
            uid = row[uid_index].strip()
        if not uid and alias_index is not None and alias_index < len(row):
            uid = row[alias_index].strip()
        if not uid:
            return None
        uids.append(uid)
    return uids


def _archive_uids_recorded(uids):
    unique = list(dict.fromkeys(uids))
    if not unique:
        return True
    found = set()
    try:
        with ldb.get_db().transaction() as conn:
            for start in range(0, len(unique), 400):
                chunk = unique[start:start + 400]
                placeholders = ",".join("?" for _ in chunk)
                for table in ("scans", "scan_tombstones"):
                    rows = conn.execute(
                        f"SELECT scan_uid FROM {table} WHERE scan_uid IN ({placeholders})",
                        chunk,
                    ).fetchall()
                    for row in rows:
                        found.add(row[0])
    except (sqlite3.Error, OSError, ValueError, TypeError, RuntimeError, AttributeError):
        return False
    return all(uid in found for uid in unique)


def _rotated_log_can_replace(path, latest_sqlite_id, negative_cache):
    if not os.path.isfile(path):
        negative_cache.pop(path, None)
        return True
    synced = _rotated_log_is_synced(path)
    if not synced and not latest_sqlite_id:
        return False
    try:
        st = os.stat(path)
        fingerprint = (st.st_mtime_ns, st.st_size)
    except OSError:
        return False
    now = _monotonic()
    cached = negative_cache.get(path)
    if cached is not None and cached[0] == fingerprint and now < cached[1]:
        if not synced:
            return False
        current_uids = _rotated_archive_uids(path)
        if current_uids is not None and _archive_uids_recorded(current_uids):
            negative_cache.pop(path, None)
            return True
        negative_cache[path] = (fingerprint, cached[1])
        return False
    uids = _rotated_archive_uids(path)
    if uids is None or not _archive_uids_recorded(uids):
        negative_cache[path] = (fingerprint, now + _ROTATE_NEGATIVE_COOLDOWN)
        return False
    negative_cache.pop(path, None)
    return True


def _field_from_row(row, normalized, field):
    actual = normalized.get(field)
    if actual is None and field == "scan_id":
        actual = normalized.get("scan_uid")
    return row.get(actual, "") if actual is not None else ""


def _format_scan_row(row, header, canonical_norm):
    values = []
    for name in header:
        key = name.strip().lower()
        if key == "scan_uid":
            values.append(row.get("scan_id", row.get("scan_uid", "")))
        elif key in canonical_norm:
            values.append(row.get(key, ""))
        else:
            values.append(row.get(name, row.get(name.strip(), "")))
    return values


def _csv_safe(val):
    if val is None or isinstance(val, (int, float, bool)):
        return val
    s = str(val)
    if s.lstrip()[:1] in ("=", "+", "-", "@"):
        return "'" + s
    return s


def _append_scan_row_values(path, values, ending):
    buf = io.StringIO(newline="")
    csv.writer(buf, lineterminator="\r\n").writerow([_csv_safe(v) for v in values])
    payload = buf.getvalue().encode("utf-8")
    prefix = b"" if ending in (b"\n", b"\r") else b"\r\n"
    with open(path, "ab") as f:
        f.write(prefix + payload)
        f.flush()
        os.fsync(f.fileno())


def _append_scan_row_to_csv(path, row):
    canonical = [str(h).strip() for h in core.CSV_HEADER]
    canonical_norm = {h.lower() for h in canonical}
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        data = _encode_csv_rows([[row.get(h, "") for h in canonical]], canonical, bom=True)
        _atomic_replace_bytes(path, data)
        return

    with open(path, "rb") as f:
        header_line = f.readline()
        f.seek(-1, os.SEEK_END)
        last_byte = f.read(1)

    fast_header = None
    fast_normalized = None
    try:
        header_text = header_line.decode("utf-8-sig")
        parsed_header = list(csv.reader(io.StringIO(header_text, newline=""), strict=True))
        if len(parsed_header) == 1 and parsed_header[0]:
            fast_header = parsed_header[0]
            fast_normalized = _normalize_header(fast_header)
    except (UnicodeError, csv.Error, ValueError):
        fast_header = None

    if fast_header is not None:
        header_keys = set(fast_normalized)
        missing = [name for name in canonical if name.lower() not in header_keys]
        if missing and "scan_id" in missing and "scan_uid" in header_keys:
            missing.remove("scan_id")
        if not missing:
            values = _format_scan_row(row, fast_header, canonical_norm)
            _append_scan_row_values(path, values, last_byte)
            return

    raw, had_bom, header, normalized, existing_rows = _read_existing_csv(path)
    header_keys = set(normalized)
    missing = [name for name in canonical if name.lower() not in header_keys]
    if missing and "scan_id" in missing and "scan_uid" in header_keys:
        missing.remove("scan_id")

    if missing:
        extras = []
        for name in header:
            key = name.strip().lower()
            if key in canonical_norm:
                continue
            if key == "scan_uid" and "scan_id" not in header_keys:
                continue
            extras.append(name)
        new_header = canonical + extras
        upgraded_rows = []
        for existing in existing_rows:
            padded = list(existing) + [""] * (len(header) - len(existing))
            original = {header[i]: padded[i] for i in range(len(header))}
            out = []
            for name in new_header:
                key = name.strip().lower()
                if key in canonical_norm:
                    out.append(_field_from_row(original, normalized, key))
                else:
                    out.append(original.get(name, original.get(name.strip(), "")))
            upgraded_rows.append(out)
        new_row = []
        for name in new_header:
            key = name.strip().lower()
            if key in canonical_norm:
                new_row.append(row.get(key, ""))
            else:
                new_row.append(row.get(name, row.get(name.strip(), "")))
        upgraded_rows.append(new_row)
        data = _encode_csv_rows(upgraded_rows, new_header, bom=had_bom)
        _atomic_replace_bytes(path, data)
        return

    values = _format_scan_row(row, header, canonical_norm)
    _append_scan_row_values(path, values, raw[-1:])


def _scan_identity(scan):
    """Assign once before queueing. An ESP retry may arrive as a fresh dict."""
    uid = str(scan.get("scan_uid") or "").strip()
    if uid:
        return uid
    operation = str(scan.get("op_id") or "").strip()
    if operation:
        uid = "op_" + hashlib.sha256(operation.encode("utf-8")).hexdigest()
    else:
        uid = f"{time.strftime('%Y%m%d_%H%M%S')}_{scan['id']:03d}_{uuid.uuid4().hex}"
    if "scan_uid" not in scan:
        return scan.setdefault("scan_uid", uid)
    scan["scan_uid"] = uid
    return uid


def _station_metadata(scan, metadata):
    """Merge station timing/routing fields into the scan metadata for the DB write.

    Preserves the caller's metadata (dict or JSON string) and never mutates the
    scan or the metadata input. ``station_ocr_ms`` is only written when the scan
    actually carries ``t_ocr``; no fallback timing is invented. ``station_queued``
    and ``station_route_uid`` are only written when an ``op_id`` exists, so events
    can be matched through the operation even when ``scan_uid`` is already set.
    """
    additions = {}
    t_ocr = scan.get("t_ocr")
    if t_ocr is not None:
        try:
            additions["station_ocr_ms"] = int(t_ocr)
        except (TypeError, ValueError):
            pass
    operation = str(scan.get("op_id") or "").strip()
    if operation:
        additions["station_queued"] = bool(scan.get("queued"))
        additions["station_route_uid"] = "op_" + hashlib.sha256(
            operation.encode("utf-8")
        ).hexdigest()
    if not additions:
        return metadata
    if isinstance(metadata, dict):
        merged = dict(metadata)
        merged.update(additions)
        return merged
    if isinstance(metadata, str):
        try:
            parsed = json.loads(metadata)
        except (TypeError, ValueError):
            return metadata
        if not isinstance(parsed, dict):
            return metadata
        parsed.update(additions)
        return json.dumps(parsed, ensure_ascii=False)
    return additions


def _save_scan_image(uid, crop):
    if crop is None or not getattr(crop, "size", 0):
        return ""
    # Keep caller-supplied identifiers out of filesystem paths.
    name = hashlib.sha256(uid.encode("utf-8")).hexdigest() + ".jpg"
    path = os.path.join(core.SCANS_DIR, name)
    try:
        os.makedirs(core.SCANS_DIR, exist_ok=True)
        if not os.path.isfile(path):
            ok, data = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            if not ok:
                raise ValueError("JPEG encode failed")
            temp_name = None
            try:
                with tempfile.NamedTemporaryFile(dir=core.SCANS_DIR, delete=False) as temp:
                    temp_name = temp.name
                    temp.write(data.tobytes())
                # Publish a complete JPEG only. A simultaneous retry keeps the first file.
                try:
                    if os.name == "nt":
                        os.rename(temp_name, path)
                    else:
                        os.link(temp_name, path)
                except FileExistsError:
                    pass
            finally:
                if temp_name:
                    try:
                        os.unlink(temp_name)
                    except FileNotFoundError:
                        pass
        if os.path.getsize(path) > 0:
            return os.path.join("scans", name)
    except (OSError, ValueError, cv2.error):
        _LOG.warning("Không lưu được ảnh, vẫn ghi lượt quét", exc_info=True)
    return ""


class ScanLoggingMixin:
    """Quản lý ghi log lượt quét, làm giàu sách từ Web, kiểm kê và thống kê KPI."""

    def _open_dashboard(self):
        try:
            from booksort.web import server_app as dashboard_server
            url = dashboard_server.ensure_dashboard_running(open_browser=True)
            self.log_ai(f"[Dashboard] Đã mở Live Dashboard tại {url}")
        except (ImportError, OSError, RuntimeError, ValueError, AttributeError) as e:
            self.log_ai(f"[CẢNH BÁO] Không mở được Dashboard: {e}")

    def _open_judge_view(self):
        try:
            import webbrowser
            from booksort.web import server_app as dashboard_server
            url = dashboard_server.ensure_dashboard_running(open_browser=False)
            try:
                from booksort.data import firebase_sync as _fbs
                _fbs.schedule_judge_live_push()
            except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:40)", __name__, exc_info=True)
            judge_url = f"{url}/judge"
            webbrowser.open(judge_url)
            self.log_ai(f"[Dashboard] Đã mở Màn hình Ban Giám Khảo (chỉ xem) tại {judge_url}")
        except (ImportError, OSError, RuntimeError, ValueError, AttributeError) as e:
            self.log_ai(f"[CẢNH BÁO] Không mở được Màn hình BGK: {e}")

    def _io_worker(self):
        """Luồng ghi đĩa & SQLite nền giúp _ai_worker không bị nghẽn bởi JPEG/CSV/DB I/O."""
        while True:
            item = self._io_q.get()
            try:
                if item is None:
                    break
                scan, crop, cover_phash = item
                self._write_scan_log_sync(scan, crop, cover_phash)
            except (sqlite3.Error, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, csv.Error, cv2.error):
                _LOG.exception("Không ghi được lượt quét vào nhật ký")
            finally:
                try:
                    self._io_q.task_done()
                except ValueError:
                    pass

    def _append_scan_log(self, scan: dict, crop=None):
        _scan_identity(scan)
        cover_phash = bcc.compute_cover_phash_from_array(crop) if (crop is not None and getattr(crop, "size", 0) > 0) else ""
        io_q = getattr(self, "_io_q", None)
        if io_q is not None:
            crop_copy = crop.copy() if (crop is not None and getattr(crop, "size", 0) > 0) else None
            queued = dict(scan)
            if not queued.get("mode_key"):
                queued["mode_key"] = getattr(self, "active_mode", "mode1")
            if not queued.get("engine"):
                queued["engine"] = getattr(self, "ai_engine", "hybrid")
            io_q.put((queued, crop_copy, cover_phash))
        else:
            self._write_scan_log_sync(scan, crop, cover_phash)

    def _write_scan_log_sync(self, scan: dict, crop=None, cover_phash: str = ""):
        mode_key_now = str(scan.get("mode_key") or getattr(self, "active_mode", "mode1") or "mode1").strip().lower()
        cfg_now = getattr(self, "config", None)
        sync_enabled = bool(
            getattr(self, "classification_sync_enabled", False)
            or (isinstance(cfg_now, dict) and cfg_now.get("classification_sync_enabled", False))
        )
        # Cô lập Mode Phân loại (mode1..mode6): chỉ giữ lịch sử phiên trong RAM (không ghi ảnh/SQLite/CSV/Drive/Firebase/SLiMS-bg).
        if mode_key_now in ("mode1", "mode2", "mode3", "mode4", "mode5", "mode6") and not sync_enabled:
            return
        img_rel = ""
        try:
            scan_id = _scan_identity(scan)
            img_rel = _save_scan_image(scan_id, crop)
            raw_conf = scan.get("conf", 0.0)
            raw_t_ocr = scan.get("t_ocr")
            raw_t_cmd = scan.get("t_cmd")
            t_ocr_val = raw_t_ocr if raw_t_ocr is not None else (raw_t_cmd if raw_t_cmd is not None else 0)
            t_cmd_val = raw_t_cmd if raw_t_cmd is not None else (raw_t_ocr if raw_t_ocr is not None else 0)
            row = {
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "event": "scan",
                "scan_id": scan_id,
                "ocr_text": scan.get("text", ""),
                "bin": scan.get("bin", ""),
                "via": scan.get("via", ""),
                "ai_note": scan.get("note", ""),
                "ocr_conf": round(float(raw_conf or 0.0), 3),
                "ocr_frames": 1,
                "ocr_agree": 1.0,
                "t_ocr_ms": int(t_ocr_val or 0),
                "t_cls_ms": int(scan.get("t_cmd_send_ms") or 0),
                "t_cmd_ms": int(t_cmd_val or 0),
                "ocr_bad": 0,
                "image": img_rel,
                "mode_key": scan.get("mode_key") or getattr(self, "active_mode", "mode1"),
                "engine": scan.get("engine") or getattr(self, "ai_engine", "hybrid"),
            }
            # Ghi đồng bộ trực tiếp vào SQLite WAL (Web Database thời gian thực)
            rec = None
            latest_db_id = False
            try:
                shelf_loc = resolve_shelf_location(
                    title=row["ocr_text"],
                    category=row["ai_note"],
                )["label"] if row["bin"] in ("1R", "2R", "PASS") else ""
                rec = ldb.get_db().record_scan({
                    "scan_uid": scan_id,
                    "scanned_at": row["time"],
                    "ocr_text": row["ocr_text"],
                    "bin": row["bin"],
                    "via": row["via"],
                    "ai_note": row["ai_note"],
                    "ocr_conf": row["ocr_conf"],
                    "latency_ms": row["t_cmd_ms"],
                    "mode_key": scan.get("mode_key") or getattr(self, "active_mode", "mode1"),
                    "engine": scan.get("engine") or getattr(self, "ai_engine", "hybrid"),
                    "image_path": img_rel,
                    "cover_phash": cover_phash,
                    "tier_hit": scan.get("tier_hit", ""),
                    "t0_ms": int(scan.get("t0_ms", 0) or 0),
                    "t1_ms": int(scan.get("t1_ms", 0) or 0),
                    "t2_ms": int(scan.get("t2_ms", 0) or 0),
                    "shelf_location": shelf_loc,
                    "metadata_json": _station_metadata(
                        scan,
                        scan.get("metadata")
                        or scan.get("metadata_json")
                        or scan.get("search_meta")
                        or {},
                    ),
                })
                if isinstance(rec, dict):
                    try:
                        latest_db_id = int(rec.get("id") or 0) > 0
                    except (TypeError, ValueError):
                        latest_db_id = False
                if shelf_loc and hasattr(self, "log_ai"):
                    self.log_ai(f"[Vị trí kệ] {shelf_loc}")
                if (
                    row["bin"] in ("1R", "2R", "PASS")
                    and crop is not None
                    and getattr(crop, "size", 0) > 0
                    and isinstance(rec, dict)
                    and rec.get("id")
                    and not getattr(self, "_disable_slims_bg", False)
                ):
                    try:
                        cfg_bg = gv.load_app_config()
                        has_ck = bool(
                            str(cfg_bg.get("openrouter_api_key") or "").strip()
                            or str(cfg_bg.get("gemini_api_key") or "").strip()
                        )
                        if (
                            cfg_bg.get("slims_bg_auto_enrich", False)
                            and str(row.get("engine") or "").strip().lower() != "fast"
                            and has_ck
                        ):
                            from booksort.vision.slims_bg_worker import get_slims_bg_pool

                            def _on_bg_done(meta: dict):
                                if hasattr(self, "log_ai"):
                                    t_s = meta.get("title") or row["ocr_text"]
                                    au_s = meta.get("author") or "—"
                                    pb_s = meta.get("publisher") or "—"
                                    ddc_s = meta.get("ddc") or "—"
                                    self.log_ai(f"[SLiMS nền] {t_s} | {au_s} | {pb_s} | DDC {ddc_s}")

                            get_slims_bg_pool().submit_scan(
                                db_scan_id=int(rec["id"]),
                                scan_uid=scan_id,
                                img_bgr=crop,
                                ocr_text=row["ocr_text"],
                                on_done=_on_bg_done,
                            )
                    except (ImportError, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
                        _LOG.debug("Bỏ qua lỗi (%s:161)", __name__, exc_info=True)
                du = getattr(self, "drive_uploader", None)
                if du is not None:
                    du.notify_scan_activity()
                try:
                    from booksort.data import firebase_sync as _fbs
                    _fbs.schedule_judge_live_push(ldb.get_db())
                except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                    _LOG.debug("Bỏ qua lỗi (%s:169)", __name__, exc_info=True)
            except (sqlite3.Error, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError) as e:
                try:
                    core.dbglog.log_debug_error("ERR_SCAN_DB_WRITE", "Ghi lượt quét vào SQLite thất bại", level="WARNING", err=e)
                except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
                    _LOG.debug("Bỏ qua lỗi (%s:174)", __name__, exc_info=True)
            # Ghi CSV sau SQLite, độc lập để lỗi bên này không ảnh hưởng bên kia.
            try:
                with self.csv_lock:
                    recent = self.__dict__.setdefault("_recent_csv_uids", {})
                    if scan_id not in recent:
                        rotated = core.SCAN_LOG_FILE + ".1"
                        if (
                            os.path.exists(core.SCAN_LOG_FILE)
                            and os.path.getsize(core.SCAN_LOG_FILE) >= _SCAN_LOG_ROTATE_BYTES
                            and _rotated_log_can_replace(
                                rotated,
                                latest_db_id,
                                self.__dict__.setdefault("_rotate_negative_cache", {}),
                            )
                        ):
                            try:
                                os.replace(core.SCAN_LOG_FILE, rotated)
                            except OSError:
                                _LOG.warning(
                                    "Không xoay được CSV, ghi tiếp vào tệp hiện tại",
                                    exc_info=True,
                                )
                        _append_scan_row_to_csv(core.SCAN_LOG_FILE, row)
                        recent[scan_id] = None
                        if len(recent) > 1024:
                            del recent[next(iter(recent))]
            except (OSError, csv.Error, UnicodeError, ValueError):
                _LOG.warning("Không ghi được CSV (SQLite đã được thử ghi trước đó)", exc_info=True)
        except (sqlite3.Error, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, csv.Error, cv2.error) as e:
            try:
                core.dbglog.log_debug_error("ERR_SCAN_LOG_WRITE", "Ghi nhật ký quét CSV/ảnh thất bại", level="WARNING", err=e)
            except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:179)", __name__, exc_info=True)

    def label_last(self, truth_code, scan=None):
        # Only the UI thread owns the displayed snapshot and the feedback counters.
        if scan is None:
            scan = getattr(self, "_displayed_scan", getattr(self, "last_scan", None))
        if not scan or scan.get("bin") == "EMPTY" or scan.get("id") is None:
            return False
        code = scan["bin"] if truth_code is None else truth_code
        if code not in ("1R", "2R", "PASS", "REJECT", "STOP"):
            return False
        previous = scan.get("feedback")
        if previous == code:
            return False
        text = str(scan.get("text") or "").strip()
        mode = scan.get("mode_key") or getattr(self, "active_mode", "mode1")
        cfg_fb = getattr(self, "config", None)
        sync_fb = bool(
            getattr(self, "classification_sync_enabled", False)
            or (isinstance(cfg_fb, dict) and cfg_fb.get("classification_sync_enabled", False))
        )
        if text and not gv.is_generic_book_label(text):
            if code in ("1R", "2R", "PASS"):
                if sync_fb:
                    try:
                        ldb.get_db().upsert_learned(text, code, source="user", mode_key=mode)
                    except (sqlite3.Error, OSError, RuntimeError, ValueError, TypeError, AttributeError) as exc:
                        self.log_ai(f"Không lưu được nhãn cho lượt {scan['id']}: {exc}")
                        return False
                self.store.add(text, code, src="user", mode_key=mode)
            elif previous in ("1R", "2R", "PASS"):
                if sync_fb:
                    try:
                        ldb.get_db().retract_user_pattern(text, previous, mode)
                    except (sqlite3.Error, OSError, RuntimeError, ValueError, TypeError, AttributeError) as exc:
                        self.log_ai(f"Không thể thu hồi nhãn của lượt {scan['id']}: {exc}")
                        return False
                self.store.retract_user_pattern(text, previous, mode)
            cb = getattr(self, "cover_bank", None)
            crop = scan.get("review_crop")
            if (
                cb is not None
                and getattr(crop, "size", 0)
                and previous not in ("1R", "2R", "PASS")
                and code in ("1R", "2R", "PASS")
            ):
                try:
                    tight = core.VisualCoverBank.extract_tight_book_crop(crop, scan_zone="full")
                    if tight is None and min(crop.shape[:2]) >= 110:
                        tight = crop
                    if tight is not None:
                        cb.add_cover(tight, text, conf=0.98)
                except (cv2.error, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                    _LOG.warning("Không lưu được bìa cho lượt %s", scan["id"], exc_info=True)
            threading.Thread(target=self._retrain_ml, daemon=True).start()
        with self.stats_lock:
            if previous:
                self.stats["ok" if previous == scan["bin"] else "fix"] -= 1
            self.stats["ok" if code == scan["bin"] else "fix"] += 1
            scan["feedback"] = code
        self.log_ai(f"[OK] Lượt {scan['id']} · {text[:40]} → {code}")
        self._refresh_stats()
        if hasattr(self, "_show_feedback_state"):
            self._show_feedback_state()
        return True

    # ============================ KIỂM KÊ & THỐNG KÊ ============================
    def _refresh_stats(self):
        with self.stats_lock:
            ok, fix = self.stats["ok"], self.stats["fix"]
        total_cnt = int(getattr(self, "_total_scans_count", 0) or 0)
        total_ms = int(getattr(self, "_total_cmd_ms_sum", 0) or 0)
        if total_cnt > 0:
            total = total_cnt
            avg_t = int(total_ms / total_cnt)
        else:
            with self.scans_lock:
                hist = self.history
                total = len(hist)
                avg_t = int(sum(int(x.get("t_cmd", 0) or 0) for x in hist) / total) if total else 0
        acc = f"{ok}/{ok+fix} · {ok/(ok+fix):.0%}" if (ok + fix) > 0 else "--"
        self.kpi_total.configure(text=str(total))
        self.kpi_acc.configure(text=acc)
        self.kpi_time.configure(text=f"{avg_t}ms")

    def _refresh_inventory(self):
        if hasattr(self.inventory, "_load"):
            self.inventory._load()
        if hasattr(self.inventory, "snapshot"):
            inv_snap = self.inventory.snapshot()
        else:
            inv_lock = getattr(self.inventory, "lock", None)
            with inv_lock if inv_lock is not None else nullcontext():
                inv_snap = {s: dict(c) for s, c in dict(self.inventory.data).items()}
        for item in self.inv_tree.get_children():
            self.inv_tree.delete(item)
        total_all = 0
        for subj, counts in sorted(inv_snap.items()):
            g10 = counts.get("10", 0)
            g11 = counts.get("11", 0)
            g12 = counts.get("12", 0)
            g_other = counts.get("Khác", 0)
            tot = g10 + g11 + g12 + g_other
            total_all += tot
            self.inv_tree.insert("", "end", values=(subj, g10, g11, g12, g_other, tot))
        self.inv_total_lbl.configure(text=f"Đã kiểm kê: {total_all} cuốn")
        if hasattr(self, "_render_refined_inventory_cards"):
            self._render_refined_inventory_cards(total_all)
        m5_card = getattr(self, "_m5_ai_card", None)
        if m5_card is not None:
            if getattr(self, "active_mode", "mode1") == "mode5":
                m5_card.grid()
            else:
                m5_card.grid_remove()
        if hasattr(self, "_refresh_mode_rule_bar"):
            self._refresh_mode_rule_bar()

    def _export_inventory(self):
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["Môn học", "Lớp 10", "Lớp 11", "Lớp 12", "Khác", "Tổng"])
            for item in self.inv_tree.get_children():
                w.writerow([_csv_safe(v) for v in self.inv_tree.item(item, "values")])
        messagebox.showinfo("Xuất CSV", f"Đã lưu bảng kiểm kê tại:\n{path}")

    def _clear_inventory(self):
        if messagebox.askyesno("Xác nhận", "Xóa toàn bộ dữ liệu kiểm kê hiện tại?"):
            self.inventory.reset()
            try:
                ldb.get_db().reset_inventory()
            except (sqlite3.Error, OSError, RuntimeError, ValueError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:273)", __name__, exc_info=True)
            self._refresh_inventory()

