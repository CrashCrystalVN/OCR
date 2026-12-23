# -*- coding: utf-8 -*-
"""Human-readable Vietnamese formatter for AI and ESP32 activity logs."""

from __future__ import annotations

import re
import time

def _friendly_via_label(via: str) -> str:
    v = str(via or "").strip()
    if not v:
        return "Hệ thống"
    if v.startswith("Cache pHash"):
        return "Nhớ nhanh bìa lặp"
    if v == "Fast-Rule":
        return "AI Cục bộ"
    if v.startswith("Bìa cục bộ"):
        return "Nhận diện bìa cục bộ"
    if v.startswith("Local LLM"):
        return "AI Ngữ nghĩa cục bộ"
    if v.startswith("Hybrid→") or v.startswith("Hybrid->"):
        if "+ Danh mục" in v or "+ Fast-Rule" in v or "Mode" in v:
            return "Hybrid Cloud (đã kiểm chứng)"
        return "Hybrid Cloud"
    if "OpenRouter" in v or "Gemini" in v:
        if "+ Danh mục" in v or "+ Fast-Rule" in v or "Mode" in v or "+ Tra cứu" in v or "+ Luật giá" in v:
            return "Cloud AI (đã kiểm chứng)"
        return "Cloud AI"
    if v in ("Mode 1 Strict", "Mode 5 Strict", "Mode 3 Reject"):
        return "Quy tắc chế độ"
    if v.startswith("Offline CV"):
        return "Thị giác cục bộ"
    return v


def _friendly_bin_name(bin_code: str, bins_dict: dict = None) -> tuple[str, str, str]:
    c = str(bin_code or "").strip().upper()
    if c == "1R":
        lbl = (bins_dict or {}).get("1R", ("Ngăn 1", ""))[0] if isinstance(bins_dict, dict) else "Ngăn 1"
        return "[NGĂN 1]", "b_1r", str(lbl or "Ngăn 1")
    if c == "2R":
        lbl = (bins_dict or {}).get("2R", ("Ngăn 2", ""))[0] if isinstance(bins_dict, dict) else "Ngăn 2"
        return "[NGĂN 2]", "b_2r", str(lbl or "Ngăn 2")
    if c == "PASS":
        lbl = (bins_dict or {}).get("PASS", ("Ngăn 3", ""))[0] if isinstance(bins_dict, dict) else "Ngăn 3"
        return "[NGĂN 3]", "b_pass", str(lbl or "Ngăn 3")
    if c == "REJECT":
        return "[ĐI LÙI]", "b_rej", "Đi lùi trả lại"
    if c == "STOP":
        return "[DỪNG]", "b_err", "Dừng băng tải"
    return "[TRỐNG]", "b_sys", "Bỏ qua"


from booksort.ui.theme import (
    C_AMBER, C_AMBER_H, C_AMBER_SOFT, C_EMERALD, C_EMERALD_SOFT, C_SKY, C_SKY_SOFT,
)

_LOG_PILL_STYLE = {
    "b_1r": (C_SKY_SOFT, "#7DD3FC", C_SKY),
    "b_2r": (C_AMBER_SOFT, "#FDE047", C_AMBER),
    "b_pass": (C_EMERALD_SOFT, "#6EE7B7", C_EMERALD),
    "b_rej": ("#331722", "#FDA4AF", "#FB7185"),
    "b_err": ("#3A1220", "#FDA4AF", "#F43F5E"),
    "b_warn": ("#2A2211", "#FCD34D", "#F59E0B"),
    "b_ok": ("#0D2E24", "#6EE7B7", "#10B981"),
    "b_hw": ("#1B2350", "#A5B4FC", "#818CF8"),
    "b_sys": ("#1B2A44", "#C3D2EA", "#7C93B4"),
}

_BADGE_TO_PILL = {
    "[NGĂN 1]": "Ngăn 1",
    "[NGĂN 2]": "Ngăn 2",
    "[NGĂN 3]": "Ngăn 3",
    "[ĐI LÙI]": "Đi lùi",
    "[DỪNG]": "Dừng",
    "[TRỐNG]": "Trống",
    "[TRẠM 1]": "Trạm 1",
    "[TAY GẠT]": "Tay gạt",
    "[HOÀN TẤT]": "Hoàn tất",
    "[PHẦN CỨNG]": "Băng tải",
    "[CẢNH BÁO]": "Cảnh báo",
    "[LỖI]": "Lỗi",
    "[CAMERA]": "Camera",
    "[ĐỒNG BỘ]": "Trang Web",
    "[SẴN SÀNG]": "Sẵn sàng",
    "[HỆ THỐNG]": "Hệ thống",
    "[CHI TIẾT]": "Kỹ thuật",
    "[TÍN HIỆU]": "Tín hiệu",
}


def format_friendly_log_entry(source: str, raw_msg: str, bins_dict: dict = None) -> dict:
    """Chuyển dòng log kỹ thuật sang định dạng nhật ký hoạt động trực quan, dễ hiểu cho người dùng."""
    s_raw = str(raw_msg or "").strip()
    m_ts = re.match(r"^(\d{2}:\d{2}:\d{2})\s+(.*)$", s_raw)
    if m_ts:
        ts, body = m_ts.group(1), m_ts.group(2).strip()
    else:
        ts, body = time.strftime("%H:%M:%S"), s_raw

    def _pack(
        category: str,
        badge: str,
        badge_tag: str,
        title: str,
        detail: str = "",
        show: bool = True,
        dedup: str = None,
        pill_label: str = None,
    ):
        p_bg, p_fg, acc = _LOG_PILL_STYLE.get(badge_tag, _LOG_PILL_STYLE["b_sys"])
        return {
            "ts": ts,
            "source": source,
            "category": category,
            "badge": badge,
            "badge_tag": badge_tag,
            "pill_label": pill_label or _BADGE_TO_PILL.get(badge, badge.strip("[]").capitalize()),
            "pill_bg": p_bg,
            "pill_fg": p_fg,
            "accent": acc,
            "title": title,
            "detail": detail,
            "raw": body,
            "show_in_friendly": show,
            "dedup_key": dedup or f"{source}:{category}:{badge}:{title}",
        }

    # 1. Lọc nhiễu kỹ thuật nội bộ khỏi chế độ Dễ hiểu (vẫn xem được ở Kỹ thuật)
    diag_prefixes = (
        "[ERR_OCR_LOW_CONF]", "[ERR_OCR_EMPTY]", "[ERR_OCR_NOISE]",
        "[ERR_AI_OCR_TIMEOUT_BUDGET]", "[ROI Fallback]",
        "[Mode 1 Nghiêm ngặt]", "[Mode 2 hiệu chỉnh]", "[Mode 3 Danh mục SGK]",
        "[Mode 3 Fast-Rule]", "[Mode 3 đối chiếu]", "[Mode 3 Đi lùi]",
        "[Mode 5 hiệu chỉnh]", "[Tra cứu] Đang tra cứu ", "[Dự phòng] ",
        "[ESP] Firmware ESP32 chưa nạp",
    )
    if (
        body.startswith(diag_prefixes)
        or body.startswith("[Hybrid] EasyOCR ")
        or body.startswith("[Hybrid] Mode 3 quy tắc")
        or body.startswith("[Camera] Đang tự động dò")
        or body.startswith("[Camera] Tìm thấy ")
        or body.startswith("Đang nạp EasyOCR")
        or body.startswith("[Local AI] Đã kết nối mô hình ngữ nghĩa")
        or body.startswith("[Local AI] Đã nạp ")
    ):
        return _pack("diag", "[CHI TIẾT]", "b_sys", body, show=False)

    if source == "esp" and (
        body.startswith("SENSORS:")
        or body.startswith("ACK:")
        or body.startswith("-> Gửi lệnh ")
        or body.startswith("→ Gửi lệnh ")
        or body.startswith("[CB17]")
        or body.startswith("[ESP] Vật/nhiễu đi qua Cảm biến 17")
        or body.startswith("[Bỏ qua] Bỏ qua kích Trạm 1")
    ):
        return _pack("diag", "[TÍN HIỆU]", "b_hw", body, show=False)

    # 2. Kết quả phân loại sách / vật thể (hiển thị nổi bật, dễ đọc)
    m_ocr = re.match(r"^OCR\s*\(([^)]+)\):\s*(.*?)\s*→\s*(1R|2R|PASS|REJECT|STOP|EMPTY)\s*\[([^\]]+)\]\s*\(([^)]+)\)$", body)
    if m_ocr:
        conf_s, title_s, code_s, via_s, ms_s = m_ocr.groups()
        badge, btag, target_lbl = _friendly_bin_name(code_s, bins_dict)
        clean_t = "Sách chưa rõ tên" if title_s.strip() in ("", "(trống)", "(không rõ)") else title_s.strip()
        return _pack("scan", badge, btag, f"{clean_t}  →  {target_lbl}", f"{_friendly_via_label(via_s)} · {ms_s} · Độ tin cậy {conf_s}", show=True, dedup=None)

    m_cloud = re.match(r"^\[Cloud\]\s*Gemini\s*\(([^)]+)\):\s*(.*?)\s*→\s*(1R|2R|PASS|REJECT|STOP|EMPTY)\s*\[([^\]]+)\]\s*\(([^)]+)\)$", body)
    if m_cloud:
        conf_s, title_s, code_s, via_s, ms_s = m_cloud.groups()
        badge, btag, target_lbl = _friendly_bin_name(code_s, bins_dict)
        clean_t = "Sách chưa rõ tên" if title_s.strip() in ("", "(trống)", "(không rõ)") else title_s.strip()
        return _pack("scan", badge, btag, f"{clean_t}  →  {target_lbl}", f"{_friendly_via_label(via_s)} · {ms_s} · Độ tin cậy {conf_s}", show=True, dedup=None)

    m_hyb = re.match(r"^\[Hybrid\]\s*Cứu thành công\s*\(([^)]+)\):\s*(.*?)\s*→\s*(1R|2R|PASS|REJECT|STOP|EMPTY)\s*\(([^)]+)\)$", body)
    if m_hyb:
        conf_s, title_s, code_s, ms_s = m_hyb.groups()
        badge, btag, target_lbl = _friendly_bin_name(code_s, bins_dict)
        clean_t = "Sách chưa rõ tên" if title_s.strip() in ("", "(trống)", "(không rõ)") else title_s.strip()
        return _pack("scan", badge, btag, f"{clean_t}  →  {target_lbl}", f"AI Kết hợp Cloud · {ms_s} · Độ tin cậy {conf_s}", show=True, dedup=None)

    m_ph = re.match(r"^\[pHash Cache\]\s*(.*?)\s*→\s*(1R|2R|PASS|REJECT|STOP|EMPTY)\s*\(([^)]+)\)$", body)
    if m_ph:
        title_s, code_s, ms_s = m_ph.groups()
        badge, btag, target_lbl = _friendly_bin_name(code_s, bins_dict)
        clean_t = "Bìa lặp lại" if title_s.strip() in ("", "(không rõ)") else title_s.strip()
        return _pack("scan", badge, btag, f"{clean_t}  →  {target_lbl}", f"Nhớ nhanh bìa lặp · {ms_s}", show=True, dedup=None)

    m_rule_rev = re.match(r"^\[Đảo ngược băng tải\]\s*Sách ngoài quy tắc\s*\((.*?)\)\s*→\s*Đi lùi loại bỏ\s*\[([^\]]+)\]\s*\(([^)]+)\)$", body)
    if m_rule_rev:
        name_s, via_s, ms_s = m_rule_rev.groups()
        return _pack("scan", "[ĐI LÙI]", "b_rej", f"{name_s}  →  Đi lùi trả lại (ngoài quy tắc)", f"{_friendly_via_label(via_s)} · {ms_s}", show=True, dedup=None)

    m_nb = re.match(r"^\[Vật lạ\]\s*Vật không phải sách\s*\((.*?)\)\s*→\s*Đảo ngược băng tải loại bỏ\s*\[([^\]]+)\]\s*\(([^)]+)\)$", body)
    if m_nb:
        item_s, via_s, ms_s = m_nb.groups()
        return _pack("scan", "[ĐI LÙI]", "b_rej", f"Vật lạ ({item_s})  →  Chạy lùi đẩy ra", f"{_friendly_via_label(via_s)} · {ms_s}", show=True, dedup=None)

    if body.startswith("[Vật lạ] Đã BẬT"):
        return _pack("sys", "[HỆ THỐNG]", "b_ok", "Đã bật tự động đẩy vật lạ ra ngoài", "Dừng băng tải an toàn và báo còi nếu có sách khác", show=True, pill_label="Cài đặt")

    m_stop = re.match(r"^\[Mode 3 Dừng băng tải\]\s*(.*?)\s*→\s*CONV_OFF.*\[([^\]]+)\]\s*\(([^)]+)\)$", body)
    if m_stop:
        item_s, via_s, ms_s = m_stop.groups()
        return _pack("scan", "[DỪNG]", "b_err", f"{item_s}  →  Dừng băng tải an toàn", f"{_friendly_via_label(via_s)} · {ms_s}", show=True, dedup=None)

    if body.startswith("[Trống] Băng tải trống"):
        return _pack("scan", "[TRỐNG]", "b_sys", "Băng tải trống qua Trạm 1 — tự động bỏ qua", show=True)

    # 3. Sự kiện phần cứng & băng tải (ESP32)
    if body.startswith("[ESP] Trạm 1 kích hoạt"):
        return _pack("hw", "[TRẠM 1]", "b_hw", "Phát hiện vật tại Trạm 1", "Đang chụp ảnh và phân tích bằng AI", show=True)
    if body.startswith("[Servo 1]"):
        return _pack("hw", "[TAY GẠT]", "b_hw", "Tay gạt 1 đang đẩy sách vào Ngăn 1", show=True)
    if body.startswith("[Servo 2]"):
        return _pack("hw", "[TAY GẠT]", "b_hw", "Tay gạt 2 đang đẩy sách vào Ngăn 2", show=True)
    m_done = re.match(r"^\[OK\]\s*Hoàn thành phân loại\s*(1R|2R|PASS)$", body)
    if m_done:
        lbl_done = {"1R": "Ngăn 1", "2R": "Ngăn 2", "PASS": "Ngăn 3"}[m_done.group(1)]
        return _pack("hw", "[HOÀN TẤT]", "b_ok", f"Đã đưa sách vào {lbl_done} thành công", show=True)
    if body.startswith("[Đi lùi] Băng tải đang đi lùi"):
        return _pack("hw", "[ĐI LÙI]", "b_rej", "Băng tải đang chạy lùi để trả sách ngoài quy tắc", show=True)
    if body.startswith("[Vật lạ] Băng tải đang đảo ngược"):
        return _pack("hw", "[ĐI LÙI]", "b_rej", "Băng tải đang chạy lùi để đẩy vật lạ ra ngoài", show=True)
    if body.startswith("[OK] Đã trả sách"):
        return _pack("hw", "[HOÀN TẤT]", "b_ok", "Đã trả sách về đầu băng tải — tiếp tục chạy", show=True)
    if body.startswith("[OK] Đã đảo ngược loại bỏ vật lạ"):
        return _pack("hw", "[HOÀN TẤT]", "b_ok", "Đã đẩy vật lạ ra khỏi băng tải — tiếp tục chạy", show=True)
    m_dly_flash = re.match(r"^\[ESP\]\s*Đã lưu Flash trễ cảm biến:\s*CB1=(\d+)ms,\s*CB2=(\d+)ms", body)
    if m_dly_flash:
        d1, d2 = m_dly_flash.groups()
        return _pack("hw", "[PHẦN CỨNG]", "b_hw", "Đã lưu độ trễ cảm biến 1 & 2", f"CB Ngăn 1: {d1} ms · CB Ngăn 2: {d2} ms", show=True, pill_label="Băng tải")
    if re.match(r"^Đã kết nối\s+\S+\s*@\s*\d+", body) or body.startswith("Đã kết nối "):
        return _pack("hw", "[PHẦN CỨNG]", "b_hw", "Đã kết nối băng tải tự động", "Sẵn sàng điều khiển cần gạt và cảm biến", show=True, pill_label="Băng tải")
    if body.startswith("[ESP] Đã lưu Flash"):
        return _pack("hw", "[PHẦN CỨNG]", "b_hw", "Đã lưu góc gạt cho băng tải", "Thông số cần gạt đã được ghi nhớ vào mạch", show=True, pill_label="Băng tải")

    # 4. Cảnh báo, an toàn & lỗi cần chú ý
    if (
        body.startswith("[ERR_")
        or body.startswith("[CẢNH BÁO]")
        or body.startswith("[LỖI]")
        or body.startswith("[KHẨN CẤP]")
        or body.startswith("[AN TOÀN")
        or body.startswith("[VẬT LẠ GẦN CUỐI]")
        or body.startswith("[Bù trễ]")
        or body.startswith("[Cứu gạt]")
        or body.startswith("[Auto-Offline]")
        or body.startswith("Lỗi xử lý:")
        or body.startswith("Không mở được Camera")
    ):
        if "[Bù trễ]" in body:
            return _pack("hw", "[PHẦN CỨNG]", "b_hw", "Sách đi hơi nhanh — tự động chuyển sang Ngăn 2", show=True, pill_label="Băng tải")
        if "[Cứu gạt]" in body:
            return _pack("hw", "[PHẦN CỨNG]", "b_hw", "Đã kịp thời kích hoạt tay gạt Ngăn 2", show=True, pill_label="Băng tải")
        if "ERR_NET_OFFLINE_FALLBACK" in body or body.startswith("[Auto-Offline]"):
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Mạng Cloud tạm gián đoạn — tự động dùng AI tại máy", "Hệ thống vẫn tiếp tục phân loại bình thường", show=True, pill_label="Cảnh báo")
        if "[Hybrid] Gemini không phản hồi" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Mạng Cloud phản hồi chậm — tiếp tục dùng AI tại máy", "Không làm gián đoạn băng tải", show=True, pill_label="Cảnh báo")
        if "Vật lạ đã chạy sát cuối băng tải" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Phát hiện vật lạ gần cuối băng tải — đã dừng an toàn", "Vui lòng lấy vật lạ ra khỏi băng tải", show=True, pill_label="Cảnh báo")
        if "hàng đợi FIFO khi gặp vật lạ" in body or "chờ AI phía sau vật lạ" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Tạm dừng băng tải an toàn khi phát hiện vật lạ", "Vui lòng lấy vật lạ ra rồi bấm tiếp tục", show=True, pill_label="Cảnh báo")
        if "DỪNG KHẨN CẤP" in body:
            return _pack("warn", "[LỖI]", "b_err", "Băng tải đã dừng khẩn cấp", "Kiểm tra băng tải trước khi khởi động lại", show=True, pill_label="Lỗi")
        if "Lệnh 1R về sau khi sách đã qua Cảm biến 17" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Phản hồi hơi chậm — đã bỏ qua lượt gạt Ngăn 1 để tránh gạt nhầm", show=True, pill_label="Cảnh báo")
        if "tràn hàng đợi FIFO" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Sách đưa vào quá nhanh — vui lòng đặt cách đều hơn", show=True, pill_label="Cảnh báo")
        if "Cổng Serial bị nghẽn ghi" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Kết nối cáp băng tải bị gián đoạn", "Kiểm tra lại dây cáp USB cắm vào máy tính", show=True, pill_label="Cảnh báo")
        if "Không phát hiện thấy camera nào" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Chưa tìm thấy camera kết nối", "Kiểm tra lại dây cắm webcam", show=True, pill_label="Cảnh báo")
        if body.startswith("Không mở được Camera"):
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Không mở được camera giám sát", "Kiểm tra camera có đang bị ứng dụng khác dùng không", show=True, pill_label="Cảnh báo")
        if "Đang TẮT tự xử lý vật lạ" in body or "Đã TẮT tự xử lý vật lạ" in body:
            return _pack("warn", "[CẢNH BÁO]", "b_warn", "Đã tắt tự động đẩy vật lạ ra ngoài", "Vật lạ sẽ đi theo ngăn mặc định", show=True, pill_label="Cảnh báo")

        clean_w = re.sub(r"^\[ERR_[A-Z0-9_]+\]\s*", "", body)
        clean_w = re.sub(r"^(?:HARDWARE|AI EasyOCR|AI Gemini Cloud|AI Cloud|OpenRouter Cloud|ESP32 / Serial|Mạng / Cloud|Cảm biến băng tải|Băng tải / FIFO):\s*", "", clean_w)
        clean_w = clean_w.replace("→ Khắc phục: Kiểm tra debug_errors.log để xem chi tiết.", "").strip()
        clean_w = re.sub(r"\s*\|\s*(?:last_err|model|port|bin|sensor|frame)=.*$", "", clean_w).strip()
        for tag_rm in ("[CẢNH BÁO] ", "[LỖI] ", "[KHẨN CẤP] ", "[Auto-Offline] "):
            if clean_w.startswith(tag_rm):
                clean_w = clean_w[len(tag_rm):].strip()
        is_crit = any(k in body for k in ("[LỖI]", "[KHẨN CẤP]", "ERR_HW_CAM_STALE", "ERR_HW_CAM_NO_FRAME", "ERR_HW_SENSOR_JAM", "ERR_HW_SERIAL_WRITE_FAIL", "ERR_HW_SERIAL_PERMISSION"))
        badge = "[LỖI]" if is_crit else "[CẢNH BÁO]"
        btag = "b_err" if is_crit else "b_warn"
        return _pack("warn", badge, btag, clean_w, show=True)

    # 5. Thông báo khởi động, cấu hình & học máy (ngắn gọn, 0 thuật ngữ kỹ thuật)
    if body.startswith("[Cloud] Sẵn sàng chế độ 100% Cloud"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "Hệ thống AI đã sẵn sàng phân loại", "Đang sử dụng chế độ nhận diện Cloud", show=True, pill_label="AI Sẵn sàng")
    if body.startswith("[OK] EasyOCR sẵn sàng"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "AI dự phòng tại máy đã sẵn sàng", "Hoạt động ổn định ngay cả khi mất mạng", show=True, pill_label="AI Sẵn sàng")
    if body.startswith("[OK] Kết nối Gemini Cloud đã phục hồi"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "Kết nối AI Cloud đã hoạt động trở lại", show=True, pill_label="AI Sẵn sàng")
    if body.startswith("[Hybrid] Đã bật chế độ HYBRID"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "Đã bật chế độ AI Kết hợp thông minh", "Phối hợp nhận diện tại máy và hỗ trợ Cloud", show=True, pill_label="AI Sẵn sàng")
    if body.startswith("[Cloud] Đã chuyển sang động cơ Cloud Vision"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "Đã chuyển sang chế độ AI Cloud", "Ưu tiên độ chính xác cao khi có mạng", show=True, pill_label="AI Sẵn sàng")
    if body.startswith("[AI] Đã chuyển sang động cơ AI Cục Bộ"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "Đã chuyển sang chế độ Ngoại tuyến", "Chạy hoàn toàn trên máy, không cần mạng", show=True, pill_label="AI Sẵn sàng")
    if body.startswith("[Cloud] Đã chọn model Cloud:") or body.startswith("[Cloud] Đã chọn Cloud chính:"):
        return _pack("sys", "[HỆ THỐNG]", "b_sys", "Đã cập nhật thiết lập AI Cloud", show=True, pill_label="Cài đặt")
    if body.startswith("[OK] Đã lưu cấu hình Cloud:") or body == "[OK] Đã lưu Google Books API Key":
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "Đã lưu cài đặt kết nối AI", show=True, pill_label="Cài đặt")
    if body.startswith("[OK] Test Gemini Vision thành công") or body.startswith("[OK] Test OpenRouter Vision thành công"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", "Kiểm tra kết nối Cloud thành công", show=True, pill_label="AI Sẵn sàng")

    if body.startswith("[Camera] Đã mở "):
        return _pack("sys", "[CAMERA]", "b_ok", "Đã bật camera giám sát", "Sẵn sàng chụp ảnh bìa sách", show=True, pill_label="Camera")
    if body.startswith("[ROI] Đã đặt Vùng Quét Trạm 1:"):
        zone_txt = body.split(":", 1)[1].strip()
        return _pack("sys", "[CAMERA]", "b_sys", "Đã đổi vùng quét trên băng tải", zone_txt, show=True, pill_label="Camera")

    if body.startswith("[Dashboard] Đã mở Màn hình Ban Giám Khảo"):
        return _pack("sys", "[HỆ THỐNG]", "b_hw", "Đã mở Màn hình Ban Giám Khảo", "Chế độ theo dõi trực tiếp (chỉ xem)", show=True, pill_label="Màn hình BGK")
    if body.startswith("[Dashboard] Đã mở Live Dashboard"):
        return _pack("sys", "[HỆ THỐNG]", "b_hw", "Đã mở trang Quản lý Thư viện", "Tự động đồng bộ trên trình duyệt", show=True, pill_label="Trang Web")
    if body.startswith("[Đồng bộ Web]"):
        if "tải lại bộ nhớ" in body:
            return _pack("sys", "[ĐỒNG BỘ]", "b_hw", "Đã cập nhật dữ liệu sách mới từ Trang Web", show=True, pill_label="Trang Web")
        return _pack("sys", "[ĐỒNG BỘ]", "b_hw", "Đã đồng bộ thiết lập từ Trang Web", show=True, pill_label="Trang Web")

    m_mode = re.match(r"^Chuyển chế độ:\s*(.+)$", body)
    if m_mode:
        return _pack("sys", "[HỆ THỐNG]", "b_hw", "Đã chuyển chế độ phân loại", m_mode.group(1).strip(), show=True, pill_label="Chế độ")

    if body.startswith("[Mode 5]"):
        m_m5 = re.search(r"1R\s*[:=]\s*([^|]+?)\s*\|\s*2R\s*[:=]\s*([^|]+?)\s*\|\s*PASS\s*[:=]\s*([^|]+?)(?:\s*\||$)", body)
        if m_m5:
            s1, s2, s3 = m_m5.group(1).strip(), m_m5.group(2).strip(), m_m5.group(3).strip()
            return _pack("sys", "[HỆ THỐNG]", "b_hw", "Đã cập nhật 3 môn phân loại", f"Ngăn 1: {s1} · Ngăn 2: {s2} · Ngăn 3: {s3}", show=True, pill_label="Chế độ")
        return _pack("sys", "[HỆ THỐNG]", "b_hw", "Đã cập nhật quy tắc phân loại theo môn", show=True, pill_label="Chế độ")

    if body.startswith("[Mode 3] Đã áp dụng mẫu quy tắc nhanh:"):
        lbl_m3 = body.split(":", 1)[1].strip()
        return _pack("sys", "[HỆ THỐNG]", "b_hw", "Đã áp dụng mẫu quy tắc nhanh", lbl_m3, show=True, pill_label="Chế độ")
    if body.startswith("[Mode 3]"):
        return _pack("sys", "[HỆ THỐNG]", "b_hw", "Đã lưu quy tắc phân loại tùy chỉnh", show=True, pill_label="Chế độ")

    m_ok_lbl = re.match(r"^\[OK\]\s*Đã xác nhận\s*'([^']*)'\s*->\s*(1R|2R|PASS|REJECT|STOP|EMPTY)", body)
    if m_ok_lbl:
        bk_t = m_ok_lbl.group(1).strip() or "Sách vừa quét"
        _, _, target_lbl = _friendly_bin_name(m_ok_lbl.group(2), bins_dict)
        return _pack("sys", "[SẴN SÀNG]", "b_ok", f"Đã ghi nhớ: {bk_t} → {target_lbl}", "AI sẽ nhận diện chính xác hơn ở các lần sau", show=True, pill_label="Đã học")

    m_seed = re.match(r"^\[(?:Seed Cover|Dạy mẫu)\]\s*.*?'([^']+)'\s*->\s*(1R|2R|PASS|REJECT|STOP|EMPTY)", body)
    if m_seed:
        bk_t = m_seed.group(1).strip()
        _, _, target_lbl = _friendly_bin_name(m_seed.group(2), bins_dict)
        return _pack("sys", "[SẴN SÀNG]", "b_ok", f"Đã lưu mẫu bìa: {bk_t}", f"Gán mặc định vào {target_lbl}", show=True, pill_label="Đã học")

    if body.startswith("[Camera]"):
        return _pack("sys", "[CAMERA]", "b_sys", body.replace("[Camera] ", ""), show=True)
    if body.startswith("[OK]"):
        return _pack("sys", "[SẴN SÀNG]", "b_ok", body.replace("[OK] ", ""), show=True)
    for pref in ("[Hybrid] ", "[Cloud] ", "[AI] ", "[Local AI] ", "[Mode 3] ", "[Mode 5] ", "[Seed Cover] ", "[Dạy mẫu] ", "[Dashboard] ", "[Drive] ", "[Dự phòng] "):
        if body.startswith(pref):
            return _pack("sys", "[HỆ THỐNG]", "b_sys", body[len(pref):], show=True)
    return _pack("sys", "[HỆ THỐNG]", "b_sys", body, show=True)
