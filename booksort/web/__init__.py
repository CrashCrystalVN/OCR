# -*- coding: utf-8 -*-
"""Flask Blueprints cho BookSort Web Dashboard."""

from .export_bp import create_export_blueprint
from .telemetry_bp import create_telemetry_blueprint

__all__ = ["create_export_blueprint", "create_telemetry_blueprint"]
