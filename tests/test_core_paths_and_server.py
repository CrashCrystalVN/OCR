# -*- coding: utf-8 -*-
"""Focused unit tests for booksort.core.paths and booksort.web.server."""

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from booksort.core import paths
from booksort.web import server


class TestCorePaths(unittest.TestCase):
    def test_resolve_data_dir_and_templates_dir(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {"BOOKSORT_DATA_DIR": td}, clear=False):
                self.assertEqual(paths.resolve_data_dir(), os.path.abspath(td))
            with patch.dict(os.environ, {"BOOKSORT_DATA_DIR": ""}, clear=False):
                with patch("pathlib.Path.cwd", return_value=paths.Path(td)):
                    self.assertEqual(paths.resolve_data_dir(), paths.project_root())
                    open(os.path.join(td, "config.json"), "w", encoding="utf-8").close()
                    self.assertEqual(paths.resolve_data_dir(), str(paths.Path(td).resolve()))
        self.assertTrue(paths.templates_dir().endswith("web_templates"))

    def test_frozen_project_and_bundle_dirs(self):
        with tempfile.TemporaryDirectory() as td:
            exe_dir = os.path.join(td, "dist", "BookSortAI")
            os.makedirs(exe_dir, exist_ok=True)
            exe_path = os.path.join(exe_dir, "BookSortAI.exe")
            bundle_dir = os.path.join(td, "_mei")
            with patch.object(sys, "frozen", True, create=True), \
                 patch.object(sys, "executable", exe_path, create=True), \
                 patch.object(sys, "_MEIPASS", bundle_dir, create=True):
                self.assertEqual(paths.project_root(), str(paths.Path(exe_dir).resolve()))
                self.assertEqual(paths.resolve_bundle_dir(), bundle_dir)
                open(os.path.join(td, "config.json"), "w", encoding="utf-8").close()
                self.assertEqual(paths.project_root(), str(paths.Path(td).resolve()))


class TestWsgiServerHelper(unittest.TestCase):
    def test_create_wsgi_server_backends_and_fallback(self):
        fake_srv = MagicMock()
        with patch.dict(os.environ, {"BOOKSORT_USE_WERKZEUG": "0"}, clear=False), \
             patch("waitress.server.create_server", return_value=fake_srv) as m_waitress:
            srv, backend = server.create_wsgi_server("127.0.0.1", 0, object(), threads=2)
            self.assertIs(srv, fake_srv)
            self.assertEqual(backend, "waitress")
            self.assertEqual(m_waitress.call_args.kwargs["threads"], 4)

        with patch.dict(os.environ, {"BOOKSORT_USE_WERKZEUG": "1"}, clear=False), \
             patch.object(server, "make_server", return_value=fake_srv) as m_wz:
            srv, backend = server.create_wsgi_server("127.0.0.1", 0, object())
            self.assertIs(srv, fake_srv)
            self.assertEqual(backend, "werkzeug")
            m_wz.assert_called_once()

    def test_run_shutdown_and_thread_helpers(self):
        w_srv = SimpleNamespace(run=MagicMock(), close=MagicMock(side_effect=OSError("closed")))
        server.run_server_forever(w_srv, "waitress")
        w_srv.run.assert_called_once()
        server.shutdown_server(w_srv)
        w_srv.close.assert_called_once()

        wz_srv = SimpleNamespace(
            serve_forever=MagicMock(),
            shutdown=MagicMock(side_effect=OSError("s")),
            server_close=MagicMock(side_effect=OSError("c")),
        )
        t = server.start_server_thread(wz_srv, "werkzeug")
        t.join(timeout=2.0)
        wz_srv.serve_forever.assert_called_once()
        server.shutdown_server(wz_srv)
        wz_srv.shutdown.assert_called_once()
        wz_srv.server_close.assert_called_once()
        server.shutdown_server(None)


if __name__ == "__main__":
    unittest.main()
