#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Thin root launcher delegating to booksort.ui.launcher.main()."""

import os
import sys

_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
if os.path.isdir(_SRC) and _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from booksort.ui.launcher import main

if __name__ == "__main__":
    main()
