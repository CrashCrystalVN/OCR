# -*- coding: utf-8 -*-
"""Circuit Breaker thread-safe cho tầng AI Cloud Vision."""

import threading
import time


class CloudCircuitBreaker:
    """
    Ngắt tạm thời yêu cầu Cloud khi lỗi liên tiếp đạt ngưỡng để băng tải
    không bị khựng, sau thời gian cooldown sẽ thử mở lại ở trạng thái HALF_OPEN.
    """

    def __init__(self, failure_threshold: int = 2, cooldown_sec: float = 60.0, clock=None):
        self.failure_threshold = max(1, int(failure_threshold))
        self.cooldown_sec = max(1.0, float(cooldown_sec))
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._state = "CLOSED"
        self._failures = 0
        self._opened_at = 0.0
        self._last_reason = ""
        self._half_open_probe_in_flight = False

    def allow_request(self) -> bool:
        with self._lock:
            if self._state == "CLOSED":
                return True
            if self._state == "OPEN":
                if (self._clock() - self._opened_at) >= self.cooldown_sec:
                    self._state = "HALF_OPEN"
                    self._half_open_probe_in_flight = True
                    return True
                return False
            # HALF_OPEN: cho phép 1 yêu cầu thăm dò tại một thời điểm
            if not self._half_open_probe_in_flight:
                self._half_open_probe_in_flight = True
                return True
            return False

    def record_success(self):
        with self._lock:
            self._state = "CLOSED"
            self._failures = 0
            self._opened_at = 0.0
            self._last_reason = ""
            self._half_open_probe_in_flight = False

    def record_failure(self, reason: str = "") -> bool:
        """Ghi nhận lỗi. Trả về True nếu vừa chuyển sang trạng thái OPEN."""
        with self._lock:
            self._last_reason = str(reason or "")
            self._half_open_probe_in_flight = False
            if self._state == "HALF_OPEN":
                self._state = "OPEN"
                self._opened_at = self._clock()
                self._failures = self.failure_threshold
                return True

            self._failures += 1
            if self._failures >= self.failure_threshold and self._state != "OPEN":
                self._state = "OPEN"
                self._opened_at = self._clock()
                return True
            return False

    def remaining_cooldown(self) -> float:
        with self._lock:
            if self._state != "OPEN":
                return 0.0
            rem = self.cooldown_sec - (self._clock() - self._opened_at)
            return max(0.0, rem)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "state": self._state,
                "failures": self._failures,
                "remaining_sec": round(self.remaining_cooldown(), 2),
                "last_reason": self._last_reason,
            }

    def reset(self):
        with self._lock:
            self._state = "CLOSED"
            self._failures = 0
            self._opened_at = 0.0
            self._last_reason = ""
            self._half_open_probe_in_flight = False
