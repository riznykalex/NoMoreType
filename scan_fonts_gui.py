#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import json
from collections.abc import Callable
from tkinter import filedialog, messagebox, scrolledtext, ttk
from pathlib import Path

from letter_database import (
    BuildCancelled,
    CYRILLIC_LOWERCASE,
    CYRILLIC_UPPERCASE,
    FEATURE_VERSION,
    RENDER_VERSION,
    build_letter_bases,
    letter_directory,
    UKRAINIAN_LOWERCASE,
    UKRAINIAN_UPPERCASE,
)
from image_search_gui import ImageSearchWindow


SCRIPT_DIR = Path(__file__).resolve().parent
IS_FROZEN = bool(getattr(sys, "frozen", False))
APP_DIR = Path(sys.executable).resolve().parent if IS_FROZEN else SCRIPT_DIR
SCANNER = (
    APP_DIR / "scan_fonts_v2.exe"
    if IS_FROZEN
    else SCRIPT_DIR / "scan_fonts_v2.py"
)
if IS_FROZEN:
    local_app_data = os.environ.get("LOCALAPPDATA")
    DATA_DIR = (
        Path(local_app_data)
        if local_app_data
        else Path.home() / "AppData" / "Local"
    ) / "NoMoreType"
else:
    DATA_DIR = SCRIPT_DIR
DEFAULT_OUTPUT_ROOT = DATA_DIR / "scan_out"


class FontScannerGUI:
    def __init__(self, root: tk.Tk | tk.Toplevel) -> None:
        self.root = root
        self.root.title("Бібліотека шрифтів")
        self.root.geometry("1100x900")
        self.root.minsize(1100, 900)
        self.process: subprocess.Popen[str] | None = None
        self.output_queue: queue.Queue[tuple[str, object]] = queue.Queue()

        self._build_ui()
        self._poll_output()

    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill="both", expand=True)

        summary = ttk.Label(
            main,
            text="Бібліотека шрифтів",
            font=("Segoe UI", 12, "bold"),
        )
        summary.pack(anchor="w", pady=(0, 8))

        sources_frame = ttk.LabelFrame(main, text="Джерела шрифтів", padding=8)
        sources_frame.pack(fill="both", expand=False)

        self.sources = tk.Listbox(sources_frame, height=5, selectmode="extended")
        self.sources.pack(side="left", fill="both", expand=True)
        sources_scroll = ttk.Scrollbar(
            sources_frame, orient="vertical", command=self.sources.yview
        )
        sources_scroll.pack(side="right", fill="y")
        self.sources.configure(yscrollcommand=sources_scroll.set)

        source_buttons = ttk.Frame(sources_frame)
        source_buttons.pack(side="right", fill="y", padx=(8, 0))
        self.add_button = ttk.Button(
            source_buttons, text="Додати папку", command=self.add_sources
        )
        self.add_button.pack(fill="x", pady=2)
        self.remove_button = ttk.Button(
            source_buttons, text="Видалити вибране", command=self.remove_sources
        )
        self.remove_button.pack(fill="x", pady=2)
        self.clear_button = ttk.Button(
            source_buttons, text="Очистити", command=self.clear_sources
        )
        self.clear_button.pack(fill="x", pady=2)

        paths_frame = ttk.LabelFrame(main, text="Результати", padding=8)
        paths_frame.pack(fill="x", pady=(8, 0))

        self.out_var = tk.StringVar(value=str(DEFAULT_OUTPUT_ROOT))
        ttk.Label(paths_frame, text="Папка бази та звітів:").grid(
            row=0, column=0, sticky="w"
        )
        self.out_entry = ttk.Entry(paths_frame, textvariable=self.out_var)
        self.out_entry.grid(row=0, column=1, sticky="ew", padx=6)
        self.out_browse = ttk.Button(
            paths_frame, text="Вибрати...", command=self.browse_output
        )
        self.out_browse.grid(row=0, column=2)

        self.export_enabled = tk.BooleanVar(value=False)
        export_check = ttk.Checkbutton(
            paths_frame,
            text="Копіювати придатні шрифти в окрему папку",
            variable=self.export_enabled,
            command=self.toggle_export,
        )
        export_check.grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 4))

        ttk.Label(paths_frame, text="Папка зразкової колекції:").grid(
            row=2, column=0, sticky="w"
        )
        self.export_entry = ttk.Entry(paths_frame, state="disabled")
        self.export_entry.grid(row=2, column=1, sticky="ew", padx=6)
        self.export_browse = ttk.Button(
            paths_frame,
            text="Вибрати...",
            command=self.browse_export,
            state="disabled",
        )
        self.export_browse.grid(row=2, column=2)
        paths_frame.columnconfigure(1, weight=1)

        actions = ttk.Frame(main)
        actions.pack(fill="x", pady=8)
        self.start_button = ttk.Button(
            actions, text="Запустити аналіз", command=self.start_scan
        )
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(
            actions, text="Зупинити", command=self.stop_scan, state="disabled"
        )
        self.stop_button.pack(side="left", padx=(8, 0))
        self.open_button = ttk.Button(
            actions, text="Відкрити папку результатів", command=self.open_output
        )
        self.open_button.pack(side="right")

        log_frame = ttk.LabelFrame(main, text="Хід виконання", padding=8)
        log_frame.pack(fill="x")
        self.log_expanded = tk.BooleanVar(value=False)
        log_toggle = ttk.Checkbutton(
            log_frame,
            text="Показати журнал",
            variable=self.log_expanded,
            command=lambda: self._toggle_operation_log(log_frame),
        )
        log_toggle.pack(anchor="w")
        self.operation_log_frame = log_frame
        self.log = scrolledtext.ScrolledText(
            log_frame, height=16, wrap="word", state="disabled"
        )

        self.builder_frame = ttk.LabelFrame(main, text="Символи та побудова баз", padding=8)
        self.builder_frame.pack(fill="both", expand=True, pady=(8, 0))
        self.builder = LetterBaseBuilderWindow(
            self.root,
            DEFAULT_OUTPUT_ROOT,
            embedded=self.builder_frame,
        )
        self.out_var.trace_add(
            "write",
            lambda *_: (
                self.builder.output_var.set(self.out_var.get()),
                self.builder._refresh_statuses(),
            ),
        )

    def add_sources(self) -> None:
        folder = filedialog.askdirectory(title="Оберіть папку з шрифтами")
        if not folder:
            return
        folder = str(Path(folder).resolve())
        existing = set(self.sources.get(0, "end"))
        if folder not in existing:
            self.sources.insert("end", folder)

    def remove_sources(self) -> None:
        for index in reversed(self.sources.curselection()):
            self.sources.delete(index)

    def clear_sources(self) -> None:
        self.sources.delete(0, "end")

    def browse_output(self) -> None:
        folder = filedialog.askdirectory(title="Оберіть папку для результатів")
        if folder:
            self.out_entry.delete(0, "end")
            self.out_entry.insert(0, str(Path(folder).resolve()))

    def browse_export(self) -> None:
        folder = filedialog.askdirectory(title="Оберіть папку для копіювання шрифтів")
        if folder:
            self.export_entry.delete(0, "end")
            self.export_entry.insert(0, str(Path(folder).resolve()))

    def toggle_export(self) -> None:
        state = "normal" if self.export_enabled.get() else "disabled"
        self.export_entry.configure(state=state)
        self.export_browse.configure(state=state)

    def open_output(self) -> None:
        folder = Path(self.out_entry.get().strip()).expanduser()
        if not folder.exists():
            messagebox.showwarning("Папка не знайдена", "Спочатку запустіть аналіз.")
            return
        os.startfile(str(folder.resolve()))

    def open_letter_builder(
        self,
        selected_character: str | None = None,
        on_complete: Callable[[], None] | None = None,
    ) -> None:
        output_root = Path(self.out_entry.get().strip()).expanduser()
        LetterBaseBuilderWindow(
            self.root, output_root, selected_character, on_complete
        )

    def open_image_search(self) -> None:
        output_root = Path(self.out_entry.get().strip()).expanduser()
        ImageSearchWindow(self.root, output_root, self.open_letter_builder)

    def append_log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    def _toggle_operation_log(self, frame: ttk.LabelFrame) -> None:
        if self.log_expanded.get():
            self.log.pack(fill="both", expand=True, pady=(6, 0))
        else:
            self.log.pack_forget()

    def set_running(self, running: bool) -> None:
        state = "disabled" if running else "normal"
        for button in (
            self.add_button,
            self.remove_button,
            self.clear_button,
            self.out_browse,
        ):
            button.configure(state=state)
        self.out_entry.configure(state="disabled" if running else "normal")
        self.start_button.configure(state="disabled" if running else "normal")
        self.stop_button.configure(state="normal" if running else "disabled")
        if running:
            self.export_browse.configure(state="disabled")
            self.export_entry.configure(state="disabled")
        else:
            self.toggle_export()

    def start_scan(self) -> None:
        roots = list(self.sources.get(0, "end"))
        out = self.out_entry.get().strip()
        if not roots:
            messagebox.showerror("Не обрано папки", "Додайте хоча б одну папку з шрифтами.")
            return
        if not out:
            messagebox.showerror("Не вказано папку", "Оберіть папку для результатів.")
            return

        missing = [folder for folder in roots if not Path(folder).is_dir()]
        if missing:
            messagebox.showerror(
                "Папка не знайдена",
                "Наступні папки більше не існують:\n" + "\n".join(missing),
            )
            return

        command = (
            [str(SCANNER), *roots, "--out", out]
            if IS_FROZEN
            else [sys.executable, "-u", str(SCANNER), *roots, "--out", out]
        )
        if self.export_enabled.get():
            export = self.export_entry.get().strip()
            if not export:
                messagebox.showerror(
                    "Не вказано папку експорту",
                    "Оберіть папку для копіювання шрифтів.",
                )
                return
            command.extend(["--export", export])
        else:
            command.append("--no-export")

        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self.append_log("Запуск аналізу...\n")
        self.set_running(True)

        def run() -> None:
            try:
                kwargs: dict[str, object] = {
                    "cwd": str(APP_DIR),
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.STDOUT,
                    "text": True,
                    "encoding": "utf-8",
                    "bufsize": 1,
                    "env": {**os.environ, "PYTHONIOENCODING": "utf-8"},
                }
                if os.name == "nt":
                    kwargs["creationflags"] = getattr(
                        subprocess, "CREATE_NO_WINDOW", 0
                    )
                self.process = subprocess.Popen(command, **kwargs)
                assert self.process.stdout is not None
                for line in self.process.stdout:
                    self.output_queue.put(("output", line))
                code = self.process.wait()
                self.output_queue.put(("done", code))
            except Exception as exc:
                self.output_queue.put(("error", str(exc)))

        threading.Thread(target=run, daemon=True).start()

    def stop_scan(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            self.append_log("\nЗупинку запиту надіслано.\n")

    def _poll_output(self) -> None:
        try:
            while True:
                kind, value = self.output_queue.get_nowait()
                if kind == "output":
                    self.append_log(str(value))
                elif kind == "done":
                    code = int(value)
                    self.append_log(
                        "\nАналіз завершено успішно.\n"
                        if code == 0
                        else f"\nАналіз завершено з кодом {code}.\n"
                    )
                    self.set_running(False)
                elif kind == "error":
                    self.append_log(f"\nПомилка запуску: {value}\n")
                    messagebox.showerror("Помилка запуску", str(value))
                    self.set_running(False)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_output)


class LetterBaseBuilderWindow:
    def __init__(
        self,
        parent: tk.Tk | tk.Toplevel,
        output_root: Path,
        selected_character: str | None = None,
        on_complete: Callable[[], None] | None = None,
        embedded: ttk.Frame | None = None,
    ) -> None:
        self.embedded = embedded
        if embedded is None:
            self.window = tk.Toplevel(parent)
            self.window.title("Бібліотека шрифтів")
            self.window.geometry("900x760")
            self.window.minsize(760, 620)
        else:
            self.window = embedded
        self.output_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self.cancel_event = threading.Event()
        self.running = False
        self.close_when_done = False
        self.on_complete = on_complete
        self.letter_vars: dict[str, tk.BooleanVar] = {}
        self.letter_checks: dict[str, tk.Button] = {}
        self.letter_widgets: list[tk.Button] = []
        self.selection_buttons: list[ttk.Button] = []
        self.letter_style = ttk.Style(self.window)
        self.letter_style.configure("LetterBaseMissing.TCheckbutton", foreground="#b00020")
        self.letter_style.configure("LetterBasePresent.TCheckbutton", foreground="#006400")

        self.catalog_var = tk.StringVar(value=str(output_root / "catalog.db"))
        self.fonts_var = tk.StringVar(
            value=str(APP_DIR / "sample_fonts" / "Fonts")
            if (APP_DIR / "sample_fonts" / "Fonts").is_dir()
            else ""
        )
        self.output_var = tk.StringVar(value=str(output_root))

        self._build_ui()
        if selected_character in self.letter_vars:
            self.letter_vars[selected_character].set(True)
        if self.embedded is None:
            self.window.protocol("WM_DELETE_WINDOW", self._on_close)
        self._refresh_statuses()
        self._poll_output()

    def _build_ui(self) -> None:
        self.scroll_canvas = tk.Canvas(
            self.window,
            borderwidth=0,
            highlightthickness=0,
        )
        self.builder_scrollbar = ttk.Scrollbar(
            self.window,
            orient="vertical",
            command=self.scroll_canvas.yview,
        )
        self.scroll_canvas.configure(yscrollcommand=self.builder_scrollbar.set)
        self.builder_scrollbar.pack(side="right", fill="y")
        self.scroll_canvas.pack(side="left", fill="both", expand=True)
        main = ttk.Frame(self.scroll_canvas, padding=12)
        self.scroll_window = self.scroll_canvas.create_window(
            (0, 0),
            window=main,
            anchor="nw",
        )
        main.bind(
            "<Configure>",
            lambda event: self.scroll_canvas.configure(
                scrollregion=self.scroll_canvas.bbox("all")
            ),
        )
        self.scroll_canvas.bind(
            "<Configure>",
            lambda event: self.scroll_canvas.itemconfigure(
                self.scroll_window,
                width=event.width,
            ),
        )
        self.scroll_canvas.bind_all(
            "<MouseWheel>",
            lambda event: self.scroll_canvas.yview_scroll(
                int(-1 * (event.delta / 120)),
                "units",
            ),
        )

        ttk.Label(
            main,
            text=(
                "Оберіть літери для створення нормалізованих еталонів. "
                "Кожна база зберігатиметься окремо в папці letters/U+XXXX."
            ),
            wraplength=850,
        ).pack(anchor="w", pady=(0, 8))
        ttk.Label(
            main,
            text="Темно-зелений — база готова; червоний — бази немає або вона застаріла.",
        ).pack(anchor="w", pady=(0, 8))

        paths = ttk.LabelFrame(main, text="Джерела та збереження", padding=8)
        paths.pack(fill="x")
        self.catalog_entry = self._path_row(
            paths, 0, "Каталог шрифтів:", self.catalog_var, self._browse_catalog
        )
        self.fonts_entry = self._path_row(
            paths, 1, "Папка бібліотеки шрифтів:", self.fonts_var, self._browse_fonts
        )
        self.output_entry = self._path_row(
            paths, 2, "Папка баз даних:", self.output_var, self._browse_output
        )
        ttk.Label(
            paths,
            text=(
                "Файли з цієї папки також додаються до каталогу; для недоступних "
                "початкових шляхів копії звіряються за SHA-256."
            ),
            wraplength=800,
        ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))
        paths.columnconfigure(1, weight=1)

        controls = ttk.Frame(main)
        controls.pack(fill="x", pady=8)
        self.selection_buttons.extend([
            ttk.Button(controls, text="Рекомендовані", command=self._select_recommended),
            ttk.Button(controls, text="Усі", command=self._select_all_characters),
            ttk.Button(controls, text="Усі великі", command=self._select_upper),
            ttk.Button(controls, text="Усі малі", command=self._select_lower),
        ])
        for index, button in enumerate(self.selection_buttons):
            button.pack(side="left", padx=(6, 0) if index else 0)
        self.selection_label = ttk.Label(controls)
        self.selection_label.pack(side="right")

        self.character_grid = ttk.Frame(main)
        self.character_grid.pack(fill="x", pady=(4, 4))
        self._character_grid_row = 0
        self._add_letter_grid("Великі літери", UKRAINIAN_UPPERCASE)
        self._add_letter_grid("Малі літери", UKRAINIAN_LOWERCASE)
        self._add_letter_grid("Цифри", tuple("0123456789"))
        for variable in self.letter_vars.values():
            variable.trace_add("write", self._update_selection_count)
        self._update_selection_count()

        actions = ttk.Frame(main)
        actions.pack(fill="x", pady=(0, 6))
        ttk.Label(actions, text="Після вибору літер запустіть побудову:").pack(
            side="left"
        )
        self.build_button = ttk.Button(
            actions, text="Створити / перебудувати бази", command=self._start_build
        )
        self.build_button.pack(side="left", padx=(8, 0))
        self.cancel_button = ttk.Button(
            actions, text="Зупинити", command=self._cancel_build, state="disabled"
        )
        self.cancel_button.pack(side="left", padx=(6, 0))

        progress_frame = ttk.LabelFrame(main, text="Побудова", padding=8)
        progress_frame.pack(fill="both", expand=True, pady=(8, 0))
        self.progress_label = ttk.Label(progress_frame, text="Оберіть літери та запустіть побудову.")
        self.progress_label.pack(anchor="w")
        self.progress = ttk.Progressbar(progress_frame, mode="indeterminate")
        self.progress.pack(fill="x", pady=(5, 8))
        self.log_expanded = tk.BooleanVar(value=False)
        self.log_toggle = ttk.Checkbutton(
            progress_frame,
            text="Показати хід виконання",
            variable=self.log_expanded,
            command=self._toggle_builder_log,
        )
        self.log_toggle.pack(anchor="w")
        self.log = scrolledtext.ScrolledText(
            progress_frame, height=8, wrap="word", state="disabled"
        )

    def _path_row(
        self,
        parent: ttk.LabelFrame,
        row: int,
        label: str,
        variable: tk.StringVar,
        browse: Callable[[], None],
    ) -> ttk.Entry:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=2)
        entry = ttk.Entry(parent, textvariable=variable)
        entry.grid(row=row, column=1, sticky="ew", padx=6, pady=2)
        button = ttk.Button(parent, text="Вибрати...", command=browse)
        button.grid(row=row, column=2, pady=2)
        if not hasattr(self, "path_buttons"):
            self.path_buttons: list[ttk.Button] = []
        self.path_buttons.append(button)
        return entry

    def _add_letter_grid(self, title: str, letters: tuple[str, ...]) -> None:
        start_row = getattr(self, "_character_grid_row", 0)
        ttk.Label(
            self.character_grid,
            text=title,
        ).grid(row=start_row, column=0, columnspan=12, sticky="w", pady=(4, 2))
        columns = 12
        for index, letter in enumerate(letters):
            variable = tk.BooleanVar(value=False)
            self.letter_vars[letter] = variable
            button = tk.Button(
                self.character_grid,
                text=letter,
                width=3,
                height=1,
                relief="flat",
                borderwidth=1,
                background="#ffffff",
                foreground="#111111",
                activebackground="#dff4e5",
                command=lambda character=letter: self._toggle_letter(character),
            )
            button.grid(
                row=start_row + 1 + index // columns,
                column=index % columns,
                padx=1,
                pady=1,
                sticky="n",
            )
            variable.trace_add(
                "write",
                lambda *_args, character=letter: self._update_letter_cell(character),
            )
            self.letter_widgets.append(button)
            self.letter_checks[letter] = button
        rows = (len(letters) + columns - 1) // columns
        self._character_grid_row = start_row + 1 + rows + 1

    def _toggle_letter(self, letter: str) -> None:
        variable = self.letter_vars[letter]
        variable.set(not variable.get())

    def _update_letter_cell(self, letter: str) -> None:
        button = self.letter_checks[letter]
        if self.letter_vars[letter].get():
            button.configure(relief="sunken", borderwidth=2)
        else:
            button.configure(relief="flat", borderwidth=1)

    def _browse_catalog(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.window,
            title="Оберіть каталог шрифтів",
            filetypes=[("SQLite database", "*.db"), ("Усі файли", "*.*")],
        )
        if path:
            self.catalog_var.set(str(Path(path).resolve()))
            if not self.output_var.get().strip():
                self.output_var.set(str(Path(path).resolve().parent))
            self._refresh_statuses()

    def _browse_fonts(self) -> None:
        folder = filedialog.askdirectory(
            parent=self.window, title="Оберіть папку з копіями шрифтів"
        )
        if folder:
            self.fonts_var.set(str(Path(folder).resolve()))

    def _browse_output(self) -> None:
        folder = filedialog.askdirectory(
            parent=self.window, title="Оберіть папку для баз літер"
        )
        if folder:
            self.output_var.set(str(Path(folder).resolve()))
            self._refresh_statuses()

    def _select_upper(self) -> None:
        for letter in UKRAINIAN_UPPERCASE:
            self.letter_vars[letter].set(True)

    def _select_lower(self) -> None:
        for letter in UKRAINIAN_LOWERCASE:
            self.letter_vars[letter].set(True)

    def _select_recommended(self) -> None:
        recommended = {"Ж", "Я", "Ф"}
        for letter, variable in self.letter_vars.items():
            variable.set(letter in recommended)

    def _select_all_characters(self) -> None:
        for variable in self.letter_vars.values():
            variable.set(True)

    def _clear_selection(self) -> None:
        for variable in self.letter_vars.values():
            variable.set(False)

    def _update_selection_count(self, *_: object) -> None:
        count = sum(variable.get() for variable in self.letter_vars.values())
        self.selection_label.configure(text=f"Вибрано літер: {count}")

    def _refresh_statuses(self) -> None:
        output_root = Path(self.output_var.get().strip()).expanduser()
        for letter, button in self.letter_checks.items():
            info_path = (
                output_root / "letters" / letter_directory(letter) / "letter.json"
            )
            if not info_path.is_file():
                button.configure(background="#ffffff", foreground="#111111")
                continue
            try:
                info = json.loads(info_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                button.configure(background="#ffffff", foreground="#111111")
                continue
            if not isinstance(info, dict):
                button.configure(background="#ffffff", foreground="#111111")
                continue

            base_files = (
                info_path.parent / "features.npy",
                info_path.parent / "faces.npy",
                info_path.parent / "glyphs.npz",
                info_path.parent / "meta.jsonl",
            )
            if (
                info.get("render_ver") != RENDER_VERSION
                or info.get("feature_ver") != FEATURE_VERSION
                or not all(path.is_file() for path in base_files)
            ):
                button.configure(background="#ffffff", foreground="#111111")
            elif (
                info.get("state") in {"ready", "partial"}
                and isinstance(info.get("n_faces"), int)
                and info["n_faces"] > 0
            ):
                button.configure(background="#167d3a", foreground="#ffffff")
            else:
                button.configure(background="#ffffff", foreground="#111111")

    def _set_running(self, running: bool) -> None:
        self.running = running
        state = "disabled" if running else "normal"
        for entry in (self.catalog_entry, self.fonts_entry, self.output_entry):
            entry.configure(state=state)
        for button in self.path_buttons:
            button.configure(state=state)
        self.build_button.configure(state=state)
        self.cancel_button.configure(state="normal" if running else "disabled")
        for button in self.selection_buttons:
            button.configure(state=state)
        for widget in self.letter_widgets:
            widget.configure(state=state)
        if running:
            self.progress.start(10)
        else:
            self.progress.stop()
            self._refresh_statuses()

    def _append_log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _toggle_builder_log(self) -> None:
        if self.log_expanded.get():
            self.log.pack(fill="both", expand=True, pady=(6, 0))
        else:
            self.log.pack_forget()

    def _start_build(self) -> None:
        selected = [
            letter
            for letter, variable in self.letter_vars.items()
            if variable.get()
        ]
        if not selected:
            messagebox.showerror(
                "Не обрано літер", "Оберіть одну або кілька літер.", parent=self.window
            )
            return

        catalog = Path(self.catalog_var.get().strip()).expanduser()
        output_value = self.output_var.get().strip()
        if not output_value:
            messagebox.showerror(
                "Не вказано папку результатів",
                "Оберіть папку для баз літер.",
                parent=self.window,
            )
            return
        output_root = Path(output_value).expanduser()
        fonts_value = self.fonts_var.get().strip()
        font_directory = Path(fonts_value).expanduser() if fonts_value else None
        if not catalog.is_file():
            messagebox.showerror(
                "Каталог не знайдено",
                "Оберіть наявний файл catalog.db.",
                parent=self.window,
            )
            return
        self.cancel_event.clear()
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self._set_running(True)
        self.progress_label.configure(
            text=f"Побудова для літер: {' '.join(selected)}"
        )

        def run() -> None:
            try:
                result = build_letter_bases(
                    catalog,
                    output_root,
                    selected,
                    font_directory,
                    progress=lambda text: self.output_queue.put(("progress", text)),
                    cancel_event=self.cancel_event,
                )
                self.output_queue.put(("done", result))
            except BuildCancelled:
                self.output_queue.put(("cancelled", None))
            except Exception as exc:
                self.output_queue.put(("error", exc))

        threading.Thread(target=run, daemon=True).start()

    def _cancel_build(self) -> None:
        self.cancel_event.set()
        self.progress_label.configure(text="Зупиняю після поточного кроку...")

    def _on_close(self) -> None:
        self.close_when_done = True
        if self.running:
            self.cancel_event.set()
            self.progress_label.configure(text="Зупиняю перед закриттям вікна...")

    def _poll_output(self) -> None:
        try:
            while True:
                kind, value = self.output_queue.get_nowait()
                if kind == "progress":
                    text = str(value)
                    self._append_log(text)
                    self.progress_label.configure(text=text)
                elif kind == "done":
                    results = value
                    assert isinstance(results, list)
                    for info in results:
                        self._append_log(
                            f"Готово: {info['char']} — {info['n_faces']} гліфів, "
                            f"стан {info['state']}, помилок/недоступних face: "
                            f"{info['error_count']}."
                        )
                    self.progress_label.configure(text="Побудову завершено.")
                    self._set_running(False)
                    if self.on_complete is not None:
                        self.on_complete()
                elif kind == "cancelled":
                    self._append_log(
                        "Побудову зупинено. Уже завершені бази збережені."
                    )
                    self.progress_label.configure(text="Побудову зупинено.")
                    self._set_running(False)
                elif kind == "error":
                    error = value
                    self._append_log(f"Помилка: {error}")
                    self.progress_label.configure(text="Побудова завершилася з помилкою.")
                    self._set_running(False)
                    messagebox.showerror(
                        "Помилка побудови", str(error), parent=self.window
                    )
        except queue.Empty:
            pass
        if self.embedded is None and self.close_when_done and not self.running:
            self.window.destroy()
            return
        self.window.after(100, self._poll_output)


def main() -> int:
    root = tk.Tk()
    try:
        from ctypes import windll

        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root.withdraw()
    output_root = DEFAULT_OUTPUT_ROOT
    search_window: ImageSearchWindow | None = None

    def open_builder(
        selected_character: str | None, on_complete: Callable[[], None]
    ) -> None:
        target_root = search_window.output_root if search_window is not None else output_root
        LetterBaseBuilderWindow(
            root, target_root, selected_character, on_complete
        )

    def open_font_library() -> None:
        if not SCANNER.exists():
            messagebox.showerror(
                "Файл не знайдено", f"Не знайдено: {SCANNER}", parent=root
            )
            return
        scanner_window = tk.Toplevel(root)
        scanner = FontScannerGUI(scanner_window)

        def update_search_output_root(*_: object) -> None:
            if search_window is not None and scanner.out_var.get().strip():
                search_window.output_root = Path(
                    scanner.out_var.get().strip()
                ).expanduser()

        scanner.out_var.trace_add("write", update_search_output_root)

    search_window = ImageSearchWindow(
        root, output_root, open_builder, open_font_library
    )
    search_window.window.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
