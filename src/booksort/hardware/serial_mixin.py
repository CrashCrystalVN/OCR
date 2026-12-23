# -*- coding: utf-8 -*-
"""Mixin điều khiển giao tiếp Serial ESP32-S3 cho ModernBookSortApp."""

import re
import queue
import sqlite3
import threading
import time
import uuid

import serial
import serial.tools.list_ports

from booksort.ocr import core as core
from booksort.vision import gemini_vision as gv
from booksort.library import db as ldb
from booksort.data import station_events as station_events
from booksort.hardware.esp32_protocol import (
    ROUTING_OP_CMDS,
    encode_serial_cmd,
    is_critical_serial_cmd,
    make_routing_op_cmd,
    split_routing_op_id,
)
from booksort.hardware.route_tracker import (
    DEFAULT_ROUTE_PENDING_TTL_S as ROUTE_PENDING_TTL_S,  # noqa: F401
    commit_mode4_inventory,
    get_route_tracker,
    prune_app_route_pending,
)
from booksort.ui.theme import C_AMBER, C_EMERALD, C_ROSE, C_SKY
import logging

_LOG = logging.getLogger(__name__)


def _is_esp_reboot_line(clean: str) -> bool:
    up = str(clean or "").strip().upper()
    if not up:
        return False
    if up.startswith(("RFID_STATUS:", "ACK:", "RFID MFRC522:")):
        return False
    if "BOOK SORTING" in up or "BOOKSORT" in up:
        return True
    if up == "READY" or up.startswith(("READY:", "READY ")):
        return True
    if "ESP32" in up and "READY" in up:
        return True
    if up == "BOOT" or up.startswith(("BOOT:", "BOOT ", "BOOTING", "ESP_BOOT", "ESP32_BOOT", "RST:")):
        return True
    return False


class _TxCommand(str):
    """A queued command belongs to one serial connection and capture session."""
    def __new__(cls, cmd, port, session):
        item = super().__new__(cls, cmd)
        item.port = port
        item.session = session
        return item


class SerialHardwareMixin:
    """Quản lý kết nối Serial, đọc/ghi hàng đợi lệnh và xử lý phản hồi từ ESP32-S3."""

    def refresh_ports(self):
        port_infos = list(serial.tools.list_ports.comports())
        ports = [p.device for p in port_infos]
        self._bt_ports = {
            p.device for p in port_infos
            if "bluetooth" in str(getattr(p, "description", "") or "").lower()
            or "bthenum" in str(getattr(p, "hwid", "") or "").lower()
        }
        if not ports:
            ports = ["Không có cổng"]
        self.port_menu.configure(values=ports)
        if self.port_var.get() not in ports:
            usb_first = next(
                (p.device for p in port_infos if getattr(p, "vid", None) is not None and p.device not in self._bt_ports),
                None,
            )
            self.port_var.set(usb_first or ports[0])

    def toggle_serial(self):
        if self.ser is not None or getattr(self, "_serial_connecting", False):
            self.disconnect_serial()
        else:
            self.connect_serial()

    def connect_serial(self):
        port = self.port_var.get()
        if not port or "Không" in port:
            return
        self.disconnect_serial()
        seq = int(getattr(self, "_serial_connect_seq", 0)) + 1
        self._serial_connect_seq = seq
        self._serial_connecting = True
        baud = getattr(core, "BAUD_RATE", getattr(core, "BAUD", 115200))
        self.ui_q.put(("esp_pill", (f"ESP32: Đang kết nối {port}...", C_AMBER, False)))

        def _open_worker():
            try:
                ser = serial.Serial()
                ser.port = port
                ser.baudrate = baud
                ser.timeout = 0.2
                ser.write_timeout = 0.5
                ser.dtr = True
                ser.rts = False
                ser.open()
                if getattr(self, "_closing", False) or seq != getattr(self, "_serial_connect_seq", seq):
                    try:
                        ser.close()
                    except (OSError, ValueError, RuntimeError, AttributeError):
                        _LOG.debug("Bỏ qua lỗi (%s:63)", __name__, exc_info=True)
                    return
                reader_done = threading.Event()
                with self.ser_lock:
                    if getattr(self, "_closing", False) or seq != getattr(self, "_serial_connect_seq", seq):
                        try:
                            ser.close()
                        except (OSError, ValueError, RuntimeError, AttributeError):
                            _LOG.debug("Bỏ qua lỗi (%s:stale_close)", __name__, exc_info=True)
                        return
                    events_map = getattr(self, "_serial_reader_events", None)
                    if not isinstance(events_map, dict):
                        events_map = {}
                        self._serial_reader_events = events_map
                    events_map[id(ser)] = reader_done
                    self.ser = ser
                self._serial_connecting = False
                self._serial_tx_fail_streak = 0
                self.ui_q.put(("esp_pill", (f"ESP32: {port}", C_EMERALD, True)))
                self.log_esp(f"Đã kết nối {port} @ {baud}")
                try:
                    station_events.note_connected()
                except (AttributeError, RuntimeError, ValueError, TypeError):
                    _LOG.debug("Bỏ qua lỗi telemetry kết nối", exc_info=True)
                threading.Thread(target=self._serial_reader, args=(ser, reader_done), daemon=True).start()
                time.sleep(0.3)
                if not getattr(self, "_closing", False) and seq == getattr(self, "_serial_connect_seq", seq):
                    with self.ser_lock:
                        still_same = (self.ser is ser)
                    if still_same:
                        self.send_cmd("STATUS")
            except (serial.SerialException, OSError, ValueError, RuntimeError, TypeError, AttributeError) as e:
                if seq == getattr(self, "_serial_connect_seq", seq):
                    self._serial_connecting = False
                    err_code = "ERR_HW_SERIAL_PERMISSION" if ("permission" in str(e).lower() or "access" in str(e).lower()) else "ERR_HW_SERIAL_NOT_CONNECTED"
                    rep = core.dbglog.report_hardware_error(err_code, detail=f"{port}: {e}", port=port)
                    self.log_esp(rep["formatted"])
                    self.ui_q.put(("esp_pill", ("ESP32: Lỗi kết nối", C_ROSE, False)))

        threading.Thread(target=_open_worker, daemon=True).start()

    def disconnect_serial(self):
        self._serial_connect_seq = int(getattr(self, "_serial_connect_seq", 0)) + 1
        self._serial_connecting = False
        with self.ser_lock:
            ser = self.ser
            self.ser = None
            events_map = getattr(self, "_serial_reader_events", None)
            reader_done = (
                events_map.pop(id(ser), None)
                if (ser is not None and isinstance(events_map, dict))
                else None
            )
        try:
            station_events.note_disconnect()
        except (AttributeError, RuntimeError, ValueError, TypeError):
            _LOG.debug("Bỏ qua lỗi telemetry ngắt kết nối", exc_info=True)
        self.conveyor_running = False
        self._invalidate_pending_captures()
        self._reset_route_tracking("DISCONNECT_SERIAL")
        tx_q = getattr(self, "_serial_tx_q", None)
        if tx_q is not None:
            tx_lock = self.__dict__.setdefault("_serial_tx_lock", threading.Lock())
            with tx_lock:
                drained_none = False
                while not tx_q.empty():
                    try:
                        item = tx_q.get_nowait()
                        if item is None:
                            drained_none = True
                    except queue.Empty:
                        break
                if drained_none:
                    tx_q.put(None)
        if ser:

            def _close_bg(s, ev):
                try:
                    if hasattr(s, "cancel_read"):
                        s.cancel_read()
                except (OSError, AttributeError, ValueError, RuntimeError):
                    _LOG.debug("Bỏ qua lỗi (%s:cancel_read)", __name__, exc_info=True)
                try:
                    if hasattr(s, "cancel_write"):
                        s.cancel_write()
                except (OSError, AttributeError, ValueError, RuntimeError):
                    _LOG.debug("Bỏ qua lỗi (%s:112)", __name__, exc_info=True)
                if ev is not None:
                    try:
                        ev.wait(0.35)
                    except (RuntimeError, ValueError):
                        pass
                try:
                    with self._write_lock():
                        if getattr(self, "_serial_resync_port", None) is s:
                            self._serial_resync_port = None
                        s.close()
                except (OSError, AttributeError, ValueError, RuntimeError):
                    _LOG.debug("Bỏ qua lỗi (%s:116)", __name__, exc_info=True)

            self._serial_close_thread = threading.Thread(target=_close_bg, args=(ser, reader_done), daemon=True)
            self._serial_close_thread.start()
        self.ui_q.put(("esp_pill", ("ESP32: Chưa kết nối", C_ROSE, False)))

    def _serial_heartbeat(self, ser):
        """Gửi PING định kỳ để firmware biết host còn sống (watchdog dừng băng tải nếu quá 5s)."""
        while not getattr(self, "_closing", False):
            with self.ser_lock:
                if self.ser is not ser:
                    break
            try:
                if not getattr(ser, "is_open", True):
                    break
            except (serial.SerialException, OSError, AttributeError, RuntimeError, ValueError):
                break
            try:
                self._prune_expired_route_pending()
            except (RuntimeError, ValueError, TypeError, AttributeError, KeyError):
                _LOG.debug("Lỗi dọn route pending hết hạn", exc_info=True)
            try:
                tx = getattr(self, "_serial_tx_q", None)
                idle = tx is None or tx.empty()
                if idle:
                    self.send_cmd("PING")
                with self._operator_lock():
                    uncertain = getattr(self, "_operator_uncertain", False)
                if idle and (getattr(self, "_active_page", "") == "monitor"
                             or uncertain):
                    self.send_cmd("STATUS")
            except (serial.SerialException, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                _LOG.debug("Không gửi được heartbeat PING", exc_info=True)
                break
            time.sleep(1.0)

    def _serial_reader(self, ser, reader_done=None):
        threading.Thread(target=self._serial_heartbeat, args=(ser,), daemon=True).start()
        partial = bytearray()
        overflow = False
        try:
            while True:
                try:
                    if not ser.is_open:
                        break
                    chunk = ser.readline()
                    if not chunk:
                        continue
                    if not overflow:
                        partial.extend(chunk)
                        overflow = len(partial) > 4096
                    if not chunk.endswith(b"\n"):
                        continue
                    line = "" if overflow else partial.decode("utf-8", errors="ignore").strip()
                    partial.clear()
                    overflow = False
                    if line:
                        if hasattr(self, "ser_lock") and hasattr(self, "ser"):
                            with self.ser_lock:
                                if self.ser is not ser:
                                    break
                        elif hasattr(self, "ser") and self.ser is not ser:
                            break
                        self._on_esp_line(line)
                except (serial.SerialException, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                    break
        finally:
            if reader_done is not None:
                reader_done.set()
        still_active = True
        if hasattr(self, "ser_lock") and hasattr(self, "ser"):
            with self.ser_lock:
                still_active = (self.ser is ser)
        elif hasattr(self, "ser"):
            still_active = (self.ser is ser)
        if still_active:
            try:
                station_events.note_disconnect()
            except (AttributeError, RuntimeError, ValueError, TypeError):
                _LOG.debug("Bỏ qua lỗi telemetry đóng cổng đọc", exc_info=True)
        self.ui_q.put(("serial_closed", ser))

    def _play_pc_alarm(self, kind: str = "siren") -> bool:
        if not getattr(self, "_alarm_enabled", True):
            return False
        from booksort.ui import desktop_app as _uim
        return _uim.play_pc_alarm_sound(kind=kind, blocking=False)

    def _write_lock(self):
        return self.__dict__.setdefault("_serial_write_lock", threading.Lock())

    def _log_route_event(self, msg: str):
        if hasattr(self, "log_esp"):
            try:
                self.log_esp(msg)
                return
            except (AttributeError, RuntimeError, TypeError, ValueError):
                pass
        if hasattr(self, "log_ai"):
            try:
                self.log_ai(msg)
            except (AttributeError, RuntimeError, TypeError, ValueError):
                pass

    def _prune_expired_route_pending(self, now=None) -> int:
        return prune_app_route_pending(self, now=now)

    def _reset_route_tracking(self, reason: str = ""):
        if hasattr(self, "_station_pending"):
            self.ui_q.put(("station_reset", time.monotonic()))
        n_q, n_inv = get_route_tracker(self).reset(reason)
        if n_q or n_inv:
            why = f" ({reason})" if reason else ""
            self._log_route_event(
                f"[Route Tracking] Đã hủy {n_q} chỉ tiêu Mode 6 và {n_inv} tồn kho Mode 4 đang chờ{why}"
            )

    def _cancel_oldest_pending_for_bin(self, bin_code: str, reason: str = "") -> int:
        cancelled = get_route_tracker(self).cancel_oldest_for_bin(bin_code, reason=reason)
        why = reason or "OP_FAIL/Hủy lệnh"
        for op, q_res, inv_res in cancelled:
            if hasattr(self, "_station_outcomes"):
                self.ui_q.put(("route_outcome", (op, False, time.monotonic(), reason or "OP_FAIL")))
            if q_res:
                self._log_route_event(
                    f"[Mode 6] Hủy giữ chỉ tiêu ({q_res[0]} - {q_res[1]}, op={str(op)[:8]}): {why}"
                )
            if inv_res:
                self._log_route_event(
                    f"[Mode 4] Hủy cộng tồn kho ({inv_res[0]} - Lớp {inv_res[1]}, op={str(op)[:8]}): {why}"
                )
        return len(cancelled)

    def _finish_route(self, op, completed, reason: str = ""):
        if op and hasattr(self, "_station_outcomes"):
            self.ui_q.put(("route_outcome", (op, bool(completed), time.monotonic(), reason)))
        if op and not completed:
            # Chỉ ghi nhận ROUTE_FAIL cho lệnh định tuyến tự động có đăng ký (bỏ qua lệnh thủ công M1R/M2R/MPASS).
            try:
                _cmd_base = str(reason or "").upper()
                _is_manual_fail = _cmd_base.startswith("MANUAL_")
                if not _is_manual_fail:
                    station_events.note_route(op, False)
            except (AttributeError, RuntimeError, ValueError, TypeError):
                _LOG.debug("Bỏ qua lỗi telemetry ROUTE_FAIL", exc_info=True)
        self._prune_expired_route_pending()
        tracker = get_route_tracker(self)
        with tracker.lock:
            q_res, inv_res = tracker.finish(op, completed, reason=reason)
            if completed and q_res:
                name, subject = q_res[0], q_res[1]
                rules = core.normalize_class_quota_rules(self.class_rules)
                if name not in rules["classes"]:
                    self.log_esp(f"Lớp {name} đã thay đổi, cần kiểm tra lại chỉ tiêu.")
                else:
                    counts = rules["done"].setdefault(name, {})
                    counts[subject] = counts.get(subject, 0) + 1
                    self.class_rules = rules
                    core.apply_class_rules_to_modes(rules)
                    ui_q = getattr(self, "ui_q", None)
                    if ui_q is not None:
                        if hasattr(self, "_save_config"):
                            ui_q.put(("call", self._save_config))
                        ui_q.put(("refresh_mode6", None))

        if not completed:
            why = reason or "OP_FAIL/Hủy lệnh"
            if q_res:
                self._log_route_event(
                    f"[Mode 6] Hủy giữ chỉ tiêu ({q_res[0]} - {q_res[1]}, op={str(op)[:8]}): {why}"
                )
            if inv_res:
                self._log_route_event(
                    f"[Mode 4] Hủy cộng tồn kho ({inv_res[0]} - Lớp {inv_res[1]}, op={str(op)[:8]}): {why}"
                )
            return

        if inv_res:
            commit_mode4_inventory(self, inv_res[0], inv_res[1])

    def _on_esp_line(self, clean):
        try:
            station_events.note_line(clean)
            station_events.note_motion(station_events.motion_from_line(clean))
        except (AttributeError, RuntimeError, ValueError, TypeError):
            _LOG.debug("Bỏ qua lỗi telemetry dòng serial", exc_info=True)
        if hasattr(self, "_station_outcomes"):
            motion = None
            if clean.startswith("SENSORS:"):
                fields = dict(part.split(":", 1) for part in clean.split("|") if ":" in part)
                if fields.get("CONV") in ("ON", "OFF"):
                    motion = fields.get("MOTION") or ("UNKNOWN" if fields["CONV"] == "ON" else "STOPPED")
            elif clean.startswith(("STATE:SAFETY_STOP:", "STATE:ESTOP")):
                motion = "FAULT"
            elif clean == "REJECT_START":
                motion = "REVERSE"
            elif clean.startswith("REJECT_STOP_HOLD:"):
                motion = "STOPPED"
            elif clean.startswith("PAUSED:"):
                wait = getattr(self, "_pause_wait", None)
                if wait and clean[7:] == wait[0]:
                    motion = "PAUSED"
            elif clean in ("CONV:OFF", "CONV:ON"):
                motion = "UNKNOWN" if clean.endswith("ON") else "STOPPED"
            if motion:
                self.ui_q.put(("station_motion", (motion, time.monotonic(), clean.startswith("SENSORS:"),
                                                   getattr(self, "_serial_connect_seq", 0))))

        if clean.startswith("ACK: CLEAR_QUEUE"):
            self._reset_route_tracking("CLEAR_QUEUE")
        elif _is_esp_reboot_line(clean):
            self._reset_route_tracking("ESP_REBOOT")
        if clean.startswith(("OP_DONE:", "OP_FAIL:")):
            ok = clean.startswith("OP_DONE:")
            self._finish_route(clean.split(":", 1)[1], ok, reason="" if ok else "OP_FAIL")
            return
        if clean == "ERR:QUEUE_FULL":
            self.log_esp("[FIFO] ESP32 từ chối lệnh vì hàng đợi đầy")
            self.ui_q.put(("badge", ("FIFO ĐẦY", C_ROSE)))
            return
        if clean.startswith("PAUSED:"):
            wait = getattr(self, "_pause_wait", None)
            if wait and clean[7:] == wait[0]:
                wait[1].set()
            return
        if clean.startswith("STATE:SAFETY_STOP:") or clean == "STATE:ESTOP":
            self._conveyor_user_stopped = True
            SerialHardwareMixin._invalidate_pending_captures(self)
            self._reset_route_tracking(clean)
        if clean in ("CONV:ON", "CONV:OFF"):
            if not getattr(self, "_micro_stop_active", False):
                self.conveyor_running = clean == "CONV:ON"
                self.ui_q.put(("conv", self.conveyor_running))
            return
        if clean in ("S", "TRIG", "TRIGGER"):
            if getattr(self, "_conveyor_user_stopped", False):
                self.send_cmd("CANCEL")
                return
            if time.monotonic() < float(getattr(self, "_reject_block_until", 0.0)):
                self.log_esp("[Bỏ qua] Bỏ qua kích Trạm 1 trong lúc đang đảo ngược loại vật lạ")
                self.send_cmd("CANCEL")
                return
            self.log_esp("[ESP] Trạm 1 kích hoạt -> Quét sách AI")
            self.ui_q.put(("sensor_flash", "s0"))
            self._enqueue_trigger(from_esp=True)
        elif clean in ("SWEEP_1R", "SWEEP:1R"):
            self.ui_q.put(("sensor_flash", "s1"))
            self.ui_q.put(("badge", ("ĐANG GẠT 1R", C_SKY)))
            self.log_esp("[Servo 1] Servo 1 đang gạt sách vào Ngăn 1")
        elif clean in ("SWEEP_2R", "SWEEP:2R"):
            self.ui_q.put(("sensor_flash", "s2"))
            self.ui_q.put(("badge", ("ĐANG GẠT 2R", C_AMBER)))
            self.log_esp("[Servo 2] Servo 2 đang gạt sách vào Ngăn 2")
        elif clean == "PASS_S1:2R":
            self.ui_q.put(("sensor_flash", "s1"))
            self.log_esp("[CB17] Sách qua CB17 (Cảm biến 1 -> chờ gạt Ngăn 2)")
        elif clean == "PASS_S1:PASS":
            self.ui_q.put(("sensor_flash", "s1"))
            self.log_esp("[CB17] Sách đi thẳng qua CB17 (Cảm biến 1 -> Ngăn 3)")
        elif clean in ("DONE_1R", "DONE_2R", "DONE_PASS"):
            c = clean.replace("DONE_", "")
            self.ui_q.put(("badge", (f"XONG {c}", C_EMERALD)))
            self.log_esp(f"[OK] Hoàn thành phân loại {c}")
            self.send_cmd("STATUS")
        elif clean in ("DONE_1R_TIMEOUT", "DONE_2R_TIMEOUT"):
            bin_code = "1R" if clean == "DONE_1R_TIMEOUT" else "2R"
            tracker = get_route_tracker(self)
            self._prune_expired_route_pending()
            if not tracker.recent_op_fail(bin_code, within_s=1.5):
                self._cancel_oldest_pending_for_bin(bin_code, reason=clean)
            self.log_esp(f"[ESP] {clean} — hết thời gian chờ gạt {bin_code}")
        elif clean == "REJECT_START":
            if getattr(self, "_last_reject_is_book_rule", False):
                self.ui_q.put(("badge", ("ĐANG ĐI LÙI TRẢ SÁCH", C_ROSE)))
                self.log_esp("[Đi lùi] Băng tải đang đi lùi để trả lại sách ngoài quy tắc...")
            else:
                self.ui_q.put(("badge", ("ĐANG LOẠI VẬT LẠ", C_ROSE)))
                self.log_esp("[Vật lạ] Băng tải đang đảo ngược để loại bỏ vật không phải sách...")
        elif clean == "DONE_REJECT":
            self._reject_block_until = time.monotonic() + 1.5
            if getattr(self, "_last_reject_is_book_rule", False):
                self._last_reject_is_book_rule = False
                self.ui_q.put(("badge", ("ĐÃ TRẢ SÁCH XONG", C_AMBER)))
                self.log_esp("[OK] Đã trả sách về đầu băng tải & tiếp tục chạy")
            else:
                self.ui_q.put(("badge", ("ĐÃ LOẠI VẬT LẠ", C_AMBER)))
                self.log_esp("[OK] Đã đảo ngược loại bỏ vật lạ & khôi phục băng tải")
            self.send_cmd("STATUS")
        elif clean in ("REJECT_STOP_HOLD:QUEUE", "REJECT_STOP_HOLD:BEHIND", "REJECT_STOP_HOLD:END"):
            self.conveyor_running = False
            self._reject_block_until = time.monotonic() + 1.5
            self.ui_q.put(("conv", False))
            self.ui_q.put(("badge", ("DỪNG: NHẤC VẬT LẠ RA!", C_ROSE)))
            if clean.endswith(":QUEUE"):
                msg = "[AN TOÀN FIFO] Vật lạ khi đang có sách phía trước -> ĐÃ DỪNG BĂNG TẢI (không đảo ngược). Nhấc vật lạ ra rồi bấm Chạy tiếp!"
                err_code = "ERR_HW_REJECT_HOLD_QUEUE"
            elif clean.endswith(":BEHIND"):
                msg = "[AN TOÀN SÁCH PHÍA SAU] Có sách phía sau vật lạ đang chờ AI -> ĐÃ DỪNG BĂNG TẢI (không đảo ngược). Nhấc vật lạ ra và đặt lại sách lên băng tải!"
                err_code = "ERR_HW_REJECT_HOLD_BEHIND"
            else:
                msg = "[VẬT LẠ GẦN CUỐI] Vật lạ đã tới sát cuối băng tải (CB15) -> ĐÃ DỪNG BĂNG TẢI. Nhấc vật lạ ra rồi bấm Chạy tiếp!"
                err_code = "ERR_HW_REJECT_HOLD_END"
            self.log_esp(msg)
            self._play_pc_alarm("siren")
            try:
                ldb.get_db().log_event("WARNING", "HARDWARE", err_code, msg)
            except (sqlite3.Error, OSError, ValueError, RuntimeError):
                _LOG.debug("Bỏ qua lỗi (%s:203)", __name__, exc_info=True)
            self.send_cmd("STATUS")
        elif clean == "WARN:REJECT_TOO_FAR":
            self.log_esp("[CẢNH BÁO] Vật lạ đã chạy sát cuối băng tải (CB15) -> không lùi mù, chuyển sang DỪNG AN TOÀN")
        elif clean == "WARN:REJECT_WITH_QUEUE":
            self.log_esp("[CẢNH BÁO] Đang có sách trong hàng đợi FIFO khi gặp vật lạ -> chuyển sang DỪNG AN TOÀN (không đảo ngược để bảo toàn cảm biến & FIFO)")
        elif clean == "WARN:REJECT_WITH_PENDING":
            self.log_esp("[CẢNH BÁO] Có sách đang chờ AI phía sau vật lạ -> chuyển sang DỪNG AN TOÀN (không đảo ngược làm sót vật lạ)")
        elif clean == "WARN:S1_EARLY_PASS":
            self.log_esp("[Bù trễ] Sách vượt qua Cảm biến 17 khi AI còn đang xử lý -> Tự bù chuyển thẳng sang hàng đợi Ngăn 2 (CB15)")
        elif clean == "INFO:S1_STRAY_PASS":
            self.log_esp("[ESP] Vật/nhiễu đi qua Cảm biến 17 khi không có lượt AI chờ (đã bỏ qua, không ảnh hưởng FIFO)")
        elif clean == "WARN:LATE_ROUTE_MISSED_S2":
            self.log_esp("[CẢNH BÁO] Sách đã qua CB15 trước khi có kết quả. Đã hủy lệnh trễ, cần kiểm tra ngăn thực tế.")
        elif clean == "WARN:LATE_1R_MISSED_S1":
            self.log_esp("[CẢNH BÁO] Lệnh 1R về sau khi sách đã qua Cảm biến 17 -> Đã hủy lệnh 1R muộn để không gạt nhầm cuốn sau")
        elif clean == "RESCUE_S2_FROM_S1":
            self.log_esp("[Cứu gạt] Cứu gạt Ngăn 2 tại Cảm biến 15 cho sách 2R bị trượt Cảm biến 17!")
        elif clean == "WARN:QUEUE_OVERFLOW":
            self.log_esp("[CẢNH BÁO] ESP32 tràn hàng đợi FIFO (MAX_QUEUE=12) — kiểm tra tốc độ đưa sách!")
            ui_q = getattr(self, "ui_q", None)
            if ui_q is not None:
                ui_q.put(("badge", ("TRÀN FIFO ESP32", C_ROSE)))
        elif clean.startswith("WARN:FIFO_TIMEOUT_"):
            slot = clean.replace("WARN:FIFO_TIMEOUT_", "").strip().upper()
            if slot == "PASS":
                tracker = get_route_tracker(self)
                self._prune_expired_route_pending()
                if not tracker.recent_op_fail("PASS", within_s=1.5):
                    self._cancel_oldest_pending_for_bin("PASS", reason=clean)
            dbg = core.dbglog.log_debug_error(
                "ERR_HW_FIFO_TIMEOUT",
                f"Hàng đợi FIFO {slot} quá hạn (nghi sách bị nhấc ra/kẹt) -> đã tự xả 1 phần tử bảo vệ",
                level="WARNING",
                bin=slot,
            )
            self.ui_q.put(("badge", (f"XẢ FIFO {slot}", C_ROSE)))
            self.log_esp(dbg)
            try:
                ldb.get_db().log_event("WARNING", "HARDWARE", "ERR_HW_FIFO_TIMEOUT", dbg, {"bin": slot})
            except (sqlite3.Error, OSError, ValueError, RuntimeError):
                _LOG.debug("Bỏ qua lỗi (%s:237)", __name__, exc_info=True)
            self.send_cmd("STATUS")
        elif clean.startswith("WARN:SENSOR_STUCK_"):
            sname = clean.replace("WARN:SENSOR_STUCK_", "")
            dbg = core.dbglog.log_debug_error(
                "ERR_HW_SENSOR_JAM",
                f"Cảm biến {sname} bị che liên tục > 6.5s (nghi kẹt sách trên băng tải!)",
                level="ERROR",
                sensor=sname,
            )
            self.ui_q.put(("badge", (f"KẸT {sname}", C_ROSE)))
            self.log_esp(dbg)
            if hasattr(self, "_play_pc_alarm"):
                self._play_pc_alarm("siren")
            try:
                ldb.get_db().log_event("ERROR", "HARDWARE", "ERR_HW_SENSOR_JAM", dbg, {"sensor": sname})
            except (sqlite3.Error, OSError, ValueError, RuntimeError):
                _LOG.debug("Bỏ qua lỗi (%s:254)", __name__, exc_info=True)
        elif clean in ("DOOR:OPEN", "DOOR:CLOSED"):
            is_open = (clean == "DOOR:OPEN")
            self._door_is_open = is_open
            self.log_esp(f"[Cửa trước] Trạng thái cửa: {'MỞ' if is_open else 'ĐÓNG'}")
            self.ui_q.put(("door_state", {"open": is_open}))
        elif clean.startswith("RFID:"):
            uid = clean.split(":", 1)[1].strip().upper()
            if uid:
                ts_now = time.time()
                self.last_rfid_uid = uid
                self._last_rfid_uid = uid
                self._last_rfid_time = ts_now
                self.log_esp(f"[RFID] Đã quét thẻ UID: {uid}")
                self.ui_q.put(("rfid_scan", {"uid": uid, "ts": ts_now}))
                try:
                    ldb.get_db().log_event(
                        "INFO", "RFID", "RFID_TAP",
                        f"Quét thẻ RFID UID={uid}", {"uid": uid},
                    )
                except (sqlite3.Error, OSError, ValueError, RuntimeError):
                    _LOG.debug("Bỏ qua lỗi ghi log RFID (%s)", __name__, exc_info=True)
        elif clean.startswith("STATE:SAFETY_STOP:"):
            reason = clean.split(":", 2)[2].strip() or "UNKNOWN"
            self._reject_block_until = 0.0
            self.conveyor_running = False
            self.ui_q.put(("conv", False))
            self.ui_q.put(("fifo", ("0", "0")))
            self.ui_q.put(("badge", (f"AN TOÀN: {reason}", C_ROSE)))
            msg = f"[AN TOÀN] Firmware đã tự dừng băng tải & khóa an toàn ({reason}). Xử lý nguyên nhân rồi gửi RESET/CONV_ON."
            self.log_esp(msg)
            if hasattr(self, "_play_pc_alarm"):
                self._play_pc_alarm("siren")
            try:
                ldb.get_db().log_event("ERROR", "HARDWARE", "ERR_HW_SAFETY_STOP", msg, {"reason": reason})
            except (sqlite3.Error, OSError, ValueError, RuntimeError):
                _LOG.debug("Bỏ qua lỗi ghi log safety stop (%s)", __name__, exc_info=True)
        elif clean.startswith("ERR:BAD_CHECKSUM"):
            self.log_esp("[CẢNH BÁO] Firmware từ chối lệnh Serial sai checksum (nhiễu đường truyền?)")
        elif clean.startswith(("ERR:SAFETY_STOP_LATCHED:", "ERR:ESTOP_ACTIVE", "ERR:FIFO_S2_FULL")):
            self.conveyor_running = False if clean.startswith(("ERR:SAFETY_STOP_LATCHED:", "ERR:ESTOP_ACTIVE")) else self.conveyor_running
            if clean.startswith(("ERR:SAFETY_STOP_LATCHED:", "ERR:ESTOP_ACTIVE")):
                self.ui_q.put(("conv", False))
                self.ui_q.put(("badge", ("KHÓA AN TOÀN", C_ROSE)))
            self.log_esp(f"[LỖI ESP32] {clean}")
            self.send_cmd("STATUS")
        elif clean == "STATE:ESTOP":
            self._reject_block_until = 0.0
            self.conveyor_running = False
            self.ui_q.put(("conv", False))
            self.ui_q.put(("fifo", ("0", "0")))
            self.ui_q.put(("badge", ("DỪNG KHẨN CẤP", C_ROSE)))
            self.log_esp("[KHẨN CẤP] ESP32 đã kích hoạt DỪNG KHẨN CẤP (ESTOP) & xả sạch hàng đợi FIFO")
            if hasattr(self, "_play_pc_alarm"):
                self._play_pc_alarm("siren")
            try:
                ldb.get_db().log_event("ERROR", "HARDWARE", "ERR_HW_ESTOP", "ESP32 kích hoạt dừng khẩn cấp ESTOP")
            except (sqlite3.Error, OSError, ValueError, RuntimeError):
                _LOG.debug("Bỏ qua lỗi (%s:267)", __name__, exc_info=True)
        elif clean.startswith("SENSORS:"):
            hw_info = {}
            for part in clean.split("|"):
                if part.startswith("SENSORS:"):
                    vals = part[8:].split(",")
                    if len(vals) >= 3:
                        if vals[0] == "1": self.ui_q.put(("sensor_flash", "s0"))
                        if vals[1] == "1": self.ui_q.put(("sensor_flash", "s1"))
                        if vals[2] == "1": self.ui_q.put(("sensor_flash", "s2"))
                elif part.startswith("POL:"):
                    hw_info["pol"] = part[4:].strip().upper()
                elif part.startswith("CONV:") and not getattr(self, "_micro_stop_active", False):
                    self.conveyor_running = (part[5:] == "ON")
                    self.ui_q.put(("conv", self.conveyor_running))
                elif part.startswith("SPD:"):
                    try:
                        hw_info["spd"] = int(part[4:])
                    except (ValueError, TypeError):
                        _LOG.debug("Bỏ qua lỗi (%s:286)", __name__, exc_info=True)
                elif part.startswith("SWEEP:"):
                    try:
                        hw_info["sweep"] = int(part[6:])
                    except (ValueError, TypeError):
                        _LOG.debug("Bỏ qua lỗi (%s:291)", __name__, exc_info=True)
                elif part.startswith("REJ:"):
                    try:
                        hw_info["rej"] = int(part[4:])
                    except (ValueError, TypeError):
                        _LOG.debug("Bỏ qua lỗi (%s:296)", __name__, exc_info=True)
                elif part.startswith("SDLY:"):
                    try:
                        dvals = [max(0, min(2000, int(v))) for v in part[5:].split(",")]
                        if len(dvals) >= 2:
                            hw_info["sdly"] = dvals[:2]
                    except (ValueError, TypeError):
                        _LOG.debug("Bỏ qua lỗi (%s:303)", __name__, exc_info=True)
                elif part.startswith("LIMITS:"):
                    try:
                        lvals = [max(0, min(180, int(v))) for v in part[7:].split(",")]
                        if len(lvals) == 4:
                            hw_info["limits"] = lvals
                    except (ValueError, TypeError):
                        _LOG.debug("Bỏ qua lỗi (%s:310)", __name__, exc_info=True)
                elif part.startswith("FLT:"):
                    try:
                        hw_info["flt"] = max(5, min(200, int(part[4:])))
                    except (ValueError, TypeError):
                        _LOG.debug("Bỏ qua lỗi (%s:flt)", __name__, exc_info=True)
                elif part.startswith("RFID:"):
                    try:
                        rvals = [x.strip() for x in part[5:].split(",")]
                        if len(rvals) >= 2:
                            hw_info["rfid"] = {
                                "ready": rvals[0] == "1",
                                "enabled": rvals[1] == "1",
                            }
                    except (ValueError, TypeError, IndexError):
                        _LOG.debug("Bỏ qua lỗi (%s:rfid)", __name__, exc_info=True)
                elif part.startswith("DOOR:"):
                    try:
                        dvals = [x.strip() for x in part[5:].split(",")]
                        if len(dvals) >= 3:
                            hw_info["door"] = {
                                "open": dvals[0].upper() == "OPEN",
                                "close": int(dvals[1]),
                                "open_angle": int(dvals[2]),
                            }
                    except (ValueError, TypeError, IndexError):
                        _LOG.debug("Bỏ qua lỗi (%s:door)", __name__, exc_info=True)
                elif part.startswith("Q:"):
                    qv = part[2:].split(",")
                    if len(qv) >= 2:
                        self.ui_q.put(("fifo", (qv[0], qv[1])))
            if hw_info and getattr(self, "_active_page", "") != "monitor":
                self.ui_q.put(("hw_status", hw_info))
        elif clean in ("UNKNOWN_CMD: M1R", "UNKNOWN_CMD: M2R", "UNKNOWN_CMD: MPASS"):
            fb = clean.split(":", 1)[1].strip()[1:]
            self.log_esp(f"[ESP] Firmware ESP32 chưa nạp V2.6.5 -> tự dự phòng gửi lệnh {fb}")
            self.send_cmd(fb)
        elif clean.startswith(("UNKNOWN_CMD: S1_DELAY", "UNKNOWN_CMD: S2_DELAY", "UNKNOWN_CMD: SET_DELAYS")):
            self.log_esp("[CẢNH BÁO] Mạch ESP32 chưa nạp bản firmware mới hỗ trợ chỉnh trễ CB 1/2 — vui lòng nạp lại esp32_firmware.ino")
        else:
            m1 = re.search(r"Hàng đợi 1R=(\d+)", clean)
            m2 = re.search(r"Hàng đợi 2R=(\d+)", clean)
            if m1: self.ui_q.put(("fifo", (m1.group(1), None)))
            if m2: self.ui_q.put(("fifo", (None, m2.group(1))))
            self.log_esp(clean)

    def _serial_tx_worker(self):
        """Luồng ghi lệnh Serial nền, tránh tuyệt đối việc ser.write/flush chặn luồng UI chính."""
        tx_q = getattr(self, "_serial_tx_q", None)
        if tx_q is None:
            return
        while not getattr(self, "_closing", False):
            try:
                cmd = tx_q.get()
            except (queue.Empty, OSError, RuntimeError, ValueError, AttributeError):
                break
            if cmd is None:
                break
            if not self._write_serial_cmd_sync(cmd):
                base_cmd, op = split_routing_op_id(str(cmd))
                if op and base_cmd not in ("M1R", "M2R", "MPASS"):
                    self._finish_route(op, False, reason="SERIAL_WRITE_FAIL")

    @staticmethod
    def _prune_serial_status_locked(tx_q):
        if tx_q is None:
            return
        kept = []
        while not tx_q.empty():
            try:
                nxt = tx_q.get_nowait()
            except queue.Empty:
                break
            if nxt is None or nxt != "STATUS":
                kept.append(nxt)
        for item in kept:
            tx_q.put(item)

    def _write_serial_cmd_sync(self, cmd: str) -> bool:
        cmd_s = str(cmd or "").strip()
        if not cmd_s:
            return False
        # Mỗi lần lấy lệnh khỏi FIFO có một ID. Mọi lần thử ghi lại dùng đúng cùng gói tin.
        wire_cmd = make_routing_op_cmd(cmd_s, uuid.uuid4().hex) if cmd_s in ROUTING_OP_CMDS else cmd_s
        packet = (encode_serial_cmd(wire_cmd) + "\n").encode("utf-8")
        is_crit = is_critical_serial_cmd(wire_cmd) or wire_cmd.startswith("CONV_PAUSE:")
        max_attempts = 3 if is_crit else 1
        for attempt in range(max_attempts):
            try:
                with self._write_lock():
                    with self.ser_lock:
                        ser = self.ser
                        if ser is None or (getattr(self, "_closing", False) and cmd_s != "CONV_OFF"):
                            return False
                        if isinstance(cmd, _TxCommand):
                            if cmd.port is not ser:
                                return False
                            if cmd.session != getattr(self, "_capture_session_id", 0) and cmd_s not in ("CONV_OFF", "ESTOP", "RESET"):
                                return False
                    if getattr(self, "_serial_resync_port", None) is not ser:
                        self._serial_resync_port = None
                    packet_accepted = 0
                    try:
                        if getattr(self, "_serial_resync_port", None) is ser:
                            resync = b"!\n"
                            remaining = resync
                            while remaining:
                                written = ser.write(remaining)
                                if written is None:
                                    remaining = b""
                                    break
                                if isinstance(written, int) and not isinstance(written, bool):
                                    if written <= 0 or written > len(remaining):
                                        raise ValueError(
                                            f"Serial write không hợp lệ: nhận {written}/{len(remaining)} byte"
                                        )
                                    remaining = remaining[written:]
                                    continue
                                if isinstance(written, (float, bool)):
                                    raise ValueError(
                                        f"Serial write không hợp lệ: số byte {written!r}"
                                    )
                                remaining = b""
                                break
                            self._serial_resync_port = None
                        remaining = packet
                        while remaining:
                            written = ser.write(remaining)
                            if written is None:
                                packet_accepted = len(packet)
                                remaining = b""
                                break
                            if isinstance(written, int) and not isinstance(written, bool):
                                if written <= 0 or written > len(remaining):
                                    raise ValueError(
                                        f"Serial write không hợp lệ: nhận {written}/{len(remaining)} byte"
                                    )
                                packet_accepted += written
                                remaining = remaining[written:]
                                continue
                            if isinstance(written, (float, bool)):
                                raise ValueError(
                                    f"Serial write không hợp lệ: số byte {written!r}"
                                )
                            # Tương thích wrapper/mock cũ trả giá trị không phải số.
                            packet_accepted = len(packet)
                            remaining = b""
                            break
                        ser.flush()
                    except Exception:
                        if 0 < packet_accepted < len(packet):
                            self._serial_resync_port = ser
                        raise
                self._serial_tx_fail_streak = 0
                base_cmd, _ = split_routing_op_id(cmd_s)
                if base_cmd in ("1R", "2R", "PASS", "M1R", "M2R", "MPASS", "REJECT_REV") or cmd_s.startswith("REJECT_REV:"):
                    self.log_esp(f"-> Gửi lệnh {base_cmd}")
                return True
            except (serial.SerialException, OSError, ValueError, TypeError, RuntimeError, AttributeError) as e:
                if isinstance(e, serial.SerialTimeoutException):
                    if attempt + 1 < max_attempts and not getattr(self, "_closing", False):
                        self.log_esp(f"[CẢNH BÁO] Timeout gửi {cmd_s} (lần {attempt + 1}/{max_attempts}) -> tự thử lại")
                        time.sleep(0.08)
                        continue
                    self.log_esp(f"Lỗi gửi {cmd_s}: {e}")
                    streak = int(getattr(self, "_serial_tx_fail_streak", 0)) + 1
                    self._serial_tx_fail_streak = streak
                    if streak == 2:
                        self.log_esp(
                            "[CẢNH BÁO] Cổng Serial bị nghẽn ghi "
                            "(ESP32-S3: hãy bật Tools -> USB CDC On Boot: Enabled trong Arduino IDE rồi nạp lại esp32_firmware.ino)"
                        )
                    if is_crit:
                        rep = core.dbglog.report_hardware_error("ERR_HW_SERIAL_WRITE_FAIL", detail=f"Mất lệnh {cmd_s} sau {max_attempts} lần thử")
                        self.log_esp(rep["formatted"])
                        ui_q = getattr(self, "ui_q", None)
                        if ui_q is not None:
                            ui_q.put(("badge", (f"LỖI GỬI {cmd_s}!", C_ROSE)))
                    tx_q = getattr(self, "_serial_tx_q", None)
                    if tx_q is not None:
                        tx_lock = getattr(self, "_serial_tx_lock", None)
                        if tx_lock is not None:
                            with tx_lock:
                                SerialHardwareMixin._prune_serial_status_locked(tx_q)
                        else:
                            SerialHardwareMixin._prune_serial_status_locked(tx_q)
                    return False
                self.log_esp(f"Lỗi gửi {cmd_s}: {e}")
                if is_crit:
                    core.dbglog.report_hardware_error("ERR_HW_SERIAL_WRITE_FAIL", detail=f"Lỗi gửi {cmd_s}: {e}")
                return False
        return False

    def send_cmd(self, cmd: str) -> bool:
        if getattr(self, "_closing", False):
            return False
        tx_q = getattr(self, "_serial_tx_q", None)
        tx_lock = self.__dict__.setdefault("_serial_tx_lock", threading.Lock())
        with tx_lock:
            with self.ser_lock:
                port = self.ser
                if port is None:
                    return False
                session = getattr(self, "_capture_session_id", 0)
            if (threading.current_thread() is getattr(self, "_ai_thread", None)
                    and getattr(self, "_active_ai_session", 0) != session):
                return False
            item = _TxCommand(cmd, port, session)
            if tx_q is not None:
                if cmd in ("CONV_OFF", "RESET", "ESTOP", "CLEAR_QUEUE"):
                    # Never leave a queued start or old route ahead of a stop.
                    keep = []
                    settings = []
                    while True:
                        try:
                            old = tx_q.get_nowait()
                        except queue.Empty:
                            break
                        if old is None or old in ("ESTOP", "RESET", "CONV_OFF", "CLEAR_QUEUE"):
                            keep.append(old)
                        elif cmd == "CLEAR_QUEUE" and old == "CONV_ON":
                            keep.append(old)
                        elif str(old).startswith(("SPEED:", "S1_DELAY:", "S2_DELAY:", "REJECT_MS:", "SWEEP_HOLD:")):
                            settings.append(_TxCommand(str(old), port, session))
                        elif "@" in old:
                            self._finish_route(old.partition("@")[2], False, reason=f"QUEUE_CLEARED:{cmd}")
                    if cmd in ("RESET", "ESTOP", "CLEAR_QUEUE"):
                        self._reset_route_tracking(cmd)
                    if cmd == "ESTOP":
                        keep = []
                        settings = []
                    for old in keep:
                        if old is not None:
                            tx_q.put(old)
                    tx_q.put(item)
                    for setting in settings:
                        tx_q.put(setting)
                    if None in keep:
                        tx_q.put(None)
                    return True
                elif cmd == "STATUS" and tx_q.qsize() >= 32:
                    return True
                elif tx_q.qsize() >= 64:
                    self._prune_serial_status_locked(tx_q)
                tx_q.put(item)
                return True
        sent = self._write_serial_cmd_sync(item)
        if not sent:
            base_cmd, op = split_routing_op_id(str(cmd))
            if op and base_cmd not in ("M1R", "M2R", "MPASS"):
                self._finish_route(op, False, reason="SEND_FAILED")
        return sent

    def _invalidate_pending_captures(self):
        self._discard_before = time.monotonic()
        self._capture_session_id = int(getattr(self, "_capture_session_id", 0) or 0) + 1
        wait = getattr(self, "_pause_wait", None)
        if wait:
            wait[1].set()
        lock = getattr(self, "_pending_timers_lock", None)
        timers = getattr(self, "_pending_timers", None)
        if lock is not None and timers is not None:
            with lock:
                pending = getattr(self, "_pending_captures", {})
                for event in pending:
                    event.set()
                pending.clear()
                for tm in list(timers):
                    try:
                        tm.cancel()
                    except (AttributeError, RuntimeError):
                        pass
                timers.clear()

    def _operator_lock(self):
        lock = self.__dict__.get("_operator_state_lock")
        if lock is None:
            lock = self.__dict__.setdefault("_operator_state_lock", threading.RLock())
        return lock

    def _operator_locked(self):
        with self._operator_lock():
            return bool(getattr(self, "_operator_pending", None) or getattr(self, "_operator_uncertain", False)
                        or getattr(self, "_operator_fault", False) or getattr(self, "_review_pinned", False))

    def _refresh_operator_controls(self):
        if hasattr(self, "ref_btn_conv"):
            if threading.current_thread() is not threading.main_thread():
                self.ui_q.put(("call", self._refresh_operator_controls))
                return
            self._update_station_conveyor(getattr(self, "_station_connected", False),
                                          getattr(self, "conveyor_running", False))

    def _request_operator_motion(self, starting):
        # Only UI actions enter this state machine. Automatic stop-and-go uses its own path.
        with self._operator_lock():
            if starting:
                if (self._operator_locked() or getattr(self, "conveyor_running", False)
                        or not getattr(self, "_station_connected", False)):
                    return False
            else:
                self._conveyor_user_stopped = True
                self._invalidate_pending_captures()
            stamp = time.monotonic()
            session = getattr(self, "_serial_connect_seq", 0)
            try:
                sent = self.send_cmd("CONV_ON" if starting else "CONV_OFF")
            except (serial.SerialException, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                sent = False
            if sent is False:
                self._operator_pending = None
                self._operator_uncertain = True
                self._operator_check_after = time.monotonic()
                self.log_esp("Không gửi được lệnh. Kiểm tra tại máy trước khi tiếp tục.")
                self._refresh_operator_controls()
                return False
            self._conveyor_user_stopped = not starting
            self._operator_pending = (starting, stamp, session)
            self._refresh_operator_controls()
            return True

    def _accept_conveyor_status(self, running, stamp, session):
        with self._operator_lock():
            if session != getattr(self, "_serial_connect_seq", 0):
                return
            pending = getattr(self, "_operator_pending", None)
            if pending and (session != pending[2] or stamp < pending[1] or bool(running) != pending[0]):
                return
            if stamp <= getattr(self, "_operator_check_after", 0.0):
                return
            if pending or getattr(self, "_operator_uncertain", False):
                self._operator_pending = None
                self._operator_uncertain = False
                self._refresh_operator_controls()

    def _expire_operator_request(self, now):
        with self._operator_lock():
            pending = getattr(self, "_operator_pending", None)
            if not pending or now - pending[1] < 2.5:
                return
            self._operator_pending = None
            self._operator_uncertain = True
            self._operator_check_after = now
            self.log_esp("Chưa nhận được trạng thái băng tải. Đang kiểm tra lại.")
            if getattr(self, "_station_connected", False):
                try:
                    self.send_cmd("STATUS")
                except (serial.SerialException, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                    _LOG.debug("Không gửi được STATUS khi kiểm tra băng tải", exc_info=True)
            self._refresh_operator_controls()

    def _ui_conv_on(self):
        return self._request_operator_motion(True)

    def _ui_conv_off(self):
        return self._request_operator_motion(False)

    def _ui_reset_esp(self):
        with self._operator_lock():
            self._conveyor_user_stopped = True
            self._invalidate_pending_captures()
            self._operator_pending = None
            self._operator_uncertain = True
            self._operator_check_after = time.monotonic()
            try:
                self.send_cmd("RESET")
            except (serial.SerialException, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                _LOG.debug("Không gửi được RESET", exc_info=True)
            self._refresh_operator_controls()

    def toggle_conveyor(self):
        starting = not bool(getattr(self, "conveyor_running", False))
        if not self._request_operator_motion(starting):
            return
        if starting and getattr(self, "cloud_provider", "gemini") == "openrouter" and getattr(self, "openrouter_api_key", ""):
            now = time.monotonic()
            if (now - float(getattr(self, "_last_or_prewarm_ts", 0.0) or 0.0)) >= 45.0:
                self._last_or_prewarm_ts = now
                eff_or = self._effective_openrouter_model()
                threading.Thread(
                    target=gv.prewarm_openrouter_connection,
                    args=(self.openrouter_api_key, eff_or),
                    daemon=True,
                ).start()
