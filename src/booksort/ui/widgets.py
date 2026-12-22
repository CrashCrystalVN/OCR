# -*- coding: utf-8 -*-
"""Shared lightweight CustomTkinter widget adapters."""

from __future__ import annotations


class _TextboxEntryAdapter:
    """Wrap CTkTextbox with the .get() / .delete(0, 'end') / .insert(0, txt) API of CTkEntry."""

    def __init__(self, textbox):
        self._tb = textbox
        self._entry = getattr(textbox, "_textbox", textbox)

    def get(self) -> str:
        return self._tb.get("1.0", "end-1c")

    def delete(self, first, last=None):
        f_idx = "1.0" if str(first) == "0" else first
        l_idx = "end" if (last is None or str(last) == "end") else last
        self._tb.delete(f_idx, l_idx)

    def insert(self, index, text: str):
        idx = "1.0" if str(index) == "0" else index
        self._tb.insert(idx, str(text or ""))
