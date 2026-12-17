/*
 * =========================================================================================
 * BĂNG TẢI PHÂN LOẠI SÁCH 2-SERVO • ESP32-S3 FIRMWARE V2.8.1 (ORDER-FIFO S1->S2 + NVS)
 * Sơ đồ chân chuẩn xác:
 * =========================================================================================
 * - Servo 1 (Ngăn 1 [1R]):          GPIO 11 (PWM LEDC)
 * - Servo 2 (Ngăn 2 [2R]):          GPIO 9  (PWM LEDC)
 * - Còi báo (Buzzer):               GPIO 12 (Tone 2500Hz)
 * - Driver Động cơ BTS7960:
 *     + Chân LPWM:                  GPIO 3  (PWM chiều nghịch / dừng)
 *     + Chân RPWM:                  GPIO 8  (PWM chiều thuận / chạy tới)
 * - Cảm biến 1 (Trạm 1 Quét Sách):  GPIO 18 (IR Sensor)
 * - Cảm biến 2 (Trước Ngăn 1 [1R]): GPIO 17 (IR Sensor)
 * - Cảm biến 3 (Trước Ngăn 2 [2R]): GPIO 15 (IR Sensor)
 *
 * Nâng cấp V2.2:
 *   1. Hàng đợi FIFO bảo toàn thứ tự qua từng trạm (station1Queue -> station2Queue) -> Mọi cuốn
 *      sách (1R/2R/PASS) đều giữ đúng thứ tự vật lý qua Cảm biến 17 trước khi chuyển sang
 *      Cảm biến 15, triệt tiêu hoàn toàn tình trạng sách đi thẳng cướp lệnh gạt của sách sau.
 *   2. Bộ lọc chống nhiễu (Debounce 25ms) + bắt sườn lên (Rising Edge) + khóa mù sau gạt/qua trạm,
 *      chống nhiễu EMI từ động cơ BTS7960, tay gạt Servo và bìa bóng.
 *   3. Lưu cấu hình vĩnh viễn vào bộ nhớ Flash (Preferences NVS): góc Servo, cực tính
 *      cảm biến, tốc độ băng tải, thời gian giữ tay gạt -> Mất điện không bị lệch góc 0°.
 * Nâng cấp V2.7.0 (từ V2.6.6 — OCR II): Tích hợp đầu đọc RFID MFRC522 (SPI, non-blocking)
 *   và hỗ trợ chỉnh Debounce / Preset cảm biến Omron E3Z-LS61 (lưu NVS Flash).
 * =========================================================================================
 */

#include <Arduino.h>
#include <Preferences.h>
#include "hw_pins.h"
#if ENABLE_RFID_MFRC522
#include <SPI.h>
#include <MFRC522.h>
#endif

Preferences prefs;

#if ENABLE_RFID_MFRC522
MFRC522 rfidReader(PIN_RFID_SS, PIN_RFID_RST);
bool rfidReady = false;
uint8_t rfidVersion = 0;
bool rfidEnabled = true;
unsigned long rfidCooldownMs = 1500;
const unsigned long RFID_POLL_INTERVAL_MS = 60;
unsigned long lastRfidPollMs = 0;
unsigned long lastRfidReadMs = 0;
String lastRfidUid = "";
#endif

// ---------- 1. CẤU HÌNH CHÂN PHẦN CỨNG (Định nghĩa trong hw_pins.h) ----------
bool s1Attached = false;
bool s2Attached = false;
bool doorAttached = false;

// Cấu hình được lưu NVS Flash (giá trị mặc định khớp config.json thực tế)
bool sensorActiveLow        = false;
bool conveyorActiveLow      = false;
int SERVO1_CLOSE_ANGLE      = 25;
int SERVO1_OPEN_ANGLE       = 125;
int SERVO2_CLOSE_ANGLE      = 20;
int SERVO2_OPEN_ANGLE       = 85;
int DOOR_CLOSE_ANGLE        = 0;
int DOOR_OPEN_ANGLE         = 90;
bool doorIsOpen             = false;
unsigned long doorDetachTime = 0;
unsigned long doorAutoCloseAt = 0;
unsigned long sweepHoldMs   = 380;
int conveyorSpeed           = 68;
bool autoRelaxServos        = false;
unsigned long relaxDelayMs  = 400;
unsigned long fifoTimeout1Ms = 30000; // Quá hạn bảo vệ hàng đợi Ngăn 1 (30s cho tốc độ chậm PWM 55)
unsigned long fifoTimeout2Ms = 35000; // Quá hạn bảo vệ hàng đợi Ngăn 2 (35s qua trạm CB17 -> CB15)
unsigned long rejectRevMs    = 3000;  // Thời gian đảo ngược băng tải loại bỏ vật không phải sách (ms)
unsigned long s1DelayMs      = 0;     // Độ trễ từ lúc CB17 phát hiện sách tới khi Servo 1 gạt (ms)
unsigned long s2DelayMs      = 0;     // Độ trễ từ lúc CB15 phát hiện sách tới khi Servo 2 gạt (ms)

const unsigned long SENSOR_JAM_MS          = 6500;  // Cảnh báo kẹt sách nếu cảm biến bị che liên tục > 6.5s (tránh báo giả khi sách PASS chậm)
const unsigned long JAM_WARN_COOL_MS       = 3000;  // Chống spam cảnh báo kẹt cảm biến
const unsigned long TR1_REARM_CLEAR_MS     = 90;    // Trạm 1 phải trống liên tục 90ms (bám sườn xuống) mới nạp cuốn kế tiếp (~5cm khe hở)
const unsigned long TR1_MIN_GAP_MS         = 220;   // Khoảng cách tối thiểu giữa 2 lần kích S (chống dội bìa tối nhưng bắt kịp sách đi sát)
const unsigned long SWEEP_REARM_COOL_MS    = 300;   // Thời gian khóa mù cảm biến sau khi tay gạt thu về
const unsigned long PASS_REARM_COOL_MS     = 550;   // Khóa mù sau khi sách đi thẳng qua cảm biến để tránh bìa bóng kích đúp nhưng không nuốt cuốn kế tiếp
const unsigned long S_REARM_MIN_EDGE_MS    = 80UL;  // Ngưỡng chống dội cơ khí tối thiểu ngay sau gạt/PASS để vẫn bắt kịp sách đi sát ~80-150ms
const unsigned long S_LATCH_TIMEOUT_MS     = 1600UL; // Thời hạn giữ mỗi sườn lên đã chốt (>= 1500ms) cho tới khi trạm sẵn sàng
const unsigned long REJECT_REARM_COOL_MS   = 2500;  // Khóa mù sau khi đảo ngược xong để vật rơi khỏi Trạm 1 không kích lại "S"
const unsigned long REJECT_CLEAR_DEBOUNCE_MS = 1500; // Chờ cảm biến Trạm 1 trống liên tục 1.5s mới cho phép quét tiếp
const unsigned long REJECT_POST_CLEAR_MS     = 950;   // Chạy lùi thêm 950ms sau khi vật lạ thoát ngược qua CB18 để rơi hẳn khỏi đầu băng tải
const unsigned long REJECT_MAX_SAFETY_MS     = 7500;  // Trần tối đa bảo vệ khi đảo ngược đóng vòng
unsigned long sensorFilterMs             = 25;    // Lọc nhiễu xung điện có thể cấu hình (5..200ms)

unsigned long getEffectiveTr1RearmClearMs() {
  return max(TR1_REARM_CLEAR_MS, (unsigned long)sensorFilterMs * 2UL);
}

unsigned long getEffectiveTr1MinGapMs() {
  return max(TR1_MIN_GAP_MS, (unsigned long)sensorFilterMs * 3UL + 80UL);
}

unsigned long getEffectiveEdgeMinGuardMs() {
  return max(S_REARM_MIN_EDGE_MS, (unsigned long)sensorFilterMs + 55UL);
}

// ---------- 2. BỘ LỌC CHỐNG NHIỄU CẢM BIẾN (DEBOUNCE + RISING EDGE + CHỐNG KẸT) ----------
struct SensorFilter {
  int pin;
  bool stableState;
  bool lastRaw;
  unsigned long lastChangeMs;
  unsigned long blockedAccumMs;
  unsigned long lastJamWarnMs;

  void init(int p) {
    pin = p;
    stableState = false;
    lastRaw = false;
    lastChangeMs = 0;
    blockedAccumMs = 0;
    lastJamWarnMs = 0;
  }

  bool rawActive() const {
    int val = digitalRead(pin);
    return sensorActiveLow ? (val == LOW) : (val == HIGH);
  }

  // Cập nhật liên tục trong loop(), trả về true ĐÚNG 1 LẦN khi có sườn lên hợp lệ (>= SENSOR_FILTER_MS)
  bool updateRisingEdge(unsigned long now) {
    bool raw = rawActive();
    if (raw != lastRaw) {
      lastRaw = raw;
      lastChangeMs = now;
    }
    if ((now - lastChangeMs) >= sensorFilterMs && raw != stableState) {
      stableState = raw;
      if (!stableState) {
        blockedAccumMs = 0;
      }
      if (stableState) {
        return true; // Rising edge xác nhận không phải nhiễu!
      }
    }
    return false;
  }

  // Kiểm tra kẹt sách tại cảm biến (chỉ tích lũy thời gian khi băng tải đang chạy)
  bool checkJam(unsigned long now, unsigned long dtMs, bool running) {
    if (stableState && running) {
      blockedAccumMs += dtMs;
      if (blockedAccumMs >= SENSOR_JAM_MS && (now - lastJamWarnMs) >= JAM_WARN_COOL_MS) {
        lastJamWarnMs = now;
        return true;
      }
    } else if (!stableState) {
      blockedAccumMs = 0;
    }
    return false;
  }
};

SensorFilter sensorTr1;
SensorFilter sensor1R;
SensorFilter sensor2R;

// ---------- 3. HÀNG ĐỢI FIFO BẢO TOÀN THỨ TỰ QUA TỪNG TRẠM (STATION 1 -> STATION 2) ----------
const int MAX_QUEUE = 12;

enum BookTarget : uint8_t {
  TGT_PASS = 0,
  TGT_1R   = 1,
  TGT_2R   = 2
};

// Keep the routing id with the physical book until the sweep ends.
String sweep1Op, sweep2Op;
void reportRoute(const String &op, bool completed) {
  if (!op.length()) return;
  Serial.print(completed ? "OP_DONE:" : "OP_FAIL:");
  Serial.println(op);
}

struct StationQueue {
  String ops[MAX_QUEUE];
  BookTarget targets[MAX_QUEUE];
  unsigned long activeAgeMs[MAX_QUEUE];
  int head = 0;
  int tail = 0;
  int count = 0;

  bool push(BookTarget t, const String &op = "") {
    if (count >= MAX_QUEUE) {
      // Từ chối lệnh mới khi FIFO đầy thay vì âm thầm bỏ cuốn cũ đang ở trên băng tải
      Serial.println("WARN:QUEUE_OVERFLOW");
      Serial.println("ERR:QUEUE_FULL");
      reportRoute(op, false);
      return false;
    }
    ops[tail] = op;
    targets[tail] = t;
    activeAgeMs[tail] = 0;
    tail = (tail + 1) % MAX_QUEUE;
    count++;
    return true;
  }

  bool pop(BookTarget &outTarget) {
    if (count <= 0) return false;
    outTarget = targets[head];
    head = (head + 1) % MAX_QUEUE;
    count--;
    return true;
  }

  // Chỉ tăng tuổi của các cuốn trong hàng đợi khi băng tải ĐANG CHẠY (tạm dừng băng tải không làm hỏng FIFO)
  void tick(unsigned long dtMs, bool running) {
    if (!running || count <= 0) return;
    for (int i = 0; i < count; i++) {
      int idx = (head + i) % MAX_QUEUE;
      activeAgeMs[idx] += dtMs;
    }
  }

  unsigned long peekAge() const {
    if (count <= 0) return 0;
    return activeAgeMs[head];
  }

  int countTarget(BookTarget t) const {
    int total = 0;
    for (int i = 0; i < count; i++) {
      int idx = (head + i) % MAX_QUEUE;
      if (targets[idx] == t) total++;
    }
    return total;
  }

  void clear() {
    head = 0;
    tail = 0;
    count = 0;
  }
};

StationQueue station1Queue;
StationQueue station2Queue;

int pendingCount1R() {
  return station1Queue.countTarget(TGT_1R);
}

int pendingCount2R() {
  return station1Queue.countTarget(TGT_2R) + station2Queue.countTarget(TGT_2R);
}

bool s1Sweeping = false;
unsigned long s1SweepStart = 0;
unsigned long s1LastDoneMs = 0;
unsigned long s1LastPassMs = 0;
bool s1DelayPending = false;
unsigned long s1DelayStart = 0;
bool s2Sweeping = false;
unsigned long s2SweepStart = 0;
unsigned long s2LastDoneMs = 0;
unsigned long s2LastPassMs = 0;
bool s2DelayPending = false;
unsigned long s2DelayStart = 0;

// Chốt sườn lên dạng đếm hàng đợi khi cảm biến kích đúng lúc tay gạt đang bận/khóa mù & bù trễ AI khi sách đã vượt CB17
uint8_t s1LatchedCount = 0;
unsigned long s1LatchedQueueMs[MAX_QUEUE] = {0};
unsigned long s1LastTriggerEdgeMs = 0;
uint8_t s2LatchedCount = 0;
unsigned long s2LatchedQueueMs[MAX_QUEUE] = {0};
unsigned long s2LastTriggerEdgeMs = 0;
int s1UnmatchedPasses = 0;
// Prefix of pending books seen at BOTH sensors, in PC decision order.
int s2UnmatchedPasses = 0;
unsigned long s2EarlyPassMs = 0;
bool hasS2EarlyPass = false;
bool tr1ArmedForNext = true;
unsigned long tr1ClearSinceMs = 0;
int aiPendingCount = 0;
unsigned long aiPendingLastMs = 0;
unsigned long emaPushToS1Ms = 0;
unsigned long emaS1ToS2Ms = 0;
int emaMeasuredSpeed = 0;

void pushEdgeLatch(uint8_t &count, unsigned long queueMs[], int maxCap, unsigned long now) {
  if (maxCap <= 0) return;
  int cap = min((int)MAX_QUEUE, maxCap);
  if ((int)count >= cap) return;
  queueMs[count] = now;
  count++;
}

void popEdgeLatch(uint8_t &count, unsigned long queueMs[]) {
  if (count == 0) return;
  for (uint8_t i = 1; i < count; i++) {
    queueMs[i - 1] = queueMs[i];
  }
  count--;
  queueMs[count] = 0;
}

void clampEdgeLatches(uint8_t &count, unsigned long queueMs[], uint8_t maxCap) {
  uint8_t cap = (maxCap > (uint8_t)MAX_QUEUE) ? (uint8_t)MAX_QUEUE : maxCap;
  while (count > cap) {
    popEdgeLatch(count, queueMs);
  }
}

void expireEdgeLatches(uint8_t &count, unsigned long queueMs[], unsigned long now) {
  while (count > 0 && (now - queueMs[0]) >= S_LATCH_TIMEOUT_MS) {
    popEdgeLatch(count, queueMs);
  }
}

void shiftEdgeLatchesOnResume(uint8_t count, unsigned long queueMs[], unsigned long pausedFor, unsigned long now) {
  if (count == 0) return;
  for (uint8_t i = 0; i < count; i++) {
    queueMs[i] += pausedFor;
    if ((long)(queueMs[i] - now) > 0) queueMs[i] = now;
  }
}

uint8_t getS2LatchCap() {
  if (station2Queue.count > 0) {
    return (uint8_t)min(station2Queue.count, MAX_QUEUE);
  }
  if (station1Queue.count > 0 && station1Queue.targets[station1Queue.head] == TGT_2R) {
    return 1;
  }
  return 0;
}

void clearStationEdgeLatches() {
  s1LatchedCount = 0;
  s2LatchedCount = 0;
  s1LastTriggerEdgeMs = 0;
  s2LastTriggerEdgeMs = 0;
  for (int i = 0; i < MAX_QUEUE; i++) {
    s1LatchedQueueMs[i] = 0;
    s2LatchedQueueMs[i] = 0;
  }
}

void updateTransitEma(unsigned long &emaVar, unsigned long sampleMs) {
  if (sampleMs < 300UL || sampleMs > 15000UL) return;
  if (emaMeasuredSpeed > 0 && abs(conveyorSpeed - emaMeasuredSpeed) > 15) {
    emaPushToS1Ms = 0;
    emaS1ToS2Ms = 0;
  }
  emaMeasuredSpeed = conveyorSpeed;
  emaVar = (emaVar == 0) ? sampleMs : ((emaVar * 3UL + sampleMs) / 4UL);
}

void computeRescueWindowMs(unsigned long &minMs, unsigned long &maxMs) {
  unsigned long expectedMs = 0;
  if (emaS1ToS2Ms > 0 && (emaMeasuredSpeed == 0 || abs(conveyorSpeed - emaMeasuredSpeed) <= 15)) {
    unsigned long p2s1 = (emaPushToS1Ms > 0) ? emaPushToS1Ms : (emaS1ToS2Ms / 2UL);
    expectedMs = p2s1 + emaS1ToS2Ms;
  } else {
    unsigned long spd = (conveyorSpeed > 30) ? (unsigned long)conveyorSpeed : 130UL;
    expectedMs = constrain((3000UL * 130UL) / spd, 1500UL, 9000UL);
  }
  minMs = max(1200UL, (expectedMs * 65UL) / 100UL);
  maxMs = min(fifoTimeout1Ms, (expectedMs * 145UL) / 100UL + 800UL);
  if (maxMs < minMs + 500UL) maxMs = minMs + 500UL;
}

void resetSensorLatches(bool clearAiPending = true) {
  clearStationEdgeLatches();
  s1UnmatchedPasses = 0;
  s2UnmatchedPasses = 0;
  s2EarlyPassMs = 0;
  hasS2EarlyPass = false;
  tr1ArmedForNext = true;
  tr1ClearSinceMs = 0;
  if (clearAiPending) {
    aiPendingCount = 0;
    aiPendingLastMs = 0;
  }
}

bool conveyorRunning = false;
bool conveyorForward = true;
bool conveyorPaused = false;
unsigned long conveyorPausedAt = 0;
int currentDriveDir = 0; // 0=dừng, 1=thuận, -1=nghịch
unsigned long lastTr1TriggerTime = 0;
bool hasTr1TriggerTime = false;
unsigned long lastLoopMs = 0;

bool rejectReversing = false;
unsigned long rejectStartMs = 0;
unsigned long rejectDurationMs = 3000;
unsigned long rejectLastDoneMs = 0;
bool rejectPrevRunning = false;
bool rejectPrevForward = true;
bool rejectWaitTr1Clear = false;
unsigned long rejectTr1ClearSince = 0;
bool rejectSawTr1Return = false;
unsigned long rejectTr1GoneSince = 0;

const unsigned long CONV_DIR_DEADTIME_MS = 35;
bool convPendingApply = false;
unsigned long convPendingReadyMs = 0;
int convPendingPwm = 0;
bool convPendingForward = true;

// Điều khiển còi không chặn
unsigned long buzzerOffTime = 0;
int buzzerBeepsRemaining = 0;
int buzzerDurationMs = 80;
unsigned long nextBeepTime = 0;

char inputBuf[128];
size_t inputLen = 0;
bool inputOverflow = false;

// ---------- AN TOÀN: E-STOP CỨNG + WATCHDOG MẤT KẾT NỐI HOST + CHECKSUM ----------
bool safetyStopLatched = false;
String safetyStopReason = "";
unsigned long lastHostCmdMs = 0;
const unsigned long HOST_LINK_TIMEOUT_MS = 5000UL;

// ---------- 4. LƯU / TẢI CẤU HÌNH NVS FLASH ----------
void loadConfigNVS() {
  prefs.begin("booksort", true); // read-only
  SERVO1_CLOSE_ANGLE = constrain(prefs.getInt("s1_c", 25), 0, 180);
  SERVO1_OPEN_ANGLE  = constrain(prefs.getInt("s1_o", 125), 0, 180);
  SERVO2_CLOSE_ANGLE = constrain(prefs.getInt("s2_c", 20), 0, 180);
  SERVO2_OPEN_ANGLE  = constrain(prefs.getInt("s2_o", 85), 0, 180);
  DOOR_CLOSE_ANGLE   = constrain(prefs.getInt("dr_c", 0), 0, 180);
  DOOR_OPEN_ANGLE    = constrain(prefs.getInt("dr_o", 90), 0, 180);
  sensorActiveLow    = prefs.getBool("s_low", false);
  conveyorActiveLow  = prefs.getBool("c_low", false);
  sweepHoldMs        = constrain(prefs.getULong("sw_ms_v2", 380), 150, 5000);
  conveyorSpeed      = constrain(prefs.getInt("c_spd", 68), 0, 255);
  autoRelaxServos    = prefs.getBool("a_rlx", false);
  relaxDelayMs       = constrain(prefs.getULong("r_dly", 400), 100, 3000);
  fifoTimeout1Ms     = constrain(prefs.getULong("fto1_v2", 30000), 5000, 120000);
  fifoTimeout2Ms     = constrain(prefs.getULong("fto2_v2", 35000), 5000, 120000);
  rejectRevMs        = constrain(prefs.getULong("rej_ms", 3000), 800, 10000);
  s1DelayMs          = constrain(prefs.getULong("s1_dly", 0), 0, 2000);
  s2DelayMs          = constrain(prefs.getULong("s2_dly", 0), 0, 2000);
  sensorFilterMs     = constrain(prefs.getULong("s_flt", 25), 5, 200);
#if ENABLE_RFID_MFRC522
  rfidEnabled        = prefs.getBool("rfid_en", true);
  rfidCooldownMs     = constrain(prefs.getULong("rfid_cd", 1500), 300, 10000);
#endif
  prefs.end();
}

void saveConfigNVS() {
  prefs.begin("booksort", false); // read-write
  prefs.putInt("s1_c", SERVO1_CLOSE_ANGLE);
  prefs.putInt("s1_o", SERVO1_OPEN_ANGLE);
  prefs.putInt("s2_c", SERVO2_CLOSE_ANGLE);
  prefs.putInt("s2_o", SERVO2_OPEN_ANGLE);
  prefs.putInt("dr_c", DOOR_CLOSE_ANGLE);
  prefs.putInt("dr_o", DOOR_OPEN_ANGLE);
  prefs.putBool("s_low", sensorActiveLow);
  prefs.putBool("c_low", conveyorActiveLow);
  prefs.putULong("sw_ms_v2", sweepHoldMs);
  prefs.putInt("c_spd", conveyorSpeed);
  prefs.putBool("a_rlx", autoRelaxServos);
  prefs.putULong("r_dly", relaxDelayMs);
  prefs.putULong("fto1_v2", fifoTimeout1Ms);
  prefs.putULong("fto2_v2", fifoTimeout2Ms);
  prefs.putULong("rej_ms", rejectRevMs);
  prefs.putULong("s1_dly", s1DelayMs);
  prefs.putULong("s2_dly", s2DelayMs);
  prefs.putULong("s_flt", sensorFilterMs);
#if ENABLE_RFID_MFRC522
  prefs.putBool("rfid_en", rfidEnabled);
  prefs.putULong("rfid_cd", rfidCooldownMs);
#endif
  prefs.end();
}

// ---------- 5. HÀM ĐIỀU KHIỂN CÒI (BUZZER) ----------
void buzzerPinOn() {
  tone(PIN_BUZZER, 2500);
}

void buzzerPinOff() {
  noTone(PIN_BUZZER);
  pinMode(PIN_BUZZER, OUTPUT);
  digitalWrite(PIN_BUZZER, LOW);
}

void startBeep(int durationMs = 80, int count = 1) {
  buzzerDurationMs = durationMs;
  buzzerPinOn();
  buzzerOffTime = millis() + durationMs;
  buzzerBeepsRemaining = count - 1;
}

void updateBuzzer() {
  unsigned long now = millis();
  if (buzzerOffTime > 0 && (long)(now - buzzerOffTime) >= 0) {
    buzzerPinOff();
    buzzerOffTime = 0;
    if (buzzerBeepsRemaining > 0) {
      nextBeepTime = now + 60;
    }
  }
  if (buzzerBeepsRemaining > 0 && nextBeepTime > 0 && (long)(now - nextBeepTime) >= 0) {
    nextBeepTime = 0;
    startBeep(buzzerDurationMs, buzzerBeepsRemaining);
  }
}

// ---------- 6. HÀM ĐIỀU KHIỂN SERVO & BTS7960 ----------
unsigned long s1DetachTime = 0;
unsigned long s2DetachTime = 0;

void relaxServo1() {
  s1DetachTime = 0;
  if (s1Attached) {
    ledcDetach(PIN_SERVO1);
    pinMode(PIN_SERVO1, OUTPUT);
    digitalWrite(PIN_SERVO1, LOW);
    s1Attached = false;
  }
}

void relaxServo2() {
  s2DetachTime = 0;
  if (s2Attached) {
    ledcDetach(PIN_SERVO2);
    pinMode(PIN_SERVO2, OUTPUT);
    digitalWrite(PIN_SERVO2, LOW);
    s2Attached = false;
  }
}

void setServo1Angle(int angle) {
  angle = constrain(angle, 0, 180);
  if (!s1Attached) {
    ledcAttach(PIN_SERVO1, SERVO_FREQ, SERVO_RES);
    s1Attached = true;
  }
  ledcWrite(PIN_SERVO1, angleToDuty(angle));
  s1DetachTime = autoRelaxServos ? (millis() + relaxDelayMs) : 0;
}

void setServo2Angle(int angle) {
  angle = constrain(angle, 0, 180);
  if (!s2Attached) {
    ledcAttach(PIN_SERVO2, SERVO_FREQ, SERVO_RES);
    s2Attached = true;
  }
  ledcWrite(PIN_SERVO2, angleToDuty(angle));
  s2DetachTime = autoRelaxServos ? (millis() + relaxDelayMs) : 0;
}

void relaxDoorServo() {
  doorDetachTime = 0;
  if (doorAttached) {
    ledcDetach(PIN_SERVO_DOOR);
    pinMode(PIN_SERVO_DOOR, OUTPUT);
    digitalWrite(PIN_SERVO_DOOR, LOW);
    doorAttached = false;
  }
}

void setDoorServoAngle(int angle) {
  angle = constrain(angle, 0, 180);
  if (!doorAttached) {
    ledcAttach(PIN_SERVO_DOOR, SERVO_FREQ, SERVO_RES);
    doorAttached = true;
  }
  ledcWrite(PIN_SERVO_DOOR, angleToDuty(angle));
  doorDetachTime = autoRelaxServos ? (millis() + relaxDelayMs) : 0;
}

void openFrontDoor(unsigned long autoCloseMs = 0) {
  setDoorServoAngle(DOOR_OPEN_ANGLE);
  doorIsOpen = true;
  doorAutoCloseAt = (autoCloseMs > 0) ? (millis() + autoCloseMs) : 0;
  startBeep(70, 1);
  Serial.println("DOOR:OPEN");
}

void closeFrontDoor() {
  setDoorServoAngle(DOOR_CLOSE_ANGLE);
  doorIsOpen = false;
  doorAutoCloseAt = 0;
  startBeep(50, 1);
  Serial.println("DOOR:CLOSED");
}

void startServo1SweepNow(unsigned long now) {
  setServo1Angle(SERVO1_OPEN_ANGLE);
  s1Sweeping = true;
  s1SweepStart = now;
  startBeep(80, 1);
  Serial.println("SWEEP_1R");
}

void startServo2SweepNow(unsigned long now) {
  setServo2Angle(SERVO2_OPEN_ANGLE);
  s2Sweeping = true;
  s2SweepStart = now;
  startBeep(80, 2);
  Serial.println("SWEEP_2R");
}

void updateServos() {
  unsigned long now = millis();
  if (s1DetachTime > 0 && (long)(now - s1DetachTime) >= 0) {
    s1DetachTime = 0;
    relaxServo1();
  }
  if (s2DetachTime > 0 && (long)(now - s2DetachTime) >= 0) {
    s2DetachTime = 0;
    relaxServo2();
  }
  if (doorDetachTime > 0 && (long)(now - doorDetachTime) >= 0) {
    doorDetachTime = 0;
    relaxDoorServo();
  }
  if (doorIsOpen && doorAutoCloseAt > 0 && (long)(now - doorAutoCloseAt) >= 0) {
    closeFrontDoor();
  }
}

void setBtsOutputs(int lpwmVal, int rpwmVal) {
  analogWrite(PIN_BTS_LPWM, constrain(lpwmVal, 0, 255));
  analogWrite(PIN_BTS_RPWM, constrain(rpwmVal, 0, 255));
}

void stopConveyor() {
  if (s1DelayPending) { reportRoute(sweep1Op, false); sweep1Op = ""; }
  if (s2DelayPending) { reportRoute(sweep2Op, false); sweep2Op = ""; }
  conveyorPaused = false;
  conveyorPausedAt = 0;
  convPendingApply = false;
  rejectReversing = false;
  rejectWaitTr1Clear = false;
  rejectTr1ClearSince = 0;
  rejectSawTr1Return = false;
  rejectTr1GoneSince = 0;
  s1DelayPending = false;
  s2DelayPending = false;
  conveyorRunning = false;
  currentDriveDir = 0;
  int idlePwm = conveyorActiveLow ? 255 : 0;
  setBtsOutputs(idlePwm, idlePwm);
  ledcDetach(PIN_BTS_LPWM);
  ledcDetach(PIN_BTS_RPWM);
  pinMode(PIN_BTS_LPWM, OUTPUT);
  pinMode(PIN_BTS_RPWM, OUTPUT);
  if (conveyorActiveLow) {
    digitalWrite(PIN_BTS_LPWM, HIGH);
    digitalWrite(PIN_BTS_RPWM, HIGH);
  } else {
    digitalWrite(PIN_BTS_LPWM, LOW);
    digitalWrite(PIN_BTS_RPWM, LOW);
  }
  Serial.println("CONV:OFF");
}

void pauseConveyor() {
  // Tạm dừng Stop & Go: chỉ ngắt motor, giữ nguyên FIFO và các bộ đếm chờ AI/lệnh gạt
  if (rejectReversing || conveyorPaused) return;
  conveyorPaused = true;
  conveyorPausedAt = millis();
  convPendingApply = false;
  conveyorRunning = false;
  currentDriveDir = 0;
  int idlePwm = conveyorActiveLow ? 255 : 0;
  setBtsOutputs(idlePwm, idlePwm);
  ledcDetach(PIN_BTS_LPWM);
  ledcDetach(PIN_BTS_RPWM);
  pinMode(PIN_BTS_LPWM, OUTPUT);
  pinMode(PIN_BTS_RPWM, OUTPUT);
  if (conveyorActiveLow) {
    digitalWrite(PIN_BTS_LPWM, HIGH);
    digitalWrite(PIN_BTS_RPWM, HIGH);
  } else {
    digitalWrite(PIN_BTS_LPWM, LOW);
    digitalWrite(PIN_BTS_RPWM, LOW);
  }
  Serial.println("CONV:OFF");
}

void applyConveyorOutputsNow(int spd, bool forward) {
  if (conveyorActiveLow) {
    if (forward) {
      setBtsOutputs(255, 255 - spd);
    } else {
      setBtsOutputs(255 - spd, 255);
    }
  } else {
    if (forward) {
      setBtsOutputs(0, spd);
    } else {
      setBtsOutputs(spd, 0);
    }
  }
  conveyorRunning = true;
  currentDriveDir = forward ? 1 : -1;
  Serial.println("CONV:ON");
}

void updateConveyorDeadtime(unsigned long now) {
  if (!conveyorPaused && convPendingApply && (long)(now - convPendingReadyMs) >= 0) {
    convPendingApply = false;
    applyConveyorOutputsNow(convPendingPwm, convPendingForward);
  }
}

void driveConveyorRaw(bool enable, int pwmSpeed, bool forward) {
  int spd = constrain(pwmSpeed, 0, 255);
  if (!enable || spd == 0) {
    stopConveyor();
    return;
  }
  int targetDir = forward ? 1 : -1;
  int idlePwm = conveyorActiveLow ? 255 : 0;
  if (currentDriveDir != 0 && currentDriveDir != targetDir) {
    setBtsOutputs(idlePwm, idlePwm);
    convPendingApply = true;
    convPendingReadyMs = millis() + CONV_DIR_DEADTIME_MS;
    convPendingPwm = spd;
    convPendingForward = forward;
    conveyorRunning = true;
    currentDriveDir = 0;
    return;
  }
  convPendingApply = false;
  applyConveyorOutputsNow(spd, forward);
}

void setConveyor(bool enable, int speedVal = -1, bool forward = true) {
  conveyorForward = forward;
  if (speedVal >= 0) {
    conveyorSpeed = constrain(speedVal, 0, 255);
  }
  driveConveyorRaw(enable, conveyorSpeed, conveyorForward);
}

void startRejectReverse(unsigned long reqMs, unsigned long now) {
  unsigned long dur = constrain(reqMs, 800UL, 10000UL);
  bool hasQueued = (station1Queue.count > 0 || station2Queue.count > 0
                    || s1DelayPending || s2DelayPending || s1Sweeping || s2Sweeping);
  bool hasPendingBehind = (aiPendingCount >= 2);
  bool tooFarNearEnd = (hasS2EarlyPass && hasTr1TriggerTime
                        && ((unsigned long)(s2EarlyPassMs - lastTr1TriggerTime) <= (unsigned long)(now - lastTr1TriggerTime))
                        && ((unsigned long)(now - s2EarlyPassMs) <= 4500UL))
                    || (!hasQueued && !hasPendingBehind && sensor2R.stableState);

  if (hasQueued || hasPendingBehind || tooFarNearEnd) {
    // Phương án 1A: TUYỆT ĐỐI KHÔNG ĐẢO NGƯỢC khi có sách phía trước, sách đang chờ AI phía sau, hoặc vật lạ đã tới sát cuối (CB15)
    if (aiPendingCount > 0) aiPendingCount--;
    if (aiPendingCount == 0) aiPendingLastMs = 0;
    s1UnmatchedPasses = 0;
    s2UnmatchedPasses = 0;
    s2EarlyPassMs = 0;
    hasS2EarlyPass = false;
    clearStationEdgeLatches();
    if (s1DelayPending || s2DelayPending) pauseConveyor();
    else stopConveyor();
    startBeep(160, 4);
    if (hasQueued) {
      Serial.println("WARN:REJECT_WITH_QUEUE");
      Serial.println("REJECT_STOP_HOLD:QUEUE");
    } else if (hasPendingBehind) {
      Serial.println("WARN:REJECT_WITH_PENDING");
      Serial.println("REJECT_STOP_HOLD:BEHIND");
    } else {
      Serial.println("WARN:REJECT_TOO_FAR");
      Serial.println("REJECT_STOP_HOLD:END");
    }
    return;
  }

  if (aiPendingCount > 0) aiPendingCount--;
  if (aiPendingCount == 0) aiPendingLastMs = 0;

  if (rejectReversing) {
    rejectStartMs = now;
    rejectDurationMs = constrain(dur, 1500UL, REJECT_MAX_SAFETY_MS);
    Serial.println("ACK: REJECT_REV (Gia hạn đảo ngược)");
    return;
  }

  rejectPrevRunning = conveyorRunning;
  rejectPrevForward = conveyorForward;
  unsigned long tr1ElapsedMs = hasTr1TriggerTime ? (unsigned long)(now - lastTr1TriggerTime) : 0UL;
  unsigned long fwdMs = (hasTr1TriggerTime && tr1ElapsedMs <= 10000UL)
                        ? tr1ElapsedMs : 1500UL;
  unsigned long dynCap = max(dur, fwdMs + 2200UL);
  if (s1UnmatchedPasses > 0) {
    dynCap = max(dynCap, 5500UL);
  }
  rejectDurationMs = constrain(dynCap, 1500UL, REJECT_MAX_SAFETY_MS);
  int revSpd = min(255, max(conveyorSpeed + 80, 145));

  rejectWaitTr1Clear = false;
  rejectTr1ClearSince = 0;
  rejectSawTr1Return = sensorTr1.stableState;
  rejectTr1GoneSince = 0;
  resetSensorLatches(false);
  s1DelayPending = false;
  s2DelayPending = false;
  rejectReversing = true;
  rejectStartMs = now;
  conveyorPaused = false;
  conveyorPausedAt = 0;
  driveConveyorRaw(true, revSpd, false);
  startBeep(100, 3);
  Serial.print("ACK: REJECT_REV (");
  Serial.print(rejectDurationMs);
  Serial.print("ms | PWM=");
  Serial.print(revSpd);
  Serial.println(" | CB18-CLOSED-LOOP)");
  Serial.println("REJECT_START");
}

// ---------- 6B. HÀM ĐIỀU KHIỂN RFID MFRC522 (NON-BLOCKING) ----------
void initRfid() {
#if ENABLE_RFID_MFRC522
  SPI.begin(PIN_RFID_SCK, PIN_RFID_MISO, PIN_RFID_MOSI, PIN_RFID_SS);
  rfidReader.PCD_Init();
  rfidVersion = rfidReader.PCD_ReadRegister(MFRC522::VersionReg);
  rfidReady = (rfidVersion != 0x00 && rfidVersion != 0xFF);
#endif
}

void updateRfid(unsigned long now) {
#if ENABLE_RFID_MFRC522
  if (!rfidEnabled || !rfidReady) return;
  if ((now - lastRfidPollMs) < RFID_POLL_INTERVAL_MS) return;
  lastRfidPollMs = now;

  if (!rfidReader.PICC_IsNewCardPresent() || !rfidReader.PICC_ReadCardSerial()) {
    return;
  }

  String uid = "";
  uid.reserve(rfidReader.uid.size * 2);
  char buf[3];
  for (byte i = 0; i < rfidReader.uid.size; i++) {
    snprintf(buf, sizeof(buf), "%02X", rfidReader.uid.uidByte[i]);
    uid += buf;
  }

  rfidReader.PICC_HaltA();
  rfidReader.PCD_StopCrypto1();

  if (uid.length() == 0) return;
  if (uid == lastRfidUid && lastRfidReadMs > 0 && (now - lastRfidReadMs) < rfidCooldownMs) {
    return;
  }

  lastRfidUid = uid;
  lastRfidReadMs = now;
  startBeep(45, 1);
  Serial.print("RFID:");
  Serial.println(uid);
#endif
}

// ---------- 7. XỬ LÝ LỆNH TỪ PC ----------
const int MAX_SEEN_ROUTING_OP_IDS = 32;
String seenRoutingOpIds[MAX_SEEN_ROUTING_OP_IDS];
int seenRoutingOpCount = 0;
int seenRoutingOpNext = 0;

bool hasSeenRoutingOpId(const String &opId) {
  if (opId.length() == 0) return false;
  for (int i = 0; i < seenRoutingOpCount; i++) {
    if (seenRoutingOpIds[i] == opId) return true;
  }
  return false;
}

void rememberRoutingOpId(const String &opId) {
  if (opId.length() == 0 || hasSeenRoutingOpId(opId)) return;
  seenRoutingOpIds[seenRoutingOpNext] = opId;
  seenRoutingOpNext = (seenRoutingOpNext + 1) % MAX_SEEN_ROUTING_OP_IDS;
  if (seenRoutingOpCount < MAX_SEEN_ROUTING_OP_IDS) seenRoutingOpCount++;
}

void triggerSafetyStop(const char* reason) {
  if (safetyStopLatched) return;
  safetyStopLatched = true;
  safetyStopReason = String(reason);
  stopConveyor();
  sweep1Op = sweep2Op = "";
  station1Queue.clear();
  station2Queue.clear();
  resetSensorLatches();
  s1LatchedCount = 0;
  s2LatchedCount = 0;
  s1DelayPending = false;
  s2DelayPending = false;
  s1Sweeping = false;
  s2Sweeping = false;
  aiPendingCount = 0;
  s1UnmatchedPasses = 0;
  s2UnmatchedPasses = 0;
  s1LastPassMs = 0;
  s2LastPassMs = 0;
  lastTr1TriggerTime = 0;
  hasTr1TriggerTime = false;
  setServo1Angle(SERVO1_CLOSE_ANGLE);
  setServo2Angle(SERVO2_CLOSE_ANGLE);
  doorIsOpen = false;
  doorAutoCloseAt = 0;
  setDoorServoAngle(DOOR_CLOSE_ANGLE);
  startBeep(300, 5);
  Serial.print("STATE:SAFETY_STOP:");
  Serial.println(safetyStopReason);
}

void handleCommand(String cmd) {
  cmd.trim();
  if (cmd.length() == 0) return;

  // 0. Bắt buộc checksum "*XX" (XOR 8-bit) — từ chối lệnh nhiễu/không hợp lệ.
  int star = cmd.lastIndexOf('*');
  if (star <= 0 || star != (int)cmd.length() - 3) {
    Serial.println("ERR:BAD_CHECKSUM");
    startBeep(250, 3);
    return;
  }
  String checksumHex = cmd.substring(star + 1);
  checksumHex.toUpperCase();
  String payload = cmd.substring(0, star);
  uint8_t calc = 0;
  for (unsigned int i = 0; i < payload.length(); i++) {
    calc ^= (uint8_t)payload.charAt(i);
  }
  char hexBuf[3];
  snprintf(hexBuf, sizeof(hexBuf), "%02X", calc);
  if (checksumHex != String(hexBuf)) {
    Serial.println("ERR:BAD_CHECKSUM");
    startBeep(250, 3);
    return;
  }
  cmd = payload;

  unsigned long now = millis();
  lastHostCmdMs = now;

  // 0b. Nút E-stop cứng (active LOW) + khóa an toàn: chỉ RESET mới mở khóa khi nút đã nhả.
  bool estopPressed = (digitalRead(PIN_ESTOP) == LOW);
  if (estopPressed) {
    triggerSafetyStop("ESTOP_BUTTON");
  }
  if (safetyStopLatched) {
    if (cmd == "RESET") {
      if (estopPressed) {
        Serial.println("ERR:ESTOP_ACTIVE");
        return;
      }
      safetyStopLatched = false;
      safetyStopReason = "";
    } else if (cmd != "PING" && cmd != "STATUS") {
      Serial.print("ERR:SAFETY_STOP_LATCHED:");
      Serial.println(safetyStopReason);
      return;
    }
  }


  String routingOpId = "";
  int opSep = cmd.indexOf('@');
  if (opSep > 0) {
    String baseCmd = cmd.substring(0, opSep);
    String candId = cmd.substring(opSep + 1);
    candId.trim();
    if (candId.length() > 0 &&
        (baseCmd == "1R" || baseCmd == "2R" || baseCmd == "PASS" ||
         baseCmd == "M1R" || baseCmd == "M2R" || baseCmd == "MPASS")) {
      routingOpId = candId;
      cmd = baseCmd;
    }
  }
  if (routingOpId.length() > 0 && hasSeenRoutingOpId(routingOpId)) {
    // Bản ghi đã nhận cùng ID thao tác (PC gửi lại do timeout) -> không đẩy lặp vào FIFO.
    Serial.print("ACK: DUP ");
    Serial.println(cmd);
    return;
  }


  // An automatic decision for a book already past CB15 cannot be confirmed.
  // Consume it once, never leave it queued for the next book.
  if (s2UnmatchedPasses > 0 && (cmd == "1R" || cmd == "2R" || cmd == "PASS")) {
    rememberRoutingOpId(routingOpId);
    s2UnmatchedPasses--;
    s1UnmatchedPasses--;
    aiPendingCount--;
    reportRoute(routingOpId, false);
    Serial.println("WARN:LATE_ROUTE_MISSED_S2");
    return;
  }

  // 1. Lệnh Phân Loại 1R -> Đẩy vào hàng đợi Trạm 1 (giữ đúng thứ tự vật lý trên băng tải)
  if (cmd == "1R") {
    if (s1UnmatchedPasses > 0) {
      rememberRoutingOpId(routingOpId);
      if (aiPendingCount > 0) aiPendingCount--;
      s1UnmatchedPasses--;
      startBeep(90, 2);
      reportRoute(routingOpId, false);
      Serial.println("WARN:LATE_1R_MISSED_S1");
    } else {
      if (station1Queue.push(TGT_1R, routingOpId)) {
        rememberRoutingOpId(routingOpId);
        if (aiPendingCount > 0) aiPendingCount--;
        if (!s1Sweeping) {
          setServo1Angle(SERVO1_CLOSE_ANGLE);
        }
        startBeep(50, 1);
        Serial.print("ACK: 1R (Hàng đợi 1R=");
        Serial.print(pendingCount1R());
        Serial.print(" | S1Q=");
        Serial.print(station1Queue.count);
        Serial.println(" | Chờ sách chạm Cảm biến 17 -> Gạt)");
      }
    }
  }
  // 2. Lệnh Phân Loại 2R -> Đẩy vào hàng đợi Trạm 1 (hoặc chuyển thẳng S2Q nếu sách đã vượt CB17 khi AI trễ)
  else if (cmd == "2R") {
    if (s1UnmatchedPasses > 0) {
      if (station2Queue.push(TGT_2R, routingOpId)) {
        rememberRoutingOpId(routingOpId);
        if (aiPendingCount > 0) aiPendingCount--;
        s1UnmatchedPasses--;
        if (!s2Sweeping) {
          setServo2Angle(SERVO2_CLOSE_ANGLE);
        }
        startBeep(50, 1);
        Serial.print("ACK: 2R (Bù trễ AI -> chuyển thẳng S2Q=");
        Serial.print(station2Queue.count);
        Serial.println(")");
      }
    } else {
      if (station1Queue.push(TGT_2R, routingOpId)) {
        rememberRoutingOpId(routingOpId);
        if (aiPendingCount > 0) aiPendingCount--;
        if (!s2Sweeping) {
          setServo2Angle(SERVO2_CLOSE_ANGLE);
        }
        startBeep(50, 1);
        Serial.print("ACK: 2R (Hàng đợi 2R=");
        Serial.print(pendingCount2R());
        Serial.print(" | S1Q=");
        Serial.print(station1Queue.count);
        Serial.println(" | Chờ qua CB17 -> Gạt CB15)");
      }
    }
  }
  // 3. Lệnh Phân Loại PASS -> Bảo toàn thứ tự qua CB17 & CB15 (hoặc chuyển thẳng S2Q nếu đã vượt CB17)
  else if (cmd == "PASS") {
    if (s1UnmatchedPasses > 0) {
      if (station2Queue.push(TGT_PASS, routingOpId)) {
        rememberRoutingOpId(routingOpId);
        if (aiPendingCount > 0) aiPendingCount--;
        s1UnmatchedPasses--;
        startBeep(40, 1);
        Serial.print("ACK: PASS (Bù trễ AI -> chuyển thẳng S2Q=");
        Serial.print(station2Queue.count);
        Serial.println(")");
      }
    } else {
      if (station1Queue.push(TGT_PASS, routingOpId)) {
        rememberRoutingOpId(routingOpId);
        if (aiPendingCount > 0) aiPendingCount--;
        startBeep(40, 1);
        Serial.print("ACK: PASS (Đi thẳng Ngăn 3 | S1Q=");
        Serial.print(station1Queue.count);
        Serial.println(")");
      }
    }
  }
  // 3b. Lệnh GẠT TAY từ nút/phím PC (KHÔNG trừ aiPendingCount / s1UnmatchedPasses của sách tự động)
  else if (cmd == "M1R") {
    if (station1Queue.push(TGT_1R)) {
      rememberRoutingOpId(routingOpId);
      if (!s1Sweeping) {
        setServo1Angle(SERVO1_CLOSE_ANGLE);
      }
      startBeep(50, 1);
      Serial.print("ACK: M1R (Hàng đợi 1R=");
      Serial.print(pendingCount1R());
      Serial.print(" | S1Q=");
      Serial.print(station1Queue.count);
      Serial.println(")");
    }
  }
  else if (cmd == "M2R") {
    if (station1Queue.push(TGT_2R)) {
      rememberRoutingOpId(routingOpId);
      if (!s2Sweeping) {
        setServo2Angle(SERVO2_CLOSE_ANGLE);
      }
      startBeep(50, 1);
      Serial.print("ACK: M2R (Hàng đợi 2R=");
      Serial.print(pendingCount2R());
      Serial.print(" | S1Q=");
      Serial.print(station1Queue.count);
      Serial.println(")");
    }
  }
  else if (cmd == "MPASS") {
    if (station1Queue.push(TGT_PASS)) {
      rememberRoutingOpId(routingOpId);
      startBeep(40, 1);
      Serial.print("ACK: MPASS (Đi thẳng Ngăn 3 | S1Q=");
      Serial.print(station1Queue.count);
      Serial.println(")");
    }
  }
  else if (cmd == "PENDING") {
    if (aiPendingCount < 8) aiPendingCount++;
    aiPendingLastMs = now;
    Serial.println("ACK: PENDING");
  }
  else if (cmd == "CANCEL") {
    if (aiPendingCount > 0) aiPendingCount--;
    // CANCEL may drop a newer capture. Preserve the observed FIFO prefix.
    s1UnmatchedPasses = min(s1UnmatchedPasses, aiPendingCount);
    s2UnmatchedPasses = min(s2UnmatchedPasses, s1UnmatchedPasses);
    Serial.println("ACK: CANCEL");
  }
  // 4. Bật / Tắt / Đảo chiều / Đảo loại vật lạ Băng Tải
  else if (cmd == "CONV_ON") {
    if (rejectReversing) {
      Serial.println("ERR:CONV_ON_BLOCKED_REJECT");
      return;
    }
    if (conveyorPaused) {
      unsigned long pausedFor = now - conveyorPausedAt;
      if (s1DelayPending) s1DelayStart += pausedFor;
      if (s2DelayPending) s2DelayStart += pausedFor;
      if (s1Sweeping) s1SweepStart += pausedFor;
      if (s2Sweeping) s2SweepStart += pausedFor;
      if (s1LastTriggerEdgeMs > 0) {
        unsigned long ageBeforePause = conveyorPausedAt - s1LastTriggerEdgeMs;
        s1LastTriggerEdgeMs = (ageBeforePause < 60000UL) ? (now - ageBeforePause) : 0;
      }
      if (s2LastTriggerEdgeMs > 0) {
        unsigned long ageBeforePause = conveyorPausedAt - s2LastTriggerEdgeMs;
        s2LastTriggerEdgeMs = (ageBeforePause < 60000UL) ? (now - ageBeforePause) : 0;
      }
      shiftEdgeLatchesOnResume(s1LatchedCount, s1LatchedQueueMs, pausedFor, now);
      shiftEdgeLatchesOnResume(s2LatchedCount, s2LatchedQueueMs, pausedFor, now);
      conveyorPaused = false;
      conveyorPausedAt = 0;
    }
    rejectReversing = false;
    rejectWaitTr1Clear = false;
    rejectTr1ClearSince = 0;
    rejectSawTr1Return = false;
    rejectTr1GoneSince = 0;
    if (conveyorSpeed == 0) conveyorSpeed = 120;
    setConveyor(true, conveyorSpeed, conveyorForward);
  }
  else if (cmd == "CONV_OFF") {
    rejectReversing = false;
    rejectWaitTr1Clear = false;
    rejectTr1ClearSince = 0;
    rejectSawTr1Return = false;
    rejectTr1GoneSince = 0;
    aiPendingCount = 0;
    s1UnmatchedPasses = 0;
    s2UnmatchedPasses = 0;
    // Preserve a book already assigned to a delayed sweep until explicit resume.
    if (s1DelayPending || s2DelayPending) {
      if (conveyorPaused) Serial.println("CONV:OFF");
      else pauseConveyor();
    } else {
      setConveyor(false);
    }
  }
  else if (cmd.startsWith("CONV_PAUSE:")) {
    if (!rejectReversing && conveyorForward && (conveyorRunning || conveyorPaused)) {
      pauseConveyor();
      Serial.print("PAUSED:");
      Serial.println(cmd.substring(11));
    }
  }
  else if (cmd == "CONV_PAUSE") {
    // Tạm dừng ngắn để chụp ảnh Stop & Go: KHÔNG xóa aiPendingCount / s1UnmatchedPasses / lệnh gạt đang chờ
    if (!rejectReversing) {
      pauseConveyor();
    }
  }
  else if (cmd == "CONV_REV") {
    if (rejectReversing) return;
    rejectWaitTr1Clear = false;
    rejectTr1ClearSince = 0;
    rejectSawTr1Return = false;
    rejectTr1GoneSince = 0;
    if (s1DelayPending || s2DelayPending || s1Sweeping || s2Sweeping || conveyorPaused) {
      Serial.println("ERR:STATION_BUSY");
      return;
    }
    clearStationEdgeLatches();
    conveyorForward = !conveyorForward;
    setConveyor(conveyorRunning, conveyorSpeed, conveyorForward);
    Serial.print("ACK: CONV_REV (Forward=");
    Serial.print(conveyorForward ? "TRUE" : "FALSE");
    Serial.println(")");
  }
  else if (cmd == "REJECT_REV") {
    startRejectReverse(rejectRevMs, now);
  }
  else if (cmd.startsWith("REJECT_REV:")) {
    startRejectReverse(cmd.substring(11).toInt(), now);
  }
  else if (cmd.startsWith("REJECT_MS:")) {
    rejectRevMs = constrain(cmd.substring(10).toInt(), 800, 10000);
    saveConfigNVS();
    Serial.print("ACK: REJECT_MS=");
    Serial.println(rejectRevMs);
  }
  // 5. Cài Tốc Độ Băng Tải
  else if (cmd.startsWith("SPEED:")) {
    int spd = constrain(cmd.substring(6).toInt(), 0, 255);
    if (abs(spd - conveyorSpeed) > 15) {
      emaPushToS1Ms = 0;
      emaS1ToS2Ms = 0;
      emaMeasuredSpeed = spd;
    }
    conveyorSpeed = spd;
    saveConfigNVS();
    if (conveyorRunning && !rejectReversing) {
      setConveyor(true, conveyorSpeed, conveyorForward);
    }
    Serial.print("ACK: SPEED=");
    Serial.println(conveyorSpeed);
  }
  // 6. Test Servo 1
  else if (cmd == "SERVO1_OPEN") {
    setServo1Angle(SERVO1_OPEN_ANGLE);
    Serial.println("ACK: SERVO1_OPEN (Chân 11)");
  }
  else if (cmd == "SERVO1_CLOSE") {
    reportRoute(sweep1Op, false);
    sweep1Op = "";
    s1DelayPending = false;
    s1Sweeping = false;
    setServo1Angle(SERVO1_CLOSE_ANGLE);
    Serial.println("ACK: SERVO1_CLOSE (Chân 11)");
  }
  else if (cmd == "TEST_1R") {
    if (station1Queue.push(TGT_1R)) {
      if (!s1Sweeping) setServo1Angle(SERVO1_CLOSE_ANGLE);
      Serial.println("ACK: TEST_1R (Chờ kích cảm biến 17)");
    }
  }
  else if (cmd == "SWEEP1") {
    reportRoute(sweep1Op, false);
    sweep1Op = "";
    s1DelayPending = false;
    setServo1Angle(SERVO1_OPEN_ANGLE);
    s1Sweeping = true;
    s1SweepStart = now;
    startBeep(80, 1);
    Serial.println("ACK: SWEEP1 (Gạt thử Servo 1)");
  }
  // 7. Test Servo 2
  else if (cmd == "SERVO2_OPEN") {
    setServo2Angle(SERVO2_OPEN_ANGLE);
    Serial.println("ACK: SERVO2_OPEN (Chân 9)");
  }
  else if (cmd == "SERVO2_CLOSE") {
    reportRoute(sweep2Op, false);
    sweep2Op = "";
    s2DelayPending = false;
    s2Sweeping = false;
    setServo2Angle(SERVO2_CLOSE_ANGLE);
    Serial.println("ACK: SERVO2_CLOSE (Chân 9)");
  }
  else if (cmd == "TEST_2R") {
    if (station2Queue.push(TGT_2R)) {
      if (!s2Sweeping) setServo2Angle(SERVO2_CLOSE_ANGLE);
      Serial.println("ACK: TEST_2R (Chờ kích cảm biến 15)");
    }
  }
  else if (cmd == "SWEEP2") {
    reportRoute(sweep2Op, false);
    sweep2Op = "";
    s2DelayPending = false;
    setServo2Angle(SERVO2_OPEN_ANGLE);
    s2Sweeping = true;
    s2SweepStart = now;
    startBeep(80, 2);
    Serial.println("ACK: SWEEP2 (Gạt thử Servo 2)");
  }
  else if (cmd.startsWith("SWEEP_HOLD:")) {
    sweepHoldMs = constrain(cmd.substring(11).toInt(), 150, 5000);
    saveConfigNVS();
    Serial.print("ACK: SWEEP_HOLD=");
    Serial.println(sweepHoldMs);
  }
  else if (cmd.startsWith("S1_DELAY:")) {
    s1DelayMs = constrain(cmd.substring(9).toInt(), 0, 2000);
    saveConfigNVS();
    Serial.print("ACK: S1_DELAY=");
    Serial.println(s1DelayMs);
  }
  else if (cmd.startsWith("S2_DELAY:")) {
    s2DelayMs = constrain(cmd.substring(9).toInt(), 0, 2000);
    saveConfigNVS();
    Serial.print("ACK: S2_DELAY=");
    Serial.println(s2DelayMs);
  }
  else if (cmd.startsWith("SET_DELAYS:")) {
    String dval = cmd.substring(11);
    int commaPos = dval.indexOf(',');
    if (commaPos > 0) {
      s1DelayMs = constrain(dval.substring(0, commaPos).toInt(), 0, 2000);
      s2DelayMs = constrain(dval.substring(commaPos + 1).toInt(), 0, 2000);
      saveConfigNVS();
      Serial.print("ACK: SET_DELAYS (Saved Flash) S1=");
      Serial.print(s1DelayMs); Serial.print("ms, S2=");
      Serial.print(s2DelayMs); Serial.println("ms");
    }
  }
  // 8. Test Còi
  else if (cmd == "BEEP") {
    startBeep(120, 2);
    Serial.println("ACK: BEEP (Còi chân 12)");
  }
  // 9. Cực tính Cảm biến (lưu Flash)
  else if (cmd == "POLARITY:HIGH") {
    sensorActiveLow = false;
    saveConfigNVS();
    Serial.println("ACK: POLARITY=HIGH (Đã lưu Flash)");
  }
  else if (cmd == "POLARITY:LOW") {
    sensorActiveLow = true;
    saveConfigNVS();
    Serial.println("ACK: POLARITY=LOW (Đã lưu Flash)");
  }
  else if (cmd.startsWith("DEBOUNCE:") || cmd.startsWith("SENSOR_DEBOUNCE:")) {
    int colonPos = cmd.indexOf(':');
    sensorFilterMs = constrain(cmd.substring(colonPos + 1).toInt(), 5, 200);
    saveConfigNVS();
    Serial.print("ACK: DEBOUNCE=");
    Serial.println(sensorFilterMs);
  }
  else if (cmd == "SENSOR_PRESET:OMRON") {
    sensorActiveLow = true;
    sensorFilterMs = 15;
    saveConfigNVS();
    Serial.println("ACK: SENSOR_PRESET=OMRON (POL=LOW, DEBOUNCE=15ms)");
  }
  else if (cmd == "SENSOR_PRESET:IR") {
    sensorActiveLow = false;
    sensorFilterMs = 25;
    saveConfigNVS();
    Serial.println("ACK: SENSOR_PRESET=IR (POL=HIGH, DEBOUNCE=25ms)");
  }
  else if (cmd == "RFID:ON") {
#if ENABLE_RFID_MFRC522
    rfidEnabled = true;
    saveConfigNVS();
#endif
    Serial.println("ACK: RFID=ON");
  }
  else if (cmd == "RFID:OFF") {
#if ENABLE_RFID_MFRC522
    rfidEnabled = false;
    saveConfigNVS();
#endif
    Serial.println("ACK: RFID=OFF");
  }
  else if (cmd.startsWith("RFID_COOLDOWN:")) {
#if ENABLE_RFID_MFRC522
    rfidCooldownMs = constrain(cmd.substring(14).toInt(), 300, 10000);
    saveConfigNVS();
    Serial.print("ACK: RFID_COOLDOWN=");
    Serial.println(rfidCooldownMs);
#else
    Serial.println("ACK: RFID_COOLDOWN=0");
#endif
  }
  else if (cmd == "RFID_REINIT") {
#if ENABLE_RFID_MFRC522
    initRfid();
    Serial.print("ACK: RFID_REINIT (READY=");
    Serial.print(rfidReady ? "1" : "0");
    Serial.print(", VER=0x");
    Serial.print(rfidVersion, HEX);
    Serial.println(")");
#else
    Serial.println("ACK: RFID_REINIT (READY=0, VER=0x0)");
#endif
  }
  else if (cmd == "RFID_TEST") {
#if ENABLE_RFID_MFRC522
    Serial.print("RFID_STATUS:READY=");
    Serial.print(rfidReady ? "1" : "0");
    Serial.print("|EN=");
    Serial.print(rfidEnabled ? "1" : "0");
    Serial.print("|VER=0x");
    Serial.print(rfidVersion, HEX);
    Serial.print("|LAST=");
    Serial.println(lastRfidUid.length() > 0 ? lastRfidUid : "NONE");
#else
    Serial.println("RFID_STATUS:READY=0|EN=0|VER=0x0|LAST=NONE");
#endif
  }
  // 10. Cực tính BTS7960 (lưu Flash)
  else if (cmd == "CONV_INV:0") {
    conveyorActiveLow = false;
    saveConfigNVS();
    stopConveyor();
    Serial.println("ACK: CONV_MODE=ACTIVE_HIGH (Đã lưu Flash)");
  }
  else if (cmd == "CONV_INV:1") {
    conveyorActiveLow = true;
    saveConfigNVS();
    stopConveyor();
    Serial.println("ACK: CONV_MODE=ACTIVE_LOW (Đã lưu Flash)");
  }
  else if (cmd == "FORCE_LOW") {
    rejectReversing = false;
    rejectWaitTr1Clear = false;
    rejectSawTr1Return = false;
    rejectTr1GoneSince = 0;
    conveyorRunning = false;
    currentDriveDir = 0;
    setBtsOutputs(0, 0);
    ledcDetach(PIN_BTS_LPWM);
    ledcDetach(PIN_BTS_RPWM);
    pinMode(PIN_BTS_LPWM, OUTPUT);
    pinMode(PIN_BTS_RPWM, OUTPUT);
    digitalWrite(PIN_BTS_LPWM, LOW);
    digitalWrite(PIN_BTS_RPWM, LOW);
    Serial.println("ACK: FORCE_LOW");
  }
  else if (cmd == "FORCE_HIGH") {
    rejectReversing = false;
    rejectWaitTr1Clear = false;
    rejectSawTr1Return = false;
    rejectTr1GoneSince = 0;
    conveyorRunning = false;
    currentDriveDir = 0;
    setBtsOutputs(255, 255);
    ledcDetach(PIN_BTS_LPWM);
    ledcDetach(PIN_BTS_RPWM);
    pinMode(PIN_BTS_LPWM, OUTPUT);
    pinMode(PIN_BTS_RPWM, OUTPUT);
    digitalWrite(PIN_BTS_LPWM, HIGH);
    digitalWrite(PIN_BTS_RPWM, HIGH);
    Serial.println("ACK: FORCE_HIGH");
  }
  // 11. Chỉnh góc Servo & Lưu NVS Flash
  else if (cmd.startsWith("SERVO1_SET:")) {
    int ang = constrain(cmd.substring(11).toInt(), 0, 180);
    setServo1Angle(ang);
    Serial.print("ACK: SERVO1_ANGLE=");
    Serial.println(ang);
  }
  else if (cmd.startsWith("SERVO2_SET:")) {
    int ang = constrain(cmd.substring(11).toInt(), 0, 180);
    setServo2Angle(ang);
    Serial.print("ACK: SERVO2_ANGLE=");
    Serial.println(ang);
  }
  else if (cmd.startsWith("SET_LIMITS:")) {
    String val = cmd.substring(11);
    int p1 = val.indexOf(',');
    int p2 = val.indexOf(',', p1 + 1);
    int p3 = val.indexOf(',', p2 + 1);
    if (p1 > 0 && p2 > 0 && p3 > 0) {
      SERVO1_CLOSE_ANGLE = constrain(val.substring(0, p1).toInt(), 0, 180);
      SERVO1_OPEN_ANGLE  = constrain(val.substring(p1 + 1, p2).toInt(), 0, 180);
      SERVO2_CLOSE_ANGLE = constrain(val.substring(p2 + 1, p3).toInt(), 0, 180);
      SERVO2_OPEN_ANGLE  = constrain(val.substring(p3 + 1).toInt(), 0, 180);
      saveConfigNVS();
      // Đưa ngay về góc nghỉ mới nếu không đang gạt
      if (!s1Sweeping) setServo1Angle(SERVO1_CLOSE_ANGLE);
      if (!s2Sweeping) setServo2Angle(SERVO2_CLOSE_ANGLE);
      Serial.print("ACK: SET_LIMITS (Saved Flash) S1(");
      Serial.print(SERVO1_CLOSE_ANGLE); Serial.print(","); Serial.print(SERVO1_OPEN_ANGLE);
      Serial.print(") S2(");
      Serial.print(SERVO2_CLOSE_ANGLE); Serial.print(","); Serial.print(SERVO2_OPEN_ANGLE);
      Serial.println(")");
    }
  }
  // Chế độ thả lỏng / khóa cứng trục Servo
  else if (cmd == "RELAX:1") {
    relaxServo1();
    Serial.println("ACK: RELAX:1");
  }
  else if (cmd == "RELAX:2") {
    relaxServo2();
    Serial.println("ACK: RELAX:2");
  }
  else if (cmd == "HOLD:1") {
    setServo1Angle(SERVO1_CLOSE_ANGLE);
    Serial.println("ACK: HOLD:1");
  }
  else if (cmd == "HOLD:2") {
    setServo2Angle(SERVO2_CLOSE_ANGLE);
    Serial.println("ACK: HOLD:2");
  }
  // 7b. Điều khiển Servo 3 (Cửa trước - GPIO 10)
  else if (cmd == "DOOR_OPEN") {
    openFrontDoor(0);
    Serial.println("ACK: DOOR_OPEN (Chân 10)");
  }
  else if (cmd.startsWith("DOOR_OPEN:")) {
    unsigned long ms = constrain(cmd.substring(10).toInt(), 500, 60000);
    openFrontDoor(ms);
    Serial.print("ACK: DOOR_OPEN (");
    Serial.print(ms);
    Serial.println("ms)");
  }
  else if (cmd == "DOOR_CLOSE") {
    closeFrontDoor();
    Serial.println("ACK: DOOR_CLOSE (Chân 10)");
  }
  else if (cmd == "DOOR_TOGGLE") {
    if (doorIsOpen) closeFrontDoor();
    else openFrontDoor(0);
  }
  else if (cmd.startsWith("DOOR_SET:")) {
    int ang = constrain(cmd.substring(9).toInt(), 0, 180);
    setDoorServoAngle(ang);
    Serial.print("ACK: DOOR_ANGLE=");
    Serial.println(ang);
  }
  else if (cmd.startsWith("DOOR_LIMITS:")) {
    String val = cmd.substring(12);
    int p1 = val.indexOf(',');
    if (p1 > 0) {
      DOOR_CLOSE_ANGLE = constrain(val.substring(0, p1).toInt(), 0, 180);
      DOOR_OPEN_ANGLE  = constrain(val.substring(p1 + 1).toInt(), 0, 180);
      saveConfigNVS();
      setDoorServoAngle(doorIsOpen ? DOOR_OPEN_ANGLE : DOOR_CLOSE_ANGLE);
      Serial.print("ACK: DOOR_LIMITS (Saved Flash) DOOR(");
      Serial.print(DOOR_CLOSE_ANGLE); Serial.print(","); Serial.print(DOOR_OPEN_ANGLE);
      Serial.println(")");
    }
  }
  else if (cmd == "RELAX:DOOR") {
    relaxDoorServo();
    Serial.println("ACK: RELAX:DOOR");
  }
  else if (cmd == "HOLD:DOOR") {
    setDoorServoAngle(doorIsOpen ? DOOR_OPEN_ANGLE : DOOR_CLOSE_ANGLE);
    Serial.println("ACK: HOLD:DOOR");
  }
  else if (cmd == "AUTO_RELAX:1") {
    autoRelaxServos = true;
    saveConfigNVS();
    Serial.println("ACK: AUTO_RELAX=ON");
  }
  else if (cmd == "AUTO_RELAX:0") {
    autoRelaxServos = false;
    saveConfigNVS();
    Serial.println("ACK: AUTO_RELAX=OFF");
  }
  else if (cmd.startsWith("RELAX_DELAY:")) {
    relaxDelayMs = constrain(cmd.substring(12).toInt(), 100, 3000);
    saveConfigNVS();
    Serial.print("ACK: RELAX_DELAY=");
    Serial.println(relaxDelayMs);
  }
  else if (cmd == "CLEAR_QUEUE") {
    sweep1Op = sweep2Op = "";
    station1Queue.clear();
    station2Queue.clear();
    resetSensorLatches();
    s1DelayPending = false;
    s2DelayPending = false;
    s1LastPassMs = 0;
    s2LastPassMs = 0;
    Serial.println("ACK: CLEAR_QUEUE (Đã xóa sạch hàng đợi S1 & S2)");
  }
  else if (cmd.startsWith("FIFO_TO1:")) {
    fifoTimeout1Ms = constrain(cmd.substring(9).toInt(), 5000, 120000);
    saveConfigNVS();
    Serial.print("ACK: FIFO_TO1=");
    Serial.println(fifoTimeout1Ms);
  }
  else if (cmd.startsWith("FIFO_TO2:")) {
    fifoTimeout2Ms = constrain(cmd.substring(9).toInt(), 5000, 120000);
    saveConfigNVS();
    Serial.print("ACK: FIFO_TO2=");
    Serial.println(fifoTimeout2Ms);
  }
  else if (cmd == "ESTOP") {
    // E-stop phần mềm cũng phải khóa an toàn; chỉ RESET (sau khi nhả nút cứng) mới mở khóa.
    triggerSafetyStop("ESTOP_CMD");
    Serial.println("STATE:ESTOP");
  }
  // 12. Trạng thái & Ping
  else if (cmd == "PING") {
    Serial.println("PONG");
  }
  else if (cmd == "STATUS") {
    Serial.print("SENSORS:");
    Serial.print(sensorTr1.stableState ? "1," : "0,");
    Serial.print(sensor1R.stableState  ? "1," : "0,");
    Serial.print(sensor2R.stableState  ? "1"  : "0");
    Serial.print("|RAW:");
    Serial.print(digitalRead(PIN_SENSOR_TR1)); Serial.print(",");
    Serial.print(digitalRead(PIN_SENSOR_1R));  Serial.print(",");
    Serial.print(digitalRead(PIN_SENSOR_2R));
    Serial.print("|POL:");
    Serial.print(sensorActiveLow ? "LOW" : "HIGH");
    Serial.print("|C_POL:");
    Serial.print(conveyorActiveLow ? "LOW" : "HIGH");
    Serial.print("|CONV:");
    Serial.print(conveyorRunning ? "ON" : "OFF");
    // Optional status extension. CONV and Q remain compatible with older clients.
    Serial.print("|MOTION:");
    if (safetyStopLatched) Serial.print("FAULT");
    else if (conveyorPaused) Serial.print("PAUSED");
    else if (!conveyorRunning) Serial.print("STOPPED");
    else if (rejectReversing || !conveyorForward) Serial.print("REVERSE");
    else Serial.print("FORWARD");
    Serial.print("|SPD:");
    Serial.print(conveyorSpeed);
    Serial.print("|SWEEP:");
    Serial.print(sweepHoldMs);
    Serial.print("|Q:");
    Serial.print(pendingCount1R()); Serial.print(","); Serial.print(pendingCount2R());
    Serial.print("|FTO:");
    Serial.print(fifoTimeout1Ms); Serial.print(","); Serial.print(fifoTimeout2Ms);
    Serial.print("|REJ:");
    Serial.print(rejectRevMs);
    Serial.print("|SDLY:");
    Serial.print(s1DelayMs); Serial.print(","); Serial.print(s2DelayMs);
    Serial.print("|LIMITS:");
    Serial.print(SERVO1_CLOSE_ANGLE); Serial.print(",");
    Serial.print(SERVO1_OPEN_ANGLE);  Serial.print(",");
    Serial.print(SERVO2_CLOSE_ANGLE); Serial.print(",");
    Serial.print(SERVO2_OPEN_ANGLE);
    Serial.print("|FLT:");
    Serial.print(sensorFilterMs);
    Serial.print("|RFID:");
#if ENABLE_RFID_MFRC522
    Serial.print(rfidReady ? "1," : "0,");
    Serial.print(rfidEnabled ? "1" : "0");
#else
    Serial.print("0,0");
#endif
    Serial.print("|DOOR:");
    Serial.print(doorIsOpen ? "OPEN," : "CLOSED,");
    Serial.print(DOOR_CLOSE_ANGLE);
    Serial.print(",");
    Serial.println(DOOR_OPEN_ANGLE);
  }
  else if (cmd == "RESET") {
    sweep1Op = sweep2Op = "";
    station1Queue.clear();
    station2Queue.clear();
    resetSensorLatches();
    emaPushToS1Ms = 0;
    emaS1ToS2Ms = 0;
    emaMeasuredSpeed = 0;
    s1DelayPending = false;
    s2DelayPending = false;
    s1Sweeping = false;
    s2Sweeping = false;
    s1LastPassMs = 0;
    s2LastPassMs = 0;
    lastTr1TriggerTime = 0;
    hasTr1TriggerTime = false;
    setServo1Angle(SERVO1_CLOSE_ANGLE);
    setServo2Angle(SERVO2_CLOSE_ANGLE);
    doorIsOpen = false;
    doorAutoCloseAt = 0;
    setDoorServoAngle(DOOR_CLOSE_ANGLE);
    conveyorForward = true;
    sensorTr1.blockedAccumMs = sensor1R.blockedAccumMs = sensor2R.blockedAccumMs = 0;
    stopConveyor();
    startBeep(100, 1);
    Serial.println("ACK: RESET (Xóa hàng đợi, Servos về góc nghỉ, Băng tải dừng)");
  }
  else {
    Serial.print("UNKNOWN_CMD: ");
    Serial.println(cmd);
  }
}

// ---------- 8. THIẾT LẬP SETUP ----------
void setup() {
  // Khóa chặt BTS7960 ngay lập tức
  pinMode(PIN_BTS_LPWM, OUTPUT);
  pinMode(PIN_BTS_RPWM, OUTPUT);
  digitalWrite(PIN_BTS_LPWM, LOW);
  digitalWrite(PIN_BTS_RPWM, LOW);

  Serial.begin(115200);
  delay(100);

  // Tải cấu hình góc Servo & thông số từ Flash NVS
  loadConfigNVS();
  initRfid();

  // Cấu hình cảm biến & bộ lọc
  pinMode(PIN_ESTOP, INPUT_PULLUP);
  pinMode(PIN_SENSOR_TR1, INPUT_PULLUP);
  pinMode(PIN_SENSOR_1R,  INPUT_PULLUP);
  pinMode(PIN_SENSOR_2R,  INPUT_PULLUP);
  sensorTr1.init(PIN_SENSOR_TR1);
  sensor1R.init(PIN_SENSOR_1R);
  sensor2R.init(PIN_SENSOR_2R);

  // Còi
  pinMode(PIN_BUZZER, OUTPUT);
  buzzerPinOff();

  // Khởi tạo 2 Servo về đúng góc nghỉ đã lưu trong Flash (không quay về 0° gây kẹt)
  pinMode(PIN_SERVO1, OUTPUT);
  pinMode(PIN_SERVO2, OUTPUT);
  pinMode(PIN_SERVO_DOOR, OUTPUT);
  digitalWrite(PIN_SERVO1, LOW);
  digitalWrite(PIN_SERVO2, LOW);
  digitalWrite(PIN_SERVO_DOOR, LOW);
  setServo1Angle(SERVO1_CLOSE_ANGLE);
  setServo2Angle(SERVO2_CLOSE_ANGLE);
  doorIsOpen = false;
  doorAutoCloseAt = 0;
  setDoorServoAngle(DOOR_CLOSE_ANGLE);

  stopConveyor();
  startBeep(120, 1);

  lastLoopMs = millis();
  Serial.println("=================================================");
  Serial.println("ESP32-S3 BOOK SORTING V2.8.1 READY (SAFETY-LOCK + ESTOP-GPIO13 + HEARTBEAT-5S + CHECKSUM)");
  Serial.print("Limits: S1("); Serial.print(SERVO1_CLOSE_ANGLE); Serial.print(","); Serial.print(SERVO1_OPEN_ANGLE);
  Serial.print(") S2("); Serial.print(SERVO2_CLOSE_ANGLE); Serial.print(","); Serial.print(SERVO2_OPEN_ANGLE); Serial.println(")");
#if ENABLE_RFID_MFRC522
  Serial.print("RFID MFRC522: ");
  Serial.print(rfidReady ? "READY" : "NOT_FOUND");
  Serial.print(" | VER=0x");
  Serial.print(rfidVersion, HEX);
  Serial.print(" | EN=");
  Serial.println(rfidEnabled ? "ON" : "OFF");
#endif
  Serial.println("=================================================");
}

// ---------- 9. VÒNG LẶP CHÍNH (NON-BLOCKING) ----------
void loop() {
  unsigned long now = millis();
  unsigned long dtMs = now - lastLoopMs;
  lastLoopMs = now;

  updateBuzzer();
  updateServos();
  updateConveyorDeadtime(now);
  updateRfid(now);

  // 1. Đọc lệnh Serial không chặn (bộ đệm tĩnh chống phân mảnh heap)
  while (Serial.available() > 0) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      if (inputOverflow) {
        Serial.println("ERR:CMD_TOO_LONG");
      } else if (inputLen > 0) {
        inputBuf[inputLen] = '\0';
        handleCommand(String(inputBuf));
      }
      inputLen = 0;
      inputOverflow = false;
    } else if (!inputOverflow) {
      if (inputLen < sizeof(inputBuf) - 1) {
        inputBuf[inputLen++] = c;
      } else {
        inputOverflow = true;
        inputLen = 0;
      }
    }
  }

  // Đọc lại millis() sau khi xử lý Serial để mọi phép trừ thời gian dùng cùng mốc hiện tại
  now = millis();

  // 1b. Kiểm tra E-stop cứng + watchdog mất kết nối host (không nhận lệnh > 5s)
  if (digitalRead(PIN_ESTOP) == LOW) {
    triggerSafetyStop("ESTOP_BUTTON");
  }
  if (conveyorRunning && lastHostCmdMs > 0 && (millis() - lastHostCmdMs) > HOST_LINK_TIMEOUT_MS) {
    triggerSafetyStop("HOST_LINK_TIMEOUT");
  }

  // 2. Cập nhật bộ lọc chống nhiễu 25ms & cảnh báo kẹt sách tại cảm biến
  bool tr1Rising = sensorTr1.updateRisingEdge(now);
  bool s1Rising  = sensor1R.updateRisingEdge(now);
  bool s2Rising  = sensor2R.updateRisingEdge(now);

  // Hoàn tất đảo ngược loại bỏ vật không phải sách (đóng vòng theo CB18 + trần an toàn động) & khôi phục băng tải thuận
  if (rejectReversing) {
    if (sensorTr1.stableState) {
      rejectSawTr1Return = true;
      rejectTr1GoneSince = 0;
    } else if (rejectSawTr1Return && rejectTr1GoneSince == 0) {
      rejectTr1GoneSince = now;
    }
    bool clearedByTr1 = rejectSawTr1Return && rejectTr1GoneSince > 0 && ((now - rejectTr1GoneSince) >= REJECT_POST_CLEAR_MS);
    bool hitSafetyCap = ((now - rejectStartMs) >= rejectDurationMs);
    if (clearedByTr1 || hitSafetyCap) {
      rejectReversing = false;
      rejectSawTr1Return = false;
      rejectTr1GoneSince = 0;
      rejectLastDoneMs = now;
      lastTr1TriggerTime = now;
      hasTr1TriggerTime = true;
      rejectWaitTr1Clear = true;
      rejectTr1ClearSince = 0;
      resetSensorLatches(false);
      if (rejectPrevRunning) {
        setConveyor(true, conveyorSpeed, rejectPrevForward);
      } else {
        stopConveyor();
      }
      Serial.println("DONE_REJECT");
    }
  }

  if (rejectWaitTr1Clear) {
    if (!sensorTr1.stableState) {
      if (rejectTr1ClearSince == 0) {
        rejectTr1ClearSince = now;
      } else if ((now - rejectTr1ClearSince) >= REJECT_CLEAR_DEBOUNCE_MS) {
        rejectWaitTr1Clear = false;
        rejectTr1ClearSince = 0;
      }
    } else {
      rejectTr1ClearSince = 0;
    }
  }

  bool forwardRunning = conveyorRunning && conveyorForward && !rejectReversing && !convPendingApply;
  bool rejectLocked = rejectReversing || (rejectLastDoneMs > 0 && (now - rejectLastDoneMs) < REJECT_REARM_COOL_MS);

  if (sensorTr1.checkJam(now, dtMs, forwardRunning)) {
    startBeep(120, 2);
    Serial.println("WARN:SENSOR_STUCK_TR1");
    triggerSafetyStop("JAM_TR1");
  }
  if (sensor1R.checkJam(now, dtMs, forwardRunning)) {
    startBeep(120, 2);
    Serial.println("WARN:SENSOR_STUCK_1R");
    triggerSafetyStop("JAM_1R");
  }
  if (sensor2R.checkJam(now, dtMs, forwardRunning)) {
    startBeep(120, 2);
    Serial.println("WARN:SENSOR_STUCK_2R");
    triggerSafetyStop("JAM_2R");
  }
  if (safetyStopLatched) { return; }

  // Chỉ tích lũy tuổi FIFO khi băng tải đang chạy thuận (tạm dừng/đảo ngược không làm hỏng hàng đợi)
  station1Queue.tick(dtMs, forwardRunning);
  station2Queue.tick(dtMs, forwardRunning);

  // 3. Trạm 1 (GPIO 18): Nạp lại theo sườn xuống khi CB18 trống liên tục >= getEffectiveTr1RearmClearMs()
  unsigned long effectiveTr1RearmClearMs = getEffectiveTr1RearmClearMs();
  unsigned long effectiveTr1MinGapMs = getEffectiveTr1MinGapMs();
  unsigned long effectiveEdgeGuardMs = getEffectiveEdgeMinGuardMs();
  if (!sensorTr1.stableState) {
    if (!tr1ArmedForNext) {
      if (tr1ClearSinceMs == 0) {
        tr1ClearSinceMs = now;
      } else if ((now - tr1ClearSinceMs) >= effectiveTr1RearmClearMs) {
        tr1ArmedForNext = true;
        tr1ClearSinceMs = 0;
      }
    }
  } else {
    tr1ClearSinceMs = 0;
  }
  if (aiPendingCount > 0 && (now - aiPendingLastMs) > 12000UL) {
    aiPendingCount = 0;
    s1UnmatchedPasses = 0;
    s2UnmatchedPasses = 0;
  }
  if (tr1Rising && tr1ArmedForNext && !rejectLocked && !rejectWaitTr1Clear && forwardRunning) {
    if (!hasTr1TriggerTime || (unsigned long)(now - lastTr1TriggerTime) >= effectiveTr1MinGapMs) {
      lastTr1TriggerTime = now;
      hasTr1TriggerTime = true;
      tr1ArmedForNext = false;
      tr1ClearSinceMs = 0;
      if (aiPendingCount < 8) aiPendingCount++;
      aiPendingLastMs = now;
      startBeep(50, 1);
      Serial.println("S");
    }
  }

  // 4. Trạm Cảm biến 17 (Ngăn 1 - 1R): Bảo toàn đúng thứ tự vật lý qua trạm + chốt sườn lên dạng bộ đếm & bù trễ AI
  if (!conveyorPaused) {
    expireEdgeLatches(s1LatchedCount, s1LatchedQueueMs, now);
  }
  bool s1Armed = (!rejectLocked)
              && ((s1LastDoneMs == 0) || ((now - s1LastDoneMs) >= SWEEP_REARM_COOL_MS))
              && ((s1LastPassMs == 0) || ((now - s1LastPassMs) >= PASS_REARM_COOL_MS));
  if (s1Rising && !rejectLocked && !rejectWaitTr1Clear
      && (forwardRunning || conveyorPaused) && (station1Queue.count > 0)
      && (conveyorPaused || s1Sweeping || s1DelayPending || !s1Armed)) {
    if ((s1LastDoneMs == 0 || (now - s1LastDoneMs) >= effectiveEdgeGuardMs)
        && (s1LastPassMs == 0 || (now - s1LastPassMs) >= effectiveEdgeGuardMs)
        && (s1LastTriggerEdgeMs == 0 || (now - s1LastTriggerEdgeMs) >= effectiveEdgeGuardMs)
        && (s1LatchedCount < station1Queue.count)) {
      pushEdgeLatch(s1LatchedCount, s1LatchedQueueMs, station1Queue.count, now);
      s1LastTriggerEdgeMs = now;
    }
  }

  if (s1DelayPending && !conveyorPaused) {
    if ((now - s1DelayStart) >= s1DelayMs) {
      s1DelayPending = false;
      startServo1SweepNow(now);
    }
  } else if (s1Sweeping && !conveyorPaused) {
    if (now - s1SweepStart >= sweepHoldMs) {
      setServo1Angle(SERVO1_CLOSE_ANGLE);
      s1Sweeping = false;
      s1LastDoneMs = now;
      reportRoute(sweep1Op, true);
      sweep1Op = "";
      Serial.println("DONE_1R");
    }
  } else if (forwardRunning && station1Queue.count > 0) {
    if (s1Armed && (s1Rising || s1LatchedCount > 0)) {
      BookTarget headTarget = station1Queue.targets[station1Queue.head];
      if (headTarget != TGT_1R && station2Queue.count >= MAX_QUEUE) {
        Serial.println("ERR:FIFO_S2_FULL");
        startBeep(160, 4);
        triggerSafetyStop("FIFO_S2_FULL");
        return;
      }
      bool hadS1Latch = (s1LatchedCount > 0);
      if (hadS1Latch) {
        popEdgeLatch(s1LatchedCount, s1LatchedQueueMs);
      }
      unsigned long s1Age = station1Queue.peekAge();
      updateTransitEma(emaPushToS1Ms, s1Age);
      BookTarget t = TGT_PASS;
      String op = station1Queue.ops[station1Queue.head];
      station1Queue.pop(t);
      if (hadS1Latch && s1Rising && (s1LatchedCount < station1Queue.count)
          && (s1LastDoneMs == 0 || (now - s1LastDoneMs) >= effectiveEdgeGuardMs)
          && (s1LastPassMs == 0 || (now - s1LastPassMs) >= effectiveEdgeGuardMs)
          && (s1LastTriggerEdgeMs == 0 || (now - s1LastTriggerEdgeMs) >= effectiveEdgeGuardMs)) {
        pushEdgeLatch(s1LatchedCount, s1LatchedQueueMs, station1Queue.count, now);
        s1LastTriggerEdgeMs = now;
      } else if (!hadS1Latch && s1Rising) {
        s1LastTriggerEdgeMs = now;
      }
      if (t == TGT_1R) {
        sweep1Op = op;
        if (s1DelayMs > 0) {
          s1DelayPending = true;
          s1DelayStart = now;
        } else {
          startServo1SweepNow(now);
        }
      } else {
        // Sách 2R hoặc PASS đi qua CB17 không bị gạt -> chuyển tiếp đúng thứ tự sang Trạm 2 (CB15)
        s1LastPassMs = now;
        if (!station2Queue.push(t, op)) {
          Serial.println("ERR:FIFO_S2_FULL");
          triggerSafetyStop("FIFO_S2_FULL");
          return;
        }
        Serial.println(t == TGT_2R ? "PASS_S1:2R" : "PASS_S1:PASS");
      }
    } else if (station1Queue.peekAge() > fifoTimeout1Ms) {
      BookTarget t = TGT_PASS;
      reportRoute(station1Queue.ops[station1Queue.head], false);
      station1Queue.pop(t);
      clampEdgeLatches(s1LatchedCount, s1LatchedQueueMs, (uint8_t)max(0, station1Queue.count));
      clampEdgeLatches(s2LatchedCount, s2LatchedQueueMs, getS2LatchCap());
      if (t == TGT_1R) {
        startBeep(140, 3);
        Serial.println("WARN:FIFO_TIMEOUT_1R");
        Serial.println("DONE_1R_TIMEOUT");
      } else if (t == TGT_2R) {
        startBeep(140, 3);
        Serial.println("WARN:FIFO_TIMEOUT_2R");
        Serial.println("DONE_2R_TIMEOUT");
      } else {
        Serial.println("WARN:FIFO_TIMEOUT_PASS");
      }
    }
  } else if (forwardRunning && (s1Rising || s1LatchedCount > 0) && s1Armed) {
    if (s1LatchedCount > 0) {
      popEdgeLatch(s1LatchedCount, s1LatchedQueueMs);
    }
    if (s1Rising) {
      s1LastTriggerEdgeMs = now;
    }
    if (aiPendingCount > 0) {
      // Sách vượt qua CB17 đúng lúc PC/AI còn đang xử lý -> ghi nhận để bù thẳng sang S2Q khi lệnh AI về tới
      if (s1UnmatchedPasses < aiPendingCount) s1UnmatchedPasses++;
      s1LastPassMs = now;
      Serial.println("WARN:S1_EARLY_PASS");
    } else {
      // Không có lượt AI nào đang chờ (sách/vật trôi tự do hoặc chạy ngược sau REJECT) -> tuyệt đối không cộng S1_EARLY_PASS giả
      s1LastPassMs = now;
      Serial.println("INFO:S1_STRAY_PASS");
    }
  }

  // 5. Trạm Cảm biến 15 (Ngăn 2 - 2R): Chỉ gạt sách 2R, còn PASS cho đi thẳng Ngăn 3 (kèm cứu hộ 2R nếu CB17 trượt)
  if (!conveyorPaused) {
    expireEdgeLatches(s2LatchedCount, s2LatchedQueueMs, now);
  }
  bool s2Armed = (!rejectLocked)
              && ((s2LastDoneMs == 0) || ((now - s2LastDoneMs) >= SWEEP_REARM_COOL_MS))
              && ((s2LastPassMs == 0) || ((now - s2LastPassMs) >= PASS_REARM_COOL_MS));
  uint8_t s2LatchCap = getS2LatchCap();
  if (s2Rising && !rejectLocked && !rejectWaitTr1Clear
      && (forwardRunning || conveyorPaused)
      && (s2LatchCap > 0)
      && (conveyorPaused || s2Sweeping || s2DelayPending || !s2Armed)) {
    if ((s2LastDoneMs == 0 || (now - s2LastDoneMs) >= effectiveEdgeGuardMs)
        && (s2LastPassMs == 0 || (now - s2LastPassMs) >= effectiveEdgeGuardMs)
        && (s2LastTriggerEdgeMs == 0 || (now - s2LastTriggerEdgeMs) >= effectiveEdgeGuardMs)
        && (s2LatchedCount < s2LatchCap)) {
      pushEdgeLatch(s2LatchedCount, s2LatchedQueueMs, s2LatchCap, now);
      s2LastTriggerEdgeMs = now;
    }
  }

  if (s2DelayPending && !conveyorPaused) {
    if ((now - s2DelayStart) >= s2DelayMs) {
      s2DelayPending = false;
      startServo2SweepNow(now);
    }
  } else if (s2Sweeping && !conveyorPaused) {
    if (now - s2SweepStart >= sweepHoldMs) {
      setServo2Angle(SERVO2_CLOSE_ANGLE);
      s2Sweeping = false;
      s2LastDoneMs = now;
      reportRoute(sweep2Op, true);
      sweep2Op = "";
      Serial.println("DONE_2R");
    }
  } else if (forwardRunning && station2Queue.count > 0) {
    if (s2Armed && (s2Rising || s2LatchedCount > 0)) {
      bool hadS2Latch = (s2LatchedCount > 0);
      if (hadS2Latch) {
        popEdgeLatch(s2LatchedCount, s2LatchedQueueMs);
      }
      unsigned long s2Age = station2Queue.peekAge();
      updateTransitEma(emaS1ToS2Ms, s2Age);
      BookTarget t = TGT_PASS;
      String op = station2Queue.ops[station2Queue.head];
      station2Queue.pop(t);
      if (hadS2Latch && s2Rising) {
        uint8_t nextS2Cap = getS2LatchCap();
        if ((s2LatchedCount < nextS2Cap)
            && (s2LastDoneMs == 0 || (now - s2LastDoneMs) >= effectiveEdgeGuardMs)
            && (s2LastPassMs == 0 || (now - s2LastPassMs) >= effectiveEdgeGuardMs)
            && (s2LastTriggerEdgeMs == 0 || (now - s2LastTriggerEdgeMs) >= effectiveEdgeGuardMs)) {
          pushEdgeLatch(s2LatchedCount, s2LatchedQueueMs, nextS2Cap, now);
          s2LastTriggerEdgeMs = now;
        }
      } else if (!hadS2Latch && s2Rising) {
        s2LastTriggerEdgeMs = now;
      }
      if (t == TGT_2R) {
        sweep2Op = op;
        if (s2DelayMs > 0) {
          s2DelayPending = true;
          s2DelayStart = now;
        } else {
          startServo2SweepNow(now);
        }
      } else {
        s2LastPassMs = now;
        reportRoute(op, true);
        Serial.println("DONE_PASS");
      }
    } else if (station2Queue.peekAge() > fifoTimeout2Ms) {
      BookTarget t = TGT_PASS;
      reportRoute(station2Queue.ops[station2Queue.head], false);
      station2Queue.pop(t);
      clampEdgeLatches(s2LatchedCount, s2LatchedQueueMs, getS2LatchCap());
      if (t == TGT_2R) {
        startBeep(140, 3);
        Serial.println("WARN:FIFO_TIMEOUT_2R");
        Serial.println("DONE_2R_TIMEOUT");
      } else {
        Serial.println("WARN:FIFO_TIMEOUT_PASS");
      }
    }
  } else if (forwardRunning && !conveyorPaused && station2Queue.count == 0 && station1Queue.count > 0 && s2Armed && (s2Rising || s2LatchedCount > 0)) {
    // Trường hợp sách 2R bị trượt cảm biến CB17 (bìa tối/nghiêng) nên vẫn nằm ở đầu S1Q khi đã tới CB15 -> Cứu gạt Ngăn 2 trong cửa sổ thời gian động!
    unsigned long ageS1 = station1Queue.peekAge();
    unsigned long rescueMinMs = 0, rescueMaxMs = 0;
    computeRescueWindowMs(rescueMinMs, rescueMaxMs);
    if (station1Queue.targets[station1Queue.head] == TGT_2R && ageS1 >= rescueMinMs && ageS1 <= rescueMaxMs) {
      bool hadS2Latch = (s2LatchedCount > 0);
      if (hadS2Latch) {
        popEdgeLatch(s2LatchedCount, s2LatchedQueueMs);
      }
      BookTarget t = TGT_PASS;
      sweep2Op = station1Queue.ops[station1Queue.head];
      station1Queue.pop(t);
      if (hadS2Latch && s2Rising) {
        uint8_t nextS2Cap = getS2LatchCap();
        if ((s2LatchedCount < nextS2Cap)
            && (s2LastDoneMs == 0 || (now - s2LastDoneMs) >= effectiveEdgeGuardMs)
            && (s2LastPassMs == 0 || (now - s2LastPassMs) >= effectiveEdgeGuardMs)
            && (s2LastTriggerEdgeMs == 0 || (now - s2LastTriggerEdgeMs) >= effectiveEdgeGuardMs)) {
          pushEdgeLatch(s2LatchedCount, s2LatchedQueueMs, nextS2Cap, now);
          s2LastTriggerEdgeMs = now;
        }
      } else if (!hadS2Latch && s2Rising) {
        s2LastTriggerEdgeMs = now;
      }
      Serial.println("RESCUE_S2_FROM_S1");
      if (s2DelayMs > 0) {
        s2DelayPending = true;
        s2DelayStart = now;
      } else {
        startServo2SweepNow(now);
      }
    } else if (s2LatchedCount > 0) {
      // Cạnh đến quá sớm (ageS1 < rescueMinMs) hoặc không đủ điều kiện cứu hộ -> xả latch, tránh treo oan kích cứu hộ muộn
      clampEdgeLatches(s2LatchedCount, s2LatchedQueueMs, 0);
    }
  } else if (forwardRunning && station1Queue.count == 0 && station2Queue.count == 0 && s2Rising && s2Armed) {
    if (s2UnmatchedPasses < s1UnmatchedPasses) {
      s2UnmatchedPasses++;
    }
    s2EarlyPassMs = now;
    hasS2EarlyPass = true;
    s2LastTriggerEdgeMs = now;
  }

  delay(2);
}
