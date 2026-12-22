"""State transitions for the compact scanner without a camera or serial port."""
import unittest
from unittest.mock import Mock

from booksort.ui.desktop_app import ModernBookSortApp


class StationTests(unittest.TestCase):
    def setUp(self):
        app = self.app = ModernBookSortApp.__new__(ModernBookSortApp)
        app._camera_hint = Mock()
        app._camera_heading = Mock()
        app.ref_btn_scan = Mock()
        app.ref_btn_conv = Mock()
        app._station_manual_buttons = [Mock() for _ in range(4)]

    def test_camera_off_live_stale_recovered(self):
        app = self.app
        app.cam_run, app.latest_frame, app.latest_frame_ts = False, None, 0
        app._update_station_camera(10)
        self.assertEqual(app.ref_btn_scan.configure.call_args.kwargs["state"], "disabled")
        app.cam_run, app.latest_frame, app.latest_frame_ts = True, object(), 10
        app._update_station_camera(10.1)
        app._camera_hint.place_forget.assert_called_once()
        self.assertEqual(app.ref_btn_scan.configure.call_args.kwargs["state"], "normal")
        app._update_station_camera(18)
        self.assertEqual(app._station_camera_state, "stale")
        self.assertEqual(app.ref_btn_scan.configure.call_args.kwargs["state"], "disabled")
        app.latest_frame_ts = 18
        app._update_station_camera(18.1)
        self.assertEqual(app._station_camera_state, "live")

    def test_stop_available_while_running(self):
        app = self.app
        for connected, running in [(False, False), (True, False), (True, True), (False, True)]:
            app._update_station_conveyor(connected, running)
            options = app.ref_btn_conv.configure.call_args.kwargs
            self.assertEqual(options["state"], "normal" if connected or running else "disabled")
            for button in app._station_manual_buttons:
                self.assertEqual(button.configure.call_args.kwargs["state"], "normal" if connected else "disabled")

    def test_long_titles(self):
        self.assertEqual(self.app._station_excerpt("Vật\nLí 10", 20), "Vật Lí 10")
        self.assertEqual(self.app._station_excerpt("1234567", 5), "1234…")

