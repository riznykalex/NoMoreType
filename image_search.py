#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps

from letter_database import (
    BITMAP_SIZE,
    FEATURE_SIZE,
    FEATURE_VERSION,
    RENDER_VERSION,
    extract_features,
)


ZONE_FEATURES = 8 * 8 + 16 * 16


@dataclass(frozen=True)
class LetterBaseInfo:
    character: str
    directory: Path
    state: str
    glyph_count: int


@dataclass
class LetterBase:
    info: LetterBaseInfo
    features: np.ndarray
    faces: np.ndarray
    bitmaps: np.ndarray
    metadata: list[dict[str, Any]]


@dataclass(frozen=True)
class SearchMatch:
    index: int
    distance: float
    metadata: dict[str, Any]


def similarity_label(distance: float) -> str:
    if distance <= 0.10:
        return "дуже схоже"
    if distance <= 0.20:
        return "схоже"
    return "віддалено"


def similarity_grade(distance: float) -> int:
    """Map ranking distance to a 9-level scale, 9 being the closest match."""
    if distance <= 0.05:
        return 9
    if distance <= 0.075:
        return 8
    if distance <= 0.10:
        return 7
    if distance <= 0.125:
        return 6
    if distance <= 0.15:
        return 5
    if distance <= 0.175:
        return 4
    if distance <= 0.20:
        return 3
    if distance <= 0.225:
        return 2
    return 1


def similarity_colors() -> tuple[str, ...]:
    return (
        "#b71c1c",
        "#c62828",
        "#ef5350",
        "#fb8c00",
        "#ff9800",
        "#fbc02d",
        "#66bb6a",
        "#43a047",
        "#2e7d32",
    )


def license_tag(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return "невідома"
    upper = text.upper()
    if "OFL" in upper or "OPEN FONT LICENSE" in upper:
        return "OFL"
    return "невідома"


def available_letter_bases(
    output_root: Path,
) -> tuple[list[LetterBaseInfo], list[str]]:
    letters_root = output_root / "letters"
    if not letters_root.is_dir():
        return [], []

    bases: list[LetterBaseInfo] = []
    warnings: list[str] = []
    for directory in sorted(letters_root.iterdir(), key=lambda path: path.name):
        if not directory.is_dir() or directory.name.startswith("."):
            continue
        info_path = directory / "letter.json"
        if not info_path.is_file():
            continue
        try:
            data = json.loads(info_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            warnings.append(f"{directory.name}: не вдалося прочитати letter.json ({exc})")
            continue

        character = data.get("char")
        state = data.get("state")
        glyph_count = data.get("n_faces")
        if (
            not isinstance(character, str)
            or len(character) != 1
            or not isinstance(glyph_count, int)
        ):
            warnings.append(f"{directory.name}: некоректні метадані бази.")
            continue
        if data.get("render_ver") != RENDER_VERSION or data.get(
            "feature_ver"
        ) != FEATURE_VERSION:
            warnings.append(f"{character}: база застаріла, перебудуйте її.")
            continue
        if state not in {"ready", "partial"} or glyph_count < 1:
            continue
        required = (
            directory / "features.npy",
            directory / "faces.npy",
            directory / "glyphs.npz",
            directory / "meta.jsonl",
        )
        if not all(path.is_file() for path in required):
            warnings.append(f"{character}: файли бази неповні.")
            continue
        bases.append(
            LetterBaseInfo(character, directory, state, glyph_count)
        )
    return bases, warnings


def load_letter_base(info: LetterBaseInfo) -> LetterBase:
    letter_info_path = info.directory / "letter.json"
    letter_info = json.loads(letter_info_path.read_text(encoding="utf-8"))
    if letter_info.get("render_ver") != RENDER_VERSION or letter_info.get(
        "feature_ver"
    ) != FEATURE_VERSION:
        raise ValueError(f"База «{info.character}» застаріла. Перебудуйте її.")

    features = np.load(info.directory / "features.npy", allow_pickle=False)
    faces = np.load(info.directory / "faces.npy", allow_pickle=False)
    with np.load(info.directory / "glyphs.npz", allow_pickle=False) as archive:
        if "bitmaps" not in archive:
            raise ValueError(f"У базі «{info.character}» немає масиву bitmaps.")
        bitmaps = archive["bitmaps"]
    metadata = [
        json.loads(line)
        for line in (info.directory / "meta.jsonl").read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    ]

    count = info.glyph_count
    if (
        features.shape != (count, FEATURE_SIZE)
        or faces.shape != (count,)
        or bitmaps.shape != (count, BITMAP_SIZE, BITMAP_SIZE)
        or len(metadata) != count
    ):
        raise ValueError(
            f"База «{info.character}» пошкоджена: кількість записів у файлах "
            "не збігається."
        )
    return LetterBase(info, features, faces, bitmaps, metadata)


def _otsu_threshold(gray: np.ndarray) -> int:
    histogram = np.bincount(gray.reshape(-1), minlength=256).astype(np.float64)
    total = gray.size
    sum_total = float(np.dot(np.arange(256), histogram))
    background_weight = 0.0
    background_sum = 0.0
    best_variance = -1.0
    threshold = 0

    for value in range(256):
        background_weight += histogram[value]
        if background_weight == 0:
            continue
        foreground_weight = total - background_weight
        if foreground_weight == 0:
            break
        background_sum += value * histogram[value]
        background_mean = background_sum / background_weight
        foreground_mean = (sum_total - background_sum) / foreground_weight
        variance = (
            background_weight
            * foreground_weight
            * (background_mean - foreground_mean) ** 2
        )
        if variance > best_variance:
            best_variance = variance
            threshold = value
    return threshold


def normalize_query_crop(
    crop: Image.Image, selection_mask: Image.Image | None = None
) -> tuple[np.ndarray, float]:
    if crop.width < 2 or crop.height < 2:
        raise ValueError("Вибрана область замала. Виділіть літеру ще раз.")

    has_alpha = crop.mode in {"RGBA", "LA"} or "transparency" in crop.info
    alpha_mask: np.ndarray | None = None
    if selection_mask is None and has_alpha:
        rgba = crop.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        gray_image = ImageOps.grayscale(Image.alpha_composite(background, rgba))
    else:
        gray_image = ImageOps.grayscale(crop.convert("RGB") if has_alpha else crop)

    gray = np.asarray(gray_image, dtype=np.uint8)
    if selection_mask is None:
        selection_pixels = np.ones(gray.shape, dtype=bool)
    else:
        if selection_mask.size != crop.size:
            raise ValueError("Маска виділення має збігатися з розміром зображення.")
        selection_pixels = np.asarray(selection_mask.convert("L")) > 0
    valid_pixels = selection_pixels.copy()
    if selection_mask is not None:
        if has_alpha:
            alpha_mask = np.asarray(crop.convert("RGBA").getchannel("A")) > 0
            valid_pixels &= alpha_mask

    if not np.any(valid_pixels):
        raise ValueError("Виділення не містить пікселів зображення.")
    threshold = _otsu_threshold(gray[valid_pixels])
    if selection_mask is None:
        border = np.concatenate((gray[0], gray[-1], gray[:, 0], gray[:, -1]))
        background_is_dark = float(np.median(border)) <= threshold
    else:
        background_valid = ~selection_pixels
        if alpha_mask is not None:
            background_valid &= alpha_mask
        background_pixels = gray[background_valid]
        if background_pixels.size >= 4:
            background_is_dark = float(np.median(background_pixels)) <= threshold
        else:
            dark_pixels = np.count_nonzero(gray[valid_pixels] <= threshold)
            light_pixels = np.count_nonzero(gray[valid_pixels] > threshold)
            background_is_dark = dark_pixels > light_pixels
    # Background samples set polarity only; selected foreground remains mask-limited.
    foreground = gray > threshold if background_is_dark else gray <= threshold
    mask = foreground & valid_pixels
    if np.count_nonzero(mask) < max(4, int(np.count_nonzero(valid_pixels) * 0.0001)):
        raise ValueError(
            "Не вдалося знайти літеру. Переконайтеся, що рамка містить контрастний символ."
        )

    rows, columns = np.nonzero(mask)
    x_min, x_max = int(columns.min()), int(columns.max()) + 1
    y_min, y_max = int(rows.min()), int(rows.max()) + 1
    glyph_width = x_max - x_min
    glyph_height = y_max - y_min
    aspect = glyph_width / glyph_height
    ink = Image.fromarray(mask[y_min:y_max, x_min:x_max].astype(np.uint8) * 255)
    scale = min(56 / glyph_width, 56 / glyph_height)
    resized_width = max(1, round(glyph_width * scale))
    resized_height = max(1, round(glyph_height * scale))
    resized = ink.resize(
        (resized_width, resized_height), Image.Resampling.LANCZOS
    )

    bitmap = np.zeros((BITMAP_SIZE, BITMAP_SIZE), dtype=np.uint8)
    x_offset = (BITMAP_SIZE - resized_width) // 2
    y_offset = (BITMAP_SIZE - resized_height) // 2
    bitmap[
        y_offset:y_offset + resized_height,
        x_offset:x_offset + resized_width,
    ] = np.asarray(resized, dtype=np.uint8)
    return bitmap, aspect


def rank_matches(
    query_bitmap: np.ndarray,
    query_aspect: float,
    base: LetterBase,
    limit: int = 20,
) -> list[SearchMatch]:
    if limit < 1:
        raise ValueError("Кількість результатів має бути більшою за нуль.")
    if query_bitmap.shape != (BITMAP_SIZE, BITMAP_SIZE):
        raise ValueError("Патерн запиту має бути розміру 64×64.")
    if not np.isfinite(query_aspect) or query_aspect <= 0:
        raise ValueError("Некоректне співвідношення сторін патерну.")

    query_features = extract_features(query_bitmap, query_aspect)
    feature_rows = base.features
    zone_distance = np.mean(
        np.abs(feature_rows[:, :ZONE_FEATURES] - query_features[:ZONE_FEATURES]),
        axis=1,
    )
    base_aspect = np.maximum(feature_rows[:, ZONE_FEATURES], 1e-6)
    aspect_distance = np.abs(np.log(base_aspect / query_aspect))
    ink_distance = np.abs(
        feature_rows[:, ZONE_FEATURES + 1] - query_features[ZONE_FEATURES + 1]
    )
    width_distance = np.abs(
        feature_rows[:, ZONE_FEATURES + 2] - query_features[ZONE_FEATURES + 2]
    )
    height_distance = np.abs(
        feature_rows[:, ZONE_FEATURES + 3] - query_features[ZONE_FEATURES + 3]
    )
    distances = (
        zone_distance
        + 0.15 * aspect_distance
        + 0.10 * ink_distance
        + 0.05 * (width_distance + height_distance)
    )
    order = np.argsort(distances, kind="stable")[: min(limit, len(distances))]
    return [
        SearchMatch(
            int(index),
            float(distances[index]),
            base.metadata[int(index)],
        )
        for index in order
    ]
