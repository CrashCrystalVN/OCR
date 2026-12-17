"""The opt-in detector must never replace the full reader globally."""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from booksort.vision import local_models as models


class FastCPU(unittest.TestCase):
    def test_routing(self):
        base = SimpleNamespace()
        self.assertIs(models.reader_for_mode(base, "mode1", "fast"), base)
        base._fast_cpu_mode1 = object()
        for mode in ("mode1", "mode2", "mode3", "mode4", "mode5", "mode6"):
            for engine in ("fast", "hybrid", "gemini"):
                with self.subTest(mode=mode, engine=engine):
                    expected = base._fast_cpu_mode1 if (mode, engine) == ("mode1", "fast") else base
                    self.assertIs(models.reader_for_mode(base, mode, engine), expected)

    def test_cap_and_recognition(self):
        net = Mock()
        wrapped = models._LimitedReader(net)
        for size, expected in ((None, 384), (768, 384), (256, 256)):
            wrapped.readtext("frame", detail=0, **({} if size is None else {"canvas_size": size}))
            net.readtext.assert_called_with("frame", detail=0, canvas_size=expected)
        self.assertIs(wrapped.recognize, net.recognize)

    def test_opt_in_and_fallback(self):
        for gpu, flag, calls in ((True, "1", 0), (False, "", 0), (False, "1", 1)):
            base = SimpleNamespace()
            log = Mock()
            easy = SimpleNamespace(Reader=Mock(return_value=base))
            with (
                patch.dict(sys.modules, {"easyocr": easy, "torch": SimpleNamespace()}),
                patch.dict(os.environ, BOOKSORT_CPU_FAST_MODE1=flag),
                patch.object(models, "training_path", return_value=SimpleNamespace(is_file=lambda: False)),
                patch.object(models, "_build_fast_reader", side_effect=ValueError("unsupported")) as build,
            ):
                reader, _ = models.load_reader(".", gpu, log)
                self.assertEqual(build.call_count, calls)
                self.assertIs(models.reader_for_mode(reader, "mode1", "fast"), base)

    def test_fusion_keeps_base_detector_and_values(self):
        try:
            import torch
            from torch import nn
        except ImportError:
            self.skipTest("Requires PyTorch")
        detector = nn.Sequential(nn.Conv2d(3, 5, 3), nn.BatchNorm2d(5), nn.ReLU()).eval()
        base = SimpleNamespace(detector=detector, recognizer=object())
        fast = models._build_fast_reader(base)
        self.assertIs(base.detector, detector)
        self.assertIsInstance(detector[1], nn.BatchNorm2d)
        self.assertIsInstance(fast.detector[1], nn.Identity)
        self.assertIs(fast.recognizer, base.recognizer)
        sample = torch.linspace(0, 1, 3 * 32 * 32).reshape(1, 3, 32, 32)
        with torch.inference_mode():
            torch.testing.assert_close(fast.detector(sample), detector(sample), rtol=1e-5, atol=1e-6)
