"""Parametric V3 Compact Closed Enclosure with Integrated MFRC522 RFID Mount.

Target Hardware:
  - 90x70 mm Perfboard (ESP32-S3 + XL4015 + DC 5.5mm Jack + 4P Domino + Pin Headers)
  - BTS7960 (IBT-2) 43A Motor Driver
  - MFRC522 (RC522) 13.56MHz RFID Reader mounted flush on lid underside
  - Dual 2020 Aluminum Extrusion mounting (20 mm VHB spine + compact M4/M5 T-nut tabs)

Generates:
  - Enclosure_V3_Base.stl / .3mf
  - Enclosure_V3_Lid_RFID.stl / .3mf
  - RFID_Clamp_Bar.stl / .3mf
  - Enclosure_V3_Print_Plate.3mf (all parts laid flat on Z=0, 100% support-free)
  - preview_v3_enclosure.png (4-panel dark-studio inspection)
"""

from __future__ import annotations

import math
from pathlib import Path
import xml.etree.ElementTree as ET
import zipfile

import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
import numpy as np
from shapely.geometry import Point, box
from shapely.ops import unary_union
import trimesh


OUT_DIR = Path(r"C:\Users\huy83\Downloads\OCR\cad_enclosure_v3_closed_rfid")


# ==============================================================================
# 1. V3 COMPACT CLOSED DIMENSIONS (mm) — ORIGIN (0,0) = PERFBOARD BOTTOM-LEFT
# ==============================================================================
PCB_W = 90.0
PCB_D = 70.0
PCB_T = 1.6

FLOOR_T = 2.0
STANDOFF_H = 4.6
PCB_Z0 = FLOOR_T + STANDOFF_H      # 6.6 mm
PCB_Z1 = PCB_Z0 + PCB_T            # 8.2 mm

WALL_T = 2.0
PART_T = 1.8
TOL_XY = 0.4
CORNER_R = 3.0

CTRL_X0 = -TOL_XY                  # -0.4 mm
CTRL_X1 = PCB_W + TOL_XY           # 90.4 mm
CTRL_Y0 = -TOL_XY                  # -0.4 mm
CTRL_Y1 = PCB_D + TOL_XY           # 70.4 mm

PART_X0 = CTRL_X1                  # 90.4 mm
PART_X1 = PART_X0 + PART_T         # 92.2 mm

BTS_BAY_W = 51.0
BTS_X0 = PART_X1                   # 92.2 mm
BTS_X1 = BTS_X0 + BTS_BAY_W        # 143.2 mm

OUT_X0 = CTRL_X0 - WALL_T          # -2.4 mm
OUT_X1 = BTS_X1 + WALL_T           # 145.2 mm (147.6 mm main width)
OUT_Y0 = CTRL_Y0 - WALL_T          # -2.4 mm
OUT_Y1 = CTRL_Y1 + WALL_T          # 72.4 mm (74.8 mm main depth)

BASE_H = 33.0                      # Unified base height
LID_T = 2.0
LID_TOP = BASE_H + LID_T           # 35.0 mm total height

# BTS7960 (50 x 50 mm)
BTS_MOD_CX = (BTS_X0 + BTS_X1) * 0.5  # 117.7 mm
BTS_MOD_CY = 24.8
BTS_PCB_Z0 = 17.6                  # Heatsink Z=2.6..17.6 clears 2.0mm floor by 0.6mm

# Thin RF-friendly Antenna Guard Nose (-Y front)
ANT_IN_X0, ANT_IN_X1 = 33.0, 56.5
ANT_IN_Y0 = -4.2
ANT_WALL = 1.6
ANT_OUT_X0, ANT_OUT_X1 = ANT_IN_X0 - ANT_WALL, ANT_IN_X1 + ANT_WALL
ANT_OUT_Y0 = ANT_IN_Y0 - ANT_WALL  # -5.8 mm

# 2020 Aluminum Extrusion Spine & Compact End Ears
RAIL_Y_CEN = 35.0
SPINE_Y0, SPINE_Y1 = 25.0, 45.0    # 20.0 mm flat VHB tape spine
EAR_LEN = 8.5
EAR_Y0, EAR_Y1 = 26.0, 44.0
EAR_THICK = 3.2

# 4 Outer-Corner M3 Lid Bosses (completely outside internal bays)
LID_CORNERS = [
    (OUT_X0, OUT_Y0),
    (OUT_X0, OUT_Y1),
    (OUT_X1, OUT_Y0),
    (OUT_X1, OUT_Y1),
]

# MFRC522 (39.5 x 59.8 mm) Mounted Flush on Lid Underside (Left Control Bay)
RFID_CX = 26.0
RFID_CY = 35.0
RFID_PKT_W = 40.4
RFID_PKT_D = 60.6
RFID_PKT_X0 = RFID_CX - RFID_PKT_W * 0.5   # 5.8 mm
RFID_PKT_X1 = RFID_CX + RFID_PKT_W * 0.5   # 46.2 mm
RFID_PKT_Y0 = RFID_CY - RFID_PKT_D * 0.5   # 4.7 mm
RFID_PKT_Y1 = RFID_CY + RFID_PKT_D * 0.5   # 65.3 mm
RFID_CEIL_Z = 33.8                         # 1.2 mm thin window above RC522
RFID_CRADLE_Z0 = 30.2                      # Cradle walls down to Z=30.2 mm
RFID_CRADLE_WALL = 1.6
RFID_CLAMP_BOSSES = [
    (RFID_PKT_X0 - 2.6, RFID_CY),          # (3.2, 35.0)
    (RFID_PKT_X1 + 2.6, RFID_CY),          # (48.8, 35.0)
]


# ==============================================================================
# 2. CSG / MESH PRIMITIVE HELPERS (MANIFOLD ENGINE)
# ==============================================================================
def box_m(x0: float, x1: float, y0: float, y1: float, z0: float, z1: float) -> trimesh.Trimesh:
    sx = abs(x1 - x0)
    sy = abs(y1 - y0)
    sz = abs(z1 - z0)
    m = trimesh.creation.box(extents=[sx, sy, sz])
    m.apply_translation([(x0 + x1) * 0.5, (y0 + y1) * 0.5, (z0 + z1) * 0.5])
    return m


def rounded_box_m(x0: float, x1: float, y0: float, y1: float, z0: float, z1: float, r: float) -> trimesh.Trimesh:
    poly = box(x0 + r, y0 + r, x1 - r, y1 - r).buffer(r, quad_segs=24)
    m = trimesh.creation.extrude_polygon(poly, height=z1 - z0)
    m.apply_translation([0.0, 0.0, z0])
    return m


def cyl_z(x: float, y: float, z0: float, z1: float, diameter: float, sections: int = 36) -> trimesh.Trimesh:
    h = z1 - z0
    m = trimesh.creation.cylinder(radius=diameter * 0.5, height=h, sections=sections)
    m.apply_translation([x, y, (z0 + z1) * 0.5])
    return m


def stadium_z(x0: float, x1: float, y: float, width: float, z0: float, z1: float) -> trimesh.Trimesh:
    r = width * 0.5
    poly = unary_union([Point(x0, y).buffer(r, quad_segs=20), Point(x1, y).buffer(r, quad_segs=20)]).convex_hull
    m = trimesh.creation.extrude_polygon(poly, height=z1 - z0)
    m.apply_translation([0.0, 0.0, z0])
    return m


def stadium_diag_z(
    cx: float, cy: float, dx: float, dy: float, half_len: float, width: float, z0: float, z1: float
) -> trimesh.Trimesh:
    L = math.hypot(dx, dy)
    ux, uy = dx / L, dy / L
    p1 = (cx - ux * half_len, cy - uy * half_len)
    p2 = (cx + ux * half_len, cy + uy * half_len)
    r = width * 0.5
    poly = unary_union([Point(p1).buffer(r, quad_segs=20), Point(p2).buffer(r, quad_segs=20)]).convex_hull
    m = trimesh.creation.extrude_polygon(poly, height=z1 - z0)
    m.apply_translation([0.0, 0.0, z0])
    return m


def csg_union(meshes: list[trimesh.Trimesh]) -> trimesh.Trimesh:
    if len(meshes) == 1:
        return meshes[0]
    return trimesh.boolean.union(meshes, engine="manifold", check_volume=False)


def csg_diff(target: trimesh.Trimesh, tools: list[trimesh.Trimesh]) -> trimesh.Trimesh:
    if not tools:
        return target
    tool_union = csg_union(tools)
    return trimesh.boolean.difference([target, tool_union], engine="manifold", check_volume=False)


def csg_intersect(a: trimesh.Trimesh, b: trimesh.Trimesh) -> trimesh.Trimesh:
    return trimesh.boolean.intersection([a, b], engine="manifold", check_volume=False)


# ==============================================================================
# 3. V3 PRINTABLE COMPONENTS
# ==============================================================================
def build_v3_base() -> trimesh.Trimesh:
    adds: list[trimesh.Trimesh] = []
    cuts: list[trimesh.Trimesh] = []

    # A. Unified Closed Outer Shell (rounded corners R=3.0 mm) + Antenna Guard Nose
    adds.append(rounded_box_m(OUT_X0, OUT_X1, OUT_Y0, OUT_Y1, 0.0, BASE_H, CORNER_R))
    adds.append(box_m(ANT_OUT_X0, ANT_OUT_X1, ANT_OUT_Y0, CTRL_Y0, 0.0, BASE_H))

    # B. Compact 2020 Extrusion End Ears (164.6 mm total span)
    adds.append(box_m(OUT_X0 - EAR_LEN, OUT_X0 + 0.5, EAR_Y0, EAR_Y1, 0.0, EAR_THICK))
    adds.append(box_m(OUT_X1 - 0.5, OUT_X1 + EAR_LEN, EAR_Y0, EAR_Y1, 0.0, EAR_THICK))
    cuts.append(stadium_z(OUT_X0 - 6.8, OUT_X0 - 4.2, RAIL_Y_CEN, 5.4, -0.5, EAR_THICK + 0.5))
    cuts.append(stadium_z(OUT_X1 + 4.2, OUT_X1 + 6.8, RAIL_Y_CEN, 5.4, -0.5, EAR_THICK + 0.5))

    # C. Interior Bays & Antenna Pocket
    cuts.append(box_m(CTRL_X0, CTRL_X1, CTRL_Y0, CTRL_Y1, FLOOR_T, BASE_H + 1.0))
    cuts.append(box_m(ANT_IN_X0, ANT_IN_X1, ANT_IN_Y0, CTRL_Y0 + 0.5, 6.0, BASE_H + 1.0))
    cuts.append(box_m(BTS_X0, BTS_X1, CTRL_Y0, CTRL_Y1, FLOOR_T, BASE_H + 1.0))

    # D. Subtle 0.25 mm 2020 Tape Alignment Grooves on Outer Bottom
    cuts.append(box_m(OUT_X0 - EAR_LEN, OUT_X1 + EAR_LEN, SPINE_Y0 - 0.2, SPINE_Y0 + 0.2, -0.1, 0.25))
    cuts.append(box_m(OUT_X0 - EAR_LEN, OUT_X1 + EAR_LEN, SPINE_Y1 - 0.2, SPINE_Y1 + 0.2, -0.1, 0.25))

    # E. Discreet BTS7960 Cooling Vents (2.2 mm narrow slots, zero supports)
    # 1. Bottom floor slots under heatsink (strictly outside Y=25..45 2020 spine)
    for sx in np.linspace(104.0, 131.0, 5):
        cuts.append(box_m(sx - 1.1, sx + 1.1, 9.0, 23.0, -0.5, FLOOR_T + 0.5))
    # 2. Right wall (+X) vertical cooling slots
    for sy in (12.0, 22.0, 32.0, 42.0):
        cuts.append(box_m(BTS_X1 - 0.5, OUT_X1 + 0.5, sy - 1.1, sy + 1.1, 6.0, 28.0))
    # 3. Rear wall (+Y, BTS bay) vertical cooling slots
    for sx in (102.0, 112.0, 122.0, 132.0):
        cuts.append(box_m(sx - 1.1, sx + 1.1, CTRL_Y1 - 0.5, OUT_Y1 + 0.5, 6.0, 28.0))

    # F. Bridged Port Cutouts (Closed top bar -> zero supports) + BTS Domino U-slot
    # 1. DC 5.5x2.1mm Jack (-Y front-left)
    cuts.append(box_m(4.0, 15.8, OUT_Y0 - 0.5, CTRL_Y0 + 0.5, 7.8, 20.8))
    # 2. Perfboard 4-Pin Domino (-Y front-right)
    cuts.append(box_m(62.5, 85.0, OUT_Y0 - 0.5, CTRL_Y0 + 0.5, 8.0, 19.2))
    # 3. Dual USB-C (+Y rear-center)
    cuts.append(box_m(32.0, 57.5, CTRL_Y1 - 0.5, OUT_Y1 + 0.5, 16.0, 24.4))
    # 4. Sensor / Servo Cable Exit (+Y rear-right)
    cuts.append(box_m(67.5, 86.0, CTRL_Y1 - 0.5, OUT_Y1 + 0.5, 18.0, 25.5))
    # 5. BTS7960 4-Pin Domino Open-Top U-Portal (-Y front)
    cuts.append(box_m(96.5, 139.5, OUT_Y0 - 0.5, CTRL_Y0 + 0.5, BTS_PCB_Z0 + 1.2, BASE_H + 1.0))

    # G. Internal Partition Wiring Pass-Through (PART_X0=90.4 .. PART_X1=92.2)
    cuts.append(box_m(PART_X0 - 0.5, PART_X1 + 0.5, 20.0, 66.0, 8.5, 28.0))

    # First carve the shell
    shell = csg_diff(csg_union(adds), cuts)

    # H. Internal Mounting Features & Corner M3 Bosses (added cleanly after hollowing)
    feat_adds: list[trimesh.Trimesh] = [shell]
    feat_cuts: list[trimesh.Trimesh] = []

    # 1. Perfboard 4 Standoffs (PCB_Z0 = 6.6 mm)
    for bx, by in [(86.5, 67.0), (86.4, 3.0)]:
        feat_adds.append(cyl_z(bx, by, FLOOR_T - 0.2, PCB_Z0, 5.4))
        feat_cuts.append(cyl_z(bx, by, FLOOR_T + 0.2, PCB_Z0 + 0.5, 2.85))
    for bx, by in [(3.5, 66.9), (3.1, 3.1)]:
        feat_adds.append(cyl_z(bx, by, FLOOR_T - 0.2, PCB_Z0, 4.8))
        feat_adds.append(cyl_z(bx, by, PCB_Z0 - 0.1, PCB_Z0 + 1.3, 2.4))

    # 2. BTS7960 4 Corner Posts + Diagonal M3 Slots + Outer Locator Stops
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            px = BTS_MOD_CX + sx * 20.6
            py = BTS_MOD_CY + sy * 20.6
            feat_adds.append(box_m(px - 3.5, px + 3.5, py - 3.5, py + 3.5, FLOOR_T - 0.2, BTS_PCB_Z0))
            feat_cuts.append(stadium_diag_z(px, py, sx, sy, 1.4, 2.9, 10.0, BTS_PCB_Z0 + 0.5))
    for ly0, ly1 in [(1.5, 7.5), (42.0, 48.0)]:
        feat_adds.append(box_m(BTS_X0 - 0.2, 94.2, ly0, ly1, BTS_PCB_Z0 - 2.0, BTS_PCB_Z0))
        feat_adds.append(box_m(BTS_X0 - 0.2, BTS_X0 + 0.4, ly0, ly1, BTS_PCB_Z0 - 0.2, BTS_PCB_Z0 + 2.0))
        feat_adds.append(box_m(BTS_X1 - 0.4, BTS_X1 + 0.2, ly0, ly1, BTS_PCB_Z0 - 2.0, BTS_PCB_Z0 + 2.0))

    # 3. 4 Outer-Corner M3 Lid Bosses (Z = 25.0 .. 33.0)
    for bx, by in LID_CORNERS:
        feat_adds.append(cyl_z(bx, by, 25.0, BASE_H, 5.6))
        feat_cuts.append(cyl_z(bx, by, 25.5, BASE_H + 0.5, 2.85))

    return csg_diff(csg_union(feat_adds), feat_cuts)


def build_v3_lid_rfid() -> trimesh.Trimesh:
    adds: list[trimesh.Trimesh] = []
    cuts: list[trimesh.Trimesh] = []

    # A. Unified Closed Lid Plate (Z = 33.0 .. 35.0 mm) + Antenna Nose Cover
    adds.append(rounded_box_m(OUT_X0, OUT_X1, OUT_Y0, OUT_Y1, BASE_H, LID_TOP, CORNER_R))
    adds.append(box_m(ANT_OUT_X0, ANT_OUT_X1, ANT_OUT_Y0, OUT_Y0 + 0.5, BASE_H, LID_TOP))

    # B. 4 Outer-Corner M3 Clearance Pads & Holes
    for bx, by in LID_CORNERS:
        adds.append(cyl_z(bx, by, BASE_H, LID_TOP, 5.6))
        cuts.append(cyl_z(bx, by, BASE_H - 0.5, LID_TOP + 0.5, 3.4))

    # C. Inner Perimeter Alignment Lip (Z = 31.5 .. 33.0, inset 0.25 mm from inner walls)
    lip_z0, lip_z1 = BASE_H - 1.5, BASE_H + 0.1
    # -X wall (split around RFID boss at Y=35)
    adds.append(box_m(CTRL_X0 + 0.25, CTRL_X0 + 1.65, 2.0, 30.0, lip_z0, lip_z1))
    adds.append(box_m(CTRL_X0 + 0.25, CTRL_X0 + 1.65, 40.0, 68.0, lip_z0, lip_z1))
    # +X wall
    adds.append(box_m(BTS_X1 - 1.65, BTS_X1 - 0.25, 4.0, 66.0, lip_z0, lip_z1))
    # +Y wall (split around USB-C / sensor exits and partition)
    adds.append(box_m(4.0, 29.0, CTRL_Y1 - 1.65, CTRL_Y1 - 0.25, lip_z0, lip_z1))
    adds.append(box_m(95.0, 139.0, CTRL_Y1 - 1.65, CTRL_Y1 - 0.25, lip_z0, lip_z1))

    # D. MFRC522 Cradle on Lid Underside (Left Control Bay, centered at (26, 35))
    # Outer cradle skirt extending down to Z = 30.2 mm
    adds.append(
        box_m(
            RFID_PKT_X0 - RFID_CRADLE_WALL,
            RFID_PKT_X1 + RFID_CRADLE_WALL,
            RFID_PKT_Y0 - RFID_CRADLE_WALL,
            RFID_PKT_Y1 + RFID_CRADLE_WALL,
            RFID_CRADLE_Z0,
            BASE_H + 0.2,
        )
    )
    # Hollow RFID pocket up to Z = 33.8 mm (leaves 1.2 mm thin RF window)
    cuts.append(box_m(RFID_PKT_X0, RFID_PKT_X1, RFID_PKT_Y0, RFID_PKT_Y1, RFID_CRADLE_Z0 - 0.5, RFID_CEIL_Z))
    # +Y opening (24 mm wide) for 8-pin right-angle header & SPI cable
    cuts.append(box_m(RFID_CX - 12.0, RFID_CX + 12.0, RFID_PKT_Y1 - 0.5, RFID_PKT_Y1 + RFID_CRADLE_WALL + 0.5, RFID_CRADLE_Z0 - 0.5, RFID_CEIL_Z))

    # 2 M2.5 Clamp Bosses flanking the RFID pocket
    for bx, by in RFID_CLAMP_BOSSES:
        adds.append(cyl_z(bx, by, RFID_CRADLE_Z0, BASE_H + 0.2, 5.0))
        cuts.append(cyl_z(bx, by, RFID_CRADLE_Z0 - 0.5, BASE_H + 0.2, 2.3))

    # E. Subtle 0.3 mm Engraved RFID Target Frame on Top Surface (Z = 34.7 .. 35.0)
    # Outer target rectangle + inner wave arcs
    t_z0, t_z1 = LID_TOP - 0.30, LID_TOP + 0.2
    cuts.append(box_m(RFID_CX - 15.0, RFID_CX + 15.0, RFID_CY - 22.0, RFID_CY - 21.0, t_z0, t_z1))
    cuts.append(box_m(RFID_CX - 15.0, RFID_CX + 15.0, RFID_CY + 21.0, RFID_CY + 22.0, t_z0, t_z1))
    cuts.append(box_m(RFID_CX - 15.0, RFID_CX - 14.0, RFID_CY - 22.0, RFID_CY + 22.0, t_z0, t_z1))
    cuts.append(box_m(RFID_CX + 14.0, RFID_CX + 15.0, RFID_CY - 22.0, RFID_CY + 22.0, t_z0, t_z1))
    for w_r in (4.0, 8.0, 12.0):
        cuts.append(box_m(RFID_CX - w_r, RFID_CX + w_r, RFID_CY + w_r - 0.5, RFID_CY + w_r + 0.5, t_z0, t_z1))
    cuts.append(cyl_z(RFID_CX, RFID_CY - 2.0, t_z0, t_z1, 3.0))

    return csg_diff(csg_union(adds), cuts)


def build_rfid_clamp_bar() -> trimesh.Trimesh:
    # Printed flat on bed; in assembly sits at Z = 28.4 .. 30.2 mm under the 2 M2.5 bosses
    bar = box_m(RFID_PKT_X0 - 5.4, RFID_PKT_X1 + 5.4, RFID_CY - 3.5, RFID_CY + 3.5, 28.4, 30.2)
    # Gentle center pressure pad (Z = 30.2 .. 32.1 -> 0.1 mm clearance to RC522 PCB)
    pad = box_m(RFID_CX - 14.0, RFID_CX + 14.0, RFID_CY - 3.5, RFID_CY + 3.5, 30.1, 32.1)
    holes = [cyl_z(bx, by, 28.0, 30.6, 2.9) for bx, by in RFID_CLAMP_BOSSES]
    return csg_diff(csg_union([bar, pad]), holes)


# ==============================================================================
# 4. REFERENCE HARDWARE GHOST MODELS (EXACT COLLISION CHECK)
# ==============================================================================
def build_reference_hardware() -> dict[str, trimesh.Trimesh]:
    items: dict[str, trimesh.Trimesh] = {}

    pcb = box_m(0.0, PCB_W, 0.0, PCB_D, PCB_Z0, PCB_Z1)
    pcb_holes = [cyl_z(hx, hy, PCB_Z0 - 0.5, PCB_Z1 + 0.5, 3.2) for hx, hy in [(3.5, 66.9), (86.5, 67.0), (3.1, 3.1), (86.4, 3.0)]]
    items["Perfboard_90x70"] = csg_diff(pcb, pcb_holes)

    items["Bottom_Soldered_Wires"] = csg_union([
        box_m(6.5, 82.5, 4.5, 11.5, PCB_Z0 - 4.0, PCB_Z0),
        box_m(6.5, 82.5, 58.0, 64.0, PCB_Z0 - 4.0, PCB_Z0),
        box_m(62.0, 85.0, 12.0, 57.0, PCB_Z0 - 3.0, PCB_Z0),
    ])

    items["DC_55_Jack_And_Plug"] = csg_union([
        box_m(5.3, 14.5, -0.8, 14.5, PCB_Z1, PCB_Z1 + 11.0),
        box_m(4.2, 15.6, -24.0, -0.8, PCB_Z1 + 0.2, PCB_Z1 + 12.2),
    ])

    items["XL4015_Module"] = csg_union([
        box_m(3.2, 28.2, 15.0, 68.1, PCB_Z1 + 1.5, PCB_Z1 + 15.6),
        cyl_z(2.8, 33.6, PCB_Z1 + 10.0, PCB_Z1 + 15.5, 3.0),
    ])

    items["ESP32_S3_And_USBC"] = csg_union([
        box_m(31.8, 57.2, 0.0, 65.5, PCB_Z1 + 6.5, PCB_Z1 + 15.2),
        box_m(34.8, 54.6, -3.7, 0.0, PCB_Z1 + 10.5, PCB_Z1 + 14.5),
        box_m(32.5, 57.0, 65.5, 88.0, PCB_Z1 + 8.5, PCB_Z1 + 15.4),
    ])

    items["Perfboard_4P_Domino"] = csg_union([
        box_m(63.5, 84.0, -0.3, 7.6, PCB_Z1, PCB_Z1 + 10.2),
        box_m(63.0, 84.5, -18.0, -0.3, PCB_Z1 + 1.0, PCB_Z1 + 9.0),
    ])

    items["Pin_Headers_And_Duponts"] = csg_union([
        box_m(72.5, 80.0, 14.0, 33.8, PCB_Z1, PCB_Z1 + 16.5),
        box_m(67.4, 85.0, 54.5, 64.5, PCB_Z1, PCB_Z1 + 16.5),
        box_m(67.2, 70.0, 35.4, 46.5, PCB_Z1, PCB_Z1 + 16.5),
    ])

    items["BTS7960_Module"] = csg_union([
        box_m(BTS_MOD_CX - 25.0, BTS_MOD_CX + 25.0, BTS_MOD_CY - 25.0, BTS_MOD_CY + 25.0, BTS_PCB_Z0, BTS_PCB_Z0 + 1.6),
        box_m(BTS_MOD_CX - 16.0, BTS_MOD_CX + 16.0, BTS_MOD_CY - 16.0, BTS_MOD_CY + 16.0, BTS_PCB_Z0 - 15.0, BTS_PCB_Z0),
        box_m(97.4, 138.4, 0.0, 10.5, BTS_PCB_Z0 + 1.6, BTS_PCB_Z0 + 14.0),
        box_m(96.9, 138.9, -18.0, 0.0, BTS_PCB_Z0 + 2.2, BTS_PCB_Z0 + 13.5),
    ])

    items["MFRC522_Module"] = csg_union([
        box_m(RFID_CX - 19.75, RFID_CX + 19.75, RFID_CY - 29.9, RFID_CY + 29.9, 32.2, 33.8),
        box_m(RFID_CX - 11.0, RFID_CX + 11.0, RFID_CY + 14.0, RFID_CY + 29.9, 28.0, 32.2),
    ])

    rail = box_m(-18.0, 162.0, RAIL_Y_CEN - 10.0, RAIL_Y_CEN + 10.0, -20.0, 0.0)
    rail = csg_diff(rail, [
        box_m(-19.0, 163.0, RAIL_Y_CEN - 3.1, RAIL_Y_CEN + 3.1, -3.5, 0.5),
        box_m(-19.0, 163.0, RAIL_Y_CEN - 3.1, RAIL_Y_CEN + 3.1, -20.5, -16.5),
        box_m(-19.0, 163.0, RAIL_Y_CEN - 10.5, RAIL_Y_CEN - 6.5, -13.1, -6.9),
        box_m(-19.0, 163.0, RAIL_Y_CEN + 6.5, RAIL_Y_CEN + 10.5, -13.1, -6.9),
    ])
    items["Extrusion_2020_Rail"] = rail

    return items


# ==============================================================================
# 5. EXPORT, PRINT PLATE & 3MF VERIFICATION
# ==============================================================================
def place_on_bed(mesh: trimesh.Trimesh, flip_x: bool = False, tx: float = 0.0, ty: float = 0.0) -> trimesh.Trimesh:
    m = mesh.copy()
    if flip_x:
        m.apply_transform(trimesh.transformations.rotation_matrix(math.pi, [1.0, 0.0, 0.0]))
    bmin = m.bounds[0]
    m.apply_translation([-bmin[0] + tx, -bmin[1] + ty, -bmin[2]])
    return m


def export_part(mesh: trimesh.Trimesh, name: str, flip_for_print: bool = False) -> None:
    print_mesh = place_on_bed(mesh, flip_x=flip_for_print)
    stl_path = OUT_DIR / f"{name}.stl"
    print_mesh.export(stl_path)

    scene = trimesh.Scene()
    scene.add_geometry(print_mesh, node_name=name, geom_name=name)
    threemf_path = OUT_DIR / f"{name}.3mf"
    with open(threemf_path, "wb") as f:
        f.write(trimesh.exchange.threemf.export_3MF(scene))


def export_print_plate(base: trimesh.Trimesh, lid: trimesh.Trimesh, clamp: trimesh.Trimesh) -> None:
    m_base = place_on_bed(base, flip_x=False, tx=0.0, ty=0.0)
    row2_y = float(m_base.bounds[1][1]) + 10.0
    m_lid = place_on_bed(lid, flip_x=True, tx=0.0, ty=row2_y)
    m_clamp = place_on_bed(clamp, flip_x=False, tx=float(m_lid.bounds[1][0]) + 8.0, ty=row2_y)

    scene = trimesh.Scene()
    scene.add_geometry(m_base, node_name="Enclosure_V3_Base", geom_name="Enclosure_V3_Base")
    scene.add_geometry(m_lid, node_name="Enclosure_V3_Lid_RFID", geom_name="Enclosure_V3_Lid_RFID")
    scene.add_geometry(m_clamp, node_name="RFID_Clamp_Bar", geom_name="RFID_Clamp_Bar")

    out_plate = OUT_DIR / "Enclosure_V3_Print_Plate.3mf"
    with open(out_plate, "wb") as f:
        f.write(trimesh.exchange.threemf.export_3MF(scene))

    b = scene.bounds
    print(f"Print Plate Bounds: X=0..{b[1][0]:.1f} mm, Y=0..{b[1][1]:.1f} mm, Z={b[0][2]:.3f}..{b[1][2]:.1f} mm")


# ==============================================================================
# 6. 4-PANEL DARK-STUDIO PREVIEW RENDERER
# ==============================================================================
def plot_mesh(ax, mesh: trimesh.Trimesh, facecolor: str, edgecolor: str = "#11161d", alpha: float = 1.0, lw: float = 0.08):
    tris = mesh.triangles
    coll = Poly3DCollection(tris, facecolors=facecolor, edgecolors=edgecolor, linewidths=lw, alpha=alpha)
    ax.add_collection3d(coll)


def set_axes_equal(ax, bounds: np.ndarray, pad: float = 4.0):
    mins, maxs = bounds[0], bounds[1]
    centers = (mins + maxs) * 0.5
    half = float(np.max(maxs - mins)) * 0.5 + pad
    ax.set_xlim(centers[0] - half, centers[0] + half)
    ax.set_ylim(centers[1] - half, centers[1] + half)
    ax.set_zlim(centers[2] - half, centers[2] + half)


def style_ax(ax, title: str):
    ax.set_facecolor("#12171e")
    ax.xaxis.pane.fill = False
    ax.yaxis.pane.fill = False
    ax.zaxis.pane.fill = False
    ax.xaxis.pane.set_edgecolor("#222b36")
    ax.yaxis.pane.set_edgecolor("#222b36")
    ax.zaxis.pane.set_edgecolor("#222b36")
    ax.tick_params(colors="#7c8b9b", labelsize=7)
    ax.set_title(title, color="#e6edf3", fontsize=10, fontweight="bold", pad=8)


def render_preview(base: trimesh.Trimesh, lid: trimesh.Trimesh, clamp: trimesh.Trimesh, hw: dict[str, trimesh.Trimesh]) -> None:
    fig = plt.figure(figsize=(15, 11), facecolor="#0d1117")

    # Panel 1: Assembled Closed Iso (showing RFID target & ports)
    ax1 = fig.add_subplot(221, projection="3d")
    style_ax(ax1, "1. Assembled V3 Closed Enclosure (147.6 x 74.8 x 35.0 mm)")
    plot_mesh(ax1, base, "#3b4450", alpha=0.98)
    plot_mesh(ax1, lid, "#4a78a8", alpha=0.88)
    plot_mesh(ax1, hw["Extrusion_2020_Rail"], "#8c96a2", alpha=0.35)
    ax1.view_init(elev=28, azim=-52)
    set_axes_equal(ax1, np.array([[-15.0, -10.0, -20.0], [160.0, 80.0, 38.0]]))

    # Panel 2: Open Base + Internal Hardware Ghosts
    ax2 = fig.add_subplot(222, projection="3d")
    style_ax(ax2, "2. Open Base & Hardware Fit (Perfboard 7x9 + BTS7960)")
    plot_mesh(ax2, base, "#3b4450", alpha=0.85)
    plot_mesh(ax2, hw["Perfboard_90x70"], "#2c8a4b", alpha=0.75)
    plot_mesh(ax2, hw["ESP32_S3_And_USBC"], "#2b6cb0", alpha=0.85)
    plot_mesh(ax2, hw["XL4015_Module"], "#2b6cb0", alpha=0.85)
    plot_mesh(ax2, hw["BTS7960_Module"], "#d97706", alpha=0.85)
    plot_mesh(ax2, hw["DC_55_Jack_And_Plug"], "#4b5563", alpha=0.75)
    plot_mesh(ax2, hw["Perfboard_4P_Domino"], "#10b981", alpha=0.75)
    ax2.view_init(elev=35, azim=-55)
    set_axes_equal(ax2, np.array([[-10.0, -10.0, 0.0], [155.0, 80.0, 36.0]]))

    # Panel 3: Lid Underside (flipped to show MFRC522 cradle + alignment lip)
    ax3 = fig.add_subplot(223, projection="3d")
    style_ax(ax3, "3. Lid Underside: Integrated MFRC522 Cradle (Print Orientation)")
    lid_flip = place_on_bed(lid, flip_x=True)
    clamp_flip = place_on_bed(clamp, flip_x=True)
    # align clamp over bosses after flip
    clamp_flip.apply_translation([
        lid_flip.bounds[0][0] - (OUT_X0),
        0.0,
        0.0,
    ])
    plot_mesh(ax3, lid_flip, "#4a78a8", alpha=0.95)
    ax3.view_init(elev=32, azim=-48)
    set_axes_equal(ax3, lid_flip.bounds)

    # Panel 4: Front-Side Elevation showing MFRC522 above ESP32/XL4015 air gap
    ax4 = fig.add_subplot(224, projection="3d")
    style_ax(ax4, "4. Vertical Stackup: MFRC522 (>=4.2 mm Gap Above ESP32/XL4015)")
    plot_mesh(ax4, base, "#3b4450", alpha=0.25, lw=0.02)
    plot_mesh(ax4, lid, "#4a78a8", alpha=0.30, lw=0.02)
    plot_mesh(ax4, clamp, "#e5e7eb", alpha=0.90)
    plot_mesh(ax4, hw["MFRC522_Module"], "#0ea5e9", alpha=0.92)
    plot_mesh(ax4, hw["ESP32_S3_And_USBC"], "#2563eb", alpha=0.88)
    plot_mesh(ax4, hw["XL4015_Module"], "#6366f1", alpha=0.88)
    plot_mesh(ax4, hw["BTS7960_Module"], "#d97706", alpha=0.88)
    ax4.view_init(elev=8, azim=-88)
    set_axes_equal(ax4, np.array([[-5.0, -5.0, 0.0], [150.0, 75.0, 38.0]]))

    plt.tight_layout()
    out_img = OUT_DIR / "preview_v3_enclosure.png"
    plt.savefig(out_img, dpi=180, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"Saved preview image: {out_img}")


# ==============================================================================
# 7. MAIN EXECUTION & AUTOMATED VERIFICATION
# ==============================================================================
def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Building V3 meshes...")
    base = build_v3_base()
    lid = build_v3_lid_rfid()
    clamp = build_rfid_clamp_bar()
    hw = build_reference_hardware()

    # 1. Watertight & Single-Shell Assertions
    print("=== MESH INTEGRITY CHECK ===")
    for name, m in [("Enclosure_V3_Base", base), ("Enclosure_V3_Lid_RFID", lid), ("RFID_Clamp_Bar", clamp)]:
        shells = len(m.split(only_watertight=False))
        print(f"  {name}: watertight={m.is_watertight}, shells={shells}, volume={m.volume:.1f} mm^3 ({m.volume*0.00124:.1f} g @100%)")
        assert m.is_watertight, f"{name} is not watertight!"
        assert shells == 1, f"{name} has {shells} shells!"

    # 2. Exact Boolean Interference Checks
    print("=== V3 INTERFERENCE CHECK ===")
    total_collision = 0.0
    parts = [("Enclosure_V3_Base", base), ("Enclosure_V3_Lid_RFID", lid), ("RFID_Clamp_Bar", clamp)]
    for hw_name, hw_mesh in hw.items():
        for p_name, p_mesh in parts:
            inter = csg_intersect(p_mesh, hw_mesh)
            vol = float(inter.volume) if not inter.is_empty else 0.0
            if vol > 0.01:
                total_collision += vol
                print(f"  [COLLISION] {p_name} <-> {hw_name}: {vol:.4f} mm^3")
    for i in range(len(parts)):
        for j in range(i + 1, len(parts)):
            inter = csg_intersect(parts[i][1], parts[j][1])
            vol = float(inter.volume) if not inter.is_empty else 0.0
            if vol > 0.01:
                total_collision += vol
                print(f"  [PART-COLLISION] {parts[i][0]} <-> {parts[j][0]}: {vol:.4f} mm^3")
    print(f"Total collision volume: {total_collision:.6f} mm^3")
    assert total_collision <= 0.01, f"Collision detected: {total_collision:.4f} mm^3"

    # 3. Export STL & 3MF
    export_part(base, "Enclosure_V3_Base", flip_for_print=False)
    export_part(lid, "Enclosure_V3_Lid_RFID", flip_for_print=True)
    export_part(clamp, "RFID_Clamp_Bar", flip_for_print=False)
    export_print_plate(base, lid, clamp)

    # 4. Render 4-panel verification preview
    render_preview(base, lid, clamp, hw)
    print("SUCCESS: V3 Compact Closed RFID Enclosure built and verified.")


if __name__ == "__main__":
    main()
