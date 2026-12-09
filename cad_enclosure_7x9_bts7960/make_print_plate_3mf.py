"""Create a ready-to-slice 3MF print plate (all 3 parts laid flat on Z=0 in mm) and verify all 3MF files."""

import math
import os
import zipfile
import xml.etree.ElementTree as ET
import numpy as np
import trimesh

OUT_DIR = os.path.dirname(os.path.abspath(__file__))


def place_on_bed(mesh: trimesh.Trimesh, flip_x: bool = False, tx: float = 0.0, ty: float = 0.0) -> trimesh.Trimesh:
    m = mesh.copy()
    if flip_x:
        rot = trimesh.transformations.rotation_matrix(math.pi, [1.0, 0.0, 0.0])
        m.apply_transform(rot)
    bmin = m.bounds[0]
    m.apply_translation([-bmin[0] + tx, -bmin[1] + ty, -bmin[2]])
    return m


def build_print_plate():
    base = trimesh.load(os.path.join(OUT_DIR, "Enclosure_Base.stl"))
    lid_ctrl = trimesh.load(os.path.join(OUT_DIR, "Lid_Control_7x9.stl"))
    lid_bts = trimesh.load(os.path.join(OUT_DIR, "Lid_BTS7960.stl"))

    # Arrange on a compact 220x220 mm print bed (X, Y >= 0, Z_min = 0)
    # Row 1 (Y = 0..85): Enclosure_Base (186.2 x 84.4 mm)
    m_base = place_on_bed(base, flip_x=False, tx=0.0, ty=0.0)
    base_max_y = float(m_base.bounds[1][1])

    # Row 2 (Y = base_max_y + 12 mm): Lid_Control_7x9 + Lid_BTS7960 (100% flat 1.8mm plates -> Z=0..1.8mm!)
    row2_y = base_max_y + 12.0
    m_lctrl = place_on_bed(lid_ctrl, flip_x=False, tx=0.0, ty=row2_y)
    lctrl_max_x = float(m_lctrl.bounds[1][0])

    m_lbts = place_on_bed(lid_bts, flip_x=False, tx=lctrl_max_x + 12.0, ty=row2_y)

    scene = trimesh.Scene()
    scene.add_geometry(m_base, node_name="Enclosure_Base", geom_name="Enclosure_Base")
    scene.add_geometry(m_lctrl, node_name="Lid_Control_7x9", geom_name="Lid_Control_7x9")
    scene.add_geometry(m_lbts, node_name="Lid_BTS7960", geom_name="Lid_BTS7960")

    out_plate = os.path.join(OUT_DIR, "Enclosure_Print_Plate.3mf")
    # Ensure millimeter units inside 3MF XML
    data = trimesh.exchange.threemf.export_3MF(scene)
    with open(out_plate, "wb") as f:
        f.write(data)
    print(f"Created print plate: {out_plate} ({os.path.getsize(out_plate)} bytes)")

    # Print bed footprint & Z check
    print(f"  Bed footprint: X=0..{scene.bounds[1][0]:.1f} mm, Y=0..{scene.bounds[1][1]:.1f} mm, Z={scene.bounds[0][2]:.3f}..{scene.bounds[1][2]:.1f} mm")


def verify_3mf_files():
    print("\n=== VERIFYING ALL 3MF FILES ===")
    for fn in sorted(os.listdir(OUT_DIR)):
        if not fn.endswith(".3mf"):
            continue
        p = os.path.join(OUT_DIR, fn)
        with zipfile.ZipFile(p, "r") as zf:
            names = zf.namelist()
            model_files = [n for n in names if n.endswith(".model")]
            objs = []
            unit = None
            for mf in model_files:
                root = ET.fromstring(zf.read(mf))
                if unit is None:
                    unit = root.attrib.get("unit")
                for elem in root.iter():
                    if elem.tag.endswith("object"):
                        objs.append(elem.attrib.get("name") or elem.attrib.get("id"))
        loaded = trimesh.load(p)
        if isinstance(loaded, trimesh.Scene):
            geoms = list(loaded.geometry.keys())
            b = loaded.bounds
            shells = sum(len(g.split(only_watertight=False)) for g in loaded.geometry.values())
        else:
            geoms = [fn]
            b = loaded.bounds
            shells = len(loaded.split(only_watertight=False))
        dims = b[1] - b[0]
        print(f"  {fn}: size={os.path.getsize(p)} B, unit={unit}, objects={objs}, geoms={len(geoms)}, connected_shells={shells}, bbox_mm=({dims[0]:.1f} x {dims[1]:.1f} x {dims[2]:.1f})")
        expected_shells = len(geoms)
        if shells != expected_shells:
            raise RuntimeError(f"{fn} has {shells} connected shells for {expected_shells} geometries!")


if __name__ == "__main__":
    build_print_plate()
    verify_3mf_files()
