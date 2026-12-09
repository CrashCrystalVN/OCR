"""Parametric Fusion 360 API V2 Lite (Ultra-Light Semi-Open Skeleton) enclosure generator for:
  - 70x90 mm ESP32-S3 + XL4015 + DC 5.5mm Jack + 4P Domino + Pin Headers Perfboard
  - BTS7960 (IBT-2) 43A Motor Driver compartment with open heatsink airflow frame
  - Dual 2020 Aluminum Extrusion mounting (21 mm solid bottom tape spine + compact M4/M5 T-nut tabs)

V2 Lite Design Goals:
  - Minimum filament (~55-65% less plastic than V1) and fast perimeter-friendly 3D printing
  - Zero support structures required (all wall openings bridge cleanly or use open-top U-slots)
  - 100% flat 1.8 mm lids (Control lid tongue-locks into partition + 2 M3 screws; BTS lid uses 4 M3 screws)
"""

import math
import os
import adsk.core
import adsk.fusion

OUT_DIR = r"c:\Users\huy83\Downloads\OCR\cad_enclosure_7x9_bts7960"


def cm(mm_val: float) -> float:
    return mm_val * 0.1


# ==============================================================================
# 1. V2 LITE DIMENSIONS (mm) — ORIGIN (0,0) = BOTTOM-LEFT OF 90x70mm PERFBOARD
# ==============================================================================
PCB_W = 90.0
PCB_D = 70.0
PCB_T = 1.6
FLOOR_T = 2.0                    # Rigid 2.0 mm truss floor / 2020 tape spine
STANDOFF_H = 5.2                 # PCB_Z0 = 7.2 mm (clears bottom wires over open floor windows)
PCB_Z0 = FLOOR_T + STANDOFF_H    # 7.2 mm
PCB_Z1 = PCB_Z0 + PCB_T          # 8.8 mm

WALL_T = 1.8                     # 4 x 0.45 mm perimeters -> solid walls with zero infill zig-zag
PART_T = 3.0                     # Partition X = 90.6 .. 93.6 mm (hosts Control lid keeper slots)
TOL_XY = 0.6

CTRL_X0 = -TOL_XY                # -0.6 mm
CTRL_X1 = PCB_W + TOL_XY         # 90.6 mm
CTRL_Y0 = -TOL_XY                # -0.6 mm
CTRL_Y1 = PCB_D + TOL_XY         # 70.6 mm

PART_X0 = CTRL_X1                # 90.6 mm
PART_X1 = PART_X0 + PART_T       # 93.6 mm

BTS_BAY_W = 52.4
BTS_X0 = PART_X1                 # 93.6 mm
BTS_X1 = BTS_X0 + BTS_BAY_W      # 146.0 mm

OUT_X0 = CTRL_X0 - WALL_T        # -2.4 mm
OUT_X1 = BTS_X1 + WALL_T         # 147.8 mm (main frame width = 150.2 mm)
OUT_Y0 = CTRL_Y0 - WALL_T        # -2.4 mm
OUT_Y1 = CTRL_Y1 + WALL_T        # 72.4 mm (main frame depth = 74.8 mm)

# Lowered vertical stackup
CTRL_WALL_TOP = 26.0             # Clears XL4015 (24.4), ESP32 (24.0) & internal Dupont (25.3)
LID_T = 1.8
CTRL_LID_TOP = CTRL_WALL_TOP + LID_T  # 27.8 mm (100% flat lid!)

BTS_PLENUM_H = 16.0              # Z = 2.0..18.0 over spine; Z = 0..18.0 over open floor heatsink window
BTS_PCB_Z0 = FLOOR_T + BTS_PLENUM_H   # 18.0 mm
BTS_WALL_TOP = 35.2              # Clears BTS domino (32.0 mm) + 3.2 mm headroom
BTS_LID_TOP = BTS_WALL_TOP + LID_T    # 37.0 mm (100% flat lid!)

# Thin RF-friendly Antenna Guard Frame (-Y wall)
ANT_IN_X0, ANT_IN_X1 = 32.0, 57.6
ANT_IN_Y0 = -5.4
ANT_WALL = 1.6
ANT_OUT_X0, ANT_OUT_X1 = ANT_IN_X0 - ANT_WALL, ANT_IN_X1 + ANT_WALL
ANT_OUT_Y0 = ANT_IN_Y0 - ANT_WALL     # -7.0 mm

# 2020 Aluminum Extrusion Spine & Compact End Tabs (centered at Y = 35.0 mm)
RAIL_Y_CEN = 35.0
SPINE_Y0, SPINE_Y1 = 24.5, 45.5  # 21.0 mm continuous flat tape track
EAR_LEN = 11.2
EAR_THICK = 3.2

# M3 Lid Fastening Bosses (only 2 left screws for Control lid + 4 screws for BTS lid)
CTRL_LEFT_BOSSES = [
    (-2.2, -2.2),
    (-2.2, 72.2),
]
BTS_RIGHT_BOSSES = [
    (147.6, -2.2),
    (147.6, 72.2),
]
BTS_LEFT_BOSSES = [
    (92.1, -0.8),
    (92.1, 70.8),
]

BTS_MOD_CX = (BTS_X0 + BTS_X1) * 0.5  # 119.8 mm
BTS_MOD_CY = 24.8


# ==============================================================================
# 2. TEMPORARY BREP PRIMITIVES & BOOLEAN HELPERS
# ==============================================================================
class BrepKit:
    def __init__(self):
        self.mgr = adsk.fusion.TemporaryBRepManager.get()

    def box(self, x0: float, x1: float, y0: float, y1: float, z0: float, z1: float) -> adsk.fusion.BRepBody:
        cx = cm((x0 + x1) * 0.5)
        cy = cm((y0 + y1) * 0.5)
        cz = cm((z0 + z1) * 0.5)
        obb = adsk.core.OrientedBoundingBox3D.create(
            adsk.core.Point3D.create(cx, cy, cz),
            adsk.core.Vector3D.create(1.0, 0.0, 0.0),
            adsk.core.Vector3D.create(0.0, 1.0, 0.0),
            cm(abs(x1 - x0)),
            cm(abs(y1 - y0)),
            cm(abs(z1 - z0)),
        )
        return self.mgr.createBox(obb)

    def cyl_z(self, x: float, y: float, z0: float, z1: float, diameter: float) -> adsk.fusion.BRepBody:
        r = cm(diameter * 0.5)
        p1 = adsk.core.Point3D.create(cm(x), cm(y), cm(z0))
        p2 = adsk.core.Point3D.create(cm(x), cm(y), cm(z1))
        return self.mgr.createCylinderOrCone(p1, r, p2, r)

    def cone_z(self, x: float, y: float, z0: float, z1: float, d0: float, d1: float) -> adsk.fusion.BRepBody:
        p1 = adsk.core.Point3D.create(cm(x), cm(y), cm(z0))
        p2 = adsk.core.Point3D.create(cm(x), cm(y), cm(z1))
        return self.mgr.createCylinderOrCone(p1, cm(d0 * 0.5), p2, cm(d1 * 0.5))

    def stadium_z(self, x0: float, x1: float, y: float, width: float, z0: float, z1: float) -> adsk.fusion.BRepBody:
        r = width * 0.5
        b = self.box(x0, x1, y - r, y + r, z0, z1)
        c0 = self.cyl_z(x0, y, z0, z1, width)
        c1 = self.cyl_z(x1, y, z0, z1, width)
        self.union(b, c0)
        self.union(b, c1)
        return b

    def stadium_diag_z(self, cx: float, cy: float, dx: float, dy: float, half_len: float, width: float, z0: float, z1: float) -> adsk.fusion.BRepBody:
        L = math.hypot(dx, dy)
        ux, uy = dx / L, dy / L
        nx, ny = -uy, ux
        obb = adsk.core.OrientedBoundingBox3D.create(
            adsk.core.Point3D.create(cm(cx), cm(cy), cm((z0 + z1) * 0.5)),
            adsk.core.Vector3D.create(ux, uy, 0.0),
            adsk.core.Vector3D.create(nx, ny, 0.0),
            cm(half_len * 2.0),
            cm(width),
            cm(z1 - z0),
        )
        b = self.mgr.createBox(obb)
        c0 = self.cyl_z(cx - ux * half_len, cy - uy * half_len, z0, z1, width)
        c1 = self.cyl_z(cx + ux * half_len, cy + uy * half_len, z0, z1, width)
        self.union(b, c0)
        self.union(b, c1)
        return b

    def union(self, target: adsk.fusion.BRepBody, tool: adsk.fusion.BRepBody) -> adsk.fusion.BRepBody:
        self.mgr.booleanOperation(target, tool, adsk.fusion.BooleanTypes.UnionBooleanType)
        return target

    def diff(self, target: adsk.fusion.BRepBody, tool: adsk.fusion.BRepBody) -> adsk.fusion.BRepBody:
        self.mgr.booleanOperation(target, tool, adsk.fusion.BooleanTypes.DifferenceBooleanType)
        return target

    def intersect_copy(self, body_a: adsk.fusion.BRepBody, body_b: adsk.fusion.BRepBody) -> adsk.fusion.BRepBody:
        ca = self.mgr.copy(body_a)
        cb = self.mgr.copy(body_b)
        self.mgr.booleanOperation(ca, cb, adsk.fusion.BooleanTypes.IntersectionBooleanType)
        return ca

    def add_body_to_comp(self, design: adsk.fusion.Design, comp: adsk.fusion.Component, temp_body: adsk.fusion.BRepBody, name: str) -> adsk.fusion.BRepBody:
        if design.designType == adsk.fusion.DesignTypes.ParametricDesignType:
            bf = comp.features.baseFeatures.add()
            bf.startEdit()
            comp.bRepBodies.add(temp_body, bf)
            bf.finishEdit()
            res = comp.bRepBodies.item(comp.bRepBodies.count - 1)
        else:
            res = comp.bRepBodies.add(temp_body)
        res.name = name
        return res


# ==============================================================================
# 3. APPEARANCE HELPER
# ==============================================================================
def get_or_make_appearance(design: adsk.fusion.Design, name: str, r: int, g: int, b: int, opacity: float = 1.0):
    existing = design.appearances.itemByName(name)
    if existing:
        return existing
    app = adsk.core.Application.get()
    mat_libs = app.materialLibraries
    base_app = None
    for lib_i in range(mat_libs.count):
        lib = mat_libs.item(lib_i)
        if "Appearance" in lib.name:
            for cand in ["Plastic - Matte (Gray)", "Paint - Enamel Glossy (Black)", "Aluminum - Anodized Rough (Grey)"]:
                a = lib.appearances.itemByName(cand)
                if a:
                    base_app = a
                    break
        if base_app:
            break
    if not base_app and design.appearances.count > 0:
        base_app = design.appearances.item(0)
    if not base_app:
        return None
    new_app = design.appearances.addByCopy(base_app, name)
    for prop_name in ["opaque_albedo", "surface_albedo", "generic_diffuse", "Color"]:
        prop = new_app.appearanceProperties.itemByName(prop_name)
        if prop and hasattr(prop, "value"):
            try:
                prop.value = adsk.core.Color.create(r, g, b, int(round(opacity * 255)))
            except Exception:
                pass
    if opacity < 0.99:
        for prop_name in ["opaque_opacity", "generic_transparency"]:
            prop = new_app.appearanceProperties.itemByName(prop_name)
            if prop and hasattr(prop, "value"):
                try:
                    prop.value = (1.0 - opacity) if "transparency" in prop_name else opacity
                except Exception:
                    pass
    return new_app


# ==============================================================================
# 4. V2 LITE SKELETON COMPONENT BUILDERS
# ==============================================================================
def build_enclosure_base(k: BrepKit) -> adsk.fusion.BRepBody:
    # A. Thin Outer Frame Shell + Antenna Guard Nose
    base = k.box(OUT_X0, PART_X0 + 0.5, OUT_Y0, OUT_Y1, 0.0, CTRL_WALL_TOP)
    k.union(base, k.box(PART_X0, OUT_X1, OUT_Y0, OUT_Y1, 0.0, BTS_WALL_TOP))
    k.union(base, k.box(ANT_OUT_X0, ANT_OUT_X1, ANT_OUT_Y0, CTRL_Y0, 0.0, CTRL_WALL_TOP))

    # B. Compact 2020 Extrusion End Tabs (21 mm wide, M4/M5 slot)
    k.union(base, k.box(OUT_X0 - EAR_LEN, OUT_X0 + 0.4, SPINE_Y0, SPINE_Y1, 0.0, EAR_THICK))
    k.union(base, k.box(OUT_X1 - 0.4, OUT_X1 + EAR_LEN, SPINE_Y0, SPINE_Y1, 0.0, EAR_THICK))
    k.diff(base, k.stadium_z(OUT_X0 - 8.0, OUT_X0 - 4.4, RAIL_Y_CEN, 5.4, -0.5, EAR_THICK + 1.0))
    k.diff(base, k.stadium_z(OUT_X1 + 4.4, OUT_X1 + 8.0, RAIL_Y_CEN, 5.4, -0.5, EAR_THICK + 1.0))

    # C. Hollow Interior Pockets
    k.diff(base, k.box(CTRL_X0, CTRL_X1, CTRL_Y0, CTRL_Y1, FLOOR_T, CTRL_WALL_TOP + 1.0))
    k.diff(base, k.box(ANT_IN_X0, ANT_IN_X1, ANT_IN_Y0, CTRL_Y0 + 0.5, PCB_Z0 - 0.5, CTRL_WALL_TOP + 1.0))
    k.diff(base, k.box(BTS_X0, BTS_X1, CTRL_Y0, CTRL_Y1, FLOOR_T, BTS_WALL_TOP + 1.0))

    # D. Skeletonized Open Truss Floor (preserves 21mm 2020 VHB tape spine Y=24.5..45.5 + 3.2mm perimeter rim!)
    for wx0, wx1, wy0, wy1 in [
        (8.0, 43.0, 3.0, 24.0),      # Control front-left (clears bottom wire & BL corner pad)
        (47.0, 82.0, 3.0, 24.0),     # Control front-right (clears bottom wire & BR corner pad)
        (8.0, 43.0, 46.0, 67.0),     # Control back-left
        (47.0, 82.0, 46.0, 67.0),    # Control back-right
        (104.0, 135.0, 3.0, 24.0),   # BTS front heatsink vent floor window
        (104.0, 135.0, 46.0, 67.0),  # BTS back floor window
    ]:
        k.diff(base, k.box(wx0, wx1, wy0, wy1, -0.5, FLOOR_T + 0.5))

    # Subtle 0.3 mm 2020 tape alignment grooves on outer bottom face
    k.diff(base, k.box(OUT_X0 - EAR_LEN, OUT_X1 + EAR_LEN, 24.65, 25.05, -0.1, 0.30))
    k.diff(base, k.box(OUT_X0 - EAR_LEN, OUT_X1 + EAR_LEN, 44.95, 45.35, -0.1, 0.30))

    # E. Control Bay Perfboard Standoffs (PCB_Z0 = 7.2 mm) + Corner Connecting Pads
    # TR & BR: M3 blind screw bosses (Ø5.4 mm, Ø2.85 mm pilot)
    for bx, by in [(86.5, 67.0), (86.4, 3.0)]:
        k.union(base, k.cyl_z(bx, by, 0.0, PCB_Z0, 5.4))
        k.diff(base, k.cyl_z(bx, by, 2.2, PCB_Z0 + 0.5, 2.85))
    # Tie TR & BR solidly to perimeter frame (within X=83..90.6)
    k.union(base, k.box(83.5, CTRL_X1 + 0.2, -0.6, 5.5, 0.0, FLOOR_T))
    k.union(base, k.box(83.5, CTRL_X1 + 0.2, 64.5, CTRL_Y1 + 0.2, 0.0, FLOOR_T))

    # TL & BL: Ø4.8 mm pad + Ø2.4 mm locating pin
    for bx, by in [(3.5, 66.9), (3.1, 3.1)]:
        k.union(base, k.cyl_z(bx, by, 0.0, PCB_Z0, 4.8))
        k.union(base, k.cyl_z(bx, by, PCB_Z0 - 0.1, PCB_Z0 + 1.3, 2.4))
    k.union(base, k.box(CTRL_X0 - 0.2, 6.2, -0.6, 5.8, 0.0, FLOOR_T))
    k.union(base, k.box(CTRL_X0 - 0.2, 6.2, 64.2, CTRL_Y1 + 0.2, 0.0, FLOOR_T))

    # Short side PCB support tabs along spine (Z=2.0..7.2 mm)
    k.union(base, k.box(CTRL_X0 - 0.2, 1.5, 27.0, 43.0, FLOOR_T - 0.2, PCB_Z0))
    k.union(base, k.box(88.5, CTRL_X1 + 0.2, 27.0, 43.0, FLOOR_T - 0.2, PCB_Z0))

    # F. Functional Port Cutouts (Open-top U-slots -> ZERO overhangs)
    # 1. DC 5.5x2.1mm Barrel Jack (-Y front-left)
    k.diff(base, k.box(3.5, 16.5, OUT_Y0 - 1.0, CTRL_Y0 + 0.5, PCB_Z0 + 0.8, CTRL_WALL_TOP + 1.0))
    # 2. Perfboard 4-Pin Domino (-Y front-right)
    k.diff(base, k.box(61.8, 86.2, OUT_Y0 - 1.0, CTRL_Y0 + 0.5, PCB_Z0 + 1.2, CTRL_WALL_TOP + 1.0))
    # 3. Dual USB Type-C (+Y rear-center)
    k.diff(base, k.box(31.5, 58.0, CTRL_Y1 - 0.5, OUT_Y1 + 1.0, 16.5, CTRL_WALL_TOP + 1.0))
    # 4. Antenna nose lower relief window (-Y, keeps Z=17.5..26.0 protective bar around antenna)
    k.diff(base, k.box(34.5, 55.1, ANT_OUT_Y0 - 0.5, ANT_IN_Y0 + 0.5, 4.0, 17.5))

    # G. Wide Open Weight-Relief Wall Windows (fast perimeter printing, zero tiny louvers!)
    # 1. Left wall (-X) split into 2 clean bridged openings
    k.diff(base, k.box(OUT_X0 - 0.5, CTRL_X0 + 0.5, 7.0, 33.5, 4.5, 22.8))
    k.diff(base, k.box(OUT_X0 - 0.5, CTRL_X0 + 0.5, 36.5, 63.0, 4.5, 22.8))
    # 2. Rear wall (+Y) flanking Dual USB-C (keeps 3.0mm bottom & top frame rails for flat 2020 side touch)
    k.diff(base, k.box(4.0, 28.0, CTRL_Y1 - 0.5, OUT_Y1 + 0.5, 4.0, 22.5))
    k.diff(base, k.box(61.5, 86.5, CTRL_Y1 - 0.5, OUT_Y1 + 0.5, 4.0, 22.5))
    # 3. Rear wall (+Y) BTS bay wide opening
    k.diff(base, k.box(98.0, 118.0, CTRL_Y1 - 0.5, OUT_Y1 + 0.5, 4.0, 31.5))
    k.diff(base, k.box(121.5, 141.5, CTRL_Y1 - 0.5, OUT_Y1 + 0.5, 4.0, 31.5))
    # 4. Right wall (+X) BTS bay wide heatsink airflow openings (clears right 2020 tab Z<=3.2)
    k.diff(base, k.box(BTS_X1 - 0.5, OUT_X1 + 0.5, 5.0, 24.5, 4.5, 31.5))
    k.diff(base, k.box(BTS_X1 - 0.5, OUT_X1 + 0.5, 27.5, 46.5, 4.5, 31.5))
    k.diff(base, k.box(BTS_X1 - 0.5, OUT_X1 + 0.5, 50.0, 66.5, 4.5, 31.5))
    # 5. Front lower BTS heatsink openings (-Y below BTS Domino)
    k.diff(base, k.box(98.0, 118.0, OUT_Y0 - 0.5, CTRL_Y0 + 0.5, 3.8, 16.0))
    k.diff(base, k.box(121.5, 141.5, OUT_Y0 - 0.5, CTRL_Y0 + 0.5, 3.8, 16.0))

    # H. Partition Openings & Control Lid Keeper Slots (PART_X0=90.6 .. PART_X1=93.6)
    # Wide internal wiring openings (Z=8.0..24.2 mm, leaves solid beam Z=24.2..35.2 above!)
    k.diff(base, k.box(PART_X0 - 0.5, PART_X1 + 0.5, 3.0, 17.5, PCB_Z1 + 0.2, 24.2))
    k.diff(base, k.box(PART_X0 - 0.5, PART_X1 + 0.5, 21.5, 67.5, PCB_Z1 + 0.2, 24.2))
    # Two horizontal keeper slots (1.5 mm deep in X, Z=25.4..27.65) for flat Lid_Control_7x9 locking tongues
    k.diff(base, k.box(PART_X0 - 0.4, PART_X0 + 1.5, 4.0, 17.0, CTRL_WALL_TOP - 0.2, CTRL_LID_TOP + 0.25))
    k.diff(base, k.box(PART_X0 - 0.4, PART_X0 + 1.5, 53.0, 66.0, CTRL_WALL_TOP - 0.2, CTRL_LID_TOP + 0.25))

    # I. BTS7960 4-Pin Domino Open-Top U-Portal (-Y wall, Z = 19.2 .. 35.2 mm)
    k.diff(base, k.box(98.0, 142.0, OUT_Y0 - 1.0, CTRL_Y0 + 0.5, BTS_PCB_Z0 + 1.2, BTS_WALL_TOP + 1.0))

    # J. BTS7960 4 Corner Posts + Diagonal M3 Slots + Connecting Floor Pads
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            px = BTS_MOD_CX + sx * 20.6
            py = BTS_MOD_CY + sy * 20.6
            k.union(base, k.box(px - 3.6, px + 3.6, py - 3.6, py + 3.6, 0.0, BTS_PCB_Z0))
            # Tie corner posts directly into side/front floor rim so zero isolated pillars
            x_tie0 = BTS_X0 - 0.2 if sx < 0 else px
            x_tie1 = px if sx < 0 else BTS_X1 + 0.2
            k.union(base, k.box(x_tie0, x_tie1, py - 2.0, py + 2.0, 0.0, FLOOR_T))
            k.diff(base, k.stadium_diag_z(px, py, sx, sy, 1.4, 2.9, 10.5, BTS_PCB_Z0 + 0.5))
    # Outer corner PCB locator stops (attached directly onto the 4 corner posts via Z=16..18 shelf!)
    # Left stops (tied to posts at X=95.6..102.8, Y=0.6..7.8 & 41.8..49.0)
    for ly0, ly1 in [(1.5, 7.5), (42.0, 48.0)]:
        k.union(base, k.box(BTS_X0 - 0.1, 96.8, ly0, ly1, BTS_PCB_Z0 - 2.0, BTS_PCB_Z0))
        k.union(base, k.box(BTS_X0 - 0.1, BTS_X0 + 1.0, ly0, ly1, BTS_PCB_Z0 - 0.2, BTS_PCB_Z0 + 2.0))
    # Right stops (tied to right outer wall X=146.0..147.8)
    for ly0, ly1 in [(1.5, 7.5), (42.0, 48.0)]:
        k.union(base, k.box(BTS_X1 - 1.0, BTS_X1 + 0.2, ly0, ly1, BTS_PCB_Z0 - 1.0, BTS_PCB_Z0 + 2.0))

    # K. Compact M3 Lid Fastening Bosses (2 on Left for Control Lid + 4 for BTS Lid)
    for bx, by in CTRL_LEFT_BOSSES:
        k.union(base, k.cyl_z(bx, by, 0.0, CTRL_WALL_TOP, 5.4))
        k.diff(base, k.cyl_z(bx, by, CTRL_WALL_TOP - 6.5, CTRL_WALL_TOP + 0.5, 2.85))

    for bx, by in BTS_RIGHT_BOSSES:
        k.union(base, k.cyl_z(bx, by, 0.0, BTS_WALL_TOP, 5.4))
        k.diff(base, k.cyl_z(bx, by, BTS_WALL_TOP - 7.0, BTS_WALL_TOP + 0.5, 2.85))

    for bx, by in BTS_LEFT_BOSSES:
        # Flared top pad on partition above Z=31.0 (well above Lid_Control top 27.8 mm!)
        k.union(base, k.cone_z(bx, by, 31.2, 33.4, 2.6, 5.2))
        k.union(base, k.cyl_z(bx, by, 33.4, BTS_WALL_TOP, 5.2))
        k.diff(base, k.cyl_z(bx, by, BTS_WALL_TOP - 6.5, BTS_WALL_TOP + 0.5, 2.85))

    return base


def build_lid_control(k: BrepKit) -> adsk.fusion.BRepBody:
    # 100% FLAT 1.8 mm plate (Z = 26.0 .. 27.8 mm) — ZERO overhangs, ZERO supports!
    lid = k.box(OUT_X0, PART_X0 - 0.2, OUT_Y0, OUT_Y1, CTRL_WALL_TOP, CTRL_LID_TOP)
    # Antenna nose flat cover
    k.union(lid, k.box(ANT_OUT_X0, ANT_OUT_X1, ANT_OUT_Y0, OUT_Y0 + 0.2, CTRL_WALL_TOP, CTRL_LID_TOP))

    # Two right-edge locking tongues sliding 1.35 mm into partition keeper slots (with 0.25mm Y clearance)
    k.union(lid, k.box(PART_X0 - 0.3, PART_X0 + 1.3, 4.3, 16.7, CTRL_WALL_TOP, CTRL_LID_TOP))
    k.union(lid, k.box(PART_X0 - 0.3, PART_X0 + 1.3, 53.3, 65.7, CTRL_WALL_TOP, CTRL_LID_TOP))

    # Right-side open access cutouts (Domino, 3x IR Sensors, Servo headers)
    k.diff(lid, k.box(61.5, 86.5, OUT_Y0 - 0.5, 9.5, CTRL_WALL_TOP - 1.0, CTRL_LID_TOP + 1.0))
    k.diff(lid, k.box(71.0, 82.0, 12.5, 35.0, CTRL_WALL_TOP - 1.0, CTRL_LID_TOP + 1.0))
    k.diff(lid, k.box(66.0, 86.5, 53.0, 66.0, CTRL_WALL_TOP - 1.0, CTRL_LID_TOP + 1.0))

    # Wide weight-relief & cooling windows over XL4015 & ESP32-S3 (keeps protective ribs!)
    # XL4015 open windows + W503 trimpot notch
    k.diff(lid, k.box(7.5, 26.5, 17.5, 39.0, CTRL_WALL_TOP - 1.0, CTRL_LID_TOP + 1.0))
    k.diff(lid, k.box(7.5, 26.5, 42.5, 65.5, CTRL_WALL_TOP - 1.0, CTRL_LID_TOP + 1.0))
    k.diff(lid, k.cyl_z(2.8, 33.6, CTRL_WALL_TOP - 1.0, CTRL_LID_TOP + 1.0, 5.5))
    # ESP32-S3 open windows (center rib Y=32..35 protects board)
    k.diff(lid, k.box(34.0, 55.5, 7.0, 32.0, CTRL_WALL_TOP - 1.0, CTRL_LID_TOP + 1.0))
    k.diff(lid, k.box(34.0, 55.5, 35.5, 59.0, CTRL_WALL_TOP - 1.0, CTRL_LID_TOP + 1.0))

    # 2x Left M3 clearance screw pads
    for bx, by in CTRL_LEFT_BOSSES:
        k.union(lid, k.cyl_z(bx, by, CTRL_WALL_TOP, CTRL_LID_TOP, 5.4))
        k.diff(lid, k.cyl_z(bx, by, CTRL_WALL_TOP - 1.0, CTRL_LID_TOP + 1.0, 3.4))

    return lid


def build_lid_bts(k: BrepKit) -> adsk.fusion.BRepBody:
    # 100% FLAT 1.8 mm plate (Z = 35.2 .. 37.0 mm)
    lid = k.box(PART_X0 + 0.2, OUT_X1, OUT_Y0, OUT_Y1, BTS_WALL_TOP, BTS_LID_TOP)

    # Top open screwdriver window for BTS7960 4P Domino
    k.diff(lid, k.box(97.5, 142.0, OUT_Y0 - 0.5, 12.0, BTS_WALL_TOP - 1.0, BTS_LID_TOP + 1.0))

    # Two wide open ventilation windows separated by a 4 mm protective center spine
    k.diff(lid, k.box(98.0, 117.5, 16.5, 64.5, BTS_WALL_TOP - 1.0, BTS_LID_TOP + 1.0))
    k.diff(lid, k.box(121.5, 141.0, 16.5, 64.5, BTS_WALL_TOP - 1.0, BTS_LID_TOP + 1.0))

    # 4x M3 clearance screw holes & corner pads
    for bx, by in BTS_RIGHT_BOSSES:
        k.union(lid, k.cyl_z(bx, by, BTS_WALL_TOP, BTS_LID_TOP, 5.4))
        k.diff(lid, k.cyl_z(bx, by, BTS_WALL_TOP - 1.0, BTS_LID_TOP + 1.0, 3.4))
    for bx, by in BTS_LEFT_BOSSES:
        k.union(lid, k.cyl_z(bx, by, BTS_WALL_TOP, BTS_LID_TOP, 5.2))
        k.diff(lid, k.cyl_z(bx, by, BTS_WALL_TOP - 1.0, BTS_LID_TOP + 1.0, 3.4))

    return lid


def build_reference_hardware(k: BrepKit):
    """Build exact 3D ghost models of all physical components, plugs & 2020 extrusion at V2 heights."""
    items = {}

    pcb = k.box(0.0, PCB_W, 0.0, PCB_D, PCB_Z0, PCB_Z1)
    for hx, hy in [(3.5, 66.9), (86.5, 67.0), (3.1, 3.1), (86.4, 3.0)]:
        k.diff(pcb, k.cyl_z(hx, hy, PCB_Z0 - 0.5, PCB_Z1 + 0.5, 3.2))
    items["Perfboard_90x70"] = pcb

    bw = k.box(6.5, 82.5, 4.5, 11.5, PCB_Z0 - 4.0, PCB_Z0)
    k.union(bw, k.box(6.5, 82.5, 58.0, 64.0, PCB_Z0 - 4.0, PCB_Z0))
    k.union(bw, k.box(62.0, 85.0, 12.0, 57.0, PCB_Z0 - 3.0, PCB_Z0))
    items["Bottom_Soldered_Wires"] = bw

    dc = k.box(5.3, 14.5, -0.8, 14.5, PCB_Z1, PCB_Z1 + 11.0)
    k.union(dc, k.box(4.2, 15.6, -24.0, -0.8, PCB_Z1 + 0.2, PCB_Z1 + 12.2))
    items["DC_55_Jack_And_Plug"] = dc

    xl = k.box(3.2, 28.2, 15.0, 68.1, PCB_Z1 + 1.5, PCB_Z1 + 15.6)
    k.union(xl, k.cyl_z(2.8, 33.6, PCB_Z1 + 10.0, PCB_Z1 + 15.5, 3.0))
    items["XL4015_Module"] = xl

    esp = k.box(31.8, 57.2, 0.0, 65.5, PCB_Z1 + 6.5, PCB_Z1 + 15.2)
    k.union(esp, k.box(34.8, 54.6, -3.7, 0.0, PCB_Z1 + 10.5, PCB_Z1 + 14.5))
    k.union(esp, k.box(32.5, 57.0, 65.5, 88.0, PCB_Z1 + 8.5, PCB_Z1 + 15.4))
    items["ESP32_S3_And_USBC"] = esp

    dom1 = k.box(63.5, 84.0, -0.3, 7.6, PCB_Z1, PCB_Z1 + 10.2)
    k.union(dom1, k.box(63.0, 84.5, -18.0, -0.3, PCB_Z1 + 1.0, PCB_Z1 + 9.0))
    items["Perfboard_4P_Domino"] = dom1

    ir_pins = k.box(72.5, 80.0, 14.0, 33.8, PCB_Z1, PCB_Z1 + 16.5)
    srv_pins = k.box(67.4, 85.0, 54.5, 64.5, PCB_Z1, PCB_Z1 + 16.5)
    bts_hdr = k.box(67.2, 70.0, 35.4, 46.5, PCB_Z1, PCB_Z1 + 16.5)
    items["Pin_Headers_And_Duponts"] = ir_pins
    k.union(items["Pin_Headers_And_Duponts"], srv_pins)
    k.union(items["Pin_Headers_And_Duponts"], bts_hdr)

    bts_pcb = k.box(BTS_MOD_CX - 25.0, BTS_MOD_CX + 25.0, BTS_MOD_CY - 25.0, BTS_MOD_CY + 25.0, BTS_PCB_Z0, BTS_PCB_Z0 + 1.6)
    bts_hs = k.box(BTS_MOD_CX - 16.0, BTS_MOD_CX + 16.0, BTS_MOD_CY - 16.0, BTS_MOD_CY + 16.0, BTS_PCB_Z0 - 15.0, BTS_PCB_Z0)
    k.union(bts_pcb, bts_hs)
    k.union(bts_pcb, k.box(99.5, 140.5, 0.0, 10.5, BTS_PCB_Z0 + 1.6, BTS_PCB_Z0 + 14.0))
    k.union(bts_pcb, k.box(99.0, 141.0, -18.0, 0.0, BTS_PCB_Z0 + 2.2, BTS_PCB_Z0 + 13.5))
    items["BTS7960_Module"] = bts_pcb

    rail = k.box(-18.0, 162.0, RAIL_Y_CEN - 10.0, RAIL_Y_CEN + 10.0, -20.0, 0.0)
    k.diff(rail, k.box(-19.0, 163.0, RAIL_Y_CEN - 3.1, RAIL_Y_CEN + 3.1, -3.5, 0.5))
    k.diff(rail, k.box(-19.0, 163.0, RAIL_Y_CEN - 3.1, RAIL_Y_CEN + 3.1, -20.5, -16.5))
    k.diff(rail, k.box(-19.0, 163.0, RAIL_Y_CEN - 10.5, RAIL_Y_CEN - 6.5, -13.1, -6.9))
    k.diff(rail, k.box(-19.0, 163.0, RAIL_Y_CEN + 6.5, RAIL_Y_CEN + 10.5, -13.1, -6.9))
    items["Extrusion_2020_Rail"] = rail

    return items


# ==============================================================================
# 5. MAIN ENTRY POINT FOR FUSION 360
# ==============================================================================
def run(_context: str):
    os.makedirs(OUT_DIR, exist_ok=True)
    app = adsk.core.Application.get()
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        raise RuntimeError("Active product is not an adsk.fusion.Design document.")

    root = design.rootComponent
    for idx in range(root.occurrences.count - 1, -1, -1):
        occ = root.occurrences.item(idx)
        if occ.component.name in ("Enclosure_Base", "Lid_Control_7x9", "Lid_BTS7960", "Ref_Hardware_Check"):
            occ.deleteMe()
    for idx in range(root.bRepBodies.count - 1, -1, -1):
        b = root.bRepBodies.item(idx)
        if b.name.startswith(("Enclosure_", "Lid_", "Ref_")):
            b.deleteMe()

    if hasattr(design, "designIntent") and hasattr(adsk.fusion, "DesignIntentTypes"):
        if design.designIntent == adsk.fusion.DesignIntentTypes.PartDesignIntentType:
            design.designIntent = adsk.fusion.DesignIntentTypes.HybridDesignIntentType

    k = BrepKit()
    base_brep = build_enclosure_base(k)
    lid_ctrl_brep = build_lid_control(k)
    lid_bts_brep = build_lid_bts(k)
    ref_items = build_reference_hardware(k)

    # Automated Boolean Interference Check (Hardware AND Part-to-Part)
    print("=== V2 LITE INTERFERENCE CHECK ===")
    total_collision_mm3 = 0.0
    for item_name, item_brep in ref_items.items():
        for part_name, part_brep in [
            ("Enclosure_Base", base_brep),
            ("Lid_Control_7x9", lid_ctrl_brep),
            ("Lid_BTS7960", lid_bts_brep),
        ]:
            inter = k.intersect_copy(part_brep, item_brep)
            vol_mm3 = inter.volume * 1000.0
            if vol_mm3 > 0.001:
                total_collision_mm3 += vol_mm3
                print(f"  [COLLISION] {part_name} <-> {item_name}: {vol_mm3:.4f} mm^3")
    for a_name, a_brep, b_name, b_brep in [
        ("Enclosure_Base", base_brep, "Lid_Control_7x9", lid_ctrl_brep),
        ("Enclosure_Base", base_brep, "Lid_BTS7960", lid_bts_brep),
        ("Lid_Control_7x9", lid_ctrl_brep, "Lid_BTS7960", lid_bts_brep),
    ]:
        p_inter = k.intersect_copy(a_brep, b_brep)
        p_vol = p_inter.volume * 1000.0
        if p_vol > 0.001:
            total_collision_mm3 += p_vol
            print(f"  [PART-COLLISION] {a_name} <-> {b_name}: {p_vol:.4f} mm^3")
    print(f"Total collision volume: {total_collision_mm3:.6f} mm^3")
    if total_collision_mm3 > 0.01:
        raise RuntimeError(f"Interference detected ({total_collision_mm3:.4f} mm^3)!")

    def make_occ_comp(comp_name: str):
        occ = root.occurrences.addNewComponent(adsk.core.Matrix3D.create())
        occ.component.name = comp_name
        return occ, occ.component

    occ_base, comp_base = make_occ_comp("Enclosure_Base")
    b_base = k.add_body_to_comp(design, comp_base, base_brep, "Enclosure_Base_Body")

    occ_lctrl, comp_lctrl = make_occ_comp("Lid_Control_7x9")
    b_lctrl = k.add_body_to_comp(design, comp_lctrl, lid_ctrl_brep, "Lid_Control_7x9_Body")

    occ_lbts, comp_lbts = make_occ_comp("Lid_BTS7960")
    b_lbts = k.add_body_to_comp(design, comp_lbts, lid_bts_brep, "Lid_BTS7960_Body")

    occ_ref, comp_ref = make_occ_comp("Ref_Hardware_Check")
    ref_bodies = []
    for iname, ibrep in ref_items.items():
        ref_bodies.append((iname, k.add_body_to_comp(design, comp_ref, ibrep, iname)))

    # Assert single connected BRepBody per printable component
    for cname, comp in [("Enclosure_Base", comp_base), ("Lid_Control_7x9", comp_lctrl), ("Lid_BTS7960", comp_lbts)]:
        print(f"  {cname} BRepBody count: {comp.bRepBodies.count}")
        if comp.bRepBodies.count != 1:
            raise RuntimeError(f"{cname} split into {comp.bRepBodies.count} disconnected bodies!")

    app_base = get_or_make_appearance(design, "Enclosure_Charcoal", 52, 56, 62, 1.0)
    app_lid = get_or_make_appearance(design, "Lid_Smoke_Translucent", 88, 128, 168, 0.72)
    app_pcb = get_or_make_appearance(design, "Ref_PCB_Green", 28, 128, 62, 0.65)
    app_elec = get_or_make_appearance(design, "Ref_Module_Blue", 42, 92, 190, 0.65)
    app_alu = get_or_make_appearance(design, "Ref_Alu_2020", 185, 192, 198, 0.55)
    if app_base:
        b_base.appearance = app_base
    if app_lid:
        b_lctrl.appearance = app_lid
        b_lbts.appearance = app_lid
    for iname, rb in ref_bodies:
        if "Perfboard" in iname and app_pcb:
            rb.appearance = app_pcb
        elif "2020" in iname and app_alu:
            rb.appearance = app_alu
        elif app_elec:
            rb.appearance = app_elec

    exp_mgr = design.exportManager
    for comp, fname in [
        (comp_base, "Enclosure_Base"),
        (comp_lctrl, "Lid_Control_7x9"),
        (comp_lbts, "Lid_BTS7960"),
    ]:
        stl_path = os.path.join(OUT_DIR, f"{fname}.stl")
        stl_opts = exp_mgr.createSTLExportOptions(comp, stl_path)
        stl_opts.meshRefinement = adsk.fusion.MeshRefinementSettings.MeshRefinementHigh
        stl_opts.isBinaryFormat = True
        exp_mgr.execute(stl_opts)

        threemf_path = os.path.join(OUT_DIR, f"{fname}.3mf")
        threemf_opts = exp_mgr.createC3MFExportOptions(comp, threemf_path)
        threemf_opts.meshRefinement = adsk.fusion.MeshRefinementSettings.MeshRefinementHigh
        exp_mgr.execute(threemf_opts)

        step_path = os.path.join(OUT_DIR, f"{fname}.step")
        step_opts = exp_mgr.createSTEPExportOptions(step_path, comp)
        exp_mgr.execute(step_opts)

    occ_ref.isLightBulbOn = False
    step_all_path = os.path.join(OUT_DIR, "Enclosure_Printable_Assembly.step")
    exp_mgr.execute(exp_mgr.createSTEPExportOptions(step_all_path))
    threemf_all_path = os.path.join(OUT_DIR, "Enclosure_Printable_Assembly.3mf")
    threemf_all_opts = exp_mgr.createC3MFExportOptions(root, threemf_all_path)
    threemf_all_opts.meshRefinement = adsk.fusion.MeshRefinementSettings.MeshRefinementHigh
    threemf_all_opts.isOneFilePerBody = False
    exp_mgr.execute(threemf_all_opts)
    occ_ref.isLightBulbOn = True

    app.activeViewport.fit()
    v_base = b_base.volume * 1000.0
    v_lctrl = b_lctrl.volume * 1000.0
    v_lbts = b_lbts.volume * 1000.0
    v_tot = v_base + v_lctrl + v_lbts
    print("=== V2 LITE VOLUME & FILAMENT REPORT ===")
    print(f"Enclosure Base Volume: {v_base:.1f} mm^3 ({v_base*0.00124:.1f} g @100%)")
    print(f"Lid Control Volume:    {v_lctrl:.1f} mm^3 ({v_lctrl*0.00124:.1f} g @100%)")
    print(f"Lid BTS7960 Volume:    {v_lbts:.1f} mm^3 ({v_lbts*0.00124:.1f} g @100%)")
    print(f"TOTAL SOLID VOLUME:    {v_tot:.1f} mm^3 ({v_tot*0.00124:.1f} g @100%)")
    print("SUCCESS: V2 Lite Fusion 360 model built and verified.")
