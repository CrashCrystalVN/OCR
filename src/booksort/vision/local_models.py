"""Local OCR assets and an offline smoke test, shared by desktop and packaged launcher."""

from pathlib import Path

import json

import os

import sys

import time

import traceback



EASYOCR_FILES = ("craft_mlt_25k.pth", "latin_g2.pth")





def training_path(name, data_dir):

    paths = [Path(data_dir), Path(getattr(sys, "_MEIPASS", "") or Path(__import__("booksort.core.paths", fromlist=["project_root"]).project_root()))]

    for base in paths:

        candidate = base / "training_easyocr" / name

        if candidate.is_file():

            return candidate

    return paths[0] / "training_easyocr" / name





def easyocr_dir(data_dir):

    for folder in (Path(data_dir) / "training_easyocr" / "base",

                   Path(getattr(sys, "_MEIPASS", "") or Path(__import__("booksort.core.paths", fromlist=["project_root"]).project_root())) / "training_easyocr" / "base",

                   Path(os.environ.get("EASYOCR_MODULE_PATH") or Path.home() / ".EasyOCR") / "model"):

        if all((folder / f).is_file() for f in EASYOCR_FILES):

            return folder

    return None





class _LimitedReader:

    """Limit CRAFT only for this copy. Keep recognition weights shared."""

    def __init__(self, reader):

        self._reader = reader



    def readtext(self, image, **kwargs):

        kwargs["canvas_size"] = min(384, int(kwargs.get("canvas_size") or 384))

        return self._reader.readtext(image, **kwargs)



    def __getattr__(self, name):

        return getattr(self._reader, name)





def _build_fast_reader(reader):

    from copy import copy, deepcopy

    import torch

    from torch import nn

    from torch.nn.utils import fuse_conv_bn_eval



    # Work on a private detector so other modes and failure paths retain the original.

    fast = copy(reader)

    detector = deepcopy(reader.detector).eval()

    pairs = 0

    for seq in list(detector.modules()):

        if type(seq) is not nn.Sequential:

            continue

        layers = list(seq.named_children())

        for (a, conv), (b, norm) in zip(layers, layers[1:], strict=False):

            if type(conv) is nn.Conv2d and type(norm) is nn.BatchNorm2d:

                setattr(seq, a, fuse_conv_bn_eval(conv, norm))

                setattr(seq, b, nn.Identity())

                pairs += 1

    if not pairs:

        raise ValueError("Detector không có cặp Conv2d và BatchNorm2d phù hợp")

    fast.detector = detector.to(memory_format=torch.channels_last)

    return _LimitedReader(fast)





def reader_for_mode(reader, mode, engine):

    if mode == "mode1" and engine == "fast":

        return getattr(reader, "__dict__", {}).get("_fast_cpu_mode1", reader)

    return reader









def load_reader(data_dir, gpu, log, offline=False):

    import easyocr

    import torch



    directory = easyocr_dir(data_dir)

    options = {}

    if directory:

        options["model_storage_directory"] = str(directory)

    if offline or directory:

        options["download_enabled"] = False

    reader = easyocr.Reader(["vi", "en"], gpu=gpu, quantize=False, **options)

    ft = training_path("latin_g2_finetuned.pth", data_dir)

    label = "mặc định"

    if ft.is_file():

        try:

            net = getattr(reader.recognizer, "module", reader.recognizer)

            state = torch.load(str(ft), map_location="cpu", weights_only=True)

            # load_state_dict can copy some tensors before reporting mismatched keys.

            original = net.state_dict()

            if set(state) != set(original) or any(state[k].shape != v.shape for k, v in original.items()):

                raise ValueError("Trọng số không khớp với bộ nhận dạng latin_g2")

            net.load_state_dict(state)

            label = "đã tinh chỉnh"

            log("[OK] Đã nạp latin_g2_finetuned.pth")

        except Exception as exc:

            if offline:

                raise

            log(f"[CẢNH BÁO] Không nạp được trọng số tinh chỉnh: {exc}")

    elif offline:

        raise FileNotFoundError(ft)

    if not gpu and os.environ.get("BOOKSORT_CPU_FAST_MODE1") == "1":

        try:

            fast = _build_fast_reader(reader)

            import numpy as np

            fast.readtext(np.zeros((128, 128, 3), dtype=np.uint8), detail=0)

            reader._fast_cpu_mode1 = fast

            log("[CPU] Mode 1 Fast dùng CRAFT 384 px, ngân sách tối đa 450 ms.")

        except Exception as exc:

            if offline:

                raise

            log(f"Không bật được CRAFT 384 px, tiếp tục dùng bộ đọc gốc ({exc})")

    return reader, label





def run_check(report_path, sample_path=None):

    """Run without creating a library, starting a camera, opening COM or downloading models."""

    report = {"ok": False}

    started = time.perf_counter()

    try:

        import cv2

        import numpy as np

        import torch

        from booksort.ocr import core as core

        gpu = torch.cuda.is_available()

        report["device"] = torch.cuda.get_device_name(0) if gpu else "CPU"

        report["cuda"] = bool(gpu)

        report["torch"] = str(torch.__version__)

        if sample_path:

            frame = cv2.imdecode(np.fromfile(sample_path, dtype=np.uint8), cv2.IMREAD_COLOR)

            if frame is None:

                raise ValueError("Không đọc được ảnh mẫu")

        else:

            frame = np.full((210, 420, 3), 255, np.uint8)

            cv2.putText(frame, "TOAN 10", (22, 134), cv2.FONT_HERSHEY_SIMPLEX, 2.6, (20, 20, 20), 5)

        reader, weights = load_reader(core.BASE_DIR, gpu, lambda msg: None, offline=True)

        checked = reader_for_mode(reader, "mode1", "fast")

        report["mode1_fast_cpu"] = checked is not reader

        report["easyocr"] = weights

        report["startup_s"] = round(time.perf_counter()-started, 3)

        t0 = time.perf_counter()

        result = checked.readtext(frame, detail=0, canvas_size=512)

        report["easyocr_first_ms"] = round(1000*(time.perf_counter()-t0), 2)

        report["easyocr_lines"] = len(result)

        if not sample_path and not result:

            raise RuntimeError("EasyOCR không nhận được chữ trên mẫu thử")

        cover = core.CoverCNNClassifier()

        if not cover.warmup() or not cover.predict(frame, min_conf=0.0):

            raise RuntimeError("Không chạy được CoverCNN")

        report["cover_cnn"] = True

        from rapidocr_onnxruntime import RapidOCR

        engine = RapidOCR(use_cls=False, intra_op_num_threads=2, inter_op_num_threads=1)

        rows, _ = engine(frame)

        report["rapidocr_lines"] = len(rows or [])

        if not sample_path and not rows:

            raise RuntimeError("RapidOCR không nhận được chữ trên mẫu thử")

        report["ok"] = True

    except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError):

        report["error"] = traceback.format_exc()

    report["total_s"] = round(time.perf_counter()-started, 3)

    with Path(report_path).open("x", encoding="utf-8") as stream:

        json.dump(report, stream, indent=2, ensure_ascii=False)

    return 0 if report["ok"] else 1

