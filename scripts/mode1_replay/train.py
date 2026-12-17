"""Train a small auxiliary grade reader using only generated characters. No scan labels."""

import argparse
from pathlib import Path
import random
import os
import cv2
import numpy as np
from PIL import ImageFont, Image, ImageDraw
import torch
from torch import nn


def model():
    return nn.Sequential(
        nn.Conv2d(1, 12, 3, padding=1),
        nn.ReLU(),
        nn.MaxPool2d(2),
        nn.Conv2d(12, 24, 3, padding=1),
        nn.ReLU(),
        nn.MaxPool2d(2),
        nn.Conv2d(24, 32, 3, padding=1),
        nn.ReLU(),
        nn.MaxPool2d(2),
        nn.Flatten(),
        nn.Linear(512, 64),
        nn.ReLU(),
        nn.Dropout(0.1),
        nn.Linear(64, 4),
    )


def generate(n, seed, font_dir):
    rng = random.Random(seed)
    noise = np.random.default_rng(seed)
    fonts = [
        ImageFont.truetype(str(font_dir / (name + ".ttf")), 52)
        for name in (
            "arial",
            "arialbd",
            "calibri",
            "calibrib",
            "tahoma",
            "tahomabd",
            "segoeui",
            "segoeuib",
            "verdana",
            "verdanab",
            "timesbd",
            "trebucbd",
        )
        if (font_dir / (name + ".ttf")).is_file()
    ]
    if not fonts:
        raise FileNotFoundError(font_dir)
    y, x = np.mgrid[:32, :32]
    data = np.empty((n, 1, 32, 32), np.float32)
    target = np.zeros(n, np.int64)
    negatives = [
        "",
        "1",
        "2",
        "0",
        "00",
        "01",
        "10A",
        "21",
        "20",
        "13",
        "19",
        "99",
        "11A",
        "100",
        "7",
        "9",
        "8",
        "3",
        "4",
        "C",
        "T",
        "O",
        "I",
        "A",
        "S",
        "B",
        "H",
        "V",
    ]
    for i in range(n):
        k = rng.choice([0, 0, 0, 1, 2, 3])
        font = rng.choice(fonts)
        label = str(k + 9) if k else rng.choice(negatives)
        canvas = Image.new("L", (180, 100), 0)
        draw = ImageDraw.Draw(canvas)
        draw.text((90, 50), label, fill=255, font=font, anchor="mm")
        array = np.asarray(canvas)
        bp = cv2.boundingRect(array)
        arr = array[bp[1] : bp[1] + bp[3], bp[0] : bp[0] + bp[2]] if bp[2] else array
        height = rng.uniform(10, 18)
        width = min(25.0, max(4.0, height * arr.shape[1] / arr.shape[0] * rng.uniform(0.82, 1.06)))
        plane = np.zeros((64, 64), np.float32)
        ww, hh = int(2 * width), int(2 * height)
        cx, cy = 32 + rng.randint(-4, 4), 32 + rng.randint(-5, 4)
        plane[cy - hh // 2 : cy - hh // 2 + hh, cx - ww // 2 : cx - ww // 2 + ww] = cv2.resize(arr, (ww, hh), interpolation=cv2.INTER_AREA)
        if not k and rng.random() < 0.35:
            for _ in range(rng.randint(1, 5)):
                cv2.line(plane, (rng.randrange(64), rng.randrange(64)), (rng.randrange(64), rng.randrange(64)), 255, rng.randrange(1, 10))
        angle = rng.uniform(-29, 29)
        plane = cv2.warpAffine(plane, cv2.getRotationMatrix2D((32, 32), angle, 1), (64, 64))
        plane = cv2.resize(plane, (32, 32), interpolation=cv2.INTER_AREA)
        plane = cv2.GaussianBlur(plane, (7, 7), rng.uniform(0.25, 1.55))
        if rng.random() < 0.74:
            kernel = np.zeros((15, 15), np.float32)
            dx = rng.randint(1, 6)
            dy = rng.randint(-1, 1)
            cv2.line(kernel, (7 - dx, 7 - dy), (7 + dx, 7 + dy), 1, 1)
            plane = cv2.filter2D(plane, -1, kernel / kernel.sum())
        plane = np.power(np.clip(plane / max(5, float(plane.max())), 0, 1), rng.uniform(0.55, 1.45)) * 255
        plane += noise.normal(0, rng.uniform(1, 18), plane.shape)
        plane += (x - 16) * rng.uniform(-2.2, 2.2) + (y - 16) * rng.uniform(-2, 2)
        if rng.random() < 0.5:
            plane = plane[::-1, ::-1]
        plane[(x - 15.5) ** 2 + (y - 15.5) ** 2 > rng.uniform(12.8, 15) ** 2] = 0
        data[i, 0] = plane / 255.0
        target[i] = k
    return torch.from_numpy(data), torch.from_numpy(target)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--fonts", type=Path, default=Path(os.getenv("WINDIR", "C:/Windows")) / "Fonts")
    parser.add_argument("--samples", type=int, default=24000)
    args = parser.parse_args()
    if args.out.exists():
        raise FileExistsError(args.out)
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    torch.manual_seed(729)
    train, y = generate(args.samples, 709, args.fonts)
    val, vy = generate(1600, 901, args.fonts)
    clf = model()
    opt = torch.optim.AdamW(clf.parameters(), lr=0.0025)
    for epoch in range(16):
        clf.train()
        for ix in torch.randperm(len(train)).split(128):
            loss = nn.functional.cross_entropy(clf(train[ix]), y[ix])
            opt.zero_grad()
            loss.backward()
            opt.step()
        clf.eval()
        with torch.inference_mode():
            score = float((clf(val).argmax(1) == vy).float().mean())
        print(epoch, score, flush=True)
    torch.save(clf.state_dict(), args.out)


if __name__ == "__main__":
    main()
