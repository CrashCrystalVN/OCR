import shutil
import tempfile
import unittest

from booksort.web import server_app as ds
from booksort.library import db as ldb
from booksort.core.config import collect_app_config


class TestWebUiMode(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="booksort_webui_")
        self.db = ldb.LibraryDB(base_dir=self.tmp_dir)
        self.app = ds.create_app(db=self.db)
        self.client = self.app.test_client()

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_default_serves_refined_ui(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('data-ui-mode="refined"', html)

        mode_resp = self.client.get("/api/web-ui-mode")
        self.assertEqual(mode_resp.status_code, 200)
        self.assertEqual(mode_resp.get_json().get("mode"), "refined")

    def test_toggle_classic_and_back(self):
        r_put = self.client.put("/api/web-ui-mode", json={"mode": "classic"})
        self.assertEqual(r_put.status_code, 200)
        self.assertEqual(r_put.get_json().get("mode"), "classic")

        html_classic = self.client.get("/").get_data(as_text=True)
        self.assertNotIn('data-ui-mode="refined"', html_classic)

        # Query param ?ui=refined overrides saved classic config
        html_override = self.client.get("/?ui=refined").get_data(as_text=True)
        self.assertIn('data-ui-mode="refined"', html_override)

        r_put2 = self.client.put("/api/web-ui-mode", json={"mode": "refined"})
        self.assertEqual(r_put2.status_code, 200)
        self.assertIn('data-ui-mode="refined"', self.client.get("/").get_data(as_text=True))

        # Query param ?ui=classic overrides saved refined config
        self.assertNotIn('data-ui-mode="refined"', self.client.get("/?ui=classic").get_data(as_text=True))

    def test_invalid_mode_returns_400(self):
        r = self.client.put("/api/web-ui-mode", json={"mode": "unknown"})
        self.assertEqual(r.status_code, 400)

    def test_collect_app_config_persists_web_ui_mode(self):
        class _DummyApp:
            config = {}
            web_ui_mode = "classic"
            app_ui_mode = "classic"

        cfg = collect_app_config(_DummyApp(), None, None, None, None)
        self.assertEqual(cfg.get("web_ui_mode"), "classic")
        self.assertEqual(cfg.get("app_ui_mode"), "classic")

        class _DummyAppRefined:
            config = {}
            web_ui_mode = "refined"
            app_ui_mode = "refined"

        cfg2 = collect_app_config(_DummyAppRefined(), None, None, None, None)
        self.assertEqual(cfg2.get("web_ui_mode"), "refined")
        self.assertEqual(cfg2.get("app_ui_mode"), "refined")


if __name__ == "__main__":
    unittest.main()
