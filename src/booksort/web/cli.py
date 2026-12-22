# -*- coding: utf-8 -*-
"""CLI entrypoint for BookSort AI Web Server (`booksort-web`)."""

from __future__ import annotations

from booksort.web.server_app import main

__all__ = ["main"]

if __name__ == "__main__":
    main()
