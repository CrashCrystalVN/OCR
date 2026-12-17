import gc
import threading
import unittest
import weakref
from unittest.mock import Mock, patch

import serial

from booksort.hardware.esp32_protocol import ROUTING_OP_CMDS, decode_serial_cmd, split_routing_op_id
from booksort.hardware.serial_mixin import SerialHardwareMixin


class TestRoutingRetry(unittest.TestCase):
    @patch("booksort.hardware.serial_mixin.time.sleep")
    def test_timeout_reuses_packet_but_next_book_gets_new_id(self, _sleep):
        app = SerialHardwareMixin()
        app.ser_lock = threading.Lock()
        app.log_esp = Mock()
        for cmd in sorted(ROUTING_OP_CMDS):
            with self.subTest(cmd=cmd):
                app.ser = Mock()
                app.ser.write.side_effect = [serial.SerialTimeoutException(), None, None]
                self.assertTrue(app._write_serial_cmd_sync(cmd))
                self.assertTrue(app._write_serial_cmd_sync(cmd))
                first, retry, second = [call.args[0] for call in app.ser.write.call_args_list]
                self.assertEqual(first, retry)
                self.assertNotEqual(first, second)
                for packet in (first, second):
                    ok, payload = decode_serial_cmd(packet.decode())
                    self.assertTrue(ok)
                    base, op_id = split_routing_op_id(payload)
                    self.assertEqual(base, cmd)
                    self.assertTrue(op_id)

    def test_zero_progress_write_fails_without_retry_or_flush(self):
        app = SerialHardwareMixin()
        app.ser_lock = threading.Lock()
        app.log_esp = Mock()
        app.ser = Mock()
        app.ser.write.return_value = 0
        self.assertFalse(app._write_serial_cmd_sync("1R"))
        self.assertEqual(app.ser.write.call_count, 1)
        app.ser.flush.assert_not_called()

    def test_short_writes_complete_exactly_one_routing_packet(self):
        for cmd in sorted(ROUTING_OP_CMDS):
            with self.subTest(cmd=cmd):
                app = SerialHardwareMixin()
                app.ser_lock = threading.Lock()
                app.log_esp = Mock()
                app.ser = Mock()
                chunks = []
                accepted = bytearray()

                def short_write(data):
                    chunks.append(data)
                    count = min(2, len(data))
                    accepted.extend(data[:count])
                    return count

                app.ser.write.side_effect = short_write
                self.assertTrue(app._write_serial_cmd_sync(cmd))
                self.assertGreater(len(chunks), 1)
                self.assertEqual(chunks[0], bytes(accepted))
                for previous, following in zip(chunks, chunks[1:]):
                    self.assertEqual(following, previous[2:])
                app.ser.flush.assert_called_once_with()
                ok, payload = decode_serial_cmd(bytes(accepted).decode())
                self.assertTrue(ok)
                base, op_id = split_routing_op_id(payload)
                self.assertEqual(base, cmd)
                self.assertTrue(op_id)

    def test_failure_midpacket_stops_without_retry_or_flush(self):
        app = SerialHardwareMixin()
        app.ser_lock = threading.Lock()
        app.log_esp = Mock()
        app.ser = Mock()
        calls = []

        def failing_write(data):
            calls.append(data)
            if len(calls) == 1:
                return 2
            return 0

        app.ser.write.side_effect = failing_write
        self.assertFalse(app._write_serial_cmd_sync("1R"))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1], calls[0][2:])
        app.ser.flush.assert_not_called()

    def test_invalid_write_counts_fail_explicitly(self):
        for count in (-1, 1000):
            with self.subTest(count=count):
                app = SerialHardwareMixin()
                app.ser_lock = threading.Lock()
                app.log_esp = Mock()
                app.ser = Mock()
                app.ser.write.return_value = count
                self.assertFalse(app._write_serial_cmd_sync("1R"))
                self.assertEqual(app.ser.write.call_count, 1)
                app.ser.flush.assert_not_called()

    @staticmethod
    def _stream_decoder():
        raw = bytearray()
        accepted = []

        def feed(data):
            for byte in data:
                if byte in (10, 13):
                    if raw:
                        ok, payload = decode_serial_cmd(raw.decode("utf-8", errors="ignore") + "\n")
                        if ok:
                            accepted.append(payload)
                        raw.clear()
                else:
                    raw.append(byte)

        return raw, accepted, feed

    def test_partial_route_failure_does_not_swallow_next_conveyor_command(self):
        for failure in ("two_bytes", "minus_newline"):
            with self.subTest(failure=failure):
                app = SerialHardwareMixin()
                app.ser_lock = threading.Lock()
                app.log_esp = Mock()
                app.ser = Mock()
                raw, accepted, feed = self._stream_decoder()
                calls = {"n": 0}

                def failing_write(data):
                    calls["n"] += 1
                    if failure == "two_bytes":
                        count = 2 if calls["n"] == 1 else 0
                    else:
                        count = len(data) - 1
                    if count > 0:
                        feed(data[:count])
                    return count

                app.ser.write.side_effect = failing_write
                self.assertFalse(app._write_serial_cmd_sync("1R"))
                self.assertEqual(accepted, [])

                def healthy_write(data):
                    feed(data)
                    return len(data)

                app.ser.write.side_effect = healthy_write
                self.assertTrue(app._write_serial_cmd_sync("CONV_OFF"))
                self.assertEqual(accepted, ["CONV_OFF"])
                self.assertFalse(any(str(payload).startswith("1R") for payload in accepted))
                self.assertEqual(bytes(raw), b"")

    def test_partial_resync_failure_keeps_port_marked_for_resync(self):
        app = SerialHardwareMixin()
        app.ser_lock = threading.Lock()
        app.log_esp = Mock()
        app.ser = Mock()
        raw, accepted, feed = self._stream_decoder()
        calls = {"n": 0}

        def failing_write(data):
            calls["n"] += 1
            if calls["n"] == 1:
                feed(data[:2])
                return 2
            return 0

        app.ser.write.side_effect = failing_write
        self.assertFalse(app._write_serial_cmd_sync("1R"))

        resync_writes = []

        def partial_resync_write(data):
            resync_writes.append(data)
            if len(resync_writes) == 1:
                feed(data[:1])
                return 1
            return 0

        app.ser.write.side_effect = partial_resync_write
        self.assertFalse(app._write_serial_cmd_sync("CONV_OFF"))
        self.assertEqual(accepted, [])
        self.assertTrue(all(b"CONV_OFF" not in data for data in resync_writes))

        def healthy_write(data):
            feed(data)
            return len(data)

        app.ser.write.side_effect = healthy_write
        self.assertTrue(app._write_serial_cmd_sync("CONV_OFF"))
        self.assertEqual(accepted, ["CONV_OFF"])
        self.assertEqual(bytes(raw), b"")

    @patch("booksort.hardware.serial_mixin.time.sleep")
    def test_partial_timeout_retries_same_packet_after_resync(self, _sleep):
        app = SerialHardwareMixin()
        app.ser_lock = threading.Lock()
        app.log_esp = Mock()
        app.ser = Mock()
        raw, accepted, feed = self._stream_decoder()
        calls = {"n": 0}

        def flaky_write(data):
            calls["n"] += 1
            if calls["n"] == 1:
                feed(data[:2])
                return 2
            if calls["n"] == 2:
                raise serial.SerialTimeoutException()
            feed(data)
            return len(data)

        app.ser.write.side_effect = flaky_write
        self.assertTrue(app._write_serial_cmd_sync("1R"))
        self.assertEqual(len(accepted), 1)
        base, op_id = split_routing_op_id(accepted[0])
        self.assertEqual(base, "1R")
        self.assertTrue(op_id)
        self.assertEqual(bytes(raw), b"")

    def test_switching_to_fresh_port_never_emits_resync_junk(self):
        app = SerialHardwareMixin()
        app.ser_lock = threading.Lock()
        app.log_esp = Mock()
        raw, accepted, feed = self._stream_decoder()
        old_port = Mock()
        old_calls = {"n": 0}

        def failing_write(data):
            old_calls["n"] += 1
            return 2 if old_calls["n"] == 1 else 0

        old_port.write.side_effect = failing_write
        app.ser = old_port
        self.assertFalse(app._write_serial_cmd_sync("1R"))
        raw.clear()
        accepted.clear()

        new_port = Mock()

        def healthy_write(data):
            feed(data)
            return len(data)

        new_port.write.side_effect = healthy_write
        app.ser = new_port
        self.assertTrue(app._write_serial_cmd_sync("CONV_OFF"))
        self.assertEqual(accepted, ["CONV_OFF"])
        self.assertEqual(bytes(raw), b"")
        for call in new_port.write.call_args_list:
            self.assertNotIn(b"!\n", call.args[0])
        self.assertIsNone(getattr(app, "_serial_resync_port", None))

    def test_old_ports_not_retained_across_many_reconnects(self):
        app = SerialHardwareMixin()
        app.ser_lock = threading.Lock()
        app.log_esp = Mock()
        refs = []
        for _ in range(50):
            port = Mock()
            state = {"first": True}

            def partial_fail(data, state=state):
                if state["first"]:
                    state["first"] = False
                    return min(2, len(data))
                return 0

            port.write.side_effect = partial_fail
            app.ser = port
            self.assertFalse(app._write_serial_cmd_sync("1R"))
            refs.append(weakref.ref(port))
            del port
        fresh = Mock()
        raw, accepted, feed = self._stream_decoder()

        def healthy_write(data):
            feed(data)
            return len(data)

        fresh.write.side_effect = healthy_write
        app.ser = fresh
        self.assertTrue(app._write_serial_cmd_sync("CONV_OFF"))
        self.assertEqual(accepted, ["CONV_OFF"])
        del fresh
        gc.collect()
        self.assertTrue(all(ref() is None for ref in refs))
        self.assertNotIn("_serial_resync_ports", vars(app))
