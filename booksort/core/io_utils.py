# -*- coding: utf-8 -*-
"""Tiện ích ghi tệp nguyên tử (atomic) an toàn trên Windows."""

import json
import os
import threading
import time
import logging

_LOG = logging.getLogger(__name__)


def atomic_write_json(
    path: str,
    data,
    *,
    indent=None,
    separators=None,
    ensure_ascii: bool = False,
    create_parent: bool = True,
    retries: int = 3,
) -> bool:
    """
    Ghi JSON nguyên tử qua tệp tạm riêng cho từng tiến trình/luồng rồi os.replace().
    Nếu create_parent=False và thư mục cha không tồn tại, trả về False êm ái.
    """
    abs_path = os.path.abspath(str(path))
    parent = os.path.dirname(abs_path)
    if parent:
        if not os.path.isdir(parent):
            if not create_parent:
                return False
            os.makedirs(parent, exist_ok=True)

    tmp_path = f"{abs_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    dump_kwargs = {"ensure_ascii": ensure_ascii}
    if indent is not None:
        dump_kwargs["indent"] = indent
    if separators is not None:
        dump_kwargs["separators"] = separators

    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, **dump_kwargs)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                _LOG.debug("Bỏ qua lỗi (%s:46)", __name__, exc_info=True)

        attempts = max(1, int(retries))
        for attempt in range(attempts):
            try:
                os.replace(tmp_path, abs_path)
                return True
            except PermissionError:
                if attempt + 1 >= attempts:
                    raise
                time.sleep(0.03 * (attempt + 1))
        return True
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                _LOG.debug("Bỏ qua lỗi (%s:63)", __name__, exc_info=True)
