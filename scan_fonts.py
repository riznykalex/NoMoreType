#!/usr/bin/env python3
"""
scan_fonts.py: сканування колекції TTF, видалення дублікатів, відбір за підтримкою кирилиці.

Оригінальні файли НЕ змінюються. Результат: catalog.db (SQLite), fonts_report.csv, report.txt
та (опційно) папка з відібраними унікальними шрифтами.

Приклади:
  python scan_fonts.py D:\\Fonts
  python scan_fonts.py D:\\Fonts --export D:\\FontsCyr --letters ЯЖД
  python scan_fonts.py D:\\Fonts --export D:\\FontsUA --ua-full --link

Залежності: pip install fonttools
"""
import argparse
import csv
import hashlib
import os
import re
import shutil
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.ttLib import TTFont

UA_UPPER = "АБВГҐДЕЄЖЗИІЇЙКЛМНОПРСТУФХЦЧШЩЬЮЯ"   # 33 літери українського алфавіту
UA_LOWER = UA_UPPER.lower()
RU_EXTRA = "ЫЭЪЁыэъё"
CHECK = UA_UPPER + UA_LOWER + RU_EXTRA
SIG_CHARS = "ЯЖДРФа"        # літери, за контурами яких визначаємо однакові форми


def lp(path):
    """Підтримка довгих шляхів Windows (> 260 символів)."""
    p = os.path.abspath(str(path))
    if os.name == "nt" and not p.startswith("\\\\?\\"):
        if p.startswith("\\\\"):
            return "\\\\?\\UNC\\" + p[2:]
        return "\\\\?\\" + p
    return p


# ---------------------------------------------------------------- фаза 1: хеші
def hash_file(path):
    try:
        h = hashlib.sha1()
        with open(lp(path), "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return path, h.hexdigest(), os.path.getsize(lp(path)), ""
    except Exception as e:
        return path, None, 0, repr(e)


# ------------------------------------------------------------ фаза 2: аналіз
def _nonempty(gs, name):
    try:
        bp = BoundsPen(gs)
        gs[name].draw(bp)
        return bp.bounds is not None
    except Exception:
        return False


def _outline_sig(gs, name, k):
    pen = DecomposingRecordingPen(gs)
    gs[name].draw(pen)
    h = hashlib.md5()
    for op, args in pen.value:
        h.update(op.encode())
        for pt in args:
            if isinstance(pt, tuple):
                h.update(("%d,%d;" % (round(pt[0] * k), round(pt[1] * k))).encode())
    return h.hexdigest()


def analyze(job):
    sha1, path = job
    rec = dict(sha1=sha1, status="ok", error="", family="", style="", version="",
               license="", license_url="", is_variable=0, n_instances=1, weight=0,
               italic=0, upem=0, letters="", n_letters=0, shape_sig="")
    try:
        with open(lp(path), "rb") as fh:
            font = TTFont(fh, lazy=True)
            cmap = font.getBestCmap() or {}
            gs = font.getGlyphSet()
            upem = font["head"].unitsPerEm if "head" in font else 1000
            rec["upem"] = upem

            def nm(i):
                try:
                    return (font["name"].getDebugName(i) or "").strip()
                except Exception:
                    return ""
            rec["family"] = nm(16) or nm(1)
            rec["style"] = nm(17) or nm(2)
            rec["version"] = nm(5)
            rec["license"] = nm(13)[:300]
            rec["license_url"] = nm(14)
            if "OS/2" in font:
                os2 = font["OS/2"]
                rec["weight"] = getattr(os2, "usWeightClass", 0)
                rec["italic"] = int(bool(getattr(os2, "fsSelection", 0) & 1))
            if "post" in font and getattr(font["post"], "italicAngle", 0):
                rec["italic"] = 1
            if "fvar" in font:
                rec["is_variable"] = 1
                rec["n_instances"] = max(1, len(font["fvar"].instances))

            # літера вважається підтримуваною, якщо є в cmap, не .notdef і має контур
            ok_letters, names = [], []
            for ch in CHECK:
                name = cmap.get(ord(ch))
                if name and name != ".notdef" and name in gs and _nonempty(gs, name):
                    ok_letters.append(ch)
                    names.append(name)
            rec["letters"] = "".join(ok_letters)
            rec["n_letters"] = len(ok_letters)

            # заглушки: багато літер, але майже всі на одних і тих самих гліфах
            if len(ok_letters) >= 10 and len(set(names)) < 0.3 * len(names):
                rec["status"] = "suspicious"
            # «Я» ідентична .notdef
            if "Я" in ok_letters and ".notdef" in gs:
                try:
                    k = 1000.0 / upem
                    if _outline_sig(gs, cmap[ord("Я")], k) == _outline_sig(gs, ".notdef", k):
                        rec["status"] = "suspicious"
                except Exception:
                    pass
            if not ok_letters:
                rec["status"] = "no_cyrillic"

            # підпис форми: хеш нормованих контурів кількох літер
            k = 1000.0 / upem
            h = hashlib.md5()
            n = 0
            for ch in SIG_CHARS:
                if ch in ok_letters:
                    h.update(ch.encode())
                    h.update(_outline_sig(gs, cmap[ord(ch)], k).encode())
                    n += 1
            rec["shape_sig"] = h.hexdigest() if n else ""
    except Exception as e:
        rec["status"] = "broken"
        rec["error"] = repr(e)[:300]
    return rec


# --------------------------------------------------------------------- утиліти
def progress(i, total, t0, label):
    if i % 500 == 0 or i == total:
        el = time.time() - t0
        print(f"  {label}: {i}/{total}  ({el:.0f} с)", flush=True)


def safe(s):
    return re.sub(r"[^\w\-]+", "_", s, flags=re.UNICODE).strip("_")[:60] or "font"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", help="папка з колекцією шрифтів")
    ap.add_argument("--out", default="scan_out", help="папка для catalog.db і звітів")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--export", help="папка, куди скопіювати відібрані унікальні шрифти")
    ap.add_argument("--letters", default="Я", help="літери, які мають бути у шрифті (за замовчуванням Я)")
    ap.add_argument("--ua-full", action="store_true", help="вимагати повний український алфавіт (великі й малі)")
    ap.add_argument("--link", action="store_true", help="жорсткі посилання замість копій (той самий диск)")
    args = ap.parse_args()

    root = Path(args.root)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    # ---- збір файлів
    print("Пошук .ttf файлів...")
    files = []
    for dp, _, fns in os.walk(lp(root)):
        for fn in fns:
            if fn.lower().endswith(".ttf"):
                files.append(os.path.join(dp, fn).replace("\\\\?\\", ""))
    print(f"  знайдено {len(files)}")

    def owner(p):
        try:
            rel = Path(p).relative_to(root)
            return rel.parts[0] if len(rel.parts) > 1 else ""
        except Exception:
            return ""

    # ---- фаза 1: хеші
    print("Фаза 1/2: хешування...")
    by_sha, size_of, hash_errors = defaultdict(list), {}, []
    with ProcessPoolExecutor(args.workers) as pool:
        for i, (p, sha, size, err) in enumerate(pool.map(hash_file, files, chunksize=32), 1):
            if sha:
                by_sha[sha].append(p)
                size_of[sha] = size
            else:
                hash_errors.append((p, err))
            progress(i, len(files), t0, "хеші")
    print(f"  унікальних за вмістом: {len(by_sha)}")

    # ---- фаза 2: аналіз унікальних
    print("Фаза 2/2: аналіз шрифтів...")
    jobs = [(sha, sorted(paths)[0]) for sha, paths in by_sha.items()]
    recs = []
    with ProcessPoolExecutor(args.workers) as pool:
        for i, r in enumerate(pool.map(analyze, jobs, chunksize=16), 1):
            r["size"] = size_of[r["sha1"]]
            recs.append(r)
            progress(i, len(jobs), t0, "аналіз")

    # ---- групи дублікатів за формою
    groups = defaultdict(list)
    for r in recs:
        if r["shape_sig"]:
            key = f'{r["shape_sig"]}|{r["family"].lower()}|{r["style"].lower()}'
        else:
            key = "sha:" + r["sha1"]
        r["dup_group"] = key
        groups[key].append(r)
    for members in groups.values():
        members.sort(key=lambda r: (-r["n_letters"], -r["size"], min(by_sha[r["sha1"]])))
        for j, r in enumerate(members):
            r["is_primary"] = int(j == 0)

    # ---- база даних
    dbp = out / "catalog.db"
    if dbp.exists():
        dbp.unlink()
    con = sqlite3.connect(dbp)
    con.executescript("""
    CREATE TABLE file(sha1 TEXT PRIMARY KEY, size INT, status TEXT, error TEXT, family TEXT, style TEXT,
      version TEXT, license TEXT, license_url TEXT, is_variable INT, n_instances INT, weight INT, italic INT,
      upem INT, letters TEXT, n_letters INT, shape_sig TEXT, dup_group TEXT, is_primary INT, n_copies INT);
    CREATE TABLE path(sha1 TEXT, path TEXT, owner TEXT);
    CREATE INDEX idx_path_sha ON path(sha1);
    CREATE INDEX idx_file_group ON file(dup_group);
    """)
    cols = ["sha1", "size", "status", "error", "family", "style", "version", "license", "license_url",
            "is_variable", "n_instances", "weight", "italic", "upem", "letters", "n_letters",
            "shape_sig", "dup_group", "is_primary"]
    for r in recs:
        r["n_copies"] = len(by_sha[r["sha1"]])
        con.execute(f"INSERT INTO file({','.join(cols)},n_copies) VALUES ({','.join('?' * (len(cols) + 1))})",
                    [r[c] for c in cols] + [r["n_copies"]])
        con.executemany("INSERT INTO path VALUES (?,?,?)",
                        [(r["sha1"], p, owner(p)) for p in by_sha[r["sha1"]]])
    con.commit()
    con.close()

    # ---- CSV для перегляду в Excel (лише основні копії)
    with open(out / "fonts_report.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["family", "style", "status", "n_letters", "letters", "variable", "weight", "italic",
                    "copies", "path"])
        for r in sorted(recs, key=lambda r: (r["family"].lower(), r["style"].lower())):
            if r["is_primary"]:
                w.writerow([r["family"], r["style"], r["status"], r["n_letters"], r["letters"],
                            r["is_variable"], r["weight"], r["italic"], r["n_copies"],
                            sorted(by_sha[r["sha1"]])[0]])

    # ---- статистика
    prim = [r for r in recs if r["is_primary"]]
    good = [r for r in prim if r["status"] in ("ok",)]
    ua_all = set(UA_UPPER + UA_LOWER)
    ua_full = [r for r in good if ua_all <= set(r["letters"])]
    has_ya = [r for r in good if "Я" in r["letters"]]
    clones = defaultdict(set)
    for r in prim:
        if r["shape_sig"]:
            clones[r["shape_sig"]].add((r["family"].lower(), r["style"].lower()))
    renamed = sum(1 for v in clones.values() if len(v) > 1)
    fs = defaultdict(set)
    for r in prim:
        fs[(r["family"].lower(), r["style"].lower())].add(r["shape_sig"] or r["sha1"])
    collisions = sum(1 for v in fs.values() if len(v) > 1)

    lines = [
        f"Папка:                                   {root}",
        f"Знайдено .ttf файлів:                    {len(files)}",
        f"Не вдалося прочитати (I/O):              {len(hash_errors)}",
        f"Унікальних за вмістом (sha1):            {len(by_sha)}",
        f"Унікальних за формою літер і назвою:     {len(prim)}",
        f"  з них зламані / не відкриваються:      {sum(r['status'] == 'broken' for r in prim)}",
        f"  підозрілі (заглушки):                  {sum(r['status'] == 'suspicious' for r in prim)}",
        f"  без кирилиці:                          {sum(r['status'] == 'no_cyrillic' for r in prim)}",
        f"  з кирилицею (хоч одна літера):         {len(good)}",
        f"  з літерою Я:                           {len(has_ya)}",
        f"  з повним українським алфавітом:        {len(ua_full)}",
        f"Variable-шрифтів серед основних:         {sum(r['is_variable'] for r in prim)}",
        f"Однакова форма, але різні назви (груп):  {renamed}",
        f"Однакова назва, але різна форма (груп):  {collisions}   <- різні версії або підміни",
        f"Час: {time.time() - t0:.0f} с",
        "",
        "Покриття українських літер серед шрифтів з кирилицею (великі / малі):",
    ]
    cnt = Counter()
    for r in good:
        cnt.update(r["letters"])
    row = []
    for u in UA_UPPER:
        row.append(f"{u}{u.lower()}: {cnt[u]}/{cnt[u.lower()]}")
        if len(row) == 6:
            lines.append("  " + "   ".join(row))
            row = []
    if row:
        lines.append("  " + "   ".join(row))
    report = "\n".join(lines)
    (out / "report.txt").write_text(report, encoding="utf-8")
    print("\n" + report)

    # ---- експорт відібраних
    if args.export:
        need = set(UA_UPPER + UA_LOWER) if args.ua_full else set(args.letters)
        dest = Path(args.export)
        dest.mkdir(parents=True, exist_ok=True)
        picked = [r for r in good if need <= set(r["letters"])]
        print(f"\nЕкспорт: {len(picked)} шрифтів із літерами {''.join(sorted(need))[:20]}... -> {dest}")
        for r in picked:
            src = sorted(by_sha[r["sha1"]])[0]
            name = f'{safe(r["family"])}_{safe(r["style"])}_{r["sha1"][:8]}.ttf'
            target = dest / name
            if target.exists():
                continue
            try:
                if args.link:
                    os.link(lp(src), lp(target))
                else:
                    shutil.copy2(lp(src), lp(target))
            except Exception:
                shutil.copy2(lp(src), lp(target))
        print("Готово.")


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()
