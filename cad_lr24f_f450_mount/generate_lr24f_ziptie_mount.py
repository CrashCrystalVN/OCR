"""Parametric 3D CAD generator for V3: 100% Zero-Overhang, Zero-Tunnel Open-Channel
Zip-Tie / Electrical-Tape Mount for MicoAir LR24-F on Quadcopter F450 Landing Gear.

Reuses geometry primitives and AP214 STEP exporter from generate_lr24f_mount.py.

V3 Support-Free Design:
  - Mathematically ZERO overhangs above Z = 0 (every downward face sits on Z = 0).
  - 2 x open-top leg-strap channels (Y = +/-10.50 mm, 5.0 x 1.80 mm recess at Z = 1.60..3.40)
    keep leg zip-ties/tape completely below the LR24-F without enclosed tunnels.
  - 100% flat unobstructed bottom (29.4 x 38.4 mm) fits 8-26 mm legs (including 16-21 mm F450).
  - Pure 90-deg vertical cradle walls + open-top center strap notches (Y in [-2.50, +2.50]).
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np
from PIL import Image
from shapely.geometry import Polygon, box as sbox
import trimesh

from generate_lr24f_mount import (
    cs_diff,
    cs_union,
    extrude_poly,
    make_box,
    make_cyl,
    plot_mesh_3d,
    rounded_box_poly,
    set_axes_equal,
    write_step_ap214,
)

OUT_DIR = os.path.dirname(os.path.abspath(__file__))


@dataclass(frozen=True)
class V3Params:
    # MicoAir LR24-F official casing (34.0 x 25.8 x 11.0 mm, waist 20.0 mm)
    lr_len: float = 34.00
    lr_sma_len: float = 9.40
    lr_waist_w: float = 20.00         # official datasheet waist width
    lr_boss_w: float = 25.85          # outer boss width
    lr_height: float = 11.00

    # Overall 1-piece open-base footprint (fits 8-26 mm leg widths flush)
    body_out_x: float = 14.70         # 29.40 mm wide
    body_out_y: float = 19.20         # 38.40 mm long
    corner_r: float = 2.50
    skin_thick: float = 1.60          # solid base skin under open channels (Z = 0..1.60)
    base_thick: float = 3.40          # cradle floor at Z = 3.40 (1.80 mm channel depth)

    # Open-top leg-strap channels (Y = +/-10.50 mm, Z = 1.60 .. top)
    chan_w: float = 5.00              # Y in [+/-8.00, +/-13.00]
    leg_chan_y: float = 10.50

    # Top LR24-F cradle (Z = 3.40 .. 12.40 mm) - strictly 90-deg vertical walls!
    waist_in_x: float = 10.30         # 20.60 mm cavity (+0.30 mm/side over 20.00 mm)
    waist_wall_t: float = 2.20        # outer X = +/-12.50 mm
    waist_wall_h: float = 9.00        # Z = 3.40 .. 12.40 mm
    waist_half_y: float = 3.70        # Y in [-3.70, +3.70]
    strap_notch_w: float = 5.00       # Y in [-2.50, +2.50] open-top waist strap seat
    strap_notch_d: float = 1.00       # Z = 11.40 .. 12.40 mm
    boss_in_x: float = 13.25          # 26.50 mm boss pocket
    boss_wall_h: float = 6.00         # Z = 3.40 .. 9.40 mm
    end_in_y: float = 17.30           # 34.60 mm inner length
    port_open_w: float = 13.60        # open at both ends for SMA & USB-C/GH1.25


P3 = V3Params()


def build_v3_mount(p: V3Params = P3) -> trimesh.Trimesh:
    """Build V3 100% zero-overhang open-channel zip-tie / tape mount (flat on Z=0)."""
    # 1. Base deck (Z = 0 .. 3.40 mm)
    deck_2d = rounded_box_poly(-p.body_out_x, -p.body_out_y, p.body_out_x, p.body_out_y, r=p.corner_r)
    parts: list[trimesh.Trimesh] = [extrude_poly(deck_2d, 0.0, p.base_thick)]

    z_b = p.base_thick                                  # 3.40
    z_top = z_b + p.waist_wall_h                        # 12.40
    x_in = p.waist_in_x                                 # 10.30
    x_out = x_in + p.waist_wall_t                       # 12.50

    # 2. Central waist guide walls (strictly vertical, zero overhang nibs, rooted into deck)
    wall_parts: list[trimesh.Trimesh] = []
    for sx in (-1.0, 1.0):
        wx0, wx1 = (x_in, x_out) if sx > 0 else (-x_out, -x_in)
        wall_parts.append(make_box(wx0, wx1, -p.waist_half_y, p.waist_half_y, z_b - 0.50, z_top))

    # 3. Axial boss stops (|Y| in [4.10, 4.95]) & boss pocket walls (|Y| in [4.95, 17.30])
    for sy in (-1.0, 1.0):
        y_ax0, y_ax1 = (4.10, 4.95) if sy > 0 else (-4.95, -4.10)
        y_sd0, y_sd1 = (4.95, p.end_in_y) if sy > 0 else (-p.end_in_y, -4.95)
        for sx in (-1.0, 1.0):
            ax_x0, ax_x1 = (10.50, p.body_out_x) if sx > 0 else (-p.body_out_x, -10.50)
            wall_parts.append(make_box(ax_x0, ax_x1, y_ax0, y_ax1, z_b - 0.50, z_b + p.boss_wall_h))

            sd_x0, sd_x1 = (p.boss_in_x, p.body_out_x) if sx > 0 else (-p.body_out_x, -p.boss_in_x)
            wall_parts.append(make_box(sd_x0, sd_x1, y_sd0, y_sd1, z_b - 0.50, z_b + p.boss_wall_h))

        # 4. Corner end stops (|Y| in [17.30, 19.20], central 13.60 mm open down to Z=3.40)
        y_end0, y_end1 = (p.end_in_y, p.body_out_y + 0.5) if sy > 0 else (-p.body_out_y - 0.5, -p.end_in_y)
        end_band = deck_2d.intersection(sbox(-p.body_out_x - 0.5, y_end0, p.body_out_x + 0.5, y_end1))
        end_walls = end_band.difference(sbox(-p.port_open_w / 2.0, -p.body_out_y - 1.0, p.port_open_w / 2.0, p.body_out_y + 1.0))
        wall_parts.append(extrude_poly(end_walls, z_b - 0.50, z_b + p.boss_wall_h))

    # Clip all upper walls cleanly inside deck_2d outer silhouette so rounded corners never overhang Z=3.40
    footprint_prism = extrude_poly(deck_2d, 0.0, z_top + 1.0)
    upper_walls = trimesh.boolean.intersection([cs_union(wall_parts), footprint_prism], engine="manifold")
    solid = cs_union(parts + [upper_walls])

    # 5. Open-sky cutouts ONLY (no tunnels, no bottom grooves, zero downward faces above Z=0!)
    cutters: list[trimesh.Trimesh] = []

    # 5a. 2 x Open-top leg-strap channels at Y = +/-10.50 mm (Z = 1.60 .. Z_top + 5)
    for ty in (-p.leg_chan_y, p.leg_chan_y):
        cutters.append(make_box(
            -p.body_out_x - 1.0, p.body_out_x + 1.0,
            ty - p.chan_w / 2.0, ty + p.chan_w / 2.0,
            p.skin_thick, z_top + 5.0,
        ))

    # 5b. Open-top waist strap seat notches on top of central waist walls (Z = 11.40 .. 12.40+)
    cutters.append(make_box(
        -x_out - 0.5, x_out + 0.5,
        -p.strap_notch_w / 2.0, p.strap_notch_w / 2.0,
        z_top - p.strap_notch_d, z_top + 5.0,
    ))

    return cs_diff(solid, cutters)


def build_lr24f_official_envelope(p: V3Params = P3) -> trimesh.Trimesh:
    """Official MicoAir LR24-F casing envelope (34.0 x 20.0 waist x 11.0 + 4 bosses 25.85 wide)."""
    z0 = p.base_thick
    z1 = z0 + p.lr_height
    body_2d = rounded_box_poly(-p.lr_waist_w / 2.0, -p.lr_len / 2.0, p.lr_waist_w / 2.0, p.lr_len / 2.0, r=2.8)
    parts = [extrude_poly(body_2d, z0, z1)]
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            parts.append(make_cyl(sx * 10.10, sy * 9.45, z0, z1, 2.825, sections=24))
    return cs_union(parts)


def generate_v3_preview(mount: trimesh.Trimesh, lr_env: trimesh.Trimesh, p: V3Params, out_png: str) -> None:
    """Create 4-panel V3 zero-overhang technical & assembly preview."""
    fig = plt.figure(figsize=(15, 11.5), dpi=160, facecolor="#f8fafc")
    fig.suptitle(
        "V3 (Zero Support / Zero Overhang): Open-Channel Zip-Tie Mount for F450 Leg",
        fontsize=15, fontweight="bold", color="#0f172a", y=0.97,
    )

    ys = np.linspace(-28.0, 28.0, 25)
    x_curve = -(ys ** 2) / (2.0 * 176.0)
    leg_w = 18.50
    leg_t = 5.20
    poly_leg = Polygon(list(zip(x_curve - leg_w / 2.0, ys)) + list(reversed(list(zip(x_curve + leg_w / 2.0, ys)))))
    leg_mesh = extrude_poly(poly_leg, -leg_t, 0.0)

    sma_rot = make_cyl(0.0, 0.0, 0.0, p.lr_sma_len, 3.2, sections=18)
    sma_rot.apply_transform(trimesh.transformations.rotation_matrix(-math.pi / 2.0, [1.0, 0.0, 0.0]))
    sma_rot.apply_translation([0.0, p.lr_len / 2.0, p.base_thick + p.lr_height - 4.2])

    def strap_loop(y_c: float, z_bot: float, z_top: float, x_half: float) -> trimesh.Trimesh:
        outer = make_box(-x_half, x_half, y_c - 1.9, y_c + 1.9, z_bot, z_top)
        inner = make_box(-x_half + 1.1, x_half - 1.1, y_c - 2.3, y_c + 2.3, z_bot + 1.1, z_top - 1.1)
        return cs_diff(outer, [inner])

    # Leg straps sit cleanly inside open channels (Z=1.60..3.10, below LR24-F at Z=3.40!)
    leg_straps = [strap_loop(sy * p.leg_chan_y, -leg_t - 1.1, 3.2, 15.6) for sy in (-1.0, 1.0)]
    # Center strap wraps around LR24-F + Mount + Leg via top waist notches
    waist_strap = strap_loop(0.0, -leg_t - 1.1, p.base_thick + p.lr_height + 1.2, 13.4)

    # Panel 1: 3D Assembled View
    ax1 = fig.add_subplot(2, 2, 1, projection="3d", facecolor="#ffffff")
    plot_mesh_3d(ax1, mount, "#0284c7", alpha=0.92)
    plot_mesh_3d(ax1, leg_mesh, "#1e293b", alpha=0.72)
    plot_mesh_3d(ax1, lr_env, "#94a3b8", alpha=0.45)
    plot_mesh_3d(ax1, sma_rot, "#d97706", alpha=0.95)
    for st in leg_straps:
        plot_mesh_3d(ax1, st, "#dc2626", alpha=0.85)
    plot_mesh_3d(ax1, waist_strap, "#10b981", alpha=0.82)
    set_axes_equal(ax1, (-20, 20), (-28, 28), (-10, 20))
    ax1.view_init(elev=25, azim=-48)
    ax1.set_title("1. Assembled View (Leg Straps Recessed Below Radio)", fontsize=10.5, fontweight="bold", color="#1e293b", pad=8)
    ax1.set_xlabel("X (mm)"); ax1.set_ylabel("Y (mm)"); ax1.set_zlabel("Z (mm)")

    # Panel 2: Bare Mount Top-Isometric (Zero Roofs / Zero Overhangs!)
    ax2 = fig.add_subplot(2, 2, 2, projection="3d", facecolor="#ffffff")
    plot_mesh_3d(ax2, mount, "#0ea5e9", alpha=0.95)
    set_axes_equal(ax2, (-18, 18), (-22, 22), (-2, 16))
    ax2.view_init(elev=42, azim=-52)
    ax2.set_title("2. Bare Mount (100% Open-Sky Channels = 0 Support!)", fontsize=10.5, fontweight="bold", color="#1e293b", pad=8)
    ax2.set_xlabel("X (mm)"); ax2.set_ylabel("Y (mm)"); ax2.set_zlabel("Z (mm)")

    # Panel 3: Dual Cross-Section X-Z at Y = +/-10.5 mm (Red) & Y = 0 mm (Green)
    ax3 = fig.add_subplot(2, 2, 3, facecolor="#ffffff")
    ax3.set_aspect("equal")
    # Solid base skin Z=0..1.60 across full 29.4 mm
    ax3.add_patch(mpatches.Rectangle((-14.7, 0.0), 29.4, 1.6, fc="#bae6fd", ec="#0369a1", lw=1.4, label="Z=0..1.6 Solid Skin"))
    # At Y=0: deck Z=1.6..3.4 + vertical waist walls Z=3.4..12.4 (notched at Z=11.4)
    ax3.add_patch(mpatches.Rectangle((-14.7, 1.6), 29.4, 1.8, fc="#7dd3fc", ec="#0369a1", lw=1.2, alpha=0.65))
    for sgn in (-1, 1):
        w_pts = np.array([(10.3, 3.4), (12.5, 3.4), (12.5, 11.4), (10.3, 11.4)])
        w_pts[:, 0] *= sgn
        ax3.add_patch(mpatches.Polygon(w_pts, fc="#38bdf8", ec="#0369a1", lw=1.4))

    # F450 leg (18.5 mm wide x 5.2 mm thick)
    ax3.add_patch(mpatches.Rectangle((-9.25, -5.2), 18.5, 5.2, fc="#334155", ec="#0f172a", lw=1.3, alpha=0.90))
    ax3.text(0, -2.6, "F450 Leg (16-21 mm wide)", ha="center", va="center", fontsize=8, color="#ffffff", fontweight="bold")

    # LR24-F module sitting on Z=3.40 mm
    ax3.add_patch(mpatches.Rectangle((-10.0, 3.4), 20.0, 11.0, fc="#e2e8f0", ec="#334155", lw=1.3, alpha=0.85))
    ax3.text(0, 8.9, "LR24-F (20.0 x 11.0 mm)", ha="center", va="center", fontsize=8, color="#0f172a", fontweight="bold")

    # Red recessed leg zip-tie inside open Y=+/-10.5 channel (Z=1.60..3.10)
    ax3.add_patch(mpatches.Rectangle((-14.7, -5.6), 29.4, 8.7, fill=False, ec="#dc2626", lw=2.2, ls=":"))
    # Green outer waist lock zip-tie / tape (Y=0)
    ax3.add_patch(mpatches.Rectangle((-13.0, -6.0), 26.0, 21.0, fill=False, ec="#10b981", lw=2.2, ls="--"))

    ax3.annotate("Center Waist Lock (Green, Y=0)\nwraps LR24-F + Mount + Leg", xy=(12.5, 11.4), xytext=(0, 17.5),
                 ha="center", fontsize=8, fontweight="bold", color="#047857",
                 bbox=dict(boxstyle="round,pad=0.25", fc="#d1fae5", ec="#10b981"),
                 arrowprops=dict(arrowstyle="->", color="#059669", lw=1.2))
    ax3.annotate("2 x Leg Straps (Red, Y=±10.5) sit in OPEN\n5.0 x 1.8 mm channels (Z=1.6..3.4) under LR24-F",
                 xy=(-12.5, 2.3), xytext=(0, -8.8),
                 ha="center", fontsize=8, fontweight="bold", color="#b91c1c",
                 bbox=dict(boxstyle="round,pad=0.25", fc="#fee2e2", ec="#dc2626"),
                 arrowprops=dict(arrowstyle="->", color="#dc2626", lw=1.2))

    ax3.set_xlim(-18.5, 18.5); ax3.set_ylim(-11.2, 20.5)
    ax3.grid(True, linestyle=":", alpha=0.5)
    ax3.set_title("3. Cross-Section X-Z (All 90° Vertical Walls, Zero Bridges)", fontsize=10.5, fontweight="bold", color="#1e293b", pad=8)
    ax3.set_xlabel("X (mm)"); ax3.set_ylabel("Z (mm)")

    # Panel 4: Photo Overlay on Image 2
    ax4 = fig.add_subplot(2, 2, 4, facecolor="#ffffff")
    img2_path = r"C:/Users/huy83/.gemini/antigravity/brain/7958e2b8-dace-4645-bcba-5cb9b3c4696b/.user_uploaded/media_1795488476595_20a5b79e.jpg"
    if os.path.exists(img2_path):
        im2 = Image.open(img2_path)
        ax4.imshow(im2)
        cx, cy = 138, 102
        ang = math.radians(-38)
        w_px, h_px = 56, 42
        rect = mpatches.Rectangle((cx - w_px / 2, cy - h_px / 2), w_px, h_px,
                                  angle=-38, rotation_point="center",
                                  fc="#0284c7", ec="#facc15", lw=2.0, alpha=0.58)
        ax4.add_patch(rect)
        for offset, col in [(-16, "#ef4444"), (0, "#10b981"), (16, "#ef4444")]:
            px = cx + math.cos(ang) * offset
            py = cy + math.sin(ang) * offset
            nx = -math.sin(ang) * (h_px * 0.56)
            ny = math.cos(ang) * (h_px * 0.56)
            ax4.plot([px - nx, px + nx], [py - ny, py + ny], color=col, lw=3.0)
        dx_ant = math.cos(ang) * (w_px / 2 + 12)
        dy_ant = math.sin(ang) * (w_px / 2 + 12)
        ax4.plot([cx + math.cos(ang) * w_px / 2, cx + dx_ant],
                 [cy + math.sin(ang) * w_px / 2, cy + dy_ant], color="#f59e0b", lw=4.5)
        ax4.annotate("V3 Print Flat on Z=0\n0.0 g Support Material Required!",
                     xy=(cx, cy), xytext=(22, 208),
                     fontsize=8.2, fontweight="bold", color="#0f172a",
                     bbox=dict(boxstyle="round,pad=0.3", fc="#f8fafc", ec="#0284c7"),
                     arrowprops=dict(arrowstyle="->", color="#0284c7", lw=1.3))
        ax4.set_xlim(10, 310); ax4.set_ylim(240, 10)
    ax4.axis("off")
    ax4.set_title("4. Placement & Strap Sequence on Image 2", fontsize=10.5, fontweight="bold", color="#1e293b", pad=8)

    plt.tight_layout(rect=[0, 0.01, 1, 0.94])
    plt.savefig(out_png, dpi=160)
    plt.close(fig)


def main() -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    mount = build_v3_mount()
    lr_official = build_lr24f_official_envelope()

    stl_path = os.path.join(OUT_DIR, "micoair_lr24f_f450_ziptie_mount.stl")
    mount.export(stl_path)

    min_z = float(mount.bounds[0][2])
    n_parts = len(mount.split(only_watertight=False))
    dims = np.round(mount.extents, 2)
    print("=== V3 ZERO-OVERHANG MESH VERIFICATION ===")
    print(f"  micoair_lr24f_f450_ziptie_mount.stl: watertight={mount.is_watertight}, "
          f"winding={mount.is_winding_consistent}, min_z={min_z:.4f}, components={n_parts}, "
          f"size={dims.tolist()} mm, vol={mount.volume:.1f} mm^3, faces={len(mount.faces)}")
    assert mount.is_watertight
    assert mount.is_winding_consistent
    assert abs(min_z) < 1e-4
    assert n_parts == 1

    # MATHEMATICAL ZERO-OVERHANG ASSERTION:
    # Every downward-facing triangle (normal_z < -0.01) MUST lie strictly on Z == 0.0!
    normals = mount.face_normals
    tris = mount.vertices[mount.faces]
    down_idx = np.where(normals[:, 2] < -0.01)[0]
    down_max_z = tris[down_idx, :, 2].max(axis=1) if len(down_idx) else np.array([0.0])
    overhang_count = int(np.sum(down_max_z > 1e-4))
    print(f"  Downward faces: total={len(down_idx)}, overhangs_above_Z0={overhang_count} (must be 0)")
    assert overhang_count == 0, f"Detected {overhang_count} overhang faces above Z=0!"

    # Interference check 1: Official LR24-F (20.00 mm waist, 34.00 mm length, 25.85 mm bosses) at Z=3.40
    inter_lr = trimesh.boolean.intersection([mount, lr_official], engine="manifold")
    vol_lr = float(inter_lr.volume) if len(inter_lr.faces) else 0.0

    # Interference check 2: 2 x open-channel leg zip-ties (4.5 x 1.5 mm) at Y = +/-10.50, Z = 1.65..3.15
    leg_zips = cs_union([
        make_box(-20.0, 20.0, ty - 2.25, ty + 2.25, 1.65, 3.15)
        for ty in (-P3.leg_chan_y, P3.leg_chan_y)
    ])
    inter_zips = trimesh.boolean.intersection([mount, leg_zips], engine="manifold")
    vol_zips = float(inter_zips.volume) if len(inter_zips.faces) else 0.0

    # Check leg zip-ties do NOT touch LR24-F above Z=3.40!
    inter_zip_lr = trimesh.boolean.intersection([leg_zips, lr_official], engine="manifold")
    vol_zip_lr = float(inter_zip_lr.volume) if len(inter_zip_lr.faces) else 0.0

    # Interference check 3: Wide 22.0 mm test leg placed flush below Z = 0
    wide_leg = make_box(-11.0, 11.0, -30.0, 30.0, -6.0, 0.0)
    inter_leg = trimesh.boolean.intersection([mount, wide_leg], engine="manifold")
    vol_leg = float(inter_leg.volume) if len(inter_leg.faces) else 0.0

    print("=== V3 INTERFERENCE & CLEARANCE CHECK ===")
    print(f"  LR24-F (official 20.0mm) vs Mount overlap: {vol_lr:.4f} mm^3 (must be 0.0000)")
    print(f"  2 x Leg Zip-Ties (4.5x1.5mm) vs Mount:     {vol_zips:.4f} mm^3 (must be 0.0000)")
    print(f"  2 x Leg Zip-Ties vs LR24-F overlap:        {vol_zip_lr:.4f} mm^3 (must be 0.0000)")
    print(f"  Wide Leg (22.0mm) below Z=0 overlap:       {vol_leg:.4f} mm^3 (must be 0.0000)")
    assert vol_lr < 1e-3
    assert vol_zips < 1e-3
    assert vol_zip_lr < 1e-3
    assert vol_leg < 1e-3

    # Export STEP AP214
    step_path = os.path.join(OUT_DIR, "micoair_lr24f_f450_ziptie_mount.step")
    n_step_faces = write_step_ap214([("LR24F_F450_ZeroSupport_Mount_V3", mount)], step_path)
    print(f"  micoair_lr24f_f450_ziptie_mount.step: exported {n_step_faces} ADVANCED_FACE entities")
    assert n_step_faces > 100

    # Export preview PNG
    png_path = os.path.join(OUT_DIR, "preview_v2_ziptie_mount.png")
    generate_v3_preview(mount, lr_official, P3, png_path)
    print(f"  preview_v2_ziptie_mount.png: saved ({os.path.getsize(png_path)} bytes)")


if __name__ == "__main__":
    main()
