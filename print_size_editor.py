"""Choose the physical print size and the export resolution."""

import tkinter as tk
from tkinter import ttk

from print_dimensions import MAX_PRINT_WIDTH, MIN_PRINT_WIDTH, QUALITY_LEVELS, PrintSize


def edit_print_size(parent, initial, apply, *, image_size=(1, 1)):
    window = tk.Toplevel(parent)
    window.title("Print size & quality")
    window.transient(parent)
    panel = ttk.Frame(window, padding=14)
    panel.pack(fill="both", expand=True)
    panel.columnconfigure(1, weight=1)
    width = tk.StringVar(window, str(initial.width))
    slider = tk.DoubleVar(window, initial.width)
    quality_names = {f"{name} · {pitch:g} mm/pixel": name for name, pitch in QUALITY_LEVELS.items()}
    quality = tk.StringVar(window, next(label for label, name in quality_names.items() if name == initial.quality))
    summary = ttk.Label(panel, wraplength=360)

    ttk.Label(panel, text="Longest side (mm)").grid(row=0, column=0, sticky="w", padx=(0, 10))
    ttk.Scale(panel, from_=MIN_PRINT_WIDTH, to=MAX_PRINT_WIDTH, variable=slider, length=165,
              command=lambda value: width.set(str(round(float(value))))).grid(row=0, column=1, sticky="ew")
    ttk.Spinbox(panel, from_=MIN_PRINT_WIDTH, to=MAX_PRINT_WIDTH, width=5, textvariable=width).grid(row=0, column=2, padx=(8, 0))
    ttk.Label(panel, text="Export quality").grid(row=1, column=0, sticky="w", pady=8)
    ttk.Combobox(panel, textvariable=quality, values=tuple(quality_names), state="readonly",
                 width=23).grid(row=1, column=1, columnspan=2, sticky="ew")
    summary.grid(row=2, column=0, columnspan=3, sticky="w", pady=(2, 10))
    buttons = ttk.Frame(panel)
    buttons.grid(row=3, column=0, columnspan=3, sticky="e")
    ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side="left", padx=(0, 6))

    def selected():
        return PrintSize(int(width.get()), quality_names[quality.get()])

    def update(*_):
        try:
            size = selected()
        except ValueError:
            summary.configure(text=f"Enter a width from {MIN_PRINT_WIDTH} to {MAX_PRINT_WIDTH} mm.")
            apply_button.state(["disabled"])
            return
        if round(slider.get()) != size.width:
            slider.set(size.width)
        x, y = size.footprint(image_size)
        columns, rows = size.raster_size(image_size)
        summary.configure(text=f"{x:g} × {y:g} mm  ·  {columns} × {rows} export grid")
        apply_button.state(["!disabled"])

    def finish():
        try:
            apply(selected())
        except ValueError as error:
            summary.configure(text=str(error))
            return
        window.destroy()

    apply_button = ttk.Button(buttons, text="Apply", command=finish)
    apply_button.pack(side="left")
    width.trace_add("write", update)
    quality.trace_add("write", update)
    update()
    window.bind("<Escape>", lambda _event: window.destroy())
    window.grab_set()
