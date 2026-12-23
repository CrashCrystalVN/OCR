# -*- coding: utf-8 -*-
"""Flask Blueprint cho các endpoint giám sát sức khỏe DB và Telemetry AI."""

from flask import Blueprint, jsonify, request

from booksort.core.shelf_locator import resolve_shelf_location


def create_telemetry_blueprint(target_db) -> Blueprint:
    bp = Blueprint("booksort_telemetry", __name__)

    @bp.get("/api/health")
    def api_health():
        return jsonify(target_db.health_check())

    @bp.get("/api/telemetry")
    def api_telemetry():
        try:
            lim = max(1, min(5000, int(request.args.get("limit", 500) or 500)))
        except (ValueError, TypeError):
            lim = 500
        return jsonify(target_db.get_telemetry_summary(limit=lim))

    @bp.get("/api/shelf_locate")
    def api_shelf_locate():
        loc = resolve_shelf_location(
            title=request.args.get("title", ""),
            subject=request.args.get("subject", ""),
            grade=request.args.get("grade", ""),
            bbk_code=request.args.get("bbk", ""),
            category=request.args.get("category", ""),
        )
        return jsonify(loc)

    @bp.get("/api/slims_bg_status")
    def api_slims_bg_status():
        from booksort.vision.slims_bg_worker import get_slims_bg_pool
        return jsonify({"ok": True, **get_slims_bg_pool().get_stats()})

    return bp
