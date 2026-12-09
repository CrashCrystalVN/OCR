# -*- coding: utf-8 -*-
"""Tầng nhận diện thị giác, điều phối AI 3 tầng & giao tiếp Cloud AI."""

from .classification_mixin import ClassificationPipelineMixin
from .cloud_client import CloudVisionClient

__all__ = ["ClassificationPipelineMixin", "CloudVisionClient"]
