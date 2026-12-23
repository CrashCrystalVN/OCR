# -*- coding: utf-8 -*-
"""Kiểm thử cho station_exports.render(data, fmt)."""

import io
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from booksort.data import station_exports as station_exports  # noqa: E402


def _pymupdf():
    try:
        import pymupdf as fitz  # PyMuPDF >= 1.24

        return fitz
    except ImportError:
        pass
    try:
        import fitz  # PyMuPDF < 1.24

        return fitz
    except ImportError:
        pytest.skip("PyMuPDF không khả dụng")


def _sample():
    return {
        "total": 123,
        "classified": 100,
        "pending": 10,
        "errors": 8,
        "unknown": 5,
        "verified": 90,
        "wrong": 2,
        "wrong_pct": 2.2,
        "error_pct": 6.5,
        "recognized": 110,
        "recognition_pct": 89.4,
        "avg_ms": 420.5,
        "p95_ms": 980,
        "ocr_avg_ms": 210.0,
        "ocr_p95_ms": 540,
        "per_min": 12.5,
        "running_s": 3600,
        "stopped_s": 120,
        "bins": {"Ngăn 1": 40, "Ngăn 2": 35, "Ngăn 3": 28},
        "subjects": {"Toán": 50, "Ngữ văn": 40},
        "grades": {"10": 30, "11": 40, "12": 53},
        "sources": {"Camera": 100, "ESP32": 23},
        "hardware": {"conveyor": 2, "camera": 1, "Băng tải": 3},
        "timeline": {"2026-01-01": 10, "2026-01-02": 20},
        "period": "day",
        "start": "2026-01-01",
        "end": "2026-01-02",
        "q": "toán",
        "bin_filter": "Ngăn 1",
        "rows": [
            {
                "id": 1,
                "scanned_at": "2026-01-01 08:00:00",
                "title": "=SUM(A1:A9)",
                "bin": "Ngăn 1",
                "via": "Camera",
                "latency_ms": 410,
                "status": "classified",
                "image_path": r"C:\bi_mat\anh.png",
                "expected_bin": "Ngăn 1",
                "verified": True,
            },
            {
                "id": 2,
                "scanned_at": "2026-01-01 08:01:00",
                "title": "Sách\x07 lỗi",
                "bin": "Ngăn 2",
                "via": "ESP32",
                "latency_ms": 520,
                "status": "pending",
                "image_path": "/tmp/anh2.png",
                "expected_bin": "Ngăn 2",
                "verified": False,
            },
            {
                "id": 3,
                "scanned_at": "2026-01-01 08:02:00",
                "title": "Ngữ văn 10",
                "bin": "Ngăn 3",
                "via": "Camera",
                "latency_ms": None,
                "status": "unknown",
                "image_path": "/tmp/anh3.png",
                "expected_bin": "Ngăn 3",
                "verified": None,
                "note": "+ghi chú",
            },
            {
                "id": 4,
                "scanned_at": "2026-01-01 08:03:00",
                "title": "Vật lý 11",
                "bin": "Ngăn 1",
                "via": "Camera",
                "latency_ms": 640,
                "status": "error",
                "image_path": "/tmp/anh4.png",
                "expected_bin": "Ngăn 1",
                "verified": False,
            },
        ],
        "page": 1,
        "pages": 1,
    }


def test_formats_declared():
    assert set(station_exports.FORMATS) == {"csv", "xlsx", "pdf"}


def test_render_rejects_bad_format():
    with pytest.raises(ValueError):
        station_exports.render(_sample(), "doc")
    with pytest.raises(ValueError):
        station_exports.render(_sample(), "")
    with pytest.raises(TypeError):
        station_exports.render(["not", "a", "dict"], "csv")


def test_csv_is_utf8_sig_bytes():
    out = station_exports.render(_sample(), "csv")
    assert isinstance(out, bytes)
    assert out[:3] == b"\xef\xbb\xbf"


def test_csv_contains_summary_and_distributions():
    text = station_exports.render(_sample(), "csv").decode("utf-8-sig")
    assert "BÁO CÁO THỐNG KÊ TRẠM PHÂN LOẠI" in text
    assert "Tổng số lượt quét" in text
    assert "PHÂN BỐ THEO NGĂN" in text
    assert "Ngăn 1" in text
    assert "DÒNG THỜI GIAN" in text
    assert "LỊCH SỬ CHI TIẾT" in text


def test_csv_no_image_paths():
    text = station_exports.render(_sample(), "csv").decode("utf-8-sig")
    assert "image_path" not in text
    assert r"C:\bi_mat\anh.png" not in text
    assert "/tmp/anh2.png" not in text
    assert "/tmp/anh3.png" not in text


def test_csv_formula_injection_is_neutralised():
    text = station_exports.render(_sample(), "csv").decode("utf-8-sig")
    assert "'=SUM(A1:A9)" in text
    assert "\n=SUM" not in text
    assert "'+ghi chú" in text


def test_csv_control_chars_removed():
    text = station_exports.render(_sample(), "csv").decode("utf-8-sig")
    assert "\x07" not in text
    assert "Sách lỗi" in text


def test_csv_null_metric_shows_dash():
    text = station_exports.render(_sample(), "csv").decode("utf-8-sig")
    assert "\u2014" in text


def test_csv_optional_columns_included():
    text = station_exports.render(_sample(), "csv").decode("utf-8-sig")
    assert "Note" in text


def test_empty_report_is_safe():
    data = {
        "total": None,
        "error_pct": None,
        "rows": [],
        "bins": {},
        "page": 1,
        "pages": 0,
    }
    csv_text = station_exports.render(data, "csv").decode("utf-8-sig")
    assert "\u2014" in csv_text
    assert "LỊCH SỬ CHI TIẾT" in csv_text


def test_xlsx_structure():
    pytest.importorskip("openpyxl")
    from openpyxl import load_workbook

    out = station_exports.render(_sample(), "xlsx")
    assert out[:2] == b"PK"
    wb = load_workbook(io.BytesIO(out))
    assert "Tổng quan" in wb.sheetnames
    assert "Chi tiết" in wb.sheetnames
    detail = wb["Chi tiết"]
    headers = [c.value for c in detail[1]]
    assert "Tiêu đề" in headers
    assert "image_path" not in headers


def test_xlsx_no_image_paths_and_formula_safe():
    pytest.importorskip("openpyxl")
    from openpyxl import load_workbook

    out = station_exports.render(_sample(), "xlsx")
    wb = load_workbook(io.BytesIO(out))
    values = []
    for ws in wb.worksheets:
        for row in ws.iter_rows(values_only=True):
            for value in row:
                if value is not None:
                    values.append(str(value))
    joined = "\n".join(values)
    assert "bi_mat" not in joined
    assert "/tmp/anh" not in joined
    assert any(v.startswith("'=SUM") for v in values)


def _pdf_text(fitz, out):
    doc = fitz.open(stream=out, filetype="pdf")
    text = "".join(page.get_text() for page in doc)
    for space in ("\u00a0", "\u202f", "\u2009", "\u2007"):
        text = text.replace(space, " ")
    return doc, text


def test_pdf_structure():
    fitz = _pymupdf()
    out = station_exports.render(_sample(), "pdf")
    assert out[:4] == b"%PDF"
    doc, text = _pdf_text(fitz, out)
    assert doc.page_count >= 1
    assert "Trang 1/" in text
    assert "LỊCH SỬ CHI TIẾT" in text


def test_pdf_unicode_font_preserves_vietnamese():
    fitz = _pymupdf()
    out = station_exports.render(_sample(), "pdf")
    _, text = _pdf_text(fitz, out)
    assert "BÁO CÁO THỐNG KÊ TRẠM PHÂN LOẠI" in text
    assert "Tỷ lệ nhận dạng" in text


def test_pdf_status_values_translated():
    fitz = _pymupdf()
    out = station_exports.render(_sample(), "pdf")
    _, text = _pdf_text(fitz, out)
    assert "classified" not in text
    assert "pending" not in text
    assert "unknown" not in text


def test_pdf_hardware_labels_translated():
    fitz = _pymupdf()
    out = station_exports.render(_sample(), "pdf")
    _, text = _pdf_text(fitz, out)
    assert "Băng tải" in text
    assert "conveyor" not in text


def test_pdf_pagination_many_rows():
    fitz = _pymupdf()
    data = _sample()
    data["rows"] = [
        {
            "id": i,
            "scanned_at": "2026-01-01 08:00:00",
            "title": "Tài liệu số %d" % i,
            "bin": "Ngăn 1",
            "via": "Camera",
            "latency_ms": 300 + i,
            "status": "classified",
            "expected_bin": "Ngăn 1",
            "verified": True,
        }
        for i in range(1, 200)
    ]
    out = station_exports.render(data, "pdf")
    doc = fitz.open(stream=out, filetype="pdf")
    assert doc.page_count >= 2


def test_status_localization_helper():
    assert station_exports._localize_status("classified") == "Đã phân loại"
    assert station_exports._localize_status("pending") == "Đang chờ"
    assert station_exports._localize_status("unknown") == "Không xác định"
    assert station_exports._localize_status("error") == "Lỗi"
    assert station_exports._localize_status("khac") == "khac"
    assert station_exports._localize_status(None) is None


def test_hardware_localization_helper():
    assert station_exports._localize_hardware("conveyor") == "Băng tải"
    assert station_exports._localize_hardware("Camera") == "Camera"
    assert station_exports._localize_hardware("Băng tải") == "Băng tải"
    assert station_exports._localize_hardware("bimat") == "bimat"


def test_csv_summary_has_new_metrics_and_separate_error_pct():
    text = station_exports.render(_sample(), "csv").decode("utf-8-sig")
    assert "Tỷ lệ sai" in text
    assert "Tỷ lệ lỗi" in text
    assert "Độ trễ nhận dạng trung bình (ms)" in text
    assert "Độ trễ nhận dạng P95 (ms)" in text
    assert "2,2%" in text
    assert "6,5%" in text


def test_xlsx_overview_has_new_metrics():
    pytest.importorskip("openpyxl")
    from openpyxl import load_workbook

    out = station_exports.render(_sample(), "xlsx")
    wb = load_workbook(io.BytesIO(out))
    ws = wb["Tổng quan"]
    labels = [ws.cell(row=r, column=1).value for r in range(1, ws.max_row + 1)]
    values = [ws.cell(row=r, column=2).value for r in range(1, ws.max_row + 1)]
    assert "Tỷ lệ sai" in labels
    assert "Tỷ lệ lỗi" in labels
    assert "Độ trễ nhận dạng trung bình (ms)" in labels
    assert "Độ trễ nhận dạng P95 (ms)" in labels
    assert "2,2%" in values
    assert "6,5%" in values


def test_xlsx_status_values_translated():
    pytest.importorskip("openpyxl")
    from openpyxl import load_workbook

    out = station_exports.render(_sample(), "xlsx")
    wb = load_workbook(io.BytesIO(out))
    detail = wb["Chi tiết"]
    headers = [c.value for c in detail[1]]
    status_col = headers.index("Trạng thái") + 1
    statuses = [detail.cell(row=r, column=status_col).value for r in range(2, detail.max_row + 1)]
    assert "Đã phân loại" in statuses
    assert "Đang chờ" in statuses
    assert "Không xác định" in statuses
    assert "Lỗi" in statuses
    assert "classified" not in statuses
    assert "pending" not in statuses
    assert "unknown" not in statuses


def test_xlsx_hardware_labels_translated():
    pytest.importorskip("openpyxl")
    from openpyxl import load_workbook

    out = station_exports.render(_sample(), "xlsx")
    wb = load_workbook(io.BytesIO(out))
    sheet = wb["Thiết bị"]
    labels = [sheet.cell(row=r, column=1).value for r in range(2, sheet.max_row + 1)]
    assert "Băng tải" in labels
    assert "conveyor" not in labels


def test_pdf_rows_not_truncated_across_pages():
    fitz = _pymupdf()
    data = _sample()
    data["rows"] = [
        {
            "id": i,
            "scanned_at": "2026-01-01 08:00:00",
            "title": "Tài liệu số %d" % i,
            "bin": "Ngăn 1",
            "via": "Camera",
            "latency_ms": 300 + i,
            "status": "classified",
            "expected_bin": "Ngăn 1",
            "verified": True,
        }
        for i in range(1, 261)
    ]
    out = station_exports.render(data, "pdf")
    doc, text = _pdf_text(fitz, out)
    assert doc.page_count >= 3
    assert text.count("Tài liệu số") == 260
    assert "Tài liệu số 260" in text
    assert ("Trang %d/%d" % (doc.page_count, doc.page_count)) in text

