"""Parametric 3D CAD generator for MicoAir LR24-F parallel clamp mount on F450 landing gear.

Outputs inside ./cad_lr24f_f450_mount/:
  - micoair_lr24f_f450_base.stl
  - micoair_lr24f_f450_clamp_cap.stl
  - micoair_lr24f_f450_shims.stl
  - micoair_lr24f_f450_print_plate.stl
  - micoair_lr24f_f450_mount.step
  - preview_technical_drawing.png

Dimension sources:
  - MicoAir LR24-F official datasheet & technical drawing (34.0 x 25.8 x 11.0 mm casing,
    20.0 mm waist, 20.2 x 18.9 mm screw boss spacing, 43.4 mm total length w/ SMA).
  - F450 landing gear strut at Image 2 target zone calibrated from Image 1 against
    330 x 8 mm skid tubes (~0.442 mm/px): 7.85-9.39 mm curved width, R ~ 176 mm,
    unmeasured mold thickness designed for 4.0-6.5 mm range.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
import numpy as np
from PIL import Image
from shapely.geometry import Polygon, box as sbox
from shapely.ops import unary_union
import trimesh


OUT_DIR = os.path.dirname(os.path.abspath(__file__))


@dataclass(frozen=True)
class MountParams:
    # MicoAir LR24-F verified casing geometry (mm)
    lr_len: float = 34.00
    lr_sma_len: float = 9.40
    lr_waist_w: float = 20.15
    lr_boss_w: float = 25.85
    lr_height: float = 11.00
    lr_waist_half_len: float = 4.00   # symmetric clear waist Y in [-4.0, +4.0]
    lr_boss_y_min: float = 4.40
    lr_boss_y_max: float = 14.50

    # Cradle clearances & walls (mm)
    fit_xy: float = 0.45              # total XY clearance on waist (0.225 mm / side)
    fit_len: float = 0.60             # total Y clearance (34.60 mm inner pocket)
    fit_boss_w: float = 0.65          # 26.50 mm boss pocket width
    fit_z: float = 0.20               # 11.20 mm vertical clearance under snap lip
    base_thick: float = 5.50
    waist_wall_t: float = 1.60        # outer X = +/-11.90 mm (4 x 0.4mm perimeters, low bending strain)
    snap_overhang: float = 0.50       # inward snap catch per side (19.60 mm throat for 20.15 mm waist)
    boss_wall_t: float = 1.75         # outer X = +/-15.00 mm
    boss_wall_h: float = 6.50         # Z = 5.50 .. 12.00 mm
    end_wall_t: float = 2.00          # Y outer = +/-19.30 mm
    end_wall_h: float = 6.00          # Z = 5.50 .. 11.50 mm
    port_open_w: float = 13.60        # X in [-6.80, +6.80] open down to Z=5.50

    # Clamp hardware & F450 leg range (mm)
    bolt_x: float = 15.00             # 30.0 mm center-to-center
    bolt_d: float = 3.40              # M3 clearance
    nut_af: float = 5.65              # M3 hex nut across-flats (DIN 934 = 5.5 mm)
    nut_depth: float = 2.80           # Z = 2.70 .. 5.50 mm
    ear_half_y: float = 6.00          # 12.0 mm bolt ear width
    ear_outer_x: float = 19.20        # 38.4 mm span across clamp ears

    # Clamp cap & shims
    cap_half_y: float = 12.00         # 24.0 mm clamping jaw length
    cap_floor: float = 3.50           # outer flat backing
    cap_wall_h: float = 3.50          # Z = 3.50 .. 7.00 mm (7.0 mm total)
    cap_chan_w: float = 11.20         # fits up to 11.0 mm or shims
    ziptie_w: float = 4.60            # backup 3.6-4.0 mm zip-tie slot width
    ziptie_h: float = 1.80
    ziptie_x_in: float = 9.70
    ziptie_x_out: float = 11.60


P = MountParams()


def rounded_box_poly(x0: float, y0: float, x1: float, y1: float, r: float, segs: int = 12) -> Polygon:
    """Create a 2D shapely rounded rectangle with exact outer bounds [x0, x1] x [y0, y1]."""
    r = min(r, (x1 - x0) / 2.0 - 1e-4, (y1 - y0) / 2.0 - 1e-4)
    if r <= 0:
        return sbox(x0, y0, x1, y1)
    return sbox(x0 + r, y0 + r, x1 - r, y1 - r).buffer(r, quad_segs=segs)


def extrude_poly(poly, z0: float, z1: float) -> trimesh.Trimesh:
    """Extrude a shapely Polygon or MultiPolygon from z0 to z1 as a watertight mesh."""
    geoms = list(poly.geoms) if hasattr(poly, "geoms") else [poly]
    meshes = []
    for g in geoms:
        if g.geom_type == "Polygon" and not g.is_empty:
            m = trimesh.creation.extrude_polygon(g, height=z1 - z0)
            m.apply_translation([0.0, 0.0, z0])
            meshes.append(m)
    return cs_union(meshes)


def make_box(x0: float, x1: float, y0: float, y1: float, z0: float, z1: float) -> trimesh.Trimesh:
    """Axis-aligned watertight box over [x0, x1] x [y0, y1] x [z0, z1]."""
    m = trimesh.creation.box(extents=[x1 - x0, y1 - y0, z1 - z0])
    m.apply_translation([(x0 + x1) / 2.0, (y0 + y1) / 2.0, (z0 + z1) / 2.0])
    return m


def make_cyl(x: float, y: float, z0: float, z1: float, radius: float, sections: int = 32) -> trimesh.Trimesh:
    """Vertical Z-aligned cylinder from z0 to z1."""
    m = trimesh.creation.cylinder(radius=radius, height=z1 - z0, sections=sections)
    m.apply_translation([x, y, (z0 + z1) / 2.0])
    return m


def make_hex_prism(x: float, y: float, z0: float, z1: float, af: float) -> trimesh.Trimesh:
    """Hexagon pocket with flats parallel to Y (X half-width = af/2)."""
    r_circ = (af / 2.0) / math.cos(math.pi / 6.0)
    pts = [(x + r_circ * math.sin(k * math.pi / 3.0),
            y + r_circ * math.cos(k * math.pi / 3.0)) for k in range(6)]
    return extrude_poly(Polygon(pts), z0, z1)


def cs_union(meshes: list[trimesh.Trimesh]) -> trimesh.Trimesh:
    if len(meshes) == 1:
        return meshes[0]
    return trimesh.boolean.union(meshes, engine="manifold")


def cs_diff(base: trimesh.Trimesh, cutters: list[trimesh.Trimesh]) -> trimesh.Trimesh:
    if not cutters:
        return base
    return trimesh.boolean.difference([base, cs_union(cutters)], engine="manifold")


def build_base_mount(p: MountParams = P) -> trimesh.Trimesh:
    """Build Part 1: Base_Mount (flat at Z=0, zero-support printable)."""
    waist_in_x = (p.lr_waist_w + p.fit_xy) / 2.0        # 10.30 mm
    waist_out_x = waist_in_x + p.waist_wall_t           # 12.10 mm
    boss_in_x = (p.lr_boss_w + p.fit_boss_w) / 2.0      # 13.25 mm
    body_out_x = boss_in_x + p.boss_wall_t              # 15.00 mm
    end_in_y = (p.lr_len + p.fit_len) / 2.0             # 17.30 mm
    body_out_y = end_in_y + p.end_wall_t                # 19.30 mm

    # 1. Base plate + M3 clamp bolt ears (Z = 0 .. 5.50 mm)
    main_plate_2d = rounded_box_poly(-body_out_x, -body_out_y, body_out_x, body_out_y, r=2.5)
    ear_plate_2d = rounded_box_poly(-p.ear_outer_x, -p.ear_half_y, p.ear_outer_x, p.ear_half_y, r=4.0)
    # Smooth ear fillet gussets transitioning Y from 6.0 to 10.0 at |X| = 15.0
    gusset_l = Polygon([(-p.ear_outer_x + 2.5, 0), (-body_out_x, 10.2), (-body_out_x, -10.2)])
    gusset_r = Polygon([(p.ear_outer_x - 2.5, 0), (body_out_x, 10.2), (body_out_x, -10.2)])
    deck_2d = unary_union([main_plate_2d, ear_plate_2d, gusset_l, gusset_r])
    parts: list[trimesh.Trimesh] = [extrude_poly(deck_2d, 0.0, p.base_thick)]

    # 2. Central waist snap walls (Y in [-3.95, +3.95], X-Z extruded profile)
    z_b = p.base_thick                                  # 5.50
    z_clr = z_b + p.lr_height + p.fit_z                 # 16.70
    z_peak = z_clr + p.snap_overhang                    # 17.30 (45 deg underside ramp)
    z_flare_bot = z_clr + 0.50                          # 17.20
    z_flare_top = z_flare_bot + 0.80                    # 18.00 (45 deg outer flare)
    z_top = z_flare_top + 0.40                          # 18.40
    x_lip = waist_in_x - p.snap_overhang                # 9.70
    x_flare = waist_out_x + 0.80                        # 12.90

    # Extrude in XY (where Y stands for Z), then rotate +90 around X so +Y->+Z and +Z->-Y
    profile_r = Polygon([
        (waist_in_x, z_b),
        (waist_out_x, z_b),
        (waist_out_x, z_flare_bot),
        (x_flare, z_flare_top),
        (x_flare, z_top),
        (x_lip + 0.80, z_top),
        (x_lip, z_peak),
        (waist_in_x, z_clr),
    ])
    profile_l = Polygon([(-px, pz) for (px, pz) in reversed(list(profile_r.exterior.coords)[:-1])])
    waist_y_span = 7.10     # Y in [-3.55, +3.55] leaving 0.50 mm stress-relief slit to axial stop
    for prof in (profile_r, profile_l):
        snap_arm = trimesh.creation.extrude_polygon(prof, height=waist_y_span)
        R = trimesh.transformations.rotation_matrix(math.pi / 2.0, [1.0, 0.0, 0.0])
        snap_arm.apply_transform(R)
        snap_arm.apply_translation([0.0, waist_y_span / 2.0, 0.0])
        parts.append(snap_arm)

    # 3. Axial stop shoulders (|Y| in [4.05, 4.95], Z = 5.50 .. 11.50 mm)
    # Locks module bosses axially while preserving a 0.50 mm strain-relief slit for snap arms
    for sy in (-1.0, 1.0):
        y0, y1 = (4.05, 4.95) if sy > 0 else (-4.95, -4.05)
        for sx in (-1.0, 1.0):
            x0, x1 = (10.50, body_out_x) if sx > 0 else (-body_out_x, -10.50)
            parts.append(make_box(x0, x1, y0, y1, z_b, z_b + 6.00))

    # 4. Boss side pocket walls (|Y| in [4.95, 17.30], |X| in [13.25, 15.00])
    #    & rounded corner end stops (|Y| in [17.30, 19.30], |X| in [6.80, 15.00])
    port_half_x = p.port_open_w / 2.0                   # 6.80 mm
    for sy in (-1.0, 1.0):
        y_side_a, y_side_b = (4.95, end_in_y) if sy > 0 else (-end_in_y, -4.95)
        for sx in (-1.0, 1.0):
            x_s0, x_s1 = (boss_in_x, body_out_x) if sx > 0 else (-body_out_x, -boss_in_x)
            parts.append(make_box(x_s0, x_s1, y_side_a, y_side_b, z_b, z_b + p.boss_wall_h))

        # Corner L-shaped end stop wall matching outer rounded contour
        end_band = rounded_box_poly(-body_out_x, -body_out_y, body_out_x, body_out_y, r=2.5)
        y_end_a, y_end_b = (end_in_y, body_out_y + 0.5) if sy > 0 else (-body_out_y - 0.5, -end_in_y)
        end_strip = sbox(-body_out_x - 0.5, y_end_a, body_out_x + 0.5, y_end_b)
        end_walls_2d = end_band.intersection(end_strip).difference(
            sbox(-port_half_x, -body_out_y - 1.0, port_half_x, body_out_y + 1.0)
        )
        parts.append(extrude_poly(end_walls_2d, z_b, z_b + p.end_wall_h))

    solid = cs_union(parts)

    # 5. Cutouts (M3 holes, top-loading M3 hex nut pockets, cooling pockets, leg grip grooves, zip-tie tunnel)
    cutters: list[trimesh.Trimesh] = []
    for sx in (-1.0, 1.0):
        bx = sx * p.bolt_x
        cutters.append(make_cyl(bx, 0.0, -0.5, p.base_thick + 1.0, p.bolt_d / 2.0))
        cutters.append(make_hex_prism(bx, 0.0, p.base_thick - p.nut_depth, p.base_thick + 0.5, p.nut_af))

        # Zip-tie vertical drop chutes exiting into Clamp_Cap notch
        zx0, zx1 = (p.ziptie_x_in, p.ziptie_x_out) if sx > 0 else (-p.ziptie_x_out, -p.ziptie_x_in)
        cutters.append(make_box(zx0, zx1, -p.ziptie_w / 2.0, p.ziptie_w / 2.0, -0.5, 4.70))

    # Horizontal bridged zip-tie tunnel across center under module floor
    cutters.append(make_box(-p.ziptie_x_out, p.ziptie_x_out, -p.ziptie_w / 2.0, p.ziptie_w / 2.0, 2.90, 4.70))

    # Top-side thermal air pockets under LR24-F belly (do not pierce Z=0 leg jaw!)
    for sy in (-1.0, 1.0):
        vy0, vy1 = (5.50, 14.50) if sy > 0 else (-14.50, -5.50)
        vent_2d = rounded_box_poly(-6.50, vy0, 6.50, vy1, r=1.5)
        cutters.append(extrude_poly(vent_2d, 3.60, p.base_thick + 0.5))

    # Anti-slip transverse grooves on bottom leg contact face (Z=0)
    for gy in np.arange(-10.0, 10.1, 2.5):
        cutters.append(make_box(-5.80, 5.80, gy - 0.40, gy + 0.40, -0.20, 0.35))

    return cs_diff(solid, cutters)


def build_clamp_cap(p: MountParams = P) -> trimesh.Trimesh:
    """Build Part 2: Clamp_Cap (flat at Z=0 outer back, leg channel facing +Z)."""
    # 2D footprint: central 24 mm jaw + 12 mm clamp ears with smooth blend
    jaw_2d = rounded_box_poly(-8.80, -p.cap_half_y, 8.80, p.cap_half_y, r=2.0)
    ear_2d = rounded_box_poly(-p.ear_outer_x, -p.ear_half_y, p.ear_outer_x, p.ear_half_y, r=4.0)
    blend_l = Polygon([(-16.0, 0.0), (-8.5, 10.5), (-8.5, -10.5)])
    blend_r = Polygon([(16.0, 0.0), (8.5, 10.5), (8.5, -10.5)])
    body_2d = unary_union([jaw_2d, ear_2d, blend_l, blend_r])

    total_h = p.cap_floor + p.cap_wall_h                # 7.00 mm
    solid = extrude_poly(body_2d, 0.0, total_h)

    cutters: list[trimesh.Trimesh] = []
    # Main leg channel (Z = 3.50 .. 7.00 mm)
    half_chan = p.cap_chan_w / 2.0                      # 5.60 mm
    cutters.append(make_box(-half_chan, half_chan, -p.cap_half_y - 1.0, p.cap_half_y + 1.0, p.cap_floor, total_h + 0.5))

    # Anti-slip grooves on channel floor
    for gy in np.arange(-10.0, 10.1, 2.5):
        cutters.append(make_box(-half_chan, half_chan, gy - 0.40, gy + 0.40, p.cap_floor - 0.35, p.cap_floor + 0.2))

    # M3 bolt through-holes & zip-tie through-slots
    for sx in (-1.0, 1.0):
        cutters.append(make_cyl(sx * p.bolt_x, 0.0, -0.5, total_h + 0.5, p.bolt_d / 2.0))
        zx0, zx1 = (p.ziptie_x_in, p.ziptie_x_out) if sx > 0 else (-p.ziptie_x_out, -p.ziptie_x_in)
        cutters.append(make_box(zx0, zx1, -p.ziptie_w / 2.0, p.ziptie_w / 2.0, -0.5, total_h + 0.5))

    return cs_diff(solid, cutters)


def build_shim(inner_width: float, p: MountParams = P) -> trimesh.Trimesh:
    """Build U-channel clip-in reducer shim for Clamp_Cap (Z=0 flat back)."""
    outer_w = p.cap_chan_w - 0.20                       # 11.00 mm slip/friction fit
    half_out = outer_w / 2.0
    half_in = inner_width / 2.0
    shim_h = 3.30
    floor_t = 0.80
    length = p.cap_half_y * 2.0                         # 24.00 mm

    outer = make_box(-half_out, half_out, -length / 2.0, length / 2.0, 0.0, shim_h)
    inner = make_box(-half_in, half_in, -length / 2.0 - 0.5, length / 2.0 + 0.5, floor_t, shim_h + 0.5)
    # Subtle 0.25 mm retention tabs at Y = +/-12.0..12.8 on floor so shim locks longitudinally
    tabs = [
        make_box(-half_out - 0.9, half_out + 0.9, length / 2.0, length / 2.0 + 0.8, 0.0, floor_t),
        make_box(-half_out - 0.9, half_out + 0.9, -length / 2.0 - 0.8, -length / 2.0, 0.0, floor_t),
    ]
    return cs_diff(cs_union([outer] + tabs), [inner])


def build_lr24f_test_envelope(p: MountParams = P) -> trimesh.Trimesh:
    """Reference solid of the MicoAir LR24-F casing for clearance verification & preview."""
    z0 = p.base_thick
    z1 = z0 + p.lr_height
    body_2d = rounded_box_poly(-p.lr_waist_w / 2.0, -p.lr_len / 2.0, p.lr_waist_w / 2.0, p.lr_len / 2.0, r=2.8)
    parts = [extrude_poly(body_2d, z0, z1)]
    # Four side screw bosses (20.2 x 18.9 mm center-to-center, R=2.825 mm -> 25.85 mm total width)
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            parts.append(make_cyl(sx * 10.10, sy * 9.45, z0, z1, 2.825, sections=24))
    return cs_union(parts)


def write_step_ap214(named_meshes: list[tuple[str, trimesh.Trimesh]], out_path: str) -> int:
    """Export closed manifold meshes as an ISO-10303-21 AP214 STEP file with MANIFOLD_SOLID_BREP."""
    lines = [
        "ISO-10303-21;",
        "HEADER;",
        "FILE_DESCRIPTION(('MicoAir LR24-F F450 Clamp Mount'),'2;1');",
        "FILE_NAME('micoair_lr24f_f450_mount.step','2026-11-24T10:15:00',('Antigravity CAD'),(''),'Python STEP Exporter','trimesh+manifold3d','');",
        "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));",
        "ENDSEC;",
        "DATA;",
    ]
    eid = 1

    def add(stmt: str) -> int:
        nonlocal eid
        cur = eid
        lines.append(f"#{cur}={stmt};")
        eid += 1
        return cur

    # Product / context / unit boilerplate (millimeters)
    ctx_app = add("APPLICATION_CONTEXT('automotive design')")
    add(f"APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,#{ctx_app})")
    p_ctx = add(f"PRODUCT_CONTEXT('',# {ctx_app},'mechanical')".replace("# ", "#"))
    prod = add("PRODUCT('LR24F_F450_Mount','LR24F_F450_Mount','',(#" + str(p_ctx) + "))")
    pdf = add(f"PRODUCT_DEFINITION_FORMATION('','',#{prod})")
    pd_ctx = add(f"PRODUCT_DEFINITION_CONTEXT('part definition',#{ctx_app},'design')")
    pd = add(f"PRODUCT_DEFINITION('design','',#{pdf},#{pd_ctx})")
    pds = add(f"PRODUCT_DEFINITION_SHAPE('','',#{pd})")

    u_len = add("(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.))")
    u_ang = add("(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.))")
    u_sol = add("(NAMED_UNIT(*)SOLID_ANGLE_UNIT()SI_UNIT($,.STERADIAN.))")
    unc = add(f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-06),#{u_len},'distance_accuracy_value','confusion accuracy')")
    geom_ctx = add(f"(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#{unc}))GLOBAL_UNIT_ASSIGNED_CONTEXT((#{u_len},#{u_ang},#{u_sol}))REPRESENTATION_CONTEXT('Context3D','3D Context'))")

    origin = add("CARTESIAN_POINT('',(0.,0.,0.))")
    z_dir = add("DIRECTION('',(0.,0.,1.))")
    x_dir = add("DIRECTION('',(1.,0.,0.))")
    world_ax = add(f"AXIS2_PLACEMENT_3D('',#{origin},#{z_dir},#{x_dir})")

    brep_ids: list[int] = []
    face_count = 0

    for name, mesh in named_meshes:
        verts = np.asarray(mesh.vertices, dtype=float)
        faces = np.asarray(mesh.faces, dtype=int)
        normals = np.asarray(mesh.face_normals, dtype=float)

        # Shared vertex points
        vp_ids = []
        for vx, vy, vz in verts:
            cp_id = add(f"CARTESIAN_POINT('',({vx:.6f},{vy:.6f},{vz:.6f}))")
            vp_ids.append(add(f"VERTEX_POINT('',#{cp_id})"))

        # Shared undirected edge curves keyed by sorted (v_a, v_b)
        edge_map: dict[tuple[int, int], int] = {}
        for f in faces:
            for k in range(3):
                a, b = int(f[k]), int(f[(k + 1) % 3])
                key = (a, b) if a < b else (b, a)
                if key not in edge_map:
                    va, vb = key
                    p0 = verts[va]
                    dv = verts[vb] - p0
                    dlen = float(np.linalg.norm(dv))
                    if dlen < 1e-12:
                        dv = np.array([1.0, 0.0, 0.0])
                    else:
                        dv = dv / dlen
                    cp_e = add(f"CARTESIAN_POINT('',({p0[0]:.6f},{p0[1]:.6f},{p0[2]:.6f}))")
                    dir_e = add(f"DIRECTION('',({dv[0]:.8f},{dv[1]:.8f},{dv[2]:.8f}))")
                    vec_e = add(f"VECTOR('',#{dir_e},1.)")
                    line_e = add(f"LINE('',#{cp_e},#{vec_e})")
                    edge_map[key] = add(f"EDGE_CURVE('',#{vp_ids[va]},#{vp_ids[vb]},#{line_e},.T.)")

        adv_faces: list[int] = []
        for fi, f in enumerate(faces):
            n = normals[fi]
            nlen = float(np.linalg.norm(n))
            n = np.array([0.0, 0.0, 1.0]) if nlen < 1e-12 else n / nlen
            p0 = verts[int(f[0])]
            ref_v = verts[int(f[1])] - p0
            ref_len = float(np.linalg.norm(ref_v))
            ref_v = np.array([1.0, 0.0, 0.0]) if ref_len < 1e-12 else ref_v / ref_len

            cp_f = add(f"CARTESIAN_POINT('',({p0[0]:.6f},{p0[1]:.6f},{p0[2]:.6f}))")
            dir_n = add(f"DIRECTION('',({n[0]:.8f},{n[1]:.8f},{n[2]:.8f}))")
            dir_r = add(f"DIRECTION('',({ref_v[0]:.8f},{ref_v[1]:.8f},{ref_v[2]:.8f}))")
            ax_f = add(f"AXIS2_PLACEMENT_3D('',#{cp_f},#{dir_n},#{dir_r})")
            pl_f = add(f"PLANE('',#{ax_f})")

            oe_ids = []
            for k in range(3):
                a, b = int(f[k]), int(f[(k + 1) % 3])
                key = (a, b) if a < b else (b, a)
                sense = ".T." if a < b else ".F."
                oe_ids.append(f"#{add(f'ORIENTED_EDGE(\'\',*,*,#{edge_map[key]},{sense})')}")
            loop = add(f"EDGE_LOOP('',({','.join(oe_ids)}))")
            bound = add(f"FACE_OUTER_BOUND('',#{loop},.T.)")
            adv_faces.append(add(f"ADVANCED_FACE('',(#{bound}),#{pl_f},.T.)"))
            face_count += 1

        shell = add(f"CLOSED_SHELL('',({','.join(f'#{fid}' for fid in adv_faces)}))")
        brep_ids.append(add(f"MANIFOLD_SOLID_BREP('{name}',#{shell})"))

    items = ",".join([f"#{world_ax}"] + [f"#{b}" for b in brep_ids])
    shape_rep = add(f"ADVANCED_BREP_SHAPE_REPRESENTATION('',({items}),#{geom_ctx})")
    add(f"SHAPE_DEFINITION_REPRESENTATION(#{pds},#{shape_rep})")
    lines.append("ENDSEC;")
    lines.append("END-ISO-10303-21;")

    with open(out_path, "w", encoding="utf-8") as fp:
        fp.write("\n".join(lines) + "\n")
    return face_count


def plot_mesh_3d(ax, mesh: trimesh.Trimesh, color: str, alpha: float = 0.88, edge_alpha: float = 0.08) -> None:
    tris = mesh.vertices[mesh.faces]
    poly = Poly3DCollection(tris, facecolor=color, edgecolor="#1b2631", linewidths=0.15, alpha=alpha)
    poly.set_edgecolor((0.1, 0.14, 0.2, edge_alpha))
    ax.add_collection3d(poly)


def set_axes_equal(ax, xlim, ylim, zlim) -> None:
    cx, cy, cz = np.mean(xlim), np.mean(ylim), np.mean(zlim)
    r = max(xlim[1] - xlim[0], ylim[1] - ylim[0], zlim[1] - zlim[0]) * 0.55
    ax.set_xlim(cx - r, cx + r)
    ax.set_ylim(cy - r, cy + r)
    ax.set_zlim(cz - r, cz + r)
    ax.set_box_aspect([1, 1, 1])


def generate_preview(base: trimesh.Trimesh, cap: trimesh.Trimesh, shim_a: trimesh.Trimesh,
                     lr_env: trimesh.Trimesh, p: MountParams, out_png: str) -> None:
    """Create 4-panel engineering preview & installation guide."""
    fig = plt.figure(figsize=(15, 11.5), dpi=160, facecolor="#f8fafc")
    fig.suptitle(
        "MicoAir LR24-F Parallel Clamp Mount for Quadcopter F450 Tall Landing Gear",
        fontsize=15, fontweight="bold", color="#0f172a", y=0.97,
    )

    # Mock F450 leg segment (5.2 mm thick, 8.8 mm wide, gentle R=176mm curve in X along Y)
    leg_t = 5.20
    leg_w = 8.80
    ys = np.linspace(-30.0, 30.0, 25)
    x_curve = -(ys ** 2) / (2.0 * 176.0)
    poly_leg = Polygon(
        list(zip(x_curve - leg_w / 2.0, ys)) + list(reversed(list(zip(x_curve + leg_w / 2.0, ys))))
    )
    leg_mesh = extrude_poly(poly_leg, -leg_t, 0.0)
    cap_asm = cap.copy()
    cap_asm.apply_transform(trimesh.transformations.rotation_matrix(math.pi, [0.0, 1.0, 0.0]))
    cap_asm.apply_translation([0.0, 0.0, -leg_t - p.cap_floor])

    # M3x16 bolts + SMA antenna preview
    bolts = [make_cyl(sx * p.bolt_x, 0.0, -leg_t - p.cap_floor - 1.5, 7.2, 1.5, sections=16) for sx in (-1.0, 1.0)]
    sma_rot = make_cyl(0.0, 0.0, 0.0, p.lr_sma_len, 3.2, sections=18)
    sma_rot.apply_transform(trimesh.transformations.rotation_matrix(-math.pi / 2.0, [1.0, 0.0, 0.0]))
    sma_rot.apply_translation([0.0, p.lr_len / 2.0, p.base_thick + p.lr_height - 4.2])

    # Panel 1: Assembled 3D Isometric
    ax1 = fig.add_subplot(2, 2, 1, projection="3d", facecolor="#ffffff")
    plot_mesh_3d(ax1, base, "#0284c7", alpha=0.92)
    plot_mesh_3d(ax1, cap_asm, "#0369a1", alpha=0.88)
    plot_mesh_3d(ax1, leg_mesh, "#1e293b", alpha=0.65)
    plot_mesh_3d(ax1, lr_env, "#94a3b8", alpha=0.45)
    plot_mesh_3d(ax1, sma_rot, "#d97706", alpha=0.95)
    for b in bolts:
        plot_mesh_3d(ax1, b, "#475569", alpha=0.95)
    set_axes_equal(ax1, (-22, 22), (-30, 30), (-14, 22))
    ax1.view_init(elev=24, azim=-48)
    ax1.set_title("1. Assembled View (Parallel Along F450 Leg)", fontsize=11, fontweight="bold", color="#1e293b", pad=8)
    ax1.set_xlabel("X (mm)"); ax1.set_ylabel("Y (mm)"); ax1.set_zlabel("Z (mm)")

    # Panel 2: Exploded 3D View
    ax2 = fig.add_subplot(2, 2, 2, projection="3d", facecolor="#ffffff")
    lr_exp = lr_env.copy(); lr_exp.apply_translation([0.0, 0.0, 16.0])
    sma_exp = sma_rot.copy(); sma_exp.apply_translation([0.0, 0.0, 16.0])
    leg_exp = leg_mesh.copy(); leg_exp.apply_translation([0.0, 0.0, -10.0])
    shim_exp = shim_a.copy()
    shim_exp.apply_transform(trimesh.transformations.rotation_matrix(math.pi, [0.0, 1.0, 0.0]))
    shim_exp.apply_translation([0.0, 0.0, -21.0])
    cap_exp = cap_asm.copy(); cap_exp.apply_translation([0.0, 0.0, -24.0])
    plot_mesh_3d(ax2, lr_exp, "#94a3b8", alpha=0.55)
    plot_mesh_3d(ax2, sma_exp, "#d97706", alpha=0.95)
    plot_mesh_3d(ax2, base, "#0284c7", alpha=0.92)
    plot_mesh_3d(ax2, leg_exp, "#1e293b", alpha=0.72)
    plot_mesh_3d(ax2, shim_exp, "#10b981", alpha=0.92)
    plot_mesh_3d(ax2, cap_exp, "#0369a1", alpha=0.92)
    set_axes_equal(ax2, (-22, 22), (-30, 30), (-36, 36))
    ax2.view_init(elev=20, azim=-45)
    ax2.set_title("2. Exploded Assembly (Base + Leg + 9.4mm Shim + Cap)", fontsize=11, fontweight="bold", color="#1e293b", pad=8)
    ax2.set_xlabel("X (mm)"); ax2.set_ylabel("Y (mm)"); ax2.set_zlabel("Z (mm)")

    # Panel 3: Cross-Section X-Z at Y = 0 mm (Exact Dimensions)
    ax3 = fig.add_subplot(2, 2, 3, facecolor="#ffffff")
    ax3.set_aspect("equal")
    # Base cross section at Y=0
    base_xz = [
        (-19.2, 0.0), (19.2, 0.0), (19.2, 5.5), (12.1, 5.5),
        (12.1, 17.2), (12.9, 18.0), (12.9, 18.4), (10.5, 18.4),
        (9.7, 17.3), (10.3, 16.7), (10.3, 5.5), (-10.3, 5.5),
        (-9.7, 17.3), (-10.5, 18.4), (-12.9, 18.4), (-12.9, 18.0),
        (-12.1, 17.2), (-12.1, 5.5), (-19.2, 5.5),
    ]
    # Better crisp polygon splitting left/right walls cleanly
    ax3.add_patch(mpatches.Rectangle((-19.2, 0.0), 38.4, 5.5, fc="#bae6fd", ec="#0369a1", lw=1.4, label="Base_Mount"))
    for sgn in (-1, 1):
        pts_arm = np.array([
            (10.3, 5.5), (11.9, 5.5), (11.9, 17.2), (12.7, 18.0),
            (12.7, 18.4), (10.6, 18.4), (9.8, 17.3), (10.3, 16.7)
        ])
        pts_arm[:, 0] *= sgn
        ax3.add_patch(mpatches.Polygon(pts_arm, fc="#7dd3fc", ec="#0369a1", lw=1.4))
        # Bolt + Hex nut
        ax3.add_patch(mpatches.Rectangle((sgn * 15.0 - 1.7, -9.5), 3.4, 15.0, fc="#cbd5e1", ec="#475569", lw=1.0, hatch="///"))
        ax3.add_patch(mpatches.Rectangle((sgn * 15.0 - 2.825, 2.7), 5.65, 2.8, fc="#64748b", ec="#1e293b", lw=1.0))

    # LR24-F Waist
    ax3.add_patch(mpatches.Rectangle((-10.075, 5.5), 20.15, 11.0, fc="#e2e8f0", ec="#334155", lw=1.3, alpha=0.85, label="LR24-F (20.15 x 11.0 mm)"))
    # F450 Leg (example 5.2 x 8.8 mm)
    ax3.add_patch(mpatches.Rectangle((-4.4, -5.2), 8.8, 5.2, fc="#334155", ec="#0f172a", lw=1.3, label="F450 Leg (7-10.6 x 4-6.5 mm)"))
    # Clamp Cap (inverted under leg)
    cap_pts = np.array([
        (-19.2, -8.7), (19.2, -8.7), (19.2, -1.7), (5.6, -1.7),
        (5.6, -5.2), (-5.6, -5.2), (-5.6, -1.7), (-19.2, -1.7)
    ])
    ax3.add_patch(mpatches.Polygon(cap_pts, fc="#38bdf8", ec="#0369a1", lw=1.4, alpha=0.75, label="Clamp_Cap (11.2 mm channel)"))

    # Dimension annotations
    ax3.annotate("", xy=(-15.0, -10.8), xytext=(15.0, -10.8), arrowprops=dict(arrowstyle="<->", color="#dc2626", lw=1.3))
    ax3.text(0, -12.6, "2 x M3 Bolts: 30.0 mm C-C (Safe outside LR24-F!)", ha="center", va="center", fontsize=8.5, color="#dc2626", fontweight="bold")
    ax3.annotate("", xy=(-10.3, 19.6), xytext=(10.3, 19.6), arrowprops=dict(arrowstyle="<->", color="#0369a1", lw=1.2))
    ax3.text(0, 20.8, "Waist Snap Cavity: 20.6 mm (0.5 mm catch)", ha="center", va="center", fontsize=8.5, color="#0369a1", fontweight="bold")
    ax3.text(0, 11.0, "LR24-F\n20.15 x 11.0", ha="center", va="center", fontsize=8, color="#0f172a", fontweight="bold")
    ax3.text(0, -2.6, "F450 Leg", ha="center", va="center", fontsize=7.5, color="#ffffff", fontweight="bold")
    ax3.set_xlim(-22.5, 22.5); ax3.set_ylim(-14.5, 23.0)
    ax3.grid(True, linestyle=":", alpha=0.5)
    ax3.set_title("3. Cross-Section X-Z at Y = 0 mm (M3 Screw + Waist Lock)", fontsize=11, fontweight="bold", color="#1e293b", pad=8)
    ax3.set_xlabel("X (mm)"); ax3.set_ylabel("Z (mm)")

    # Panel 4: Photo Overlay on User Image 2
    ax4 = fig.add_subplot(2, 2, 4, facecolor="#ffffff")
    img2_path = r"C:/Users/huy83/.gemini/antigravity/brain/7958e2b8-dace-4645-bcba-5cb9b3c4696b/.user_uploaded/media_1795488476595_20a5b79e.jpg"
    if os.path.exists(img2_path):
        im2 = Image.open(img2_path)
        ax4.imshow(im2)
        # Zoom cleanly around the orange circled mounting zone
        # Center in im2 is ~ (139, 100), leg angle ~ 38 deg up-right
        cx, cy = 138, 102
        ang = math.radians(-38)
        # Draw schematic rectangle representing 38.6 x 25.8 mm LR24-F + mount parallel along strut
        w_px, h_px = 58, 34
        rect = mpatches.Rectangle((cx - w_px / 2, cy - h_px / 2), w_px, h_px,
                                  angle=-38, rotation_point="center",
                                  fc="#0284c7", ec="#facc15", lw=2.0, alpha=0.55)
        ax4.add_patch(rect)
        # SMA antenna stub pointing upward-right along leg
        dx_ant = math.cos(ang) * (w_px / 2 + 12)
        dy_ant = math.sin(ang) * (w_px / 2 + 12)
        ax4.annotate("", xy=(cx + dx_ant, cy + dy_ant), xytext=(cx + math.cos(ang) * w_px / 2, cy + math.sin(ang) * w_px / 2),
                     arrowprops=dict(arrowstyle="-", color="#f59e0b", lw=4.0))
        ax4.annotate("SMA Antenna\n(Upward or Downward)", xy=(cx + dx_ant, cy + dy_ant), xytext=(cx + 68, cy - 48),
                     fontsize=8, fontweight="bold", color="#b45309",
                     bbox=dict(boxstyle="round,pad=0.25", fc="#fef3c7", ec="#f59e0b"),
                     arrowprops=dict(arrowstyle="->", color="#d97706", lw=1.2))
        ax4.annotate("Parallel Clamp Mount\n(38.6 mm along leg)", xy=(cx - 10, cy + 12), xytext=(18, 210),
                     fontsize=8, fontweight="bold", color="#0369a1",
                     bbox=dict(boxstyle="round,pad=0.25", fc="#e0f2fe", ec="#0284c7"),
                     arrowprops=dict(arrowstyle="->", color="#0284c7", lw=1.2))
        ax4.set_xlim(10, 310); ax4.set_ylim(240, 10)
    ax4.axis("off")
    ax4.set_title("4. Target Position & Parallel Orientation (Image 2)", fontsize=11, fontweight="bold", color="#1e293b", pad=8)

    plt.tight_layout(rect=[0, 0.01, 1, 0.94])
    plt.savefig(out_png, dpi=160)
    plt.close(fig)


def main() -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    base = build_base_mount()
    cap = build_clamp_cap()
    shim_a = build_shim(9.40)
    shim_b = build_shim(8.00)
    lr_env = build_lr24f_test_envelope()

    # Arrange both shims side-by-side in shims STL
    shim_a_pos = shim_a.copy(); shim_a_pos.apply_translation([-8.0, 0.0, 0.0])
    shim_b_pos = shim_b.copy(); shim_b_pos.apply_translation([8.0, 0.0, 0.0])
    shims_pair = cs_union([shim_a_pos, shim_b_pos])

    # Combined single print plate (fits inside ~90 x 50 mm bed area, all flat on Z=0)
    p_base = base.copy(); p_base.apply_translation([-22.0, 0.0, 0.0])
    p_cap = cap.copy(); p_cap.apply_translation([22.0, 0.0, 0.0])
    p_sa = shim_a.copy(); p_sa.apply_translation([51.0, 0.0, 0.0])
    p_sb = shim_b.copy(); p_sb.apply_translation([67.0, 0.0, 0.0])
    print_plate = cs_union([p_base, p_cap, p_sa, p_sb])

    # Mandatory verification checks
    parts = {
        "micoair_lr24f_f450_base.stl": base,
        "micoair_lr24f_f450_clamp_cap.stl": cap,
        "micoair_lr24f_f450_shims.stl": shims_pair,
        "micoair_lr24f_f450_print_plate.stl": print_plate,
    }
    print("=== MESH VERIFICATION ===")
    for fname, m in parts.items():
        fpath = os.path.join(OUT_DIR, fname)
        m.export(fpath)
        min_z = float(m.bounds[0][2])
        dims = np.round(m.extents, 2)
        print(f"  {fname}: watertight={m.is_watertight}, winding={m.is_winding_consistent}, "
              f"min_z={min_z:.4f}, size={dims.tolist()} mm, vol={m.volume:.1f} mm^3, faces={len(m.faces)}")
        assert m.is_watertight, f"{fname} is NOT watertight!"
        assert m.is_winding_consistent, f"{fname} winding inconsistent!"
        assert abs(min_z) < 1e-4, f"{fname} min_z={min_z} != 0!"

    # Interference check 1: LR24-F envelope (Z=5.50..16.50, excluding snap overhang >=16.70) vs Base_Mount
    inter_lr = trimesh.boolean.intersection([base, lr_env], engine="manifold")
    vol_lr = float(inter_lr.volume) if len(inter_lr.faces) else 0.0
    print(f"=== INTERFERENCE CHECK ===")
    print(f"  LR24-F vs Base_Mount overlap volume: {vol_lr:.4f} mm^3 (must be 0.0000)")
    assert vol_lr < 1e-3, f"LR24-F interference detected: {vol_lr} mm^3!"

    # Interference check 2: M3x18 bolts at X=+/-15.0, Y=0 vs LR24-F envelope
    bolts = cs_union([make_cyl(sx * P.bolt_x, 0.0, -10.0, 12.0, 1.5) for sx in (-1.0, 1.0)])
    inter_bolts = trimesh.boolean.intersection([bolts, lr_env], engine="manifold")
    vol_bolts = float(inter_bolts.volume) if len(inter_bolts.faces) else 0.0
    print(f"  M3 Bolts vs LR24-F overlap volume:   {vol_bolts:.4f} mm^3 (must be 0.0000)")
    assert vol_bolts < 1e-3, f"Bolt interference detected: {vol_bolts} mm^3!"

    # Export STEP AP214
    step_path = os.path.join(OUT_DIR, "micoair_lr24f_f450_mount.step")
    step_base = base.copy()
    step_cap = cap.copy(); step_cap.apply_translation([45.0, 0.0, 0.0])
    step_sa = shim_a.copy(); step_sa.apply_translation([72.0, 0.0, 0.0])
    step_sb = shim_b.copy(); step_sb.apply_translation([86.0, 0.0, 0.0])
    n_step_faces = write_step_ap214(
        [("Base_Mount", step_base), ("Clamp_Cap", step_cap), ("Shim_9_4mm", step_sa), ("Shim_8_0mm", step_sb)],
        step_path,
    )
    print(f"  micoair_lr24f_f450_mount.step: exported {n_step_faces} ADVANCED_FACE entities")
    assert n_step_faces > 100

    # Export preview PNG
    png_path = os.path.join(OUT_DIR, "preview_technical_drawing.png")
    generate_preview(base, cap, shim_a, lr_env, P, png_path)
    print(f"  preview_technical_drawing.png: saved ({os.path.getsize(png_path)} bytes)")


if __name__ == "__main__":
    main()
