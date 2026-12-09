"""Parametric V4 Ergonomic Angled-RFID Closed Console Enclosure.

Fixes & Upgrades over V3:
  1. Ergonomic 45-deg angled MFRC522 RFID face (landscape 59.8 x 39.5 mm facing user -Y).
  2. Zero HC-49S crystal interference: 4.2 mm internal standoff rails behind a 1.2 mm RF window
     (5.4 mm total card-to-PCB distance; clears 3.5-4.0 mm crystal cleanly).
  3. Full BTS7960 heatsink (15 mm) + tall vertical 8-pin header & DuPont jumpers (46 mm) headroom:
     Base height = 26.0 mm (BTS PCB at Z=18.0 mm), Lid top = 60.0 mm (Z_inner = 58.0 mm).
  4. 100% support-free 3D printing: Lid flips upside-down onto its flat Z=60.0 mm top deck.

Generates:
  - Enclosure_V4_Base.stl / .3mf
  - Enclosure_V4_Lid_Console.stl / .3mf
  - RFID_Retainer_Clip.stl / .3mf
  - Enclosure_V4_Print_Plate.3mf
  - preview_v4_enclosure.png
"""

from __future__ import annotations

import math
from pathlib import Path

import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
import numpy as np
from shapely.geometry import Point, Polygon, box
from shapely.ops import unary_union
import trimesh


OUT_DIR = Path(r"C:\Users\huy83\Downloads\OCR\cad_enclosure_v4_angled_rfid")
SQRT2 = math.sqrt(2.0)


# ==============================================================================
# 1. V4 EXACT DIMENSIONS (mm) — ORIGIN (0,0) = PERFBOARD BOTTOM-LEFT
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

BASE_H = 26.0                      # Base rim Z = 26.0 mm (UNCHANGED)
LID_TOP = 52.5                     # Low-profile flat top deck Z = 52.5 mm (Z_inner = 50.5 mm, -7.5 mm vs V4.0)

# BTS7960 (50 x 50 mm)
BTS_MOD_CX = (BTS_X0 + BTS_X1) * 0.5  # 117.7 mm
BTS_MOD_CY = 24.8
BTS_PCB_Z0 = 18.0                  # 16.0 mm plenum above Z=2.0 floor for 15.0 mm heatsink

# Thin RF-friendly Antenna Guard Nose (-Y front)
ANT_IN_X0, ANT_IN_X1 = 33.0, 56.5
ANT_IN_Y0 = -4.2
ANT_WALL = 1.6
ANT_OUT_X0, ANT_OUT_X1 = ANT_IN_X0 - ANT_WALL, ANT_IN_X1 + ANT_WALL
ANT_OUT_Y0 = ANT_IN_Y0 - ANT_WALL  # -5.8 mm

# 2020 Aluminum Extrusion Spine & Compact End Ears
RAIL_Y_CEN = 35.0
SPINE_Y0, SPINE_Y1 = 25.0, 45.0
EAR_LEN = 8.5
EAR_Y0, EAR_Y1 = 26.0, 44.0
EAR_THICK = 3.2

# 4 Outer-Corner M3 Bosses
LID_CORNERS = [
    (OUT_X0, OUT_Y0),
    (OUT_X0, OUT_Y1),
    (OUT_X1, OUT_Y0),
    (OUT_X1, OUT_Y1),
]

# 35-deg Low-Profile Sloped Console Geometry
SLOPE_DEG = 35.0
SLOPE_RAD = math.radians(SLOPE_DEG)
SIN_S = math.sin(SLOPE_RAD)        # 0.573576
COS_S = math.cos(SLOPE_RAD)        # 0.819152
TAN_S = math.tan(SLOPE_RAD)        # 0.700208
CTRL_FRONT_LIP_Z = 28.5            # 35-deg slope from (-2.4, 28.5) to (Y=31.88, Z=52.5) -> 41.84 mm
BTS_FRONT_LIP_Z = 35.0             # 35-deg slope from (-2.4, 35.0) to (Y=22.59, Z=52.5)
CTRL_TOP_Y = OUT_Y0 + (LID_TOP - CTRL_FRONT_LIP_Z) / TAN_S  # 31.88 mm
BTS_TOP_Y = OUT_Y0 + (LID_TOP - BTS_FRONT_LIP_Z) / TAN_S    # 22.59 mm

# MFRC522 (59.8 x 39.5 x 1.6 mm) Landscape on 35-deg Left Slope
RFID_CX = 43.0                     # X = 13.1 .. 72.9 mm (pocket 12.6 .. 73.4 mm)
RFID_PCB_W = 59.8
RFID_PCB_H = 39.5
RFID_PKT_W = 60.8
RFID_PKT_X0 = RFID_CX - RFID_PKT_W * 0.5   # 12.6 mm
RFID_PKT_X1 = RFID_CX + RFID_PKT_W * 0.5   # 73.4 mm
RFID_S0 = 0.8
RFID_S1 = 41.2                             # 40.4 mm pocket height along 35-deg slope
RFID_WIN_T = 1.2                           # Thin 1.2 mm RF tap window (n = -1.2 .. 0.0)
RFID_STANDOFF_N = -5.4                     # 4.2 mm inward from RF window -> clears 3.8 mm crystal!
RFID_PCB_BACK_N = -7.0                     # 1.6 mm thick PCB (n = -7.0 .. -5.4)
RFID_BOSS_XS = [8.8, 77.2]
RFID_BOSS_S = 8.5


# ==============================================================================
# 2. CSG / MESH PRIMITIVE HELPERS (MANIFOLD ENGINE)
# ==============================================================================
def box_m(x0: float, x1: float, y0: float, y1: float, z0: float, z1: float) -> trimesh.Trimesh:
    m = trimesh.creation.box(extents=[abs(x1 - x0), abs(y1 - y0), abs(z1 - z0)])
    m.apply_translation([(x0 + x1) * 0.5, (y0 + y1) * 0.5, (z0 + z1) * 0.5])
    return m


def rounded_box_m(x0: float, x1: float, y0: float, y1: float, z0: float, z1: float, r: float) -> trimesh.Trimesh:
    poly = box(x0 + r, y0 + r, x1 - r, y1 - r).buffer(r, quad_segs=24)
    m = trimesh.creation.extrude_polygon(poly, height=z1 - z0)
    m.apply_translation([0.0, 0.0, z0])
    return m


def extrude_yz_along_x(yz_pts: list[tuple[float, float]], x0: float, x1: float) -> trimesh.Trimesh:
    """Extrude a 2D polygon defined in (Y, Z) along X from x0 to x1."""
    poly = Polygon(yz_pts)
    m = trimesh.creation.extrude_polygon(poly, height=x1 - x0)
    # extrude_polygon extrudes (u, v) along +w: (u, v, w) -> we want (X=w+x0, Y=u, Z=v)
    verts = m.vertices.copy()
    new_verts = np.column_stack([verts[:, 2] + x0, verts[:, 0], verts[:, 1]])
    m.vertices = new_verts
    # Check orientation: (u, v, w) -> (w, u, v) is an even cyclic permutation (det = +1)
    m.fix_normals()
    return m


def cyl_z(x: float, y: float, z0: float, z1: float, diameter: float, sections: int = 36) -> trimesh.Trimesh:
    m = trimesh.creation.cylinder(radius=diameter * 0.5, height=z1 - z0, sections=sections)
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


def slope_matrix() -> np.ndarray:
    """Right-handed transform from local (x, s, n) to world (X, Y, Z).
    Origin of (x, s, n) is (0, Y=OUT_Y0, Z=CTRL_FRONT_LIP_Z), tilted at SLOPE_DEG (35 deg).
    """
    mat = np.eye(4)
    mat[:3, 0] = [1.0, 0.0, 0.0]
    mat[:3, 1] = [0.0, COS_S, SIN_S]
    mat[:3, 2] = [0.0, -SIN_S, COS_S]
    mat[:3, 3] = [0.0, OUT_Y0, CTRL_FRONT_LIP_Z]
    return mat


def slope_box(x0: float, x1: float, s0: float, s1: float, n0: float, n1: float) -> trimesh.Trimesh:
    m = box_m(x0, x1, s0, s1, n0, n1)
    m.apply_transform(slope_matrix())
    return m


def slope_cyl_n(x: float, s: float, n0: float, n1: float, diameter: float) -> trimesh.Trimesh:
    m = cyl_z(x, s, n0, n1, diameter)
    m.apply_transform(slope_matrix())
    return m


def csg_union(meshes: list[trimesh.Trimesh]) -> trimesh.Trimesh:
    if len(meshes) == 1:
        return meshes[0]
    return trimesh.boolean.union(meshes, engine="manifold", check_volume=False)


def csg_diff(target: trimesh.Trimesh, tools: list[trimesh.Trimesh]) -> trimesh.Trimesh:
    if not tools:
        return target
    return trimesh.boolean.difference([target, csg_union(tools)], engine="manifold", check_volume=False)


def csg_intersect(a: trimesh.Trimesh, b: trimesh.Trimesh) -> trimesh.Trimesh:
    return trimesh.boolean.intersection([a, b], engine="manifold", check_volume=False)


# ==============================================================================
# 3. V4 PRINTABLE COMPONENTS
# ==============================================================================
def build_v4_base() -> trimesh.Trimesh:
    adds: list[trimesh.Trimesh] = []
    cuts: list[trimesh.Trimesh] = []

    # A. Outer Shell + Antenna Guard Nose
    adds.append(rounded_box_m(OUT_X0, OUT_X1, OUT_Y0, OUT_Y1, 0.0, BASE_H, CORNER_R))
    adds.append(box_m(ANT_OUT_X0, ANT_OUT_X1, ANT_OUT_Y0, CTRL_Y0, 0.0, BASE_H))

    # B. Compact 2020 End Ears
    adds.append(box_m(OUT_X0 - EAR_LEN, OUT_X0 + 0.5, EAR_Y0, EAR_Y1, 0.0, EAR_THICK))
    adds.append(box_m(OUT_X1 - 0.5, OUT_X1 + EAR_LEN, EAR_Y0, EAR_Y1, 0.0, EAR_THICK))
    cuts.append(stadium_z(OUT_X0 - 6.8, OUT_X0 - 4.2, RAIL_Y_CEN, 5.4, -0.5, EAR_THICK + 0.5))
    cuts.append(stadium_z(OUT_X1 + 4.2, OUT_X1 + 6.8, RAIL_Y_CEN, 5.4, -0.5, EAR_THICK + 0.5))

    # C. Interior Pockets
    cuts.append(box_m(CTRL_X0, CTRL_X1, CTRL_Y0, CTRL_Y1, FLOOR_T, BASE_H + 1.0))
    cuts.append(box_m(ANT_IN_X0, ANT_IN_X1, ANT_IN_Y0, CTRL_Y0 + 0.5, 6.0, BASE_H + 1.0))
    cuts.append(box_m(BTS_X0, BTS_X1, CTRL_Y0, CTRL_Y1, FLOOR_T, BASE_H + 1.0))

    # D. 2020 Tape Alignment Grooves
    cuts.append(box_m(OUT_X0 - EAR_LEN, OUT_X1 + EAR_LEN, SPINE_Y0 - 0.2, SPINE_Y0 + 0.2, -0.1, 0.25))
    cuts.append(box_m(OUT_X0 - EAR_LEN, OUT_X1 + EAR_LEN, SPINE_Y1 - 0.2, SPINE_Y1 + 0.2, -0.1, 0.25))

    # E. BTS7960 Lower Cooling Vents (2.2 mm slots)
    for sx in np.linspace(104.0, 131.0, 5):
        cuts.append(box_m(sx - 1.1, sx + 1.1, 9.0, 23.0, -0.5, FLOOR_T + 0.5))
    for sy in (12.0, 22.0, 32.0, 42.0):
        cuts.append(box_m(BTS_X1 - 0.5, OUT_X1 + 0.5, sy - 1.1, sy + 1.1, 5.0, 23.0))
    for sx in (102.0, 112.0, 122.0, 132.0):
        cuts.append(box_m(sx - 1.1, sx + 1.1, CTRL_Y1 - 0.5, OUT_Y1 + 0.5, 5.0, 23.0))

    # F. Port Cutouts
    cuts.append(box_m(4.0, 15.8, OUT_Y0 - 0.5, CTRL_Y0 + 0.5, 7.8, 20.8))           # DC 5.5mm Jack
    cuts.append(box_m(62.5, 85.0, OUT_Y0 - 0.5, CTRL_Y0 + 0.5, 8.0, 19.2))          # Perfboard 4P Domino
    cuts.append(box_m(32.0, 57.5, CTRL_Y1 - 0.5, OUT_Y1 + 0.5, 16.0, 24.4))         # Dual USB-C
    cuts.append(box_m(67.5, 86.0, CTRL_Y1 - 0.5, OUT_Y1 + 0.5, 18.0, BASE_H + 1.0)) # Sensor/Servo U-slot
    cuts.append(box_m(96.5, 139.5, OUT_Y0 - 0.5, CTRL_Y0 + 0.5, BTS_PCB_Z0 + 1.2, BASE_H + 1.0)) # BTS Domino U-slot

    # G. Internal Partition Wiring Pass-Through
    cuts.append(box_m(PART_X0 - 0.5, PART_X1 + 0.5, 20.0, 66.0, 8.5, BASE_H + 1.0))

    shell = csg_diff(csg_union(adds), cuts)

    # H. Standoffs, BTS7960 Posts & Corner Bosses
    feat_adds: list[trimesh.Trimesh] = [shell]
    feat_cuts: list[trimesh.Trimesh] = []

    for bx, by in [(86.5, 67.0), (86.4, 3.0)]:
        feat_adds.append(cyl_z(bx, by, FLOOR_T - 0.2, PCB_Z0, 5.4))
        feat_cuts.append(cyl_z(bx, by, FLOOR_T + 0.2, PCB_Z0 + 0.5, 2.85))
    for bx, by in [(3.5, 66.9), (3.1, 3.1)]:
        feat_adds.append(cyl_z(bx, by, FLOOR_T - 0.2, PCB_Z0, 4.8))
        feat_adds.append(cyl_z(bx, by, PCB_Z0 - 0.1, PCB_Z0 + 1.3, 2.4))

    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            px = BTS_MOD_CX + sx * 20.6
            py = BTS_MOD_CY + sy * 20.6
            feat_adds.append(box_m(px - 3.5, px + 3.5, py - 3.5, py + 3.5, FLOOR_T - 0.2, BTS_PCB_Z0))
            feat_cuts.append(stadium_diag_z(px, py, sx, sy, 1.4, 2.9, 10.5, BTS_PCB_Z0 + 0.5))
    for ly0, ly1 in [(1.5, 7.5), (42.0, 48.0)]:
        feat_adds.append(box_m(BTS_X0 - 0.2, 94.2, ly0, ly1, BTS_PCB_Z0 - 2.0, BTS_PCB_Z0))
        feat_adds.append(box_m(BTS_X0 - 0.2, BTS_X0 + 0.4, ly0, ly1, BTS_PCB_Z0 - 0.2, BTS_PCB_Z0 + 2.0))
        feat_adds.append(box_m(BTS_X1 - 0.4, BTS_X1 + 0.2, ly0, ly1, BTS_PCB_Z0 - 2.0, BTS_PCB_Z0 + 2.0))

    for bx, by in LID_CORNERS:
        feat_adds.append(cyl_z(bx, by, 18.5, BASE_H, 5.6))
        feat_cuts.append(cyl_z(bx, by, 19.0, BASE_H + 0.5, 2.85))

    return csg_diff(csg_union(feat_adds), feat_cuts)


def build_v4_lid_console() -> trimesh.Trimesh:
    adds: list[trimesh.Trimesh] = []
    cuts: list[trimesh.Trimesh] = []

    # A. Unified Low-Profile Sloped-Console Outer Shell (Left 35-deg RFID + Right 35-deg BTS meeting at Z=52.5)
    left_yz = [
        (OUT_Y0, BASE_H),
        (OUT_Y1, BASE_H),
        (OUT_Y1, LID_TOP),
        (CTRL_TOP_Y, LID_TOP),
        (OUT_Y0, CTRL_FRONT_LIP_Z),
    ]
    right_yz = [
        (OUT_Y0, BASE_H),
        (OUT_Y1, BASE_H),
        (OUT_Y1, LID_TOP),
        (BTS_TOP_Y, LID_TOP),
        (OUT_Y0, BTS_FRONT_LIP_Z),
    ]
    raw_outer = csg_union([
        extrude_yz_along_x(left_yz, OUT_X0, PART_X1 + 0.2),
        extrude_yz_along_x(right_yz, PART_X1 - 0.2, OUT_X1),
    ])
    # Trim outer XY footprint cleanly to rounded rectangle R=3.0 mm
    xy_mask = rounded_box_m(OUT_X0, OUT_X1, OUT_Y0, OUT_Y1, BASE_H - 1.0, LID_TOP + 1.0, CORNER_R)
    outer_shell = csg_intersect(raw_outer, xy_mask)
    adds.append(outer_shell)

    # Antenna nose flat cap (Z = 26.0 .. 28.0 mm)
    adds.append(box_m(ANT_OUT_X0, ANT_OUT_X1, ANT_OUT_Y0, OUT_Y0 + 0.5, BASE_H, BASE_H + 2.0))

    # B. Hollow Interior (2.0 mm wall thickness)
    # Shift slope inward by WALL_T: Z_in_at_CTRL_Y0 = FRONT_LIP_Z + WALL_T*TAN_S - WALL_T/COS_S
    dz_shift = WALL_T * TAN_S - WALL_T / COS_S
    ctrl_in_z0 = CTRL_FRONT_LIP_Z + dz_shift
    bts_in_z0 = BTS_FRONT_LIP_Z + dz_shift
    ctrl_in_top_y = CTRL_Y0 + (LID_TOP - WALL_T - ctrl_in_z0) / TAN_S
    bts_in_top_y = CTRL_Y0 + (LID_TOP - WALL_T - bts_in_z0) / TAN_S
    left_in_yz = [
        (CTRL_Y0, BASE_H - 1.0),
        (CTRL_Y1, BASE_H - 1.0),
        (CTRL_Y1, LID_TOP - WALL_T),
        (ctrl_in_top_y, LID_TOP - WALL_T),
        (CTRL_Y0, ctrl_in_z0),
    ]
    right_in_yz = [
        (CTRL_Y0, BASE_H - 1.0),
        (CTRL_Y1, BASE_H - 1.0),
        (CTRL_Y1, LID_TOP - WALL_T),
        (bts_in_top_y, LID_TOP - WALL_T),
        (CTRL_Y0, bts_in_z0),
    ]
    cuts.append(extrude_yz_along_x(left_in_yz, CTRL_X0, PART_X1 + 0.2))
    cuts.append(extrude_yz_along_x(right_in_yz, PART_X1 - 0.2, BTS_X1))

    # C. Thin RF Tap Window over MFRC522 (from n=-2.0 to n=-1.2 -> leaves 1.2 mm thin wall!)
    cuts.append(slope_box(RFID_PKT_X0, RFID_PKT_X1, RFID_S0, RFID_S1, -2.5, -RFID_WIN_T))

    # D. BTS7960 4P Domino Upper Arch Cutout (-Y front, Z = 25.5 .. 33.5 mm)
    cuts.append(box_m(96.5, 139.5, OUT_Y0 - 0.5, CTRL_Y0 + 0.5, BASE_H - 0.5, 33.5))

    # E. Upper BTS7960 Cooling Slots (4 on +X, 4 on +Y)
    for sy in (12.0, 22.0, 32.0, 42.0):
        cuts.append(box_m(BTS_X1 - 0.5, OUT_X1 + 0.5, sy - 1.1, sy + 1.1, 30.0, 47.0))
    for sx in (102.0, 112.0, 122.0, 132.0):
        cuts.append(box_m(sx - 1.1, sx + 1.1, CTRL_Y1 - 0.5, OUT_Y1 + 0.5, 30.0, 47.0))

    # F. Subtle 0.3 mm Engraved RFID Target Icon on Outer 45-deg Face (n = -0.3 .. +0.3)
    cx = RFID_CX
    cs = (RFID_S0 + RFID_S1) * 0.5
    cuts.append(slope_box(cx - 22.0, cx + 22.0, cs - 14.0, cs - 13.0, -0.3, 0.3))
    cuts.append(slope_box(cx - 22.0, cx + 22.0, cs + 13.0, cs + 14.0, -0.3, 0.3))
    cuts.append(slope_box(cx - 22.0, cx - 21.0, cs - 14.0, cs + 14.0, -0.3, 0.3))
    cuts.append(slope_box(cx + 21.0, cx + 22.0, cs - 14.0, cs + 14.0, -0.3, 0.3))
    for w_r in (3.5, 7.0, 10.5):
        cuts.append(slope_box(cx - w_r, cx + w_r, cs + w_r * 0.6 - 0.45, cs + w_r * 0.6 + 0.45, -0.3, 0.3))
    cuts.append(slope_cyl_n(cx, cs - 3.0, -0.3, 0.3, 2.8))

    shell = csg_diff(csg_union(adds), cuts)

    # G. Add Corner Flanges, Alignment Lip & 45-deg MFRC522 Slide-In Cradle
    feat_adds: list[trimesh.Trimesh] = [shell]
    feat_cuts: list[trimesh.Trimesh] = []

    # 1. 4 Outer-Corner M3 Flanges (Z = 26.0 .. 29.0 mm)
    for bx, by in LID_CORNERS:
        feat_adds.append(cyl_z(bx, by, BASE_H, BASE_H + 3.0, 5.6))
        feat_cuts.append(cyl_z(bx, by, BASE_H - 0.5, BASE_H + 4.0, 3.4))

    # 2. Inner Perimeter Alignment Lip (Z = 24.5 .. 26.0 mm) + Z=26.0..27.2 wall tie-in flange
    lip_z0, lip_z1 = BASE_H - 1.5, BASE_H + 0.1
    feat_adds.append(box_m(CTRL_X0 + 0.25, CTRL_X0 + 1.65, 2.0, 68.0, lip_z0, lip_z1))
    feat_adds.append(box_m(CTRL_X0 - 0.5, CTRL_X0 + 1.65, 2.0, 68.0, BASE_H, BASE_H + 1.2))
    feat_adds.append(box_m(BTS_X1 - 1.65, BTS_X1 - 0.25, 4.0, 66.0, lip_z0, lip_z1))
    feat_adds.append(box_m(BTS_X1 - 1.65, BTS_X1 + 0.5, 4.0, 66.0, BASE_H, BASE_H + 1.2))
    feat_adds.append(box_m(4.0, 29.0, CTRL_Y1 - 1.65, CTRL_Y1 - 0.25, lip_z0, lip_z1))
    feat_adds.append(box_m(4.0, 29.0, CTRL_Y1 - 1.65, CTRL_Y1 + 0.5, BASE_H, BASE_H + 1.2))
    feat_adds.append(box_m(95.0, 139.0, CTRL_Y1 - 1.65, CTRL_Y1 - 0.25, lip_z0, lip_z1))
    feat_adds.append(box_m(95.0, 139.0, CTRL_Y1 - 1.65, CTRL_Y1 + 0.5, BASE_H, BASE_H + 1.2))

    # 3. 45-deg MFRC522 Slide-In C-Channel Rails (clears HC-49S crystal by >= 4.2 mm!)
    # Left rail (X = 10.6 .. 14.5 mm)
    feat_adds.append(slope_box(12.6, 14.5, RFID_S0 + 0.2, RFID_S1 + 0.8, RFID_STANDOFF_N + 0.05, -1.05))  # Standoff ledge
    feat_adds.append(slope_box(10.6, 12.6, RFID_S0 + 0.2, RFID_S1 + 0.8, -8.8, -0.6))                    # Outer guide
    feat_adds.append(slope_box(10.6, 14.5, RFID_S0 + 0.2, RFID_S1 + 0.8, -8.8, RFID_PCB_BACK_N - 0.05))  # Back lip

    # Right rail (X = 71.5 .. 75.4 mm) — split around 24 mm center wire notch (s = 9.2 .. 33.2)
    for rs0, rs1 in [(RFID_S0 + 0.2, 9.2), (33.2, RFID_S1 + 0.8)]:
        feat_adds.append(slope_box(71.5, 73.4, rs0, rs1, RFID_STANDOFF_N + 0.05, -1.05))
        feat_adds.append(slope_box(73.4, 75.4, rs0, rs1, -8.8, -0.6))
        feat_adds.append(slope_box(71.5, 75.4, rs0, rs1, -8.8, RFID_PCB_BACK_N - 0.05))

    # Top end-stop bar (s = 41.4 .. 42.4, connects both rails and inner ceiling cleanly below Z=60)
    feat_adds.append(slope_box(10.6, 75.4, RFID_S1, RFID_S1 + 1.0, -8.8, -1.05))

    # 4. 2x M2.5 Retainer Clip Bosses at bottom of rails (s = 4.0, X = 8.8 & 77.2, flush to n = -8.8)
    for bx in RFID_BOSS_XS:
        feat_adds.append(slope_cyl_n(bx, RFID_BOSS_S, -8.8, -0.6, 5.2))
        feat_cuts.append(slope_cyl_n(bx, RFID_BOSS_S, -9.0, -1.5, 2.3))

    return csg_diff(csg_union(feat_adds), feat_cuts)


def build_rfid_retainer_clip() -> trimesh.Trimesh:
    """Bolts onto the 2 M2.5 bosses at s=8.5 (n=-10.2..-8.85) with dual side stopper tabs avoiding center ESP32."""
    # Boss pads at ends + narrower bridge (s=6.6..10.2) clearing MFRC522 header (s>=10.5)
    bar_left = slope_box(6.0, 14.0, RFID_BOSS_S - 2.4, RFID_BOSS_S + 2.4, -10.2, -8.85)
    bar_right = slope_box(73.5, 80.5, RFID_BOSS_S - 2.4, RFID_BOSS_S + 2.4, -10.2, -8.85)
    bridge = slope_box(12.0, 75.0, RFID_BOSS_S - 1.9, RFID_BOSS_S + 1.7, -10.2, -8.85)
    arms = csg_union([
        slope_box(16.0, 26.0, 0.2, RFID_BOSS_S + 1.7, -10.0, -8.85),
        slope_box(59.0, 69.0, 0.2, RFID_BOSS_S + 1.7, -10.0, -8.85),
    ])
    tabs = csg_union([
        slope_box(16.0, 26.0, 0.2, 1.15, -10.0, -4.5),
        slope_box(59.0, 69.0, 0.2, 1.15, -10.0, -4.5),
    ])
    holes = [slope_cyl_n(bx, RFID_BOSS_S, -10.6, -8.5, 2.9) for bx in RFID_BOSS_XS]
    return csg_diff(csg_union([bar_left, bar_right, bridge, arms, tabs]), holes)


# ==============================================================================
# 4. REFERENCE HARDWARE GHOST MODELS (INCLUDING CRYSTAL & TALL BTS JUMPERS)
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

    # Tall 8-pin header + Female DuPont jumpers + wire bend on BTS7960 (up to Z=46.0 mm!)
    items["BTS7960_Jumpers"] = box_m(106.0, 129.0, 40.0, 49.8, BTS_PCB_Z0 + 1.6, 46.0)

    # 45-deg MFRC522 PCB + 3.8 mm HC-49S Crystal + 8-pin Header/DuPont
    cs = (RFID_S0 + RFID_S1) * 0.5
    rfid_pcb = slope_box(RFID_CX - 29.9, RFID_CX + 29.9, cs - 19.75, cs + 19.75, RFID_PCB_BACK_N, RFID_STANDOFF_N)
    rfid_crystal = slope_box(RFID_CX - 16.0, RFID_CX - 5.0, cs - 2.3, cs + 2.3, RFID_STANDOFF_N, RFID_STANDOFF_N + 3.8)
    rfid_header = slope_box(RFID_CX + 21.0, RFID_CX + 29.9, cs - 10.5, cs + 10.5, RFID_PCB_BACK_N - 10.0, RFID_PCB_BACK_N)
    items["MFRC522_With_Crystal"] = csg_union([rfid_pcb, rfid_crystal, rfid_header])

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
# 5. EXPORT, PRINT PLATE & 4-PANEL PREVIEW
# ==============================================================================
def place_on_bed(mesh: trimesh.Trimesh, flip_x: bool = False, tx: float = 0.0, ty: float = 0.0) -> trimesh.Trimesh:
    m = mesh.copy()
    if flip_x:
        m.apply_transform(trimesh.transformations.rotation_matrix(math.pi, [1.0, 0.0, 0.0]))
    bmin = m.bounds[0]
    m.apply_translation([-bmin[0] + tx, -bmin[1] + ty, -bmin[2]])
    return m


def export_part(mesh: trimesh.Trimesh, name: str, flip_for_print: bool = False, align_flat_clip: bool = False) -> None:
    if align_flat_clip:
        m = mesh.copy()
        m.apply_transform(trimesh.transformations.rotation_matrix(-SLOPE_RAD, [1.0, 0.0, 0.0]))
        print_mesh = place_on_bed(m, flip_x=False)
    else:
        print_mesh = place_on_bed(mesh, flip_x=flip_for_print)

    print_mesh.export(OUT_DIR / f"{name}.stl")
    scene = trimesh.Scene()
    scene.add_geometry(print_mesh, node_name=name, geom_name=name)
    with open(OUT_DIR / f"{name}.3mf", "wb") as f:
        f.write(trimesh.exchange.threemf.export_3MF(scene))


def export_print_plate(base: trimesh.Trimesh, lid: trimesh.Trimesh, clip: trimesh.Trimesh) -> None:
    m_base = place_on_bed(base, flip_x=False, tx=0.0, ty=0.0)
    row2_y = float(m_base.bounds[1][1]) + 10.0
    m_lid = place_on_bed(lid, flip_x=True, tx=0.0, ty=row2_y)

    c_flat = clip.copy()
    c_flat.apply_transform(trimesh.transformations.rotation_matrix(-SLOPE_RAD, [1.0, 0.0, 0.0]))
    c_flat.apply_transform(trimesh.transformations.rotation_matrix(math.pi / 2.0, [0.0, 0.0, 1.0]))
    m_clip = place_on_bed(c_flat, flip_x=False, tx=float(m_lid.bounds[1][0]) + 10.0, ty=row2_y)

    scene = trimesh.Scene()
    scene.add_geometry(m_base, node_name="Enclosure_V4_Base", geom_name="Enclosure_V4_Base")
    scene.add_geometry(m_lid, node_name="Enclosure_V4_Lid_Console", geom_name="Enclosure_V4_Lid_Console")
    scene.add_geometry(m_clip, node_name="RFID_Retainer_Clip", geom_name="RFID_Retainer_Clip")

    with open(OUT_DIR / "Enclosure_V4_Print_Plate.3mf", "wb") as f:
        f.write(trimesh.exchange.threemf.export_3MF(scene))

    b = scene.bounds
    print(f"Print Plate Bounds: X=0..{b[1][0]:.1f} mm, Y=0..{b[1][1]:.1f} mm, Z={b[0][2]:.3f}..{b[1][2]:.1f} mm")


def plot_mesh(ax, mesh: trimesh.Trimesh, facecolor: str, edgecolor: str = "#11161d", alpha: float = 1.0, lw: float = 0.08):
    coll = Poly3DCollection(mesh.triangles, facecolors=facecolor, edgecolors=edgecolor, linewidths=lw, alpha=alpha)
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
    for pane in (ax.xaxis.pane, ax.yaxis.pane, ax.zaxis.pane):
        pane.fill = False
        pane.set_edgecolor("#222b36")
    ax.tick_params(colors="#7c8b9b", labelsize=7)
    ax.set_title(title, color="#e6edf3", fontsize=10, fontweight="bold", pad=8)


def render_preview(base: trimesh.Trimesh, lid: trimesh.Trimesh, clip: trimesh.Trimesh, hw: dict[str, trimesh.Trimesh]) -> None:
    fig = plt.figure(figsize=(15, 11), facecolor="#0d1117")

    # Panel 1: Assembled Ergonomic 35-deg Low-Profile Console Iso
    ax1 = fig.add_subplot(221, projection="3d")
    style_ax(ax1, "1. Assembled V4.1 Low-Profile 35-deg Console (147.6 x 74.8 x 52.5 mm)")
    plot_mesh(ax1, base, "#3b4450", alpha=0.98)
    plot_mesh(ax1, lid, "#4a78a8", alpha=0.90)
    plot_mesh(ax1, hw["Extrusion_2020_Rail"], "#8c96a2", alpha=0.35)
    ax1.view_init(elev=25, azim=-55)
    set_axes_equal(ax1, np.array([[-15.0, -10.0, -20.0], [160.0, 80.0, 62.0]]))

    # Panel 2: Side Cross-Section (45-deg MFRC522 + Crystal + BTS7960 Heatsink & Tall Jumpers)
    ax2 = fig.add_subplot(222, projection="3d")
    style_ax(ax2, "2. Internal Stackup: Crystal Gap (4.2 mm) & BTS7960 Jumpers (Z=46 mm)")
    plot_mesh(ax2, base, "#3b4450", alpha=0.22, lw=0.02)
    plot_mesh(ax2, lid, "#4a78a8", alpha=0.24, lw=0.02)
    plot_mesh(ax2, clip, "#e5e7eb", alpha=0.90)
    plot_mesh(ax2, hw["MFRC522_With_Crystal"], "#0ea5e9", alpha=0.95)
    plot_mesh(ax2, hw["ESP32_S3_And_USBC"], "#2563eb", alpha=0.85)
    plot_mesh(ax2, hw["XL4015_Module"], "#6366f1", alpha=0.85)
    plot_mesh(ax2, hw["BTS7960_Module"], "#d97706", alpha=0.85)
    plot_mesh(ax2, hw["BTS7960_Jumpers"], "#ef4444", alpha=0.90)
    ax2.view_init(elev=10, azim=-10)
    set_axes_equal(ax2, np.array([[-5.0, -5.0, 0.0], [150.0, 75.0, 62.0]]))

    # Panel 3: Open Base + Hardware Fit
    ax3 = fig.add_subplot(223, projection="3d")
    style_ax(ax3, "3. Open Base (26 mm): Perfboard 7x9 + BTS7960 + Tall Jumpers")
    plot_mesh(ax3, base, "#3b4450", alpha=0.85)
    plot_mesh(ax3, hw["Perfboard_90x70"], "#2c8a4b", alpha=0.75)
    plot_mesh(ax3, hw["ESP32_S3_And_USBC"], "#2b6cb0", alpha=0.85)
    plot_mesh(ax3, hw["XL4015_Module"], "#2b6cb0", alpha=0.85)
    plot_mesh(ax3, hw["BTS7960_Module"], "#d97706", alpha=0.85)
    plot_mesh(ax3, hw["BTS7960_Jumpers"], "#ef4444", alpha=0.85)
    ax3.view_init(elev=34, azim=-55)
    set_axes_equal(ax3, np.array([[-10.0, -10.0, 0.0], [155.0, 80.0, 50.0]]))

    # Panel 4: Lid Upside-Down Print Orientation (Flat Z=60 on bed -> Zero Supports)
    ax4 = fig.add_subplot(224, projection="3d")
    style_ax(ax4, "4. Lid Upside-Down Print Orientation (45-deg Slide-In RFID Rails)")
    lid_flip = place_on_bed(lid, flip_x=True)
    plot_mesh(ax4, lid_flip, "#4a78a8", alpha=0.95)
    ax4.view_init(elev=32, azim=-48)
    set_axes_equal(ax4, lid_flip.bounds)

    plt.tight_layout()
    out_img = OUT_DIR / "preview_v4_enclosure.png"
    plt.savefig(out_img, dpi=180, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"Saved preview image: {out_img}")


# ==============================================================================
# 6. MAIN EXECUTION & AUTOMATED VERIFICATION
# ==============================================================================
def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Building V4 meshes...")
    base = build_v4_base()
    lid = build_v4_lid_console()
    clip = build_rfid_retainer_clip()
    hw = build_reference_hardware()

    print("=== MESH INTEGRITY CHECK ===")
    for name, m in [("Enclosure_V4_Base", base), ("Enclosure_V4_Lid_Console", lid), ("RFID_Retainer_Clip", clip)]:
        shells = len(m.split(only_watertight=False))
        print(f"  {name}: watertight={m.is_watertight}, shells={shells}, volume={m.volume:.1f} mm^3 ({m.volume*0.00124:.1f} g @100%)")
        assert m.is_watertight, f"{name} is not watertight!"
        assert shells == 1, f"{name} has {shells} shells!"

    print("=== V4 INTERFERENCE CHECK ===")
    total_collision = 0.0
    parts = [("Enclosure_V4_Base", base), ("Enclosure_V4_Lid_Console", lid), ("RFID_Retainer_Clip", clip)]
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

    export_part(base, "Enclosure_V4_Base", flip_for_print=False)
    export_part(lid, "Enclosure_V4_Lid_Console", flip_for_print=True)
    export_part(clip, "RFID_Retainer_Clip", align_flat_clip=True)
    export_print_plate(base, lid, clip)

    render_preview(base, lid, clip, hw)
    print("SUCCESS: V4 Ergonomic Angled-RFID Enclosure built and verified.")


if __name__ == "__main__":
    main()
