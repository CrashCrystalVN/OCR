"""Parametric V5 Unified Smooth-Filleted 2-Part Zero-Support Lid + V4 Base.

Fixes ALL geometric & slicer issues:
  1. Single unified 45-deg wedge profile across the ENTIRE 147.6 mm width (ZERO step at X=92.2,
     ZERO triangular cheek gap!).
  2. Smooth circular-arc fillets on all edges: R=3.0 mm vertical corners, R=2.0 mm front knee,
     R=2.5 mm top ridge, 2.0 mm 45-deg top perimeter chamfer, and R=1.5 mm antenna nose corners.
  3. All 4 corner M3 ear gussets anchored strictly INSIDE the vertical lower front/rear walls
     (Z=26..32.0 mm <= knee), ZERO poke-through and ZERO tree supports.
  4. 2-Part internal RFID mounting (0% support):
     - Lid_V5_Hood.stl: 1-piece closed hood printed upside-down on flat Z=62.5 mm top deck.
     - RFID_Tray.stl:   Compact internal carrier printed flat on Z=0, holds MFRC522 with 4.0 mm
                        crystal clearance, bolts onto internal 45-deg rails with 2x M2.5 screws.

Generates:
  - Enclosure_V4_Base.stl / .3mf (unchanged)
  - Lid_V5_Hood.stl / .3mf
  - RFID_Tray.stl / .3mf
  - Enclosure_V5_Lid_Print_Plate.3mf
  - preview_v4_enclosure.png
  - audit_closeup_v5.png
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
# 1. EXACT DIMENSIONS (mm) — ORIGIN (0,0) = PERFBOARD BOTTOM-LEFT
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
Z_FRONT_KNEE = 33.0                # Vertical lower wall Z=26..33 across full width!
LID_TOP = 62.5                     # Flat top deck Z = 62.5 mm (Z_inner = 60.5 mm)
CTRL_TOP_Y = OUT_Y0 + (LID_TOP - Z_FRONT_KNEE)  # 27.1 mm
SLOPE_LEN = (LID_TOP - Z_FRONT_KNEE) * SQRT2    # 41.72 mm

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

# Internal MFRC522 (59.8 x 39.5 x 1.6 mm) & RFID_Tray along 45-deg Slope
RFID_CX = 43.0                     # X = 13.1 .. 72.9 mm
RFID_CS = 20.8                     # PCB s = 1.05 .. 40.55 mm
RFID_WIN_X0, RFID_WIN_X1 = 12.0, 74.0
RFID_WIN_S0, RFID_WIN_S1 = 1.2, 40.4
RFID_M25_BOSSES = [(10.2, 20.8), (75.8, 20.8)]


# ==============================================================================
# 2. CSG / MESH PRIMITIVE HELPERS (MANIFOLD ENGINE)
# ==============================================================================
def box_m(x0: float, x1: float, y0: float, y1: float, z0: float, z1: float) -> trimesh.Trimesh:
    m = trimesh.creation.box(extents=[abs(x1 - x0), abs(y1 - y0), abs(z1 - z0)])
    m.apply_translation([(x0 + x1) * 0.5, (y0 + y1) * 0.5, (z0 + z1) * 0.5])
    return m


def rounded_rect_poly(x0: float, x1: float, y0: float, y1: float, r: float) -> Polygon:
    return box(x0 + r, y0 + r, x1 - r, y1 - r).buffer(r, quad_segs=24)


def rounded_box_m(x0: float, x1: float, y0: float, y1: float, z0: float, z1: float, r: float) -> trimesh.Trimesh:
    poly = rounded_rect_poly(x0, x1, y0, y1, r)
    m = trimesh.creation.extrude_polygon(poly, height=z1 - z0)
    m.apply_translation([0.0, 0.0, z0])
    return m


def chamfered_top_mask(x0: float, x1: float, y0: float, y1: float, z0: float, z_top: float, r: float, ch: float) -> trimesh.Trimesh:
    lower = rounded_box_m(x0, x1, y0, y1, z0, z_top - ch + 0.02, r)
    p_bot = rounded_rect_poly(x0, x1, y0, y1, r)
    p_top = rounded_rect_poly(x0 + ch, x1 - ch, y0 + ch, y1 - ch, max(0.5, r - ch * 0.6))
    pts_bot = np.column_stack([np.array(p_bot.exterior.coords)[:, 0], np.array(p_bot.exterior.coords)[:, 1], np.full(len(p_bot.exterior.coords), z_top - ch)])
    pts_top = np.column_stack([np.array(p_top.exterior.coords)[:, 0], np.array(p_top.exterior.coords)[:, 1], np.full(len(p_top.exterior.coords), z_top)])
    top_cap = trimesh.convex.convex_hull(np.vstack([pts_bot, pts_top]))
    return csg_union([lower, top_cap])


def filleted_yz_profile(y0: float, y1: float, z_bot: float, z_knee: float, z_top: float, r_knee: float, r_ridge: float) -> list[tuple[float, float]]:
    """Create a smooth 2D (Y, Z) wedge profile with circular-arc fillets at front knee and top ridge."""
    pts: list[tuple[float, float]] = [(y0, z_bot), (y1, z_bot), (y1, z_top)]
    y_ridge = y0 + (z_top - z_knee)

    # Top ridge arc (horizontal -> 45-deg slope)
    if r_ridge > 0.0:
        d_r = r_ridge * (SQRT2 - 1.0)
        cy_r = y_ridge + d_r
        cz_r = z_top - r_ridge
        for ang in np.linspace(math.pi * 0.5, math.pi * 0.75, 10):
            pts.append((cy_r + r_ridge * math.cos(ang), cz_r + r_ridge * math.sin(ang)))
    else:
        pts.append((y_ridge, z_top))

    # Front knee arc (45-deg slope -> vertical front wall)
    if r_knee > 0.0:
        d_k = r_knee * (SQRT2 - 1.0)
        cy_k = y0 + r_knee
        cz_k = z_knee - d_k
        for ang in np.linspace(math.pi * 0.75, math.pi, 10):
            pts.append((cy_k + r_knee * math.cos(ang), cz_k + r_knee * math.sin(ang)))
    else:
        pts.append((y0, z_knee))

    return pts


def swept_corner_gusset(bx: float, by: float, z_ear0: float, z_ear1: float, z_anchor: float, r_ear: float) -> trimesh.Trimesh:
    """45-deg self-supporting ear gusset anchored strictly INSIDE the vertical lower corner wall."""
    ax = bx + (2.5 if bx < 0 else -2.5)
    ay = by + (2.5 if by < 0 else -2.5)
    angles = np.linspace(0, 2 * math.pi, 24, endpoint=False)
    ear_ring_bot = np.column_stack([bx + r_ear * np.cos(angles), by + r_ear * np.sin(angles), np.full(len(angles), z_ear0)])
    ear_ring_top = np.column_stack([bx + r_ear * np.cos(angles), by + r_ear * np.sin(angles), np.full(len(angles), z_ear1)])
    anc_ring = np.column_stack([ax + 1.8 * np.cos(angles), ay + 1.8 * np.sin(angles), np.full(len(angles), z_anchor)])
    return trimesh.convex.convex_hull(np.vstack([ear_ring_bot, ear_ring_top, anc_ring]))


def extrude_yz_along_x(yz_pts: list[tuple[float, float]], x0: float, x1: float) -> trimesh.Trimesh:
    poly = Polygon(yz_pts)
    m = trimesh.creation.extrude_polygon(poly, height=x1 - x0)
    verts = m.vertices.copy()
    m.vertices = np.column_stack([verts[:, 2] + x0, verts[:, 0], verts[:, 1]])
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
    mat = np.eye(4)
    mat[:3, 0] = [1.0, 0.0, 0.0]
    mat[:3, 1] = [0.0, 1.0 / SQRT2, 1.0 / SQRT2]
    mat[:3, 2] = [0.0, -1.0 / SQRT2, 1.0 / SQRT2]
    mat[:3, 3] = [0.0, OUT_Y0, Z_FRONT_KNEE]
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
# 3. BASE (UNCHANGED V4)
# ==============================================================================
def build_v4_base() -> trimesh.Trimesh:
    adds: list[trimesh.Trimesh] = []
    cuts: list[trimesh.Trimesh] = []

    adds.append(rounded_box_m(OUT_X0, OUT_X1, OUT_Y0, OUT_Y1, 0.0, BASE_H, CORNER_R))
    adds.append(box_m(ANT_OUT_X0, ANT_OUT_X1, ANT_OUT_Y0, CTRL_Y0, 0.0, BASE_H))

    adds.append(box_m(OUT_X0 - EAR_LEN, OUT_X0 + 0.5, EAR_Y0, EAR_Y1, 0.0, EAR_THICK))
    adds.append(box_m(OUT_X1 - 0.5, OUT_X1 + EAR_LEN, EAR_Y0, EAR_Y1, 0.0, EAR_THICK))
    cuts.append(stadium_z(OUT_X0 - 6.8, OUT_X0 - 4.2, RAIL_Y_CEN, 5.4, -0.5, EAR_THICK + 0.5))
    cuts.append(stadium_z(OUT_X1 + 4.2, OUT_X1 + 6.8, RAIL_Y_CEN, 5.4, -0.5, EAR_THICK + 0.5))

    cuts.append(box_m(CTRL_X0, CTRL_X1, CTRL_Y0, CTRL_Y1, FLOOR_T, BASE_H + 1.0))
    cuts.append(box_m(ANT_IN_X0, ANT_IN_X1, ANT_IN_Y0, CTRL_Y0 + 0.5, 6.0, BASE_H + 1.0))
    cuts.append(box_m(BTS_X0, BTS_X1, CTRL_Y0, CTRL_Y1, FLOOR_T, BASE_H + 1.0))

    cuts.append(box_m(OUT_X0 - EAR_LEN, OUT_X1 + EAR_LEN, SPINE_Y0 - 0.2, SPINE_Y0 + 0.2, -0.1, 0.25))
    cuts.append(box_m(OUT_X0 - EAR_LEN, OUT_X1 + EAR_LEN, SPINE_Y1 - 0.2, SPINE_Y1 + 0.2, -0.1, 0.25))

    for sx in np.linspace(104.0, 131.0, 5):
        cuts.append(box_m(sx - 1.1, sx + 1.1, 9.0, 23.0, -0.5, FLOOR_T + 0.5))
    for sy in (12.0, 22.0, 32.0, 42.0):
        cuts.append(box_m(BTS_X1 - 0.5, OUT_X1 + 0.5, sy - 1.1, sy + 1.1, 5.0, 23.0))
    for sx in (102.0, 112.0, 122.0, 132.0):
        cuts.append(box_m(sx - 1.1, sx + 1.1, CTRL_Y1 - 0.5, OUT_Y1 + 0.5, 5.0, 23.0))

    cuts.append(box_m(4.0, 15.8, OUT_Y0 - 0.5, CTRL_Y0 + 0.5, 7.8, 20.8))
    cuts.append(box_m(62.5, 85.0, OUT_Y0 - 0.5, CTRL_Y0 + 0.5, 8.0, 19.2))
    cuts.append(box_m(32.0, 57.5, CTRL_Y1 - 0.5, OUT_Y1 + 0.5, 16.0, 24.4))
    cuts.append(box_m(67.5, 86.0, CTRL_Y1 - 0.5, OUT_Y1 + 0.5, 18.0, BASE_H + 1.0))
    cuts.append(box_m(96.5, 139.5, OUT_Y0 - 0.5, CTRL_Y0 + 0.5, BTS_PCB_Z0 + 1.2, BASE_H + 1.0))
    cuts.append(box_m(PART_X0 - 0.5, PART_X1 + 0.5, 20.0, 66.0, 8.5, BASE_H + 1.0))

    shell = csg_diff(csg_union(adds), cuts)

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


# ==============================================================================
# 4. V5 UNIFIED SMOOTH-FILLETED HOOD + INTERNAL RFID TRAY (2-PART, 0% SUPPORT)
# ==============================================================================
def build_lid_v5_hood() -> trimesh.Trimesh:
    """Part 1: Single unified smooth-filleted wedge hood across full width (0 gaps, 0 support!)."""
    adds: list[trimesh.Trimesh] = []
    cuts: list[trimesh.Trimesh] = []

    # A. Single Unified Outer Wedge Profile (X = -2.4 .. 145.2 mm -> ZERO step at X=92.2!)
    outer_yz = filleted_yz_profile(OUT_Y0, OUT_Y1, BASE_H, Z_FRONT_KNEE, LID_TOP, r_knee=2.0, r_ridge=2.5)
    raw_outer = extrude_yz_along_x(outer_yz, OUT_X0, OUT_X1)
    xy_chamfer_mask = chamfered_top_mask(OUT_X0, OUT_X1, OUT_Y0, OUT_Y1, BASE_H - 1.0, LID_TOP, CORNER_R, ch=2.0)
    adds.append(csg_intersect(raw_outer, xy_chamfer_mask))

    # Self-supporting 45-deg antenna nose cap seamlessly fused into solid Z=26..33 vertical front wall
    ant_yz = [
        (ANT_OUT_Y0, BASE_H),
        (OUT_Y0 + 0.5, BASE_H),
        (OUT_Y0 + 0.5, BASE_H + 5.9),
        (ANT_OUT_Y0, BASE_H + 2.0),
    ]
    ant_raw = extrude_yz_along_x(ant_yz, ANT_OUT_X0, ANT_OUT_X1)
    ant_mask = rounded_box_m(ANT_OUT_X0, ANT_OUT_X1, ANT_OUT_Y0, OUT_Y0 + 1.0, BASE_H - 0.5, BASE_H + 7.0, 1.5)
    adds.append(csg_intersect(ant_raw, ant_mask))

    # B. Single Unified Hollow Interior (2.0 mm walls across CTRL_X0 .. BTS_X1)
    z_knee_in = Z_FRONT_KNEE + 2.0 - 2.0 * SQRT2  # 32.1716 mm
    inner_yz = filleted_yz_profile(CTRL_Y0, CTRL_Y1, BASE_H - 1.0, z_knee_in, LID_TOP - WALL_T, r_knee=1.0, r_ridge=1.5)
    cuts.append(extrude_yz_along_x(inner_yz, CTRL_X0, BTS_X1))

    # C. Thin 1.2 mm RF Window Recess from INSIDE (n = -2.5 .. -1.2; outer face stays 100% solid!)
    cuts.append(slope_box(RFID_WIN_X0, RFID_WIN_X1, RFID_WIN_S0, RFID_WIN_S1, -2.5, -1.2))

    # D. Subtle 0.3 mm Engraved RFID Target Icon on Smooth Outer 45-deg Face
    cx, cs = RFID_CX, RFID_CS
    cuts.append(slope_box(cx - 22.0, cx + 22.0, cs - 14.0, cs - 13.0, -0.3, 0.3))
    cuts.append(slope_box(cx - 22.0, cx + 22.0, cs + 13.0, cs + 14.0, -0.3, 0.3))
    cuts.append(slope_box(cx - 22.0, cx - 21.0, cs - 14.0, cs + 14.0, -0.3, 0.3))
    cuts.append(slope_box(cx + 21.0, cx + 22.0, cs - 14.0, cs + 14.0, -0.3, 0.3))
    for w_r in (3.5, 7.0, 10.5):
        cuts.append(slope_box(cx - w_r, cx + w_r, cs + w_r * 0.6 - 0.45, cs + w_r * 0.6 + 0.45, -0.3, 0.3))
    cuts.append(slope_cyl_n(cx, cs - 3.0, -0.3, 0.3, 2.8))

    # E. BTS7960 4P Domino Arch Cutout (open at bottom Z=26..33.0 -> zero bridges upside-down!)
    cuts.append(box_m(96.5, 139.5, OUT_Y0 - 0.5, CTRL_Y0 + 0.5, BASE_H - 0.5, 33.0))

    # F. BTS7960 Cooling Vents (2.2 mm narrow slots)
    for sy in (12.0, 22.0, 32.0, 42.0):
        cuts.append(box_m(BTS_X1 - 0.5, OUT_X1 + 0.5, sy - 1.1, sy + 1.1, 30.0, 56.0))
    for sx in (102.0, 112.0, 122.0, 132.0):
        cuts.append(box_m(sx - 1.1, sx + 1.1, CTRL_Y1 - 0.5, OUT_Y1 + 0.5, 30.0, 56.0))

    shell = csg_diff(csg_union(adds), cuts)

    # G. Self-Supporting Swept-Hull Corner M3 Ears (anchored at Z=32.0 <= Z_FRONT_KNEE - 1.0 -> ZERO poke-through!)
    feat_adds: list[trimesh.Trimesh] = [shell]
    feat_cuts: list[trimesh.Trimesh] = []

    for bx, by in LID_CORNERS:
        feat_adds.append(swept_corner_gusset(bx, by, BASE_H, BASE_H + 3.0, 32.0, 2.8))
        feat_cuts.append(cyl_z(bx, by, BASE_H - 0.5, 32.5, 3.4))

    # 2 Continuous Internal 45-deg Guide Rails (grow straight from Z_inner=60.5 ceiling -> 0% overhang!)
    for rx0, rx1 in [(8.4, 12.2), (73.8, 77.6)]:
        feat_adds.append(slope_box(rx0, rx1, 2.5, 42.0, -6.7, -1.0))
    for bx, bs in RFID_M25_BOSSES:
        feat_cuts.append(slope_cyl_n(bx, bs, -7.2, -1.8, 2.3))

    res = csg_diff(csg_union(feat_adds), feat_cuts)
    hood_env = chamfered_top_mask(OUT_X0 - 5.0, OUT_X1 + 5.0, ANT_OUT_Y0 - 1.0, OUT_Y1 + 5.0, BASE_H, LID_TOP, CORNER_R, ch=2.0)
    return csg_intersect(res, hood_env)


def build_rfid_tray() -> trimesh.Trimesh:
    """Part 2: Compact internal MFRC522 carrier printed flat on Z=0 -> 0% support, 4.0 mm crystal gap!"""
    plate = slope_box(8.4, 77.6, 1.0, 41.2, -8.5, -6.9)
    cuts: list[trimesh.Trimesh] = [
        slope_box(18.0, 72.6, 7.0, 35.0, -9.0, -6.5),
    ]
    for bx, bs in RFID_M25_BOSSES:
        cuts.append(slope_cyl_n(bx, bs, -9.0, -6.5, 2.9))

    adds: list[trimesh.Trimesh] = [csg_diff(plate, cuts)]

    # 4.0 mm Standoff Ledges + Locating Walls (MFRC522 PCB sits at n = -6.8 .. -5.2 -> 4.0 mm gap to n=-1.2!)
    adds.append(slope_box(12.2, 13.1, 1.2, 40.4, -7.2, -1.3))
    adds.append(slope_box(12.9, 14.6, 1.2, 40.4, -5.15, -1.3))
    for rs0, rs1 in [(1.2, 9.0), (33.0, 40.4)]:
        adds.append(slope_box(72.9, 73.8, rs0, rs1, -7.2, -1.3))
        adds.append(slope_box(71.4, 73.1, rs0, rs1, -5.15, -1.3))
    adds.append(slope_box(12.2, 26.0, 0.5, 1.0, -7.2, -2.1))
    adds.append(slope_box(60.0, 73.8, 0.5, 1.0, -7.2, -2.1))
    adds.append(slope_box(12.2, 73.8, 40.6, 41.2, -7.2, -4.5))

    res = csg_union(adds)
    return csg_intersect(res, box_m(8.0, 78.0, CTRL_Y0 + 0.1, 45.0, BASE_H + 0.5, LID_TOP - WALL_T - 0.2))


# ==============================================================================
# 5. REFERENCE HARDWARE GHOST MODELS (EXACT COLLISION CHECK)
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

    items["BTS7960_Jumpers"] = box_m(106.0, 129.0, 40.0, 49.8, BTS_PCB_Z0 + 1.6, 46.0)

    rfid_pcb = slope_box(RFID_CX - 29.9, RFID_CX + 29.9, RFID_CS - 19.75, RFID_CS + 19.75, -6.8, -5.2)
    rfid_crystal = slope_box(RFID_CX - 16.0, RFID_CX - 5.0, RFID_CS - 2.3, RFID_CS + 2.3, -5.2, -1.4)
    rfid_header = slope_box(RFID_CX + 21.0, RFID_CX + 29.0, RFID_CS - 10.0, RFID_CS + 10.0, -16.0, -6.8)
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
# 6. OVERHANG AUDIT, EXPORT, PRINT PLATE & PREVIEW + CLOSEUP AUDIT
# ==============================================================================
def place_on_bed(mesh: trimesh.Trimesh, tx: float = 0.0, ty: float = 0.0) -> trimesh.Trimesh:
    m = mesh.copy()
    bmin = m.bounds[0]
    m.apply_translation([-bmin[0] + tx, -bmin[1] + ty, -bmin[2]])
    return m


def orient_for_flat_print(mesh: trimesh.Trimesh, mode: str) -> trimesh.Trimesh:
    m = mesh.copy()
    if mode == "hood_upside_down":
        m.apply_transform(trimesh.transformations.rotation_matrix(math.pi, [1.0, 0.0, 0.0]))
    elif mode == "tray_flat":
        m.apply_transform(trimesh.transformations.rotation_matrix(-math.pi / 4.0, [1.0, 0.0, 0.0]))
    return place_on_bed(m)


def audit_overhangs(mesh: trimesh.Trimesh, name: str) -> float:
    z_centroids = mesh.triangles_center[:, 2]
    nz = mesh.face_normals[:, 2]
    mask = (z_centroids > 0.3) & (nz < -0.74)
    area = float(np.sum(mesh.area_faces[mask]))
    print(f"  Overhang Audit [{name}] (>48 deg above Z=0.3 mm): {area:.2f} mm^2")
    return area


def export_part(mesh: trimesh.Trimesh, name: str, mode: str = "upright") -> trimesh.Trimesh:
    print_mesh = orient_for_flat_print(mesh, mode)
    print_mesh.export(OUT_DIR / f"{name}.stl")
    scene = trimesh.Scene()
    scene.add_geometry(print_mesh, node_name=name, geom_name=name)
    with open(OUT_DIR / f"{name}.3mf", "wb") as f:
        f.write(trimesh.exchange.threemf.export_3MF(scene))
    return print_mesh


def export_v5_print_plate(p_hood: trimesh.Trimesh, p_tray: trimesh.Trimesh) -> None:
    m_hood = place_on_bed(p_hood, 0.0, 0.0)
    m_tray = place_on_bed(p_tray, 0.0, float(m_hood.bounds[1][1]) + 12.0)

    scene = trimesh.Scene()
    scene.add_geometry(m_hood, node_name="Lid_V5_Hood", geom_name="Lid_V5_Hood")
    scene.add_geometry(m_tray, node_name="RFID_Tray", geom_name="RFID_Tray")

    with open(OUT_DIR / "Enclosure_V5_Lid_Print_Plate.3mf", "wb") as f:
        f.write(trimesh.exchange.threemf.export_3MF(scene))

    b = scene.bounds
    print(f"V5 Print Plate Bounds: X=0..{b[1][0]:.1f} mm, Y=0..{b[1][1]:.1f} mm, Z={b[0][2]:.3f}..{b[1][2]:.1f} mm")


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


def render_preview(base, hood, tray, hw) -> None:
    fig = plt.figure(figsize=(15, 11), facecolor="#0d1117")

    ax1 = fig.add_subplot(221, projection="3d")
    style_ax(ax1, "1. Assembled Unified Filleted V5 Lid + Base (62.5 mm)")
    plot_mesh(ax1, base, "#3b4450", alpha=0.98)
    plot_mesh(ax1, hood, "#4a78a8", alpha=0.95)
    plot_mesh(ax1, hw["Extrusion_2020_Rail"], "#8c96a2", alpha=0.35)
    ax1.view_init(elev=25, azim=-55)
    set_axes_equal(ax1, np.array([[-15.0, -10.0, -20.0], [160.0, 80.0, 65.0]]))

    ax2 = fig.add_subplot(222, projection="3d")
    style_ax(ax2, "2. Internal Stackup: 4.0 mm Crystal Gap & BTS Jumpers (Z=46 mm)")
    plot_mesh(ax2, base, "#3b4450", alpha=0.20, lw=0.02)
    plot_mesh(ax2, hood, "#4a78a8", alpha=0.20, lw=0.02)
    plot_mesh(ax2, tray, "#38bdf8", alpha=0.90)
    plot_mesh(ax2, hw["MFRC522_With_Crystal"], "#0ea5e9", alpha=0.95)
    plot_mesh(ax2, hw["ESP32_S3_And_USBC"], "#2563eb", alpha=0.85)
    plot_mesh(ax2, hw["XL4015_Module"], "#6366f1", alpha=0.85)
    plot_mesh(ax2, hw["BTS7960_Module"], "#d97706", alpha=0.85)
    plot_mesh(ax2, hw["BTS7960_Jumpers"], "#ef4444", alpha=0.90)
    ax2.view_init(elev=10, azim=-10)
    set_axes_equal(ax2, np.array([[-5.0, -5.0, 0.0], [150.0, 75.0, 65.0]]))

    ax3 = fig.add_subplot(223, projection="3d")
    style_ax(ax3, "3. Hood Upside-Down: Unified Wedge, Fillets & Gussets")
    p_h = orient_for_flat_print(hood, "hood_upside_down")
    plot_mesh(ax3, p_h, "#4a78a8", alpha=0.95)
    ax3.view_init(elev=36, azim=-45)
    set_axes_equal(ax3, p_h.bounds)

    ax4 = fig.add_subplot(224, projection="3d")
    style_ax(ax4, "4. Zero-Support 2-Part Print Plate (Hood + Flat RFID_Tray)")
    p_t = place_on_bed(orient_for_flat_print(tray, "tray_flat"), 0.0, float(p_h.bounds[1][1]) + 12.0)
    plot_mesh(ax4, p_h, "#4a78a8", alpha=0.95)
    plot_mesh(ax4, p_t, "#38bdf8", alpha=0.95)
    ax4.view_init(elev=40, azim=-55)
    set_axes_equal(ax4, np.array([[0.0, 0.0, 0.0], [160.0, 140.0, 42.0]]))

    plt.tight_layout()
    plt.savefig(OUT_DIR / "preview_v4_enclosure.png", dpi=180, facecolor=fig.get_facecolor())
    plt.close(fig)

    # Dedicated Close-Up Audit View (Front-Left Corner + Antenna Nose + Mid-Section)
    fig2 = plt.figure(figsize=(14, 7), facecolor="#0d1117")
    ax_c1 = fig2.add_subplot(121, projection="3d")
    style_ax(ax_c1, "Audit 1: Front-Left Corner Gusset & Antenna Nose (Upside-Down)")
    plot_mesh(ax_c1, p_h, "#4a78a8", alpha=0.98)
    ax_c1.view_init(elev=32, azim=-125)
    ax_c1.set_xlim(-2, 68)
    ax_c1.set_ylim(25, 85)
    ax_c1.set_zlim(0, 42)

    ax_c2 = fig2.add_subplot(122, projection="3d")
    style_ax(ax_c2, "Audit 2: Unified Smooth Wedge Exterior (Zero Step at X=92)")
    plot_mesh(ax_c2, hood, "#4a78a8", alpha=0.98)
    ax_c2.view_init(elev=22, azim=-38)
    set_axes_equal(ax_c2, hood.bounds)

    plt.tight_layout()
    plt.savefig(OUT_DIR / "audit_closeup_v5.png", dpi=180, facecolor=fig2.get_facecolor())
    plt.close(fig2)
    print("Saved preview_v4_enclosure.png and audit_closeup_v5.png")


# ==============================================================================
# 7. MAIN EXECUTION & AUTOMATED VERIFICATION
# ==============================================================================
def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Building V5 Unified Smooth-Filleted 2-Part Lid meshes...")
    base = build_v4_base()
    hood = build_lid_v5_hood()
    tray = build_rfid_tray()
    hw = build_reference_hardware()

    parts = [
        ("Enclosure_V4_Base", base),
        ("Lid_V5_Hood", hood),
        ("RFID_Tray", tray),
    ]

    print("=== MESH INTEGRITY CHECK ===")
    for name, m in parts:
        shells = len(m.split(only_watertight=False))
        print(f"  {name}: watertight={m.is_watertight}, shells={shells}, volume={m.volume:.1f} mm^3 ({m.volume*0.00124:.1f} g @100%)")
        assert m.is_watertight, f"{name} is not watertight!"
        assert shells == 1, f"{name} has {shells} shells!"

    print("=== V5 INTERFERENCE CHECK ===")
    total_collision = 0.0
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

    export_part(base, "Enclosure_V4_Base", "upright")
    p_hood = export_part(hood, "Lid_V5_Hood", "hood_upside_down")
    p_tray = export_part(tray, "RFID_Tray", "tray_flat")

    print("=== OVERHANG AUDIT ===")
    audit_overhangs(p_hood, "Lid_V5_Hood")
    audit_overhangs(p_tray, "RFID_Tray")

    export_v5_print_plate(p_hood, p_tray)
    render_preview(base, hood, tray, hw)
    print("SUCCESS: V5 Unified Smooth-Filleted 2-Part Lid built and verified.")


if __name__ == "__main__":
    main()
