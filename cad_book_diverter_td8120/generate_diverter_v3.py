"""
Parametric B-Rep redesign v3 of the TD-8120MG book diverter arm — 3D-PRINTING OPTIMIZED.

Key FDM 3D-Printing Optimizations over v2:
1. Nozzle-tuned wall & rib thicknesses (multiples of 0.40 mm / 0.45 mm extrusion width):
   - Front book-contact wall: 3.60 mm (8x 0.45 mm or 9x 0.40 mm solid perimeters, zero gap-fill).
   - Tip thickness: 5.60 mm (R2.80 mm bullet tip).
   - Top/Bottom truss rails: 4.40 mm solid.
   - Diagonal 45-deg truss ribs: ~3.40 mm perpendicular thickness.
2. 45-degree Chamfered Ski Edge (1.5 mm x 45 deg) at Z = 2.0 mm instead of a curved fillet:
   - Eliminates top-layer stair-stepping and thin feather edges when printed upside-down.
3. Anti-Elephant's-Foot Chamfer (0.4 mm x 45 deg) on the Z = 40.0 mm bed-contacting perimeter:
   - Prevents first-layer squish from bulging into the smooth book-contact face.
4. Truncated-Diamond (Hex-Truss) 45-degree Pockets with 4.0 mm flat bridges:
   - Eliminates sharp V-tips where molten plastic overheats/curls, prints 100% support-free.
5. Exact Drop-In Compatibility:
   - Same mounting head, Z=27.50 servo plane, 4x D=2.15 mm holes with 0.6 mm x 45 deg lead-in chamfers.
"""

import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
import numpy as np
import trimesh

from OCP.Bnd import Bnd_Box
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeEdge,
    BRepBuilderAPI_MakeFace,
    BRepBuilderAPI_MakeWire,
    BRepBuilderAPI_Transform,
)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer, BRepFilletAPI_MakeFillet
from OCP.BRepGProp import BRepGProp
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism
from OCP.GC import GC_MakeArcOfCircle
from OCP.GeomAbs import GeomAbs_Cylinder
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCP.GProp import GProp_GProps
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.StlAPI import StlAPI_Writer
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS

# ==============================================================================
# TOP-LEVEL PARAMETERS (mm) — Original Shapr3D Coordinate Frame
# ==============================================================================
ORIG_STEP = Path(
    r"C:/Users/huy83/.gemini/antigravity/brain/39038302-8e52-4e68-b7af-9ae9f7fb2cdf/.user_uploaded/media_1796831570537_13045a07.step"
)
OUT_DIR = Path(r"C:/Users/huy83/.gemini/antigravity/scratch/book_diverter_td8120")
OUT_STEP = OUT_DIR / "book_diverter_td8120_v3.step"
OUT_STL = OUT_DIR / "book_diverter_td8120_v3_print_ready.stl"
OUT_IMG = OUT_DIR / "comparison_v3.png"

X_CONTACT = -73.021854173       # Smooth book-contact plane (-X side)
X_BACK_ROOT = -58.021854173     # Thick root back plane (+X side)
Y_TIP = -250.0                  # Farthest tip Y
Y_BLADE_END = -15.0             # Blade front-wall end before servo clearance
Y_ROOT_TAPER_START = -30.0      # Start of taper toward tip

Z_TOP = 40.0                    # Flat top face (print bed face when flipped)
Z_MOUNT_UNDER = 27.5            # Servo horn mating plane
Z_BOTTOM = 2.0                  # Flat horizontal bottom (eliminates belt gap)

TIP_RADIUS = 2.80               # R2.80 mm bullet tip (5.60 mm = 14x 0.40 mm nozzle)
SKI_CHAMFER = 1.5               # 1.5 mm x 45 deg bottom ski chamfer (zero stair-stepping)
BED_CHAMFER = 0.4               # 0.4 mm x 45 deg anti-elephant's-foot chamfer at Z=40
HEAD_CORNER_FILLET_R = 3.0      # R3.0 mm vertical corner fillet on mounting head
ROOT_FILLET_R = 2.0             # R2.0 mm concave fillet at (Y=-15, Z=27.5)

# 4x Servo horn mounting holes (exact original coordinates)
HOLE_X = -71.80
HOLE_YS = [2.50, 7.50, 12.50, 17.50]
HOLE_RADIUS = 1.075             # D = 2.15 mm
HOLE_Z_TOP = 38.0               # Blind depth = 10.5 mm (2.0 mm top cap)
HOLE_CHAMFER = 0.6              # 0.6 mm x 45 deg lead-in chamfer at Z=27.5

# 45-degree Truncated-Diamond (Hex-Truss) Pockets — tuned for 0.4/0.45 mm nozzle
FRONT_WALL_THICKNESS = 3.60     # Exact 8x 0.45 mm or 9x 0.40 mm perimeters
POCKET_X_MIN = X_CONTACT + FRONT_WALL_THICKNESS  # -69.422 mm
POCKET_Z_LOW = 6.4              # 4.4 mm solid bottom rail
POCKET_Z_HIGH = 35.6            # 4.4 mm solid top flange
POCKET_Z_MID = 0.5 * (POCKET_Z_LOW + POCKET_Z_HIGH)  # 21.0 mm
POCKET_HALF_Z = 0.5 * (POCKET_Z_HIGH - POCKET_Z_LOW)  # 14.6 mm
POCKET_BRIDGE_HALF = 2.0        # 4.0 mm flat horizontal bridge (no sharp V-tips)
POCKET_Y_CENTERS = [-50.0, -88.0, -126.0, -164.0, -202.0]  # 38 mm pitch (~3.4 mm rib)


def make_polygon_face(pts_3d):
    wire_builder = BRepBuilderAPI_MakeWire()
    n = len(pts_3d)
    for i in range(n):
        p1 = gp_Pnt(*pts_3d[i])
        p2 = gp_Pnt(*pts_3d[(i + 1) % n])
        edge = BRepBuilderAPI_MakeEdge(p1, p2).Edge()
        wire_builder.Add(edge)
    return BRepBuilderAPI_MakeFace(wire_builder.Wire()).Face()


def apply_chamfer_on_z_plane(shape, z_target, chamfer_size):
    """Apply a symmetric 45-deg chamfer on all edges of the horizontal face at z = z_target."""
    chamfer = BRepFilletAPI_MakeChamfer(shape)
    count = 0
    fexp = TopExp_Explorer(shape, TopAbs_FACE)
    while fexp.More():
        face = TopoDS.Face(fexp.Current())
        fb = Bnd_Box()
        BRepBndLib.AddOptimal_s(face, fb)
        fc0, fc1 = fb.CornerMin(), fb.CornerMax()
        if abs(fc0.Z() - z_target) < 1e-3 and abs(fc1.Z() - z_target) < 1e-3:
            eexp = TopExp_Explorer(face, TopAbs_EDGE)
            while eexp.More():
                edge = TopoDS.Edge(eexp.Current())
                chamfer.Add(chamfer_size, chamfer_size, edge, face)
                count += 1
                eexp.Next()
        fexp.Next()
    if count == 0:
        return shape
    chamfer.Build()
    if not chamfer.IsDone():
        raise RuntimeError(f"Chamfer at Z={z_target} failed")
    return chamfer.Shape()


def build_blade_solid():
    y_arc_center = Y_TIP + TIP_RADIUS
    x_arc_center = X_CONTACT + TIP_RADIUS
    x_back_tip = x_arc_center + TIP_RADIUS

    p_contact_end = gp_Pnt(X_CONTACT, Y_BLADE_END, Z_BOTTOM)
    p_contact_tan = gp_Pnt(X_CONTACT, y_arc_center, Z_BOTTOM)
    p_tip_apex = gp_Pnt(x_arc_center, Y_TIP, Z_BOTTOM)
    p_back_tan = gp_Pnt(x_back_tip, y_arc_center, Z_BOTTOM)
    p_taper_end = gp_Pnt(X_BACK_ROOT, Y_ROOT_TAPER_START, Z_BOTTOM)
    p_back_end = gp_Pnt(X_BACK_ROOT, Y_BLADE_END, Z_BOTTOM)

    e1 = BRepBuilderAPI_MakeEdge(p_contact_end, p_contact_tan).Edge()
    e2 = BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(p_contact_tan, p_tip_apex, p_back_tan).Value()).Edge()
    e3 = BRepBuilderAPI_MakeEdge(p_back_tan, p_taper_end).Edge()
    e4 = BRepBuilderAPI_MakeEdge(p_taper_end, p_back_end).Edge()
    e5 = BRepBuilderAPI_MakeEdge(p_back_end, p_contact_end).Edge()

    wb = BRepBuilderAPI_MakeWire()
    for e in (e1, e2, e3, e4, e5):
        wb.Add(e)

    face = BRepBuilderAPI_MakeFace(wb.Wire()).Face()
    blade = BRepPrimAPI_MakePrism(face, gp_Vec(0.0, 0.0, Z_TOP - Z_BOTTOM)).Shape()

    # 45-degree ski chamfer on bottom perimeter (Z = 2.0) — crisp FDM top layers
    return apply_chamfer_on_z_plane(blade, Z_BOTTOM, SKI_CHAMFER)


def build_mounting_head():
    pts = [
        (X_CONTACT, -28.0, Z_MOUNT_UNDER),
        (-83.021854173, 11.809, Z_MOUNT_UNDER),
        (-75.6, 20.0, Z_MOUNT_UNDER),
        (-70.6, 20.0, Z_MOUNT_UNDER),
        (-60.6, 15.0, Z_MOUNT_UNDER),
        (X_BACK_ROOT, -9.424, Z_MOUNT_UNDER),
        (X_BACK_ROOT, -28.0, Z_MOUNT_UNDER),
    ]
    face = make_polygon_face(pts)
    head = BRepPrimAPI_MakePrism(face, gp_Vec(0.0, 0.0, Z_TOP - Z_MOUNT_UNDER)).Shape()

    fillet = BRepFilletAPI_MakeFillet(head)
    exp = TopExp_Explorer(head, TopAbs_EDGE)
    while exp.More():
        edge = TopoDS.Edge(exp.Current())
        b = Bnd_Box()
        BRepBndLib.AddOptimal_s(edge, b)
        c0, c1 = b.CornerMin(), b.CornerMax()
        if (c1.X() - c0.X()) < 1e-3 and (c1.Y() - c0.Y()) < 1e-3 and (c1.Z() - c0.Z()) > 5.0 and c0.Y() > -20.0:
            fillet.Add(HEAD_CORNER_FILLET_R, edge)
        exp.Next()
    fillet.Build()
    if not fillet.IsDone():
        raise RuntimeError("Mounting head corner fillet failed")
    return fillet.Shape()


def build_root_transition_fillet_block():
    p0 = gp_Pnt(X_CONTACT, Y_BLADE_END, Z_MOUNT_UNDER - ROOT_FILLET_R)
    p1 = gp_Pnt(X_CONTACT, -13.0, Z_MOUNT_UNDER)
    p2 = gp_Pnt(X_CONTACT, Y_BLADE_END, Z_MOUNT_UNDER)
    mid_y = -13.0 - ROOT_FILLET_R * math.cos(math.pi / 4.0)
    mid_z = (Z_MOUNT_UNDER - ROOT_FILLET_R) + ROOT_FILLET_R * math.sin(math.pi / 4.0)
    p_mid = gp_Pnt(X_CONTACT, mid_y, mid_z)

    e_arc = BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(p0, p_mid, p1).Value()).Edge()
    e_top = BRepBuilderAPI_MakeEdge(p1, p2).Edge()
    e_vert = BRepBuilderAPI_MakeEdge(p2, p0).Edge()

    wb = BRepBuilderAPI_MakeWire()
    for e in (e_arc, e_top, e_vert):
        wb.Add(e)
    face = BRepBuilderAPI_MakeFace(wb.Wire()).Face()
    return BRepPrimAPI_MakePrism(face, gp_Vec(X_BACK_ROOT - X_CONTACT, 0.0, 0.0)).Shape()


def build_hex_truss_cutters():
    """5x 45-degree truncated-diamond (hex-truss) cutters with 4.0 mm flat bridges."""
    cutters = []
    x_cutter_start = X_BACK_ROOT + 5.0
    extrude_vec = gp_Vec(POCKET_X_MIN - x_cutter_start, 0.0, 0.0)
    y_ext = POCKET_BRIDGE_HALF + POCKET_HALF_Z  # 16.6 mm

    for yc in POCKET_Y_CENTERS:
        pts = [
            (x_cutter_start, yc - POCKET_BRIDGE_HALF, POCKET_Z_LOW),
            (x_cutter_start, yc + POCKET_BRIDGE_HALF, POCKET_Z_LOW),
            (x_cutter_start, yc + y_ext, POCKET_Z_MID),
            (x_cutter_start, yc + POCKET_BRIDGE_HALF, POCKET_Z_HIGH),
            (x_cutter_start, yc - POCKET_BRIDGE_HALF, POCKET_Z_HIGH),
            (x_cutter_start, yc - y_ext, POCKET_Z_MID),
        ]
        face = make_polygon_face(pts)
        cutters.append(BRepPrimAPI_MakePrism(face, extrude_vec).Shape())
    return cutters


def build_hole_cutters():
    cutters = []
    for hy in HOLE_YS:
        ax_cyl = gp_Ax2(gp_Pnt(HOLE_X, hy, Z_MOUNT_UNDER - 0.5), gp_Dir(0, 0, 1))
        cyl = BRepPrimAPI_MakeCylinder(ax_cyl, HOLE_RADIUS, HOLE_Z_TOP - Z_MOUNT_UNDER + 0.5).Shape()

        ax_cone = gp_Ax2(gp_Pnt(HOLE_X, hy, Z_MOUNT_UNDER), gp_Dir(0, 0, 1))
        cone = BRepPrimAPI_MakeCone(
            ax_cone, HOLE_RADIUS + HOLE_CHAMFER, HOLE_RADIUS, HOLE_CHAMFER
        ).Shape()

        fused = BRepAlgoAPI_Fuse(cyl, cone)
        fused.Build()
        cutters.append(fused.Shape())
    return cutters


def build_v3_diverter():
    blade = build_blade_solid()
    head = build_mounting_head()
    trans = build_root_transition_fillet_block()

    fuse1 = BRepAlgoAPI_Fuse(blade, head)
    fuse1.Build()
    if not fuse1.IsDone():
        raise RuntimeError("Fuse blade + head failed")

    fuse2 = BRepAlgoAPI_Fuse(fuse1.Shape(), trans)
    fuse2.Build()
    if not fuse2.IsDone():
        raise RuntimeError("Fuse transition failed")

    part = fuse2.Shape()
    unify = ShapeUpgrade_UnifySameDomain(part, True, True, True)
    unify.Build()
    part = unify.Shape()

    # Anti-elephant's-foot chamfer on the Z = 40.0 bed-contacting perimeter
    part = apply_chamfer_on_z_plane(part, Z_TOP, BED_CHAMFER)

    for cutter in build_hex_truss_cutters():
        cut = BRepAlgoAPI_Cut(part, cutter)
        cut.Build()
        if not cut.IsDone():
            raise RuntimeError("Hex-truss pocket cut failed")
        part = cut.Shape()

    for hcut in build_hole_cutters():
        cut = BRepAlgoAPI_Cut(part, hcut)
        cut.Build()
        if not cut.IsDone():
            raise RuntimeError("Hole cut failed")
        part = cut.Shape()

    return part


def get_bbox(shape):
    b = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, b)
    c0, c1 = b.CornerMin(), b.CornerMax()
    return c0.X(), c0.Y(), c0.Z(), c1.X(), c1.Y(), c1.Z()


def analyze_shape(shape, label):
    analyzer = BRepCheck_Analyzer(shape)
    solids = 0
    exp = TopExp_Explorer(shape, TopAbs_SOLID)
    while exp.More():
        solids += 1
        exp.Next()

    xmin, ymin, zmin, xmax, ymax, zmax = get_bbox(shape)
    vprops = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, vprops)
    vol = vprops.Mass()
    com = vprops.CentreOfMass()

    holes = []
    fexp = TopExp_Explorer(shape, TopAbs_FACE)
    while fexp.More():
        face = TopoDS.Face(fexp.Current())
        surf = BRepAdaptor_Surface(face)
        if surf.GetType() == GeomAbs_Cylinder:
            cyl = surf.Cylinder()
            if cyl.Radius() < 1.5:
                loc = cyl.Location()
                holes.append((round(loc.X(), 3), round(loc.Y(), 3), round(2 * cyl.Radius(), 3)))
        fexp.Next()

    print(f"\n=== {label} ===")
    print(f"Valid B-Rep: {analyzer.IsValid()} | Solids: {solids}")
    print(f"BBox X: [{xmin:.3f}, {xmax:.3f}] (dx={xmax-xmin:.3f})")
    print(f"BBox Y: [{ymin:.3f}, {ymax:.3f}] (dy={ymax-ymin:.3f})")
    print(f"BBox Z: [{zmin:.3f}, {zmax:.3f}] (dz={zmax-zmin:.3f})")
    print(f"Volume: {vol:.2f} mm^3 ({vol/1000:.2f} cm^3) | Mass (PLA 100%): {vol/1000*1.24:.2f} g")
    print(f"COM: ({com.X():.2f}, {com.Y():.2f}, {com.Z():.2f})")
    print(f"Mounting holes ({len(holes)}): {sorted(holes)}")
    return vol


def export_print_ready_stl(shape, stl_path):
    xmin, ymin, zmin, xmax, ymax, zmax = get_bbox(shape)
    cx = 0.5 * (xmin + xmax)
    cy = 0.5 * (ymin + ymax)

    t_rot = gp_Trsf()
    t_rot.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)), math.pi)
    t_trans = gp_Trsf()
    t_trans.SetTranslation(gp_Vec(-cx, cy, Z_TOP))
    flipped = BRepBuilderAPI_Transform(shape, t_trans.Multiplied(t_rot), True).Shape()

    BRepMesh_IncrementalMesh(flipped, 0.03, False, 0.1, True)
    writer = StlAPI_Writer()
    writer.ASCIIMode = False
    writer.Write(flipped, str(stl_path))

    mesh = trimesh.load(str(stl_path))
    print(f"\n=== Print-Ready STL ({stl_path.name}) ===")
    print(f"Watertight: {mesh.is_watertight} | Volume: {mesh.volume:.2f} mm^3")
    print(f"Bounds min: {mesh.bounds[0].round(3)} | max: {mesh.bounds[1].round(3)}")
    return mesh


def shape_to_trimesh(shape):
    BRepMesh_IncrementalMesh(shape, 0.15, False, 0.3, True)
    tmp = OUT_DIR / "_tmp_vis3.stl"
    writer = StlAPI_Writer()
    writer.ASCIIMode = False
    writer.Write(shape, str(tmp))
    mesh = trimesh.load(str(tmp))
    tmp.unlink(missing_ok=True)
    return mesh


def plot_mesh_panel(ax, mesh, elev, azim, title, color):
    verts = mesh.vertices[mesh.faces]
    poly = Poly3DCollection(verts, edgecolor="none", alpha=0.95)
    normals = mesh.face_normals
    light = np.array([0.4, 0.5, 0.75])
    light = light / np.linalg.norm(light)
    shade = np.clip(0.35 + 0.65 * np.dot(normals, light), 0.2, 1.0)
    base_rgb = np.array(matplotlib.colors.to_rgb(color))
    face_colors = np.column_stack([np.outer(shade, base_rgb), np.ones(len(shade))])
    poly.set_facecolor(face_colors)

    ax.add_collection3d(poly)
    b = mesh.bounds
    ax.set_xlim(b[0][0] - 5, b[1][0] + 5)
    ax.set_ylim(b[0][1] - 5, b[1][1] + 5)
    ax.set_zlim(b[0][2] - 5, b[1][2] + 5)
    ax.set_box_aspect(np.ptp(b, axis=0) + 1e-3)
    ax.view_init(elev=elev, azim=azim)
    ax.set_title(title, fontsize=10, fontweight="bold", pad=6)
    ax.tick_params(labelsize=6)


def render_comparison(orig_shape, new_shape, out_img):
    m_orig = shape_to_trimesh(orig_shape)
    m_new = shape_to_trimesh(new_shape)

    fig = plt.figure(figsize=(16, 10), dpi=150)
    fig.suptitle(
        "Book Diverter Arm: Original vs. v3 (3D-Printing Optimized)",
        fontsize=14,
        fontweight="bold",
        y=0.98,
    )

    views = [
        ("Side View (+X Hex-Truss & Flat Bottom)", 0, 0),
        ("Isometric 3D View", 25, -45),
        ("Bed-Side View (Z=40 + 0.4mm Chamfer)", 90, -90),
        ("Bottom View (Belt Side & Servo Mount)", -90, -90),
    ]

    for row, (mesh, label, col) in enumerate(
        [(m_orig, "ORIGINAL", "#d95f02"), (m_new, "v3 (3D-PRINT OPTIMIZED)", "#0072b2")]
    ):
        for c_idx, (vtitle, elev, azim) in enumerate(views):
            ax = fig.add_subplot(2, 4, row * 4 + c_idx + 1, projection="3d")
            plot_mesh_panel(ax, mesh, elev, azim, f"{label}: {vtitle}", color=col)

    plt.tight_layout(rect=[0, 0, 1, 0.95])
    fig.savefig(out_img, dpi=150)
    plt.close(fig)


def main():
    reader = STEPControl_Reader()
    reader.ReadFile(str(ORIG_STEP))
    reader.TransferRoots()
    orig_shape = reader.OneShape()
    orig_vol = analyze_shape(orig_shape, "ORIGINAL")

    v3_shape = build_v3_diverter()
    writer = STEPControl_Writer()
    writer.Transfer(v3_shape, STEPControl_AsIs)
    writer.Write(str(OUT_STEP))

    re_reader = STEPControl_Reader()
    re_reader.ReadFile(str(OUT_STEP))
    re_reader.TransferRoots()
    re_shape = re_reader.OneShape()
    new_vol = analyze_shape(re_shape, "v3 (3D-PRINT OPTIMIZED)")

    print(f"\nVolume change vs Original: {(new_vol - orig_vol) / orig_vol * 100.0:+.1f}%")
    export_print_ready_stl(re_shape, OUT_STL)
    render_comparison(orig_shape, re_shape, OUT_IMG)


if __name__ == "__main__":
    main()
