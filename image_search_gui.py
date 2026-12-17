#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import json
import math
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageTk

from letter_database import CYRILLIC_LOWERCASE, CYRILLIC_UPPERCASE
from image_search import (
    LetterBase,
    LetterBaseInfo,
    SearchMatch,
    available_letter_bases,
    load_letter_base,
    license_tag,
    normalize_query_crop,
    rank_matches,
    similarity_colors,
    similarity_grade,
    similarity_label,
)


class ImageSearchWindow:
    def __init__(
        self,
        parent: tk.Tk | tk.Toplevel,
        output_root: Path,
        on_build_bases: (
            Callable[[str | None, Callable[[], None]], None] | None
        ) = None,
        on_manage_fonts: Callable[[], None] | None = None,
    ) -> None:
        self.window = tk.Toplevel(parent)
        self.window.title("Пошук шрифту за зображенням")
        self.window.geometry("1120x780")
        self.window.minsize(900, 650)
        self.output_root = output_root
        self.on_build_bases = on_build_bases
        self.on_manage_fonts = on_manage_fonts
        self.bases: dict[str, LetterBaseInfo] = {}
        self.base: LetterBase | None = None
        self.current_character: str | None = None
        self.matches: list[SearchMatch] = []
        self.image: Image.Image | None = None
        self.image_path: Path | None = None
        self.image_photo: ImageTk.PhotoImage | None = None
        self.query_photo: ImageTk.PhotoImage | None = None
        self.match_photo: ImageTk.PhotoImage | None = None
        self.display_scale = 1.0
        self.display_offset = (0, 0)
        self.display_size = (0, 0)
        self.quad_points: list[tuple[float, float]] | None = None
        self.drag_start: tuple[float, float] | None = None
        self.drag_rectangle: int | None = None
        self.drag_mode: str | None = None
        self.drag_node_index: int | None = None
        self.drag_start_image: tuple[float, float] | None = None
        self.drag_start_quad: list[tuple[float, float]] | None = None
        self.selected_node_index: int | None = None
        self.query_bitmap: np.ndarray | None = None
        self.query_aspect: float | None = None

        self._build_ui()
        self._refresh_bases()

    def _build_ui(self) -> None:
        main = ttk.Frame(self.window, padding=10)
        main.pack(fill="both", expand=True)

        top = ttk.Frame(main)
        top.pack(fill="x", pady=(0, 8))
        self.letter_var = tk.StringVar()
        self.open_button = ttk.Button(
            top, text="Завантажити зображення", command=self._open_image
        )
        self.open_button.pack(side="left")
        ttk.Label(top, text="Поворот").pack(side="left", padx=(12, 4))
        self.angle_var = tk.IntVar(value=0)
        self.angle_scale = ttk.Scale(
            top, from_= -45, to=45, orient="horizontal",
            variable=self.angle_var, length=150,
            command=lambda _value: self._update_query_preview(),
        )
        self.angle_scale.pack(side="left")
        ttk.Label(top, textvariable=self.angle_var).pack(side="left", padx=(4, 0))
        ttk.Label(top, text="°").pack(side="left")
        self.character_button = ttk.Button(
            top,
            text="Символ: не обрано",
            command=lambda: self._open_builder(self.current_character),
        )
        self.character_button.pack(side="left", padx=(12, 0))
        self.compare_button = ttk.Button(
            top, text="Знайти", command=self._search, state="disabled"
        )
        self.compare_button.pack(side="right")
        if self.on_manage_fonts is not None:
            ttk.Button(
                top, text="⚙", width=3, command=self.on_manage_fonts
            ).pack(side="right", padx=(0, 6))

        database_frame = ttk.Frame(main)
        database_frame.pack(fill="x", pady=(0, 6))
        self.database_summary = tk.StringVar(value="Бібліотека ще не створена.")
        ttk.Label(
            database_frame,
            textvariable=self.database_summary,
            wraplength=650,
            justify="left",
        ).pack(side="left", fill="x", expand=True)

        self.status_var = tk.StringVar(value="Завантажте зображення, оберіть символ і натисніть «Знайти».")
        ttk.Label(main, textvariable=self.status_var, wraplength=1080).pack(
            fill="x", pady=(0, 6)
        )

        panes = ttk.Panedwindow(main, orient="horizontal")
        panes.pack(fill="both", expand=True)
        left = ttk.LabelFrame(
            panes,
            text="Виділення символу",
            padding=6,
        )
        right = ttk.Frame(panes)
        panes.add(left, weight=3)
        panes.add(right, weight=2)

        self.canvas = tk.Canvas(left, background="#333333", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self._draw_source_image)
        self.canvas.bind("<ButtonPress-1>", self._begin_crop)
        self.canvas.bind("<B1-Motion>", self._update_crop_drag)
        self.canvas.bind("<ButtonRelease-1>", self._finish_crop)
        self.canvas.bind("<Configure>", self._show_empty_canvas_hint)
        self.window.bind("<Control-v>", self._paste_image)
        self.window.bind("<Control-V>", self._paste_image)

        previews = ttk.Frame(right)
        previews.pack(fill="x")
        query_frame = ttk.LabelFrame(previews, text="Виділений символ", padding=4)
        query_frame.pack(side="left", fill="both", expand=True, padx=(0, 4))
        self.query_canvas = tk.Canvas(
            query_frame, width=170, height=170, background="#eeeeee", highlightthickness=0
        )
        self.query_canvas.pack(fill="both", expand=True)
        match_frame = ttk.LabelFrame(previews, text="Вибраний збіг", padding=4)
        match_frame.pack(side="left", fill="both", expand=True, padx=(4, 0))
        self.match_canvas = tk.Canvas(
            match_frame, width=170, height=170, background="#eeeeee", highlightthickness=0
        )
        self.match_canvas.pack(fill="both", expand=True)

        results_frame = ttk.LabelFrame(right, text="Збіг", padding=6)
        results_frame.pack(fill="both", expand=True, pady=(8, 0))
        columns = ("rank", "family", "style", "similarity")
        self.results = ttk.Treeview(
            results_frame, columns=columns, show="headings", selectmode="browse"
        )
        self.results.heading("rank", text="#")
        self.results.heading("family", text="Назва")
        self.results.heading("style", text="Начертання")
        self.results.heading("similarity", text="Схожість")
        self.results.column("rank", width=35, anchor="center", stretch=False)
        self.results.column("family", width=150)
        self.results.column("style", width=100)
        self.results.column("similarity", width=85, anchor="e", stretch=False)
        results_scroll = ttk.Scrollbar(
            results_frame, orient="vertical", command=self.results.yview
        )
        self.results.configure(yscrollcommand=results_scroll.set)
        self.results.pack(side="left", fill="both", expand=True)
        results_scroll.pack(side="right", fill="y")
        self.results.bind("<<TreeviewSelect>>", self._on_match_selected)
        self.match_details = tk.StringVar(value="Оберіть результат, щоб побачити деталі.")
        ttk.Label(
            right, textvariable=self.match_details, wraplength=430, justify="left"
        ).pack(fill="x", pady=(6, 0))
        self.show_font_button = ttk.Button(
            right,
            text="Показати в Провіднику",
            command=self._show_selected_font,
            state="disabled",
        )
        self.show_font_button.pack(anchor="w", pady=(4, 0))
        action_buttons = ttk.Frame(right)
        action_buttons.pack(fill="x", pady=(4, 0))
        self.open_font_button = ttk.Button(
            action_buttons,
            text="Відкрити шрифт",
            command=self._open_selected_font,
            state="disabled",
        )
        self.open_font_button.pack(side="left")
        self.text_preview_button = ttk.Button(
            action_buttons,
            text="Перевірити текстом",
            command=self._open_text_preview,
            state="disabled",
        )
        self.text_preview_button.pack(side="left", padx=(6, 0))

        scale_frame = ttk.Frame(right)
        scale_frame.pack(fill="x", pady=(6, 0))
        ttk.Label(scale_frame, text="Схожість").pack(anchor="w")
        self.similarity_scale = tk.Canvas(
            scale_frame,
            height=18,
            background="#ffffff",
            highlightthickness=0,
        )
        self.similarity_scale.pack(fill="x", pady=(2, 0))
        self.similarity_scale.bind("<Configure>", lambda _event: self._draw_similarity_scale())
        self.preview_photo: ImageTk.PhotoImage | None = None
        self.preview_font_path: Path | None = None
        self.preview_face_index = 0

    def _show_empty_canvas_hint(self, _event: tk.Event | None = None) -> None:
        if self.image is not None:
            return
        width = max(1, self.canvas.winfo_width())
        height = max(1, self.canvas.winfo_height())
        self.canvas.delete("empty_hint")
        self.canvas.create_text(
            width // 2,
            height // 2,
            text="Вставте зображення: Ctrl+V\nабо натисніть «Завантажити зображення»",
            fill="#b8c0cc",
            font=("Segoe UI", 12),
            justify="center",
            tags="empty_hint",
        )

    def _paste_image(self, event: tk.Event | None = None) -> str:
        try:
            value = self.window.clipboard_get().strip()
        except tk.TclError:
            self.status_var.set("У буфері немає зображення або шляху до файла.")
            return "break"
        path = value.strip('"')
        candidate = Path(path)
        if candidate.is_file() and candidate.suffix.lower() in {
            ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"
        }:
            self._load_image(candidate)
        else:
            self.status_var.set("Скопіюйте файл зображення або натисніть Ctrl+V після копіювання файла.")
        return "break"

    def _refresh_bases(self, preferred_character: str | None = None) -> None:
        try:
            bases, warnings = available_letter_bases(self.output_root)
        except OSError as exc:
            messagebox.showerror("Не вдалося прочитати бази", str(exc), parent=self.window)
            return

        self.bases = {info.character: info for info in bases}
        if not self.bases:
            self.base = None
            self.current_character = None
            self.letter_var.set("")
            self.compare_button.configure(state="disabled")
            self.matches.clear()
            self.results.delete(*self.results.get_children())
            self._clear_match_preview()
            self.database_summary.set(
                "Бібліотека ще порожня."
            )
            self.character_button.configure(text="Символ: не обрано")
            message = (
                "Оберіть символ і натисніть «Додати символ?», щоб збудувати бібліотеку."
            )
            if warnings:
                message += " " + " ".join(warnings[:2])
            self.status_var.set(message)
            return

        selected = preferred_character if preferred_character in self.bases else None
        if selected is None:
            selected = self.letter_var.get()
        if selected not in self.bases:
            selected = "Я" if "Я" in self.bases else next(iter(self.bases))
        self.letter_var.set(selected)
        self._on_letter_selected()
        if warnings:
            self.status_var.set(
                f"Доступно баз: {len(bases)}. " + " ".join(warnings[:2])
            )

    def _on_letter_selected(self, event: tk.Event | None = None) -> None:
        character = self.letter_var.get()
        info = self.bases.get(character)
        if info is None:
            self.base = None
            self.compare_button.configure(state="disabled")
            return
        try:
            self.base = load_letter_base(info)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.base = None
            self.compare_button.configure(state="disabled")
            messagebox.showerror(
                "Не вдалося завантажити базу", str(exc), parent=self.window
            )
            return
        if self.current_character != character:
            self.query_bitmap = None
            self.query_aspect = None
            self.quad_points = self._initial_quad()
            self.selected_node_index = None
            self.compare_button.configure(state="disabled")
            self._clear_query_preview()
            self._draw_source_image()
        self.matches.clear()
        self.results.delete(*self.results.get_children())
        self._clear_match_preview()
        self.current_character = character
        self.character_button.configure(text=f"Символ: {character}")
        self.database_summary.set(
            f"Бібліотека: {len(self.bases)} символів, у базі «{character}» "
            f"{info.glyph_count} шрифтів."
        )
        self.status_var.set(
            f"Ваш символ: «{character}». "
            + (
                "Виділіть цю літеру на зображенні."
                if self.image is not None
                else "Завантажте зображення з цією літерою."
            )
        )
        if self.query_bitmap is not None and self.query_aspect is not None:
            self.compare_button.configure(state="normal")

    def _open_builder(self, selected_character: str | None = None) -> None:
        if self.on_build_bases is None:
            messagebox.showinfo(
                "Побудова баз",
                "Поверніться до головного вікна, щоб відкрити побудову баз літер.",
                parent=self.window,
            )
            return
        self.on_build_bases(
            selected_character,
            lambda: self._refresh_bases(selected_character),
        )

    def _choose_other_letter(self) -> None:
        letters = CYRILLIC_UPPERCASE + CYRILLIC_LOWERCASE
        current = self.letter_var.get()
        initial = next((letter for letter in letters if letter != current), letters[0])
        dialog = tk.Toplevel(self.window)
        dialog.title("Перевірити іншу літеру")
        dialog.transient(self.window)
        dialog.resizable(False, False)
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text="Оберіть літеру. Для пошуку знадобиться зображення саме цієї літери.",
            wraplength=340,
        ).pack(anchor="w", pady=(0, 8))
        selected = tk.StringVar(value=initial)
        letter_choice = ttk.Combobox(
            frame, textvariable=selected, values=letters, state="readonly", width=8
        )
        letter_choice.pack(anchor="w")
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(12, 0))
        ttk.Button(buttons, text="Скасувати", command=dialog.destroy).pack(
            side="right"
        )

        def continue_with_letter() -> None:
            character = selected.get()
            dialog.destroy()
            self._select_or_build_letter(character)

        ttk.Button(
            buttons, text="Продовжити", command=continue_with_letter
        ).pack(side="right", padx=(0, 6))
        dialog.grab_set()
        letter_choice.focus_set()
        self.window.wait_window(dialog)

    def _select_or_build_letter(self, character: str) -> None:
        if character in self.bases:
            self.letter_var.set(character)
            self._on_letter_selected()
            return
        if messagebox.askyesno(
            "Бази для цієї літери немає",
            f"Базу літери «{character}» ще не створено. Створити її зараз?",
            parent=self.window,
        ):
            self._open_builder(character)

    def _open_image(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.window,
            title="Оберіть зображення з літерою",
            filetypes=[
                ("Зображення", "*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp"),
                ("Усі файли", "*.*"),
            ],
        )
        if not path:
            return
        self._load_image(Path(path))

    def _load_image(self, path: Path) -> None:
        try:
            with Image.open(path) as source:
                oriented = ImageOps.exif_transpose(source)
                if oriented.mode in {"RGBA", "LA"} or "transparency" in oriented.info:
                    self.image = oriented.convert("RGBA")
                else:
                    self.image = oriented.convert("RGB")
        except (OSError, ValueError) as exc:
            messagebox.showerror("Не вдалося відкрити зображення", str(exc), parent=self.window)
            return

        self.image_path = Path(path)
        self.quad_points = self._initial_quad()
        self.drag_start = None
        self.drag_mode = None
        self.drag_node_index = None
        self.drag_start_image = None
        self.drag_start_quad = None
        self.selected_node_index = None
        self.angle_var.set(0)
        self.query_bitmap = None
        self.query_aspect = None
        self.compare_button.configure(state="disabled")
        self.matches.clear()
        self.results.delete(*self.results.get_children())
        self.match_details.set("Оберіть результат, щоб побачити деталі.")
        self._clear_query_preview()
        self._clear_match_preview()
        self._draw_source_image()
        self._update_query_preview()
        self.status_var.set(
            f"Зображення завантажено: {self.image.width}×{self.image.height}. "
            "Підкоригуйте вузли маски навколо літери."
        )

    def _draw_source_image(self, event: tk.Event | None = None) -> None:
        self.canvas.delete("all")
        if self.image is None:
            return
        canvas_width = max(
            1, event.width if event is not None else self.canvas.winfo_width()
        )
        canvas_height = max(
            1, event.height if event is not None else self.canvas.winfo_height()
        )
        self.display_scale = min(
            canvas_width / self.image.width,
            canvas_height / self.image.height,
        )
        self.display_size = (
            max(1, round(self.image.width * self.display_scale)),
            max(1, round(self.image.height * self.display_scale)),
        )
        self.display_offset = (
            (canvas_width - self.display_size[0]) // 2,
            (canvas_height - self.display_size[1]) // 2,
        )
        preview = self.image.resize(self.display_size, Image.Resampling.LANCZOS)
        self.image_photo = ImageTk.PhotoImage(preview)
        self.canvas.create_image(
            self.display_offset[0],
            self.display_offset[1],
            anchor="nw",
            image=self.image_photo,
            tags="source",
        )
        self._draw_selection()

    def _point_to_image(self, x: float, y: float) -> tuple[float, float] | None:
        offset_x, offset_y = self.display_offset
        display_width, display_height = self.display_size
        if not (
            offset_x <= x <= offset_x + display_width
            and offset_y <= y <= offset_y + display_height
        ):
            return None
        return (
            (x - offset_x) / self.display_scale,
            (y - offset_y) / self.display_scale,
        )

    def _initial_quad(self) -> list[tuple[float, float]] | None:
        if self.image is None:
            return None
        margin = min(10.0, max(0.0, (min(self.image.size) - 2) / 2))
        left = top = margin
        right = self.image.width - margin
        bottom = self.image.height - margin
        return [
            (left, top),
            (right, top),
            (right, bottom),
            (left, bottom),
        ]

    def _begin_crop(self, event: tk.Event) -> None:
        if self.image is None:
            return
        point = self._point_to_image(event.x, event.y)
        if point is None:
            return

        if self.quad_points is not None:
            handle = self._nearest_selection_node(event.x, event.y)
            if handle is not None:
                self.drag_mode = "node"
                self.drag_node_index = handle
                self.drag_start_image = point
                self.selected_node_index = handle
                self._draw_selection()
                return
            if self._point_in_polygon(point, self.quad_points):
                self.drag_mode = "move"
                self.drag_start_image = point
                self.drag_start_quad = self.quad_points.copy()
                self.selected_node_index = None
                self._draw_selection()
                return

        self.drag_mode = "draw"
        self.drag_start = (event.x, event.y)
        if self.drag_rectangle is not None:
            self.canvas.delete(self.drag_rectangle)
        self.drag_rectangle = self.canvas.create_rectangle(
            event.x, event.y, event.x, event.y,
            outline="#ff3b30", width=2, tags="crop",
        )

    def _update_crop_drag(self, event: tk.Event) -> None:
        if self.image is None or self.drag_mode is None:
            return
        if self.drag_mode == "draw":
            if self.drag_start is None or self.drag_rectangle is None:
                return
            x, y = self._clamp_canvas_point(event.x, event.y)
            self.canvas.coords(
                self.drag_rectangle, self.drag_start[0], self.drag_start[1], x, y
            )
            return

        point = self._canvas_point_to_image(event.x, event.y)
        if point is None:
            return
        if self.drag_mode == "node" and self.drag_node_index is not None:
            if self.quad_points is None:
                return
            self.quad_points[self.drag_node_index] = point
            self._draw_selection()
        elif (
            self.drag_mode == "move"
            and self.drag_start_image is not None
            and self.drag_start_quad is not None
        ):
            dx = point[0] - self.drag_start_image[0]
            dy = point[1] - self.drag_start_image[1]
            min_x = min(x for x, _ in self.drag_start_quad)
            max_x = max(x for x, _ in self.drag_start_quad)
            min_y = min(y for _, y in self.drag_start_quad)
            max_y = max(y for _, y in self.drag_start_quad)
            dx = min(max(dx, -min_x), self.image.width - max_x)
            dy = min(max(dy, -min_y), self.image.height - max_y)
            self.quad_points = [
                (x + dx, y + dy) for x, y in self.drag_start_quad
            ]
            self._draw_selection()

    def _finish_crop(self, event: tk.Event) -> None:
        if self.image is None or self.drag_mode is None:
            return
        if self.drag_mode == "draw":
            if self.drag_start is None:
                return
            start = self._point_to_image(*self.drag_start)
            end_point = self._clamp_canvas_point(event.x, event.y)
            end = self._point_to_image(*end_point)
            if start is not None and end is not None:
                x1 = max(0, min(self.image.width, round(min(start[0], end[0]))))
                y1 = max(0, min(self.image.height, round(min(start[1], end[1]))))
                x2 = max(0, min(self.image.width, round(max(start[0], end[0]))))
                y2 = max(0, min(self.image.height, round(max(start[1], end[1]))))
                if x2 - x1 >= 2 and y2 - y1 >= 2:
                    self.quad_points = [
                        (float(x1), float(y1)),
                        (float(x2), float(y1)),
                        (float(x2), float(y2)),
                        (float(x1), float(y2)),
                    ]
                    self.selected_node_index = None
                else:
                    self.status_var.set(
                        "Виділення замале. Виділіть літеру більшою областю."
                    )

        if self.drag_rectangle is not None:
            self.canvas.delete(self.drag_rectangle)
            self.drag_rectangle = None
        self.drag_start = None
        self.drag_start_image = None
        self.drag_start_quad = None
        self.drag_node_index = None
        self.drag_mode = None
        self._draw_selection()
        if self.quad_points is not None:
            self._update_query_preview()

    def _canvas_point_to_image(self, x: float, y: float) -> tuple[float, float] | None:
        clamped = self._clamp_canvas_point(x, y)
        return self._point_to_image(*clamped)

    def _nearest_selection_node(self, x: float, y: float) -> int | None:
        if self.quad_points is None:
            return None
        candidates = [
            (
                math.hypot(
                    x - (self.display_offset[0] + point[0] * self.display_scale),
                    y - (self.display_offset[1] + point[1] * self.display_scale),
                ),
                index,
            )
            for index, point in enumerate(self.quad_points)
        ]
        distance, index = min(candidates)
        return index if distance <= 10 else None

    @staticmethod
    def _point_in_polygon(
        point: tuple[float, float], polygon: list[tuple[float, float]]
    ) -> bool:
        x, y = point
        inside = False
        previous = polygon[-1]
        for current in polygon:
            x1, y1 = previous
            x2, y2 = current
            if (y1 > y) != (y2 > y):
                crossing_x = (x2 - x1) * (y - y1) / (y2 - y1) + x1
                if x < crossing_x:
                    inside = not inside
            previous = current
        return inside

    def _draw_selection(self) -> None:
        self.canvas.delete("selection")
        if self.quad_points is None:
            return
        screen_points = [
            (
                self.display_offset[0] + x * self.display_scale,
                self.display_offset[1] + y * self.display_scale,
            )
            for x, y in self.quad_points
        ]
        self.canvas.create_polygon(
            *(coordinate for point in screen_points for coordinate in point),
            fill="",
            outline="#ff3b30",
            width=2,
            tags="selection",
        )
        for index, (x, y) in enumerate(screen_points):
            radius = 6
            selected = index == self.selected_node_index
            self.canvas.create_oval(
                x - radius,
                y - radius,
                x + radius,
                y + radius,
                fill="#ffd60a" if selected else "#ff3b30",
                outline="#ffffff",
                width=1,
                tags=("selection", f"selection_node_{index}"),
            )

    def _clamp_canvas_point(self, x: float, y: float) -> tuple[float, float]:
        offset_x, offset_y = self.display_offset
        display_width, display_height = self.display_size
        return (
            min(max(x, offset_x), offset_x + display_width),
            min(max(y, offset_y), offset_y + display_height),
        )

    def _adjust_angle(self, amount: int) -> None:
        value = min(45, max(-45, self.angle_var.get() + amount))
        self.angle_var.set(value)
        self._update_query_preview()

    def _update_query_preview(self, event: tk.Event | None = None) -> None:
        if self.image is None or self.quad_points is None:
            return
        try:
            angle = int(self.angle_var.get())
        except (ValueError, tk.TclError):
            self.query_bitmap = None
            self.query_aspect = None
            self.compare_button.configure(state="disabled")
            self._clear_query_preview()
            self.status_var.set("Кут повороту має бути цілим числом від −45° до +45°.")
            return
        angle = min(45, max(-45, angle))
        self.angle_var.set(angle)
        try:
            crop, selection_mask = self._crop_selection()
            if angle:
                crop = crop.rotate(
                    angle,
                    resample=Image.Resampling.BICUBIC,
                    expand=True,
                    fillcolor=(0, 0, 0, 0),
                )
                selection_mask = selection_mask.rotate(
                    angle,
                    resample=Image.Resampling.NEAREST,
                    expand=True,
                    fillcolor=0,
                )
            bitmap, aspect = normalize_query_crop(crop, selection_mask)
        except (ValueError, OSError) as exc:
            self.query_bitmap = None
            self.query_aspect = None
            self.compare_button.configure(state="disabled")
            self._clear_query_preview()
            self.status_var.set(str(exc))
            return

        self.query_bitmap = bitmap
        self.query_aspect = aspect
        self._show_bitmap(self.query_canvas, bitmap, "query")
        self.compare_button.configure(
            state="normal" if self.base is not None else "disabled"
        )
        self.status_var.set(
            f"Патерн готовий: aspect {aspect:.3f}, поворот {angle}°. "
            "Змініть кут за потреби та запустіть пошук."
        )

    def _crop_selection(self) -> tuple[Image.Image, Image.Image]:
        if self.image is None or self.quad_points is None:
            raise ValueError("Спочатку виділіть літеру чотирикутником.")
        x_values = [point[0] for point in self.quad_points]
        y_values = [point[1] for point in self.quad_points]
        padding = max(
            3,
            round(
                0.03
                * max(
                    max(x_values) - min(x_values),
                    max(y_values) - min(y_values),
                )
            ),
        )
        left = max(0, math.floor(min(x_values)) - padding)
        top = max(0, math.floor(min(y_values)) - padding)
        right = min(self.image.width, math.ceil(max(x_values)) + padding)
        bottom = min(self.image.height, math.ceil(max(y_values)) + padding)
        crop = self.image.crop((left, top, right, bottom)).convert("RGBA")
        selection_mask = Image.new("L", crop.size, 0)
        ImageDraw.Draw(selection_mask).polygon(
            [
                (round(x - left), round(y - top))
                for x, y in self.quad_points
            ],
            fill=255,
        )
        return crop, selection_mask

    def _show_bitmap(
        self, canvas: tk.Canvas, bitmap: np.ndarray, kind: str
    ) -> None:
        visible = 255 - bitmap
        image = Image.fromarray(visible).resize(
            (160, 160), Image.Resampling.NEAREST
        )
        photo = ImageTk.PhotoImage(image)
        canvas.delete("all")
        canvas.create_image(0, 0, anchor="nw", image=photo)
        if kind == "query":
            self.query_photo = photo
        else:
            self.match_photo = photo

    def _clear_query_preview(self) -> None:
        self.query_canvas.delete("all")
        self.query_photo = None

    def _clear_match_preview(self) -> None:
        self.match_canvas.delete("all")
        self.match_photo = None
        self.show_font_button.configure(state="disabled")
        self.open_font_button.configure(state="disabled")
        self.text_preview_button.configure(state="disabled")
        self.preview_font_path = None
        self.preview_face_index = 0
        self.selected_similarity_grade = 0
        self._draw_similarity_scale()

    def _search(self) -> None:
        if self.base is None or self.query_bitmap is None or self.query_aspect is None:
            messagebox.showwarning(
                "Немає патерну",
                "Завантажте зображення та виділіть літеру рамкою.",
                parent=self.window,
            )
            return
        try:
            self.matches = rank_matches(
                self.query_bitmap, self.query_aspect, self.base, limit=20
            )
        except (ValueError, FloatingPointError) as exc:
            messagebox.showerror("Не вдалося виконати пошук", str(exc), parent=self.window)
            return

        self.results.delete(*self.results.get_children())
        self.show_font_button.configure(state="disabled")

        groups: dict[str, list[SearchMatch]] = {}
        for match in self.matches:
            family = str(match.metadata.get("family") or "Невідомий шрифт")
            key = family.casefold()
            groups.setdefault(key, []).append(match)

        self.grouped_matches = [
            (family_matches[0], len(family_matches) - 1)
            for family_matches in groups.values()
        ]
        for rank, (match, clone_count) in enumerate(self.grouped_matches, start=1):
            family = str(match.metadata.get("family") or "Невідомий шрифт")
            if clone_count:
                family = f"{family} · ще {clone_count} схожих"
            style = str(match.metadata.get("style") or "")
            grade = similarity_grade(match.distance)
            self.results.insert(
                "",
                "end",
                iid=str(rank - 1),
                values=(rank, family, style, f"{grade}/9"),
                tags=(f"grade_{grade}",),
            )
        for grade, color in enumerate(similarity_colors(), start=1):
            self.results.tag_configure(
                f"grade_{grade}",
                foreground=color,
            )
        if self.grouped_matches:
            first = "0"
            self.results.selection_set(first)
            self.results.focus(first)
            self._show_match(0)
        self.status_var.set(
            f"Пошук у базі «{self.base.info.character}»: показано "
            f"{len(self.matches)} найближчих збігів."
        )

    def _on_match_selected(self, event: tk.Event | None = None) -> None:
        if event is not None and event.widget is not self.results:
            return
        selection = self.results.selection()
        if selection:
            self._show_match(int(selection[0]))

    def _show_match(self, match_index: int) -> None:
        if self.base is None:
            return
        if not hasattr(self, "grouped_matches") or not 0 <= match_index < len(self.grouped_matches):
            return
        match, _clone_count = self.grouped_matches[match_index]
        self.preview_font_path = self._resolve_font_path(match.metadata)
        self.preview_face_index = int(match.metadata.get("face_index") or 0)
        self.selected_similarity_grade = similarity_grade(match.distance)
        self.show_font_button.configure(
            state="normal" if self.preview_font_path is not None else "disabled"
        )
        self.open_font_button.configure(
            state="normal" if self.preview_font_path is not None else "disabled"
        )
        self.text_preview_button.configure(
            state="normal" if self.preview_font_path is not None else "disabled"
        )
        self._show_bitmap(
            self.match_canvas, self.base.bitmaps[match.index], "match"
        )
        family = match.metadata.get("family") or "Невідомий шрифт"
        style = match.metadata.get("style") or "начертання невідоме"
        license_name = license_tag(match.metadata.get("license"))
        status = self._font_install_status(match.metadata)
        self.match_details.set(
            f"{family} — {style}\n"
            f"{similarity_label(match.distance)} · {license_name}\n"
            f"{status}"
        )
        self._draw_similarity_scale()

    def _resolve_font_path(self, metadata: dict[str, object]) -> Path | None:
        candidates: list[str] = []
        for key in ("path", "duplicate_paths"):
            value = metadata.get(key)
            if isinstance(value, str):
                candidates.append(value)
        duplicate_paths = metadata.get("duplicate_paths")
        if isinstance(duplicate_paths, str):
            try:
                parsed = json.loads(duplicate_paths)
            except json.JSONDecodeError:
                parsed = []
            if isinstance(parsed, list):
                candidates.extend(
                    str(item) for item in parsed if isinstance(item, str)
                )
        for value in candidates:
            path = Path(value).expanduser()
            if path.is_file():
                return path
        return None

    def _font_install_status(self, metadata: dict[str, object]) -> str:
        sha256 = str(metadata.get("sha256") or "")
        if not sha256:
            face_id = str(metadata.get("face_id") or "")
            sha256 = face_id.split(":", 1)[0]
        system_dirs = [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"]
        local_data = os.environ.get("LOCALAPPDATA")
        if local_data:
            system_dirs.append(
                Path(local_data) / "Microsoft" / "Windows" / "Fonts"
            )

        import hashlib

        for directory in system_dirs:
            if not directory.is_dir():
                continue
            for path in directory.rglob("*"):
                if path.suffix.lower() not in {".ttf", ".otf", ".ttc", ".otc"}:
                    continue
                try:
                    with path.open("rb") as stream:
                        digest = hashlib.sha256()
                        while chunk := stream.read(1024 * 1024):
                            digest.update(chunk)
                    if sha256 and digest.hexdigest().lower() == sha256.lower():
                        return "Встановлено"
                except OSError:
                    continue
                family = str(metadata.get("family") or "").casefold()
                if family and family in path.stem.casefold():
                    return "Є схожий шрифт"
        return "Не встановлено"

    def _show_selected_font(self) -> None:
        if self.preview_font_path is None:
            return
        try:
            subprocess.Popen(
                ["explorer.exe", "/select,", str(self.preview_font_path.resolve())],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            messagebox.showerror(
                "Не вдалося відкрити Провідник", str(exc), parent=self.window
            )

    def _open_selected_font(self) -> None:
        if self.preview_font_path is None:
            return
        try:
            os.startfile(str(self.preview_font_path.resolve()))
        except (OSError, AttributeError) as exc:
            messagebox.showerror(
                "Не вдалося відкрити шрифт", str(exc), parent=self.window
            )

    def _draw_similarity_scale(self) -> None:
        if not hasattr(self, "similarity_scale"):
            return
        canvas = self.similarity_scale
        canvas.delete("all")
        width = max(1, canvas.winfo_width())
        colors = similarity_colors()
        grade = getattr(self, "selected_similarity_grade", 0)
        gap = 3
        segment_width = max(1, (width - gap * 10) // 9)

        for index, color in enumerate(colors, start=1):
            x1 = gap + (index - 1) * (segment_width + gap)
            x2 = x1 + segment_width
            if index <= grade:
                if index <= 3:
                    fill = ("#b71c1c", "#c62828", "#ef5350")[index - 1]
                elif index <= 6:
                    fill = ("#fb8c00", "#ff9800", "#fbc02d")[index - 4]
                else:
                    fill = ("#66bb6a", "#43a047", "#2e7d32")[index - 7]
            else:
                fill = "#e2e5e9"
            canvas.create_rectangle(
                x1,
                3,
                x2,
                15,
                fill=fill,
                outline="",
            )

    def _open_text_preview(self) -> None:
        if self.preview_font_path is None:
            return
        dialog = tk.Toplevel(self.window)
        dialog.title("Перевірка текстом")
        dialog.geometry("620x260")
        dialog.transient(self.window)
        dialog.resizable(False, False)

        main = ttk.Frame(dialog, padding=12)
        main.pack(fill="both", expand=True)
        ttk.Label(main, text="Текст").pack(anchor="w")
        text_var = tk.StringVar(value="Привіт")
        text_entry = ttk.Entry(main, textvariable=text_var)
        text_entry.pack(fill="x", pady=(4, 8))
        size_var = tk.IntVar(value=32)
        size_row = ttk.Frame(main)
        size_row.pack(fill="x")
        ttk.Label(size_row, text="Розмір").pack(side="left")
        size_scale = ttk.Scale(
            size_row,
            from_=12,
            to=72,
            orient="horizontal",
            variable=size_var,
            length=250,
        )
        size_scale.pack(side="left", padx=(8, 0))
        preview_canvas = tk.Canvas(
            main,
            height=120,
            background="#ffffff",
            highlightthickness=1,
            highlightbackground="#cccccc",
        )
        preview_canvas.pack(fill="both", expand=True, pady=(10, 0))

        preview_photo: ImageTk.PhotoImage | None = None

        def update_preview(*_: object) -> None:
            nonlocal preview_photo
            preview_canvas.delete("all")
            text = text_var.get().strip() or "Привіт"
            size = max(12, min(72, int(size_var.get())))
            width = max(1, preview_canvas.winfo_width())
            height = max(1, preview_canvas.winfo_height())
            try:
                font = ImageFont.truetype(
                    str(self.preview_font_path),
                    size,
                    index=self.preview_face_index,
                )
                image = Image.new("L", (width, height), 255)
                draw = ImageDraw.Draw(image)
                bbox = draw.textbbox((0, 0), text, font=font)
                x = max(4, (width - (bbox[2] - bbox[0])) // 2)
                y = max(2, (height - (bbox[3] - bbox[1])) // 2 - bbox[1])
                draw.text((x, y), text, font=font, fill=0)
                preview_photo = ImageTk.PhotoImage(image)
                preview_canvas.create_image(0, 0, anchor="nw", image=preview_photo)
            except (OSError, ValueError):
                preview_canvas.create_text(
                    width // 2,
                    height // 2,
                    text=text,
                    fill="#555555",
                    font=("Segoe UI", size),
                )

        text_var.trace_add("write", update_preview)
        size_var.trace_add("write", update_preview)
        preview_canvas.bind("<Configure>", update_preview)
        text_entry.focus_set()
