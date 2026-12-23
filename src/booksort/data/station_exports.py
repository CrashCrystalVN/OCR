# -*- coding: utf-8 -*-
"""Xuất báo cáo thống kê trạm phân loại ra CSV / XLSX / PDF.

Đầu vào ``data`` là một dict do ``station_stats.report`` trả về (đã chứa toàn bộ
``rows``, không phân trang). Hàm công khai duy nhất là ``render(data, fmt)`` và
nó trả về ``bytes`` cho một trong ba định dạng: ``csv``, ``xlsx``, ``pdf``.

Nguyên tắc:
- Không tạo dữ liệu giả. Giá trị ``None`` của chỉ số được hiển thị bằng ``—``.
- Trường ``image_path`` (đường dẫn ảnh) KHÔNG bao giờ được xuất ra.
- Chống chèn công thức (CSV/Excel formula injection) và loại bỏ ký tự điều khiển.
- PDF dùng PyMuPDF (``fitz``) với font Arial trên Windows hoặc DejaVuSans trên
  Linux, tổng hợp phân bố ở đầu và lịch sử chi tiết có phân trang.
"""

from __future__ import annotations

import datetime as _dt
import io
import math
import os

__all__ = ["render", "FORMATS"]

FORMATS = ("csv", "xlsx", "pdf")

# ---------------------------------------------------------------------------
# Bảng màu thương hiệu (lấy từ booksort.ui.theme, có phương án dự phòng).
# ---------------------------------------------------------------------------
try:  # pragma: no cover - phụ thuộc vị trí gói
    from booksort.ui.theme import C_INDIGO, C_INDIGO_DK, C_INK
except (ImportError, AttributeError):  # pragma: no cover
    C_INDIGO = "#2DD4BF"
    C_INDIGO_DK = "#0F766E"
    C_INK = "#06131E"

# ---------------------------------------------------------------------------
# Hằng số nội dung.
# ---------------------------------------------------------------------------
_EMPTY = "\u2014"  # dấu — cho giá trị rỗng

_METRICS = [
    ("total", "Tổng số lượt quét"),
    ("classified", "Đã phân loại"),
    ("pending", "Đang chờ"),
    ("errors", "Lỗi"),
    ("unknown", "Không xác định"),
    ("verified", "Đã xác minh"),
    ("wrong", "Sai"),
    ("wrong_pct", "Tỷ lệ sai"),
    ("error_pct", "Tỷ lệ lỗi"),
    ("recognized", "Nhận dạng được"),
    ("recognition_pct", "Tỷ lệ nhận dạng"),
    ("avg_ms", "Độ trễ trung bình (ms)"),
    ("p95_ms", "Độ trễ P95 (ms)"),
    ("ocr_avg_ms", "Độ trễ nhận dạng trung bình (ms)"),
    ("ocr_p95_ms", "Độ trễ nhận dạng P95 (ms)"),
    ("per_min", "Lượt quét mỗi phút"),
    ("running_s", "Thời gian chạy (giây)"),
    ("stopped_s", "Thời gian dừng (giây)"),
]
_INT_METRICS = {
    "total",
    "classified",
    "pending",
    "errors",
    "unknown",
    "verified",
    "wrong",
    "recognized",
}
_PCT_METRICS = {"error_pct", "recognition_pct", "wrong_pct"}

_DIST_SECTIONS = [
    ("bins", "PHÂN BỐ THEO NGĂN"),
    ("subjects", "PHÂN BỐ THEO CHỦ ĐỀ"),
    ("grades", "PHÂN BỐ THEO KHỐI"),
    ("sources", "PHÂN BỐ THEO NGUỒN"),
    ("hardware", "PHÂN BỐ THEO THIẾT BỊ"),
    ("timeline", "DÒNG THỜI GIAN"),
]
_DIST_SHEETS = [
    ("bins", "Ngăn"),
    ("subjects", "Chủ đề"),
    ("grades", "Khối"),
    ("sources", "Nguồn"),
    ("hardware", "Thiết bị"),
    ("timeline", "Dòng thời gian"),
]

_ROW_COLS = [
    "id",
    "scanned_at",
    "title",
    "bin",
    "via",
    "latency_ms",
    "status",
    "expected_bin",
    "verified",
]
_EXCLUDED_ROW_KEYS = {"image_path"}
_ROW_LABELS = {
    "id": "Mã",
    "scanned_at": "Thời gian",
    "title": "Tiêu đề",
    "bin": "Ngăn",
    "via": "Nguồn",
    "latency_ms": "Độ trễ (ms)",
    "status": "Trạng thái",
    "expected_bin": "Ngăn mong đợi",
    "verified": "Xác minh",
}

# Bản dịch giá trị trạng thái cho người dùng Việt (áp dụng cho PDF và XLSX).
_STATUS_LABELS = {
    "classified": "Đã phân loại",
    "error": "Lỗi",
    "errors": "Lỗi",
    "failed": "Lỗi",
    "pending": "Đang chờ",
    "unknown": "Không xác định",
}

# Bản dịch nhãn thiết bị (mã tiếng Anh -> tiếng Việt) cho PDF và XLSX.
_HARDWARE_LABELS = {
    "conveyor": "Băng tải",
    "belt": "Băng tải",
    "camera": "Camera",
    "cam": "Camera",
    "esp32": "ESP32",
    "esp": "ESP32",
    "arduino": "Arduino",
    "raspberry pi": "Raspberry Pi",
    "raspberrypi": "Raspberry Pi",
    "rpi": "Raspberry Pi",
    "servo": "Động cơ servo",
    "servo motor": "Động cơ servo",
    "stepper": "Động cơ bước",
    "stepper motor": "Động cơ bước",
    "motor": "Động cơ",
    "dc motor": "Động cơ DC",
    "load cell": "Cảm biến lực",
    "loadcell": "Cảm biến lực",
    "sensor": "Cảm biến",
    "ir sensor": "Cảm biến hồng ngoại",
    "infrared": "Cảm biến hồng ngoại",
    "ultrasonic": "Cảm biến siêu âm",
    "proximity": "Cảm biến tiệm cận",
    "buzzer": "Còi",
    "led": "Đèn LED",
    "lcd": "Màn hình LCD",
    "display": "Màn hình",
    "pneumatic": "Khí nén",
    "cylinder": "Xi lanh",
    "pusher": "Cơ cấu đẩy",
    "scanner": "Máy quét",
    "barcode": "Máy quét mã vạch",
    "rfid": "Đầu đọc RFID",
    "printer": "Máy in",
    "button": "Nút nhấn",
    "relay": "Rơ-le",
    "power supply": "Bộ nguồn",
    "psu": "Bộ nguồn",
    "fan": "Quạt",
    "gate": "Cổng chặn",
    "sensor_tr1": "Cảm biến TR1",
    "sensor_1r": "Cảm biến 1R",
    "sensor_2r": "Cảm biến 2R",
    "servo_1": "Động cơ servo 1",
    "servo_2": "Động cơ servo 2",
    "disconnect": "Mất kết nối",
}

# Bản dịch giá trị kỳ thống kê (dùng cho dòng "Kỳ thống kê" khi xuất).
_PERIOD_LABELS = {
    "hour": "Giờ",
    "day": "Ngày",
    "week": "Tuần",
    "month": "Tháng",
}

# Bố cục cột cho bảng lịch sử trên PDF (khổ A4 ngang, tổng bề rộng ~ 762 px).
# Bề rộng đủ lớn để hiển thị trọn vẹn các trạng thái đã dịch (vd "Đã phân loại",
# "Không xác định") và tiêu đề cột tiếng Việt mà không bị cắt bằng dấu …
_PDF_DETAIL_COLS = [
    ("id", 34.0),
    ("scanned_at", 96.0),
    ("title", 230.0),
    ("bin", 50.0),
    ("via", 56.0),
    ("latency_ms", 60.0),
    ("status", 96.0),
    ("expected_bin", 84.0),
    ("verified", 56.0),
]

# Bảng loại bỏ ký tự điều khiển (bao gồm NUL..US và DEL).
_CTRL_TABLE = {i: None for i in list(range(0, 32)) + [127]}


# ---------------------------------------------------------------------------
# Tiện ích chuỗi & số.
# ---------------------------------------------------------------------------
def _strip_control(text):
    return str(text).translate(_CTRL_TABLE)


def _is_number(text):
    if text is None:
        return False
    try:
        return math.isfinite(float(str(text)))
    except (TypeError, ValueError):
        return False


def _text(value):
    """Chuyển giá trị bất kỳ thành chuỗi sạch đã loại bỏ ký tự điều khiển."""
    if value is None:
        return _EMPTY
    if isinstance(value, bool):
        return "Có" if value else "Không"
    return _strip_control(value)


def _safe(value):
    """Giá trị an toàn để ghi vào CSV/Excel: chống công thức (kể cả khoảng trắng đầu) + ký tự điều khiển."""
    text = _text(value)
    if text.lstrip()[:1] in ("=", "+", "-", "@") and not _is_number(text):
        return "'" + text
    return text


def _num(value, decimals=0):
    """Định dạng số theo kiểu Việt Nam (phân cách nghìn '.', thập phân ',')."""
    if value is None:
        return _EMPTY
    if isinstance(value, bool):
        return "Có" if value else "Không"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return _strip_control(value)
    if not math.isfinite(number):
        return _EMPTY
    text = f"{number:,.{decimals}f}"
    text = text.replace(",", "\u0000").replace(".", ",").replace("\u0000", ".")
    return text


def _fmt_metric(key, value):
    if value is None or value == _EMPTY:
        return _EMPTY
    if key in _PCT_METRICS:
        return _num(value, 1) + "%"
    if key in _INT_METRICS:
        return _num(value, 0)
    try:
        if float(value).is_integer():
            return _num(value, 0)
    except (TypeError, ValueError):
        pass
    return _num(value, 1)


def _fmt_cell(value):
    """Định dạng một giá trị ô chi tiết."""
    if value is None:
        return _EMPTY
    if isinstance(value, bool):
        return "Có" if value else "Không"
    if isinstance(value, (int, float)):
        if float(value).is_integer():
            return _num(value, 0)
        return _num(value, 1)
    return _strip_control(value)


def _dist_items(source):
    """Chuẩn hoá dict hoặc danh sách phân bố thành list[(nhãn, số lượng)]."""
    items = []
    if not source:
        return items
    if isinstance(source, dict):
        iterable = list(source.items())
    elif isinstance(source, (list, tuple)):
        iterable = list(source)
    else:
        return items
    for entry in iterable:
        if isinstance(entry, dict):
            label = entry.get("label")
            if label is None:
                label = entry.get("name", entry.get("key"))
            count = entry.get("count")
            if count is None:
                count = entry.get("value", entry.get("n", 0))
            items.append((label, count))
        elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
            items.append((entry[0], entry[1]))
    return items


def _detail_columns(rows):
    """Trả về (cột chuẩn, cột tuỳ chọn) cho bảng chi tiết, bỏ image_path."""
    extras = []
    seen = set(_ROW_COLS) | _EXCLUDED_ROW_KEYS
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        for key in row:
            if key in seen:
                continue
            seen.add(key)
            extras.append(key)
    return list(_ROW_COLS), extras


def _col_label(key):
    return _ROW_LABELS.get(key, _strip_control(key).replace("_", " ").strip().capitalize())


def _row_value(col, row):
    if not isinstance(row, dict):
        return _EMPTY
    return _fmt_cell(row.get(col))


def _localize_status(value):
    """Dịch giá trị trạng thái sang tiếng Việt; giữ nguyên nếu không khớp."""
    if value is None:
        return value
    return _STATUS_LABELS.get(str(value).strip().lower(), value)


def _localize_hardware(label):
    """Dịch nhãn thiết bị sang tiếng Việt; giữ nguyên nếu không khớp."""
    if label is None:
        return label
    return _HARDWARE_LABELS.get(str(label).strip().lower(), label)


def _localize_dist_label(section_key, label):
    if section_key == "hardware":
        return _localize_hardware(label)
    return label


def _localized_row_value(col, row):
    """Giá trị ô đã bản địa hoá cho PDF/XLSX (dịch trạng thái)."""
    value = _row_value(col, row)
    if col == "status":
        return _localize_status(value)
    return value


def _filter_lines(data):
    lines = []
    period = data.get("period")
    if period not in (None, ""):
        label = _PERIOD_LABELS.get(str(period).strip().lower(), period)
        lines.append("Kỳ thống kê: " + str(label))
    if data.get("start"):
        lines.append("Từ ngày: " + str(data["start"]))
    if data.get("end"):
        lines.append("Đến ngày: " + str(data["end"]))
    if data.get("q"):
        lines.append("Từ khóa: " + str(data["q"]))
    if data.get("bin_filter"):
        lines.append("Ngăn lọc: " + str(data["bin_filter"]))
    return lines


def _now_str():
    return _dt.datetime.now().strftime("%d/%m/%Y %H:%M")


# ---------------------------------------------------------------------------
# CSV.
# ---------------------------------------------------------------------------
def _render_csv(data):
    import csv

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([_safe("BÁO CÁO THỐNG KÊ TRẠM PHÂN LOẠI")])
    for line in _filter_lines(data):
        writer.writerow([_safe(line)])
    writer.writerow([_safe("Tạo lúc: " + _now_str())])
    writer.writerow([])

    writer.writerow([_safe("CHỈ SỐ TỔNG QUAN")])
    writer.writerow([_safe("Chỉ số"), _safe("Giá trị")])
    for key, label in _METRICS:
        writer.writerow([_safe(label), _safe(_fmt_metric(key, data.get(key)))])

    for key, title in _DIST_SECTIONS:
        items = _dist_items(data.get(key))
        writer.writerow([])
        writer.writerow([_safe(title)])
        writer.writerow([_safe("Nhãn"), _safe("Số lượng")])
        if not items:
            writer.writerow([_safe(_EMPTY), _safe(_num(0, 0))])
            continue
        for label, count in items:
            writer.writerow([_safe(label), _safe(_num(count, 0))])

    rows = data.get("rows") or []
    cols, extras = _detail_columns(rows)
    columns = cols + extras
    writer.writerow([])
    writer.writerow([_safe("LỊCH SỬ CHI TIẾT")])
    writer.writerow([_safe(_col_label(c)) for c in columns])
    for row in rows:
        writer.writerow([_safe(_row_value(c, row)) for c in columns])

    return buf.getvalue().encode("utf-8-sig")


# ---------------------------------------------------------------------------
# XLSX.
# ---------------------------------------------------------------------------
def _hex(color):
    return color.lstrip("#")


def _render_xlsx(data):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    accent = PatternFill(start_color=_hex(C_INDIGO), end_color=_hex(C_INDIGO), fill_type="solid")
    accent_dark = PatternFill(start_color=_hex(C_INDIGO_DK), end_color=_hex(C_INDIGO_DK), fill_type="solid")
    accent_font = Font(name="Arial", size=11, bold=True, color=_hex(C_INK))
    title_font = Font(name="Arial", size=14, bold=True, color=_hex(C_INDIGO_DK))
    base_font = Font(name="Arial", size=10)

    wb = Workbook()

    ws = wb.active
    ws.title = "Tổng quan"
    ws["A1"] = _safe("BÁO CÁO THỐNG KÊ TRẠM PHÂN LOẠI")
    ws["A1"].font = title_font
    row = 3
    for line in _filter_lines(data):
        ws.cell(row=row, column=1, value=_safe(line)).font = base_font
        row += 1
    ws.cell(row=row, column=1, value=_safe("Tạo lúc: " + _now_str())).font = base_font
    row += 2
    ws.cell(row=row, column=1, value=_safe("Chỉ số")).font = accent_font
    ws.cell(row=row, column=2, value=_safe("Giá trị")).font = accent_font
    ws.cell(row=row, column=1).fill = accent
    ws.cell(row=row, column=2).fill = accent
    row += 1
    for key, label in _METRICS:
        ws.cell(row=row, column=1, value=_safe(label)).font = base_font
        ws.cell(row=row, column=2, value=_safe(_fmt_metric(key, data.get(key)))).font = base_font
        row += 1
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 22

    for key, sheet_title in _DIST_SHEETS:
        items = _dist_items(data.get(key))
        sheet = wb.create_sheet(title=sheet_title)
        sheet.cell(row=1, column=1, value=_safe("Nhãn")).font = accent_font
        sheet.cell(row=1, column=2, value=_safe("Số lượng")).font = accent_font
        sheet.cell(row=1, column=1).fill = accent
        sheet.cell(row=1, column=2).fill = accent
        r = 2
        if not items:
            sheet.cell(row=r, column=1, value=_safe(_EMPTY)).font = base_font
            sheet.cell(row=r, column=2, value=_safe(_num(0, 0))).font = base_font
        else:
            for label, count in items:
                sheet.cell(row=r, column=1, value=_safe(_localize_dist_label(key, label))).font = base_font
                sheet.cell(row=r, column=2, value=_safe(_num(count, 0))).font = base_font
                r += 1
        sheet.column_dimensions["A"].width = 30
        sheet.column_dimensions["B"].width = 14

    rows = data.get("rows") or []
    cols, extras = _detail_columns(rows)
    columns = cols + extras
    detail = wb.create_sheet(title="Chi tiết")
    for idx, col in enumerate(columns, start=1):
        cell = detail.cell(row=1, column=idx, value=_safe(_col_label(col)))
        cell.font = accent_font
        cell.fill = accent_dark
        cell.alignment = Alignment(vertical="center")
    for r, row_data in enumerate(rows, start=2):
        for idx, col in enumerate(columns, start=1):
            detail.cell(row=r, column=idx, value=_safe(_localized_row_value(col, row_data))).font = base_font
    from openpyxl.utils import get_column_letter
    for idx, col in enumerate(columns, start=1):
        width = 14
        if col == "title":
            width = 42
        elif col in ("id", "bin", "via", "latency_ms", "status", "expected_bin", "verified"):
            width = 12
        detail.column_dimensions[get_column_letter(idx)].width = width
    detail.freeze_panes = "A2"
    detail.auto_filter.ref = "A1:%s%d" % (
        get_column_letter(max(1, len(columns))),
        max(1, len(rows) + 1),
    )

    bio = io.BytesIO()
    wb.save(bio)
    return bio.getvalue()


# ---------------------------------------------------------------------------
# PDF (PyMuPDF).
# ---------------------------------------------------------------------------
def _pdf_font_files():
    """Trả về (font thường, font đậm) hoặc (None, None) nếu không tìm thấy."""
    windir = os.environ.get("WINDIR") or r"C:\Windows"
    candidates = [
        (
            os.path.join(windir, "Fonts", "arial.ttf"),
            os.path.join(windir, "Fonts", "arialbd.ttf"),
        ),
        (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ),
        (
            "/usr/share/fonts/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
        ),
        (
            "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
        ),
    ]
    for regular, bold in candidates:
        if regular and os.path.exists(regular):
            return regular, (bold if bold and os.path.exists(bold) else regular)
    return None, None


def _truncate(font, text, size, max_width):
    text = _strip_control(text)
    if font.text_length(text, size) <= max_width:
        return text
    ellipsis = "\u2026"
    while text and font.text_length(text + ellipsis, size) > max_width:
        text = text[:-1]
    return text + ellipsis


def _wrap(font, text, size, max_width):
    text = _strip_control(text)
    if not text:
        return [""]
    words = text.split()
    lines = []
    current = ""
    for word in words:
        trial = (current + " " + word).strip()
        if not current or font.text_length(trial, size) <= max_width:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [""]


class _PdfWriter:
    def __init__(self, doc, reg_name, bold_name, reg_font, bold_font, reg_file, bold_file):
        self.doc = doc
        self.reg_name = reg_name
        self.bold_name = bold_name
        self.reg_font = reg_font
        self.bold_font = bold_font
        self.reg_file = reg_file
        self.bold_file = bold_file
        self.width = 842.0
        self.height = 595.0
        self.margin = 40.0
        self.top = 48.0
        self.bottom = 44.0
        self.page = None
        self.y = 0.0
        self.new_page()

    def new_page(self):
        self.page = self.doc.new_page(width=self.width, height=self.height)
        if self.reg_file:
            self.page.insert_font(fontname=self.reg_name, fontfile=self.reg_file)
        if self.bold_file and self.bold_file != self.reg_file:
            self.page.insert_font(fontname=self.bold_name, fontfile=self.bold_file)
        self.y = self.top

    def font(self, bold=False):
        return self.bold_font if bold else self.reg_font

    def put(self, x, y, text, size=10, bold=False, color=(0, 0, 0)):
        if y + size > self.height - self.bottom:
            return
        self.page.insert_text(
            (x, y + size),
            _strip_control(text),
            fontname=self.bold_name if bold else self.reg_name,
            fontsize=size,
            color=color,
        )

    def text(self, text, size=10, bold=False, color=(0, 0, 0), gap=3, center=False, x=None):
        x0 = self.margin if x is None else x
        maxw = self.width - self.margin - x0
        font = self.font(bold)
        for line in _wrap(font, text, size, maxw):
            if self.y + size > self.height - self.bottom:
                self.new_page()
            xx = x0
            if center:
                xx = (self.width - font.text_length(line, size)) / 2.0
            self.page.insert_text(
                (xx, self.y + size),
                line,
                fontname=self.bold_name if bold else self.reg_name,
                fontsize=size,
                color=color,
            )
            self.y += size + gap

    def leader(self, label, value, size=9, color=(0, 0, 0)):
        if self.y + size > self.height - self.bottom:
            self.new_page()
        value = _strip_control(value)
        value_width = self.bold_font.text_length(value, size)
        xv = self.width - self.margin - value_width
        label = _truncate(self.reg_font, label, size, max(10.0, xv - self.margin - 8))
        self.page.insert_text(
            (self.margin, self.y + size), label, fontname=self.reg_name, fontsize=size, color=color
        )
        self.page.insert_text(
            (xv, self.y + size), value, fontname=self.bold_name, fontsize=size, color=color
        )
        self.y += size + 3


def _pdf_metrics(writer, data):
    left = writer.margin
    col_width = (writer.width - 2 * writer.margin) / 2.0
    start_y = writer.y
    for index, (key, label) in enumerate(_METRICS):
        col = index % 2
        row = index // 2
        x = left + col * col_width
        y = start_y + row * 24.0
        writer.put(x, y, label, size=8, color=(0.42, 0.42, 0.42))
        writer.put(x, y + 11, _fmt_metric(key, data.get(key)), size=11, bold=True, color=(0.05, 0.05, 0.05))
    rows = (len(_METRICS) + 1) // 2
    writer.y = start_y + rows * 24.0 + 4.0


def _pdf_detail(writer, data):
    fitz = _import_fitz()

    rows = data.get("rows") or []
    x0 = writer.margin
    total_width = sum(width for _, width in _PDF_DETAIL_COLS)

    header_h = 16.0
    row_h = 13.0

    if writer.y + header_h + row_h > writer.height - writer.bottom:
        writer.new_page()

    def draw_header():
        x = x0
        for col, width in _PDF_DETAIL_COLS:
            text = _truncate(writer.bold_font, _col_label(col), 8, width - 5)
            writer.page.insert_text(
                (x + 2, writer.y + 9), text, fontname=writer.bold_name, fontsize=8, color=(0.1, 0.1, 0.1)
            )
            x += width
        writer.page.draw_line(
            fitz.Point(x0, writer.y + 11),
            fitz.Point(x0 + total_width, writer.y + 11),
            color=(0.55, 0.55, 0.55),
            width=0.6,
        )
        writer.y += header_h

    draw_header()
    if not rows:
        writer.y += 2
        writer.text("Không có dữ liệu.", size=9, color=(0.4, 0.4, 0.4))
        return
    for row in rows:
        if writer.y + row_h > writer.height - writer.bottom:
            writer.new_page()
            draw_header()
        x = x0
        for col, width in _PDF_DETAIL_COLS:
            value = _truncate(writer.reg_font, _localized_row_value(col, row), 8, width - 5)
            writer.page.insert_text(
                (x + 2, writer.y + 9), value, fontname=writer.reg_name, fontsize=8, color=(0, 0, 0)
            )
            x += width
        writer.y += row_h


def _pdf_footers(writer):
    total_pages = writer.doc.page_count
    for index in range(total_pages):
        page = writer.doc[index]
        label = "Trang %d/%d" % (index + 1, total_pages)
        width = writer.reg_font.text_length(label, 8)
        page.insert_text(
            ((writer.width - width) / 2.0, writer.height - 18),
            label,
            fontname=writer.reg_name,
            fontsize=8,
            color=(0.45, 0.45, 0.45),
        )


def _import_fitz():
    try:
        import pymupdf as fitz  # PyMuPDF >= 1.24

        return fitz
    except ImportError:  # pragma: no cover
        import fitz  # PyMuPDF < 1.24

        return fitz


def _render_pdf(data):
    fitz = _import_fitz()

    doc = fitz.open()
    try:
        reg_file, bold_file = _pdf_font_files()
        if reg_file:
            reg_font = fitz.Font(fontfile=reg_file)
            if bold_file and bold_file != reg_file:
                reg_name, bold_name = "VReg", "VBold"
                bold_font = fitz.Font(fontfile=bold_file)
            else:
                reg_name = bold_name = "VReg"
                bold_file = reg_file
                bold_font = reg_font
        else:  # pragma: no cover - phụ thuộc hệ thống không có font Unicode
            reg_name, bold_name = "helv", "hebo"
            reg_font = fitz.Font("helv")
            bold_font = fitz.Font("hebo")

        writer = _PdfWriter(doc, reg_name, bold_name, reg_font, bold_font, reg_file, bold_file)

        writer.text("BÁO CÁO THỐNG KÊ TRẠM PHÂN LOẠI", size=16, bold=True, center=True, gap=4, color=(0.06, 0.31, 0.28))
        for line in _filter_lines(data):
            writer.text(line, size=9, color=(0.35, 0.35, 0.35))
        writer.text("Tạo lúc: " + _now_str(), size=9, color=(0.35, 0.35, 0.35), gap=8)

        writer.text("CHỈ SỐ TỔNG QUAN", size=11, bold=True, gap=4)
        _pdf_metrics(writer, data)

        for key, title in _DIST_SECTIONS:
            items = _dist_items(data.get(key))
            writer.text(title, size=11, bold=True, gap=4)
            if not items:
                writer.leader(_EMPTY, _num(0, 0))
            else:
                for label, count in items:
                    writer.leader(_text(_localize_dist_label(key, label)), _num(count, 0))
            writer.y += 5

        writer.text("LỊCH SỬ CHI TIẾT", size=11, bold=True, gap=4)
        _pdf_detail(writer, data)

        _pdf_footers(writer)
        try:
            doc.subset_fonts()
        except (RuntimeError, ValueError, OSError):
            pass
        return doc.tobytes(garbage=3, deflate=True)
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# Điểm vào công khai.
# ---------------------------------------------------------------------------
def render(data, fmt):
    """Kết xuất báo cáo ``data`` ra ``bytes`` theo ``fmt`` (csv/xlsx/pdf)."""
    if not isinstance(data, dict):
        raise TypeError("data phải là dict báo cáo")
    fmt = (fmt or "").strip().lower()
    if fmt == "csv":
        return _render_csv(data)
    if fmt == "xlsx":
        return _render_xlsx(data)
    if fmt == "pdf":
        return _render_pdf(data)
    raise ValueError("Định dạng không hỗ trợ: %r" % (fmt,))
