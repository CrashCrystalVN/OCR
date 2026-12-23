# -*- coding: utf-8 -*-
"""Comprehensive regression and coverage tests for core OCR, Vision, and Library audit fixes."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import threading
import time
import types
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
import pytest


def _make_textured_cover(seed: int = 42, h: int = 320, w: int = 240, channels: int = 3) -> np.ndarray:
    """Create a deterministic high-texture synthetic book cover with rich ORB features."""
    rng = np.random.default_rng(seed)
    img = rng.integers(30, 225, size=(h, w, 3), dtype=np.uint8)
    cv2.rectangle(img, (15, 15), (w - 15, h - 15), (20, 40, 200), 4)
    cv2.circle(img, (w // 2, h // 2), 48, (240, 200, 30), -1)
    cv2.circle(img, (w // 3, h // 3), 24, (30, 180, 90), 3)
    cv2.line(img, (20, 80), (w - 20, h - 60), (255, 255, 255), 3)
    cv2.putText(img, f"TOAN {10 + (seed % 3)}", (28, 70), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (10, 10, 10), 3)
    cv2.putText(img, "KNTT", (40, h - 40), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)
    for k in range(18):
        x = int((k * 37 + seed * 13) % (w - 40)) + 20
        y = int((k * 53 + seed * 19) % (h - 40)) + 20
        cv2.rectangle(img, (x, y), (x + 12, y + 12), ((k * 41) % 255, (k * 73) % 255, 200), -1)
    if channels == 4:
        alpha = np.full((h, w, 1), 255, dtype=np.uint8)
        return np.concatenate([img, alpha], axis=2)
    if channels == 1:
        return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return img


# ============================================================================
# 1. CodeQL Security Regression Tests (Alerts #7-#21)
# ============================================================================
class TestCodeQLFixesCore:
    """Verify all 15 CodeQL alerts (#7-#21) are fixed with linear-time parsing & log sanitization."""

    def test_parse_cip_text_valid_and_redos_resistant(self):
        from booksort.library import digitization as ld

        sample = (
            "ISBN: 978-604-0-31896-1\n"
            "176 tr. ; 17 x 24 cm\n"
            "H. : NXB Giáo dục Việt Nam, 2024\n"
            "In năm: 2024\n"
            "DDC: 510.712\n"
            "Tác giả: Hà Huy Khoái\n"
        )
        parsed = ld.parse_cip_text(sample)
        assert parsed["isbn"] == "9786040318961"
        assert parsed["page_count"] == "176"
        assert parsed["size_cm"] == "17 x 24"
        assert parsed["publish_year"] == "2024"
        assert parsed["ddc"] == "510.712"
        assert parsed["author"] == "Hà Huy Khoái"

        # Polynomial ReDoS stress payloads for alerts #7, #8, #9, #10
        evil = (
            "ISBN" + " " * 25000 + "!\n"
            + "17" + " " * 25000 + "cm\n"
            + "In năm" + " " * 25000 + "!\n"
            + "DDC" + " " * 25000 + "!\n"
        )
        t0 = time.perf_counter()
        res = ld.parse_cip_text(evil)
        dt = time.perf_counter() - t0
        assert isinstance(res, dict)
        assert dt < 0.5, f"parse_cip_text took {dt:.3f}s on ReDoS payload"

    def test_strip_trailing_cm_and_log_sanitization(self, caplog):
        from booksort.library import digitization as ld

        # Alerts #11, #12
        assert ld._strip_trailing_cm("17 x 24 cm ") == "17 x 24"
        assert ld._strip_trailing_cm("24CM") == "24"
        assert ld._strip_trailing_cm("19 x 26.5") == "19 x 26.5"
        t0 = time.perf_counter()
        assert ld._strip_trailing_cm(" " * 30000 + "x") == "x"
        assert (time.perf_counter() - t0) < 0.1

        # Alert #21: log injection neutralization
        assert "\r" not in ld._sanitize_log_value("Toán 10\r\n[FAKE] injected")
        assert "\n" not in ld._sanitize_log_value("Line1\nLine2")
        with caplog.at_level(logging.INFO, logger="booksort.library.digitization"):
            ld.digitize_book_image(
                img_bgr=None,
                ocr_text="Toán 10\r\nFORGED_LOG_ENTRY",
            )
        slims_logs = [r.getMessage() for r in caplog.records if "[SLiMS]" in r.getMessage()]
        assert slims_logs
        for msg in slims_logs:
            assert "\r" not in msg
            assert "\n" not in msg

    def test_slims_exporter_parse_title_components_valid_and_redos(self):
        from booksort.library import slims_exporter as sx

        p1 = sx.parse_title_components("Tiếng Anh 10 - Global Success - Sách học sinh (Kết nối tri thức)")
        assert p1["title"] == "Tiếng Anh 10"
        assert p1["series"] == "Kết nối tri thức với cuộc sống"
        assert "Sách học sinh" in p1["subtitle"]

        p1b = sx.parse_title_components("Tiếng Anh 10 - Global Success - Tập 1")
        assert p1b["title"] == "Tiếng Anh 10"
        assert p1b["series"] == "Global Success"

        p2 = sx.parse_title_components("Toán 10, tập 2 - Chuyên đề học tập (Cánh Diều)")
        assert p2["title"] == "Toán 10"
        assert p2["volume"] == "Tập 2"
        assert p2["volume_name"] == "Chuyên đề học tập"
        assert p2["series"] == "Cánh Diều"

        # Alerts #14, #15, #16, #17 ReDoS stress
        t0 = time.perf_counter()
        r_parens = sx.parse_title_components("(" * 30000 + "x")
        r_spaces = sx.parse_title_components("Toán" + " " * 30000 + "tập" + " " * 30000 + "x")
        dt = time.perf_counter() - t0
        assert isinstance(r_parens, dict) and isinstance(r_spaces, dict)
        assert dt < 0.5, f"parse_title_components took {dt:.3f}s"

    def test_slims_fast_extract_and_web_enrich_redos_resistant(self):
        from booksort.vision import slims_fast_extract as sfe
        from booksort.vision import slims_web_enrich as swe

        # Alert #13
        assert sfe._YEAR_LABELED_RE.search("Năm XB: 2024").group(1) == "2024"
        t0 = time.perf_counter()
        assert sfe._YEAR_LABELED_RE.search("nămxb" + " " * 30000 + "!") is None
        assert sfe._strip_parens_linear("(" * 30000 + "Author") == "(" * 30000 + "Author"
        assert sfe._strip_parens_linear("Nguyễn Văn A (Chủ biên)") == "Nguyễn Văn A "
        assert (time.perf_counter() - t0) < 0.5

        # Alerts #18, #19, #20
        assert swe._strip_parentheticals("Toán 10 (Kết nối tri thức)") == "Toán 10  "
        assert swe._compact_digit_separators("ISBN: 978-604-0 31896-1 | ok") == "ISBN: 9786040318961 | ok"
        t1 = time.perf_counter()
        assert swe._strip_parentheticals("(" * 30000) == "(" * 30000
        comp = swe._compact_digit_separators("1" + "\t" * 30000 + "a")
        assert comp == "1" + "\t" * 30000 + "a"
        assert (time.perf_counter() - t1) < 0.5


# ============================================================================
# 2. Library Condition Compare, DB, and DKCB Repo Bug Fixes & Coverage
# ============================================================================
class TestLibraryCoreAudit:
    def test_condition_compare_bgra_grayscale_and_full_flow(self, tmp_path):
        from booksort.library import condition_compare as cc

        cov_bgr = _make_textured_cover(seed=10, channels=3)
        cov_bgra = _make_textured_cover(seed=10, channels=4)
        cov_gray = _make_textured_cover(seed=10, channels=1)

        # Bug fix: BGRA and grayscale pHash match BGR pHash
        h_bgr = cc.compute_cover_phash_from_array(cov_bgr)
        h_bgra = cc.compute_cover_phash_from_array(cov_bgra)
        h_gray = cc.compute_cover_phash_from_array(cov_gray)
        assert len(h_bgr) == 16
        assert h_bgr == h_bgra == h_gray
        assert cc.phash_distance(h_bgr, h_bgra) == 0
        assert cc.phash_distance("zzzz", h_bgr) == 64
        assert cc.compute_cover_phash_from_array(None) == ""
        assert cc.compute_cover_phash(str(tmp_path / "missing.jpg")) == ""

        # Bug fix: detect_fog_or_blur handles 2D grayscale & 4-channel BGRA without crashing
        q_gray = cc.detect_fog_or_blur(cov_gray)
        q_bgra = cc.detect_fog_or_blur(cov_bgra)
        assert q_gray["sharpness"] > 0 and q_bgra["sharpness"] > 0
        assert cc.detect_fog_or_blur(None)["sharpness"] == 0.0

        # Foggy low-contrast image triggers fog_warning
        foggy = np.full((360, 480, 3), 190, dtype=np.uint8)
        q_fog = cc.detect_fog_or_blur(foggy)
        assert q_fog["fog_warning"] is True and q_fog["message"]

        # _is_valid_homography edge cases
        assert cc._is_valid_homography(None, 200, 200) is False
        assert cc._is_valid_homography(np.eye(3, dtype=np.float32), 200, 200) is True
        bad_h = np.diag([10.0, 10.0, 1.0]).astype(np.float32)
        assert cc._is_valid_homography(bad_h, 200, 200) is False
        nan_h = np.full((3, 3), np.nan, dtype=np.float32)
        assert cc._is_valid_homography(nan_h, 200, 200) is False

        # compare_book_condition missing files + damaged return comparison
        before_p = str(tmp_path / "before.jpg")
        after_p = str(tmp_path / "after.jpg")
        out_p = str(tmp_path / "cmp.jpg")
        assert cc.compare_book_condition(before_p, after_p)["ok"] is False
        assert cc._imwrite_unicode(before_p, cov_bgr) is True
        assert cc.compare_book_condition(before_p, after_p)["ok"] is False

        damaged = cov_bgr.copy()
        cv2.rectangle(damaged, (60, 100), (180, 210), (255, 255, 255), -1)
        assert cc._imwrite_unicode(after_p, damaged) is True
        res = cc.compare_book_condition(before_p, after_p, out_compare_path=out_p)
        assert res["ok"] is True
        assert os.path.isfile(out_p)
        assert res["damage_score"] > 0

    def test_db_dead_conn_cleanup_nested_savepoints_and_backup(self, tmp_path):
        from booksort.library.db import LibraryDB

        db_path = str(tmp_path / "lib.db")
        db = LibraryDB(db_path=db_path, base_dir=str(tmp_path))
        try:
            # Force dead connection in thread-local and verify _connect cleans _conns without leak
            conn1 = db._connect()
            conn1.close()
            conn2 = db._connect()
            assert conn2 is not conn1
            assert conn1 not in db._conns
            assert conn2 in db._conns

            # Multi-level nested savepoint rollback preserves outer tx
            with db.transaction() as c_out:
                c_out.execute(
                    "INSERT INTO system_events(created_at, level, category, code, message) VALUES ('2026-01-01', 'INFO', 'DB', 'OUT', 'outer')"
                )
                with pytest.raises(RuntimeError):
                    with db.transaction() as c_mid:
                        c_mid.execute(
                            "INSERT INTO system_events(created_at, level, category, code, message) VALUES ('2026-01-01', 'INFO', 'DB', 'MID', 'mid')"
                        )
                        with db.transaction() as c_in:
                            c_in.execute(
                                "INSERT INTO system_events(created_at, level, category, code, message) VALUES ('2026-01-01', 'INFO', 'DB', 'IN', 'in')"
                            )
                            raise RuntimeError("abort inner")
            events = db.list_events(limit=10)
            codes = {e["code"] for e in events}
            assert "OUT" in codes and "MID" not in codes and "IN" not in codes

            # Backup + list_backups + release_thread_connection
            bk = db.backup_database(backups_dir=str(tmp_path / "bks"))
            assert os.path.isfile(bk["path"]) and bk["size_bytes"] > 0
            listed = db.list_backups(backups_dir=str(tmp_path / "bks"))
            assert len(listed) == 1 and listed[0]["filename"] == bk["filename"]
            assert db.list_backups(backups_dir=str(tmp_path / "nonexistent")) == []

            db.release_thread_connection()
            assert getattr(db._local, "conn", None) is None
        finally:
            db.close()

    def test_dkcb_repo_external_sources_and_allocation_edges(self, tmp_path):
        from booksort.library.db import LibraryDB

        # Seed external dkcb_sequence.sqlite (with prefix column) + slims_batch_state.json
        seq_db = tmp_path / "dkcb_sequence.sqlite"
        sc = sqlite3.connect(str(seq_db))
        sc.execute("CREATE TABLE dkcb_seq (name TEXT PRIMARY KEY, next_seq INTEGER NOT NULL, prefix TEXT)")
        sc.execute("INSERT INTO dkcb_seq(name, next_seq, prefix) VALUES ('dkcb', 15, 'TK')")
        sc.commit()
        sc.close()

        state_json = tmp_path / "slims_batch_state.json"
        state_json.write_text(
            json.dumps({"next_dkcb_seq": 20, "dkcb_prefix": "SG", "dkcb_settings_rev": 2, "header": {}}),
            encoding="utf-8",
        )

        db = LibraryDB(db_path=str(tmp_path / "lib.db"), base_dir=str(tmp_path))
        try:
            ext = db._read_external_dkcb_sources()
            assert ext["sqlite_seq"] == 15 and ext["sqlite_prefix"] == "TK"
            assert ext["json_seq"] == 20 and ext["json_prefix"] == "SG" and ext["json_rev"] == 2

            # set_dkcb_sequence updates seq & mirrors back to external files
            upd = db.set_dkcb_sequence(next_seq=25, prefix="gk", digit_width=5)
            assert upd == {"next_seq": 25, "prefix": "GK", "digit_width": 5}
            mirrored = json.loads(state_json.read_text(encoding="utf-8"))
            assert mirrored["next_dkcb_seq"] == 25 and mirrored["dkcb_prefix"] == "GK"

            # Insert NULL-owner slot GK00025 (claimed by create_book) + occupied GK00027 to test skip & reuse
            with db.transaction(immediate=True) as conn:
                conn.execute("INSERT INTO dkcb_registry(dkcb, book_id, created_at) VALUES ('GK00025', NULL, '2026-01-01')")
                b = db.create_book({"title": "Sách Mẫu", "total_copies": 1, "available_copies": 1}, conn=conn)
                conn.execute("INSERT INTO dkcb_registry(dkcb, book_id, created_at) VALUES ('GK00027', ?, '2026-01-01')", (b["id"],))

            # Non-contiguous allocation skips GK00027
            alloc = db.allocate_free_dkcb_range(copy_count=2, prefix="GK", digit_width=5)
            assert alloc["dkcb_list"] == ["GK00026", "GK00028"]
            assert "00026" in alloc["dkcb_range"] and "00028" in alloc["dkcb_range"]

            # Custom non-main prefix allocation doesn't bump main seq
            alloc_alt = db.allocate_free_dkcb_range(copy_count=2, prefix="TK", digit_width=5)
            assert alloc_alt["dkcb_prefix"] == "TK"
            assert alloc_alt["dkcb_list"] == ["TK00001", "TK00002"]

            # batch_mgr raising error falls back cleanly
            class _BadMgr:
                def get_state(self):
                    raise RuntimeError("boom")

            alloc_fb = db.allocate_free_dkcb_range(batch_mgr=_BadMgr(), copy_count=1)
            assert alloc_fb["dkcb_first"].startswith("GK")
        finally:
            db.close()


# ============================================================================
# 3. OCR Package Coverage & Bug Fixes (cover_bank, learn_store, inventory)
# ============================================================================
class TestOcrCoreAudit:
    def test_visual_cover_bank_match_sqlite_manifest_and_fusion(self, tmp_path):
        from booksort.ocr import cover_bank as cb_mod

        # Bug fix: clamping max_items/max_per_title >= 1 avoids IndexError
        bank = cb_mod.VisualCoverBank(max_items=0, max_per_title=0)
        assert bank.max_items == 1 and bank.max_per_title == 1

        bank = cb_mod.VisualCoverBank(max_items=10, max_per_title=2)
        cov1 = _make_textured_cover(seed=7, h=280, w=200, channels=3)
        cov1_gray = _make_textured_cover(seed=7, h=280, w=200, channels=1)
        cov1_bgra = _make_textured_cover(seed=7, h=280, w=200, channels=4)

        assert bank.compute_fingerprint(cov1) is not None
        assert bank.compute_fingerprint(cov1_gray) is not None
        assert bank.compute_fingerprint(cov1_bgra) is not None
        assert bank.compute_fingerprint(None) is None
        assert bank.add_cover(cov1, "sách") is False  # generic rejected
        assert bank.add_cover(cov1, "Toán 10 Kết nối tri thức", conf=0.95, scan_path="c1.jpg") is True
        assert len(bank) == 1

        # Exact + 180-degree rotated match
        hit = bank.match(cov1, min_inliers=12, min_cos=0.65)
        assert hit is not None and "Toán 10" in hit["title"]
        hit_rot = bank.match(cv2.rotate(cov1, cv2.ROTATE_180), min_inliers=12, min_cos=0.65)
        assert hit_rot is not None and hit_rot["rotated_180"] is True
        assert bank.match(np.zeros((50, 50, 3), dtype=np.uint8)) is None

        # load_from_seed_manifest
        img_p = tmp_path / "seed_covers" / "toan11.jpg"
        img_p.parent.mkdir(parents=True, exist_ok=True)
        cov2 = _make_textured_cover(seed=21, h=280, w=200)
        cv2.imwrite(str(img_p), cov2)
        manifest = img_p.parent / "manifest.json"
        manifest.write_text(
            json.dumps([{"clean_title": "Toán 11 Kết nối tri thức", "path": "seed_covers/toan11.jpg"}]),
            encoding="utf-8",
        )
        bank2 = cb_mod.VisualCoverBank()
        assert bank2.load_from_seed_manifest(str(manifest), base_dir=str(tmp_path)) == 1
        assert bank2.load_from_seed_manifest(str(tmp_path / "missing.json")) == 0

        # load_from_sqlite (both books and scans tables)
        sq_p = tmp_path / "covers.db"
        con = sqlite3.connect(str(sq_p))
        con.execute("CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, cover_image TEXT)")
        con.execute("CREATE TABLE scans (id INTEGER PRIMARY KEY, ocr_text TEXT, image_path TEXT, ocr_conf REAL, bin TEXT, scanned_at TEXT)")
        con.execute("INSERT INTO books VALUES (1, 'Vật lí 11 Kết nối tri thức', ?)", (str(img_p),))
        con.execute("INSERT INTO scans VALUES (1, 'Hóa học 12 Kết nối tri thức', ?, 0.96, 'PASS', '2026-01-01')", (str(img_p),))
        con.commit()
        con.close()
        bank3 = cb_mod.VisualCoverBank()
        loaded = bank3.load_from_sqlite(str(sq_p), base_dir=str(tmp_path), before_ts="2026-12-31")
        assert loaded >= 1

        # fuse_ocr_and_visual_cover
        t, c, used = cb_mod.fuse_ocr_and_visual_cover("", 0.0, {"title": "Toán 10", "conf": 0.9}, mode_key="mode1")
        assert used is True and t == "Toán 10" and c >= 0.9
        # Subject conflict blocks fusion
        t_c, _, used_c = cb_mod.fuse_ocr_and_visual_cover("Vật lí", 0.7, {"title": "Hóa học 10", "conf": 0.9}, mode_key="mode1")
        assert used_c is False and t_c == "Vật lí"
        # Grade conflict blocks fusion
        _, _, used_g = cb_mod.fuse_ocr_and_visual_cover("Toán 10", 0.7, {"title": "Toán 11", "conf": 0.9}, mode_key="mode1")
        assert used_g is False

    def test_cover_cnn_classifier_mocked_modes(self, tmp_path):
        from booksort.ocr.cover_bank import CoverCNNClassifier

        clf = CoverCNNClassifier(weights_path=str(tmp_path / "missing.pth"))
        assert clf.warmup() is False
        assert clf.predict(_make_textured_cover(), mode_key="mode1") is None
        assert clf.predict(_make_textured_cover(), mode_key="mode3") is None

        # Inject fake torch & model to verify predict branches (mode1, mode2, mode5)
        class _FakeTensor:
            def __init__(self, arr):
                self._a = np.asarray(arr, dtype=np.float32)

            def unsqueeze(self, axis):
                return _FakeTensor(np.expand_dims(self._a, axis))

            def to(self, _dev):
                return self

            def argmax(self):
                return _FakeTensor(np.argmax(self._a))

            def item(self):
                return float(self._a) if self._a.ndim == 0 else float(self._a.flat[0])

            def __getitem__(self, idx):
                return _FakeTensor(self._a[idx])

        class _FakeTorch:
            float32 = np.float32

            @staticmethod
            def zeros(shape, dtype=None, device=None):
                return _FakeTensor(np.zeros(shape, dtype=np.float32))

            @staticmethod
            def from_numpy(arr):
                return _FakeTensor(arr)

            @staticmethod
            def softmax(t, dim=1):
                ex = np.exp(t._a - np.max(t._a, axis=dim, keepdims=True))
                return _FakeTensor(ex / np.sum(ex, axis=dim, keepdims=True))

            class inference_mode:
                def __enter__(self):
                    return None

                def __exit__(self, *args):
                    return False

        def _fake_model(_x):
            og = _FakeTensor([[10.0, 0.0, 0.0, 0.0]])  # grade 10 -> 1R
            om = _FakeTensor([[0.0, 10.0, 0.0]])  # group -> 2R Xã hội
            osb = np.zeros((1, len(CoverCNNClassifier._SUBJECT_LABELS)), dtype=np.float32)
            osb[0, 0] = 10.0  # first subject
            return og, om, _FakeTensor(osb)

        clf._torch = _FakeTorch()
        clf._device = "cpu"
        clf._model = _fake_model
        clf._has_subject_head = True
        assert clf.warmup() is True

        cov = _make_textured_cover(seed=5, h=220, w=200)
        r1 = clf.predict(cov, mode_key="mode1", min_conf=0.8, pre_cropped=True)
        assert r1 and r1["bin"] == "1R" and r1["grade"] == "10"
        r2 = clf.predict(cov, mode_key="mode2", min_conf=0.8, pre_cropped=True)
        assert r2 and r2["bin"] == "2R"
        r5 = clf.predict(cov, mode_key="mode5", min_conf=0.8, pre_cropped=True)
        assert r5 and r5["bin"] in ("1R", "2R", "PASS", "REJECT")

    def test_learn_store_malformed_corrupt_and_large_save(self, tmp_path):
        from booksort.ocr.learn_store import LearnStore, MLClassifier

        # Corrupt JSON rotates to .bak
        corrupt = tmp_path / "learned_corrupt.json"
        corrupt.write_text("{not valid json", encoding="utf-8")
        st_bad = LearnStore(str(corrupt))
        assert len(st_bad) == 0
        assert (tmp_path / "learned_corrupt.json.bak").is_file()

        # Malformed record missing "bin" does not crash load/lookup/samples
        lp = tmp_path / "learned.json"
        lp.write_text(
            json.dumps({
                "known": {
                    "mode1::badrec": {"text": "Bad Rec", "src": "user"},
                    "mode1::legacybook10": {"text": "Legacy Book 10", "cat": "LOP10", "src": "user"},
                    "mode1::legacybook11": {"text": "Legacy Book 11", "bin": "LOP11", "src": "user"},
                }
            }),
            encoding="utf-8",
        )
        st = LearnStore(str(lp))
        assert st.lookup("Legacy Book 10", mode_key="mode1") == ("1R", 1.0)
        assert st.lookup("Legacy Book 11", mode_key="mode1") == ("2R", 1.0)
        assert len(st.samples(src="user", mode_key="mode1")) == 2

        # Retract user pattern
        st.retract_user_pattern("Legacy Book 10", "1R", "mode1")
        assert st.lookup("Legacy Book 10", mode_key="mode1") is None

        # >200 entries triggers compact atomic_write_json without leaving .tmp behind
        for idx in range(205):
            st.known[f"mode1::sachmau{idx:04d}"] = {"bin": "1R" if idx % 2 == 0 else "2R", "text": f"Sách mẫu {idx:04d}", "src": "user", "mode": "mode1"}
        st._save()
        assert not (tmp_path / "learned.json.tmp").exists()
        st_reload = LearnStore(str(lp))
        assert len(st_reload) >= 205

        # MLClassifier train + predict
        ml = MLClassifier()
        if ml.available:
            samples = [
                ("Toán 10 đại số", "1R", "user"),
                ("Vật lí 10 cơ học", "1R", "user"),
                ("Hóa học 10 vô cơ", "1R", "user"),
                ("Sinh học 10 tế bào", "1R", "user"),
                ("Ngữ văn 11 văn học", "2R", "user"),
                ("Lịch sử 11 thế giới", "2R", "user"),
                ("Địa lí 11 tự nhiên", "2R", "user"),
                ("Tiếng Anh 11 global", "2R", "user"),
            ]
            assert ml.train(samples) is True
            pred = ml.predict("Toán 10 nâng cao")
            assert pred is not None and pred[0] in ("1R", "2R")

    def test_inventory_manager_clamp_reload_and_csv(self, tmp_path):
        from booksort.ocr.inventory import InventoryManager

        inv_p = tmp_path / "inventory.json"
        inv_p.write_text(json.dumps({"Toán": {"10": -5, "11": 3}}), encoding="utf-8")
        mgr = InventoryManager(str(inv_p))
        snap = mgr.snapshot()
        assert snap["Toán"]["10"] == 0 and snap["Toán"]["11"] == 3

        mgr.add("toan hoc", "Lớp 12", 2)
        mgr.set_val("Ngữ Văn", "10", 4)
        assert mgr.snapshot()["Toán"]["12"] == 2
        assert mgr.snapshot()["Ngữ Văn"]["10"] == 4

        csv_out = tmp_path / "inv.csv"
        assert mgr.export_csv(str(csv_out)) is True
        assert "TỔNG CỘNG" in csv_out.read_text(encoding="utf-8-sig")

        mgr.reset()
        assert mgr.snapshot()["Toán"]["12"] == 0


# ============================================================================
# 4. Vision Modules Coverage & Bug Fixes (cloud_client, cover_index,
#    gemini_models, local_models, slims_bg_worker, slims_web_enrich)
# ============================================================================
class TestVisionCoreAudit:
    def test_cloud_vision_client_full_lifecycle(self):
        from booksort.core.circuit_breaker import CloudCircuitBreaker
        from booksort.vision.cloud_client import CloudVisionClient

        called = []
        cb = CloudCircuitBreaker(failure_threshold=2, cooldown_sec=60.0)
        cli = CloudVisionClient(
            provider="openrouter",
            api_key="test-key",
            model="test-model",
            circuit_breaker=cb,
            prewarm_fn=lambda k, m: called.append((k, m)),
            classify_fn=lambda f, **kw: {"ok": True, "bin": "1R", "title": "Toán 10"},
        )
        assert cli.prewarm() is True and called == [("test-key", "test-model")]
        res = cli.classify(np.zeros((20, 20, 3), dtype=np.uint8))
        assert res["ok"] is True and res["tier_hit"] == "T2_CLOUD" and res["t2_ms"] >= 0
        assert cli.status()["has_key"] is True

        # Prewarm failure returns False cleanly
        cli_bad_pw = CloudVisionClient(prewarm_fn=lambda k, m: (_ for _ in ()).throw(RuntimeError("net")))
        assert cli_bad_pw.prewarm() is False

        # Classify exceptions trip circuit breaker
        cli_err = CloudVisionClient(
            circuit_breaker=CloudCircuitBreaker(failure_threshold=1, cooldown_sec=60.0),
            classify_fn=lambda f, **kw: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        r_err = cli_err.classify(np.zeros((20, 20, 3), dtype=np.uint8))
        assert r_err["ok"] is False and "boom" in r_err["error"]
        r_open = cli_err.classify(np.zeros((20, 20, 3), dtype=np.uint8))
        assert r_open["ok"] is False and r_open["error"] == "circuit_open"

    def test_local_cover_index_bgra_manifest_and_match(self, tmp_path):
        from booksort.vision import cover_index as ci

        idx = ci.LocalCoverIndex()
        assert len(idx) == 0
        assert idx.add_entry(None, {"title": "empty"}) is False

        cov = _make_textured_cover(seed=99, h=420, w=300, channels=3)
        cov_bgra = _make_textured_cover(seed=99, h=420, w=300, channels=4)
        assert idx.add_entry(cov_bgra, {"title": "Vật lí 10"}) is True
        assert len(idx) == 1

        hit = idx.match(cov, max_hamming=12, min_inliers=10)
        assert hit is not None and hit["title"] == "Vật lí 10" and hit["inliers"] >= 10
        assert idx.match(_make_textured_cover(seed=333, h=420, w=300), max_hamming=2) is None

        # Manifest loading (valid + corrupt + non-list)
        sc_dir = tmp_path / "seed_covers"
        sc_dir.mkdir()
        img_f = sc_dir / "book.jpg"
        cv2.imwrite(str(img_f), cov)
        (sc_dir / "manifest.json").write_text(
            json.dumps([{"clean_title": "Hóa học 10", "path": "seed_covers/book.jpg", "grade_name": "Lớp 10"}]),
            encoding="utf-8",
        )
        idx2 = ci.LocalCoverIndex()
        assert idx2.load_from_manifest(tmp_path) == 1
        (sc_dir / "manifest.json").write_text("{bad json", encoding="utf-8")
        assert idx2.load_from_manifest(tmp_path) == 0
        (sc_dir / "manifest.json").write_text('{"not": "a list"}', encoding="utf-8")
        assert idx2.load_from_manifest(tmp_path) == 0

    def test_gemini_models_list_and_probe(self):
        from booksort.vision import gemini_models as gm
        import requests

        assert gm.list_gemini_models("")["ok"] is False
        assert gm.check_available_gemini_models("")["ok"] is False

        class _Resp:
            def __init__(self, code, data):
                self.status_code = code
                self._data = data

            def json(self):
                if isinstance(self._data, Exception):
                    raise self._data
                return self._data

        pages = [
            _Resp(200, {
                "models": [
                    {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/gemini-2.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/embedding-001", "supportedGenerationMethods": ["embedContent"]},
                ],
                "nextPageToken": "p2",
            }),
            _Resp(200, {
                "models": [
                    {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
                ],
            }),
        ]
        it = iter(pages)
        listed = gm.list_gemini_models("fake-key", get_fn=lambda *a, **kw: next(it))
        assert listed["ok"] is True
        assert "gemini-2.5-flash-lite" in listed["models"]
        assert "gemini-2.5-pro" in listed["models"]

        # Error HTTP 403 & Timeout
        err_r = gm.list_gemini_models("fake-key", get_fn=lambda *a, **kw: _Resp(403, {"error": {"message": "Forbidden"}}))
        assert err_r["ok"] is False and "403" in err_r["error"]
        to_r = gm.list_gemini_models("fake-key", get_fn=lambda *a, **kw: (_ for _ in ()).throw(requests.exceptions.Timeout("t")))
        assert to_r["ok"] is False

        # Probe mode: 1 ok, 1 HTTP 429, 1 timeout
        def _fake_post(url, **kw):
            if "flash-lite" in url:
                return _Resp(200, {})
            if "pro" in url:
                raise requests.exceptions.Timeout("to")
            return _Resp(429, {"error": {"message": "quota"}})

        no_probe = gm.check_available_gemini_models("fake-key", models=["gemini-2.5-flash-lite"], probe=False)
        assert no_probe["ok"] is True and no_probe["fastest"] == "gemini-2.5-flash-lite"

        probed = gm.check_available_gemini_models(
            "fake-key",
            models=["gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-2.5-pro"],
            probe=True,
            post_fn=_fake_post,
        )
        assert probed["ok"] is True
        assert probed["available"] == ["gemini-2.5-flash-lite"]
        assert len(probed["unavailable"]) == 2

    def test_slims_bg_worker_pool_and_copy_error_no_leak(self, tmp_path):
        from booksort.library.db import LibraryDB
        from booksort.vision.slims_bg_worker import BackgroundSlimsPool

        db = LibraryDB(db_path=str(tmp_path / "bg.db"), base_dir=str(tmp_path))
        done_evt = threading.Event()
        done_payloads = []
        try:
            scan = db.record_scan({"ocr_text": "Toán 10", "bin": "1R", "via": "OCR"})
            pool = BackgroundSlimsPool(
                max_workers=2,
                max_pending=4,
                digitize_fn=lambda im, ocr_text="": {
                    "title": "Toán 10",
                    "author": "Hà Huy Khoái",
                    "publisher": "NXB Giáo dục Việt Nam",
                    "shelf_location_detail": "Kệ Toán 10",
                    "slims_record": {"Nhan đề (Tên sách)": "Toán 10"},
                },
                db_getter=lambda: db,
            )
            # Bug fix: failing img.copy() returns False (non-blocking contract), increments _dropped, never leaks _queued
            class _BadImg:
                size = 10

                def copy(self):
                    raise MemoryError("simulated copy fail")

            assert pool.submit_scan(scan["id"], scan["scan_uid"], _BadImg()) is False
            assert pool.get_stats()["queued"] == 0
            assert pool.get_stats()["dropped"] == 1

            # Empty image returns False
            assert pool.submit_scan(scan["id"], scan["scan_uid"], None) is False

            # Valid submit_scan updates DB & calls on_done
            def _on_done(meta):
                done_payloads.append(meta)
                done_evt.set()

            assert pool.submit_scan(scan["id"], scan["scan_uid"], np.zeros((40, 40, 3), dtype=np.uint8), "Toán 10", on_done=_on_done) is True
            assert done_evt.wait(timeout=5.0)
            assert done_payloads and done_payloads[0]["slims_enriched"] is True

            # submit_callable executes cleanly
            cb_evt = threading.Event()
            assert pool.submit_callable(cb_evt.set) is True
            assert cb_evt.wait(timeout=5.0)

            # Worker failure increments failed counter
            fail_pool = BackgroundSlimsPool(
                max_workers=1,
                max_pending=4,
                digitize_fn=lambda im, ocr_text="": (_ for _ in ()).throw(RuntimeError("digitize boom")),
                db_getter=lambda: db,
            )
            assert fail_pool.submit_scan(0, "u1", np.zeros((20, 20, 3), dtype=np.uint8)) is True
            fail_pool.shutdown(wait=True)
            assert fail_pool.get_stats()["failed"] == 1
            assert "digitize boom" in fail_pool.get_stats()["last_error"]
            assert fail_pool.submit_callable(lambda: None) is False  # dropped after closed
            assert fail_pool.get_stats()["dropped"] >= 1

            pool.shutdown(wait=True)
            assert pool.get_stats()["completed"] >= 1
        finally:
            db.close()

    def test_local_models_helpers_and_run_check_error_report(self, tmp_path):
        from booksort.vision import local_models as lm

        assert lm.training_path("missing.pth", tmp_path) == tmp_path / "training_easyocr" / "missing.pth"
        base = tmp_path / "training_easyocr" / "base"
        base.mkdir(parents=True)
        for fn in lm.EASYOCR_FILES:
            (base / fn).write_bytes(b"ok")
        assert lm.easyocr_dir(tmp_path) == base

        class _DummyReader:
            def __init__(self):
                self.seen = None

            def readtext(self, image, **kwargs):
                self.seen = kwargs.get("canvas_size")
                return ["TOAN 10"]

        dr = _DummyReader()
        lim = lm._LimitedReader(dr)
        assert lim.readtext(None, canvas_size=640) == ["TOAN 10"]
        assert dr.seen == 384
        dr._fast_cpu_mode1 = lim
        assert lm.reader_for_mode(dr, "mode1", "fast") is lim
        assert lm.reader_for_mode(dr, "mode2", "fast") is dr

        # run_check with nonexistent sample_path writes structured error JSON report and returns 1
        rep_path = tmp_path / "check_report.json"
        rc = lm.run_check(str(rep_path), sample_path=str(tmp_path / "no_such_image.jpg"))
        assert rc == 1
        rep = json.loads(rep_path.read_text(encoding="utf-8"))
        assert rep["ok"] is False and rep.get("error")

    def test_slims_web_enrich_parse_json_and_deterministic_bypass(self):
        from booksort.vision import slims_web_enrich as swe

        assert swe._parse_json_dict_safe('<think>x</think>```json\n{"tac_gia_chinh": "A"}\n```') == {"tac_gia_chinh": "A"}
        assert swe._parse_json_dict_safe("not json at all") is None
        assert swe._parse_json_dict_safe("[1, 2, 3]") is None

        # Deterministic fast extract avoids any LLM call when explicit grounded snippets are complete
        snippets = [{
            "source": "Tiki",
            "title": "Toán 10 Tập 1 (Kết nối tri thức với cuộc sống)",
            "snippet": "Tác giả: Hà Huy Khoái | NXB: Giáo dục Việt Nam | Năm XB: 2024 | Số trang: 120 trang | Khổ: 19 x 26.5 cm | Giá bìa: 18.000đ | ISBN: 978-604-0-31896-1",
            "link": "https://tiki.vn/toan-10-tap-1-kntt-p12345.html",
        }]
        res = swe.enrich_slims_with_web_search(
            frame=None,
            initial_fields={"title": "Toán 10 Tập 1", "bo_sach": "Kết nối tri thức", "publisher": "NXB Giáo dục Việt Nam", "chuong_trinh": "ct2018"},
            cfg={},
            snippets=snippets,
            bypass_cache=True,
        )
        assert res["ok"] is True
        assert res.get("used_deterministic") is True
        assert res["fields"]["isbn"] == "9786040318961"
        assert res["fields"]["nam_xb"] == "2024"


# ============================================================================
# 5. Additional High-Value Coverage Tests (ROI/Deskew, OpenRouter, Sync/DB)
# ============================================================================
class TestExtendedCoreCoverage:
    def test_roi_deskew_zones_skew_orientation_and_green_belt(self):
        from booksort.ocr import roi_deskew as rd

        img = _make_textured_cover(seed=55, h=480, w=640)
        enh = rd.enhance_for_ocr(img)
        assert enh.shape == img.shape
        assert rd.enhance_for_ocr(None) is None

        # All 5 scan zones + invalid frac fallback
        for zone in ("full", "bottom", "top", "left", "right"):
            zx, zy, zw, zh = rd.get_scan_zone_rect(img, zone, 0.55)
            assert zw > 0 and zh > 0
        assert rd.get_scan_zone_rect(img, "bottom", "bad")[3] > 0
        assert rd.get_scan_zone_rect(None) == (0, 0, 0, 0)

        # locate_book modes
        bg = np.zeros_like(img)
        for mode in ("center", "full", "auto", "bg_sub"):
            box, padded, crop = rd.locate_book(img, roi_mode=mode, scan_zone="bottom", bg_ref=bg)
            assert crop is not None and crop.size > 0 and len(padded) == 4
        box_f, _, crop_f = rd.locate_book(img, roi_mode="bg_sub", scan_zone="full", bg_ref=bg)
        assert crop_f is not None and crop_f.size > 0

        # Skew estimation + rotate_bound_bgr + text orientation
        rot = rd.rotate_bound_bgr(img, 12.0)
        assert rot.shape[0] >= img.shape[0]
        assert rd.rotate_bound_bgr(img, 0.1) is img
        ang = rd.estimate_skew_angle(rot)
        assert isinstance(ang, float)
        assert rd.estimate_skew_angle(None) == 0.0
        assert rd.estimate_text_orientation(img) in ("horizontal", "vertical")
        assert rd.estimate_text_orientation(None) == "horizontal"

        # Synthetic green conveyor belt with vivid red/blue book cover in center
        belt = np.zeros((480, 640, 3), dtype=np.uint8)
        belt[:, :] = (40, 175, 45)  # vivid green HSV
        belt[120:380, 200:440] = (190, 50, 40)  # solid blue-ish book cover (non-green)
        cv2.putText(belt, "TOAN 10", (225, 250), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (255, 255, 255), 3)
        ng_crop = rd.extract_non_green_book_crop(belt, scan_zone="full")
        assert ng_crop is not None and ng_crop.shape[0] >= 100 and ng_crop.shape[1] >= 100
        assert rd.extract_non_green_book_crop(None) is None

    def test_openrouter_client_error_and_retry_paths(self):
        from booksort.vision import openrouter_client as orc
        import requests

        frame = _make_textured_cover(seed=12, h=260, w=200)

        # Timeout error
        r_to = orc.classify_image_with_openrouter(
            frame,
            api_key="sk-test",
            post_fn=lambda *a, **kw: (_ for _ in ()).throw(requests.exceptions.Timeout("slow")),
        )
        assert r_to["ok"] is False and r_to["debug_code"] == "ERR_GEMINI_TIMEOUT"

        # Network error
        r_net = orc.classify_image_with_openrouter(
            frame,
            api_key="sk-test",
            post_fn=lambda *a, **kw: (_ for _ in ()).throw(requests.exceptions.ConnectionError("offline")),
        )
        assert r_net["ok"] is False and r_net["debug_code"] == "ERR_GEMINI_NET"

        # Unexpected RuntimeError caught cleanly
        r_unk = orc.classify_image_with_openrouter(
            frame,
            api_key="sk-test",
            post_fn=lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("unexpected")),
        )
        assert r_unk["ok"] is False and r_unk["debug_code"] == "ERR_GEMINI_UNKNOWN"

        # HTTP 400 schema unsupported -> automatic retry succeeds
        class _Resp:
            def __init__(self, code, payload, text=""):
                self.status_code = code
                self._p = payload
                self.text = text

            def json(self):
                if isinstance(self._p, Exception):
                    raise self._p
                return self._p

        calls = []

        def _retry_post(_url, **kw):
            calls.append(kw.get("json"))
            if len(calls) == 1:
                return _Resp(400, {"error": {"message": "json_schema unsupported"}})
            return _Resp(
                200,
                {
                    "choices": [{
                        "message": {
                            "content": json.dumps({
                                "is_book": True,
                                "bin": "1R",
                                "title": "Toán 10",
                                "grade": "10",
                                "subject": "Toán",
                                "confidence": 0.95,
                            })
                        }
                    }]
                },
            )

        r_ok = orc.classify_image_with_openrouter(frame, api_key="sk-test", mode_key="mode1", post_fn=_retry_post)
        assert len(calls) == 2
        assert r_ok["ok"] is True and r_ok["bin"] == "1R"

        # HTTP 402 error path
        r_402 = orc.classify_image_with_openrouter(
            frame,
            api_key="sk-test",
            post_fn=lambda *a, **kw: _Resp(402, ValueError("bad json"), text="Out of credits"),
        )
        assert r_402["ok"] is False and r_402["status"] == 402

    def test_db_common_and_sync_export_repo_paths(self, tmp_path):
        from booksort.library import db_common as dbc
        from booksort.library.db import LibraryDB

        assert dbc._validate_sql_ident("books_1") == "books_1"
        with pytest.raises(ValueError):
            dbc._validate_sql_ident("books; DROP TABLE")
        assert dbc._clean_bin("1L") == "1R"
        assert dbc._clean_scan_bin("1L") == "1R"
        assert dbc._clean_scan_bin("INVALID", "PASS") == "PASS"
        assert dbc._safe_int("1,250") == 1250
        assert dbc._safe_int("bad", 7) == 7
        assert dbc._safe_float("bad", 1.5) == 1.5
        assert dbc._extract_slims_dict('{"a": 1}') == {"a": 1}
        assert dbc._extract_slims_dict("{bad") == {}
        assert dbc._extract_slims_dict(None) == {}
        assert dbc.fuzzy_match_score("toan 10", "Toán 10") == 1.0
        assert dbc.fuzzy_match_score("nug van 11", "Ngữ Văn 11") >= 0.55
        assert dbc.fuzzy_match_score("", "Toán") == 0.0

        # Seed legacy files and run sync_legacy_files + export_books_csv
        (tmp_path / "inventory.json").write_text(json.dumps({"Toán": {"10": 5, "11": 2}}), encoding="utf-8")
        (tmp_path / "learned_books.json").write_text(
            json.dumps({"known": {"mode1::toan10": {"text": "Toán 10", "bin": "1R", "src": "user", "mode": "mode1"}}}),
            encoding="utf-8",
        )
        (tmp_path / "debug_errors.log").write_text(
            "2026-01-01 10:00:00 | ERROR | [ERR_HW_TEST] simulated error\n",
            encoding="utf-8",
        )
        db = LibraryDB(db_path=str(tmp_path / "sync.db"), base_dir=str(tmp_path))
        try:
            imp = db.sync_legacy_files(force=True)
            assert imp["inventory"] >= 2
            assert imp["learned"] >= 1
            assert imp["events"] >= 1

            # Formula-injection neutralization in CSV export
            assert db._csv_safe_cell("=SUM(A1)") == "'=SUM(A1)"
            assert db._csv_safe_cell("normal") == "normal"
            db.create_book({"title": "=Injected Title", "total_copies": 1, "available_copies": 1})
            csv_bytes = db.export_books_csv()
            assert b"'=Injected Title" in csv_bytes
        finally:
            db.close()


# ============================================================================
# 6. Round 2 Follow-up Fixes, Adversarial 50k ReDoS Timing & Core Coverage
# ============================================================================
class TestRound2FollowupsAndRedosTiming:
    def test_slims_bg_worker_no_copy_on_backpressure_and_closed(self):
        from booksort.vision.slims_bg_worker import BackgroundSlimsPool, get_slims_bg_pool

        copy_calls = 0

        class _SpyImg:
            size = 100

            def copy(self):
                nonlocal copy_calls
                copy_calls += 1
                return np.zeros((10, 10, 3), dtype=np.uint8)

        gate = threading.Event()
        pool = BackgroundSlimsPool(
            max_workers=1,
            max_pending=4,
            digitize_fn=lambda im, ocr_text="": (gate.wait(2.0), {"title": "T"})[1],
            db_getter=lambda: None,
        )
        try:
            # Fill up to max_pending=4
            for i in range(4):
                assert pool.submit_scan(0, f"u{i}", _SpyImg()) is True
            assert copy_calls == 4
            # 5th frame is dropped under backpressure WITHOUT calling .copy()
            assert pool.submit_scan(0, "u_drop", _SpyImg()) is False
            assert copy_calls == 4
            assert pool.get_stats()["dropped"] == 1
        finally:
            gate.set()
            pool.shutdown(wait=True)

        # After shutdown, submit_scan drops WITHOUT calling .copy()
        assert pool.submit_scan(0, "u_closed", _SpyImg()) is False
        assert copy_calls == 4

        # get_slims_bg_pool returns live singleton and recreates if closed
        p1 = get_slims_bg_pool()
        assert p1.get_stats()["closed"] is False
        p1.shutdown(wait=False)
        p2 = get_slims_bg_pool()
        assert p2 is not p1 and p2.get_stats()["closed"] is False
        p2.shutdown(wait=False)

    def test_learn_store_save_logs_warning_on_write_failure(self, tmp_path, caplog):
        from booksort.ocr import learn_store as ls_mod

        lp = tmp_path / "learned_fail.json"
        st = ls_mod.LearnStore(str(lp))
        orig_mtime = st._last_mtime
        with mock.patch.object(ls_mod, "atomic_save_json", return_value=False):
            with caplog.at_level(logging.WARNING, logger="booksort.ocr.core"):
                st.add("Toán 10 nâng cao", "1R", src="user", mode_key="mode1")
        assert any("Không thể lưu bộ nhớ tự học" in r.getMessage() for r in caplog.records)
        assert st._last_mtime == orig_mtime

    def test_adversarial_50k_redos_timing_all_15_codeql_sites(self):
        """Assert strict < 0.5s linear-time execution on 50,000-char payloads for every CodeQL ReDoS site."""
        from booksort.library import digitization as ld
        from booksort.library import slims_exporter as sx
        from booksort.vision import slims_fast_extract as sfe
        from booksort.vision import slims_web_enrich as swe

        n = 50_000
        cases = [
            ("#7 digitization ISBN", lambda: ld.parse_cip_text("ISBN" + " " * n + "!")),
            ("#8 digitization size_cm", lambda: ld.parse_cip_text("17" + " " * n + "x" + " " * n + "cm")),
            ("#9 digitization publish_year", lambda: ld.parse_cip_text("In năm" + " " * n + "!")),
            ("#10 digitization DDC", lambda: ld.parse_cip_text("DDC" + " " * n + "!")),
            ("#11/#12 digitization strip_cm", lambda: ld._strip_trailing_cm(" " * n + "x")),
            ("#13 slims_fast_extract year", lambda: sfe._YEAR_LABELED_RE.search("nămxb" + " " * n + "!")),
            ("#13b slims_fast_extract page/price/ddc", lambda: (
                sfe._PAGE_LABELED_RE.search("số trang" + " " * n + "!"),
                sfe._PRICE_PREFIX_RE.search("giá bìa" + " " * n + "!"),
                sfe._DDC_RE.search("DDC" + " " * n + "!"),
                sfe._strip_parens_linear("(" * n),
            )),
            ("#14 slims_exporter parens", lambda: sx.parse_title_components("(" * n + "x")),
            ("#15 slims_exporter tap", lambda: sx.parse_title_components("Toán" + " " * n + "tập" + " " * n + "x")),
            ("#16/#17 slims_exporter dashes", lambda: sx.parse_title_components("Tiếng Anh 10 - Global Success" + " " * n + "-")),
            ("#18/#19 slims_web_enrich parens", lambda: swe._filter_grounded_snippets(
                [{"title": "(" * n, "snippet": "ok", "link": "https://example.com/b"}],
                {"title": "(" * n},
            )),
            ("#20 slims_web_enrich tabs/hyphens", lambda: (
                swe._compact_digit_separators("1" + "\t" * n + "a"),
                swe._compact_digit_separators("9" + "-" * n + "a"),
            )),
        ]
        for label, fn in cases:
            t0 = time.perf_counter()
            fn()
            dt = time.perf_counter() - t0
            assert dt < 0.5, f"{label} exceeded 0.5s budget ({dt:.3f}s) on {n}-char payload"


class TestRound2CoreCoverageBoost:
    def test_roi_deskew_edge_rect_fast_zones_completeness_and_skew(self):
        from booksort.ocr import roi_deskew as rd

        # Large >640px frame with bright glare + high-contrast framed book in center
        frame = np.full((600, 800, 3), 245, dtype=np.uint8)
        frame[110:490, 220:580] = _make_textured_cover(seed=88, h=380, w=360)
        cv2.rectangle(frame, (220, 110), (580, 490), (15, 15, 15), 4)

        # find_book_roi on full (>640px scaling) and zoned
        box_full = rd.find_book_roi(frame, scan_zone="full")
        assert box_full is not None
        for z in ("bottom", "top", "left", "right"):
            rd.find_book_roi(frame, scan_zone=z, zone_frac=0.60)
            rd.find_book_roi_fast(frame, last_box=box_full, scan_zone=z, zone_frac=0.60)
            comp, prog = rd.check_entry_completeness(frame, scan_zone=z, zone_frac=0.60)
            assert isinstance(comp, bool) and isinstance(prog, float)

        # Direct _find_book_edge_rect with vertical+horizontal book border + last_box IOU
        small = cv2.resize(frame, (320, 240))
        er = rd._find_book_edge_rect(small, last_box=(88, 44, 144, 152), entry_edge="bottom")
        assert er is None or len(er) == 4

        # find_book_roi_bg_sub with mismatched bg_ref size + zoned
        bg_small = np.full((300, 400, 3), 245, dtype=np.uint8)
        bg_box = rd.find_book_roi_bg_sub(frame, bg_small, scan_zone="bottom", zone_frac=0.65)
        assert bg_box is not None and len(bg_box) == 4

        # Strong parallel tilted lines trigger O(m log m) bisect cluster in estimate_skew_angle
        canvas = np.full((300, 300, 3), 255, dtype=np.uint8)
        for y in range(40, 260, 25):
            cv2.line(canvas, (30, y), (270, y), (0, 0, 0), 3)
        tilted = rd.rotate_bound_bgr(canvas, 18.0)
        est = rd.estimate_skew_angle(tilted)
        assert abs(est) >= 10.0

    def test_cover_bank_eviction_and_cnn_other_branches(self):
        from booksort.ocr import cover_bank as cb_mod

        bank = cb_mod.VisualCoverBank(max_items=3, max_per_title=2)
        for i in range(4):
            cov = _make_textured_cover(seed=100 + i, h=280, w=200)
            assert bank.add_cover(cov, "Toán 10 Kết nối tri thức", scan_path=f"p{i}.jpg") is True
        # Enforced max_per_title=2 (using O(n) reverse pop)
        assert len(bank) == 2
        # Replacing existing scan_path keeps count bounded
        cov_rep = _make_textured_cover(seed=105, h=280, w=200)
        assert bank.add_cover(cov_rep, "Toán 10 Kết nối tri thức", scan_path="p3.jpg") is True
        assert len(bank) == 2

        # CoverCNNClassifier SUBJECT_MODE_PASS_OTHER -> PASS and REJECT branches + low conf None
        clf = cb_mod.CoverCNNClassifier(weights_path="nonexistent.pth")

        class _FakeTensor:
            def __init__(self, arr):
                self._a = np.asarray(arr, dtype=np.float32)

            def unsqueeze(self, axis):
                return _FakeTensor(np.expand_dims(self._a, axis))

            def to(self, _dev):
                return self

            def argmax(self):
                return _FakeTensor(np.argmax(self._a))

            def item(self):
                return float(self._a) if self._a.ndim == 0 else float(self._a.flat[0])

            def __getitem__(self, idx):
                return _FakeTensor(self._a[idx])

        class _FakeTorch:
            float32 = np.float32

            @staticmethod
            def from_numpy(arr):
                return _FakeTensor(arr)

            @staticmethod
            def softmax(t, dim=1):
                ex = np.exp(t._a - np.max(t._a, axis=dim, keepdims=True))
                return _FakeTensor(ex / np.sum(ex, axis=dim, keepdims=True))

            class inference_mode:
                def __enter__(self):
                    return None

                def __exit__(self, *args):
                    return False

        last_idx = len(cb_mod.CoverCNNClassifier._SUBJECT_LABELS) - 1

        def _other_model(_x):
            og = _FakeTensor([[0.1, 0.1, 0.1, 0.1]])  # low conf for mode1
            om = _FakeTensor([[0.1, 0.1, 0.1]])
            osb = np.zeros((1, len(cb_mod.CoverCNNClassifier._SUBJECT_LABELS)), dtype=np.float32)
            osb[0, last_idx] = 10.0  # SUBJECT_MODE_PASS_OTHER
            return og, om, _FakeTensor(osb)

        clf._torch = _FakeTorch()
        clf._device = "cpu"
        clf._model = _other_model
        clf._has_subject_head = True
        cov = _make_textured_cover(seed=7, h=200, w=200)
        assert clf.predict(cov, mode_key="mode1", min_conf=0.85, pre_cropped=True) is None
        r_pass = clf.predict(
            cov,
            mode_key="mode5",
            min_conf=0.80,
            subject_rules={"bin1_subject": "Toán", "bin2_subject": "Vật Lí", "bin3_subject": cb_mod.SUBJECT_MODE_PASS_OTHER},
            pre_cropped=True,
        )
        assert r_pass and r_pass["bin"] == "PASS"
        r_rej = clf.predict(
            cov,
            mode_key="mode5",
            min_conf=0.80,
            subject_rules={"bin1_subject": "Toán", "bin2_subject": "Vật Lí", "bin3_subject": "Hóa Học"},
            pre_cropped=True,
        )
        assert r_rej and r_rej["bin"] == "REJECT"

    def test_slims_bg_worker_default_digitize_callbacks(self, tmp_path):
        from booksort.vision import slims_bg_worker as bgw
        from booksort.vision import gemini_vision as gv
        from booksort.library import digitization as ld
        from booksort.data import book_lookup as bl

        captured = {}

        def _fake_digitize(**kw):
            captured.update(kw)
            # Exercise inner callbacks to verify wiring
            if callable(kw.get("lookup_fn")):
                captured["lookup_res"] = kw["lookup_fn"]("Toán 10", title="Toán 10")
            if callable(kw.get("local_ocr_fn")):
                captured["local_ocr_res"] = kw["local_ocr_fn"](kw["img_bgr"])
            return {"title": "Toán 10"}

        with (
            mock.patch.object(gv, "load_app_config", return_value={}),
            mock.patch.object(ld, "digitize_book_image", side_effect=_fake_digitize),
            mock.patch.object(bl, "lookup_slims_web_match", return_value={"found": True, "title": "Toán 10"}),
        ):
            res = bgw._default_digitize(np.zeros((20, 20, 3), dtype=np.uint8), ocr_text="")
        assert res["title"] == "Toán 10"
        assert captured.get("lookup_res", {}).get("found") is True
        assert captured.get("vision_fn") is None

    def test_local_models_load_reader_and_run_check_mocked(self, tmp_path):
        from booksort.vision import local_models as lm
        from booksort.ocr import core as ocr_core

        class _FakeParam:
            def __init__(self, shape):
                self.shape = shape

        class _FakeNet:
            def __init__(self):
                self.loaded = None

            def state_dict(self):
                return {"w": _FakeParam((4, 4))}

            def load_state_dict(self, sd):
                self.loaded = sd

        class _FakeEasyReader:
            def __init__(self, *a, **kw):
                self.recognizer = _FakeNet()
                self.detector = object()

            def readtext(self, *a, **kw):
                return ["TOAN 10"]

        fake_easyocr = types.SimpleNamespace(Reader=_FakeEasyReader)
        fake_torch = types.SimpleNamespace(
            load=lambda *a, **kw: {"w": _FakeParam((4, 4))},
            cuda=types.SimpleNamespace(is_available=lambda: False, get_device_name=lambda i: "CPU"),
            __version__="2.0-stub",
        )
        ft_file = tmp_path / "training_easyocr" / "latin_g2_finetuned.pth"
        ft_file.parent.mkdir(parents=True, exist_ok=True)
        ft_file.write_bytes(b"stub")

        logs = []
        with mock.patch.dict(sys.modules, {"easyocr": fake_easyocr, "torch": fake_torch}):
            rdr, lbl = lm.load_reader(tmp_path, gpu=False, log=logs.append, offline=True)
        assert lbl == "đã tinh chỉnh" and rdr.recognizer.loaded is not None

        # Mismatched shape raises in offline mode, warns in online mode
        bad_torch = types.SimpleNamespace(load=lambda *a, **kw: {"w": _FakeParam((9, 9))})
        with mock.patch.dict(sys.modules, {"easyocr": fake_easyocr, "torch": bad_torch}):
            with pytest.raises(ValueError):
                lm.load_reader(tmp_path, gpu=False, log=logs.append, offline=True)
            _, lbl_online = lm.load_reader(tmp_path, gpu=False, log=logs.append, offline=False)
            assert lbl_online == "mặc định"

        # Missing finetuned file raises FileNotFoundError in offline mode
        empty_dir = tmp_path / "empty_models"
        empty_dir.mkdir()
        with (
            mock.patch.dict(sys.modules, {"easyocr": fake_easyocr, "torch": fake_torch}),
            mock.patch.object(lm, "training_path", return_value=empty_dir / "missing.pth"),
        ):
            with pytest.raises(FileNotFoundError):
                lm.load_reader(empty_dir, gpu=False, log=logs.append, offline=True)

        # run_check full success path (mocked models, zero GPU/disk deps)
        class _FakeCNN:
            def warmup(self):
                return True

            def predict(self, *a, **kw):
                return {"bin": "1R", "conf": 0.99}

        class _FakeRapid:
            def __init__(self, **kw):
                pass

            def __call__(self, frame):
                return [([[0, 0]], "TOAN 10", 0.99)], None

        rep_ok = tmp_path / "ok_report.json"
        with (
            mock.patch.dict(sys.modules, {"torch": fake_torch, "rapidocr_onnxruntime": types.SimpleNamespace(RapidOCR=_FakeRapid)}),
            mock.patch.object(lm, "load_reader", return_value=(_FakeEasyReader(), "đã tinh chỉnh")),
            mock.patch.object(ocr_core, "CoverCNNClassifier", _FakeCNN),
        ):
            rc = lm.run_check(str(rep_ok))
        assert rc == 0
        rep_data = json.loads(rep_ok.read_text(encoding="utf-8"))
        assert rep_data["ok"] is True and rep_data["cover_cnn"] is True and rep_data["rapidocr_lines"] == 1

    def test_classification_mixin_mode3_intents_cache_and_cleanup(self):
        import queue
        from booksort.vision.classification_mixin import ClassificationPipelineMixin

        class _StubApp(ClassificationPipelineMixin):
            def __init__(self):
                self.active_mode = "mode3"
                self.custom_rules = {
                    "bin1_name": "Giá dưới 50k",
                    "bin1_desc": "Sách NXB Kim Đồng giá < 50.000đ",
                    "bin2_name": "Văn học",
                    "bin2_desc": "Tiểu thuyết",
                    "bin3_name": "Khác",
                    "bin3_desc": "Còn lại",
                    "extra_prompt": "Nếu là truyện tranh hoặc lớp 6-9 thì cho chạy lùi; vật lạ thì dừng băng tải",
                }
                self.subject_rules = {}
                self.class_rules = {}
                self.openrouter_model = "google/gemini-decision-1"
                self.enable_phash_cache = True
                self.scan_zone = "full"
                self.scan_zone_frac = 0.52
                self.roi_mode = "full"
                self._pending_timers_lock = threading.Lock()
                self._pending_timers = set()
                self._pending_captures = {}
                self.trigger_q = queue.Queue()
                self.cmds = []
                self.logs = []

            def send_cmd(self, c):
                self.cmds.append(c)

            def log_ai(self, m):
                self.logs.append(m)

        app = _StubApp()
        # Mode 3 swaps decision-1 to Gemma 4 A4B
        assert "decision-1" not in app._effective_openrouter_model("mode3")
        assert app._effective_openrouter_model("mode1") == "google/gemini-decision-1"

        # Mode 3 stop / reject / web-meta intent parsers
        stop_other, stop_nb = app._mode3_extra_stop_intent("mode3")
        assert stop_nb is True and isinstance(stop_other, bool)
        wants_rev, rev_kws = app._mode3_extra_reject_intent("mode3")
        assert wants_rev is True and rev_kws
        assert app._match_mode3_reject_targets("Truyện tranh Doraemon", rev_kws) is True
        assert app._match_mode3_reject_targets("Toán lớp 7", ["lop 6-9"]) is True
        assert app._match_mode3_reject_targets("Toán lớp 10", ["lop 10"]) is True
        has_price, needs_web = app._mode3_needs_web_meta("mode3")
        assert has_price is True and needs_web is True

        # Sharpness score on textured vs blank/None frames
        cov = _make_textured_cover(seed=33, h=300, w=240)
        assert app._frame_sharpness_score(cov) > 10.0
        assert app._frame_sharpness_score(None) == 0.0

        # Vision pHash cache store -> hit -> LRU & rules-sig isolation
        app._store_vision_cache(cov, "1R", "Doraemon Tập 1", "Truyện", 0.96, mode="mode3")
        hit = app._lookup_vision_cache(cov, mode="mode3")
        assert hit is not None and hit[0]["route"] == "1R"
        # Different mode misses cache
        assert app._lookup_vision_cache(cov, mode="mode1") is None

        # _clear_pending_triggers cancels events, timers, and queued ESP triggers cleanly
        ev = threading.Event()
        app._pending_captures[ev] = True
        tm = threading.Timer(60.0, lambda: None)
        tm._from_esp = True
        app._pending_timers.add(tm)
        app.trigger_q.put((1.0, cov, 1, 1.0, True, None, 1.0))
        cleared = app._clear_pending_triggers(send_cancel=True, reason="test")
        assert cleared == 3
        assert ev.is_set()
        assert app.cmds.count("CANCEL") == 3


# ============================================================================
# 7. Round 4 Coverage Boost (digitization, slims_exporter, web_enrich,
#    openrouter_client, gemini_vision)
# ============================================================================
class TestRound4CoreCoverageBoost:
    def test_invoice_batch_manager_and_merge_slims_scans(self, tmp_path):
        from booksort.library import digitization as ld

        mgr = ld.InvoiceBatchManager(str(tmp_path))
        st0 = mgr.get_state()
        assert st0["dkcb_prefix"] == "GK" and st0["next_dkcb_seq"] == 1

        st1 = mgr.update_settings(
            so_so_dktq="DKTQ-2026-01",
            dkcb_prefix="tk-1",
            next_dkcb_seq=12,
            operation_mode="desk_scan",
            school_name="THPT Test",
        )
        assert st1["so_so_dktq"] == "DKTQ-2026-01"
        assert st1["dkcb_prefix"] == "TK1"
        assert st1["next_dkcb_seq"] == 12
        assert st1["operation_mode"] == "desk_scan"
        assert st1["school_name"] == "THPT Test"
        assert (tmp_path / "dkcb_sequence.sqlite").is_file()

        # Reload from disk preserves settings
        mgr2 = ld.InvoiceBatchManager(str(tmp_path))
        assert mgr2.get_state()["next_dkcb_seq"] == 12

        # Invalid next_dkcb_seq ignored gracefully
        st2 = mgr2.update_settings(next_dkcb_seq="not-a-number")
        assert st2["next_dkcb_seq"] == 12

        # Helper invariants
        assert ld._is_near_duplicate_author("Nguyễn Văn An", "Nguyễn Văn An") is True
        assert ld._is_near_duplicate_author("Nguyễn Văn An", "Trần Thị Bình") is False
        assert ld._normalize_valid_isbn("978-604-0-31896-1") == "9786040318961"
        assert ld._normalize_valid_isbn("978-0-00-000000-0") == ""
        assert ld.decode_isbn_barcode(None) is None
        assert ld.decode_isbn_barcode(np.zeros((60, 80, 4), dtype=np.uint8)) is None

        # merge_slims_scans merges patch fields & rebuilds slims_record/ISBD/MARC21
        base = ld.digitize_book_image(ocr_text="Toán 10\nNXB Giáo dục Việt Nam")
        patch = {
            "isbn": "9786040318961",
            "author": "Hà Huy Khoái",
            "page_count": "120",
            "publish_year": "2024",
            "price_vnd": 18000,
        }
        merged = ld.merge_slims_scans(base, patch, so_so_dktq="S01", dkcb_code="GK00012", copy_count=2)
        assert merged["isbn"] == "9786040318961"
        assert merged["author"] == "Hà Huy Khoái"
        assert merged["slims_record"]
        assert merged["isbd_card"]
        assert merged["marc21_mrk"]
        assert ld.merge_slims_scans({}, patch) == patch

    def test_slims_exporter_invoice_and_ddc_helpers(self):
        from booksort.library import slims_exporter as sx

        assert sx.infer_year_from_code("G1HHXT001h26") == "2026"
        assert sx.infer_year_from_code("G1HHXE001H24*") == "2024"
        assert sx.infer_year_from_code("BAD", fallback="2020") == "2020"
        assert sx.make_title_cutter("Toán 10")
        assert sx.infer_ddc_code("Toán 10", "Toán", "Sách giáo khoa")
        assert sx.infer_ddc_code("Ngữ văn 11", "Ngữ văn", "")
        assert sx.classify_standard_13_bins("Toán 10", subject="Toán", ddc="510", is_textbook=True)

        items = [
            {"raw_title": "Toán 10 Tập 1 (Kết nối tri thức với cuộc sống)", "code": "G1THXT001h24", "qty": 3, "price": 18000, "unit": "Cuốn"},
            {"raw_title": "Ngữ văn 11 Tập 2 (Kết nối tri thức với cuộc sống)", "code": "G1NVXT002h24", "qty": 2, "price": 21000, "unit": "Cuốn"},
        ]
        hdr = {"invoice_no": "HD001", "invoice_date": "2024-08-01", "supplier": "NXB GDVN", "dkcb_prefix": "GK", "so_so_dktq": "S01"}
        biblio, dkcb = sx.build_slims_from_invoice(items, header=hdr, start_dkcb=10)
        assert len(biblio) == 2
        assert len(dkcb) == 5
        assert dkcb[0]["Số ĐKCB"] == "GK00010"
        assert dkcb[-1]["Số ĐKCB"] == "GK00014"

        matched = sx.match_scanned_book_to_invoice("Toán 10 Tập 1 Kết nối tri thức", items)
        assert matched is not None and matched["code"] == "G1THXT001h24"

    def test_slims_web_enrich_provider_paths_and_filtering(self):
        from booksort.vision import slims_web_enrich as swe

        class _Resp:
            def __init__(self, code, data):
                self.status_code = code
                self._d = data

            def json(self):
                return self._d

        # No grounded snippets returns deterministic error without LLM call
        r_empty = swe.enrich_slims_with_web_search(
            frame=None,
            initial_fields={"title": "Toán 10"},
            cfg={"gemini_api_key": "gk"},
            snippets=[],
            bypass_cache=True,
        )
        assert r_empty["ok"] is False and r_empty["error"] == "no_grounded_snippets"

        # Grounded snippet where Gemini returns ungrounded author -> filtered error
        sn = [{
            "source": "Tiki",
            "title": "Vật lí 10 (Kết nối tri thức)",
            "snippet": "NXB Giáo dục Việt Nam | sách giáo khoa",
            "link": "https://tiki.vn/vat-li-10-p1.html",
        }]
        r_filt = swe.enrich_slims_with_web_search(
            frame=None,
            initial_fields={"title": "Vật lí 10", "bo_sach": "Kết nối tri thức", "chuong_trinh": "ct2018"},
            cfg={"cloud_provider": "gemini", "gemini_api_key": "gk"},
            snippets=sn,
            bypass_cache=True,
            post_fn=lambda *a, **kw: _Resp(200, {
                "candidates": [{"content": {"parts": [{"text": '{"tac_gia_chinh": "Người Không Tồn Tại"}'}]}}]
            }),
        )
        assert r_filt["ok"] is False and r_filt["error"] == "ungrounded_fields_filtered"

        # Gemini HTTP 500 -> automatic fallback to OpenRouter succeeds
        calls = []

        def _fallback_post(url, **kw):
            from urllib.parse import urlsplit

            calls.append(url)
            host = (urlsplit(url).hostname or "").lower()
            if host == "generativelanguage.googleapis.com" or host.endswith(".googleapis.com"):
                return _Resp(500, {})
            return _Resp(200, {
                "choices": [{"message": {"content": '{"nam_xb": "2024", "nha_xb": "Giáo dục Việt Nam"}'}}]
            })

        sn2 = [{
            "source": "Tiki",
            "title": "Vật lí 10 (Kết nối tri thức)",
            "snippet": "NXB: Giáo dục Việt Nam | sách học sinh",
            "link": "https://tiki.vn/vat-li-10-p2.html",
        }]
        r_fb = swe.enrich_slims_with_web_search(
            frame=None,
            initial_fields={"title": "Vật lí 10", "bo_sach": "Kết nối tri thức", "chuong_trinh": "ct2018", "publish_year": "2024"},
            cfg={"cloud_provider": "gemini", "gemini_api_key": "gk", "openrouter_api_key": "ok"},
            snippets=sn2,
            bypass_cache=True,
            post_fn=_fallback_post,
        )
        assert len(calls) == 2
        assert r_fb["ok"] is True

    def test_openrouter_fallback_cooldowns_and_gemini_slims_extract(self):
        from booksort.vision import openrouter_client as orc
        from booksort.vision import gemini_vision as gv

        # Clear any prior cooldowns for synthetic keys
        orc.reset_model_cooldowns()

        # 429 on first key, success on second key
        seen = []

        def _call_429_then_ok(key, model, _to):
            seen.append((key, model))
            if key == "sk-fb-1":
                return {"ok": False, "status": 429, "debug_code": "ERR_GEMINI_HTTP_429"}
            return {"ok": True, "bin": "1R", "status": 200}

        res_ok = orc._classify_with_fallback_impl(
            ["sk-fb-1", "sk-fb-2"], "m-a", 8.0, _call_429_then_ok, fallback_pool=("m-a", "m-b"), default_bin="PASS"
        )
        assert res_ok["ok"] is True and ("sk-fb-2", "m-a") in seen

        # 401 short-circuits immediately
        seen.clear()
        res_401 = orc._classify_with_fallback_impl(
            ["sk-auth-fail", "sk-auth-2"], "m-a", 6.0,
            lambda k, m, _to: (seen.append(k), {"ok": False, "status": 401})[1],
            fallback_pool=("m-a", "m-b"), default_bin="PASS",
        )
        assert res_401["ok"] is False and seen == ["sk-auth-fail"]

        # All cooled down returns RPM wait message without calling fn
        res_cool = orc._classify_with_fallback_impl(
            ["sk-auth-fail"], "m-a", 6.0,
            lambda k, m, _to: pytest.fail("should not invoke cooled model"),
            fallback_pool=("m-a",), default_bin="PASS",
        )
        assert res_cool["ok"] is False and "RPM" in res_cool["via"]

        # extract_slims_metadata_with_gemini / with_openrouter mocked
        class _Resp:
            def __init__(self, code, payload):
                self.status_code = code
                self._p = payload

            def json(self):
                return self._p

        assert gv.extract_slims_metadata_with_gemini(None, "")["ok"] is False
        assert gv.extract_slims_metadata_with_openrouter(None, "")["ok"] is False

        g_ok = gv.extract_slims_metadata_with_gemini(
            None,
            api_key="gk-test-extract",
            pre_encoded_jpeg=b"\xff\xd8\xff\xd9",
            post_fn=lambda *a, **kw: _Resp(200, {
                "candidates": [{"content": {"parts": [{"text": '```json\n{"nhan_de": "Toán 10"}\n```'}]}}]
            }),
        )
        assert g_ok["ok"] is True and g_ok["fields"]["nhan_de"] == "Toán 10"

        g_bad = gv.extract_slims_metadata_with_gemini(
            None,
            api_key="gk-test-extract",
            pre_encoded_jpeg=b"\xff\xd8\xff\xd9",
            post_fn=lambda *a, **kw: _Resp(200, {
                "candidates": [{"content": {"parts": [{"text": "[1, 2, 3]"}]}}]
            }),
        )
        assert g_bad["ok"] is False and g_bad["via"] == "Gemini JSON lỗi"

        o_ok = gv.extract_slims_metadata_with_openrouter(
            None,
            api_key="or-test-extract",
            pre_encoded_jpeg=b"\xff\xd8\xff\xd9",
            post_fn=lambda *a, **kw: _Resp(200, {
                "choices": [{"message": {"content": '<think>hmm</think>{"nhan_de": "Văn 11"}'}}]
            }),
        )
        assert o_ok["ok"] is True and o_ok["fields"]["nhan_de"] == "Văn 11"

        o_bad = gv.extract_slims_metadata_with_openrouter(
            None,
            api_key="or-test-extract",
            pre_encoded_jpeg=b"\xff\xd8\xff\xd9",
            post_fn=lambda *a, **kw: _Resp(429, {}),
        )
        assert o_bad["ok"] is False and "429" in o_bad["via"]


# ============================================================================
# 8. 3-Reviewer Audit Regressions (CodeQL #23, P1/P2 fixes from #78/#84)
# ============================================================================
class TestThreeReviewerCoreFixes:
    def test_openrouter_decision_includes_http_status_and_exc_status(self):
        from booksort.vision import openrouter_client as orc

        frame = _make_textured_cover(seed=14, h=220, w=180)

        class _Resp:
            status_code = 429
            text = "rate limit"

            def json(self):
                return {"error": {"message": "rate limit"}}

        res_429 = orc.classify_image_with_openrouter_decision(
            frame, api_key="or-dec-test", post_fn=lambda *a, **kw: _Resp()
        )
        assert res_429["ok"] is False and res_429["status"] == 429

        res_exc = orc.classify_image_with_openrouter_decision(
            frame, api_key="or-dec-test", post_fn=lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom"))
        )
        assert res_exc["ok"] is False and res_exc["status"] == 0

    def test_slims_web_enrich_falls_back_to_det_fields_when_llm_fails(self):
        from booksort.vision import slims_web_enrich as swe

        # Snippet has valid year + pages + ISBN (partial -> triggers LLM), but LLM returns HTTP 429
        sn = [{
            "source": "Tiki",
            "title": "Toán 10 (Kết nối tri thức với cuộc sống)",
            "snippet": "NXB Giáo dục Việt Nam | Năm XB: 2024 | Số trang: 120 trang | ISBN: 978-604-0-31896-1",
            "link": "https://tiki.vn/toan-10-kntt-p999.html",
        }]

        class _Resp429:
            status_code = 429

            def json(self):
                return {}

        res = swe.enrich_slims_with_web_search(
            frame=None,
            initial_fields={"title": "Toán 10", "bo_sach": "Kết nối tri thức", "chuong_trinh": "ct2018"},
            cfg={"cloud_provider": "gemini", "gemini_api_key": "gk-test"},
            snippets=sn,
            bypass_cache=True,
            post_fn=lambda *a, **kw: _Resp429(),
        )
        assert res["ok"] is True
        assert "Deterministic-Fallback" in res["via"]
        assert res["fields"]["isbn"] == "9786040318961"
        assert res["fields"]["nam_xb"] == "2024"

    def test_local_llm_mode6_prompt_uses_3class_bin_classes(self):
        from booksort.ocr import core as ocr_core

        captured = {}

        class _FakeResp:
            status_code = 200

            def json(self):
                return {"response": '{"bin": "2R", "reason": "dung lop 10/2"}'}

        def _fake_post(_url, json=None, timeout=None):
            captured["prompt"] = (json or {}).get("prompt", "")
            return _FakeResp()

        res = ocr_core.classify_with_local_llm(
            "Ngữ văn 10 Tập 1",
            mode_key="mode6",
            custom_rules={
                "active_class": "10/1",
                "bin_classes": {"1R": "10/1", "2R": "10/2", "PASS": "10/3"},
                "classes": {
                    "10/1": {"grade": "10", "bin1_subject": "Toán", "bin1_target": 5, "bin2_subject": "", "bin2_target": 0, "bin3_subject": "", "bin3_target": 0},
                    "10/2": {"grade": "10", "bin1_subject": "Ngữ Văn", "bin1_target": 5, "bin2_subject": "", "bin2_target": 0, "bin3_subject": "", "bin3_target": 0},
                    "10/3": {"grade": "10", "bin1_subject": "Tiếng Anh", "bin1_target": 5, "bin2_subject": "", "bin2_target": 0, "bin3_subject": "", "bin3_target": 0},
                },
                "done": {},
            },
            post_fn=_fake_post,
        )
        assert res is not None and res[0] == "2R"
        assert "10/1" in captured["prompt"] and "10/2" in captured["prompt"] and "10/3" in captured["prompt"]

    def test_effective_openrouter_model_detects_jev_decision_in_mode3(self):
        from booksort.vision.classification_mixin import ClassificationPipelineMixin

        class _App(ClassificationPipelineMixin):
            openrouter_model = "typesafe/jev-1.14"

        app = _App()
        assert app._effective_openrouter_model("mode3") != "typesafe/jev-1.14"
        assert app._effective_openrouter_model("mode1") == "typesafe/jev-1.14"

    def test_cover_cnn_accepts_grayscale_and_bgra_inputs(self):
        from booksort.ocr import cover_bank as cb_mod

        clf = cb_mod.CoverCNNClassifier(weights_path="nonexistent.pth")

        class _FakeTensor:
            def __init__(self, arr):
                self._a = np.asarray(arr, dtype=np.float32)

            def unsqueeze(self, axis):
                return _FakeTensor(np.expand_dims(self._a, axis))

            def to(self, _dev):
                return self

            def argmax(self):
                return _FakeTensor(np.argmax(self._a))

            def item(self):
                return float(self._a) if self._a.ndim == 0 else float(self._a.flat[0])

            def __getitem__(self, idx):
                return _FakeTensor(self._a[idx])

        class _FakeTorch:
            float32 = np.float32

            @staticmethod
            def from_numpy(arr):
                return _FakeTensor(arr)

            @staticmethod
            def softmax(t, dim=1):
                ex = np.exp(t._a - np.max(t._a, axis=dim, keepdims=True))
                return _FakeTensor(ex / np.sum(ex, axis=dim, keepdims=True))

            class inference_mode:
                def __enter__(self):
                    return None

                def __exit__(self, *args):
                    return False

        clf._torch = _FakeTorch()
        clf._device = "cpu"
        clf._model = lambda _x: (_FakeTensor([[10.0, 0.0, 0.0, 0.0]]), _FakeTensor([[10.0, 0.0, 0.0]]), _FakeTensor([[10.0]]))
        clf._has_subject_head = False

        for ch in (1, 3, 4):
            cov = _make_textured_cover(seed=22, h=200, w=200, channels=ch)
            out = clf.predict(cov, mode_key="mode1", min_conf=0.8, pre_cropped=True)
            assert out is not None and out["bin"] == "1R"

    def test_slims_exporter_xlsx_zip_bomb_and_pdf_page_cap(self):
        import io
        import zipfile
        from booksort.library import slims_exporter as sx

        # Build a tiny compressed xlsx zip bomb (>30 MB uncompressed zeros)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("xl/worksheets/sheet1.xml", b"0" * (31 * 1024 * 1024))
        with pytest.raises(ValueError, match="30 MB"):
            sx._parse_invoice_xlsx_bytes(buf.getvalue())

        # PDF page-count cap (>100 pages rejected)
        class _FakeReader:
            pages = [object()] * 101

            def __init__(self, _stream):
                pass

        with mock.patch.dict(sys.modules, {"pypdf": types.SimpleNamespace(PdfReader=_FakeReader)}):
            with pytest.raises(ValueError, match="100 trang"):
                sx.parse_invoice_pdf_bytes(b"%PDF-1.4")
