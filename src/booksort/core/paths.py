# -*- coding: utf-8 -*-
"""Central path resolution for source checkout, editable install, and PyInstaller builds."""

from __future__ import annotations

import os
from pathlib import Path
import sys


def project_root() -> str:
    """Return the repository/runtime root directory (or PyInstaller executable parent)."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        parent2 = exe_dir.parent.parent
        if (parent2 / "booksort_library.db").is_file() or (parent2 / "config.json").is_file():
            return str(parent2)
        return str(exe_dir)
    # src/booksort/core/paths.py -> parents[3] is repo root
    p = Path(__file__).resolve()
    if len(p.parents) >= 4 and (p.parents[3] / "pyproject.toml").is_file():
        return str(p.parents[3])
    cwd = Path.cwd().resolve()
    if (cwd / "config.json").is_file() or (cwd / "booksort_library.db").is_file():
        return str(cwd)
    return str(p.parents[min(3, len(p.parents) - 1)])


def resolve_bundle_dir() -> str:
    """Return read-only bundled assets directory (_MEIPASS when frozen, else project root)."""
    if getattr(sys, "frozen", False):
        return str(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return project_root()


def resolve_data_dir() -> str:
    """Return persistent writable data directory (BOOKSORT_DATA_DIR overrides default)."""
    env_dir = str(os.environ.get("BOOKSORT_DATA_DIR") or "").strip()
    if env_dir:
        return os.path.abspath(env_dir)
    cwd = Path.cwd().resolve()
    if (cwd / "booksort_library.db").is_file() or (cwd / "config.json").is_file():
        return str(cwd)
    return project_root()


def templates_dir() -> str:
    """Return web_templates directory path."""
    return os.path.join(resolve_bundle_dir(), "web_templates")
