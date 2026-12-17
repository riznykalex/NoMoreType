#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import uuid
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from fontTools.pens.boundsPen import BoundsPen
from fontTools.ttLib import TTCollection, TTFont
from PIL import Image, ImageDraw, ImageFont, ImageOps


CYRILLIC_UPPERCASE = tuple("АБВГҐДЕЁЄЖЗИІЇЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ")
CYRILLIC_LOWERCASE = tuple("абвгґдеёєжзиіїйклмнопрстуфхцчшщъыьэюя")
UKRAINIAN_UPPERCASE = tuple("АБВГҐДЕЄЖЗИІЇЙКЛМНОПРСТУФХЦЧШЩЬЮЯ")
UKRAINIAN_LOWERCASE = tuple("абвгґдеєжзиіїйклмнопрстуфхцчшщьюя")
SUPPORTED_EXTENSIONS = {".ttf", ".otf", ".ttc", ".otc"}
BITMAP_SIZE = 64
RENDER_VERSION = 1
FEATURE_VERSION = 1
FEATURE_SIZE = 8 * 8 + 16 * 16 + 4
EXPORTED_FONT_PATTERN = re.compile(
    r"(?:_face(?P<face>\d+))?_(?P<digest>[0-9a-f]{10})"
    r"\.(?:ttf|otf|ttc|otc)$",
    re.IGNORECASE,
)


class BuildCancelled(Exception):
    pass


def letter_directory(letter: str) -> str:
    return f"U+{ord(letter):04X}"


def _plain_windows_path(value: str) -> str:
    if value.startswith("\\\\?\\UNC\\"):
        return "\\\\" + value[8:]
    if value.startswith("\\\\?\\"):
        return value[4:]
    return value


def _existing_path(value: str) -> Path | None:
    for candidate in dict.fromkeys((value, _plain_windows_path(value))):
        path = Path(candidate).expanduser()
        if path.is_file():
            return path.resolve()
    return None


def _load_catalog(catalog_path: Path) -> list[dict[str, Any]]:
    if not catalog_path.is_file():
        raise FileNotFoundError(f"Файл каталогу не знайдено: {catalog_path}")

    connection = sqlite3.connect(catalog_path)
    try:
        connection.row_factory = sqlite3.Row
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if "font" not in tables:
            raise ValueError(f"У каталозі немає таблиці font: {catalog_path}")
        rows = connection.execute(
            """
            SELECT sha256, path, face_index, status, family, subfamily,
                   typographic_family, typographic_subfamily, license,
                   license_url, duplicate_paths, weight, width, italic,
                   is_variable, axes
            FROM font
            ORDER BY sha256, face_index
            """
        ).fetchall()
    finally:
        connection.close()

    if not rows:
        raise ValueError(f"Каталог не містить записів шрифтів: {catalog_path}")
    return [dict(row) for row in rows]


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _scan_font_directory(
    font_directory: Path | None,
    catalog_records: list[dict[str, Any]],
    progress: Callable[[str], None],
    cancel_event: threading.Event | None,
) -> tuple[list[dict[str, Any]], dict[tuple[str, int], Path], list[dict[str, str]]]:
    if font_directory is None:
        return [], {}, []
    if not font_directory.is_dir():
        raise NotADirectoryError(f"Папку шрифтів не знайдено: {font_directory}")

    existing_faces = {
        (str(record["sha256"]), int(record["face_index"]))
        for record in catalog_records
    }
    indexed_fonts: dict[tuple[str, int], Path] = {}
    additions: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    paths: list[Path] = []
    def walk_error(exc: OSError) -> None:
        errors.append({
            "filename": Path(exc.filename or "").name,
            "error": f"{type(exc).__name__}: {exc.strerror or 'помилка обходу папки'}",
        })

    for current, _, filenames in os.walk(font_directory, onerror=walk_error):
        for filename in filenames:
            path = Path(current) / filename
            if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
                continue
            paths.append(path.resolve())
    paths.sort(key=lambda path: str(path).casefold())

    progress(f"Перевірка файлів у папці бібліотеки: {len(paths)}...")
    for number, path in enumerate(paths, start=1):
        if cancel_event is not None and cancel_event.is_set():
            raise BuildCancelled()
        match = EXPORTED_FONT_PATTERN.search(path.name)
        try:
            digest = _file_sha256(path)
        except OSError as exc:
            message = str(exc).replace(str(path), "[font]")
            errors.append({
                "filename": path.name,
                "error": f"{type(exc).__name__}: {message}"[:500],
            })
            continue

        if match and digest.lower().startswith(match.group("digest").lower()):
            face_index = int(match.group("face") or 0)
            indexed_fonts.setdefault(
                (match.group("digest").lower(), face_index), path
            )

        if path.suffix.lower() in {".ttc", ".otc"}:
            collection: TTCollection | None = None
            try:
                collection = TTCollection(str(path), lazy=True)
                face_count = len(collection.fonts)
            except Exception as exc:
                message = str(exc).replace(str(path), "[font]")
                errors.append({
                    "filename": path.name,
                    "error": f"{type(exc).__name__}: {message}"[:500],
                })
                continue
            finally:
                if collection is not None:
                    collection.close()
        else:
            face_count = 1

        for face_index in range(face_count):
            key = (digest, face_index)
            if key in existing_faces:
                continue
            additions.append({
                "sha256": digest,
                "path": str(path),
                "face_index": face_index,
                "status": "unscanned",
                "family": "",
                "subfamily": "",
                "typographic_family": "",
                "typographic_subfamily": "",
                "license": "",
                "license_url": "",
                "weight": 0,
                "width": 0,
                "italic": 0,
                "is_variable": 0,
                "axes": "[]",
                "duplicate_paths": "[]",
            })
            existing_faces.add(key)

        if number % 250 == 0 or number == len(paths):
            progress(
                f"Бібліотека: перевірено файлів {number}/{len(paths)}, "
                f"додано face {len(additions)}."
            )

    return additions, indexed_fonts, errors


def _resolve_sources(
    records: list[dict[str, Any]],
    exported_index: dict[tuple[str, int], Path],
) -> list[dict[str, Any]]:
    resolved: list[dict[str, Any]] = []
    for record in records:
        candidates: list[str] = []
        if record.get("path"):
            candidates.append(str(record["path"]))
        try:
            duplicate_paths = json.loads(record.get("duplicate_paths") or "[]")
        except (TypeError, json.JSONDecodeError):
            duplicate_paths = []
        if isinstance(duplicate_paths, list):
            candidates.extend(path for path in duplicate_paths if isinstance(path, str))

        source = next(
            (path for value in candidates if (path := _existing_path(value)) is not None),
            None,
        )
        if source is None:
            source = exported_index.get(
                (str(record["sha256"])[:10].lower(), int(record["face_index"]))
            )

        resolved.append({**record, "_source": source})
    return resolved


def _name(font: TTFont, name_id: int) -> str:
    try:
        return (font["name"].getDebugName(name_id) or "").strip()
    except (KeyError, AttributeError, UnicodeError):
        return ""


def _rasterize(font_path: Path, face_index: int, character: str) -> np.ndarray | None:
    font = ImageFont.truetype(str(font_path), 256, index=face_index)
    left, top, right, bottom = font.getbbox(character)
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return None

    canvas = Image.new("L", (width, height), 255)
    ImageDraw.Draw(canvas).text((-left, -top), character, font=font, fill=0)
    ink = ImageOps.invert(canvas)
    visible = ink.getbbox()
    if visible is None:
        return None

    cropped = ink.crop(visible)
    scale = min(56 / cropped.width, 56 / cropped.height)
    resized_width = max(1, round(cropped.width * scale))
    resized_height = max(1, round(cropped.height * scale))
    resized = cropped.resize(
        (resized_width, resized_height), Image.Resampling.LANCZOS
    )

    bitmap = np.zeros((BITMAP_SIZE, BITMAP_SIZE), dtype=np.uint8)
    x = (BITMAP_SIZE - resized_width) // 2
    y = (BITMAP_SIZE - resized_height) // 2
    bitmap[y:y + resized_height, x:x + resized_width] = np.asarray(resized)
    return bitmap


def extract_features(bitmap: np.ndarray, aspect: float) -> np.ndarray:
    image = Image.fromarray(bitmap)
    zones_8 = np.asarray(
        image.resize((8, 8), Image.Resampling.BOX), dtype=np.float32
    ).reshape(-1) / 255.0
    zones_16 = np.asarray(
        image.resize((16, 16), Image.Resampling.BOX), dtype=np.float32
    ).reshape(-1) / 255.0
    geometry = np.array(
        [
            aspect,
            float(np.count_nonzero(bitmap)) / bitmap.size,
            float(np.count_nonzero(bitmap.any(axis=0))) / BITMAP_SIZE,
            float(np.count_nonzero(bitmap.any(axis=1))) / BITMAP_SIZE,
        ],
        dtype=np.float32,
    )
    return np.concatenate((zones_8, zones_16, geometry)).astype(np.float32)


def _render_face(
    record: dict[str, Any], character: str
) -> tuple[np.ndarray | None, dict[str, Any] | None]:
    source = record["_source"]
    if not isinstance(source, Path):
        return None, None

    font: TTFont | None = None
    try:
        font = TTFont(
            str(source), fontNumber=int(record["face_index"]), lazy=True
        )
        glyph_name = (font.getBestCmap() or {}).get(ord(character))
        if not glyph_name or glyph_name == ".notdef":
            return None, None

        glyph_set = font.getGlyphSet()
        if glyph_name not in glyph_set:
            return None, None
        bounds_pen = BoundsPen(glyph_set)
        glyph_set[glyph_name].draw(bounds_pen)
        if bounds_pen.bounds is None:
            return None, None

        x_min, y_min, x_max, y_max = bounds_pen.bounds
        glyph_width = float(x_max - x_min)
        glyph_height = float(y_max - y_min)
        if glyph_width <= 0 or glyph_height <= 0:
            return None, None

        bitmap = _rasterize(source, int(record["face_index"]), character)
        if bitmap is None or not np.any(bitmap):
            return None, None

        family = (
            record.get("typographic_family")
            or record.get("family")
            or _name(font, 16)
            or _name(font, 1)
        )
        subfamily = (
            record.get("typographic_subfamily")
            or record.get("subfamily")
            or _name(font, 17)
            or _name(font, 2)
        )
        os2 = font["OS/2"] if "OS/2" in font else None
        axes = [
            {
                "tag": axis.axisTag,
                "min": axis.minValue,
                "default": axis.defaultValue,
                "max": axis.maxValue,
            }
            for axis in font["fvar"].axes
        ] if "fvar" in font else []
        digest = str(record["sha256"])
        face_index = int(record["face_index"])
        face_id = f"{digest}:{face_index}"
        glyph_hash = hashlib.sha256(bitmap.tobytes()).hexdigest()

        metadata = {
            "face_id": face_id,
            "sha256": digest,
            "face_index": face_index,
            "path": str(source),
            "duplicate_paths": record.get("duplicate_paths") or "[]",
            "family": family,
            "style": subfamily,
            "license": record.get("license") or _name(font, 13),
            "license_url": record.get("license_url") or _name(font, 14),
            "weight": record.get("weight") or int(
                getattr(os2, "usWeightClass", 0) or 0
            ),
            "width": record.get("width") or int(
                getattr(os2, "usWidthClass", 0) or 0
            ),
            "italic": record.get("italic") or int(
                bool(getattr(os2, "fsSelection", 0) & 1)
            ),
            "is_variable": int("fvar" in font),
            "axes": axes,
            "glyph_hash": glyph_hash,
            "glyph_name": glyph_name,
            "glyph_width": glyph_width,
            "glyph_height": glyph_height,
            "aspect": glyph_width / glyph_height,
            "ink_ratio": float(np.count_nonzero(bitmap)) / bitmap.size,
        }
        return bitmap, metadata
    finally:
        if font is not None:
            font.close()


def _write_letter_pack(
    output_root: Path,
    letter: str,
    catalog_snapshot: int,
    candidate_faces: int,
    available_faces: int,
    bitmaps: list[np.ndarray],
    metadata: list[dict[str, Any]],
    errors: list[dict[str, str]],
    source_errors: list[dict[str, str]],
) -> dict[str, Any]:
    letters_root = output_root / "letters"
    letters_root.mkdir(parents=True, exist_ok=True)
    directory_name = letter_directory(letter)
    destination = letters_root / directory_name
    temp_dir = Path(tempfile.mkdtemp(prefix=f".{directory_name}.", dir=letters_root))
    backup: Path | None = None

    try:
        bitmap_array = (
            np.stack(bitmaps).astype(np.uint8, copy=False)
            if bitmaps
            else np.empty((0, BITMAP_SIZE, BITMAP_SIZE), dtype=np.uint8)
        )
        feature_array = (
            np.stack(
                [
                    extract_features(bitmap, float(item["aspect"]))
                    for bitmap, item in zip(bitmaps, metadata)
                ]
            ).astype(np.float32, copy=False)
            if bitmaps
            else np.empty((0, FEATURE_SIZE), dtype=np.float32)
        )
        face_ids = np.asarray([item["face_id"] for item in metadata], dtype=str)
        np.savez_compressed(temp_dir / "glyphs.npz", bitmaps=bitmap_array)
        np.save(temp_dir / "features.npy", feature_array, allow_pickle=False)
        np.save(temp_dir / "faces.npy", face_ids, allow_pickle=False)

        with (temp_dir / "meta.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
            for item in metadata:
                stream.write(json.dumps(item, ensure_ascii=False) + "\n")
        all_errors = errors + source_errors
        if all_errors:
            with (temp_dir / "build_errors.jsonl").open(
                "w", encoding="utf-8", newline="\n"
            ) as stream:
                for item in all_errors:
                    stream.write(json.dumps(item, ensure_ascii=False) + "\n")

        state = "ready"
        if bitmaps and (
            available_faces < candidate_faces or errors or source_errors
        ):
            state = "partial"
        elif not bitmaps:
            state = "empty"

        info: dict[str, Any] = {
            "char": letter,
            "codepoint": f"U+{ord(letter):04X}",
            "render_ver": RENDER_VERSION,
            "feature_ver": FEATURE_VERSION,
            "n_faces": len(metadata),
            "candidate_faces": candidate_faces,
            "available_faces": available_faces,
            "error_count": len(all_errors),
            "catalog_snapshot": catalog_snapshot,
            "built_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "state": state,
            "bitmap_size": BITMAP_SIZE,
            "features": "zones_8x8+zones_16x16+geometry",
        }
        (temp_dir / "letter.json").write_text(
            json.dumps(info, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        if destination.exists():
            backup = letters_root / f".{directory_name}.{uuid.uuid4().hex}.bak"
            os.replace(destination, backup)
        try:
            os.replace(temp_dir, destination)
        except Exception:
            if backup is not None and backup.exists():
                os.replace(backup, destination)
                backup = None
            raise

        if backup is not None:
            shutil.rmtree(backup)
            backup = None
        return info
    finally:
        if temp_dir.exists():
            shutil.rmtree(temp_dir)


def build_letter_bases(
    catalog_path: Path,
    output_root: Path,
    letters: Iterable[str],
    font_directory: Path | None = None,
    progress: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> list[dict[str, Any]]:
    selected = list(dict.fromkeys(letters))
    if not selected:
        raise ValueError("Оберіть хоча б одну літеру.")
    if any(len(letter) != 1 or ord(letter) > 0xFFFF for letter in selected):
        raise ValueError("Підтримуються лише окремі символи з BMP.")

    report = progress or (lambda _: None)
    records = _load_catalog(catalog_path)
    additions, exported_index, source_errors = _scan_font_directory(
        font_directory, records, report, cancel_event
    )
    records.extend(additions)
    records.sort(key=lambda record: (str(record["sha256"]), int(record["face_index"])))
    sources = _resolve_sources(records, exported_index)
    available = sum(isinstance(item["_source"], Path) for item in sources)
    source_errors.extend(
        {
            "face_id": f"{record['sha256']}:{record['face_index']}",
            "error": "font file not found in catalog paths or selected library",
        }
        for record in sources
        if not isinstance(record["_source"], Path)
    )
    if available == 0:
        raise FileNotFoundError(
            "Не знайдено доступних файлів шрифтів. Перевірте папку джерела "
            "або вкажіть папку з експортованими шрифтами."
        )

    output_root.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    for letter in selected:
        if cancel_event is not None and cancel_event.is_set():
            raise BuildCancelled()
        report(f"Побудова «{letter}» ({letter_directory(letter)}), face: {available}...")

        bitmaps: list[np.ndarray] = []
        metadata: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for index, record in enumerate(sources, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise BuildCancelled()
            if not isinstance(record["_source"], Path):
                continue

            try:
                bitmap, item = _render_face(record, letter)
                if bitmap is not None and item is not None:
                    bitmaps.append(bitmap)
                    metadata.append(item)
            except Exception as exc:
                source = record["_source"]
                message = str(exc).replace(str(source), "[font]")
                message = message.replace(str(source).replace("\\\\?\\", ""), "[font]")
                errors.append({
                    "face_id": f"{record['sha256']}:{record['face_index']}",
                    "error": f"{type(exc).__name__}: {message}"[:500],
                })

            if index % 50 == 0 or index == len(sources):
                report(
                    f"«{letter}»: перевірено {index}/{len(sources)}, "
                    f"знайдено гліфів {len(metadata)}."
                )

        info = _write_letter_pack(
            output_root,
            letter,
            len(records),
            len(records),
            available,
            bitmaps,
            metadata,
            errors,
            source_errors,
        )
        results.append(info)
        report(
            f"«{letter}»: {info['state']}, збережено гліфів: {info['n_faces']}, "
            f"помилок: {len(errors)}."
        )

    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Побудова нормалізованих баз гліфів для вибраних літер."
    )
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--fonts", type=Path, help="папка з експортованими копіями шрифтів")
    parser.add_argument("--letters", nargs="+", required=True)
    args = parser.parse_args()

    try:
        results = build_letter_bases(
            args.catalog,
            args.out,
            args.letters,
            args.fonts,
            progress=print,
        )
    except BuildCancelled:
        print("Побудову зупинено.")
        return 2
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.error(str(exc))
        return 2

    print(f"Готово: створено/оновлено баз літер: {len(results)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
