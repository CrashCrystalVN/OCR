# -*- coding: utf-8 -*-
"""UI redesign QA tests: theme tokens, WCAG AA contrast, layout/a11y invariants, and UI helpers."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import unittest

from booksort.library import db as ldb
from booksort.ui import log_formatter, theme
from booksort.ui.statistics_window import StatisticsWindow
from booksort.web import server_app as sa

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TPL_DIR = os.path.join(ROOT, "web_templates")


def _rel_luminance(hex_color: str) -> float:
    h = hex_color.strip().lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = _rel_luminance(fg_hex)
    l2 = _rel_luminance(bg_hex)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def _blend_rgba_over_hex(rgba_str: str, bg_hex: str) -> str:
    m = re.match(r"rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*([0-9.]+)\s*\)", rgba_str.strip())
    if not m:
        return rgba_str.strip()
    fr, fg, fb, alpha = int(m.group(1)), int(m.group(2)), int(m.group(3)), float(m.group(4))
    bh = bg_hex.strip().lstrip("#")
    br, bg_, bb = (int(bh[i : i + 2], 16) for i in (0, 2, 4))
    r = round(fr * alpha + br * (1.0 - alpha))
    g = round(fg * alpha + bg_ * (1.0 - alpha))
    b = round(fb * alpha + bb * (1.0 - alpha))
    return f"#{r:02x}{g:02x}{b:02x}"


def _parse_css_theme_blocks(css_text: str) -> tuple[dict[str, str], dict[str, str]]:
    light_m = re.search(r':root,\s*\[data-theme="light"\]\s*\{(.*?)\}', css_text, flags=re.S)
    dark_m = re.search(r'\[data-theme="dark"\]\s*\{(.*?)\}', css_text, flags=re.S)
    assert light_m and dark_m
    var_re = re.compile(r"(--nm-[a-z0-9-]+)\s*:\s*([^;]+);")
    light_vars = {k.strip(): v.strip() for k, v in var_re.findall(light_m.group(1))}
    dark_vars = dict(light_vars)
    dark_vars.update({k.strip(): v.strip() for k, v in var_re.findall(dark_m.group(1))})
    return light_vars, dark_vars


class TestThemeTokensAndContrast(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(TPL_DIR, "_theme_tokens.css"), "r", encoding="utf-8") as fh:
            self.tokens_css = fh.read()
        self.light, self.dark = _parse_css_theme_blocks(self.tokens_css)

    def test_all_four_web_templates_include_shared_theme_tokens(self):
        for name in ("index.html", "public.html", "judge.html", "statistics.html"):
            with open(os.path.join(TPL_DIR, name), "r", encoding="utf-8") as fh:
                src = fh.read()
            self.assertIn('{% include "_theme_tokens.css" %}', src, name)

    def test_light_and_dark_web_tokens_meet_wcag_aa(self):
        light_pairs = [
            ("--nm-text", "--nm-surface"),
            ("--nm-text-2", "--nm-surface"),
            ("--nm-muted", "--nm-surface"),
            ("--nm-muted", "--nm-surface-2"),
            ("--nm-primary", "--nm-surface"),
            ("--nm-primary", "--nm-primary-soft"),
            ("--nm-primary-soft-text", "--nm-primary-soft"),
            ("--nm-on-primary", "--nm-primary"),
            ("--nm-sky", "--nm-sky-soft"),
            ("--nm-green", "--nm-green-soft"),
            ("--nm-amber", "--nm-amber-soft"),
            ("--nm-red", "--nm-red-soft"),
            ("--nm-purple", "--nm-purple-soft"),
        ]
        for fg_k, bg_k in light_pairs:
            ratio = _contrast_ratio(self.light[fg_k], self.light[bg_k])
            self.assertGreaterEqual(ratio, 4.5, f"Light {fg_k} on {bg_k} failed AA: {ratio:.2f}:1")

        dark_surface = self.dark["--nm-surface"]
        dark_pairs = [
            ("--nm-text", "--nm-surface"),
            ("--nm-text-2", "--nm-surface"),
            ("--nm-muted", "--nm-surface"),
            ("--nm-muted", "--nm-surface-2"),
            ("--nm-primary", "--nm-surface"),
            ("--nm-primary", "--nm-primary-soft"),
            ("--nm-primary-soft-text", "--nm-primary-soft"),
            ("--nm-on-primary", "--nm-primary"),
            ("--nm-on-primary", "--nm-green"),
            ("--nm-on-primary", "--nm-red"),
            ("--nm-on-primary", "--nm-amber"),
            ("--nm-sky", "--nm-sky-soft"),
            ("--nm-green", "--nm-green-soft"),
            ("--nm-amber", "--nm-amber-soft"),
            ("--nm-red", "--nm-red-soft"),
            ("--nm-purple", "--nm-purple-soft"),
        ]
        for fg_k, bg_k in dark_pairs:
            bg_val = self.dark[bg_k]
            if bg_val.startswith("rgba("):
                bg_val = _blend_rgba_over_hex(bg_val, dark_surface)
            ratio = _contrast_ratio(self.dark[fg_k], bg_val)
            self.assertGreaterEqual(ratio, 4.5, f"Dark {fg_k} on {bg_k} failed AA: {ratio:.2f}:1")

    def test_desktop_theme_tokens_meet_wcag_aa(self):
        desktop_pairs = [
            (theme.C_TEXT, theme.C_BG),
            (theme.C_TEXT, theme.C_CARD),
            (theme.C_TEXT, theme.C_SURFACE),
            (theme.C_TEXT_2, theme.C_CARD),
            (theme.C_MUTED, theme.C_CARD),
            (theme.C_INK, theme.C_INDIGO),
            (theme.C_INK, theme.C_SKY),
            (theme.C_INK, theme.C_AMBER),
            (theme.C_INK, theme.C_EMERALD),
            (theme.C_INK, theme.C_ROSE),
            (theme.C_TEAL_TEXT, theme.C_TEAL_SOFT),
            (theme.C_TEXT, theme.C_BTN_SOFT),
            (theme.C_INDIGO, theme.C_TEAL_SEL),
            (theme.C_TEXT_2, theme.C_PANEL_DEEP),
        ]
        for fg, bg in desktop_pairs:
            ratio = _contrast_ratio(fg, bg)
            self.assertGreaterEqual(ratio, 4.5, f"Desktop {fg} on {bg} failed AA: {ratio:.2f}:1")


class TestWebTemplatePolishAndA11y(unittest.TestCase):
    def _read_tpl(self, name: str) -> str:
        with open(os.path.join(TPL_DIR, name), "r", encoding="utf-8") as fh:
            return fh.read()

    def test_index_timing_row_bin_preview_and_a11y(self):
        html = self._read_tpl("index.html")
        # Issue 1A & 1B: balanced timing grid & non-wrapping bin preview header
        self.assertIn(".mode-timing-row", html)
        self.assertIn(".bin-preview-head", html)
        self.assertIn(".bin-preview-label", html)
        self.assertIn("white-space: nowrap;", html)
        self.assertIn("text-overflow: ellipsis;", html)
        # Accessibility on tabs, nav, KPIs, and lightbox
        self.assertIn('role="tab"', html)
        self.assertIn('aria-selected="true"', html)
        self.assertIn('aria-current="page"', html)
        self.assertIn('role="tabpanel"', html)
        self.assertIn('id="img-modal" role="dialog" aria-modal="true"', html)
        self.assertIn(".rfid-modal-grid", html)
        self.assertIn("@media (max-width: 420px)", html)
        # Skip hidden chart rendering when #more-charts-box is collapsed
        self.assertIn("if (!moreBox || !moreBox.open) return;", html)

    def test_public_subject_bar_wraps_and_dark_mode_badges_use_on_primary(self):
        html = self._read_tpl("public.html")
        sb_m = re.search(r"\.subject-bar\s*\{([^}]*)\}", html)
        self.assertIsNotNone(sb_m)
        self.assertIn("flex-wrap: wrap", sb_m.group(1))
        self.assertNotIn("overflow-x: auto", sb_m.group(1))
        # Dark-mode WCAG contrast fixes
        self.assertIn(".grade-pill.avail-on { background: var(--success); border-color: var(--success); color: var(--nm-on-primary);", html)
        self.assertIn(".avail-badge.ok { background: var(--success); color: var(--nm-on-primary);", html)
        self.assertIn(".avail-badge.out { background: var(--danger); color: var(--nm-on-primary);", html)
        self.assertIn(".dym-chip:hover { background: var(--accent); color: var(--nm-on-primary);", html)
        # Keyboard and ARIA support
        self.assertIn('tabindex="0" role="button"', html)
        self.assertIn('aria-pressed="true"', html)
        # Stale cover hydration guard across re-sort / re-filter
        self.assertIn("let _bookGridRenderSeq = 0;", html)
        self.assertIn("if (myRenderSeq !== _bookGridRenderSeq) return;", html)

    def test_judge_contrast_m6_theme_and_progressbar_a11y(self):
        html = self._read_tpl("judge.html")
        self.assertIn(".filter-btn.active { background: var(--indigo); border-color: var(--indigo); color: var(--nm-on-primary);", html)
        self.assertIn(".m6-panel", html)
        self.assertNotIn("rgba(15,23,42,.55)", html)
        self.assertIn('role="progressbar"', html)
        self.assertIn('aria-valuenow="0"', html)
        self.assertIn('role="group" aria-label="Lọc nhật ký hoạt động"', html)
        self.assertIn("repeat(auto-fit, minmax(170px, 1fr))", html)

    def test_statistics_theme_support_and_kpi_grid(self):
        html = self._read_tpl("statistics.html")
        self.assertIn('[data-theme="dark"]', html)
        self.assertIn('id="btn-theme"', html)
        self.assertIn("--ok: var(--nm-green);", html)
        self.assertIn("--warn: var(--nm-amber);", html)
        self.assertIn("--danger: var(--nm-red);", html)
        self.assertIn("grid-template-columns: repeat(5, minmax(0, 1fr))", html)

    def test_no_decorative_emojis_in_templates_or_theme(self):
        deco_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u2300-\u23FF\u25A0-\u25FF\u2B00-\u2BFF\uFE0F\u200D]")
        for name in ("index.html", "public.html", "judge.html", "statistics.html"):
            src = self._read_tpl(name)
            bad = [ch for ch in deco_re.findall(src) if ch != "✕"]
            self.assertEqual(bad, [], f"Decorative emoji found in {name}: {bad}")
            if name != "statistics.html":
                self.assertNotIn("<svg", src.lower(), f"Unexpected <svg> in {name}")


class TestPagesBlueprintAndUiHelpers(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="booksort_ui_qa_")
        self.db = ldb.LibraryDB(base_dir=self.tmp_dir)
        self.app = sa.create_app(db=self.db)
        self.client = self.app.test_client()

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_all_four_routes_render_inlined_midnight_navy_tokens(self):
        for path in ("/admin", "/public", "/judge", "/statistics"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200, path)
            body = resp.get_data(as_text=True)
            self.assertIn("--nm-navy-900:", body, path)
            self.assertIn("--nm-mint-400:", body, path)
            self.assertNotIn('{% include "_theme_tokens.css" %}', body, path)

    def test_log_formatter_friendly_entry_edge_cases(self):
        e_scan = log_formatter.format_friendly_log_entry("ai", "10:00:00  [AI] Toán 10 -> 1R (Fast-Rule, 120ms)")
        self.assertEqual(e_scan["ts"], "10:00:00")
        self.assertIn("title", e_scan)
        self.assertIn("pill_bg", e_scan)

        e_empty = log_formatter.format_friendly_log_entry("esp", "")
        self.assertIsInstance(e_empty, dict)
        self.assertEqual(e_empty["source"], "esp")

    def test_statistics_window_safe_cover_path_blocks_traversal(self):
        scans_dir = os.path.join(self.tmp_dir, "scans")
        os.makedirs(scans_dir, exist_ok=True)
        valid_img = os.path.join(scans_dir, "ok.jpg")
        outside_img = os.path.join(self.tmp_dir, "secret.jpg")
        for p in (valid_img, outside_img):
            with open(p, "wb") as fh:
                fh.write(b"JPG")

        win = StatisticsWindow.__new__(StatisticsWindow)
        win.scans_dir = os.path.realpath(scans_dir)
        self.assertEqual(win._safe_cover_path("ok.jpg"), os.path.realpath(valid_img))
        self.assertIsNone(win._safe_cover_path("../secret.jpg"))
        self.assertIsNone(win._safe_cover_path(outside_img))
        self.assertIsNone(win._safe_cover_path(""))


if __name__ == "__main__":
    unittest.main()
