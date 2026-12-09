// Parametric Omron E3Z-LS61 -> E18-D80NK 45-deg Bracket Mount
// Unit: mm | Support-free FDM print (Z=0 flat on print bed)
// Sensor flipped 180 deg around Z: cable exits cleanly at +Y (top), away from base M3 bolts & conveyor.
$fn = 48;

base_w = 20.90;
base_h = 41.50;
base_t = 4.50;
base_hole_half_x = 7.50; // 15.0 mm pitch
base_hole_y = 4.00;
base_hole_d = 3.30;

sensor_y0 = 10.50;
sensor_h = 31.00;
sensor_hole_pitch = 25.40;

bottom_lip_x0 = -3.50;
bottom_lip_y0 = 8.50;
bottom_lip_z1 = 16.00;

wall_x0 = 5.55;
wall_t = 4.30;
wall_z1 = 22.00;
slot_z = 9.00;
slot_z_half = 1.20;
slot_d = 3.30;

module slot_x(y_pos) {
    hull() {
        translate([wall_x0 - 1, y_pos, slot_z - slot_z_half]) rotate([0, 90, 0]) cylinder(h=wall_t + 2, d=slot_d);
        translate([wall_x0 - 1, y_pos, slot_z + slot_z_half]) rotate([0, 90, 0]) cylinder(h=wall_t + 2, d=slot_d);
    }
}

difference() {
    union() {
        // Base plate
        translate([-base_w/2, 0, 0]) cube([base_w, base_h, base_t]);
        // Side mounting wall for Omron E3Z-LS61 (cable exits at +Y top)
        translate([wall_x0, bottom_lip_y0, base_t - 0.5]) cube([wall_t, base_h - bottom_lip_y0, wall_z1 - base_t + 0.5]);
        // Bottom alignment stop lip & stiffening rib (clears M3 bolt heads)
        translate([bottom_lip_x0, bottom_lip_y0, base_t - 0.5]) cube([wall_x0 + wall_t - bottom_lip_x0, sensor_y0 - bottom_lip_y0, bottom_lip_z1 - base_t + 0.5]);
    }
    // 2x M3 base holes (+/-7.5 mm)
    translate([-base_hole_half_x, base_hole_y, -1]) cylinder(h=base_t + 2, d=base_hole_d);
    translate([+base_hole_half_x, base_hole_y, -1]) cylinder(h=base_t + 2, d=base_hole_d);
    // Rear access window for E3Z LED & trimmer screw
    translate([-4.5, 13.0, -1]) cube([9.0, 25.5, base_t + 2]);
    // 2x M3 sensor mounting slots (25.4 mm pitch)
    slot_x(sensor_y0 + sensor_h/2 - sensor_hole_pitch/2);
    slot_x(sensor_y0 + sensor_h/2 + sensor_hole_pitch/2);
}
