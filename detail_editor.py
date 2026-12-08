"""Canvas interaction for artwork details and same-scale print samples."""

import math
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageTk

from print_dimensions import WIDTH_MM, fitted_image_size


def edit_selection(parent, image, apply, *, marks=(), crop=False, initial_crop=None, allow_line=True):
    window = tk.Toplevel(parent)
    window.title("Side-by-side print test" if crop else "Protect detail")
    window.transient(parent)
    window.resizable(False, False)
    panel = ttk.Frame(window, padding=12)
    panel.pack(fill="both", expand=True)
    size = min(620, max(360, parent.winfo_screenheight() - 200))
    width, height = fitted_image_size(image.size, size)
    photo = ImageTk.PhotoImage(image.resize((width, height), Image.Resampling.LANCZOS), master=window)
    scale = size / WIDTH_MM
    detail_mode = "line" if allow_line else "letters"
    mode = tk.StringVar(window, value="crop" if crop else detail_mode)
    message = tk.StringVar(window)
    marks = list(marks)
    selection = initial_crop
    drawing = []
    tool_row = ttk.Frame(panel)
    tool_row.pack(fill="x", pady=(0, 8))
    if crop:
        ttk.Label(tool_row, text="Drag a rectangle around the detail you want to print.").pack(side="left")
        message.set("Viewed from the artwork side, the original is on the left. Both use the full print’s scale.")
    elif allow_line:
        ttk.Radiobutton(tool_row, text="Trace a line", variable=mode, value="line").pack(side="left")
        ttk.Radiobutton(tool_row, text="Select light lettering", variable=mode, value="letters").pack(side="left", padx=10)
        message.set("Drag along a line, or drag a tight box around light text on a darker background.")
    else:
        ttk.Label(tool_row, text="Select light lettering").pack(side="left")
        message.set("Drag a tight box around light text on a darker background.")
    if not crop:
        ttk.Button(tool_row, text="Undo", command=lambda: undo()).pack(side="right")

    canvas = tk.Canvas(panel, width=width, height=height, borderwidth=0, highlightthickness=0, cursor="crosshair")
    canvas.pack()
    canvas.create_image(0, 0, image=photo, anchor="nw")
    canvas.photo = photo

    def point(event):
        return max(0, min(width, event.x)) / scale, max(0, min(height, event.y)) / scale

    def rectangle(points):
        (x0, y0), (x1, y1) = points[0], points[-1]
        return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))

    def paint(kind, points):
        accent = "#73e4ff"
        if kind == "line":
            if len(points) > 1:
                canvas.create_line([value * scale for point in points for value in point], fill=accent,
                                   width=max(2, round(0.42 * scale)), capstyle="round", joinstyle="round", tags="mark")
        else:
            canvas.create_rectangle([value * scale for value in points], outline=accent,
                                    width=2, dash=(5, 3), tags="mark")

    def redraw():
        canvas.delete("mark")
        for kind, points in marks:
            paint(kind, points)
        if selection:
            paint("crop", selection)
        if drawing:
            kind = mode.get()
            paint(kind, drawing if kind == "line" else rectangle(drawing))

    def press(event):
        drawing[:] = [point(event)]
        redraw()

    def drag(event):
        if not drawing:
            return
        current = point(event)
        if mode.get() == "line":
            if math.dist(drawing[-1], current) < 0.10:
                return
            drawing.append(current)
        else:
            drawing[1:] = [current]
        redraw()

    def release(event):
        nonlocal selection
        if not drawing:
            return
        drag(event)
        kind = mode.get()
        if kind == "line":
            if len(drawing) > 1:
                marks.append((kind, tuple(drawing)))
        else:
            bounds = rectangle(drawing)
            if bounds[2] > bounds[0] and bounds[3] > bounds[1]:
                if crop:
                    selection = bounds
                else:
                    marks.append((kind, bounds))
        drawing.clear()
        redraw()

    def undo():
        if marks:
            marks.pop()
            redraw()

    def confirm():
        try:
            if crop and selection is None:
                raise ValueError("Drag a rectangle around a protected detail first.")
            apply(selection if crop else tuple(marks))
        except ValueError as error:
            message.set(str(error))
            return
        window.destroy()

    canvas.bind("<ButtonPress-1>", press)
    canvas.bind("<B1-Motion>", drag)
    canvas.bind("<ButtonRelease-1>", release)
    footer = ttk.Frame(panel)
    footer.pack(fill="x", pady=(8, 0))
    ttk.Label(footer, textvariable=message, wraplength=size - 172).pack(side="left")
    ttk.Button(footer, text="Continue…" if crop else "Apply", command=confirm).pack(side="right")
    ttk.Button(footer, text="Cancel", command=window.destroy).pack(side="right", padx=5)
    redraw()
    window.bind("<Escape>", lambda event: window.destroy())
    window.grab_set()
