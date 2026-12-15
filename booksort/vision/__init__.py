# -*- coding: utf-8 -*-
"""Tầng nhận diện thị giác, điều phối AI 3 tầng & giao tiếp Cloud AI (lazy export)."""

from .cloud_client import CloudVisionClient

__all__ = ["ClassificationPipelineMixin", "CloudVisionClient"]


def __getattr__(name):
    if name == "ClassificationPipelineMixin":
        from .classification_mixin import ClassificationPipelineMixin
        return ClassificationPipelineMixin
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
