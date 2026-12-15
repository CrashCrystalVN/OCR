# -*- coding: utf-8 -*-
"""Mixin điều khiển giao tiếp Serial ESP32-S3 cho ModernBookSortApp."""

import re
import threading
import time

import serial
import serial.tools.list_ports

import app_gui_ocr as core
import gemini_vision as gv
import library_db as ldb
from booksort.hardware.esp32_protocol import encode_serial_cmd, is_critical_serial_cmd
from booksort.ui.theme import C_AMBER, C_EMERALD, C_ROSE, C_SKY
import logging

_LOG = logging.getLogger(__name__)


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
                    except Exception:
                        _LOG.debug("Bỏ qua lỗi (%s:63)", __name__, exc_info=True)
                    return
                reader_done = threading.Event()
                events_map = getattr(self, "_serial_reader_events", None)
                if not isinstance(events_map, dict):
                    events_map = {}
                    self._serial_reader_events = events_map
                events_map[id(ser)] = reader_done
                with self.ser_lock:
                    self.ser = ser
                self._serial_connecting = False
                self._serial_tx_fail_streak = 0
                self.ui_q.put(("esp_pill", (f"ESP32: {port}", C_EMERALD, True)))
                self.log_esp(f"Đã kết nối {port} @ {baud}")
                threading.Thread(target=self._serial_reader, args=(ser, reader_done), daemon=True).start()
                time.sleep(0.3)
                if not getattr(self, "_closing", False) and seq == getattr(self, "_serial_connect_seq", seq):
                    with self.ser_lock:
                        still_same = (self.ser is ser)
                    if still_same:
                        self.send_cmd("STATUS")
            except Exception as e:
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
        tx_q = getattr(self, "_serial_tx_q", None)
        if tx_q is not None:
            drained_none = False
            while not tx_q.empty():
                try:
                    item = tx_q.get_nowait()
                    if item is None:
                        drained_none = True
                except Exception:
                    break
            if drained_none:
                tx_q.put(None)
        if ser:
            events_map = getattr(self, "_serial_reader_events", None)
            reader_done = events_map.pop(id(ser), None) if isinstance(events_map, dict) else None

            def _close_bg(s, ev):
                try:
                    if hasattr(s, "cancel_read"):
                        s.cancel_read()
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:cancel_read)", __name__, exc_info=True)
                try:
                    if hasattr(s, "cancel_write"):
                        s.cancel_write()
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:112)", __name__, exc_info=True)
                if ev is not None:
                    try:
                        ev.wait(0.35)
                    except Exception:
                        pass
                try:
                    s.close()
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:116)", __name__, exc_info=True)

            threading.Thread(target=_close_bg, args=(ser, reader_done), daemon=True).start()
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
            except Exception:
                break
            try:
                self.send_cmd("PING")
            except Exception:
                _LOG.debug("Không gửi được heartbeat PING", exc_info=True)
                break
            time.sleep(1.0)

    def _serial_reader(self, ser, reader_done=None):
        threading.Thread(target=self._serial_heartbeat, args=(ser,), daemon=True).start()
        try:
            while True:
                try:
                    if not ser.is_open:
                        break
                    line = ser.readline().decode("utf-8", errors="ignore").strip()
                    if line:
                        self._on_esp_line(line)
                except Exception:
                    break
        finally:
            if reader_done is not None:
                reader_done.set()
        self.ui_q.put(("serial_closed", ser))

    def _play_pc_alarm(self, kind: str = "siren") -> bool:
        if not getattr(self, "_alarm_enabled", True):
            return False
        import ui_modern as _uim
        return _uim.play_pc_alarm_sound(kind=kind, blocking=False)

    def _on_esp_line(self, clean):
        if clean in ("S", "TRIG", "TRIGGER"):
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
                msg = "[VẬT LẠ GẦN CUỐI] Vật lạ đã tới sát cuối băng tải (CB16) -> ĐÃ DỪNG BĂNG TẢI. Nhấc vật lạ ra rồi bấm Chạy tiếp!"
                err_code = "ERR_HW_REJECT_HOLD_END"
            self.log_esp(msg)
            self._play_pc_alarm("siren")
            try:
                ldb.get_db().log_event("WARNING", "HARDWARE", err_code, msg)
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:203)", __name__, exc_info=True)
            self.send_cmd("STATUS")
        elif clean == "WARN:REJECT_TOO_FAR":
            self.log_esp("[CẢNH BÁO] Vật lạ đã chạy sát cuối băng tải (CB16) -> không lùi mù, chuyển sang DỪNG AN TOÀN")
        elif clean == "WARN:REJECT_WITH_QUEUE":
            self.log_esp("[CẢNH BÁO] Đang có sách trong hàng đợi FIFO khi gặp vật lạ -> chuyển sang DỪNG AN TOÀN (không đảo ngược để bảo toàn cảm biến & FIFO)")
        elif clean == "WARN:REJECT_WITH_PENDING":
            self.log_esp("[CẢNH BÁO] Có sách đang chờ AI phía sau vật lạ -> chuyển sang DỪNG AN TOÀN (không đảo ngược làm sót vật lạ)")
        elif clean == "WARN:S1_EARLY_PASS":
            self.log_esp("[Bù trễ] Sách vượt qua Cảm biến 17 khi AI còn đang xử lý -> Tự bù chuyển thẳng sang hàng đợi Ngăn 2 (CB16)")
        elif clean == "INFO:S1_STRAY_PASS":
            self.log_esp("[ESP] Vật/nhiễu đi qua Cảm biến 17 khi không có lượt AI chờ (đã bỏ qua, không ảnh hưởng FIFO)")
        elif clean == "WARN:LATE_1R_MISSED_S1":
            self.log_esp("[CẢNH BÁO] Lệnh 1R về sau khi sách đã qua Cảm biến 17 -> Đã hủy lệnh 1R muộn để không gạt nhầm cuốn sau")
        elif clean == "RESCUE_S2_FROM_S1":
            self.log_esp("[Cứu gạt] Cứu gạt Ngăn 2 tại Cảm biến 16 cho sách 2R bị trượt Cảm biến 17!")
        elif clean == "WARN:QUEUE_OVERFLOW":
            self.log_esp("[CẢNH BÁO] ESP32 tràn hàng đợi FIFO (MAX_QUEUE=12) — kiểm tra tốc độ đưa sách!")
            ui_q = getattr(self, "ui_q", None)
            if ui_q is not None:
                ui_q.put(("badge", ("TRÀN FIFO ESP32", C_ROSE)))
        elif clean.startswith("WARN:FIFO_TIMEOUT_"):
            slot = clean.replace("WARN:FIFO_TIMEOUT_", "")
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
            except Exception:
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
            except Exception:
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
                self._last_rfid_uid = uid
                self._last_rfid_time = ts_now
                self.log_esp(f"[RFID] Đã quét thẻ UID: {uid}")
                self.ui_q.put(("rfid_scan", {"uid": uid, "ts": ts_now}))
                try:
                    ldb.get_db().log_event(
                        "INFO", "RFID", "RFID_TAP",
                        f"Quét thẻ RFID UID={uid}", {"uid": uid},
                    )
                except Exception:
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
            except Exception:
                _LOG.debug("Bỏ qua lỗi ghi log safety stop (%s)", __name__, exc_info=True)
        elif clean.startswith("ERR:BAD_CHECKSUM"):
            self.log_esp("[CẢNH BÁO] Firmware từ chối lệnh Serial sai checksum (nhiễu đường truyền?)")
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
            except Exception:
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
                elif part.startswith("CONV:"):
                    self.conveyor_running = (part[5:] == "ON")
                    self.ui_q.put(("conv", self.conveyor_running))
                elif part.startswith("SPD:"):
                    try:
                        hw_info["spd"] = int(part[4:])
                    except Exception:
                        _LOG.debug("Bỏ qua lỗi (%s:286)", __name__, exc_info=True)
                elif part.startswith("SWEEP:"):
                    try:
                        hw_info["sweep"] = int(part[6:])
                    except Exception:
                        _LOG.debug("Bỏ qua lỗi (%s:291)", __name__, exc_info=True)
                elif part.startswith("REJ:"):
                    try:
                        hw_info["rej"] = int(part[4:])
                    except Exception:
                        _LOG.debug("Bỏ qua lỗi (%s:296)", __name__, exc_info=True)
                elif part.startswith("SDLY:"):
                    try:
                        dvals = [max(0, min(2000, int(v))) for v in part[5:].split(",")]
                        if len(dvals) >= 2:
                            hw_info["sdly"] = dvals[:2]
                    except Exception:
                        _LOG.debug("Bỏ qua lỗi (%s:303)", __name__, exc_info=True)
                elif part.startswith("LIMITS:"):
                    try:
                        lvals = [max(0, min(180, int(v))) for v in part[7:].split(",")]
                        if len(lvals) == 4:
                            hw_info["limits"] = lvals
                    except Exception:
                        _LOG.debug("Bỏ qua lỗi (%s:310)", __name__, exc_info=True)
                elif part.startswith("FLT:"):
                    try:
                        hw_info["flt"] = max(5, min(200, int(part[4:])))
                    except Exception:
                        _LOG.debug("Bỏ qua lỗi (%s:flt)", __name__, exc_info=True)
                elif part.startswith("RFID:"):
                    try:
                        rvals = [x.strip() for x in part[5:].split(",")]
                        if len(rvals) >= 2:
                            hw_info["rfid"] = {
                                "ready": rvals[0] == "1",
                                "enabled": rvals[1] == "1",
                            }
                    except Exception:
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
                    except Exception:
                        _LOG.debug("Bỏ qua lỗi (%s:door)", __name__, exc_info=True)
                elif part.startswith("Q:"):
                    qv = part[2:].split(",")
                    if len(qv) >= 2:
                        self.ui_q.put(("fifo", (qv[0], qv[1])))
            if hw_info:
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
            except Exception:
                break
            if cmd is None:
                break
            self._write_serial_cmd_sync(str(cmd))

    @staticmethod
    def _prune_serial_status_locked(tx_q):
        if tx_q is None:
            return
        kept = []
        while not tx_q.empty():
            try:
                nxt = tx_q.get_nowait()
            except Exception:
                break
            if nxt is None or nxt != "STATUS":
                kept.append(nxt)
        for item in kept:
            tx_q.put(item)

    def _write_serial_cmd_sync(self, cmd: str) -> bool:
        cmd_s = str(cmd or "").strip()
        if not cmd_s:
            return False
        is_crit = is_critical_serial_cmd(cmd_s)
        max_attempts = 3 if is_crit else 1
        for attempt in range(max_attempts):
            with self.ser_lock:
                ser = self.ser
            if ser is None:
                return False
            try:
                # Mọi lệnh gửi xuống ESP32 đều kèm checksum chống nhiễu.
                ser.write((encode_serial_cmd(cmd_s) + "\n").encode("utf-8"))
                ser.flush()
                self._serial_tx_fail_streak = 0
                if cmd_s in ("1R", "2R", "PASS", "M1R", "M2R", "MPASS", "REJECT_REV") or cmd_s.startswith("REJECT_REV:"):
                    self.log_esp(f"-> Gửi lệnh {cmd_s}")
                return True
            except Exception as e:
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
        with self.ser_lock:
            connected = self.ser is not None
        if not connected:
            return False
        tx_q = getattr(self, "_serial_tx_q", None)
        if tx_q is None:
            return self._write_serial_cmd_sync(cmd)
        tx_lock = getattr(self, "_serial_tx_lock", None)
        if tx_lock is not None:
            with tx_lock:
                if cmd == "STATUS" and tx_q.qsize() >= 32:
                    return True
                if tx_q.qsize() >= 64:
                    SerialHardwareMixin._prune_serial_status_locked(tx_q)
                tx_q.put(cmd)
        else:
            if cmd == "STATUS" and tx_q.qsize() >= 32:
                return True
            if tx_q.qsize() >= 64:
                SerialHardwareMixin._prune_serial_status_locked(tx_q)
            tx_q.put(cmd)
        return True

    def _invalidate_pending_captures(self):
        self._capture_session_id = int(getattr(self, "_capture_session_id", 0) or 0) + 1
        lock = getattr(self, "_pending_timers_lock", None)
        timers = getattr(self, "_pending_timers", None)
        if lock is not None and timers is not None:
            with lock:
                for tm in list(timers):
                    try:
                        tm.cancel()
                    except Exception:
                        pass
                timers.clear()

    def _ui_conv_on(self):
        self._conveyor_user_stopped = False
        self.send_cmd("CONV_ON")

    def _ui_conv_off(self):
        self._conveyor_user_stopped = True
        self._invalidate_pending_captures()
        self.send_cmd("CONV_OFF")

    def _ui_reset_esp(self):
        self._conveyor_user_stopped = True
        self._invalidate_pending_captures()
        self.conveyor_running = False
        self.send_cmd("RESET")

    def toggle_conveyor(self):
        starting = not bool(getattr(self, "conveyor_running", False))
        if starting:
            self._conveyor_user_stopped = False
        else:
            self._conveyor_user_stopped = True
            self._invalidate_pending_captures()
        self.send_cmd("CONV_ON" if starting else "CONV_OFF")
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
