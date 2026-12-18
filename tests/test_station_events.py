# -*- coding: utf-8 -*-
"""Tests for the station telemetry producer (station_events.py).

These tests only exercise the dependency-free producer module: the classifier
that maps real firmware messages to events, the bounded async queue, the
route/disconnect dedup, the motion sampler and the library_db persistence
path (with a fake module installed in ``sys.modules``).
"""

import hashlib
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import station_events as se


@pytest.fixture(autouse=True)
def disable_real_db(monkeypatch):
    # Never touch a real database unless a test opts in.
    monkeypatch.setenv(se.DISABLE_ENV, "1")


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make_bus(monkeypatch, **kwargs):
    sink = kwargs.pop("sink", None)
    collected = []

    def _sink(code, details):
        collected.append(code)
        if sink is not None:
            sink(code, details)

    bus = se.EventBus(sink=_sink, **kwargs)
    return bus, collected


def test_op_scan_uid_matches_scan_identity_hash():
    op = "0123456789abcdef"
    assert se.op_scan_uid(op) == "op_" + hashlib.sha256(op.encode("utf-8")).hexdigest()
    assert se.op_scan_uid("") == ""
    assert se.op_scan_uid(None) == ""


def test_route_outcomes_from_firmware_lines():
    ok = se.events_for_line("OP_DONE:abc123")
    fail = se.events_for_line("OP_FAIL:abc123")
    assert ok == [(se.ROUTE_OK, {"scan_uid": se.op_scan_uid("abc123")})]
    assert fail == [(se.ROUTE_FAIL, {"scan_uid": se.op_scan_uid("abc123")})]
    assert se.events_for_line("OP_DONE:") == []
    assert se.events_for_line("OP_FAIL:   ") == []


def test_sensor_and_servo_proxies():
    assert se.events_for_line("S") == [(se.SENSOR_TR1, {"sensor": "TR1"})]
    assert se.events_for_line("SWEEP_1R") == [
        (se.SENSOR_1R, {"sensor": "1R"}),
        (se.SERVO_1, {"servo": 1}),
    ]
    assert se.events_for_line("SWEEP_2R") == [
        (se.SENSOR_2R, {"sensor": "2R"}),
        (se.SERVO_2, {"servo": 2}),
    ]
    assert se.events_for_line("PASS_S1:2R") == [(se.SENSOR_1R, {"sensor": "1R"})]
    assert se.events_for_line("PASS_S1:PASS") == [(se.SENSOR_1R, {"sensor": "1R"})]
    assert se.events_for_line("DONE_PASS") == [(se.SENSOR_2R, {"sensor": "2R"})]
    # RESCUE is intentionally not counted: SWEEP_2R is the single 2R source.
    assert se.events_for_line("RESCUE_S2_FROM_S1") == []
    assert se.events_for_line("WARN:S1_EARLY_PASS") == [(se.SENSOR_1R, {"sensor": "1R"})]
    assert se.events_for_line("INFO:S1_STRAY_PASS") == [(se.SENSOR_1R, {"sensor": "1R"})]


def test_rescue_then_sweep_is_counted_once(monkeypatch):
    """Firmware always prints RESCUE_S2_FROM_S1 then SWEEP_2R for one CB15 event.

    Counting both would double-count the same sensor crossing, so only the
    SWEEP_2R line may produce a SENSOR_2R event.
    """
    bus, collected = make_bus(monkeypatch)
    try:
        assert bus.note_line("RESCUE_S2_FROM_S1") == 0
        # The (possibly delayed) SWEEP_2R is the only 2R evidence.
        assert bus.note_line("SWEEP_2R") == 2
        assert bus.flush() is True
        assert collected == [se.SENSOR_2R, se.SERVO_2]
    finally:
        bus.close()


def test_rescue_line_alone_emits_nothing(monkeypatch):
    bus, collected = make_bus(monkeypatch)
    try:
        assert bus.note_line("RESCUE_S2_FROM_S1") == 0
        assert bus.flush() is True
        assert collected == []
    finally:
        bus.close()


def test_commands_and_acks_are_not_counted():
    ignored = [
        "",
        "  ",
        "ACK: 1R (Hàng đợi 1R=1 | S1Q=1 | Chờ sách chạm Cảm biến 17 -> Gạt)",
        "ACK: CLEAR_QUEUE (Đã xóa sạch hàng đợi S1 & S2)",
        "ACK: SERVO1_OPEN (Chân 11)",
        "ACK: STATUS",
        "PONG",
        "DONE_1R",
        "DONE_2R",
        "WARN:FIFO_TIMEOUT_1R",
        "WARN:QUEUE_OVERFLOW",
        "STATE:SAFETY_STOP:JAM_TR1",
    ]
    for line in ignored:
        assert se.events_for_line(line) == [], line


def test_motion_from_line_classification():
    assert se.motion_from_line("SENSORS:0,0,0|CONV:ON|MOTION:FORWARD") is True
    assert se.motion_from_line("SENSORS:0,0,0|CONV:ON|MOTION:REVERSE") is True
    assert se.motion_from_line("SENSORS:0,0,0|CONV:ON|MOTION:PAUSED") is False
    assert se.motion_from_line("SENSORS:0,0,0|CONV:ON|MOTION:STOPPED") is False
    assert se.motion_from_line("SENSORS:0,0,0|CONV:ON|MOTION:FAULT") is False
    assert se.motion_from_line("SENSORS:0,0,0|CONV:ON") is True
    assert se.motion_from_line("SENSORS:0,0,0|CONV:OFF") is False
    assert se.motion_from_line("CONV:ON") is True
    assert se.motion_from_line("CONV:OFF") is False
    assert se.motion_from_line("STATE:SAFETY_STOP:JAM_TR1") is False
    assert se.motion_from_line("STATE:ESTOP") is False
    assert se.motion_from_line("REJECT_START") is True
    assert se.motion_from_line("REJECT_STOP_HOLD:QUEUE") is False
    assert se.motion_from_line("PAUSED:abcd") is False
    assert se.motion_from_line("PONG") is None
    assert se.motion_from_line("") is None


def test_emit_rejects_unknown_code():
    bus = se.EventBus(autostart=False)
    try:
        assert bus.emit("NOPE") is False
        assert bus._queue.qsize() == 0
    finally:
        bus.close()


def test_route_outcome_dedup(monkeypatch):
    bus, collected = make_bus(monkeypatch)
    try:
        assert bus.note_route("op1", True) is True
        assert bus.note_route("op1", False) is False
        assert bus.note_line("OP_DONE:op1") == 0
        assert bus.flush() is True
        assert collected == [se.ROUTE_OK]
    finally:
        bus.close()


def test_disconnect_dedup_per_session(monkeypatch):
    bus, collected = make_bus(monkeypatch)
    try:
        assert bus.note_disconnect() is False
        bus.note_connected()
        assert bus.note_disconnect() is True
        assert bus.note_disconnect() is False
        bus.note_connected()
        assert bus.note_disconnect() is True
        assert bus.flush() is True
        assert collected == [se.DISCONNECT, se.DISCONNECT]
    finally:
        bus.close()


def test_motion_sampling_and_keepalive(monkeypatch):
    clock = Clock()
    bus, collected = make_bus(monkeypatch, clock=clock)
    try:
        assert bus.note_motion(True) is True
        clock.t = 5.0
        assert bus.note_motion(True) is False
        clock.t = se.MOTION_KEEPALIVE_S + 0.1
        assert bus.note_motion(True) is True
        clock.t = se.MOTION_KEEPALIVE_S + 1.0
        assert bus.note_motion(False) is True
        clock.t = se.MOTION_KEEPALIVE_S + 2.0
        assert bus.note_motion(False) is False
        assert bus.note_motion(None) is False
        assert bus.flush() is True
        assert collected == [se.MOTION_RUN, se.MOTION_RUN, se.MOTION_STOP]
    finally:
        bus.close()


def test_bounded_queue_drops_without_blocking():
    bus = se.EventBus(maxsize=2, autostart=False)
    try:
        assert bus.emit(se.MOTION_RUN) is True
        assert bus.emit(se.MOTION_STOP) is True
        assert bus.emit(se.MOTION_RUN) is False
        assert bus.dropped_count() == 1
        assert bus._queue.qsize() == 2
    finally:
        bus.close()


def test_note_line_emits_sensor_servo_route(monkeypatch):
    bus, collected = make_bus(monkeypatch)
    try:
        assert bus.note_line("S") == 1
        assert bus.note_line("SWEEP_1R") == 2
        assert bus.note_line("OP_DONE:abc") == 1
        assert bus.note_line("PONG") == 0
        assert bus.flush() is True
        assert collected == [se.SENSOR_TR1, se.SENSOR_1R, se.SERVO_1, se.ROUTE_OK]
    finally:
        bus.close()


def test_note_sensor_and_servo_helpers(monkeypatch):
    bus, collected = make_bus(monkeypatch)
    try:
        assert bus.note_sensor("1R") is True
        assert bus.note_sensor("nope") is False
        assert bus.note_servo(2) is True
        assert bus.note_servo(9) is False
        assert bus.note_servo("x") is False
        assert bus.flush() is True
        assert collected == [se.SENSOR_1R, se.SERVO_2]
    finally:
        bus.close()


def test_events_persist_through_library_db(monkeypatch):
    monkeypatch.delenv(se.DISABLE_ENV, raising=False)
    calls = []

    class _Db:
        def log_event(self, level, category, code, message, details=None):
            calls.append((level, category, code, message, details))

    fake = types.ModuleType("library_db")
    fake.get_db = lambda: _Db()
    monkeypatch.setitem(sys.modules, "library_db", fake)

    bus = se.EventBus()
    try:
        assert bus.note_route("opX", True) is True
        assert bus.flush() is True
    finally:
        bus.close()
    assert calls == [
        (se.LEVEL, se.CATEGORY, se.ROUTE_OK, se.ROUTE_OK,
         {"scan_uid": se.op_scan_uid("opX")})
    ]


def test_route_fail_persists_through_library_db(monkeypatch):
    """PC-side failures (SERIAL_WRITE_FAIL/QUEUE_CLEARED/SEND_FAILED) persist a
    ROUTE_FAIL through bus.note_route and are de-duplicated by op uid."""
    monkeypatch.delenv(se.DISABLE_ENV, raising=False)
    calls = []

    class _Db:
        def log_event(self, level, category, code, message, details=None):
            calls.append((level, category, code, message, details))

    fake = types.ModuleType("library_db")
    fake.get_db = lambda: _Db()
    monkeypatch.setitem(sys.modules, "library_db", fake)

    bus = se.EventBus()
    try:
        assert bus.note_route("pc-fail", False) is True
        assert bus.note_route("pc-fail", False) is False  # dedup, no re-log
        assert bus.note_line("OP_FAIL:pc-fail") == 0      # also deduped
        assert bus.flush() is True
    finally:
        bus.close()
    assert calls == [
        (se.LEVEL, se.CATEGORY, se.ROUTE_FAIL, se.ROUTE_FAIL,
         {"scan_uid": se.op_scan_uid("pc-fail")})
    ]


def test_disable_real_db_log_flag(monkeypatch):
    monkeypatch.setenv(se.DISABLE_ENV, "1")

    touched = []

    fake = types.ModuleType("library_db")
    fake.get_db = lambda: touched.append(1)
    monkeypatch.setitem(sys.modules, "library_db", fake)

    bus = se.EventBus()
    try:
        assert bus.emit(se.SENSOR_TR1, {"sensor": "TR1"}) is True
        assert bus.flush() is True
    finally:
        bus.close()
    assert touched == []


def test_module_level_helpers_and_reset():
    se.reset()
    try:
        se.note_connected()
        assert se.note_disconnect() is True
        assert se.flush() is True
        assert se.dropped_count() == 0
    finally:
        se.reset()
