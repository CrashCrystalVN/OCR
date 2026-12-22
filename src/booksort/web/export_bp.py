# -*- coding: utf-8 -*-
"""Flask Blueprint cho các endpoint xuất dữ liệu CSV / Excel SLiMS."""

from flask import Blueprint, Response


def create_export_blueprint(target_db) -> Blueprint:
    bp = Blueprint("booksort_export", __name__)

    @bp.get("/api/export/books.csv")
    def export_books_csv():
        return Response(
            target_db.export_books_csv(),
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="booksort_danh_muc_dau_sach.csv"'},
        )

    @bp.get("/api/export/scans.csv")
    def export_scans_csv():
        return Response(
            target_db.export_scans_csv(),
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="booksort_nhat_ky_quet.csv"'},
        )

    @bp.get("/api/export/inventory.csv")
    def export_inventory_csv():
        return Response(
            target_db.export_inventory_csv(),
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="booksort_kiem_ke_thu_vien.csv"'},
        )

    @bp.get("/api/export/loans.csv")
    def export_loans_csv():
        return Response(
            target_db.export_loans_csv(),
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="booksort_muon_tra_sach.csv"'},
        )

    @bp.get("/api/export/slims.csv")
    def export_slims_csv():
        from booksort.library import digitization as ldig
        from booksort.library import slims_exporter as sx
        st = ldig.InvoiceBatchManager(target_db.base_dir).get_state()
        biblio_rows, _ = sx.build_slims_from_db(
            target_db,
            invoice_items=st.get("items") or [],
            invoice_header=st.get("header") or {},
            start_dkcb=int(st.get("next_dkcb_seq") or 1),
        )
        return Response(
            sx.export_slims_csv_bytes(biblio_rows),
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="booksort_slims_bien_muc.csv"'},
        )

    @bp.get("/api/export/slims.xlsx")
    def export_slims_xlsx():
        from booksort.library import digitization as ldig
        from booksort.library import slims_exporter as sx
        st = ldig.InvoiceBatchManager(target_db.base_dir).get_state()
        biblio_rows, dkcb_rows = sx.build_slims_from_db(
            target_db,
            invoice_items=st.get("items") or [],
            invoice_header=st.get("header") or {},
            start_dkcb=int(st.get("next_dkcb_seq") or 1),
        )
        return Response(
            sx.export_slims_xlsx_bytes(biblio_rows, dkcb_rows),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="booksort_slims_bien_muc.xlsx"'},
        )

    @bp.get("/api/export/slims_invoice.xlsx")
    def export_slims_invoice_xlsx():
        from booksort.library import digitization as ldig
        from booksort.library import slims_exporter as sx
        st = ldig.InvoiceBatchManager(target_db.base_dir).get_state()
        biblio_rows, dkcb_rows = sx.build_slims_from_invoice(
            items=st.get("items") or [],
            header=st.get("header") or {},
            start_dkcb=int(st.get("next_dkcb_seq") or 1),
        )
        return Response(
            sx.export_slims_xlsx_bytes(biblio_rows, dkcb_rows),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="booksort_slims_hoa_don.xlsx"'},
        )

    return bp
