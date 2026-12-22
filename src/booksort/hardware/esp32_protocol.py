# -*- coding: utf-8 -*-
"""Hàm thuần phân tích giao thức Serial giữa PC và ESP32-S3."""

ROUTING_OP_CMDS = frozenset({"1R", "2R", "PASS", "M1R", "M2R", "MPASS"})
ROUTING_OP_SEPARATOR = "@"

SERIAL_CRITICAL_CMDS = frozenset({
    "1R", "2R", "PASS", "M1R", "M2R", "MPASS", "CANCEL", "PENDING",
    "REJECT_REV", "CONV_OFF", "CONV_PAUSE", "CONV_ON", "ESTOP", "RESET", "CLEAR_QUEUE",
    "RFID:ON", "RFID:OFF", "RFID_REINIT", "SENSOR_PRESET:OMRON", "SENSOR_PRESET:IR",
    "DOOR_OPEN", "DOOR_CLOSE", "DOOR_TOGGLE",
})

_CRITICAL_PREFIXES = (
    "REJECT_REV:", "SET_LIMITS:", "SET_DELAYS:", "S1_DELAY:",
    "S2_DELAY:", "SPEED:", "SWEEP_HOLD:", "REJECT_MS:",
    "DEBOUNCE:", "SENSOR_DEBOUNCE:", "RFID_COOLDOWN:",
    "DOOR_OPEN:", "DOOR_SET:", "DOOR_LIMITS:",
)


def split_routing_op_id(cmd: str) -> tuple[str, str]:
    c = str(cmd or "").strip()
    if ROUTING_OP_SEPARATOR in c:
        base, _, op_id = c.partition(ROUTING_OP_SEPARATOR)
        base = base.strip()
        op_id = op_id.strip()
        if base in ROUTING_OP_CMDS and op_id:
            return base, op_id
    return c, ""


def make_routing_op_cmd(cmd: str, op_id: str) -> str:
    base, _ = split_routing_op_id(cmd)
    if base in ROUTING_OP_CMDS and str(op_id or "").strip():
        return f"{base}{ROUTING_OP_SEPARATOR}{str(op_id).strip()}"
    return str(cmd or "").strip()


def is_critical_serial_cmd(cmd: str) -> bool:
    c, _ = split_routing_op_id(cmd)
    return c in SERIAL_CRITICAL_CMDS or c.startswith(_CRITICAL_PREFIXES)


def parse_esp_status_line(line: str) -> dict:
    """Phân tích chuỗi trạng thái `SENSORS:0,0,0|POL:HIGH|CONV:OFF|SPD:68|...` hoặc `RFID_STATUS:READY=0|EN=0|...`."""
    raw = str(line or "").strip()
    if raw.upper().startswith("RFID_STATUS:"):
        result = {}
        body = raw.split(":", 1)[1]
        for part in body.split("|"):
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            k = k.strip().lower()
            v = v.strip()
            if k in ("ready", "en"):
                result[k] = (v == "1")
            else:
                result[k] = v
        return result

    result = {}
    for part in raw.split("|"):
        if ":" not in part:
            continue
        k, v = part.split(":", 1)
        k = k.strip().upper()
        v = v.strip()
        if k == "SENSORS":
            bits = [x.strip() for x in v.split(",")]
            result["sensors"] = bits
        elif k == "RFID":
            bits = [x.strip() for x in v.split(",")]
            if len(bits) >= 2:
                result["rfid"] = {
                    "ready": bits[0] == "1",
                    "enabled": bits[1] == "1",
                }
            else:
                result["rfid"] = v
        elif k == "DOOR":
            bits = [x.strip() for x in v.split(",")]
            if len(bits) >= 3:
                try:
                    result["door"] = {
                        "state": bits[0].upper(),
                        "close": int(bits[1]),
                        "open": int(bits[2]),
                    }
                except ValueError:
                    result["door"] = v
            else:
                result["door"] = v
        elif k == "SDLY":
            bits = [x.strip() for x in v.split(",")]
            try:
                result["sdly"] = [int(x) for x in bits if x]
            except ValueError:
                result["sdly"] = bits
        elif k in ("SPD", "SWEEP", "REJ", "S1_DELAY", "S2_DELAY", "REJECT_MS", "FLT"):
            try:
                result[k.lower()] = int(v)
            except ValueError:
                result[k.lower()] = v
        else:
            result[k.lower()] = v
    return result


def classify_esp_line_event(clean: str) -> tuple:
    """Phân loại 1 dòng log/sự kiện từ ESP32 thành (event_type, payload)."""
    msg = str(clean or "").strip()
    if msg in ("S", "TRIG", "TRIGGER"):
        return ("trigger", {"raw": msg})
    if msg in ("SWEEP_1R", "SWEEP:1R"):
        return ("sweep", {"bin": "1R"})
    if msg in ("SWEEP_2R", "SWEEP:2R"):
        return ("sweep", {"bin": "2R"})
    if msg == "PASS_S1:2R":
        return ("pass_s1", {"next": "2R"})
    if msg == "PASS_S1:PASS":
        return ("pass_s1", {"next": "PASS"})
    if msg in ("DONE_1R", "DONE_2R", "DONE_PASS"):
        return ("done", {"bin": msg.replace("DONE_", "")})
    if msg == "REJECT_START":
        return ("reject_start", {})
    if msg == "DONE_REJECT":
        return ("done_reject", {})
    if msg.startswith("REJECT_STOP_HOLD:"):
        return ("reject_hold", {"reason": msg.split(":", 1)[1]})
    if msg.startswith("WARN:"):
        return ("warn", {"code": msg.split(":", 1)[1]})
    if msg.startswith("STATE:"):
        return ("state", {"state": msg.split(":", 1)[1]})
    if msg.startswith("SENSORS:"):
        return ("status", parse_esp_status_line(msg))
    if msg in ("DOOR:OPEN", "DOOR:CLOSED"):
        return ("door", {"state": msg.split(":", 1)[1]})
    if msg.startswith("RFID:"):
        return ("rfid", {"uid": msg.split(":", 1)[1].strip().upper()})
    if msg.startswith("RFID_STATUS:"):
        return ("rfid_status", parse_esp_status_line(msg))
    if msg.startswith("UNKNOWN_CMD:"):
        return ("unknown_cmd", {"cmd": msg.split(":", 1)[1].strip()})
    return ("other", {"raw": msg})

def compute_checksum(payload: str) -> str:
    """XOR 8-bit của toàn bộ byte lệnh, trả về 2 ký tự hex in hoa."""
    cs = 0
    for b in str(payload or "").encode("utf-8"):
        cs ^= b
    return f"{cs:02X}"


def encode_serial_cmd(cmd: str) -> str:
    """Đóng gói lệnh Serial kèm checksum: ``CMD*XX`` (chống nhiễu đường truyền)."""
    c = str(cmd or "").strip()
    return f"{c}*{compute_checksum(c)}"


def decode_serial_cmd(line: str):
    """Trả về (hợp_lệ, payload). Yêu cầu checksum đúng định dạng ``*XX``."""
    raw = str(line or "").strip()
    if "*" not in raw:
        return False, raw
    payload, _, cs = raw.rpartition("*")
    if not payload or len(cs) != 2:
        return False, payload
    try:
        int(cs, 16)
    except ValueError:
        return False, payload
    if compute_checksum(payload) != cs.upper():
        return False, payload
    return True, payload

