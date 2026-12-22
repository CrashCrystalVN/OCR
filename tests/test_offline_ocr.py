"""Checks for deployments with an empty user cache or separate writable data folder."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

from booksort.ocr import core as core
from booksort.vision import local_models


class OfflineModels(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.bundle = self.folder / "bundle"
        self.data = self.folder / "data"
        self.weights = self.bundle / "training_easyocr"
        (self.weights / "base").mkdir(parents=True)
        self.data.mkdir()
        patcher = patch.object(sys, "_MEIPASS", str(self.bundle), create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_user_override_then_packaged_cover(self):
        name = "cover_mobilenetv3.pth"
        (self.weights / name).touch()
        with patch.object(core, "BASE_DIR", str(self.data)):
            self.assertEqual(Path(core.CoverCNNClassifier().weights_path), self.weights / name)
            folder = self.data / "training_easyocr"
            folder.mkdir()
            (folder / name).touch()
            self.assertEqual(Path(core.CoverCNNClassifier().weights_path), folder / name)
            self.assertEqual(core.CoverCNNClassifier("specific.pth").weights_path, "specific.pth")

    def test_empty_cache_and_bundled_easyocr(self):
        for name in local_models.EASYOCR_FILES:
            (self.weights / "base" / name).touch()
        (self.weights / "latin_g2_finetuned.pth").touch()
        net = Mock()
        state = {"a": SimpleNamespace(shape=(42,))}
        net.state_dict.return_value = state
        reader = SimpleNamespace(recognizer=SimpleNamespace(module=net))
        easy = SimpleNamespace(Reader=Mock(return_value=reader))
        torch = SimpleNamespace(load=Mock(return_value=state))
        with patch.dict(sys.modules, {"easyocr": easy, "torch": torch}):
            actual, mode = local_models.load_reader(self.data, False, Mock(), offline=True)
        self.assertIs(reader, actual)
        self.assertEqual(mode, "đã tinh chỉnh")
        self.assertEqual(easy.Reader.call_args.kwargs["model_storage_directory"], str(self.weights / "base"))
        self.assertFalse(easy.Reader.call_args.kwargs["download_enabled"])
        net.load_state_dict.assert_called_once_with(state)

    def test_incompatible_finetune_never_partially_overwrites_reader(self):
        (self.weights / "latin_g2_finetuned.pth").touch()
        net = Mock()
        net.state_dict.return_value = {"x": SimpleNamespace(shape=(1,))}
        easy = SimpleNamespace(Reader=Mock(return_value=SimpleNamespace(recognizer=SimpleNamespace(module=net))))
        torch = SimpleNamespace(load=Mock(return_value={"x": SimpleNamespace(shape=(2,))}))
        with patch.dict(sys.modules, {"easyocr": easy, "torch": torch}):
            _, label = local_models.load_reader(self.data, False, Mock())
            self.assertEqual(label, "mặc định")
            with self.assertRaises(ValueError):
                local_models.load_reader(self.data, False, Mock(), offline=True)
        net.load_state_dict.assert_not_called()
