#pragma once
#include <Arduino.h>

// ---------- CẤU HÌNH CHÂN PHẦN CỨNG ESP32-S3 (GPIO PINS) ----------
const int PIN_SERVO1        = 11;  // Servo 1 (Gạt Ngăn 1 - 1R)
const int PIN_SERVO2        = 9;   // Servo 2 (Gạt Ngăn 2 - 2R)
const int PIN_SERVO_DOOR    = 10;  // Servo 3 (Đóng/Mở cửa trước)
const int PIN_BUZZER        = 12;  // Còi báo Buzzer
const int PIN_ESTOP         = 13;  // Nút dừng khẩn cấp phần cứng (INPUT_PULLUP, nhấn nối GND = LOW)

// Thông số LEDC phần cứng ESP32 Core 3.x (Độc lập từng chân)
const uint32_t SERVO_FREQ    = 50;     // 50Hz (chu kỳ 20ms)
const uint8_t  SERVO_RES     = 14;     // 14-bit (0 - 16383)
const uint32_t SERVO_MIN_US  = 544;    // Xung tại 0 độ
const uint32_t SERVO_MAX_US  = 2400;   // Xung tại 180 độ

inline uint32_t angleToDuty(int angle) {
  angle = constrain(angle, 0, 180);
  uint32_t pulseUs = SERVO_MIN_US + ((uint32_t)(SERVO_MAX_US - SERVO_MIN_US) * angle) / 180;
  return (pulseUs * 16384UL) / 20000UL;
}

// Driver BTS7960
const int PIN_BTS_LPWM      = 3;
const int PIN_BTS_RPWM      = 8;

// 3 Cảm biến IR / Omron E3Z-LS61
const int PIN_SENSOR_TR1    = 18;  // Trạm 1: Sách đến camera
const int PIN_SENSOR_1R     = 17;  // Ngăn 1: Sách đến vị trí tay gạt 1
const int PIN_SENSOR_2R     = 15;  // Ngăn 2: Sách đến vị trí tay gạt 2

// ---------- MODULE RFID MFRC522 (SPI - CHỈ CẤP NGUỒN 3.3V, TUYỆT ĐỐI KHÔNG CẤP 5V) ----------
#define ENABLE_RFID_MFRC522 0
const int PIN_RFID_SS       = 1;   // SDA / CS
const int PIN_RFID_SCK      = 2;
const int PIN_RFID_MOSI     = 42;
const int PIN_RFID_MISO     = 41;
const int PIN_RFID_RST      = 40;
