"""
Parametric B-Rep redesign of the TD-8120MG book diverter arm using OpenCASCADE (OCP).
Drop-in compatible with the original Shapr3D STEP file while optimizing:
1. Flat horizontal bottom at Z = Z_BOTTOM (2.0 mm) + R1.5 mm ski edge to eliminate belt gap.
2. Rounded bullet tip (R2.75 mm) to protect book spines/pages.
3. Support-free 45-degree diamond truss pockets on the back (+X) face with 3.5 mm solid contact wall.
4. Solid root (Y = -15 to -31.5) + R2.0 mm stress-relief fillet + chamfered 4x M2.15 servo horn holes.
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
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCP.BRepGProp import BRepGProp
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism
from OCP.GC import GC_MakeArcOfCircle
from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCP.GProp import GProp_GProps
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
OUT_DIR = Path(
    r"C:/Users/huy83\.gemini/antigravity/scratch/book_diverter_td8120".replace("\\", "/")
)
OUT_STEP = OUT_DIR / "book_diverter_td8120_v2.step"
OUT_STL = OUT_DIR / "book_diverter_td8120_v2_print_ready.stl"
OUT_IMG = OUT_DIR / "comparison_views.png"

X_CONTACT = -73.021854173       # Smooth book-contact plane (-X side)
X_BACK_ROOT = -58.021854173     # Thick root back plane (+X side)
Y_TIP = -250.0                  # Farthest tip Y
Y_BLADE_END = -15.0             # Blade front-wall end before servo clearance
Y_ROOT_TAPER_START = -30.0      # Start of taper toward tip
Y_HEAD_MAX = 20.0               # Mounting head front edge

Z_TOP = 40.0                    # Flat top face (print bed face when flipped)
Z_MOUNT_UNDER = 27.5            # Servo horn mating plane
Z_BOTTOM = 2.0                  # Flat horizontal bottom (eliminates belt gap)

TIP_RADIUS = 2.75               # R2.75 mm rounded bullet tip (5.5 mm tip thickness)
SKI_FILLET_R = 1.5              # R1.5 mm bottom perimeter ski/sled fillet
HEAD_CORNER_FILLET_R = 3.0      # R3.0 mm vertical corner fillet on mounting head
ROOT_FILLET_R = 2.0             # R2.0 mm concave fillet at (Y=-15, Z=27.5)

# 4x Servo horn mounting holes (exact original coordinates)
HOLE_X = -71.80
HOLE_YS = [2.50, 7.50, 12.50, 17.50]
HOLE_RADIUS = 1.075             # D = 2.15 mm
HOLE_Z_TOP = 38.0               # Blind depth = 10.5 mm from Z=27.5 (2.0 mm top cap)
HOLE_CHAMFER = 0.5              # 0.5 mm x 45 deg lead-in chamfer at Z=27.5

# 45-degree Diamond Truss Pockets (cut from +X side, leaving 3.5 mm solid contact wall)
FRONT_WALL_THICKNESS = 3.5
POCKET_X_MIN = X_CONTACT + FRONT_WALL_THICKNESS  # -69.522 mm
POCKET_Z_LOW = 6.5              # 4.5 mm solid bottom rail
POCKET_Z_HIGH = 35.5            # 4.5 mm solid top flange
POCKET_Z_MID = 0.5 * (POCKET_Z_LOW + POCKET_Z_HIGH)  # 21.0 mm
POCKET_HALF_SIZE = 0.5 * (POCKET_Z_HIGH - POCKET_Z_LOW)  # 14.5 mm (exact 45 deg)
POCKET_Y_CENTERS = [-46.0, -80.0, -114.0, -148.0, -182.0]


def make_polygon_face(pts_3d):
    """Create a planar TopoDS_Face from an ordered list of (x, y, z) tuples."""
    wire_builder = BRepBuilderAPI_MakeWire()
    n = len(pts_3d)
    for i in range(n):
        p1 = gp_Pnt(*pts_3d[i])
        p2 = gp_Pnt(*pts_3d[(i + 1) % n])
        edge = BRepBuilderAPI_MakeEdge(p1, p2).Edge()
        wire_builder.Add(edge)
    return BRepBuilderAPI_MakeFace(wire_builder.Wire()).Face()


def build_blade_solid():
    """Build the main blade with rounded bullet tip, tapered back, and flat bottom."""
    y_arc_center = Y_TIP + TIP_RADIUS  # -247.25
    x_arc_center = X_CONTACT + TIP_RADIUS  # -70.272
    x_back_tip = x_arc_center + TIP_RADIUS  # -67.522

    p_contact_end = gp_Pnt(X_CONTACT, Y_BLADE_END, Z_BOTTOM)
    p_contact_tan = gp_Pnt(X_CONTACT, y_arc_center, Z_BOTTOM)
    p_tip_apex = gp_Pnt(X_CONTACT + TIP_RADIUS, Y_TIP, Z_BOTTOM)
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

    # Fillet bottom perimeter of blade (ski edge R = 1.5 mm)
    fillet = BRepFilletAPI_MakeFillet(blade)
    exp = TopExp_Explorer(blade, TopAbs_EDGE)
    while exp.More():
        edge = TopoDS.Edge(exp.Current())
        b = Bnd_Box()
        BRepBndLib.AddOptimal_s(edge, b)
        c0, c1 = b.CornerMin(), b.CornerMax()
        if abs(c0.Z() - Z_BOTTOM) < 1e-3 and abs(c1.Z() - Z_BOTTOM) < 1e-3:
            fillet.Add(SKI_FILLET_R, edge)
        exp.Next()
    fillet.Build()
    if not fillet.IsDone():
        raise RuntimeError("Bottom ski fillet failed")
    return fillet.Shape()


def build_mounting_head():
    """Build the servo mounting head (Z = 27.5 to 40.0) with R3.0 outer corner fillets."""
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

    # Fillet vertical outer corners on the head (Y > -20)
    fillet = BRepFilletAPI_MakeFillet(head)
    exp = TopExp_Explorer(head, TopAbs_EDGE)
    while exp.More():
        edge = TopoDS.Edge(exp.Current())
        b = Bnd_Box()
        BRepBndLib.AddOptimal_s(edge, b)
        c0, c1 = b.CornerMin(), b.CornerMax()
        dx = c1.X() - c0.X()
        dy = c1.Y() - c0.Y()
        dz = c1.Z() - c0.Z()
        # Vertical edge on the mounting head outer contour (exclude Y=-28 junction corners)
        if dx < 1e-3 and dy < 1e-3 and dz > 5.0 and c0.Y() > -20.0:
            fillet.Add(HEAD_CORNER_FILLET_R, edge)
        exp.Next()
    fillet.Build()
    if not fillet.IsDone():
        raise RuntimeError("Mounting head corner fillet failed")
    return fillet.Shape()


def build_root_transition_fillet_block():
    """
    Create the R=2.0 mm concave fillet transition between Y=-15 (blade) and Y=-13 (head)
    at Z = 25.5..27.5, matching the original STEP file's servo clearance transition.
    """
    p0 = gp_Pnt(X_CONTACT, Y_BLADE_END, Z_MOUNT_UNDER - ROOT_FILLET_R)
    p1 = gp_Pnt(X_CONTACT, -13.0, Z_MOUNT_UNDER)
    p2 = gp_Pnt(X_CONTACT, Y_BLADE_END, Z_MOUNT_UNDER)
    # Arc center at (Y=-13.0, Z=25.5) -> midpoint on arc at 45 deg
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


def build_diamond_cutters():
    """Build 5x 45-degree diamond pocket cutters from the +X side to X = POCKET_X_MIN."""
    cutters = []
    x_cutter_start = X_BACK_ROOT + 5.0  # Clear of tapered back face
    extrude_vec = gp_Vec(POCKET_X_MIN - x_cutter_start, 0.0, 0.0)

    for yc in POCKET_Y_CENTERS:
        pts = [
            (x_cutter_start, yc, POCKET_Z_LOW),
            (x_cutter_start, yc + POCKET_HALF_SIZE, POCKET_Z_MID),
            (x_cutter_start, yc, POCKET_Z_HIGH),
            (x_cutter_start, yc - POCKET_HALF_SIZE, POCKET_Z_MID),
        ]
        face = make_polygon_face(pts)
        cutter = BRepPrimAPI_MakePrism(face, extrude_vec).Shape()
        cutters.append(cutter)
    return cutters


def build_hole_cutters():
    """Build 4x blind mounting holes (D=2.15 mm) with 0.5 mm x 45 deg entry chamfer."""
    cutters = []
    for hy in HOLE_YS:
        ax_cyl = gp_Ax2(gp_Pnt(HOLE_X, hy, Z_MOUNT_UNDER - 0.5), gp_Dir(0, 0, 1))
        cyl = BRepPrimAPI_MakeCylinder(ax_cyl, HOLE_RADIUS, HOLE_Z_TOP - Z_MOUNT_UNDER + 0.5).Shape()

        # Lead-in chamfer cone at Z = 27.5
        ax_cone = gp_Ax2(gp_Pnt(HOLE_X, hy, Z_MOUNT_UNDER), gp_Dir(0, 0, 1))
        cone = BRepPrimAPI_MakeCone(
            ax_cone, HOLE_RADIUS + HOLE_CHAMFER, HOLE_RADIUS, HOLE_CHAMFER
        ).Shape()

        fused = BRepAlgoAPI_Fuse(cyl, cone)
        fused.Build()
        cutters.append(fused.Shape())
    return cutters


def build_redesigned_diverter():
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

    for cutter in build_diamond_cutters():
        cut = BRepAlgoAPI_Cut(part, cutter)
        cut.Build()
        if not cut.IsDone():
            raise RuntimeError("Diamond pocket cut failed")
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

    # Rotational inertia around servo axis (X = -71.8, Y = 0.0, Z-axis)
    # Using parallel axis theorem: I_z(servo) = I_z(COM) + M * d^2
    mat = vprops.MatrixOfInertia()
    iz_com = mat.Value(3, 3)  # mm^5 (density=1)
    dx = com.X() - HOLE_X
    dy = com.Y() - 0.0
    iz_servo = iz_com + vol * (dx * dx + dy * dy)

    # Extract cylinder faces
    holes = []
    fexp = TopExp_Explorer(shape, TopAbs_FACE)
    while fexp.More():
        face = TopoDS.Face(fexp.Current())
        surf = BRepAdaptor_Surface(face)
        if surf.GetType() == GeomAbs_Cylinder:
            cyl = surf.Cylinder()
            r = cyl.Radius()
            loc = cyl.Location()
            if r < 1.5:
                holes.append((round(loc.X(), 3), round(loc.Y(), 3), round(2 * r, 3)))
        fexp.Next()

    print(f"\n=== {label} ===")
    print(f"Valid B-Rep: {analyzer.IsValid()} | Solids: {solids}")
    print(f"BBox X: [{xmin:.3f}, {xmax:.3f}] (dx={xmax-xmin:.3f})")
    print(f"BBox Y: [{ymin:.3f}, {ymax:.3f}] (dy={ymax-ymin:.3f})")
    print(f"BBox Z: [{zmin:.3f}, {zmax:.3f}] (dz={zmax-zmin:.3f})")
    print(f"Volume: {vol:.2f} mm^3 ({vol/1000:.2f} cm^3)")
    print(f"Mass (PLA ~1.24 g/cm3 @ 100%): {vol/1000 * 1.24:.2f} g")
    print(f"COM: ({com.X():.2f}, {com.Y():.2f}, {com.Z():.2f})")
    print(f"I_z around servo axis (X={HOLE_X}, Y=0): {iz_servo/1e6:.2f} x 10^6 mm^5 (density=1)")
    print(f"Mounting holes ({len(holes)}): {sorted(holes)}")
    return {"vol": vol, "iz": iz_servo, "bbox": (xmin, ymin, zmin, xmax, ymax, zmax)}


def export_print_ready_stl(shape, stl_path):
    """Flip upside down (Z=40 -> Z=0) and center in XY for support-free 3D printing."""
    xmin, ymin, zmin, xmax, ymax, zmax = get_bbox(shape)
    cx = 0.5 * (xmin + xmax)
    cy = 0.5 * (ymin + ymax)

    # Rotate 180 deg around X-axis so Z=40 becomes Z=-40, then translate Z by +Z_TOP
    t_rot = gp_Trsf()
    t_rot.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)), math.pi)
    t_trans = gp_Trsf()
    t_trans.SetTranslation(gp_Vec(-cx, cy, Z_TOP))
    t_total = t_trans.Multiplied(t_rot)

    flipped = BRepBuilderAPI_Transform(shape, t_total, True).Shape()

    BRepMesh_IncrementalMesh(flipped, 0.03, False, 0.1, True)
    writer = StlAPI_Writer()
    writer.ASCIIMode = False
    ok = writer.Write(flipped, str(stl_path))
    if not ok:
        raise RuntimeError("STL write failed")

    mesh = trimesh.load(str(stl_path))
    print(f"\n=== Print-Ready STL Check ({stl_path.name}) ===")
    print(f"Watertight: {mesh.is_watertight} | Volume: {mesh.volume:.2f} mm^3")
    print(f"Bounds min: {mesh.bounds[0].round(3)} | max: {mesh.bounds[1].round(3)}")
    return mesh


def shape_to_trimesh(shape):
    BRepMesh_IncrementalMesh(shape, 0.15, False, 0.3, True)
    tmp = OUT_DIR / "_tmp_vis.stl"
    writer = StlAPI_Writer()
    writer.ASCIIMode = False
    writer.Write(shape, str(tmp))
    mesh = trimesh.load(str(tmp))
    tmp.unlink(missing_ok=True)
    return mesh


def plot_mesh_panel(ax, mesh, elev, azim, title, color="#2b7bba"):
    verts = mesh.vertices[mesh.faces]
    # Subsample faces only if huge (ours is small ~5-15k faces)
    poly = Poly3DCollection(verts, facecolor=color, edgecolor="none", alpha=0.95)
    # Simple directional shading
    normals = mesh.face_normals
    light = np.array([0.4, 0.5, 0.75])
    light = light / np.linalg.norm(light)
    shade = np.clip(0.35 + 0.65 * np.dot(normals, light), 0.2, 1.0)
    base_rgb = np.array(matplotlib.colors.to_rgb(color))
    face_colors = np.outer(shade, base_rgb)
    face_colors = np.column_stack([face_colors, np.ones(len(shade))])
    poly.set_facecolor(face_colors)

    ax.add_collection3d(poly)
    b = mesh.bounds
    ax.set_xlim(b[0][0] - 5, b[1][0] + 5)
    ax.set_ylim(b[0][1] - 5, b[1][1] + 5)
    ax.set_zlim(b[0][2] - 5, b[1][2] + 5)
    ax.set_box_aspect(np.ptp(b, axis=0) + 1e-3)
    ax.view_init(elev=elev, azim=azim)
    ax.set_title(title, fontsize=10, fontweight="bold", pad=6)
    ax.set_xlabel("X", fontsize=7)
    ax.set_ylabel("Y", fontsize=7)
    ax.set_zlabel("Z", fontsize=7)
    ax.tick_params(labelsize=6)


def render_comparison(orig_shape, new_shape, out_img):
    m_orig = shape_to_trimesh(orig_shape)
    m_new = shape_to_trimesh(new_shape)

    fig = plt.figure(figsize=(16, 10), dpi=150)
    fig.suptitle(
        "Book Diverter Arm: Original (MG996R) vs. Redesigned v2 (TD-8120MG)",
        fontsize=14,
        fontweight="bold",
        y=0.98,
    )

    views = [
        ("Side View (+X Back / Truss & Bottom Gap)", 0, 0),
        ("Isometric 3D View", 25, -45),
        ("Top View (Z=40 Print Bed Face)", 90, -90),
        ("Bottom View (Belt Side & Servo Mount)", -90, -90),
    ]

    for row, (mesh, label, col) in enumerate(
        [(m_orig, "ORIGINAL", "#d95f02"), (m_new, "REDESIGNED v2", "#1b9e77")]
    ):
        for c_idx, (vtitle, elev, azim) in enumerate(views):
            ax = fig.add_subplot(2, 4, row * 4 + c_idx + 1, projection="3d")
            plot_mesh_panel(ax, mesh, elev, azim, f"{label}: {vtitle}", color=col)

    plt.tight_layout(rect=[0, 0, 1, 0.95])
    fig.savefig(out_img, dpi=150)
    plt.close(fig)
    print(f"\nSaved comparison image: {out_img}")


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # Load original
    reader = STEPControl_Reader()
    reader.ReadFile(str(ORIG_STEP))
    reader.TransferRoots()
    orig_shape = reader.OneShape()
    orig_stats = analyze_shape(orig_shape, "ORIGINAL (Shapr3D STEP)")

    # Build redesigned
    new_shape = build_redesigned_diverter()

    # Export STEP & re-import to verify round-trip
    writer = STEPControl_Writer()
    writer.Transfer(new_shape, STEPControl_AsIs)
    writer.Write(str(OUT_STEP))

    re_reader = STEPControl_Reader()
    re_reader.ReadFile(str(OUT_STEP))
    re_reader.TransferRoots()
    re_shape = re_reader.OneShape()
    new_stats = analyze_shape(re_shape, "REDESIGNED v2 (Re-imported STEP)")

    # Print comparison
    vol_pct = (new_stats["vol"] - orig_stats["vol"]) / orig_stats["vol"] * 100.0
    iz_pct = (new_stats["iz"] - orig_stats["iz"]) / orig_stats["iz"] * 100.0
    print(f"\n=== COMPARISON ===")
    print(f"Volume change: {vol_pct:+.1f}% | Rotational inertia I_z change: {iz_pct:+.1f}%")

    # Export print-ready STL
    export_print_ready_stl(re_shape, OUT_STL)

    # Render comparison views
    render_comparison(orig_shape, re_shape, OUT_IMG)


if __name__ == "__main__":
    main()
