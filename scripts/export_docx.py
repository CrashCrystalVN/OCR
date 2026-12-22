#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
export_docx.py - Xuất bộ hồ sơ dự án KHKT sang định dạng Word (.docx) đúng thể thức
Kế hoạch KHKT TP Đà Nẵng 2026-2027:
  - Khổ giấy A4 (21 x 29.7 cm)
  - Lề trái 3 cm, lề phải 2 cm, lề trên 2 cm, lề dưới 2 cm
  - Font Times New Roman, cỡ chữ 13, giãn dòng đơn (1.0), cách đoạn 3 pt
  - KHÔNG tên trường, đơn vị dự thi, tên học sinh, logo, URL hay mã QR trong Báo cáo kết quả & Tóm tắt
  - Tự động chèn 2 hình sơ đồ kỹ thuật 300 DPI vào đúng vị trí Mục 3
"""

import os
import re
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _setup_khkt_document() -> Document:
    doc = Document()
    for sec in doc.sections:
        sec.page_width = Cm(21.0)
        sec.page_height = Cm(29.7)
        sec.left_margin = Cm(3.0)
        sec.right_margin = Cm(2.0)
        sec.top_margin = Cm(2.0)
        sec.bottom_margin = Cm(2.0)

    normal = doc.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(13)
    normal.font.color.rgb = RGBColor(0x00, 0x00, 0x00)
    rpr = normal.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(attr), "Times New Roman")

    pf = normal.paragraph_format
    pf.line_spacing = 1.0
    pf.space_before = Pt(0)
    pf.space_after = Pt(3)
    return doc


def _clean_math(text: str) -> str:
    """Chuyển biểu thức LaTeX đơn giản sang ký hiệu toán học Unicode sạch để hiển thị trong Word."""
    s = text
    s = s.replace("$$", "")
    s = re.sub(r"\$([^$]+)\$", r"\1", s)
    repl = [
        (r"\approx", "≈"),
        (r"\times", "×"),
        (r"\cdot", "·"),
        (r"\pi", "π"),
        (r"\Omega", "Ω"),
        (r"\pm", "±"),
        (r"\le", "≤"),
        (r"\ge", "≥"),
        (r"\text{trễ chụp}", "trễ chụp"),
        (r"\text{OCR/AI}", "OCR/AI"),
        (r"\text{UART}", "UART"),
        (r"\text{GPIO}", "GPIO"),
        (r"\text{ V}", " V"),
        (r"\text{ k}", " k"),
        (r"{,}", ","),
        (r"\frac{20 kΩ}{10 kΩ + 20 kΩ}", "20 kΩ / (10 kΩ + 20 kΩ)"),
        (r"\frac{d}{v}", "d / v"),
        (r"v_{\max}", "v_max"),
        (r"t_{\max}", "t_max"),
        (r"V_{GPIO}", "V_GPIO"),
        (r"t_{trễ chụp}", "t_trễ_chụp"),
        (r"t_{OCR/AI}", "t_OCR/AI"),
        (r"t_{UART}", "t_UART"),
    ]
    for old, new in repl:
        s = s.replace(old, new)
    return s.strip()


def _strip_decorative_icons(text: str) -> str:
    """Loại bỏ các icon/emoji trang trí khi xuất báo cáo Word."""
    cleaned = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]", "", str(text or ""))
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def _add_formatted_runs(p, text: str, base_size=13, force_bold=False, force_italic=False):
    text = _strip_decorative_icons(_clean_math(text))
    # Tách bold (**...**), italic (*...*), inline code (`...`)
    token_re = re.compile(r"(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)")
    pos = 0
    for m in token_re.finditer(text):
        if m.start() > pos:
            r = p.add_run(text[pos:m.start()])
            r.font.name = "Times New Roman"
            r.font.size = Pt(base_size)
            r.bold = force_bold
            r.italic = force_italic
        tok = m.group(0)
        if tok.startswith("**") and tok.endswith("**"):
            r = p.add_run(tok[2:-2])
            r.bold = True
            r.italic = force_italic
        elif tok.startswith("*") and tok.endswith("*"):
            r = p.add_run(tok[1:-1])
            r.bold = force_bold
            r.italic = True
        else:
            r = p.add_run(tok[1:-1])
            r.bold = force_bold
            r.italic = force_italic
        r.font.name = "Times New Roman"
        r.font.size = Pt(base_size)
        pos = m.end()
    if pos < len(text):
        r = p.add_run(text[pos:])
        r.font.name = "Times New Roman"
        r.font.size = Pt(base_size)
        r.bold = force_bold
        r.italic = force_italic


def _style_table(table):
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl_pr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="475569"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="475569"/>'
        '<w:left w:val="single" w:sz="4" w:space="0" w:color="475569"/>'
        '<w:right w:val="single" w:sz="4" w:space="0" w:color="475569"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="94A3B8"/>'
        '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="94A3B8"/>'
        '</w:tblBorders>'
    )
    tbl_pr.append(borders)


def _add_md_table(doc: Document, lines: list):
    rows_data = []
    for ln in lines:
        s = ln.strip().strip("|")
        cells = [c.strip() for c in s.split("|")]
        # Bỏ dòng phân cách |---|---|
        if all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells if c):
            continue
        rows_data.append(cells)
    if not rows_data:
        return
    ncols = max(len(r) for r in rows_data)
    table = doc.add_table(rows=len(rows_data), cols=ncols)
    _style_table(table)

    for ri, rdata in enumerate(rows_data):
        row = table.rows[ri]
        for ci in range(ncols):
            cell = row.cells[ci]
            txt = rdata[ci] if ci < len(rdata) else ""
            p = cell.paragraphs[0]
            p.paragraph_format.line_spacing = 1.0
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(2)
            _add_formatted_runs(p, txt, base_size=12, force_bold=(ri == 0))
            if ri == 0:
                shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="E2E8F0"/>')
                cell._tc.get_or_add_tcPr().append(shading)

    sp = doc.add_paragraph()
    sp.paragraph_format.space_after = Pt(3)


def _insert_diagram(doc: Document, img_path: str, caption: str):
    if not os.path.isfile(img_path):
        return
    p_img = doc.add_paragraph()
    p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_img.paragraph_format.space_before = Pt(4)
    p_img.paragraph_format.space_after = Pt(2)
    run = p_img.add_run()
    run.add_picture(img_path, width=Cm(15.6))

    p_cap = doc.add_paragraph()
    p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_cap.paragraph_format.space_after = Pt(6)
    _add_formatted_runs(p_cap, caption, base_size=11.5, force_italic=True)


def convert_markdown_to_docx(md_path: str, out_docx: str, add_cover: bool = False, embed_diagrams: bool = False):
    doc = _setup_khkt_document()

    if add_cover:
        # Trang bìa chuẩn KHKT (KHÔNG tên trường, KHÔNG tên học sinh, KHÔNG logo)
        for _ in range(4):
            doc.add_paragraph()
        p0 = doc.add_paragraph()
        p0.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _add_formatted_runs(p0, "CUỘC THI KHOA HỌC KỸ THUẬT DÀNH CHO HỌC SINH TRUNG HỌC", base_size=14, force_bold=True)
        p0b = doc.add_paragraph()
        p0b.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _add_formatted_runs(p0b, "NĂM HỌC 2026 – 2027", base_size=14, force_bold=True)

        for _ in range(3):
            doc.add_paragraph()
        p1 = doc.add_paragraph()
        p1.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _add_formatted_runs(p1, "BÁO CÁO KẾT QUẢ THỰC HIỆN DỰ ÁN", base_size=16, force_bold=True)

        p2 = doc.add_paragraph()
        p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p2.paragraph_format.space_before = Pt(12)
        _add_formatted_runs(p2, "HỆ THỐNG PHÂN LOẠI SÁCH AI", base_size=18, force_bold=True)

        p3 = doc.add_paragraph()
        p3.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p3.paragraph_format.space_before = Pt(10)
        _add_formatted_runs(p3, "Lĩnh vực dự thi: Kỹ thuật điện, điện tử và viễn thông", base_size=13, force_italic=True)

        for _ in range(8):
            doc.add_paragraph()
        p4 = doc.add_paragraph()
        p4.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _add_formatted_runs(p4, "Năm 2026", base_size=13, force_bold=True)
        doc.add_page_break()

    with open(md_path, "r", encoding="utf-8") as f:
        lines = f.read().splitlines()

    i = 0
    in_code = False
    while i < len(lines):
        ln = lines[i]
        stripped = ln.strip()

        # Bỏ khối code mermaid và chèn hình sơ đồ khối thay thế
        if stripped.startswith("```"):
            is_mermaid = "mermaid" in stripped.lower()
            in_code = not in_code
            if is_mermaid and embed_diagrams:
                _insert_diagram(
                    doc,
                    os.path.join(BASE_DIR, "diagrams", "so_do_khoi_he_thong.png"),
                    "Hình 1. Sơ đồ khối tổng thể hệ thống (Hình do nhóm học sinh tự thực hiện bằng phần mềm Python/Matplotlib).",
                )
            i += 1
            continue
        if in_code:
            i += 1
            continue

        if not stripped or stripped == "---":
            i += 1
            continue

        # Bảng Markdown
        if stripped.startswith("|") and "|" in stripped[1:]:
            tbl_lines = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                tbl_lines.append(lines[i])
                i += 1
            _add_md_table(doc, tbl_lines)
            continue

        # Tiêu đề # / ## / ###
        if stripped.startswith("# "):
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(6)
            _add_formatted_runs(p, stripped[2:].strip(), base_size=15, force_bold=True)
        elif stripped.startswith("## "):
            title_txt = stripped[3:].strip()
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(8)
            p.paragraph_format.space_after = Pt(4)
            _add_formatted_runs(p, title_txt, base_size=14, force_bold=True)
        elif stripped.startswith("### "):
            title_txt = stripped[4:].strip()
            # Chèn Hình 2 ở cuối mục Thiết kế phần cứng (ngay trước tiêu đề Firmware)
            if embed_diagrams and (title_txt.startswith("2.4.") or title_txt.startswith("3.2 ")):
                _insert_diagram(
                    doc,
                    os.path.join(BASE_DIR, "diagrams", "so_do_noi_day_va_bo_tri.png"),
                    "Hình 2. Sơ đồ nối dây ESP32-S3 và bố trí kích thước băng tải mô phỏng 98,5 × 20 cm (Hình do nhóm học sinh tự thực hiện bằng phần mềm Python/Matplotlib).",
                )
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(6)
            p.paragraph_format.space_after = Pt(3)
            _add_formatted_runs(p, title_txt, base_size=13, force_bold=True)
        elif stripped.startswith("> "):
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.7)
            _add_formatted_runs(p, stripped[2:].strip(), base_size=12.5, force_italic=True)
        elif stripped.startswith("- ") or stripped.startswith("* "):
            p = doc.add_paragraph(style="List Bullet")
            p.paragraph_format.line_spacing = 1.0
            p.paragraph_format.space_after = Pt(3)
            _add_formatted_runs(p, stripped[2:].strip(), base_size=13)
        elif re.match(r"^\d+\.\s+", stripped):
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.5)
            _add_formatted_runs(p, stripped, base_size=13)
        else:
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            _add_formatted_runs(p, stripped, base_size=13)

        i += 1

    try:
        doc.save(out_docx)
        return out_docx
    except PermissionError:
        alt = out_docx.replace(".docx", "_BACH_KHOA.docx")
        doc.save(alt)
        return alt


if __name__ == "__main__":
    f1 = convert_markdown_to_docx(
        os.path.join(BASE_DIR, "BAO_CAO_DU_AN_NHAP.md"),
        os.path.join(BASE_DIR, "BAO_CAO_KET_QUA_DU_AN.docx"),
        add_cover=True,
        embed_diagrams=True,
    )
    f2 = convert_markdown_to_docx(
        os.path.join(BASE_DIR, "BAO_CAO_TOM_TAT_PHU_LUC_4.md"),
        os.path.join(BASE_DIR, "PHU_LUC_4_BAO_CAO_TOM_TAT.docx"),
        add_cover=False,
        embed_diagrams=False,
    )
    f3 = convert_markdown_to_docx(
        os.path.join(BASE_DIR, "docs", "reports", "PHIEU_KHAI_BAO_AI_PHU_LUC_7.md"),
        os.path.join(BASE_DIR, "PHU_LUC_7_KHAI_BAO_AI.docx"),
        add_cover=False,
        embed_diagrams=False,
    )
    for f in (f1, f2, f3):
        print(f"OK: {f} ({os.path.getsize(f):,} bytes)")
