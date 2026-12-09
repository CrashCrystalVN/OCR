#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Parametric 3D CAD generator for mounting an Omron E3Z-LS61 photoelectric sensor
onto an existing E18-D80NK 45-deg bracket (2x M3 holes at +/-7.5 mm, width 20.9 mm).

Outputs in ./cad_omron_e3z_ls61_mount/:
  - omron_e3z_ls61_to_e18_mount.stl
  - omron_e3z_ls61_to_e18_mount.scad
  - preview_omron_e3z_ls61_mount.png
"""

from __future__ import annotations

import math
import os
import shutil
import numpy as np
import trimesh
from shapely.geometry import Point, Polygon, box as sbox
from shapely.ops import unary_union
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle, Circle, FancyBboxPatch
from mpl_toolkits.mplot3d.art3d import Poly3DCollection

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
ARTIFACT_PREVIEW = r"C:\Users\huy83\.gemini\antigravity\brain\5e1659ae-46c7-406e-83c7-4a05af8a4ee6\preview_omron_e3z_ls61_mount.png"

# === VERIFIED DIMENSIONS (mm) ===
# 1) Existing 45-deg E18 bracket interface (from user sketch):
BASE_W = 20.90              # Exact width matching Ø20.9 mm E18 ring
BASE_T = 4.50               # Stiff base thickness (Z = 0 .. 4.5)
BASE_HOLE_HALF_X = 7.50     # 15.0 mm center-to-center pitch
BASE_HOLE_Y = 4.00          # 4.0 mm from bottom edge (clears Ø6 mm bolt head)
BASE_HOLE_D = 3.30          # M3 clearance (3.0 mm nominal + 0.3 mm FDM fit)
BASE_BOSS_D = 6.00          # Bolt-head seat reference diameter

# 2) Omron E3Z-LS61 body (official datasheet):
SENSOR_W = 10.80            # Width along X
SENSOR_H = 31.00            # Height along Y
SENSOR_D = 20.00            # Depth along Z (lens at +Z front)
SENSOR_HOLE_PITCH = 25.40   # Vertical M3 hole spacing (center-to-center)

# 3) Adapter layout (sensor flipped 180 deg around Z: cable exits cleanly at +Y top):
SENSOR_Y0 = 10.50           # Bottom of sensor (clears M3 bolt head at Y<=7.0; bottom stop lip at Y=8.5..10.5)
SENSOR_Y1 = SENSOR_Y0 + SENSOR_H  # 41.50 mm (center Y = 26.0 mm, matching old E18 hole height)
BASE_H = 41.50              # Flush with SENSOR_Y1 so cable exits unobstructed at +Y

BOTTOM_LIP_Y0 = 8.50        # Clears Ø6.0 mm M3 bolt head (Y_max = 7.0) by 1.5 mm
BOTTOM_LIP_Y1 = SENSOR_Y0   # 10.50 mm
BOTTOM_LIP_X0 = -3.50       # Supports sensor bottom while clearing left bolt head
BOTTOM_LIP_X1 = 9.85        # Flush with WALL_X1
BOTTOM_LIP_Z1 = 16.00

WIN_Y0 = 13.00              # Rear access window for E3Z LED & trimmer screw
WIN_Y1 = 38.50

WALL_X0 = 5.55              # Clears half sensor width (5.40 + 0.15 mm fit) -> sensor dead-centered at X = 0
WALL_T = 4.30               # Side mounting wall thickness -> X = 5.55 .. 9.85 (inside +10.45 edge)
WALL_X1 = WALL_X0 + WALL_T  # 9.85 mm
WALL_Z1 = 22.00             # Projects 17.5 mm forward of base (lens at Z=24.5 protrudes 2.5 mm clear!)

SLOT_Y_CENTER = SENSOR_Y0 + SENSOR_H / 2.0  # 26.00 mm
SLOT_Y1 = SLOT_Y_CENTER - SENSOR_HOLE_PITCH / 2.0  # 13.30 mm
SLOT_Y2 = SLOT_Y_CENTER + SENSOR_HOLE_PITCH / 2.0  # 38.70 mm
SLOT_Z_CENTER = BASE_T + 4.50                      # 9.00 mm (4.5 mm ahead of back face)
SLOT_Z_HALF_LEN = 1.20                             # +/- 1.2 mm adjustment along Z
SLOT_D = 3.30                                      # M3 clearance


def make_stadium_2d(cx: float, cy: float, half_len_x: float, radius: float, n: int = 32):
    p1 = Point(cx - half_len_x, cy).buffer(radius, resolution=n)
    p2 = Point(cx + half_len_x, cy).buffer(radius, resolution=n)
    rect = sbox(cx - half_len_x, cy - radius, cx + half_len_x, cy + radius)
    return unary_union([p1, p2, rect])


def build_mount_mesh() -> trimesh.Trimesh:
    # 1. Base plate in XY, extruded along Z = [0, BASE_T]
    base_2d = sbox(-BASE_W / 2.0, 0.0, BASE_W / 2.0, BASE_H)
    base_2d = base_2d.buffer(-1.0, join_style=2).buffer(1.0, resolution=16)

    # Cut 2x M3 base mounting holes (X = +/-7.5, Y = 4.0)
    h_left = Point(-BASE_HOLE_HALF_X, BASE_HOLE_Y).buffer(BASE_HOLE_D / 2.0, resolution=36)
    h_right = Point(+BASE_HOLE_HALF_X, BASE_HOLE_Y).buffer(BASE_HOLE_D / 2.0, resolution=36)

    # Cut rear access window (X in [-4.5, 4.5], Y in [13.0, 38.5]) for LED & trimmer screw
    win = sbox(-4.5, WIN_Y0, 4.5, WIN_Y1).buffer(-1.0).buffer(1.0, resolution=12)

    base_2d_cut = base_2d.difference(unary_union([h_left, h_right, win]))
    base_mesh = trimesh.creation.extrude_polygon(base_2d_cut, height=BASE_T)

    # 2. Side mounting wall in YZ (extruded along X = [WALL_X0, WALL_X1])
    # In local 2D: x_loc = Z, y_loc = Y
    slot1 = make_stadium_2d(SLOT_Z_CENTER, SLOT_Y1, SLOT_Z_HALF_LEN, SLOT_D / 2.0)
    slot2 = make_stadium_2d(SLOT_Z_CENTER, SLOT_Y2, SLOT_Z_HALF_LEN, SLOT_D / 2.0)
    wall_zy = sbox(BASE_T - 0.5, BOTTOM_LIP_Y0, WALL_Z1, BASE_H)
    wall_zy_cut = wall_zy.difference(unary_union([slot1, slot2]))
    wall_mesh = trimesh.creation.extrude_polygon(wall_zy_cut, height=WALL_T)
    T_wall = np.array([
        [0.0, 0.0, 1.0, WALL_X0],
        [0.0, 1.0, 0.0, 0.0],
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ])
    wall_mesh.apply_transform(T_wall)

    # 3. Bottom alignment stop lip & stiffening rib (Y in [8.5, 10.5], X in [-3.5, 9.85], Z in [BASE_T-0.5, 16.0])
    bottom_lip = trimesh.creation.box(
        extents=[BOTTOM_LIP_X1 - BOTTOM_LIP_X0, BOTTOM_LIP_Y1 - BOTTOM_LIP_Y0, BOTTOM_LIP_Z1 - (BASE_T - 0.5)],
        transform=trimesh.transformations.translation_matrix([
            (BOTTOM_LIP_X0 + BOTTOM_LIP_X1) / 2.0,
            (BOTTOM_LIP_Y0 + BOTTOM_LIP_Y1) / 2.0,
            (BOTTOM_LIP_Z1 + BASE_T - 0.5) / 2.0,
        ]),
    )

    combined = trimesh.boolean.union([base_mesh, wall_mesh, bottom_lip], engine="manifold")
    combined.process(validate=True)
    return combined


def write_scad(path: str):
    scad = f"""// Parametric Omron E3Z-LS61 -> E18-D80NK 45-deg Bracket Mount
// Unit: mm | Support-free FDM print (Z=0 flat on print bed)
// Sensor flipped 180 deg around Z: cable exits cleanly at +Y (top), away from base M3 bolts & conveyor.
$fn = 48;

base_w = {BASE_W:.2f};
base_h = {BASE_H:.2f};
base_t = {BASE_T:.2f};
base_hole_half_x = {BASE_HOLE_HALF_X:.2f}; // 15.0 mm pitch
base_hole_y = {BASE_HOLE_Y:.2f};
base_hole_d = {BASE_HOLE_D:.2f};

sensor_y0 = {SENSOR_Y0:.2f};
sensor_h = {SENSOR_H:.2f};
sensor_hole_pitch = {SENSOR_HOLE_PITCH:.2f};

bottom_lip_x0 = {BOTTOM_LIP_X0:.2f};
bottom_lip_y0 = {BOTTOM_LIP_Y0:.2f};
bottom_lip_z1 = {BOTTOM_LIP_Z1:.2f};

wall_x0 = {WALL_X0:.2f};
wall_t = {WALL_T:.2f};
wall_z1 = {WALL_Z1:.2f};
slot_z = {SLOT_Z_CENTER:.2f};
slot_z_half = {SLOT_Z_HALF_LEN:.2f};
slot_d = {SLOT_D:.2f};

module slot_x(y_pos) {{
    hull() {{
        translate([wall_x0 - 1, y_pos, slot_z - slot_z_half]) rotate([0, 90, 0]) cylinder(h=wall_t + 2, d=slot_d);
        translate([wall_x0 - 1, y_pos, slot_z + slot_z_half]) rotate([0, 90, 0]) cylinder(h=wall_t + 2, d=slot_d);
    }}
}}

difference() {{
    union() {{
        // Base plate
        translate([-base_w/2, 0, 0]) cube([base_w, base_h, base_t]);
        // Side mounting wall for Omron E3Z-LS61 (cable exits at +Y top)
        translate([wall_x0, bottom_lip_y0, base_t - 0.5]) cube([wall_t, base_h - bottom_lip_y0, wall_z1 - base_t + 0.5]);
        // Bottom alignment stop lip & stiffening rib (clears M3 bolt heads)
        translate([bottom_lip_x0, bottom_lip_y0, base_t - 0.5]) cube([wall_x0 + wall_t - bottom_lip_x0, sensor_y0 - bottom_lip_y0, bottom_lip_z1 - base_t + 0.5]);
    }}
    // 2x M3 base holes (+/-7.5 mm)
    translate([-base_hole_half_x, base_hole_y, -1]) cylinder(h=base_t + 2, d=base_hole_d);
    translate([+base_hole_half_x, base_hole_y, -1]) cylinder(h=base_t + 2, d=base_hole_d);
    // Rear access window for E3Z LED & trimmer screw
    translate([-4.5, {WIN_Y0:.1f}, -1]) cube([9.0, {WIN_Y1 - WIN_Y0:.1f}, base_t + 2]);
    // 2x M3 sensor mounting slots (25.4 mm pitch)
    slot_x(sensor_y0 + sensor_h/2 - sensor_hole_pitch/2);
    slot_x(sensor_y0 + sensor_h/2 + sensor_hole_pitch/2);
}}
"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(scad)


def render_preview(mesh: trimesh.Trimesh, out_png: str):
    plt.rcParams["font.family"] = "sans-serif"
    plt.rcParams["font.sans-serif"] = ["Segoe UI", "Arial", "DejaVu Sans"]

    fig = plt.figure(figsize=(14.5, 6.2), dpi=220, facecolor="white")
    gs = fig.add_gridspec(1, 3, width_ratios=[1.25, 1.0, 1.0], wspace=0.22)

    # --- Panel 1: 3D Isometric view with ghosted Omron E3Z-LS61 ---
    ax1 = fig.add_subplot(gs[0], projection="3d")
    verts = mesh.vertices[mesh.faces]
    elev, azim = 26, -52
    el, az = math.radians(elev), math.radians(azim)
    vdir = np.array([math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)])
    normals = mesh.face_normals
    light = np.array([0.45, -0.55, 0.70])
    light /= np.linalg.norm(light)
    sh = np.clip(0.55 + 0.45 * (normals @ light), 0.35, 1.0)
    fcols = np.column_stack([0.15 * sh, 0.45 * sh, 0.85 * sh, np.ones_like(sh)])
    order = np.argsort(np.mean(verts, axis=1) @ vdir)
    coll = Poly3DCollection(verts[order], facecolors=fcols[order], edgecolors=(0.06, 0.14, 0.28, 0.18), linewidths=0.25)
    ax1.add_collection3d(coll)

    # Ghosted Omron E3Z-LS61 body (X in [-5.4, 5.4], Y in [10.5, 41.5], Z in [4.7, 24.7])
    bx0, bx1 = -SENSOR_W / 2.0, SENSOR_W / 2.0
    by0, by1 = SENSOR_Y0, SENSOR_Y1
    bz0, bz1 = BASE_T + 0.2, BASE_T + 0.2 + SENSOR_D
    s_quads = [
        [(bx0, by0, bz0), (bx1, by0, bz0), (bx1, by1, bz0), (bx0, by1, bz0)],
        [(bx0, by0, bz1), (bx1, by0, bz1), (bx1, by1, bz1), (bx0, by1, bz1)],
        [(bx0, by0, bz0), (bx1, by0, bz0), (bx1, by0, bz1), (bx0, by0, bz1)],
        [(bx0, by1, bz0), (bx1, by1, bz0), (bx1, by1, bz1), (bx0, by1, bz1)],
        [(bx0, by0, bz0), (bx0, by1, bz0), (bx0, by1, bz1), (bx0, by0, bz1)],
        [(bx1, by0, bz0), (bx1, by1, bz0), (bx1, by1, bz1), (bx1, by0, bz1)],
    ]
    ax1.add_collection3d(Poly3DCollection(s_quads, facecolors=(0.12, 0.14, 0.18, 0.28), edgecolors="#F59E0B", linewidths=1.1))
    ax1.set_xlim(-13, 13)
    ax1.set_ylim(-2, 46)
    ax1.set_zlim(-2, 28)
    ax1.set_box_aspect((26, 48, 30))
    ax1.view_init(elev=elev, azim=azim)
    ax1.set_axis_off()
    ax1.set_title("A. Phối cảnh 3D (kèm vị trí lắp Omron E3Z-LS61)", fontsize=10, fontweight="bold", color="#0F172A", pad=4)

    # --- Panel 2: Front View (XY) with exact mounting dimensions ---
    ax2 = fig.add_subplot(gs[1])
    ax2.set_xlim(-17, 17)
    ax2.set_ylim(-9, 53)
    ax2.set_aspect("equal")
    ax2.axis("off")
    ax2.add_patch(FancyBboxPatch((-BASE_W / 2, 0), BASE_W, BASE_H, boxstyle="round,pad=0,rounding_size=1.0",
                                 facecolor="#DBEAFE", edgecolor="#1E40AF", lw=1.6, zorder=1))
    ax2.add_patch(FancyBboxPatch((-4.5, WIN_Y0), 9.0, WIN_Y1 - WIN_Y0, boxstyle="round,pad=0,rounding_size=0.8",
                                 facecolor="white", edgecolor="#64748B", lw=1.0, ls="--", zorder=2))
    ax2.add_patch(Rectangle((WALL_X0, BOTTOM_LIP_Y0), WALL_T, BASE_H - BOTTOM_LIP_Y0, facecolor="#93C5FD", edgecolor="#1E3A8A", lw=1.4, zorder=3))
    ax2.add_patch(Rectangle((BOTTOM_LIP_X0, BOTTOM_LIP_Y0), BOTTOM_LIP_X1 - BOTTOM_LIP_X0, BOTTOM_LIP_Y1 - BOTTOM_LIP_Y0,
                            facecolor="#93C5FD", edgecolor="#1E3A8A", lw=1.2, zorder=3))
    ax2.add_patch(Rectangle((-SENSOR_W / 2, SENSOR_Y0), SENSOR_W, SENSOR_H, facecolor="none", edgecolor="#D97706", lw=1.6, ls="--", zorder=4))
    ax2.text(0, 26.0, "E3Z-LS61\n10.8×31\n(tâm X=0)", ha="center", va="center", fontsize=7.8, fontweight="bold", color="#92400E", zorder=5)
    for sx in (-BASE_HOLE_HALF_X, BASE_HOLE_HALF_X):
        ax2.add_patch(Circle((sx, BASE_HOLE_Y), BASE_BOSS_D / 2, fill=False, edgecolor="#64748B", lw=1.0, ls=":", zorder=4))
        ax2.add_patch(Circle((sx, BASE_HOLE_Y), BASE_HOLE_D / 2, facecolor="white", edgecolor="#0F172A", lw=1.3, zorder=5))
    ax2.annotate("Dây cảm biến\nra ngoài (+Y)", xy=(0, 48.0), xytext=(0, 41.5),
                 ha="center", va="bottom", fontsize=7.8, color="#0369A1", fontweight="bold",
                 arrowprops=dict(arrowstyle="->", color="#0369A1", lw=1.6))
    ax2.annotate("", xy=(-BASE_W / 2, -2.8), xytext=(BASE_W / 2, -2.8), arrowprops=dict(arrowstyle="<->", color="#0F172A", lw=1.1))
    ax2.text(0, -5.3, "20.9 mm (khớp ngàm cũ)", ha="center", va="center", fontsize=8.0, fontweight="bold", color="#0F172A")
    ax2.text(11.6, 4.0, "2× Ø3.3\n(±7.5 mm)", ha="left", va="center", fontsize=7.5, fontweight="bold", color="#B91C1C")
    ax2.set_title("B. Hình chiếu đứng (mặt bắt giá 45°)", fontsize=10, fontweight="bold", color="#0F172A", pad=4)

    # --- Panel 3: Side View (ZY) showing 25.4 mm M3 slots ---
    ax3 = fig.add_subplot(gs[2])
    ax3.set_xlim(-5, 34)
    ax3.set_ylim(-9, 53)
    ax3.set_aspect("equal")
    ax3.axis("off")
    ax3.add_patch(Rectangle((0, 0), BASE_T, BASE_H, facecolor="#DBEAFE", edgecolor="#1E40AF", lw=1.5, zorder=1))
    ax3.add_patch(Rectangle((BASE_T, BOTTOM_LIP_Y0), WALL_Z1 - BASE_T, BASE_H - BOTTOM_LIP_Y0, facecolor="#93C5FD", edgecolor="#1E3A8A", lw=1.5, zorder=2))
    ax3.add_patch(Rectangle((BASE_T, BOTTOM_LIP_Y0), BOTTOM_LIP_Z1 - BASE_T, BOTTOM_LIP_Y1 - BOTTOM_LIP_Y0,
                            facecolor="#60A5FA", edgecolor="#1E3A8A", lw=1.3, zorder=3))
    ax3.add_patch(Rectangle((BASE_T, SENSOR_Y0), SENSOR_D, SENSOR_H, facecolor="#FEF3C7", edgecolor="#D97706", lw=1.5, ls="--", alpha=0.45, zorder=3))
    for sy in (SLOT_Y1, SLOT_Y2):
        ax3.add_patch(FancyBboxPatch((SLOT_Z_CENTER - SLOT_Z_HALF_LEN, sy - SLOT_D / 2),
                                     2 * SLOT_Z_HALF_LEN, SLOT_D,
                                     boxstyle=f"round,pad=0,rounding_size={SLOT_D/2}",
                                     facecolor="white", edgecolor="#0F172A", lw=1.3, zorder=5))
    ax3.annotate("", xy=(26.5, SLOT_Y1), xytext=(26.5, SLOT_Y2), arrowprops=dict(arrowstyle="<->", color="#B91C1C", lw=1.2))
    ax3.text(27.5, 26.0, "25.4 mm\n(2 lỗ M3\nE3Z-LS61)", ha="left", va="center", fontsize=7.6, fontweight="bold", color="#B91C1C")
    ax3.annotate("Mắt quang +Z\n(nhô 2.5 mm)", xy=(24.8, 26.0), xytext=(15.0, 2.0),
                 ha="center", va="center", fontsize=7.6, fontweight="bold", color="#047857",
                 arrowprops=dict(arrowstyle="->", color="#047857", lw=1.3))
    ax3.annotate("Dây ra ngoài (+Y)", xy=(14.5, 48.0), xytext=(14.5, 41.5),
                 ha="center", va="bottom", fontsize=7.8, color="#0369A1", fontweight="bold",
                 arrowprops=dict(arrowstyle="->", color="#0369A1", lw=1.6))
    ax3.annotate("", xy=(0, -2.8), xytext=(WALL_Z1, -2.8), arrowprops=dict(arrowstyle="<->", color="#0F172A", lw=1.1))
    ax3.text(WALL_Z1 / 2, -5.3, "22.0 mm (đế 4.5 mm)", ha="center", va="center", fontsize=8.0, fontweight="bold", color="#0F172A")
    ax3.set_title("C. Hình chiếu cạnh (vách bắt cảm biến)", fontsize=10, fontweight="bold", color="#0F172A", pad=4)

    fig.suptitle("BẢN VẼ PART CHUYỂN ĐỔI CẢM BIẾN OMRON E3Z-LS61 LẮP VÀO NGÀM E18-D80NK (DÂY RA NGOÀI HƯỚNG +Y)",
                 fontsize=11.5, fontweight="bold", color="#0F172A", y=0.98)
    plt.savefig(out_png, dpi=220, facecolor="white", bbox_inches="tight", pad_inches=0.22)
    plt.close(fig)


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    mesh = build_mount_mesh()
    stl_path = os.path.join(OUT_DIR, "omron_e3z_ls61_to_e18_mount.stl")
    scad_path = os.path.join(OUT_DIR, "omron_e3z_ls61_to_e18_mount.scad")
    png_path = os.path.join(OUT_DIR, "preview_omron_e3z_ls61_mount.png")

    mesh.export(stl_path)
    write_scad(scad_path)
    render_preview(mesh, png_path)
    os.makedirs(os.path.dirname(ARTIFACT_PREVIEW), exist_ok=True)
    shutil.copy2(png_path, ARTIFACT_PREVIEW)

    ext = mesh.bounding_box.extents
    print(f"STL: {stl_path}")
    print(f"SCAD: {scad_path}")
    print(f"Watertight: {mesh.is_watertight} | IsVolume: {mesh.is_volume} | Volume: {mesh.volume:.1f} mm^3")
    print(f"Bounding Box (X, Y, Z): {ext[0]:.2f} x {ext[1]:.2f} x {ext[2]:.2f} mm")


if __name__ == "__main__":
    main()
