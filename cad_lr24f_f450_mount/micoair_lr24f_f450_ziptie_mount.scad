// Parametric OpenSCAD model V3: 100% Zero-Overhang, Zero-Tunnel Open-Channel
// Zip-Tie / Electrical-Tape Mount for MicoAir LR24-F on 16-21 mm Wide F450 Leg.
// Zero downward-facing overhangs above Z=0 -> ZERO support material even with Auto-Supports ON!

/* [Display Mode] */
mode = "print"; // ["print", "assembly"]

/* [MicoAir LR24-F Verified Casing Dimensions (mm)] */
lr_len = 34.00;         // Plastic shell length (43.4 mm total incl. SMA)
lr_waist_w = 20.00;     // Official drawing waist width
lr_boss_w = 25.85;      // Width across 4 outer bosses
lr_height = 11.00;

/* [1-Piece Open-Base Geometry (mm)] */
body_out_x = 14.70;     // 29.40 mm wide (accepts 8-26 mm leg widths flush!)
body_out_y = 19.20;     // 38.40 mm long
corner_r = 2.50;
skin_thick = 1.60;      // Continuous solid base under open strap channels (Z = 0..1.60)
base_thick = 3.40;      // Cradle floor height (Z = 3.40; 1.80 mm channel recess)

/* [Open-Top Leg Strap Channels (mm)] */
chan_w = 5.00;          // Y in [+/-8.00, +/-13.00], OPEN TO SKY (no roof!)
leg_chan_y = 10.50;

/* [Top Cradle & Strap Guides (mm)] */
waist_in_x = 10.30;     // 20.60 mm cavity
waist_wall_t = 2.20;    // Vertical 90-deg walls (zero overhangs)
waist_wall_h = 9.00;    // Z = 3.40 .. 12.40 mm
waist_half_y = 3.70;
strap_notch_w = 5.00;   // Open-top center waist strap seat
strap_notch_d = 1.00;
boss_in_x = 13.25;
boss_wall_h = 6.00;     // Z = 3.40 .. 9.40 mm
end_in_y = 17.30;
port_open_w = 13.60;    // Open ends for SMA & USB-C/GH1.25-4P

$fn = 36;

module rbox2d(w, l, r) {
    offset(r = r) offset(delta = -r) square([w, l], center = true);
}

module ziptie_mount_v3() {
    z_b = base_thick;
    z_top = z_b + waist_wall_h;
    x_in = waist_in_x;
    x_out = x_in + waist_wall_t;

    difference() {
        intersection() {
            linear_extrude(height = z_top + 6)
                rbox2d(body_out_x * 2, body_out_y * 2, corner_r);
            union() {
                // 1. Solid open flat base deck
                linear_extrude(height = base_thick)
                    rbox2d(body_out_x * 2, body_out_y * 2, corner_r);

                // 2. Vertical waist guide walls (zero overhangs)
                for (sx = [-1, 1]) {
                    translate([sx * (x_in + x_out) / 2, 0, z_b - 0.25 + (waist_wall_h + 0.50) / 2])
                        cube([waist_wall_t, waist_half_y * 2, waist_wall_h + 0.50], center = true);
                }

                // 3. Axial boss stops & boss pocket walls
                for (sy = [-1, 1], sx = [-1, 1]) {
                    translate([sx * (10.50 + body_out_x) / 2, sy * 4.525, z_b - 0.25 + (boss_wall_h + 0.50) / 2])
                        cube([body_out_x - 10.50, 0.85, boss_wall_h + 0.50], center = true);
                    translate([sx * (boss_in_x + body_out_x) / 2, sy * (4.95 + end_in_y) / 2, z_b - 0.25 + (boss_wall_h + 0.50) / 2])
                        cube([body_out_x - boss_in_x, end_in_y - 4.95, boss_wall_h + 0.50], center = true);
                }

                // 4. Rounded corner end stops (central 13.6 mm open for ports & SMA)
                for (sy = [-1, 1]) {
                    translate([0, 0, z_b - 0.50])
                        linear_extrude(height = boss_wall_h + 0.50)
                            difference() {
                                intersection() {
                                    rbox2d(body_out_x * 2, body_out_y * 2, corner_r);
                                    translate([0, sy * (end_in_y + body_out_y + 0.5) / 2])
                                        square([body_out_x * 2 + 1, body_out_y - end_in_y + 0.5], center = true);
                                }
                                square([port_open_w, body_out_y * 2 + 2], center = true);
                            }
                }
            }
        }

        // Open-top leg strap channels at Y = +/-10.50 mm (cut all the way up -> ZERO bridges!)
        for (ty = [-leg_chan_y, leg_chan_y]) {
            translate([0, ty, skin_thick + (z_top + 6 - skin_thick) / 2])
                cube([body_out_x * 2 + 2, chan_w, z_top + 6 - skin_thick], center = true);
        }

        // Open-top waist strap seat notch at Y = 0
        translate([0, 0, z_top - strap_notch_d + 5])
            cube([x_out * 2 + 1, strap_notch_w, 10], center = true);
    }
}

if (mode == "assembly") {
    ziptie_mount_v3();
    %translate([0, 0, -2.6]) cube([18.5, 56, 5.2], center = true);
    %translate([0, 0, base_thick + lr_height / 2]) cube([lr_waist_w, lr_len, lr_height], center = true);
} else {
    ziptie_mount_v3();
}
