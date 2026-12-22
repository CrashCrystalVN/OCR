"""Run standalone in the project root. Simulate serial output and disable external network access."""


def main():
    import argparse, csv, time, queue, threading, sys, os, tempfile, socket
    from pathlib import Path

    temp = tempfile.TemporaryDirectory()
    os.environ["BOOKSORT_DATA_DIR"] = temp.name
    os.environ["BOOKSORT_DISABLE_REAL_DB_LOG"] = "1"

    def offline(*a, **k):
        raise OSError("offline")

    socket.socket.connect = offline
    sys.path.insert(0, ".")
    if "--cpu" in sys.argv:
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
    import cv2, numpy as np, torch
    from booksort.ui import desktop_app as ui
    from booksort.ocr import core as core
    from booksort.vision.local_models import load_reader
    from types import SimpleNamespace
    from audit import scenario_image
    from badge import read_grade
    from train import model
    from unittest.mock import patch
    from booksort.vision.classification_mixin import ClassificationPipelineMixin

    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", choices=("original", "blur", "jpeg", "light", "dark"), default="original")
    parser.add_argument("--threshold", type=float, default=0.8)
    parser.add_argument("images", type=Path)
    parser.add_argument("labels", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--budget", type=float, default=0.45)
    parser.add_argument("--limit", type=int, default=1000)
    parser.add_argument("--threads", type=int, default=6)
    parser.add_argument("--require-cuda", action="store_true")
    parser.add_argument("--cpu", action="store_true")
    parser.add_argument("--canvas", type=int, choices=(320, 352, 384, 448, 512), default=384)
    parser.add_argument("--no-fuse", action="store_true")
    parser.add_argument("--no-badge", action="store_true")
    args = parser.parse_args()
    if args.cpu and args.require_cuda:
        parser.error("Cannot request CPU and CUDA together")
    if args.limit < 1 or args.threads < 1 or not 0 <= args.threshold <= 1:
        parser.error("Expected positive limit and thread count, and threshold in [0, 1]")
    if args.report.exists():
        parser.error("Output file exists")

    torch.set_num_threads(args.threads)
    cv2.setNumThreads(1)
    gpu = torch.cuda.is_available()
    if args.require_cuda and not gpu:
        raise RuntimeError("CUDA unavailable")
    print("device", torch.cuda.get_device_name(0) if gpu else "CPU")
    net = model()
    net.load_state_dict(torch.load(Path(__file__).with_name("badge.pth"), map_location="cpu", weights_only=True))
    net.eval()
    reader, _ = load_reader(Path.cwd(), gpu, print, offline=True)
    if not gpu and not args.no_fuse:
        from torch import nn
        from torch.nn.utils import fuse_conv_bn_eval

        detector = reader.detector
        count = 0
        for seq in list(detector.modules()):
            if type(seq) is not nn.Sequential:
                continue
            layers = list(seq.named_children())
            for (k, conv), (j, norm) in zip(layers, layers[1:]):
                if type(conv) is nn.Conv2d and type(norm) is nn.BatchNorm2d:
                    setattr(seq, k, fuse_conv_bn_eval(conv, norm))
                    setattr(seq, j, nn.Identity())
                    count += 1
        detector.to(memory_format=torch.channels_last)
        print("Fused pairs", count)

    read = reader.readtext

    def limited(image, *pos, **kw):
        kw["canvas_size"] = min(kw.get("canvas_size", 2560), args.canvas)
        return read(image, *pos, **kw)

    reader.readtext = limited
    cnn = core.CoverCNNClassifier()
    if not cnn.warmup():
        raise RuntimeError("CoverCNN failed to load. Check training_easyocr/cover_mobilenetv3.pth")
    with args.labels.open(encoding="utf-8-sig") as source:
        labels = list(csv.DictReader(source))[: args.limit]
    if not labels:
        raise ValueError("Empty label file")
    for row in labels:
        image_path = (args.images / row["file"]).resolve()
        if not image_path.is_relative_to(args.images.resolve()) or not image_path.is_file():
            raise ValueError("Missing or invalid image: " + row["file"])
    reader.readtext(cv2.imdecode(np.fromfile(args.images / labels[0]["file"], np.uint8), 1), canvas_size=512, detail=0)
    data = []
    with args.report.open("x", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "file",
                "grade",
                "expected",
                "decision",
                "via",
                "correct",
                "cmd_ms",
                "total_ms",
                "ocr_ms",
                "badge",
                "before_badge",
                "badge_ms",
                "type",
                "scenario",
                "commands",
                "device",
                "canvas",
            ]
        )
        for i, row in enumerate(labels):
            frame = cv2.imdecode(np.fromfile(args.images / row["file"], np.uint8), 1)
            if frame is None:
                raise ValueError(row["file"])
            frame = scenario_image(frame, args.scenario)
            a = ui.ModernBookSortApp.__new__(ui.ModernBookSortApp)
            a.ai_engine = "fast"
            a.active_mode = "mode1"
            a.scan_zone = "bottom"
            a.scan_zone_frac = 0.52
            a.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
            a.config = {"web_lookup": False}
            if args.budget > 0:
                a.ocr_book_budget_s = args.budget
            a.tracking_active = False
            a.tracked_roi_full = None
            a.scan_seq = 0
            a.last_scan = None
            a.history = []
            a.scans_lock = threading.Lock()
            a.models_ready = threading.Event()
            a.models_ready.set()
            a.ui_q = queue.Queue()
            a.cover_cnn = cnn
            a.reader = reader
            a.store = SimpleNamespace(lookup=lambda *x: None)
            a.ml = SimpleNamespace(predict=lambda *x: None)
            a._append_scan_log = lambda *x: None
            a.log_ai = lambda msg: None
            a._get_frame = lambda: (frame, 1)
            a._get_frame_after = lambda *x, **kw: (None, 1)
            sent = []

            def send(cmd):
                sent.append((cmd, time.perf_counter()))
                return True

            # The pipeline calls its class method directly. Patch only in this offline process for one frame.
            original_commit = a._commit_book_scan
            trace = {}

            def decide(app, route, text, via, *rest, **kw):
                if app is not a:
                    raise RuntimeError("Unexpected scan during replay")
                trace["before"] = route
                if not args.no_badge and route in ("1R", "2R", "PASS") and str(via).startswith("CoverCNN"):
                    start = time.perf_counter()
                    grade = read_grade(net, frame, threshold=args.threshold)
                    trace["ms"] = round((time.perf_counter() - start) * 1000, 3)
                    trace["grade"] = grade
                    revised = {"10": "1R", "11": "2R", "12": "PASS"}.get(grade, route)
                    if revised != route:
                        via = str(via) + " + badge " + grade
                        route = revised
                return original_commit(route, text, via, *rest, **kw)

            a.send_cmd = send
            with patch.object(ClassificationPipelineMixin, "_commit_book_scan", decide):
                trigger = time.monotonic()
                t = time.perf_counter()
                a._process_book(pre_frame=frame, pre_fid=1, from_esp=True, trigger_ts=trigger)
            total = round((time.perf_counter() - t) * 1000, 2)
            s = a.last_scan or {}
            expected = {"10": "1R", "11": "2R", "12": "PASS"}.get(row["expected_grade"], "") if row.get("type", "belt") == "belt" else ""
            cmd, ts = sent[-1] if sent else ("NONE", time.perf_counter())
            pred = cmd.split("@")[0]
            if not args.no_badge and pred in ("1R", "2R", "PASS") and str(s.get("via", "")).startswith("CoverCNN") and "ms" not in trace:
                raise RuntimeError("Badge check bypassed at row %d" % (i + 1))
            result = [
                row["file"],
                row["expected_grade"],
                expected,
                pred,
                s.get("via"),
                int(pred == expected) if expected else "",
                round((ts - t) * 1000, 2),
                total,
                s.get("ocr_ms"),
            ]
            result.extend(
                [
                    trace.get("grade", ""),
                    trace.get("before", pred),
                    trace.get("ms", ""),
                    row.get("type", "belt"),
                    args.scenario,
                    len(sent),
                    "cuda" if gpu else "cpu",
                    args.canvas,
                ]
            )
            data.append(result)
            w.writerow(result)
            f.flush()
    valid = [r for r in data if r[2]]
    for name, rows in [("all", data), ("labeled", valid)]:
        if not rows:
            continue
        ms = np.array([r[6] for r in rows])
        print(
            name,
            len(rows),
            "P50/P95/max",
            np.round(np.percentile(ms, [50, 95, 100]), 2),
            "under500",
            sum(r[6] < 500 and r[14] == 1 for r in rows),
        )
    print("correct", sum(r[5] for r in valid), "of", len(valid), "correct_under500", sum(r[5] and r[6] < 500 and r[14] == 1 for r in valid))
    print(
        "fixed",
        sum(r[10] != r[2] and r[5] for r in valid),
        "harmed",
        sum(r[10] == r[2] and not r[5] for r in valid),
        "missing_or_multiple",
        sum(r[14] != 1 for r in data),
    )


if __name__ == "__main__":
    main()
