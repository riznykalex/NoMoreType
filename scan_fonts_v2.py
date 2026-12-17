#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scan_fonts.py — підготовка зразкової колекції шрифтів для аналізу літери «Я».

Можливості:
- рекурсивний пошук TTF, OTF, TTC та OTC;
- SHA-256 для виявлення повністю однакових файлів;
- аналіз кожного face у файлах колекцій TTC/OTC;
- перевірка саме великої кириличної літери «Я»;
- збереження всіх придатних різних файлів, без автоматичного відкидання
  візуально схожих шрифтів;
- SQLite-каталог, CSV-маніфест і текстовий звіт;
- копіювання відібраних оригіналів у папку Fonts;
- виключення папок результату з повторного сканування.

Залежність:
    pip install fonttools

Приклади (Windows):
    python scan_fonts.py "D:\\Fonts"
    python scan_fonts.py "D:\\Fonts" --out "D:\\FontScan"
    python scan_fonts.py "D:\\Fonts" --export "D:\\Зразкова"
    python scan_fonts.py "D:\\Fonts" --out "D:\\FontScan" --export "D:\\Зразкова"

За замовчуванням файли копіюються, а не переміщуються.
Оригінальні файли не змінюються.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.ttLib import TTCollection, TTFont

SUPPORTED_EXTENSIONS = {".ttf", ".otf", ".ttc", ".otc"}
TARGET_CHAR = "Я"
CHUNK_SIZE = 1024 * 1024


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(encoding="utf-8", errors="replace")


def windows_path(path: Path | str) -> str:
    """Повертає шлях із підтримкою довгих шляхів Windows."""
    value = os.path.abspath(os.fspath(path))
    if os.name == "nt" and not value.startswith("\\\\?\\"):
        if value.startswith("\\\\"):
            return "\\\\?\\UNC\\" + value[2:]
        return "\\\\?\\" + value
    return value


def is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def sha256_file(path: Path) -> tuple[str | None, int, str]:
    try:
        digest = hashlib.sha256()
        size = 0
        with open(windows_path(path), "rb") as stream:
            while True:
                chunk = stream.read(CHUNK_SIZE)
                if not chunk:
                    break
                digest.update(chunk)
                size += len(chunk)
        return digest.hexdigest(), size, ""
    except Exception as exc:
        return None, 0, f"{type(exc).__name__}: {exc}"


def get_name(font: TTFont, name_id: int) -> str:
    try:
        value = font["name"].getDebugName(name_id)
        return (value or "").strip()
    except Exception:
        return ""


def outline_signature(glyph_set: Any, glyph_name: str, upem: int) -> str:
    """Хеш контуру після нормалізації координат до 1000 units."""
    pen = DecomposingRecordingPen(glyph_set)
    glyph_set[glyph_name].draw(pen)
    digest = hashlib.sha256()
    scale = 1000.0 / max(1, upem)

    for operation, points in pen.value:
        digest.update(operation.encode("utf-8"))
        for point in points:
            if isinstance(point, tuple) and len(point) >= 2:
                x = round(point[0] * scale, 3)
                y = round(point[1] * scale, 3)
                digest.update(f"{x:.3f},{y:.3f};".encode("ascii"))
    return digest.hexdigest()


def analyze_font(font: TTFont, path: Path, file_hash: str, size: int,
                 face_index: int) -> dict[str, Any]:
    record: dict[str, Any] = {
        "sha256": file_hash,
        "path": str(path.resolve()),
        "face_index": face_index,
        "size": size,
        "extension": path.suffix.lower(),
        "status": "error",
        "error": "",
        "family": "",
        "subfamily": "",
        "typographic_family": "",
        "typographic_subfamily": "",
        "full_name": "",
        "postscript_name": "",
        "version": "",
        "license": "",
        "license_url": "",
        "weight": 0,
        "width": 0,
        "italic": 0,
        "is_variable": 0,
        "axes": "",
        "named_instances": 0,
        "units_per_em": 0,
        "glyph_name": "",
        "glyph_width": 0,
        "glyph_height": 0,
        "glyph_signature": "",
        "matches_notdef": 0,
        "warning": "",
    }

    try:
        cmap = font.getBestCmap() or {}
        glyph_name = cmap.get(ord(TARGET_CHAR))
        if not glyph_name or glyph_name == ".notdef":
            record["status"] = "no_ya"
            return record

        glyph_set = font.getGlyphSet()
        if glyph_name not in glyph_set:
            record["status"] = "no_ya"
            return record

        upem = int(font["head"].unitsPerEm) if "head" in font else 1000
        record["units_per_em"] = upem

        bounds_pen = BoundsPen(glyph_set)
        glyph_set[glyph_name].draw(bounds_pen)
        if bounds_pen.bounds is None:
            record["status"] = "empty_ya"
            record["glyph_name"] = glyph_name
            return record

        x_min, y_min, x_max, y_max = bounds_pen.bounds
        record["glyph_name"] = glyph_name
        record["glyph_width"] = round(x_max - x_min, 2)
        record["glyph_height"] = round(y_max - y_min, 2)
        record["glyph_signature"] = outline_signature(glyph_set, glyph_name, upem)
        record["status"] = "ok"

        record["family"] = get_name(font, 1)
        record["subfamily"] = get_name(font, 2)
        record["typographic_family"] = get_name(font, 16)
        record["typographic_subfamily"] = get_name(font, 17)
        record["full_name"] = get_name(font, 4)
        record["postscript_name"] = get_name(font, 6)
        record["version"] = get_name(font, 5)
        record["license"] = get_name(font, 13)[:500]
        record["license_url"] = get_name(font, 14)

        if "OS/2" in font:
            os2 = font["OS/2"]
            record["weight"] = int(getattr(os2, "usWeightClass", 0) or 0)
            record["width"] = int(getattr(os2, "usWidthClass", 0) or 0)
            record["italic"] = int(bool(getattr(os2, "fsSelection", 0) & 1))
        if "post" in font and getattr(font["post"], "italicAngle", 0):
            record["italic"] = 1

        if "fvar" in font:
            record["is_variable"] = 1
            axes = []
            for axis in font["fvar"].axes:
                axes.append({
                    "tag": axis.axisTag,
                    "min": axis.minValue,
                    "default": axis.defaultValue,
                    "max": axis.maxValue,
                })
            record["axes"] = json.dumps(axes, ensure_ascii=False)
            record["named_instances"] = len(font["fvar"].instances)

        if ".notdef" in glyph_set:
            try:
                record["matches_notdef"] = int(
                    record["glyph_signature"] ==
                    outline_signature(glyph_set, ".notdef", upem)
                )
                if record["matches_notdef"]:
                    record["warning"] = "Контур «Я» збігається з .notdef — перевірити вручну."
            except Exception:
                pass

    except Exception as exc:
        record["status"] = "error"
        record["error"] = f"{type(exc).__name__}: {exc}"[:1000]

    return record


def analyze_file(path: Path, file_hash: str, size: int) -> list[dict[str, Any]]:
    """Повертає один запис для звичайного шрифту або кожного face колекції."""
    records = []
    suffix = path.suffix.lower()
    try:
        if suffix in {".ttc", ".otc"}:
            collection = TTCollection(windows_path(path), lazy=True)
            try:
                for index, font in enumerate(collection.fonts):
                    records.append(analyze_font(font, path, file_hash, size, index))
            finally:
                collection.close()
        else:
            font = TTFont(windows_path(path), lazy=True)
            try:
                records.append(analyze_font(font, path, file_hash, size, 0))
            finally:
                font.close()
    except Exception as exc:
        records.append({
            "sha256": file_hash, "path": str(path.resolve()), "face_index": 0,
            "size": size, "extension": suffix, "status": "error",
            "error": f"{type(exc).__name__}: {exc}"[:1000],
            "family": "", "subfamily": "", "typographic_family": "",
            "typographic_subfamily": "", "full_name": "", "postscript_name": "",
            "version": "", "license": "", "license_url": "", "weight": 0,
            "width": 0, "italic": 0, "is_variable": 0, "axes": "",
            "named_instances": 0, "units_per_em": 0, "glyph_name": "",
            "glyph_width": 0, "glyph_height": 0, "glyph_signature": "",
            "matches_notdef": 0, "warning": "",
        })
    return records


def safe_filename(value: str, fallback: str = "font") -> str:
    value = re.sub(r"[^\w.-]+", "_", value, flags=re.UNICODE).strip("._ ")
    return (value[:70] or fallback)


def unique_destination(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    counter = 2
    while True:
        candidate = path.with_name(f"{stem}_{counter}{suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def scan_paths(root: Path, excluded: list[Path]) -> list[Path]:
    found: list[Path] = []
    for current, dirs, files in os.walk(windows_path(root)):
        current_path = Path(current)
        dirs[:] = [
            name for name in dirs
            if not any(is_relative_to(current_path / name, item) for item in excluded)
        ]
        for filename in files:
            candidate = current_path / filename
            if candidate.suffix.lower() in SUPPORTED_EXTENSIONS:
                if not any(is_relative_to(candidate, item) for item in excluded):
                    found.append(candidate)
    return sorted(found, key=lambda p: str(p).casefold())


def create_database(db_path: Path, records: list[dict[str, Any]],
                    duplicate_sources: dict[str, list[str]]) -> None:
    temp_path = db_path.with_name(db_path.name + ".tmp")
    if temp_path.exists():
        temp_path.unlink()

    columns = [
        "sha256", "path", "face_index", "size", "extension", "status", "error",
        "family", "subfamily", "typographic_family", "typographic_subfamily",
        "full_name", "postscript_name", "version", "license", "license_url",
        "weight", "width", "italic", "is_variable", "axes", "named_instances",
        "units_per_em", "glyph_name", "glyph_width", "glyph_height",
        "glyph_signature", "matches_notdef", "warning",
    ]
    connection = sqlite3.connect(temp_path)
    try:
        connection.execute("""
            CREATE TABLE font (
                sha256 TEXT, path TEXT, face_index INTEGER, size INTEGER,
                extension TEXT, status TEXT, error TEXT, family TEXT,
                subfamily TEXT, typographic_family TEXT, typographic_subfamily TEXT,
                full_name TEXT, postscript_name TEXT, version TEXT, license TEXT,
                license_url TEXT, weight INTEGER, width INTEGER, italic INTEGER,
                is_variable INTEGER, axes TEXT, named_instances INTEGER,
                units_per_em INTEGER, glyph_name TEXT, glyph_width REAL,
                glyph_height REAL, glyph_signature TEXT, matches_notdef INTEGER,
                warning TEXT, duplicate_paths TEXT,
                PRIMARY KEY (sha256, face_index)
            )
        """)
        connection.execute("CREATE INDEX idx_font_status ON font(status)")
        connection.execute("CREATE INDEX idx_font_signature ON font(glyph_signature)")
        placeholders = ",".join("?" for _ in range(len(columns) + 1))
        sql = f"INSERT INTO font ({','.join(columns)}, duplicate_paths) VALUES ({placeholders})"
        for record in records:
            values = [record.get(column, "") for column in columns]
            values.append(json.dumps(duplicate_sources.get(record["sha256"], []),
                                     ensure_ascii=False))
            connection.execute(sql, values)
        connection.commit()
    finally:
        connection.close()

    # Атомарна заміна старої бази лише після успішного створення нової.
    os.replace(temp_path, db_path)


def write_manifest(path: Path, records: list[dict[str, Any]],
                   duplicate_sources: dict[str, list[str]],
                   export_status: dict[tuple[str, int], str] | None = None) -> None:
    fields = [
        "family", "subfamily", "typographic_family", "typographic_subfamily",
        "full_name", "postscript_name", "version", "status", "warning",
        "sha256", "size", "extension", "path", "duplicate_paths", "face_index",
        "glyph_name", "glyph_width", "glyph_height", "glyph_signature",
        "matches_notdef", "weight", "width", "italic", "is_variable",
        "axes", "named_instances", "license", "license_url", "export_result",
    ]
    with open(path, "w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, delimiter=";", extrasaction="ignore")
        writer.writeheader()
        for record in records:
            row = dict(record)
            row["duplicate_paths"] = " | ".join(
                duplicate_sources.get(record["sha256"], [])
            )
            row["export_result"] = (export_status or {}).get(
                (record["sha256"], record["face_index"]), ""
            )
            writer.writerow(row)


def export_fonts(destination: Path, records: list[dict[str, Any]],
                 duplicate_sources: dict[str, list[str]]) -> dict[tuple[str, int], str]:
    destination.mkdir(parents=True, exist_ok=True)
    fonts_dir = destination / "Fonts"
    fonts_dir.mkdir(parents=True, exist_ok=True)
    results: dict[tuple[str, int], str] = {}

    # Один файл може містити декілька face у TTC/OTC. Копіюємо файл один раз
    # для кожного face, додаючи номер face до імені, щоб не загубити записи.
    for record in records:
        key = (record["sha256"], record["face_index"])
        if record["status"] != "ok":
            results[key] = "не експортовано: немає придатної «Я» або помилка"
            continue

        source = Path(record["path"])
        family = record.get("typographic_family") or record.get("family") or source.stem
        style = record.get("typographic_subfamily") or record.get("subfamily") or "Regular"
        face_suffix = f"_face{record['face_index']}" if source.suffix.lower() in {".ttc", ".otc"} else ""
        filename = (
            f"{safe_filename(family)}_{safe_filename(style)}"
            f"{face_suffix}_{record['sha256'][:10]}{source.suffix.lower()}"
        )
        target = fonts_dir / filename

        try:
            if target.exists():
                existing_hash, _, _ = sha256_file(target)
                if existing_hash == record["sha256"]:
                    results[key] = f"вже існує: {target.name}"
                    continue
                target = unique_destination(target)
            shutil.copy2(windows_path(source), windows_path(target))
            copied_hash, _, error = sha256_file(target)
            if error or copied_hash != record["sha256"]:
                try:
                    target.unlink(missing_ok=True)
                except Exception:
                    pass
                results[key] = f"помилка перевірки копії: {error or 'SHA-256 не збігається'}"
            else:
                results[key] = f"скопійовано: {target.name}"
        except Exception as exc:
            results[key] = f"помилка копіювання: {type(exc).__name__}: {exc}"

    return results


def main() -> int:
    configure_stdio()
    parser = argparse.ArgumentParser(
        description="Сканування шрифтів із відбором за літерою «Я».",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("root", nargs="+", help="папки з вихідними шрифтами")
    parser.add_argument("--out", default="scan_out", help="папка для бази та звітів")
    parser.add_argument("--export", help="папка зразкової колекції; всередині створюється Fonts/")
    parser.add_argument("--no-export", action="store_true", help="не копіювати шрифти")
    args = parser.parse_args()

    roots = [Path(value).expanduser().resolve() for value in args.root]
    out = Path(args.out).expanduser().resolve()
    export_root = Path(args.export).expanduser().resolve() if args.export else None

    for root in roots:
        if not root.exists() or not root.is_dir():
            parser.error(f"Папка джерела не існує або це не папка: {root}")

    out.mkdir(parents=True, exist_ok=True)
    excluded = [out]
    if export_root:
        excluded.append(export_root)

    started = time.time()
    print("Джерела:")
    for root in roots:
        print(f"  {root}")
    print("Пошук файлів TTF / OTF / TTC / OTC...")
    paths: list[Path] = []
    seen_paths: set[str] = set()
    for root in roots:
        for path in scan_paths(root, excluded):
            key = str(path.resolve()).casefold()
            if key not in seen_paths:
                seen_paths.add(key)
                paths.append(path)
    print(f"Знайдено файлів: {len(paths)}")

    hashes: dict[str, list[Path]] = defaultdict(list)
    sizes: dict[str, int] = {}
    hash_errors: list[tuple[str, str]] = []

    print("Хешування файлів SHA-256...")
    for index, path in enumerate(paths, 1):
        digest, size, error = sha256_file(path)
        if digest:
            hashes[digest].append(path)
            sizes[digest] = size
        else:
            hash_errors.append((str(path), error))
        if index % 250 == 0 or index == len(paths):
            print(f"  {index}/{len(paths)}")

    duplicate_sources = {
        digest: [str(path.resolve()) for path in sorted(items, key=lambda p: str(p).casefold())]
        for digest, items in hashes.items()
    }

    print(f"Унікальних файлів за SHA-256: {len(hashes)}")
    print("Аналіз шрифтів і гліфа «Я»...")
    records: list[dict[str, Any]] = []
    for index, (digest, source_paths) in enumerate(hashes.items(), 1):
        # Аналізуємо одну фізичну копію файлу; усі інші шляхи збережені в duplicate_paths.
        source = sorted(source_paths, key=lambda p: str(p).casefold())[0]
        records.extend(analyze_file(source, digest, sizes[digest]))
        if index % 100 == 0 or index == len(hashes):
            print(f"  {index}/{len(hashes)}")

    records.sort(key=lambda r: (
        r.get("family", "").casefold(),
        r.get("subfamily", "").casefold(),
        r["sha256"],
        r["face_index"],
    ))

    db_path = out / "catalog.db"
    create_database(db_path, records, duplicate_sources)

    export_status: dict[tuple[str, int], str] = {}
    if export_root and not args.no_export:
        print(f"Експорт придатних зразків у: {export_root}")
        export_status = export_fonts(export_root, records, duplicate_sources)

    manifest_path = out / "fonts_manifest.csv"
    write_manifest(manifest_path, records, duplicate_sources, export_status)

    ok = [r for r in records if r["status"] == "ok"]
    no_ya = sum(r["status"] == "no_ya" for r in records)
    empty = sum(r["status"] == "empty_ya" for r in records)
    errors = sum(r["status"] == "error" for r in records)
    variables = sum(r["is_variable"] for r in ok)
    exact_outline_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in ok:
        if record["glyph_signature"]:
            exact_outline_groups[record["glyph_signature"]].append(record)
    repeated_outline_groups = [
        group for group in exact_outline_groups.values() if len(group) > 1
    ]

    report_lines = [
        "ЗВІТ СКАНУВАННЯ ШРИФТІВ — ЛІТЕРА «Я»",
        "=" * 48,
        f"Джерела: {', '.join(str(root) for root in roots)}",
        f"Дата запуску: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"Знайдено файлів: {len(paths)}",
        f"Унікальних файлів за SHA-256: {len(hashes)}",
        f"Файлів із помилками читання/хешування: {len(hash_errors)}",
        f"Проаналізовано face шрифтів: {len(records)}",
        "",
        f"Придатна непорожня «Я»: {len(ok)}",
        f"Немає символу «Я»: {no_ya}",
        f"Порожній контур «Я»: {empty}",
        f"Помилки аналізу: {errors}",
        f"Variable fonts серед придатних face: {variables}",
        f"Груп точного збігу контуру «Я» (2+ зразки): {len(repeated_outline_groups)}",
        "",
        "Примітка: однаковий хеш контуру означає точний збіг записаних контурів",
        "після нормалізації координат, а не загальну візуальну схожість.",
        "Схожі, але не ідентичні зразки не відкидаються.",
        "",
        f"SQLite: {db_path}",
        f"CSV: {manifest_path}",
    ]
    if export_root:
        copied = sum(value.startswith("скопійовано") for value in export_status.values())
        already = sum(value.startswith("вже існує") for value in export_status.values())
        failed = sum(value.startswith("помилка") for value in export_status.values())
        report_lines += [
            f"Папка зразків: {export_root / 'Fonts'}",
            f"Скопійовано: {copied}",
            f"Вже існувало: {already}",
            f"Помилки експорту: {failed}",
        ]
    report_lines += [
        "",
        f"Тривалість: {time.time() - started:.1f} с",
    ]

    report_path = out / "report.txt"
    report_path.write_text("\n".join(report_lines), encoding="utf-8")

    if hash_errors:
        error_path = out / "scan_errors.txt"
        error_path.write_text(
            "\n".join(f"{path}\n  {error}" for path, error in hash_errors),
            encoding="utf-8",
        )

    print("\n" + "\n".join(report_lines))
    print("\nГотово.")
    return 0


if __name__ == "__main__":
    # Потрібно для коректного запуску multiprocessing у Windows,
    # навіть якщо в цій версії основний цикл послідовний.
    if os.name == "nt":
        import multiprocessing
        multiprocessing.freeze_support()
    raise SystemExit(main())
