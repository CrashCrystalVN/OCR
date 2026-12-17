import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from booksort.ui.station_monitor import StationMonitor, station_summary


class StationMonitorTests(unittest.TestCase):
    def test_window_and_latency(self):
        result = station_summary([{"t_cmd": 9000}] + [{"t_cmd": i} for i in range(1, 101)])
        self.assertEqual((result["count"], result["p95"], result["under"]), (100, 95, 100))

    def test_no_measurements(self):
        result = station_summary([{}, {"t_cmd": -1}, {"t_cmd": "?"}, {"t_cmd": 0}])
        self.assertIsNone(result["p95"])
        self.assertEqual(result["durations"], [])

    def test_threshold_and_sources(self):
        rows = [{"t_cmd": 499, "via": "EasyOCR"}, {"t_cmd": 500, "via": "OpenRouter"}]
        data = station_summary(rows)
        self.assertEqual(data["under"], 1)
        self.assertEqual(data["sources"], {"T1_LOCAL": 1, "T2_CLOUD": 1})

    def test_signal_expiry_and_disconnect(self):
        panel = StationMonitor.__new__(StationMonitor)
        panel._version = panel.device = None
        panel._paint_board = Mock()
        app = SimpleNamespace(_station_connected=True, _monitor_running=True, history=[],
                              _monitor_queues=["1", "2"], scans_lock=threading.Lock(),
                              _total_scans_count=0, sensor_flash_until={"s1": 23})
        panel.refresh(app, 22)
        self.assertEqual(panel.device[2], (False, True, False))
        panel.refresh(app, 22.5)
        panel._paint_board.assert_called_once()
        panel.refresh(app, 23)
        self.assertFalse(any(panel.device[2]))
        app._station_connected = False
        panel.refresh(app, 24)
        self.assertEqual(panel.device, (False, None, (False, False, False), (None, None)))

    def test_demo_runs_before_database_and_device_setup(self):
        from unittest.mock import patch
        import booksort_launcher as launcher

        with patch.object(launcher.sys, "argv", ["BookSortAI.exe", "--demo"]), \
                patch.object(launcher.multiprocessing, "freeze_support"), \
                patch.object(launcher, "_resolve_data_dir", side_effect=AssertionError("real data")), \
                patch("booksort.ui.station_monitor.show_demo") as demo:
            launcher.main()
            demo.assert_called_once_with()
