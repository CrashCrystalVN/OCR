# -*- coding: utf-8 -*-
"""Mode 3/5/6 rule bar, subject selectors, and class-quota CRUD mixin."""

from __future__ import annotations

import copy
import io
import logging
import math
import os
import queue
import re
import struct
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import cv2
import numpy as np
from PIL import Image
import customtkinter as ctk

from booksort.core.config import collect_app_config
from booksort.data import book_lookup as blookup
from booksort.data import drive_cache_sync as dsync
from booksort.hardware import camera_utils as cam_utils
from booksort.hardware import phone_cam_server as phone_cam
from booksort.hardware.route_tracker import get_route_tracker, resolve_app_route_ttl_s
from booksort.library import db as ldb
from booksort.ocr import core as core
from booksort.ui.log_formatter import (
    _LOG_PILL_STYLE,
    _friendly_bin_name,
    _friendly_via_label,
    format_friendly_log_entry,
)
from booksort.ui.theme import (
    C_AMBER, C_AMBER_H, C_BG, C_BORDER, C_CARD, C_EMERALD, C_EMERALD_H,
    C_HOVER, C_INDIGO, C_INDIGO_DK, C_INDIGO_DK_H, C_INDIGO_H, C_INK, C_MUTED,
    C_ROSE, C_ROSE_H, C_SIDEBAR, C_SKY, C_SKY_DK, C_SKY_DK_H, C_SKY_H,
    C_SURFACE, C_TEXT, MAX_HISTORY_ITEMS, PREVIEW_DISP_H, PREVIEW_DISP_W,
    PREVIEW_H, PREVIEW_W,
)
from booksort.vision import gemini_vision as gv

_LOG = logging.getLogger("booksort.ui.desktop_app")

class ModeRulesMixin:
    """Mode 3/5/6 rule bar, subject selectors, and class-quota CRUD mixin."""

    def _save_mode3_rules(self):
        for k, ent in self.m3_entries.items():
            self.custom_rules[k] = ent.get().strip()
        self._apply_custom_rules(self.custom_rules)
        self._save_config()
        self._update_bin_button_labels()
        self.log_ai("[Mode 3] Đã cập nhật quy tắc Mode 3!")

    def _apply_mode3_preset(self, preset: dict, label: str = ""):
        if hasattr(self, "m3_entries"):
            for k, ent in self.m3_entries.items():
                val = str((preset or {}).get(k, "") or "")
                ent.delete(0, "end")
                if val:
                    ent.insert(0, val)
        self.custom_rules.update({k: str((preset or {}).get(k, "") or "").strip() for k in ("bin1_name", "bin1_desc", "bin2_name", "bin2_desc", "bin3_name", "bin3_desc", "extra_prompt")})
        self._apply_custom_rules(self.custom_rules)
        self._save_config()
        self._update_bin_button_labels()
        self.log_ai(f"[Mode 3] Đã áp dụng mẫu quy tắc nhanh: {label or 'Mode 3'}")

    def _on_mode_rule_action(self):
        mk = getattr(self, "active_mode", "mode1")
        if mk == "mode4":
            self._switch_page("inventory")
        elif mk == "mode3":
            self._switch_page("ai")
            ep_ent = (getattr(self, "m3_entries", None) or {}).get("extra_prompt")
            if ep_ent is not None and hasattr(ep_ent, "_entry"):
                try:
                    ep_ent._entry.focus_set()
                except tk.TclError:
                    _LOG.debug("Bỏ qua lỗi (%s:4142)", __name__, exc_info=True)

    def _refresh_mode_rule_bar(self):
        bar = getattr(self, "mode_rule_bar", None)
        lbl = getattr(self, "mode_rule_lbl", None)
        btn = getattr(self, "btn_mode_rule_act", None)
        btn_row = getattr(self, "_op_btn_row", None)
        if bar is None or lbl is None or btn_row is None:
            return
        mk = getattr(self, "active_mode", "mode1")
        if mk in ("mode5", "mode6"):
            if bar.winfo_manager():
                bar.pack_forget()
            return
        if mk == "mode1":
            txt = "Đang chạy: 1R = Lớp 10  •  2R = Lớp 11  •  PASS = Lớp 12  •  Khác & vật lạ = Đi lùi"
            act_txt = ""
        elif mk == "mode2":
            txt = "Đang chạy: 1R = Tự nhiên  •  2R = Xã hội  •  PASS = Truyện & Khác  •  Vật lạ = Đi lùi"
            act_txt = ""
        elif mk == "mode3":
            b = self.current_bins
            n1 = self._short_bin_name(b["1R"][0], "1R")
            n2 = self._short_bin_name(b["2R"][0], "2R")
            n3 = self._short_bin_name(b["PASS"][0], "PASS")
            ep = str((getattr(self, "custom_rules", None) or {}).get("extra_prompt") or "").strip()
            ep_part = f"  •  Lưu ý: {(ep[:42] + '…') if len(ep) > 43 else ep}" if ep else ""
            txt = f"Tùy chỉnh: 1R = {n1}  •  2R = {n2}  •  PASS = {n3}{ep_part}"
            act_txt = "Sửa quy tắc"
        elif mk == "mode4":
            inv = getattr(self, "inventory", None)
            tot_cnt = 0
            if inv is not None and isinstance(getattr(inv, "data", None), dict):
                tot_cnt = sum(sum(int(v or 0) for v in gmap.values()) for gmap in inv.data.values() if isinstance(gmap, dict))
            txt = f"Kiểm kê tự động: 10 → 1R  •  11 → 2R  •  12 & Khác → PASS   |   Đã đếm: {tot_cnt} cuốn"
            act_txt = "Mở bảng"
        else:
            txt, act_txt = "", ""
        lbl.configure(text=txt)
        if hasattr(self, "ref_rule_lbl"):
            try:
                self.ref_rule_lbl.configure(text=txt.replace("Đang chạy:", "Quy tắc:"))
            except (tk.TclError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:4185)", __name__, exc_info=True)
        if btn is not None:
            if act_txt:
                btn.configure(text=act_txt)
                if not btn.winfo_manager():
                    btn.pack(side="right", padx=(4, 8), pady=4)
            elif btn.winfo_manager():
                btn.pack_forget()
        if not bar.winfo_manager():
            bar.pack(fill="x", padx=12, pady=(10, 0), before=getattr(self, "_op_manual_hdr", btn_row))

    def _refresh_mode5_ui(self):
        sr = getattr(self, "subject_rules", getattr(core, "DEFAULT_SUBJECT_RULES", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học", "bin3_subject": "Toán"}))
        s1 = sr.get("bin1_subject", "Vật Lí")
        s2 = sr.get("bin2_subject", "Hóa Học")
        s3 = sr.get("bin3_subject", "Toán")
        for w_name, val in (("m5_op_b1", s1), ("m5_op_b2", s2), ("m5_op_b3", s3), ("m5_ai_b1", s1), ("m5_ai_b2", s2), ("m5_ai_b3", s3)):
            w = getattr(self, w_name, None)
            if w is not None and w.get() != val:
                w.set(val)
        qb = getattr(self, "m5_quick_bar", None)
        btn_row = getattr(self, "_op_btn_row", None)
        if qb is not None and btn_row is not None:
            if getattr(self, "active_mode", "mode1") == "mode5":
                if not qb.winfo_manager():
                    qb.pack(fill="x", padx=12, pady=(10, 0), before=getattr(self, "_op_manual_hdr", btn_row))
            else:
                if qb.winfo_manager():
                    qb.pack_forget()
        m5_card = getattr(self, "_m5_ai_card", None)
        if m5_card is not None:
            if getattr(self, "active_mode", "mode1") == "mode5":
                m5_card.grid()
            else:
                m5_card.grid_remove()
        if hasattr(self, "_refresh_mode_rule_bar"):
            self._refresh_mode_rule_bar()

    def _on_m5_subject_changed(self, slot: str, val: str):
        cur = (
            core.normalize_subject_rules(getattr(self, "subject_rules", None))
            if hasattr(core, "normalize_subject_rules")
            else dict(getattr(self, "subject_rules", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học", "bin3_subject": "Toán"}))
        )
        other_tok = getattr(core, "SUBJECT_MODE_PASS_OTHER", "Các môn khác")
        old_val = cur.get(slot)
        nxt = dict(cur)
        nxt[slot] = val
        if val != other_tok:
            for k in ("bin1_subject", "bin2_subject", "bin3_subject"):
                if k != slot and nxt.get(k) == val:
                    if old_val and old_val != val and not (k in ("bin1_subject", "bin2_subject") and old_val == other_tok):
                        nxt[k] = old_val
                    else:
                        used = {nxt.get(x) for x in ("bin1_subject", "bin2_subject", "bin3_subject") if x != k}
                        fb = next(
                            (c for c in ("Vật Lí", "Hóa Học", "Toán", "Ngữ Văn", "Tiếng Anh", "Sinh Học", "Lịch Sử", "Địa Lí") if c not in used),
                            other_tok if k == "bin3_subject" else "Vật Lí",
                        )
                        nxt[k] = fb
        sr = self._apply_subject_rules(nxt)
        self._save_config()
        self._update_bin_button_labels()
        self._refresh_mode5_ui()
        threading.Thread(target=self._retrain_ml, daemon=True).start()
        self.log_ai(f"[Mode 5] 1R: {sr['bin1_subject']} | 2R: {sr['bin2_subject']} | PASS: {sr['bin3_subject']} | Khác: Đi lùi")

    def _save_mode5_rules(self):
        b1 = self.m5_ai_b1.get().strip() if hasattr(self, "m5_ai_b1") else "Vật Lí"
        b2 = self.m5_ai_b2.get().strip() if hasattr(self, "m5_ai_b2") else "Hóa Học"
        b3 = self.m5_ai_b3.get().strip() if hasattr(self, "m5_ai_b3") else "Toán"
        sr = self._apply_subject_rules({"bin1_subject": b1, "bin2_subject": b2, "bin3_subject": b3})
        self._save_config()
        self._update_bin_button_labels()
        self._refresh_mode5_ui()
        threading.Thread(target=self._retrain_ml, daemon=True).start()
        self.log_ai(f"[Mode 5] Đã lưu: 1R={sr['bin1_subject']} | 2R={sr['bin2_subject']} | PASS={sr['bin3_subject']} | Khác=Đi lùi")

    def _refresh_mode6_ui(self):
        with getattr(self, "_quota_lock", nullcontext()):
            cr = (
                core.normalize_class_quota_rules(getattr(self, "class_rules", None))
                if hasattr(core, "normalize_class_quota_rules")
                else copy.deepcopy(getattr(core, "DEFAULT_CLASS_QUOTA_RULES", {}))
            )
        ac = cr.get("active_class", "10/1")
        cls_map = cr.get("classes", {})
        cls_names = list(cls_map.keys()) or ["10/1"]
        cc = cls_map.get(ac, {})
        dm = (cr.get("done") or {}).get(ac, {})
        s1, t1 = cc.get("bin1_subject", "Vật Lí"), int(cc.get("bin1_target", 3) or 0)
        s2, t2 = cc.get("bin2_subject", "Hóa Học"), int(cc.get("bin2_target", 4) or 0)
        s3, t3 = cc.get("bin3_subject", "Toán"), int(cc.get("bin3_target", 6) or 0)
        d1, d2, d3 = int(dm.get(s1, 0) or 0), int(dm.get(s2, 0) or 0), int(dm.get(s3, 0) or 0)

        for menu_name in ("m6_op_cls", "m6_ai_cls"):
            m = getattr(self, menu_name, None)
            if m is not None:
                m.configure(values=cls_names)
                if m.get() != ac:
                    m.set(ac)

        sum_lbl = getattr(self, "m6_op_summary_lbl", None)
        if sum_lbl is not None:
            bc = cr.get("bin_classes") or {}
            c1 = bc.get("1R") or ac
            c2 = bc.get("2R") or ac
            c3 = bc.get("PASS") or ac
            td1, tt1, _ = core._class_quota_totals(cr, c1) if hasattr(core, "_class_quota_totals") else (0, 0, "")
            td2, tt2, _ = core._class_quota_totals(cr, c2) if hasattr(core, "_class_quota_totals") else (0, 0, "")
            td3, tt3, _ = core._class_quota_totals(cr, c3) if hasattr(core, "_class_quota_totals") else (0, 0, "")
            sum_lbl.configure(
                text=f"Tự động 3 lớp:  1R → {c1} ({td1}/{tt1})  •  2R → {c2} ({td2}/{tt2})  •  PASS → {c3} ({td3}/{tt3})  •  Đủ hết→Lùi"
            )

        prog_lbl = getattr(self, "m6_ai_progress_lbl", None)
        if prog_lbl is not None:
            tot_d = d1 + d2 + d3
            tot_t = t1 + t2 + t3
            prog_lbl.configure(
                text=f"Tiến độ lớp {ac} (Khối {cc.get('grade') or '?'}): {s1} {d1}/{t1}  •  {s2} {d2}/{t2}  •  {s3} {d3}/{t3}   |   Tổng: {tot_d}/{tot_t} cuốn"
            )

        for w_name, val in (("m6_ai_b1", s1), ("m6_ai_b2", s2), ("m6_ai_b3", s3)):
            w = getattr(self, w_name, None)
            if w is not None and w.get() != val:
                w.set(val)
        for e_name, val in (("m6_ai_t1", t1), ("m6_ai_t2", t2), ("m6_ai_t3", t3)):
            e = getattr(self, e_name, None)
            if e is not None:
                root = getattr(self, "root", None)
                focused = root.focus_get() if root is not None else None
                inner = getattr(e, "_entry", e)
                if focused is None or focused not in (e, inner):
                    if e.get().strip() != str(val):
                        e.delete(0, "end")
                        e.insert(0, str(val))
        sw = getattr(self, "m6_strict_grade_sw", None)
        if sw is not None:
            if cr.get("strict_grade", True):
                sw.select()
            else:
                sw.deselect()

        tree = getattr(self, "m6_tree", None)
        if tree is not None:
            for item in tree.get_children():
                tree.delete(item)
            for cname, cfg in cls_map.items():
                cdm = (cr.get("done") or {}).get(cname, {})
                cs1, ct1 = cfg["bin1_subject"], int(cfg["bin1_target"])
                cs2, ct2 = cfg["bin2_subject"], int(cfg["bin2_target"])
                cs3, ct3 = cfg["bin3_subject"], int(cfg["bin3_target"])
                cd1, cd2, cd3 = int(cdm.get(cs1, 0) or 0), int(cdm.get(cs2, 0) or 0), int(cdm.get(cs3, 0) or 0)
                c_label = f"{cname} *" if cname == ac else cname
                tree.insert("", "end", iid=cname, values=(
                    c_label, cfg.get("grade") or "-",
                    f"{cs1} ({cd1}/{ct1})", f"{cs2} ({cd2}/{ct2})", f"{cs3} ({cd3}/{ct3})",
                    f"{cd1 + cd2 + cd3}/{ct1 + ct2 + ct3}",
                ))
            if tree.exists(ac):
                try:
                    tree.selection_set(ac)
                except tk.TclError:
                    _LOG.debug("Bỏ qua lỗi (%s:4348)", __name__, exc_info=True)

        qb6 = getattr(self, "m6_quick_bar", None)
        btn_row = getattr(self, "_op_btn_row", None)
        if qb6 is not None and btn_row is not None:
            if getattr(self, "active_mode", "mode1") == "mode6":
                if not qb6.winfo_manager():
                    qb6.pack(fill="x", padx=12, pady=(10, 0), before=getattr(self, "_op_manual_hdr", btn_row))
            else:
                if qb6.winfo_manager():
                    qb6.pack_forget()
        m5_card = getattr(self, "_m5_ai_card", None)
        if m5_card is not None:
            if getattr(self, "active_mode", "mode1") == "mode5":
                m5_card.grid()
            else:
                m5_card.grid_remove()
        if hasattr(self, "_refresh_mode_rule_bar"):
            self._refresh_mode_rule_bar()

    def _on_m6_class_changed(self, class_name: str):
        with getattr(self, "_quota_lock", nullcontext()):
            cr = core.normalize_class_quota_rules(getattr(self, "class_rules", None))
            cname = str(class_name or "").strip().rstrip(" *")
            if cname in cr["classes"]:
                cr["active_class"] = cname
            self._apply_class_rules(cr)
        self._save_config()
        self._update_bin_button_labels()
        self._refresh_mode6_ui()
        threading.Thread(target=self._retrain_ml, daemon=True).start()
        cc = cr["classes"][cr["active_class"]]
        self.log_ai(
            f"[Mode 6] Chuyển lớp {cr['active_class']}: 1R={cc['bin1_subject']} ({cc['bin1_target']}) | "
            f"2R={cc['bin2_subject']} ({cc['bin2_target']}) | PASS={cc['bin3_subject']} ({cc['bin3_target']})"
        )

    def _on_m6_tree_select(self, _event=None):
        tree = getattr(self, "m6_tree", None)
        if tree is None:
            return
        sel = tree.selection()
        if sel:
            self._on_m6_class_changed(sel[0])

    def _save_mode6_rules(self):
        def _parse_qty(ent, fb):
            try:
                return max(0, min(9999, int(float(ent.get().strip()))))
            except (ValueError, TypeError, AttributeError, tk.TclError):
                return fb
        with getattr(self, "_quota_lock", nullcontext()):
            cr = core.normalize_class_quota_rules(getattr(self, "class_rules", None))
            ac = self.m6_ai_cls.get().strip() if hasattr(self, "m6_ai_cls") else cr["active_class"]
            if ac not in cr["classes"]:
                ac = cr["active_class"]
            b1 = self.m6_ai_b1.get().strip() if hasattr(self, "m6_ai_b1") else "Vật Lí"
            b2 = self.m6_ai_b2.get().strip() if hasattr(self, "m6_ai_b2") else "Hóa Học"
            b3 = self.m6_ai_b3.get().strip() if hasattr(self, "m6_ai_b3") else "Toán"
            t1 = _parse_qty(getattr(self, "m6_ai_t1", None), cr["classes"][ac]["bin1_target"])
            t2 = _parse_qty(getattr(self, "m6_ai_t2", None), cr["classes"][ac]["bin2_target"])
            t3 = _parse_qty(getattr(self, "m6_ai_t3", None), cr["classes"][ac]["bin3_target"])
            cr["active_class"] = ac
            cr["strict_grade"] = bool(self.m6_strict_grade_sw.get()) if hasattr(self, "m6_strict_grade_sw") else True
            cr["is_sample_template"] = False
            cr["classes"][ac] = {
                "grade": core.parse_class_grade(ac) or cr["classes"][ac].get("grade", ""),
                "bin1_subject": b1, "bin1_target": t1,
                "bin2_subject": b2, "bin2_target": t2,
                "bin3_subject": b3, "bin3_target": t3,
            }
            norm_cr = self._apply_class_rules(cr)
        self._save_config()
        self._update_bin_button_labels()
        self._refresh_mode6_ui()
        threading.Thread(target=self._retrain_ml, daemon=True).start()
        cc = norm_cr["classes"][norm_cr["active_class"]]
        self.log_ai(
            f"[Mode 6] Đã lưu lớp {norm_cr['active_class']}: 1R={cc['bin1_subject']}({cc['bin1_target']}) | "
            f"2R={cc['bin2_subject']}({cc['bin2_target']}) | PASS={cc['bin3_subject']}({cc['bin3_target']})"
        )

    def _add_m6_class(self):
        ent = getattr(self, "m6_new_cls_entry", None)
        cname = ent.get().strip()[:32] if ent is not None else ""
        if not cname:
            self.log_ai("[Mode 6] Vui lòng nhập tên lớp mới (VD: 10/4, 11/1...)")
            return
        with getattr(self, "_quota_lock", nullcontext()):
            cr = core.normalize_class_quota_rules(getattr(self, "class_rules", None))
            cur_cc = cr["classes"].get(cr["active_class"], {})
            if cname not in cr["classes"]:
                cr["classes"][cname] = {
                    "grade": core.parse_class_grade(cname),
                    "bin1_subject": cur_cc.get("bin1_subject", "Vật Lí"), "bin1_target": int(cur_cc.get("bin1_target", 3)),
                    "bin2_subject": cur_cc.get("bin2_subject", "Hóa Học"), "bin2_target": int(cur_cc.get("bin2_target", 4)),
                    "bin3_subject": cur_cc.get("bin3_subject", "Toán"), "bin3_target": int(cur_cc.get("bin3_target", 6)),
                }
                cr["done"][cname] = {}
            cr["active_class"] = cname
            cr["is_sample_template"] = False
            self._apply_class_rules(cr)
        if ent is not None:
            ent.delete(0, "end")
        self._save_config()
        self._update_bin_button_labels()
        self._refresh_mode6_ui()
        self.log_ai(f"[Mode 6] Đã thêm & chuyển sang lớp {cname}")

    def _delete_m6_class(self):
        with getattr(self, "_quota_lock", nullcontext()):
            cr = core.normalize_class_quota_rules(getattr(self, "class_rules", None))
            if len(cr["classes"]) <= 1:
                self.log_ai("[Mode 6] Cần giữ lại ít nhất 1 lớp trong bảng định mức")
                return
            ac = cr["active_class"]
            cr["classes"].pop(ac, None)
            cr["done"].pop(ac, None)
            cr["active_class"] = next(iter(cr["classes"]))
            cr["is_sample_template"] = False
            norm_cr = self._apply_class_rules(cr)
        self._save_config()
        self._update_bin_button_labels()
        self._refresh_mode6_ui()
        self.log_ai(f"[Mode 6] Đã xóa lớp {ac}, chuyển sang lớp {norm_cr['active_class']}")

    def _reset_m6_active_done(self):
        with getattr(self, "_quota_lock", nullcontext()):
            cr = core.normalize_class_quota_rules(getattr(self, "class_rules", None))
            for cname, cc in cr["classes"].items():
                cr["done"][cname] = {
                    cc["bin1_subject"]: 0,
                    cc["bin2_subject"]: 0,
                    cc["bin3_subject"]: 0,
                }
            self._apply_class_rules(cr)
        self._save_config()
        self._update_bin_button_labels()
        self._refresh_mode6_ui()
        self.log_ai("[Mode 6] Đã đặt lại tiến độ cả 3 lớp về 0 cuốn")

    def _export_m6_csv(self):
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")], initialfile="dinh_muc_chia_lop_mode6.csv")
        if not path:
            return
        with getattr(self, "_quota_lock", nullcontext()):
            cr_snap = copy.deepcopy(getattr(self, "class_rules", None))
        core.export_class_rules_csv(cr_snap, path)
        messagebox.showinfo("Xuất CSV Mode 6", f"Đã xuất bảng định mức theo lớp tại:\n{path}")

    def _import_m6_csv(self):
        path = filedialog.askopenfilename(filetypes=[("CSV", "*.csv")])
        if not path:
            return
        try:
            with getattr(self, "_quota_lock", nullcontext()):
                imp = core.import_class_rules_csv(path, existing_rules=getattr(self, "class_rules", None))
                self._apply_class_rules(imp)
            self._save_config()
            self._update_bin_button_labels()
            self._refresh_mode6_ui()
            self.log_ai(f"[Mode 6] Đã nhập CSV định mức ({len(imp['classes'])} lớp)")
        except (OSError, ValueError, TypeError, KeyError, UnicodeError) as e:
            messagebox.showerror("Lỗi nhập CSV", str(e))

