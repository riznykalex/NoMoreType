#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
compare_features.py: порівняння варіантів зонних ознак (8x8, 16x16, 32x32, розмиття, ваги)
на вашій готовій базі літери. Шрифти не потрібні: використовуються glyphs.npz і meta.jsonl.

Кладіть поруч з letter_database.py та image_search.py.

  python compare_features.py "C:\\...\\letters\\U+042F" --queries 600

Метод: беремо гліф з бази, «псуємо» його (поворот, масштаб, розмиття, шум, низька роздільність),
проганяємо через ВАШУ normalize_query_crop і шукаємо серед усіх гліфів бази.
Правильною вважається відповідь із тим самим glyph_hash (клони з ідентичною формою не штрафуються).
Це відносне порівняння варіантів, а не абсолютна якість на реальних фото.
"""
import argparse
import json
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from image_search import normalize_query_crop
from letter_database import BITMAP_SIZE, extract_features

# (назва, [(розмір_сітки, розмиття_перед_підрахунком, вага_групи), ...])
VARIANTS = [
    ("поточний (8:0.2 + 16:0.8)", [(8, 0, 0.2), (16, 0, 0.8)]),
    ("тільки 8x8", [(8, 0, 1.0)]),
    ("тільки 16x16", [(16, 0, 1.0)]),
    ("тільки 32x32", [(32, 0, 1.0)]),
    ("8 + 16 порівну", [(8, 0, 0.5), (16, 0, 0.5)]),
    ("16 + розмиття 1.0", [(16, 1.0, 1.0)]),
    ("32 + розмиття 2.0", [(32, 2.0, 1.0)]),
    ("8 + 16 + 32 порівну", [(8, 0, 1 / 3), (16, 0, 1 / 3), (32, 0, 1 / 3)]),
    ("16 (розмито 1.0) + 32 (розмито 2.0)", [(16, 1.0, 0.5), (32, 2.0, 0.5)]),
]

SEVERITY = {
    # поворот°, масштаб, розмиття, шум, мін/макс розмір у пікселях перед збільшенням
    "легкі спотворення": dict(rot=2, blur=0.7, noise=5, low=(64, 64)),
    "важкі спотворення": dict(rot=5, blur=1.5, noise=20, low=(24, 40)),
}


def zones(bitmaps, n, blur):
    out = np.empty((len(bitmaps), n * n), np.float32)
    for i, b in enumerate(bitmaps):
        img = Image.fromarray(b)
        if blur:
            img = img.filter(ImageFilter.GaussianBlur(blur))
        out[i] = np.asarray(img.resize((n, n), Image.Resampling.BOX), np.float32).reshape(-1) / 255.0
    return out


def make_query(bitmap, rng, p):
    big = Image.fromarray(bitmap).resize((256, 256), Image.Resampling.BICUBIC)
    # низька роздільність: зменшити й збільшити назад
    lo = int(rng.integers(p["low"][0], p["low"][1] + 1))
    if lo < 64:
        big = big.resize((lo, lo), Image.Resampling.BILINEAR).resize((256, 256), Image.Resampling.BICUBIC)
    angle = rng.uniform(-p["rot"], p["rot"])
    big = big.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=0)
    scale = rng.uniform(0.85, 1.15)
    big = big.resize((max(8, int(big.width * scale)), max(8, int(big.height * scale))), Image.Resampling.BICUBIC)
    sigma = rng.uniform(0, p["blur"]) * (256 / 64)
    if sigma > 0:
        big = big.filter(ImageFilter.GaussianBlur(sigma))
    a = np.asarray(big, np.float32)
    noise = rng.uniform(0, p["noise"])
    if noise > 0:
        a = a + rng.normal(0, noise, a.shape)
    # додаємо поля, щоб рамка була як у користувача (не тісна)
    pad = 12
    canvas = np.zeros((a.shape[0] + 2 * pad, a.shape[1] + 2 * pad), np.float32)
    canvas[pad:-pad, pad:-pad] = a
    img = Image.fromarray(np.clip(canvas, 0, 255).astype(np.uint8))
    # випадкова інверсія полярності: чорне на білому, як на більшості фото
    if rng.random() < 0.7:
        img = Image.fromarray(255 - np.asarray(img))
    return img


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("letter_dir", type=Path, help="папка літери, напр. ...\\letters\\U+042F")
    ap.add_argument("--queries", type=int, default=600)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()

    bitmaps = np.load(args.letter_dir / "glyphs.npz")["bitmaps"]
    meta = [json.loads(l) for l in (args.letter_dir / "meta.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    n = len(bitmaps)
    assert n == len(meta), "glyphs.npz і meta.jsonl мають різну довжину"
    hashes = np.array([m["glyph_hash"] for m in meta])
    aspects = np.array([m["aspect"] for m in meta], np.float32)
    geom = np.stack([extract_features(bitmaps[i], float(aspects[i]))[-4:] for i in range(n)])
    n_unique = len(set(hashes))
    print(f"Гліфів у базі: {n}, унікальних форм: {n_unique} (клонів: {n - n_unique})")

    # еталонні матриці зон (раз на кожну комбінацію розмір+розмиття)
    cache = {}
    t0 = time.time()
    for _, groups in VARIANTS:
        for size, blur, _w in groups:
            if (size, blur) not in cache:
                cache[(size, blur)] = zones(bitmaps, size, blur)
    print(f"Ознаки бази пораховано за {time.time() - t0:.1f} с")

    rng = np.random.default_rng(args.seed)
    ids = rng.choice(n, size=min(args.queries, n), replace=False)

    for sev_name, p in SEVERITY.items():
        hits = {name: np.zeros(3) for name, _ in VARIANTS}
        valid = 0
        for qi in ids:
            try:
                qb, qa = normalize_query_crop(make_query(bitmaps[qi], rng, p))
            except ValueError:
                continue
            valid += 1
            qf_geom = extract_features(qb, qa)[-4:]
            geom_pen = (0.15 * np.abs(np.log(np.maximum(geom[:, 0], 1e-6) / qa))
                        + 0.10 * np.abs(geom[:, 1] - qf_geom[1])
                        + 0.05 * (np.abs(geom[:, 2] - qf_geom[2]) + np.abs(geom[:, 3] - qf_geom[3])))
            qcache = {}
            truth = hashes == hashes[qi]
            for name, groups in VARIANTS:
                d = geom_pen.copy()
                for size, blur, w in groups:
                    key = (size, blur)
                    if key not in qcache:
                        qcache[key] = zones([qb], size, blur)[0]
                    d += w * np.mean(np.abs(cache[key] - qcache[key]), axis=1)
                order = np.argsort(d, kind="stable")[:10]
                ok = truth[order]
                for j, k in enumerate((1, 5, 10)):
                    hits[name][j] += bool(ok[:k].any())
        print(f"\n== {sev_name}  (запитів: {valid}) ==")
        print(f"{'варіант':38s} {'top-1':>7s} {'top-5':>7s} {'top-10':>7s}")
        for name, _ in VARIANTS:
            h = hits[name] / max(valid, 1) * 100
            print(f"{name:38s} {h[0]:6.1f}% {h[1]:6.1f}% {h[2]:6.1f}%")


if __name__ == "__main__":
    main()
