"""Browse the material geometry of each physical print layer."""

import tkinter as tk
from tkinter import ttk

import numpy as np
from PIL import Image, ImageTk

from filament_palette import rgb_colors
from print_dimensions import fitted_image_size


def layer_view(artwork, palette, number):
    labels = artwork.grid_layer(number)
    if number == 1 and artwork.regions:
        from print_edges import surface_labels

        labels, _ = surface_labels(labels, artwork.regions, artwork.width, depth=artwork.depth)
        areas = np.zeros(len(palette.filaments))
        for material, polygons in artwork.regions:
            areas[material] += sum(polygon.area for polygon in polygons)
        coverage = areas / areas.sum()
    else:
        coverage = np.bincount(labels.ravel(), minlength=len(palette.filaments)) / labels.size
    colors = rgb_colors(f.color for f in palette.filaments)
    # Mirror X like the exported mesh. The display still uses top-to-bottom image rows.
    return Image.fromarray(colors[labels[:, ::-1]]), coverage


class LayerViewer:
    def __init__(self, parent, artwork, palette, *, preparing=False):
        self.window = tk.Toplevel(parent)
        self.window.title("Print layers")
        self.window.transient(parent)
        self.number = 1
        self.palette = palette
        panel = ttk.Frame(self.window, padding=14)
        panel.pack(fill="both", expand=True)
        navigation = ttk.Frame(panel)
        navigation.pack(fill="x")
        self.previous = ttk.Button(navigation, text="← Previous", command=lambda: self.move(-1))
        self.previous.pack(side="left")
        self.next = ttk.Button(navigation, text="Next →", command=lambda: self.move(1))
        self.next.pack(side="right")
        self.title = ttk.Label(navigation, anchor="center")
        self.title.pack(fill="x", expand=True)
        self.info = ttk.Label(panel, anchor="center")
        self.info.pack(fill="x", pady=(6, 8))
        self.status = ttk.Label(panel, anchor="center")
        self.preview = ttk.Label(panel, anchor="center")
        self.preview.pack()
        self.legend = ttk.Frame(panel)
        self.legend.pack(fill="x", pady=(8, 0))
        self.window.bind("<Left>", lambda _event: self.move(-1))
        self.window.bind("<Right>", lambda _event: self.move(1))
        self.window.bind("<Escape>", lambda _event: self.window.destroy())
        self.set_artwork(artwork)
        if preparing:
            self.status.configure(text="Grid preview · preparing print outlines…")
            self.status.pack(fill="x", before=self.preview, pady=(0, 8))
        self.window.focus_set()

    def set_artwork(self, artwork):
        self.status.pack_forget()
        self.artwork = artwork
        self.number = min(self.number, artwork.stack.total)
        self.move(0)

    def move(self, step):
        self.number = min(self.artwork.stack.total, max(1, self.number + step))
        number = self.number
        self.previous.configure(state="normal" if number > 1 else "disabled")
        self.next.configure(state="normal" if number < self.artwork.stack.total else "disabled")
        self.title.configure(text=f"Layer {number} of {self.artwork.stack.total}")
        kind = "Artwork" if number <= self.artwork.stack.artwork else "Backing"
        low, high = self.artwork.stack.heights[number - 1:number + 1]
        self.info.configure(text=f"{kind}  ·  {high - low:.2f} mm thick  ·  Z {low:.2f}–{high:.2f} mm")
        image, coverage = layer_view(self.artwork, self.palette, number)
        self.photo = ImageTk.PhotoImage(image.resize(fitted_image_size(image.size, 400), Image.Resampling.NEAREST),
                                       master=self.window)
        self.preview.configure(image=self.photo)
        for child in self.legend.winfo_children():
            child.destroy()
        for row, material in enumerate(np.flatnonzero(coverage)):
            filament = self.palette.filaments[material]
            swatch = tk.Canvas(self.legend, width=14, height=14, highlightthickness=0, bg=filament.color)
            swatch.grid(row=row, column=0, padx=(0, 6), pady=2)
            ttk.Label(self.legend, text=f"{filament.name}  ·  {coverage[material]:.1%}").grid(row=row, column=1, sticky="w")
        return "break"
