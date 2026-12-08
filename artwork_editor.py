"""Interactive editor for the image that drives the print prediction."""

from dataclasses import replace
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import ttk

import numpy as np
from PIL import Image, ImageTk

from artwork_edits import (
    CONTROLS, Adjustments, ArtworkEdits, ArtworkGroup, Stroke,
    combine_coverage, group_mask, paint_segment,
)
from print_dimensions import fitted_image_size


SIDE = 400


class ArtworkEditor:
    def __init__(self, parent, planner, budget, apply):
        self.planner = planner
        self.budget = budget
        self.apply = apply
        self.window = tk.Toplevel(parent)
        self.window.title("Final Artwork")
        self.window.transient(parent)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", lambda _event: self.close())
        self.whole = planner.artwork_edits.whole
        self.groups = list(planner.artwork_edits.groups)
        self.selected = len(self.groups)
        self.group_number = 0
        self.loading = False
        self.closed = False
        self.revision = 0
        self.ready_revision = 0
        self.preview_planner = planner
        self.jobs = Queue()
        self.busy = False
        self.pending = None
        self.debounce = None
        self.stroke = None
        self.points = []
        self.stroke_mask = None
        self.mask = None
        self.image = planner.preview(planner.choose(budget))
        self.view_size = fitted_image_size(planner.source_size, SIDE)
        self.show_mask = tk.BooleanVar(self.window, False)
        self.mode = tk.StringVar(self.window, "Paint")
        self.group_name = tk.StringVar(self.window)
        self.status = tk.StringVar(self.window)

        panel = ttk.Frame(self.window, padding=14)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="Predicted print").grid(row=0, column=0, sticky="w", pady=(0, 6))
        self.canvas = tk.Canvas(panel, width=self.view_size[0], height=self.view_size[1], highlightthickness=0)
        self.canvas.grid(row=1, column=0, sticky="n", padx=(0, 14))
        self.canvas_image = self.canvas.create_image(0, 0, anchor="nw")
        self.canvas.bind("<ButtonPress-1>", self.press)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", self.release)
        controls = ttk.Frame(panel)
        controls.grid(row=1, column=1, sticky="nsew")
        controls.columnconfigure(0, weight=1)
        ttk.Label(controls, text="Selection").grid(row=0, column=0, sticky="w")
        row = ttk.Frame(controls)
        row.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        self.selector = ttk.Combobox(row, textvariable=self.group_name, state="readonly", width=19)
        self.selector.pack(side="left", fill="x", expand=True)
        self.selector.bind("<<ComboboxSelected>>", self.select)
        ttk.Button(row, text="+", width=3, command=self.add_group).pack(side="left", padx=(4, 0))
        self.remove = ttk.Button(row, text="−", width=3, command=self.remove_group)
        self.remove.pack(side="left", padx=(4, 0))
        order = ttk.Frame(controls)
        order.grid(row=2, column=0, sticky="ew", pady=(4, 7))
        self.up = ttk.Button(order, text="Move up", command=lambda: self.move(-1))
        self.up.pack(side="left")
        self.down = ttk.Button(order, text="Move down", command=lambda: self.move(1))
        self.down.pack(side="left", padx=(4, 0))
        ttk.Checkbutton(controls, text="Show selection", variable=self.show_mask, command=self.draw).grid(
            row=3, column=0, sticky="w")
        adjustments = ttk.LabelFrame(controls, text="Adjustments", padding=8)
        adjustments.grid(row=4, column=0, sticky="ew", pady=7)
        self.values = {}
        for index, (field, label, limit) in enumerate(CONTROLS):
            self.values[field] = self.slider(adjustments, index, label, 0, -limit, limit, self.changed_adjustment)
        self.brush = ttk.LabelFrame(controls, text="Brush", padding=8)
        self.brush.grid(row=5, column=0, sticky="ew")
        ttk.Radiobutton(self.brush, text="Paint", value="Paint", variable=self.mode).grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(self.brush, text="Erase", value="Erase", variable=self.mode).grid(row=0, column=1, sticky="w")
        self.radius = self.slider(self.brush, 1, "Radius (px)", 24, 1, 160)
        self.feather = self.slider(self.brush, 2, "Feather (%)", 60, 0, 100)
        self.strength = self.slider(self.brush, 3, "Strength (%)", 100, 0, 100)
        footer = ttk.Frame(panel)
        footer.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        ttk.Label(footer, textvariable=self.status, wraplength=380).pack(side="left", fill="x", expand=True)
        self.apply_button = ttk.Button(footer, text="Apply", command=self.finish)
        self.apply_button.pack(side="right")
        ttk.Button(footer, text="Cancel", command=self.close).pack(side="right", padx=6)

        self.show_group()
        self.window.grab_set()
        self.poll_id = self.window.after(45, self.poll)

    def slider(self, parent, row, label, initial, low, high, changed=None):
        value = tk.DoubleVar(self.window, initial)
        shown = tk.StringVar(self.window, str(initial))
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8))
        ttk.Label(parent, textvariable=shown, width=5, anchor="e").grid(row=row, column=2, padx=(5, 0))

        def sync(*_):
            shown.set(str(round(value.get())))
            if changed is not None:
                changed()

        ttk.Scale(parent, variable=value, from_=low, to=high, length=125).grid(row=row, column=1, sticky="ew", pady=2)
        value.trace_add("write", sync)
        return value

    def edits(self):
        return ArtworkEdits(self.whole, tuple(self.groups))

    def local(self):
        return self.selected < len(self.groups)

    def changed_adjustment(self):
        if self.loading:
            return
        values = Adjustments(**{field: round(value.get()) for field, value in self.values.items()})
        if self.local():
            self.groups[self.selected] = replace(self.groups[self.selected], adjustments=values)
        else:
            self.whole = values
        self.schedule()

    def select(self, _event):
        self.selected = self.selector.current()
        self.show_group()

    def show_group(self):
        self.selector.configure(values=(*(group.name for group in self.groups), "Whole image"))
        self.selector.current(self.selected)
        self.loading = True
        local = self.local()
        sliders = self.groups[self.selected].adjustments if local else self.whole
        for field, value in self.values.items():
            value.set(getattr(sliders, field))
        self.loading = False
        self.remove.state(["!disabled" if local else "disabled"])
        self.up.state(["!disabled" if local and self.selected > 0 else "disabled"])
        self.down.state(["!disabled" if self.selected + 1 < len(self.groups) else "disabled"])
        if local:
            self.brush.grid()
            self.mask = group_mask(self.groups[self.selected].strokes, self.view_size)
        else:
            self.brush.grid_remove()
            self.mask = None
        self.draw()

    def add_group(self):
        names = {group.name for group in self.groups}
        while True:
            self.group_number += 1
            name = f"Selection {self.group_number}"
            if name not in names:
                break
        self.groups.insert(0, ArtworkGroup(name))
        self.selected = 0
        self.show_mask.set(True)
        self.show_group()
        self.schedule()

    def remove_group(self):
        if self.local():
            del self.groups[self.selected]
            self.show_group()
            self.schedule()

    def move(self, direction):
        other = self.selected + direction
        if self.local() and 0 <= other < len(self.groups):
            self.groups[self.selected], self.groups[other] = self.groups[other], self.groups[self.selected]
            self.selected = other
            self.show_group()
            self.schedule()

    def point(self, event):
        return tuple(np.clip((number + 0.5) / size, 0, 1).item()
                     for number, size in zip((event.x, event.y), self.view_size, strict=True))

    def press(self, event):
        if not self.local():
            return
        point = self.point(event)
        self.points = [point]
        self.stroke = Stroke((point,), self.radius.get() / SIDE, self.feather.get() / 100,
                             self.strength.get() / 100, self.mode.get() == "Erase")
        self.stroke_mask = np.zeros_like(self.mask)
        self.show_mask.set(True)
        paint_segment(self.stroke_mask, point, point, self.stroke)
        self.draw()

    def drag(self, event):
        if self.stroke is not None:
            point = self.point(event)
            if point != self.points[-1]:
                paint_segment(self.stroke_mask, self.points[-1], point, self.stroke)
                self.points.append(point)
                self.draw()

    def release(self, event):
        if self.stroke is None:
            return
        self.drag(event)
        stroke = replace(self.stroke, points=tuple(self.points))
        self.mask = combine_coverage(self.mask, self.stroke_mask, stroke.erase)
        self.stroke = self.stroke_mask = None
        if stroke.strength:
            group = self.groups[self.selected]
            self.groups[self.selected] = replace(group, strokes=(*group.strokes, stroke))
            self.schedule()
        self.draw()

    def draw(self):
        picture = self.image.resize(self.view_size, Image.Resampling.NEAREST)
        if self.show_mask.get():
            mask = self.mask if self.local() else np.ones(self.view_size[::-1], dtype=np.float32)
            if self.stroke is not None:
                mask = combine_coverage(mask, self.stroke_mask, self.stroke.erase)
            alpha = Image.fromarray(np.rint(mask * 150).astype(np.uint8))
            picture = Image.composite(Image.new("RGB", self.view_size, "#26ddff"), picture, alpha)
        self.photo = ImageTk.PhotoImage(picture, master=self.window)
        self.canvas.itemconfigure(self.canvas_image, image=self.photo)

    def schedule(self):
        self.revision += 1
        self.pending = None
        if self.debounce is not None:
            self.window.after_cancel(self.debounce)
        self.status.set("Updating prediction…")
        self.apply_button.state(["disabled"])
        self.debounce = self.window.after(180, self.queue_preview)

    def queue_preview(self):
        self.debounce = None
        self.pending = self.revision, self.edits()
        self.start_preview()

    def start_preview(self):
        if self.busy or self.pending is None:
            return
        revision, edits = self.pending
        self.pending = None
        self.busy = True

        def worker():
            try:
                planner = self.planner.with_artwork_edits(edits)
                image = planner.preview(planner.choose(self.budget))
                self.jobs.put((revision, planner, image, None))
            except Exception as error:
                self.jobs.put((revision, None, None, str(error) or "Could not update the prediction."))

        Thread(target=worker, name="artwork-preview", daemon=True).start()

    def poll(self):
        if self.closed:
            return
        try:
            revision, planner, image, error = self.jobs.get_nowait()
        except Empty:
            pass
        else:
            self.busy = False
            if revision == self.revision:
                self.status.set(error or "")
                if error is None:
                    self.ready_revision = revision
                    self.preview_planner = planner
                    self.image = image
                    self.apply_button.state(["!disabled"])
                    self.draw()
            self.start_preview()
        self.poll_id = self.window.after(45, self.poll)

    def finish(self):
        if self.ready_revision == self.revision:
            self.apply(self.preview_planner)
            self.close()

    def close(self):
        self.closed = True
        if self.debounce is not None:
            self.window.after_cancel(self.debounce)
        self.window.after_cancel(self.poll_id)
        self.window.destroy()
