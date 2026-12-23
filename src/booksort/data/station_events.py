# -*- coding: utf-8 -*-
"""Async station-telemetry producer for the reportevents task.

This module is the *transport half* of the station statistics contract.  It
turns the physical actions observed on the ESP32 serial link into small,
bounded ``STATION_STATS`` log records.  Emission never blocks the hardware
serial reader thread: every event is handed to a bounded queue that one daemon
worker thread drains and persists through
``library_db.get_db().log_event("INFO", "STATION_STATS", code, code, details)``.

The consumer (``station_stats.report``) reads those records back.  This module
does not implement ``report`` and does not touch firmware.

Firmware-observed messages (esp32_firmware.ino V2.8.1) mapped to events
------------------------------------------------------------------------
Only messages the firmware really prints are counted.  PC commands (``ACK:``,
``SERVO1_OPEN`` ...) are deliberately ignored so a command and its ack never
count twice.

* ``SENSOR_TR1``     - ``"S"`` (CB18 / Trạm 1 rising edge).  ``TRIG`` /
                       ``TRIGGER`` are accepted aliases used by older hosts.
* ``SENSOR_1R``      - CB17 (before Ngăn 1) crossings: ``SWEEP_1R``,
                       ``PASS_S1:2R``, ``PASS_S1:PASS``, ``WARN:S1_EARLY_PASS``,
                       ``INFO:S1_STRAY_PASS``.  Each crossing prints exactly one
                       of these, so no message double-counts a crossing.
* ``SENSOR_2R``      - CB15 (before Ngăn 2) crossings: ``SWEEP_2R``,
                       ``DONE_PASS``.  ``RESCUE_S2_FROM_S1`` is *not* counted
                       here: the firmware prints it and then always prints
                       ``SWEEP_2R`` (possibly after a servo delay) for the same
                       sensor event, so counting both would double-count one
                       crossing.  ``SWEEP_2R`` is the single source of truth.
* ``SERVO_1``        - ``SWEEP_1R`` (Servo 1 starts its physical sweep).
* ``SERVO_2``        - ``SWEEP_2R`` (Servo 2 starts its physical sweep).
* ``ROUTE_OK`` / ``ROUTE_FAIL`` - ``OP_DONE:<op>`` / ``OP_FAIL:<op>``.  The
                       ``scan_uid`` is rebuilt exactly like ``_scan_identity``
                       in ``booksort/data/scan_log_mixin.py``: ``"op_" + sha256(op)``.
* ``MOTION_RUN`` / ``MOTION_STOP`` - sampled from real status lines
                       (``SENSORS:...|CONV:...|MOTION:...``, ``CONV:ON`` /
                       ``CONV:OFF``, ``STATE:SAFETY_STOP:``, ``STATE:ESTOP``,
                       ``REJECT_START``, ``REJECT_STOP_HOLD:``, ``PAUSED:``).
                       While the state is unchanged a keepalive sample is
                       re-emitted at most every ``MOTION_KEEPALIVE_S`` seconds
                       so a run duration stays measurable across the
                       consumer's 15 s continuity window.
* ``DISCONNECT``      - the serial link dropping (reader close / explicit
                       disconnect).  Emitted once per connected session.

Proxies are unavoidable because the firmware does not emit a dedicated
"switch closed" message for CB17/CB15; the routing outcome messages above are
the closest observable proxy.  They are documented so the consumer can reason
about accuracy.
"""

import collections
import hashlib
import logging
import os
import queue
import sqlite3
import threading
import time

_LOG = logging.getLogger(__name__)

CATEGORY = "STATION_STATS"
LEVEL = "INFO"

ROUTE_OK = "ROUTE_OK"
ROUTE_FAIL = "ROUTE_FAIL"
SENSOR_TR1 = "SENSOR_TR1"
SENSOR_1R = "SENSOR_1R"
SENSOR_2R = "SENSOR_2R"
SERVO_1 = "SERVO_1"
SERVO_2 = "SERVO_2"
DISCONNECT = "DISCONNECT"
MOTION_RUN = "MOTION_RUN"
MOTION_STOP = "MOTION_STOP"

EVENT_CODES = frozenset({
    ROUTE_OK,
    ROUTE_FAIL,
    SENSOR_TR1,
    SENSOR_1R,
    SENSOR_2R,
    SERVO_1,
    SERVO_2,
    DISCONNECT,
    MOTION_RUN,
    MOTION_STOP,
})

DISABLE_ENV = "BOOKSORT_DISABLE_REAL_DB_LOG"

DEFAULT_QUEUE_SIZE = 512
MOTION_KEEPALIVE_S = 10.0
_SEEN_ROUTE_LIMIT = 4096

__all__ = [
    "CATEGORY",
    "LEVEL",
    "ROUTE_OK",
    "ROUTE_FAIL",
    "SENSOR_TR1",
    "SENSOR_1R",
    "SENSOR_2R",
    "SERVO_1",
    "SERVO_2",
    "DISCONNECT",
    "MOTION_RUN",
    "MOTION_STOP",
    "EVENT_CODES",
    "DISABLE_ENV",
    "DEFAULT_QUEUE_SIZE",
    "MOTION_KEEPALIVE_S",
    "EventBus",
    "op_scan_uid",
    "events_for_line",
    "motion_from_line",
    "get_bus",
    "reset",
    "emit",
    "note_line",
    "note_route",
    "note_sensor",
    "note_servo",
    "note_disconnect",
    "note_connected",
    "note_motion",
    "flush",
    "dropped_count",
]


def op_scan_uid(op_id):
    """Rebuild the scan UID the scan-log uses for a routing op id.

    Mirrors the ``op_`` branch of ``_scan_identity`` so ``ROUTE_OK`` /
    ``ROUTE_FAIL`` rows join the ``scans`` table by ``scan_uid``.
    """
    op = str(op_id or "").strip()
    if not op:
        return ""
    return "op_" + hashlib.sha256(op.encode("utf-8")).hexdigest()


# Mapping of a single firmware line to the event codes it proves. Each code is
# emitted with its own small ``details`` dict built by ``_line_details``.
_LINE_CODES = {
    "S": (SENSOR_TR1,),
    "TRIG": (SENSOR_TR1,),
    "TRIGGER": (SENSOR_TR1,),
    "SWEEP_1R": (SENSOR_1R, SERVO_1),
    "SWEEP:1R": (SENSOR_1R, SERVO_1),
    "SWEEP_2R": (SENSOR_2R, SERVO_2),
    "SWEEP:2R": (SENSOR_2R, SERVO_2),
    "PASS_S1:2R": (SENSOR_1R,),
    "PASS_S1:PASS": (SENSOR_1R,),
    "DONE_PASS": (SENSOR_2R,),
    "WARN:S1_EARLY_PASS": (SENSOR_1R,),
    "INFO:S1_STRAY_PASS": (SENSOR_1R,),
}


def _line_details(code):
    if code == SENSOR_TR1:
        return {"sensor": "TR1"}
    if code == SENSOR_1R:
        return {"sensor": "1R"}
    if code == SENSOR_2R:
        return {"sensor": "2R"}
    if code == SERVO_1:
        return {"servo": 1}
    if code == SERVO_2:
        return {"servo": 2}
    return {}


def events_for_line(clean):
    """Return the ``(code, details)`` events proven by one firmware line.

    Pure function: no state, no I/O.  Unknown lines and PC commands/acks
    return an empty list.
    """
    line = str(clean or "").strip()
    if not line:
        return []
    if line.startswith(("OP_DONE:", "OP_FAIL:")):
        ok = line.startswith("OP_DONE:")
        uid = op_scan_uid(line.split(":", 1)[1])
        if not uid:
            return []
        return [(ROUTE_OK if ok else ROUTE_FAIL, {"scan_uid": uid})]
    codes = _LINE_CODES.get(line)
    if not codes:
        return []
    return [(code, _line_details(code)) for code in codes]


def motion_from_line(clean):
    """Return True (running), False (stopped) or None (unknown) for a line."""
    line = str(clean or "").strip()
    if not line:
        return None
    if line.startswith("SENSORS:"):
        fields = {}
        for part in line.split("|"):
            if ":" in part:
                key, _, value = part.partition(":")
                fields[key.strip()] = value.strip()
        conv = fields.get("CONV")
        if conv == "OFF":
            return False
        if conv == "ON":
            motion = fields.get("MOTION")
            if motion in ("STOPPED", "PAUSED", "FAULT"):
                return False
            # FORWARD / REVERSE / unknown direction all mean the belt runs.
            return True
        return None
    if line == "CONV:ON":
        return True
    if line == "CONV:OFF":
        return False
    if line.startswith("STATE:SAFETY_STOP:") or line == "STATE:ESTOP":
        return False
    if line == "REJECT_START":
        return True
    if line.startswith("REJECT_STOP_HOLD:"):
        return False
    if line.startswith("PAUSED:"):
        return False
    return None


def _persist_event(code, details):
    """Default persister: never blocks, never raises, honors the test flag."""
    if os.environ.get(DISABLE_ENV) == "1":
        return
    from booksort.library import db as ldb

    ldb.get_db().log_event(LEVEL, CATEGORY, code, code, dict(details or {}))


class EventBus:
    """Bounded, asynchronous event queue drained by a daemon worker thread."""

    def __init__(self, maxsize=DEFAULT_QUEUE_SIZE, persist=None, clock=None,
                 sink=None, autostart=True):
        self._queue = queue.Queue(maxsize=maxsize)
        self._lock = threading.Lock()
        self._worker = None
        self._dropped = 0
        self._seen = {}
        self._seen_order = collections.deque()
        self._closing = False
        self._connected = False
        self._motion_state = None
        self._motion_last_emit = None
        self._sink = sink
        self._persist = persist
        self._clock = clock or time.monotonic
        self._autostart = autostart

    # -- emission ---------------------------------------------------------
    def emit(self, code, details=None):
        if code not in EVENT_CODES:
            return False
        with self._lock:
            if self._closing:
                return False
        event = {"code": code, "details": dict(details or {}), "ts": self._clock()}
        if self._autostart:
            self._ensure_worker()
        try:
            self._queue.put_nowait(event)
        except queue.Full:
            with self._lock:
                self._dropped += 1
            return False
        return True

    def note_line(self, clean):
        """Emit every event proven by a firmware line. Returns emitted count."""
        emitted = 0
        for code, details in events_for_line(clean):
            if code in (ROUTE_OK, ROUTE_FAIL):
                with self._lock:
                    fresh = self._mark_seen(details.get("scan_uid"))
                if not fresh:
                    continue
            if self.emit(code, details):
                emitted += 1
        return emitted

    def note_route(self, op_id, ok):
        uid = op_scan_uid(op_id)
        if not uid:
            return False
        with self._lock:
            if not self._mark_seen(uid):
                return False
        return self.emit(ROUTE_OK if ok else ROUTE_FAIL, {"scan_uid": uid})

    def note_sensor(self, name):
        code = {SENSOR_TR1: SENSOR_TR1, "TR1": SENSOR_TR1,
                SENSOR_1R: SENSOR_1R, "1R": SENSOR_1R,
                SENSOR_2R: SENSOR_2R, "2R": SENSOR_2R}.get(str(name).upper())
        if code is None:
            return False
        return self.emit(code, _line_details(code))

    def note_servo(self, index):
        try:
            index = int(index)
        except (TypeError, ValueError):
            return False
        if index == 1:
            return self.emit(SERVO_1, {"servo": 1})
        if index == 2:
            return self.emit(SERVO_2, {"servo": 2})
        return False

    def note_connected(self):
        with self._lock:
            self._connected = True

    def note_disconnect(self):
        with self._lock:
            if not self._connected:
                return False
            self._connected = False
            self._motion_state = None
            self._motion_last_emit = None
        return self.emit(DISCONNECT, {})

    def note_motion(self, running):
        if running is None:
            return False
        code = MOTION_RUN if running else MOTION_STOP
        should_emit = False
        with self._lock:
            now = self._clock()
            state = self._motion_state
            last = self._motion_last_emit
            if (state is None or state != bool(running)) or (last is not None and (now - last) >= MOTION_KEEPALIVE_S):
                should_emit = True
            if should_emit:
                self._motion_state = bool(running)
                self._motion_last_emit = now
        if should_emit:
            return self.emit(code, {})
        return False

    # -- internals --------------------------------------------------------
    def _mark_seen(self, key):
        if not key or key in self._seen:
            return False
        self._seen[key] = True
        self._seen_order.append(key)
        if len(self._seen_order) > _SEEN_ROUTE_LIMIT:
            old = self._seen_order.popleft()
            self._seen.pop(old, None)
        return True

    def _ensure_worker(self):
        with self._lock:
            if self._closing:
                return
            if self._worker is not None and self._worker.is_alive():
                return
            self._worker = threading.Thread(
                target=self._run, name="station-events", daemon=True
            )
            self._worker.start()

    def _run(self):
        while True:
            event = self._queue.get()
            try:
                if event is None:
                    return
                self._deliver(event)
            except (sqlite3.Error, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
                _LOG.debug("station_events: lỗi gửi sự kiện", exc_info=True)
            finally:
                self._queue.task_done()

    def _deliver(self, event):
        code = event["code"]
        details = event["details"]
        if self._sink is not None:
            try:
                self._sink(code, details)
            except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
                _LOG.debug("station_events: lỗi sink", exc_info=True)
        persist = self._persist or _persist_event
        try:
            persist(code, details)
        except (sqlite3.Error, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
            _LOG.debug("station_events: không ghi được sự kiện %s", code, exc_info=True)

    # -- lifecycle / introspection ---------------------------------------
    def flush(self, timeout=2.0):
        if self._worker is None and not self._queue.unfinished_tasks:
            return True
        if self._closing and self._worker is None:
            return False
        if self._worker is None:
            self._ensure_worker()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._queue.unfinished_tasks == 0:
                return True
            time.sleep(0.005)
        return self._queue.unfinished_tasks == 0

    def dropped_count(self):
        with self._lock:
            return self._dropped

    def close(self, timeout=1.0):
        with self._lock:
            self._closing = True
            worker = self._worker
            self._worker = None
        if worker is None:
            return
        for _ in range(4):
            try:
                self._queue.put_nowait(None)
                break
            except queue.Full:
                try:
                    self._queue.get_nowait()
                    self._queue.task_done()
                except queue.Empty:
                    pass
        worker.join(timeout)


_default_bus = EventBus()


def get_bus():
    return _default_bus


def reset():
    """Recreate the process-wide bus (used between tests)."""
    global _default_bus
    try:
        _default_bus.close()
    except (OSError, ValueError, RuntimeError, AttributeError):
        pass
    _default_bus = EventBus()
    return _default_bus


def emit(code, details=None):
    return _default_bus.emit(code, details)


def note_line(clean):
    return _default_bus.note_line(clean)


def note_route(op_id, ok):
    return _default_bus.note_route(op_id, ok)


def note_sensor(name):
    return _default_bus.note_sensor(name)


def note_servo(index):
    return _default_bus.note_servo(index)


def note_connected():
    return _default_bus.note_connected()


def note_disconnect():
    return _default_bus.note_disconnect()


def note_motion(running):
    return _default_bus.note_motion(running)


def flush(timeout=2.0):
    return _default_bus.flush(timeout)


def dropped_count():
    return _default_bus.dropped_count()
