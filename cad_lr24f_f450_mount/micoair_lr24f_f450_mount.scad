// Parametric OpenSCAD model: MicoAir LR24-F Parallel Clamp Mount for F450 Tall Landing Gear
// All parts print flat on Z=0 with zero support structures required.
// Coordinates: X = lateral width, Y = longitudinal along F450 leg, Z = build height.

/* [Display Mode] */
part = "plate"; // ["plate", "base", "clamp_cap", "shims", "assembly"]

/* [MicoAir LR24-F Verified Casing Dimensions (mm)] */
lr_len = 34.00;         // Plastic shell length (43.4 mm total incl. SMA)
lr_waist_w = 20.15;     // Narrow waist width
lr_boss_w = 25.85;      // Width across 4 outer screw bosses
lr_height = 11.00;      // Casing height
lr_waist_half = 4.00;   // Clear symmetric central waist Y in [-4, +4]

/* [Print Fit & Cradle Parameters (mm)] */
fit_xy = 0.45;          // Total waist clearance (20.60 mm inner pocket)
fit_len = 0.60;         // Total length clearance (34.60 mm inner pocket)
fit_boss_w = 0.65;      // Boss pocket clearance (26.50 mm inner pocket)
fit_z = 0.20;           // Snap lip height clearance (11.20 mm)
base_thick = 5.50;
waist_wall_t = 1.60;    // Snap arm wall thickness (low bending strain)
snap_overhang = 0.50;   // Inward snap retention lip per side
boss_wall_t = 1.75;     // Outer body X = +/-15.00 mm
boss_wall_h = 6.50;
end_wall_t = 2.00;
end_wall_h = 6.00;
port_open_w = 13.60;    // Central open cutout for SMA & USB-C/JST-GH

/* [F450 Leg Clamp & Hardware (mm)] */
bolt_x = 15.00;         // M3 bolts at X = +/-15.0 (30.0 mm center-to-center)
bolt_d = 3.40;          // M3 clearance hole
nut_af = 5.65;          // M3 hex nut pocket across-flats
nut_depth = 2.80;
ear_half_y = 6.00;
ear_outer_x = 19.20;

cap_half_y = 12.00;     // 24.0 mm clamp jaw length along leg
cap_floor = 3.50;
cap_wall_h = 3.50;
cap_chan_w = 11.20;     // Bare channel fits up to 11.0 mm width (or use shims)
ziptie_w = 4.60;
ziptie_x_in = 9.70;
ziptie_x_out = 11.60;

$fn = 36;

module rbox2d(w, l, r) {
    offset(r = r) offset(delta = -r) square([w, l], center = true);
}

module hex_pocket(af, h) {
    r_c = (af / 2) / cos(30);
    linear_extrude(height = h)
        polygon([for (k = [0:5]) [r_c * sin(k * 60), r_c * cos(k * 60)]]);
}

module base_mount() {
    waist_in_x = (lr_waist_w + fit_xy) / 2;
    waist_out_x = waist_in_x + waist_wall_t;
    boss_in_x = (lr_boss_w + fit_boss_w) / 2;
    body_out_x = boss_in_x + boss_wall_t;
    end_in_y = (lr_len + fit_len) / 2;
    body_out_y = end_in_y + end_wall_t;

    z_b = base_thick;
    z_clr = z_b + lr_height + fit_z;
    z_peak = z_clr + snap_overhang;
    z_fb = z_clr + 0.50;
    z_ft = z_fb + 0.80;
    z_top = z_ft + 0.40;
    x_lip = waist_in_x - snap_overhang;
    x_fl = waist_out_x + 0.80;

    difference() {
        union() {
            // Base plate + bolt ears
            linear_extrude(height = base_thick)
                union() {
                    rbox2d(body_out_x * 2, body_out_y * 2, 2.5);
                    rbox2d(ear_outer_x * 2, ear_half_y * 2, 4.0);
                    for (sx = [-1, 1])
                        polygon([[sx*(ear_outer_x-2.5), 0], [sx*body_out_x, 10.2], [sx*body_out_x, -10.2]]);
                }

            // Symmetric central waist snap arms (7.10 mm with 0.50 mm strain-relief slit)
            for (sx = [-1, 1]) {
                translate([0, 7.10 / 2, 0])
                    rotate([90, 0, 0])
                        linear_extrude(height = 7.10)
                            polygon([
                                [sx*waist_in_x, z_b], [sx*waist_out_x, z_b],
                                [sx*waist_out_x, z_fb], [sx*x_fl, z_ft],
                                [sx*x_fl, z_top], [sx*(x_lip + 0.80), z_top],
                                [sx*x_lip, z_peak], [sx*waist_in_x, z_clr]
                            ]);
            }

            // Axial stop shoulders (|Y| in [4.05, 4.95])
            for (sy = [-1, 1], sx = [-1, 1]) {
                translate([sx * (10.50 + body_out_x) / 2, sy * 4.50, z_b + 3.00])
                    cube([body_out_x - 10.50, 0.90, 6.00], center = true);
            }

            // Boss pocket side walls
            for (sy = [-1, 1], sx = [-1, 1]) {
                translate([sx * (boss_in_x + body_out_x) / 2, sy * (4.95 + end_in_y) / 2, z_b + boss_wall_h / 2])
                    cube([boss_wall_t, end_in_y - 4.95, boss_wall_h], center = true);
            }

            // Rounded corner end stops (central 13.6 mm open for SMA & USB-C/JST-GH)
            for (sy = [-1, 1]) {
                translate([0, 0, z_b])
                    linear_extrude(height = end_wall_h)
                        difference() {
                            intersection() {
                                rbox2d(body_out_x * 2, body_out_y * 2, 2.5);
                                translate([0, sy * (end_in_y + body_out_y + 0.5) / 2])
                                    square([body_out_x * 2 + 1, end_wall_t + 0.5], center = true);
                            }
                            square([port_open_w, body_out_y * 2 + 2], center = true);
                        }
            }
        }

        // M3 bolt holes, top hex nut pockets, zip-tie tunnel & drop chutes
        for (sx = [-1, 1]) {
            translate([sx * bolt_x, 0, -0.5]) cylinder(d = bolt_d, h = base_thick + 1);
            translate([sx * bolt_x, 0, base_thick - nut_depth]) hex_pocket(nut_af, nut_depth + 0.5);
            translate([sx * (ziptie_x_in + ziptie_x_out) / 2, 0, 2.1])
                cube([ziptie_x_out - ziptie_x_in, ziptie_w, 5.2], center = true);
        }
        translate([0, 0, 3.80]) cube([ziptie_x_out * 2, ziptie_w, 1.80], center = true);

        // Air-cooling belly pockets
        for (sy = [-1, 1]) {
            translate([0, sy * 10.0, 3.60])
                linear_extrude(height = base_thick - 3.10)
                    rbox2d(13.0, 9.0, 1.5);
        }

        // Bottom leg anti-slip grooves (Z=0)
        for (gy = [-10.0 : 2.5 : 10.0]) {
            translate([0, gy, 0.075]) cube([11.6, 0.80, 0.55], center = true);
        }
    }
}

module clamp_cap() {
    total_h = cap_floor + cap_wall_h;
    difference() {
        linear_extrude(height = total_h)
            union() {
                rbox2d(17.6, cap_half_y * 2, 2.0);
                rbox2d(ear_outer_x * 2, ear_half_y * 2, 4.0);
                for (sx = [-1, 1])
                    polygon([[sx*16.0, 0], [sx*8.5, 10.5], [sx*8.5, -10.5]]);
            }

        // Leg channel
        translate([0, 0, cap_floor + (cap_wall_h + 1) / 2])
            cube([cap_chan_w, cap_half_y * 2 + 2, cap_wall_h + 1], center = true);

        // Anti-slip grooves on channel floor
        for (gy = [-10.0 : 2.5 : 10.0]) {
            translate([0, gy, cap_floor - 0.075])
                cube([cap_chan_w, 0.80, 0.55], center = true);
        }

        // Bolt holes + zip-tie through-slots
        for (sx = [-1, 1]) {
            translate([sx * bolt_x, 0, -0.5]) cylinder(d = bolt_d, h = total_h + 1);
            translate([sx * (ziptie_x_in + ziptie_x_out) / 2, 0, total_h / 2])
                cube([ziptie_x_out - ziptie_x_in, ziptie_w, total_h + 1], center = true);
        }
    }
}

module sizing_shim(inner_w = 9.40) {
    outer_w = cap_chan_w - 0.20;
    shim_h = 3.30;
    floor_t = 0.80;
    len = cap_half_y * 2;
    difference() {
        union() {
            translate([0, 0, shim_h / 2]) cube([outer_w, len, shim_h], center = true);
            for (sy = [-1, 1])
                translate([0, sy * (len / 2 + 0.4), floor_t / 2])
                    cube([outer_w + 1.8, 0.8, floor_t], center = true);
        }
        translate([0, 0, floor_t + (shim_h + 1) / 2])
            cube([inner_w, len + 2, shim_h + 1], center = true);
    }
}

if (part == "base") {
    base_mount();
} else if (part == "clamp_cap") {
    clamp_cap();
} else if (part == "shims") {
    translate([-8, 0, 0]) sizing_shim(9.40);
    translate([8, 0, 0]) sizing_shim(8.00);
} else if (part == "assembly") {
    base_mount();
    %translate([0, 0, -5.2]) cube([8.8, 60, 5.2], center = true); // Example F450 leg
    translate([0, 0, -5.2 - cap_floor]) rotate([0, 180, 0]) clamp_cap();
    %translate([0, 0, base_thick + lr_height / 2]) cube([lr_waist_w, lr_len, lr_height], center = true);
} else {
    translate([-22, 0, 0]) base_mount();
    translate([22, 0, 0]) clamp_cap();
    translate([50, 0, 0]) sizing_shim(9.40);
    translate([65, 0, 0]) sizing_shim(8.00);
}
