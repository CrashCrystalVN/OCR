#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
generate_3d_simulation.py
Tạo hình ảnh mô phỏng 3D chính xác theo kích thước thực tế của mô hình prototype
Hệ thống Phân loại Sách AI (BookSort AI):
  - Băng tải 98,5 cm (20 + 20 + 30,5 + 28 cm) x 20,0 cm, lô kéo Ø30 mm, động cơ GB37
  - Trạm S0 (X=20 cm): Khung cổng 2020 + Camera điện thoại + Cảm biến IR E18-D80NK
  - Trạm S1 (X=40 cm): Servo 1 (TD-8120MG, tay gạt 26 cm) + Cảm biến IR -> Ngăn 1 (1R)
  - Trạm S2 (X=70,5 cm): Servo 2 (TD-8120MG, tay gạt 26 cm) + Cảm biến IR -> Ngăn 2 (2R)
  - Cuối băng (X=98,5 cm): Ngăn 3 (PASS)
  - Hộp mạch điều khiển (ESP32-S3 + BTS7960 + XL4015) & Laptop Dashboard

Đầu ra:
  - diagrams/mo_phong_3d_he_thong_clean.png (ảnh 3D sạch không nhãn)
  - diagrams/mo_phong_3d_he_thong.png (ảnh 3D kèm chú thích kỹ thuật tiếng Việt)
"""

from __future__ import annotations

import math
import os
import vtk
import numpy as np
from PIL import Image
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(BASE_DIR, "diagrams")
os.makedirs(OUT_DIR, exist_ok=True)

CLEAN_PNG = os.path.join(OUT_DIR, "mo_phong_3d_he_thong_clean.png")
ANNOTATED_PNG = os.path.join(OUT_DIR, "mo_phong_3d_he_thong.png")

# Render resolution (2x supersampling for crisp anti-aliasing)
RENDER_W, RENDER_H = 3200, 1800
FINAL_W, FINAL_H = 1600, 900

# System dimensions in cm (aligned with BAO_CAO_DU_AN_NHAP.md & so_do_noi_day_va_bo_tri.png)
BELT_L = 98.5
BELT_W = 20.0
BELT_Z = 10.0       # Top surface of belt
ROLLER_R = 1.5      # Ø30 mm = 3.0 cm diameter
X_S0 = 20.0
X_S1 = 40.0
X_S2 = 70.5
ARM_LEN = 26.0
ARM_PIVOT_Y = 11.5  # Mounted on back rail


def _hex_to_rgb(hex_str: str) -> tuple[float, float, float]:
    h = hex_str.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def _make_actor(source, color_hex: str, opacity: float = 1.0,
                ambient: float = 0.25, diffuse: float = 0.72,
                specular: float = 0.28, specular_power: float = 24.0) -> vtk.vtkActor:
    mapper = vtk.vtkPolyDataMapper()
    mapper.SetInputConnection(source.GetOutputPort())
    actor = vtk.vtkActor()
    actor.SetMapper(mapper)
    prop = actor.GetProperty()
    prop.SetColor(*_hex_to_rgb(color_hex))
    prop.SetOpacity(opacity)
    prop.SetAmbient(ambient)
    prop.SetDiffuse(diffuse)
    prop.SetSpecular(specular)
    prop.SetSpecularPower(specular_power)
    return actor


def _add_box(ren: vtk.vtkRenderer, cx: float, cy: float, cz: float,
             lx: float, ly: float, lz: float, color: str,
             rot_z: float = 0.0, rot_y: float = 0.0, rot_x: float = 0.0,
             opacity: float = 1.0, specular: float = 0.25) -> vtk.vtkActor:
    cube = vtk.vtkCubeSource()
    cube.SetXLength(lx)
    cube.SetYLength(ly)
    cube.SetZLength(lz)
    actor = _make_actor(cube, color, opacity=opacity, specular=specular)
    actor.SetPosition(cx, cy, cz)
    if rot_x:
        actor.RotateX(rot_x)
    if rot_y:
        actor.RotateY(rot_y)
    if rot_z:
        actor.RotateZ(rot_z)
    ren.AddActor(actor)
    return actor


def _add_cylinder(ren: vtk.vtkRenderer, cx: float, cy: float, cz: float,
                  radius: float, height: float, color: str,
                  axis: str = "z", resolution: int = 36,
                  opacity: float = 1.0, specular: float = 0.45) -> vtk.vtkActor:
    cyl = vtk.vtkCylinderSource()
    cyl.SetRadius(radius)
    cyl.SetHeight(height)
    cyl.SetResolution(resolution)
    actor = _make_actor(cyl, color, opacity=opacity, specular=specular)
    # VTK cylinder defaults along Y axis
    if axis == "z":
        actor.RotateX(90.0)
    elif axis == "x":
        actor.RotateZ(90.0)
    actor.SetPosition(cx, cy, cz)
    ren.AddActor(actor)
    return actor


def _add_arm(ren: vtk.vtkRenderer, px: float, py: float, pz: float,
             length: float, angle_deg: float, color: str) -> None:
    """
    Build a servo diverter arm pivoting at (px, py, pz).
    angle_deg = 0 points along -Y (across belt); positive angle tilts toward +X (downstream).
    """
    # Pivot hub
    _add_cylinder(ren, px, py, pz + 0.3, 1.1, 1.0, "#1E293B", axis="z")
    _add_cylinder(ren, px, py, pz + 0.85, 0.55, 0.3, "#CBD5E1", axis="z")

    rad = math.radians(angle_deg)
    # Direction vector from pivot across belt (-Y, +X)
    dx = math.sin(rad)
    dy = -math.cos(rad)
    cx = px + (length / 2.0) * dx
    cy = py + (length / 2.0) * dy
    # Cube local X = thickness (0.8), local Y = length (length)
    # When rot_z = +angle_deg, local -Y rotates toward +X
    _add_box(ren, cx, cy, pz + 0.3, 0.75, length, 2.2, color, rot_z=angle_deg, specular=0.35)
    # Soft rubber bumper strip at tip
    tx = px + (length - 0.8) * dx
    ty = py + (length - 0.8) * dy
    _add_cylinder(ren, tx, ty, pz + 0.3, 0.55, 2.3, "#0F172A", axis="z")


def _add_bin(ren: vtk.vtkRenderer, cx: float, cy: float, w_x: float, w_y: float,
             h: float, wall_t: float, base_color: str, rim_color: str) -> None:
    """Create an open-top rectangular sorting bin resting on Z = 0."""
    # Bottom plate
    _add_box(ren, cx, cy, wall_t / 2.0, w_x, w_y, wall_t, base_color, specular=0.15)
    # 4 walls
    _add_box(ren, cx, cy - w_y / 2.0 + wall_t / 2.0, h / 2.0, w_x, wall_t, h, base_color, specular=0.15)
    _add_box(ren, cx, cy + w_y / 2.0 - wall_t / 2.0, h / 2.0, w_x, wall_t, h, base_color, specular=0.15)
    _add_box(ren, cx - w_x / 2.0 + wall_t / 2.0, cy, h / 2.0, wall_t, w_y, h, base_color, specular=0.15)
    _add_box(ren, cx + w_x / 2.0 - wall_t / 2.0, cy, h / 2.0, wall_t, w_y, h, base_color, specular=0.15)
    # Colored accent rim on top
    rim_h = 0.55
    _add_box(ren, cx, cy - w_y / 2.0 + wall_t / 2.0, h + rim_h / 2.0, w_x + 0.3, wall_t + 0.2, rim_h, rim_color)
    _add_box(ren, cx, cy + w_y / 2.0 - wall_t / 2.0, h + rim_h / 2.0, w_x + 0.3, wall_t + 0.2, rim_h, rim_color)
    _add_box(ren, cx - w_x / 2.0 + wall_t / 2.0, cy, h + rim_h / 2.0, wall_t + 0.2, w_y + 0.3, rim_h, rim_color)
    _add_box(ren, cx + w_x / 2.0 - wall_t / 2.0, cy, h + rim_h / 2.0, wall_t + 0.2, w_y + 0.3, rim_h, rim_color)


def _add_book(ren: vtk.vtkRenderer, cx: float, cy: float, cz: float,
              lx: float, ly: float, lz: float, cover_color: str,
              rot_z: float = 0.0, rot_y: float = 0.0) -> None:
    """Create a realistic textbook with colored cover and cream paper block."""
    # Paper core slightly inset
    _add_box(ren, cx, cy, cz, lx - 0.5, ly - 0.3, lz - 0.28, "#F8FAFC", rot_z=rot_z, rot_y=rot_y, specular=0.05)
    # Top cover
    _add_box(ren, cx, cy, cz + lz / 2.0 - 0.08, lx, ly, 0.16, cover_color, rot_z=rot_z, rot_y=rot_y, specular=0.22)
    # Bottom cover
    _add_box(ren, cx, cy, cz - lz / 2.0 + 0.08, lx, ly, 0.16, cover_color, rot_z=rot_z, rot_y=rot_y, specular=0.22)
    # Spine
    rad = math.radians(rot_z)
    sx = cx - (ly / 2.0 - 0.1) * math.sin(rad)
    sy = cy + (ly / 2.0 - 0.1) * math.cos(rad)
    _add_box(ren, sx, sy, cz, lx, 0.22, lz, cover_color, rot_z=rot_z, rot_y=rot_y, specular=0.22)
    # Minimalist cover accent band (no text)
    bx = cx + 1.8 * math.cos(rad)
    by = cy + 1.8 * math.sin(rad)
    _add_box(ren, bx, by, cz + lz / 2.0 + 0.01, lx * 0.22, ly * 0.72, 0.04, "#FFFFFF", rot_z=rot_z, rot_y=rot_y, opacity=0.88)


def _add_ir_sensor(ren: vtk.vtkRenderer, x: float, post_y: float = 11.5,
                   sensor_z: float = 25.0) -> None:
    """Add vertical 2020/bracket post + E18-D80NK cylindrical IR sensor pointing across belt."""
    # Vertical post from rail (Z=10) to sensor_z + 1
    post_h = (sensor_z + 1.0) - 9.5
    _add_box(ren, x, post_y, 9.5 + post_h / 2.0, 1.4, 1.4, post_h, "#94A3B8", specular=0.5)
    # L-bracket
    _add_box(ren, x, post_y - 1.2, sensor_z, 2.2, 2.8, 0.6, "#334155")
    # E18-D80NK cylindrical body (pointing along -Y)
    _add_cylinder(ren, x, post_y - 2.4, sensor_z, 0.9, 5.2, "#1E293B", axis="y", specular=0.35)
    # Orange rear adjustment cap + red front lens
    _add_cylinder(ren, x, post_y + 0.3, sensor_z, 0.72, 0.7, "#F97316", axis="y")
    _add_cylinder(ren, x, post_y - 5.0, sensor_z, 0.75, 0.3, "#DC2626", axis="y")


def _add_servo(ren: vtk.vtkRenderer, x: float, y: float = 11.5, z: float = 10.0) -> None:
    """Add TD-8120MG servo motor + mounting bracket on the back rail."""
    # Mounting bracket
    _add_box(ren, x, y, z - 0.5, 5.5, 3.2, 2.0, "#334155")
    # Servo body (black + silver middle heatsink band)
    _add_box(ren, x, y, z - 1.8, 4.0, 2.0, 3.4, "#0F172A", specular=0.25)
    _add_box(ren, x, y, z - 1.6, 4.1, 2.1, 1.1, "#94A3B8", specular=0.6)


def _add_ground_grid(ren: vtk.vtkRenderer) -> None:
    """Subtle light tabletop surface + engineering grid at Z = 0."""
    # Tabletop plane
    _add_box(ren, 55.0, 2.0, -0.35, 195.0, 115.0, 0.7, "#F1F5F9", specular=0.05)
    # Subtle grid lines
    pts = vtk.vtkPoints()
    lines = vtk.vtkCellArray()
    idx = 0
    for gx in range(-30, 145, 10):
        pts.InsertNextPoint(gx, -48, 0.02)
        pts.InsertNextPoint(gx, 52, 0.02)
        line = vtk.vtkLine()
        line.GetPointIds().SetId(0, idx)
        line.GetPointIds().SetId(1, idx + 1)
        lines.InsertNextCell(line)
        idx += 2
    for gy in range(-40, 55, 10):
        pts.InsertNextPoint(-35, gy, 0.02)
        pts.InsertNextPoint(145, gy, 0.02)
        line = vtk.vtkLine()
        line.GetPointIds().SetId(0, idx)
        line.GetPointIds().SetId(1, idx + 1)
        lines.InsertNextCell(line)
        idx += 2
    grid_pd = vtk.vtkPolyData()
    grid_pd.SetPoints(pts)
    grid_pd.SetLines(lines)
    mapper = vtk.vtkPolyDataMapper()
    mapper.SetInputData(grid_pd)
    actor = vtk.vtkActor()
    actor.SetMapper(mapper)
    actor.GetProperty().SetColor(*_hex_to_rgb("#CBD5E1"))
    actor.GetProperty().SetLineWidth(1.2)
    actor.GetProperty().SetOpacity(0.55)
    ren.AddActor(actor)


def _add_scan_beam(ren: vtk.vtkRenderer, x: float, y: float, z_top: float, z_bot: float) -> None:
    """Translucent cyan camera FOV pyramid from smartphone lens down to belt."""
    pts = vtk.vtkPoints()
    pts.InsertNextPoint(x - 1.0, y - 1.0, z_top)
    pts.InsertNextPoint(x + 1.0, y - 1.0, z_top)
    pts.InsertNextPoint(x + 1.0, y + 1.0, z_top)
    pts.InsertNextPoint(x - 1.0, y + 1.0, z_top)
    pts.InsertNextPoint(x - 9.0, y - 8.5, z_bot)
    pts.InsertNextPoint(x + 9.0, y - 8.5, z_bot)
    pts.InsertNextPoint(x + 9.0, y + 8.5, z_bot)
    pts.InsertNextPoint(x - 9.0, y + 8.5, z_bot)

    polys = vtk.vtkCellArray()
    faces = [(0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    for f in faces:
        q = vtk.vtkQuad()
        for i, pid in enumerate(f):
            q.GetPointIds().SetId(i, pid)
        polys.InsertNextCell(q)

    pd = vtk.vtkPolyData()
    pd.SetPoints(pts)
    pd.SetPolys(polys)
    mapper = vtk.vtkPolyDataMapper()
    mapper.SetInputData(pd)
    actor = vtk.vtkActor()
    actor.SetMapper(mapper)
    actor.GetProperty().SetColor(*_hex_to_rgb("#06B6D4"))
    actor.GetProperty().SetOpacity(0.14)
    actor.GetProperty().SetAmbient(0.8)
    ren.AddActor(actor)


def build_scene(ren: vtk.vtkRenderer) -> dict[str, tuple[float, float, float]]:
    """Build all 3D hardware components and return key anchor points for callouts."""
    _add_ground_grid(ren)

    # 1. Conveyor Frame (2020 Aluminum Extrusion: 2x2 cm) & Support Legs
    rail_y_front = -11.0
    rail_y_back = 11.0
    # Left/right side rails
    _add_box(ren, BELT_L / 2.0, rail_y_front, BELT_Z - 1.6, BELT_L + 4.0, 2.0, 2.4, "#CBD5E1", specular=0.6)
    _add_box(ren, BELT_L / 2.0, rail_y_back, BELT_Z - 1.6, BELT_L + 4.0, 2.0, 2.4, "#CBD5E1", specular=0.6)
    # 4 legs + dark rubber feet
    for lx in (3.0, 49.0, 95.5):
        for ly in (rail_y_front, rail_y_back):
            _add_box(ren, lx, ly, 4.2, 2.0, 2.0, 8.4, "#94A3B8", specular=0.55)
            _add_cylinder(ren, lx, ly, 0.4, 1.3, 0.8, "#1E293B", axis="z")
        # Crossbars under belt
        _add_box(ren, lx, 0.0, 5.5, 2.0, 20.0, 1.8, "#94A3B8", specular=0.4)

    # 2. Conveyor Belt (98.5 x 20.0 cm) & Ø30 mm Rollers + GB37 Motor
    _add_box(ren, BELT_L / 2.0, 0.0, BELT_Z - 0.75, BELT_L, BELT_W, 1.5, "#1E293B", specular=0.12)
    # Subtle belt slat/guide lines every 8 cm
    for sx in np.arange(4.0, BELT_L - 2.0, 8.0):
        _add_box(ren, float(sx), 0.0, BELT_Z + 0.03, 0.25, BELT_W - 0.6, 0.06, "#334155", specular=0.1)
    # Drive & idle rollers (Ø30 mm -> R=1.5 cm)
    _add_cylinder(ren, 0.0, 0.0, BELT_Z - ROLLER_R, ROLLER_R, BELT_W + 1.2, "#94A3B8", axis="y", specular=0.65)
    _add_cylinder(ren, BELT_L, 0.0, BELT_Z - ROLLER_R, ROLLER_R, BELT_W + 1.2, "#94A3B8", axis="y", specular=0.65)
    # GB37 DC Gearmotor attached to drive roller at X=0, back side
    _add_cylinder(ren, 0.0, 15.8, BELT_Z - ROLLER_R, 1.85, 7.2, "#475569", axis="y", specular=0.55)
    _add_cylinder(ren, 0.0, 19.8, BELT_Z - ROLLER_R, 1.65, 1.2, "#1E293B", axis="y", specular=0.3)

    # 3. Station S0 (X=20 cm): Overhead 2020 Gantry Arch + Smartphone Camera + IR S0
    gantry_h = 31.0  # Z = 10 to 41
    _add_box(ren, X_S0, rail_y_front, BELT_Z + gantry_h / 2.0, 2.0, 2.0, gantry_h, "#CBD5E1", specular=0.6)
    _add_box(ren, X_S0, rail_y_back, BELT_Z + gantry_h / 2.0, 2.0, 2.0, gantry_h, "#CBD5E1", specular=0.6)
    _add_box(ren, X_S0, 0.0, BELT_Z + gantry_h, 2.0, 24.5, 2.0, "#CBD5E1", specular=0.6)
    # Corner gussets
    _add_box(ren, X_S0, rail_y_front + 1.2, BELT_Z + gantry_h - 1.2, 2.0, 2.4, 2.4, "#64748B")
    _add_box(ren, X_S0, rail_y_back - 1.2, BELT_Z + gantry_h - 1.2, 2.0, 2.4, 2.4, "#64748B")
    # Phone mount & Smartphone facing down
    _add_box(ren, X_S0, 0.0, BELT_Z + gantry_h - 1.6, 4.5, 3.0, 1.4, "#334155")
    _add_box(ren, X_S0, 0.0, BELT_Z + gantry_h - 2.6, 7.8, 16.0, 0.85, "#0F172A", specular=0.5)
    # Camera bump on underside
    _add_cylinder(ren, X_S0 + 1.5, -4.5, BELT_Z + gantry_h - 3.1, 0.9, 0.3, "#38BDF8", axis="z")
    # Translucent cyan scan FOV pyramid
    _add_scan_beam(ren, X_S0, 0.0, BELT_Z + gantry_h - 3.2, BELT_Z + 1.8)
    # IR Sensor S0
    _add_ir_sensor(ren, X_S0, post_y=rail_y_back, sensor_z=BELT_Z + 15.0)

    # 4. Stations S1 (X=40 cm) & S2 (X=70.5 cm): Servos + Arms + IR Sensors
    _add_servo(ren, X_S1, y=ARM_PIVOT_Y, z=BELT_Z)
    _add_arm(ren, X_S1, ARM_PIVOT_Y, BELT_Z + 0.6, ARM_LEN, angle_deg=35.0, color="#F97316")
    _add_ir_sensor(ren, X_S1, post_y=rail_y_back, sensor_z=BELT_Z + 15.0)

    _add_servo(ren, X_S2, y=ARM_PIVOT_Y, z=BELT_Z)
    _add_arm(ren, X_S2, ARM_PIVOT_Y, BELT_Z + 0.6, ARM_LEN, angle_deg=18.0, color="#10B981")
    _add_ir_sensor(ren, X_S2, post_y=rail_y_back, sensor_z=BELT_Z + 15.0)

    # 5. Three Sorting Bins (Ngăn 1 1R, Ngăn 2 2R, Ngăn 3 PASS)
    _add_bin(ren, cx=56.0, cy=-25.5, w_x=24.0, w_y=21.0, h=6.5, wall_t=0.7,
             base_color="#E2E8F0", rim_color="#F97316")
    _add_bin(ren, cx=86.0, cy=-25.5, w_x=24.0, w_y=21.0, h=6.5, wall_t=0.7,
             base_color="#E2E8F0", rim_color="#10B981")
    _add_bin(ren, cx=114.0, cy=0.0, w_x=23.0, w_y=23.0, h=6.5, wall_t=0.7,
             base_color="#E2E8F0", rim_color="#0EA5E9")

    # 6. Electronics Enclosure (ESP32-S3 + BTS7960 + XL4015) behind rail
    enc_x, enc_y, enc_z = 54.0, 21.0, 2.8
    _add_box(ren, enc_x, enc_y, enc_z, 17.5, 11.5, 5.6, "#1E293B", specular=0.22)
    # Top ventilation/heatsink accent & blue BTS7960/ESP32 PCB glimpse
    _add_box(ren, enc_x - 3.5, enc_y, enc_z + 2.85, 6.2, 7.2, 0.3, "#0284C7", specular=0.4)
    _add_box(ren, enc_x + 4.2, enc_y, enc_z + 2.85, 5.0, 5.5, 0.3, "#2563EB", specular=0.4)
    # 12V Power Brick next to enclosure
    _add_box(ren, 74.0, 22.0, 1.8, 13.5, 6.0, 3.6, "#0F172A", specular=0.15)
    # Buzzer cylinder
    _add_cylinder(ren, 64.5, 16.5, 1.2, 0.8, 1.2, "#334155", axis="z")

    # 7. Laptop displaying Dashboard behind left-center of conveyor
    lap_x, lap_y = 3.0, 33.0
    # Laptop base
    _add_box(ren, lap_x, lap_y, 0.65, 30.0, 20.0, 1.1, "#CBD5E1", rot_z=-12.0, specular=0.55)
    # Keyboard dark area
    _add_box(ren, lap_x - 0.5, lap_y - 1.8, 1.22, 25.0, 10.5, 0.1, "#334155", rot_z=-12.0)
    # Laptop screen lid tilted ~105 deg facing front (-Y)
    rad_l = math.radians(-12.0)
    scr_cx = lap_x - 9.2 * math.sin(rad_l)
    scr_cy = lap_y + 9.2 * math.cos(rad_l) + 2.2
    _add_box(ren, scr_cx, scr_cy, 10.5, 30.0, 0.65, 19.5, "#94A3B8", rot_z=-12.0, rot_x=14.0, specular=0.55)
    # Screen display (dark navy dashboard UI)
    _add_box(ren, scr_cx + 0.1 * math.sin(rad_l), scr_cy - 0.42, 10.5, 28.0, 0.12, 17.5, "#0F172A", rot_z=-12.0, rot_x=14.0, specular=0.6)
    # Abstract UI cards on screen
    _add_box(ren, scr_cx - 7.5, scr_cy - 0.6, 13.8, 7.2, 0.1, 4.2, "#38BDF8", rot_z=-12.0, rot_x=14.0)
    _add_box(ren, scr_cx + 0.5, scr_cy - 0.6, 13.8, 7.2, 0.1, 4.2, "#10B981", rot_z=-12.0, rot_x=14.0)
    _add_box(ren, scr_cx + 8.5, scr_cy - 0.6, 13.8, 7.2, 0.1, 4.2, "#F97316", rot_z=-12.0, rot_x=14.0)
    _add_box(ren, scr_cx + 0.5, scr_cy - 0.6, 7.8, 23.0, 0.1, 5.5, "#1E293B", rot_z=-12.0, rot_x=14.0)

    # 8. Textbooks on Belt & inside Bins
    # Book 1: Under S0 camera
    _add_book(ren, X_S0, 0.0, BELT_Z + 0.85, 15.5, 13.5, 1.5, "#2563EB", rot_z=3.0)
    # Book 2: Being deflected by Servo 1 toward Bin 1 (1R)
    _add_book(ren, 50.5, -6.5, BELT_Z + 0.85, 15.5, 13.0, 1.5, "#EA580C", rot_z=-36.0)
    # Book 3: Moving toward PASS end
    _add_book(ren, 89.0, 0.5, BELT_Z + 0.85, 15.5, 13.2, 1.5, "#0284C7", rot_z=-2.0)

    # Books stacked inside Bin 1 (1R)
    _add_book(ren, 55.5, -25.5, 1.5, 15.5, 13.0, 1.5, "#F97316", rot_z=6.0)
    _add_book(ren, 56.2, -25.2, 3.1, 15.2, 12.8, 1.5, "#FB923C", rot_z=-4.0)
    # Books stacked inside Bin 2 (2R)
    _add_book(ren, 85.8, -25.5, 1.5, 15.5, 13.0, 1.5, "#10B981", rot_z=-5.0)
    _add_book(ren, 86.2, -25.3, 3.1, 15.2, 12.8, 1.5, "#34D399", rot_z=3.0)
    # Books stacked inside Bin 3 (PASS)
    _add_book(ren, 114.0, 0.0, 1.5, 15.5, 13.2, 1.5, "#0EA5E9", rot_z=2.0)

    return {
        "camera_s0": (X_S0, 0.0, BELT_Z + gantry_h - 2.6),
        "ir_s0": (X_S0, rail_y_back - 2.4, BELT_Z + 15.0),
        "servo_1": (X_S1, ARM_PIVOT_Y, BELT_Z + 1.0),
        "arm_1": (X_S1 + 7.5, 0.0, BELT_Z + 1.0),
        "servo_2": (X_S2, ARM_PIVOT_Y, BELT_Z + 1.0),
        "arm_2": (X_S2 + 4.0, 0.0, BELT_Z + 1.0),
        "bin_1r": (56.0, -34.0, 6.5),
        "bin_2r": (86.0, -34.0, 6.5),
        "bin_pass": (122.0, -8.0, 6.5),
        "enclosure": (enc_x, enc_y, enc_z + 2.8),
        "laptop": (lap_x, lap_y, 16.0),
        "belt_motor": (0.0, 16.0, BELT_Z - ROLLER_R),
    }


def render_vtk_scene() -> dict[str, tuple[float, float]]:
    """Render 3D scene offscreen via VTK, save supersampled clean PNG, return 2D display coords."""
    ren = vtk.vtkRenderer()
    ren.SetBackground(0.975, 0.982, 0.992)
    ren.SetBackground2(0.915, 0.940, 0.968)
    ren.GradientBackgroundOn()

    anchors_3d = build_scene(ren)

    # 3-point studio lighting
    ren.RemoveAllLights()
    key_light = vtk.vtkLight()
    key_light.SetPosition(35, -90, 125)
    key_light.SetFocalPoint(55, 0, 10)
    key_light.SetIntensity(0.95)
    key_light.SetColor(1.0, 0.99, 0.97)
    ren.AddLight(key_light)

    fill_light = vtk.vtkLight()
    fill_light.SetPosition(-60, 70, 85)
    fill_light.SetFocalPoint(55, 0, 10)
    fill_light.SetIntensity(0.55)
    fill_light.SetColor(0.92, 0.96, 1.0)
    ren.AddLight(fill_light)

    rim_light = vtk.vtkLight()
    rim_light.SetPosition(130, 80, 95)
    rim_light.SetFocalPoint(55, 0, 10)
    rim_light.SetIntensity(0.45)
    ren.AddLight(rim_light)

    # 3/4 isometric-perspective camera
    cam = ren.GetActiveCamera()
    cam.SetFocalPoint(58.0, 0.0, 11.0)
    cam.SetPosition(28.0, -118.0, 76.0)
    cam.SetViewUp(0.0, 0.0, 1.0)
    cam.SetViewAngle(34.0)
    ren.ResetCameraClippingRange()

    win = vtk.vtkRenderWindow()
    win.SetOffScreenRendering(1)
    win.AddRenderer(ren)
    win.SetSize(RENDER_W, RENDER_H)
    win.SetMultiSamples(8)
    win.Render()

    # Project 3D anchors to normalized [0..1] display coordinates (origin bottom-left -> top-left)
    anchors_2d: dict[str, tuple[float, float]] = {}
    for name, (wx, wy, wz) in anchors_3d.items():
        ren.SetWorldPoint(wx, wy, wz, 1.0)
        ren.WorldToDisplay()
        dx, dy, _ = ren.GetDisplayPoint()
        anchors_2d[name] = (dx / RENDER_W, 1.0 - dy / RENDER_H)

    w2i = vtk.vtkWindowToImageFilter()
    w2i.SetInput(win)
    w2i.SetInputBufferTypeToRGB()
    w2i.ReadFrontBufferOff()
    w2i.Update()

    vtk_img = w2i.GetOutput()
    dims = vtk_img.GetDimensions()
    arr = np.frombuffer(vtk_img.GetPointData().GetScalars(), dtype=np.uint8)
    arr = arr.reshape((dims[1], dims[0], 3))
    arr = np.flipud(arr)

    pil_img = Image.fromarray(arr).resize((FINAL_W, FINAL_H), Image.Resampling.LANCZOS)
    pil_img.save(CLEAN_PNG, dpi=(300, 300))
    return anchors_2d


def create_annotated_image(anchors_2d: dict[str, tuple[float, float]]) -> None:
    """Overlay crisp Vietnamese engineering callouts and dimensions on the clean 3D render."""
    plt.rcParams["font.family"] = "sans-serif"
    plt.rcParams["font.sans-serif"] = ["Segoe UI", "Arial", "DejaVu Sans"]

    img = plt.imread(CLEAN_PNG)
    fig, ax = plt.subplots(figsize=(16, 9), dpi=200)
    ax.imshow(img, extent=[0, 1, 1, 0], aspect="auto")
    ax.set_xlim(0, 1)
    ax.set_ylim(1, 0)
    ax.axis("off")
    plt.subplots_adjust(left=0, right=1, top=1, bottom=0)

    # Header banner
    ax.text(0.5, 0.042, "MÔ HÌNH MÔ PHỎNG 3D — HỆ THỐNG BĂNG TẢI PHÂN LOẠI SÁCH AI (PROTOTYPE)",
            ha="center", va="center", fontsize=15.5, fontweight="bold", color="#0F172A",
            bbox=dict(boxstyle="round,pad=0.35", fc="white", ec="#CBD5E1", alpha=0.92))
    ax.text(0.5, 0.082, "Kích thước mô hình: 98,5 × 20,0 cm (20 + 20 + 30,5 + 28 cm) • ESP32-S3 N16R8 + EasyOCR & Gemini Vision",
            ha="center", va="center", fontsize=10.2, color="#334155",
            bbox=dict(boxstyle="round,pad=0.22", fc="#F8FAFC", ec="none", alpha=0.88))

    def callout(key: str, text_xy: tuple[float, float], label: str,
                color: str = "#1E293B", fc: str = "#FFFFFF", ha: str = "center") -> None:
        tx, ty = anchors_2d[key]
        lx, ly = text_xy
        ax.annotate(
            label,
            xy=(tx, ty), xytext=(lx, ly),
            ha=ha, va="center", fontsize=9.2, fontweight="bold", color=color,
            bbox=dict(boxstyle="round,pad=0.32", fc=fc, ec=color, lw=1.3, alpha=0.95),
            arrowprops=dict(arrowstyle="-|>,head_length=0.5,head_width=0.3",
                            color=color, lw=1.4, shrinkA=2, shrinkB=4),
            zorder=10
        )

    callout("laptop", (0.14, 0.22), "Laptop Điều khiển & Dashboard\n(AI Hybrid • Web cổng 8080)", "#312E81", "#EEF2FF")
    callout("camera_s0", (0.37, 0.16), "Trạm quét S0 (X = 20 cm)\nCamera điện thoại + Khung 2020", "#0369A1", "#F0F9FF")
    callout("enclosure", (0.58, 0.16), "Hộp mạch điều khiển\nESP32-S3 • BTS7960 • XL4015", "#1E293B", "#F8FAFC")
    callout("servo_1", (0.45, 0.27), "Servo 1 (GPIO 11) + IR S1\nX = 40 cm • Tay gạt 26 cm", "#C2410C", "#FFF7ED")
    callout("servo_2", (0.76, 0.24), "Servo 2 (GPIO 9) + IR S2\nX = 70,5 cm • Tay gạt 26 cm", "#047857", "#ECFDF5")
    callout("belt_motor", (0.11, 0.62), "Động cơ GB37 (200 rpm)\nLô kéo Ø30 mm", "#334155", "#F8FAFC")
    callout("bin_1r", (0.48, 0.91), "Ngăn 1 (1R)", "#C2410C", "#FFF7ED")
    callout("bin_2r", (0.74, 0.91), "Ngăn 2 (2R)", "#047857", "#ECFDF5")
    callout("bin_pass", (0.88, 0.42), "Ngăn 3 (PASS)\nĐi thẳng cuối băng", "#0369A1", "#F0F9FF")

    # Footer note
    ax.text(0.015, 0.975,
            "Ghi chú: Hình ảnh dựng 3D mô phỏng theo thông số thiết kế tại BAO_CAO_DU_AN_NHAP.md và sơ đồ bố trí.",
            ha="left", va="center", fontsize=8.3, color="#475569", style="italic")

    fig.savefig(ANNOTATED_PNG, dpi=200)
    plt.close(fig)


if __name__ == "__main__":
    anchors = render_vtk_scene()
    create_annotated_image(anchors)
    print(f"Saved clean 3D render: {CLEAN_PNG}")
    print(f"Saved annotated 3D render: {ANNOTATED_PNG}")
