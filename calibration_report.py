"""Compare reflected-light measurements with filament predictions."""

from copy import copy
import tkinter as tk
from tkinter import ttk

import numpy as np
from PIL import Image, ImageTk

from calibration import card_grid, fit_transmission, measure, MARKERS
from color_math import delta_e_2000, linear_to_srgb, srgb_to_lab, srgb_to_linear
from filament_palette import FilamentPalette, RECIPES, generate_map, rgb_colors
from print_dimensions import FIRST_LAYER_MM, LAYER_MM, fitted_image_size


def predict(recipes, solids, transmission):
    colors = srgb_to_linear(solids)
    result = colors[recipes[..., 0]]
    for layer in (1, 2, 3):
        material = recipes[..., layer]
        weight = transmission[material]
        if layer == 3:
            weight = weight ** (FIRST_LAYER_MM / LAYER_MM)
        result = colors[material] + weight * (result - colors[material])
    return linear_to_srgb(result)


def demo_profile(palette):
    """Generate a synthetic photo with one uneven patch for the report walkthrough."""
    solids = rgb_colors(f.color for f in palette.filaments)
    transmission = np.array([[.32, .36, .41], [.53, .26, .61], [.21, .39, .68], [.14, .12, .16]])
    colors = predict(card_grid(), solids, transmission)
    pixels = colors.repeat(40, axis=0).repeat(40, axis=1)
    pixels[132:149, 132:138] ^= 255
    photo = Image.fromarray(pixels)
    return measure(palette, photo, MARKERS * 40 / photo.size)[0]


def held_out_predictions(profile):
    # Each fold omits 32 recipes, balanced across materials and both backings.
    solids = rgb_colors(f.color for f in profile.filaments)
    measured = generate_map(profile)
    folds = RECIPES.sum(axis=1) % 4
    predicted = np.empty_like(measured)
    for fold in range(4):
        test = folds == fold
        transmission = fit_transmission(solids, RECIPES[~test], measured[~test])
        predicted[test] = predict(RECIPES[test], solids, transmission)
    return predicted


def artwork_preview(planner, palette, budget):
    trial = copy(planner)
    trial.previews = {}
    trial.stack.layer_options(palette)
    trial.set_palette(palette)
    if budget is None or budget < trial.minimum_changes:
        raise ValueError("Choose a feasible swap limit to compare artwork.")
    return trial.preview(trial.choose(budget))


def show_report(parent, original, profile, planner, budget):
    demo = profile is None
    demo_title = "Demo · Simulated photo and colors · For preview only"
    if demo:
        try:
            profile = demo_profile(original)
        except ValueError:
            from filament_palette import DEFAULT_PALETTE
            original = DEFAULT_PALETTE
            profile = demo_profile(original)
            demo_title = "Demo · Simulated photo using the bundled four colors for marker contrast"
    baseline = original
    baseline_title = "Before calibration"
    if profile == original or profile.slots != original.slots:
        baseline = FilamentPalette(profile.filaments)
        baseline_title = "Estimated from average show-through"

    window = tk.Toplevel(parent)
    window.title("Calibration report")
    window.transient(parent)
    panel = ttk.Frame(window, padding=12)
    panel.pack(fill="both", expand=True)
    if demo:
        ttk.Label(panel, text=demo_title,
                  font="TkHeadingFont").pack(anchor="w", pady=(0, 8))
    tabs = ttk.Notebook(panel)
    tabs.pack(fill="both", expand=True)
    colors = ttk.Frame(tabs, padding=10)
    artwork = ttk.Frame(tabs, padding=10)
    tabs.add(colors, text="Color accuracy")
    tabs.add(artwork, text="Artwork comparison")

    measured = generate_map(profile)
    predicted = generate_map(baseline)
    held_out = held_out_predictions(profile)
    actual_lab = srgb_to_lab(measured)
    errors = delta_e_2000(srgb_to_lab(predicted), actual_lab)
    validation = delta_e_2000(srgb_to_lab(held_out), actual_lab)
    ttk.Label(colors, text=f"Mean ΔE00    {baseline_title}  {errors.mean():.2f}      "
              f"Held-out RGB model  {validation.mean():.2f}", font="TkHeadingFont").pack(anchor="w")
    ttk.Label(colors, wraplength=680, text="Lower means closer to the photo. Each held-out prediction uses a model "
              "fitted to the other 96 combinations. The default print stack uses all 128 measured colors.").pack(anchor="w")
    choice = tk.IntVar(window, 0)
    controls = ttk.Frame(colors)
    controls.pack(anchor="w", pady=(8, 2))
    detail = tk.StringVar(window, "Point at a square to inspect its filament order and color difference.")
    grids = ttk.Frame(colors)
    grids.pack()
    cell = 21
    canvases = []
    flags = set(profile.uneven_samples or ())

    def hover(event):
        col, row = event.x // cell, event.y // cell
        if not (0 <= row < 8 and 0 <= col < 16):
            return
        index = 64 * (col // 8) + 8 * row + col % 8
        base, inner, middle, face = RECIPES[index]
        slots = profile.slots
        error = (errors, validation)[choice.get()][index]
        flag = "  ·  Uneven sample" if row * 16 + col in flags else ""
        detail.set(f"Slots from face inward   {slots[face]} → {slots[middle]} → {slots[inner]}  ·  "
                   f"Backing {slots[base]}  ·  ΔE00 {error:.2f}{flag}")

    def draw():
        for canvas, values in zip(canvases, ((predicted, held_out)[choice.get()], measured), strict=True):
            canvas.delete("all")
            for index, rgb in enumerate(values):
                row, col = divmod(index % 64, 8)
                col += (index // 64) * 8
                x, y = col * cell, row * cell
                canvas.create_rectangle(x, y, x + cell, y + cell, outline="", fill="#" + bytes(rgb).hex())
                if row * 16 + col in flags:
                    canvas.create_rectangle(x+1, y+1, x+cell-2, y+cell-2, outline="black", width=3)
                    canvas.create_rectangle(x+1, y+1, x+cell-2, y+cell-2, outline="#ffb900")
            canvas.create_line(8 * cell, 0, 8 * cell, 8 * cell, fill="#808080", width=2)

    for i, title in enumerate((baseline_title, "Held-out RGB model")):
        ttk.Radiobutton(controls, text=title, variable=choice, value=i, command=draw).pack(side="left")
    for column, title in enumerate(("Predicted", "Measured")):
        ttk.Label(grids, text=title).grid(row=0, column=column)
        canvas = tk.Canvas(grids, width=16 * cell, height=8 * cell, highlightthickness=0)
        canvas.grid(row=1, column=column, padx=5)
        canvas.bind("<Motion>", hover)
        canvases.append(canvas)
    draw()
    ttk.Label(colors, textvariable=detail).pack(pady=4)
    if profile.uneven_samples is None:
        quality = "Photo uniformity unavailable for this saved profile."
    elif flags:
        other = [f"{'pair' if i < 144 else 'solid'} {i % 16 + 1}" for i in sorted(flags) if i >= 128]
        quality = f"Photo quality · {160-len(flags)}/160 uniform samples. Gold outlines mark uneven combinations."
        if other:
            quality += " Also check " + ", ".join(other) + "."
    else:
        quality = "Photo quality · All 160 sampled areas passed the uniformity check."
    ttk.Label(colors, text=quality, wraplength=680).pack(anchor="w")
    table = ttk.Frame(colors)
    table.pack(fill="x", pady=(8, 0))
    table.columnconfigure(0, weight=1)
    for i, heading in enumerate(("Show-through per 0.08 mm", "Red", "Green", "Blue")):
        ttk.Label(table, text=heading, font="TkHeadingFont").grid(row=0, column=i, padx=8, sticky="w")
    for row, (f, channels) in enumerate(zip(profile.filaments, profile.transmission, strict=True), 1):
        ttk.Label(table, text=f"{f.slot} · {f.name}", wraplength=360).grid(row=row, column=0, padx=8, sticky="w")
        for i, value in enumerate(channels, 1):
            ttk.Label(table, text=f"{value:.0%}").grid(row=row, column=i, padx=8, sticky="e")

    def compare(_event):
        if tabs.select() != str(artwork) or artwork.winfo_children():
            return
        if planner is None:
            ttk.Label(artwork, text="Open an artwork image in the main window to compare print previews.").pack()
            return
        try:
            images = [artwork_preview(planner, p, budget) for p in (baseline, profile)]
        except ValueError as error:
            ttk.Label(artwork, text=str(error), wraplength=620).pack()
            return
        for i, (title, image) in enumerate(zip((baseline_title, "With calibration"), images, strict=True)):
            ttk.Label(artwork, text=title).grid(row=0, column=i, pady=8)
            preview = image.resize(fitted_image_size(image.size, 330), Image.Resampling.NEAREST)
            label = ttk.Label(artwork)
            label.photo = ImageTk.PhotoImage(preview, master=window)
            label.configure(image=label.photo)
            label.grid(row=1, column=i, padx=5)
        ttk.Label(artwork, text=f"Predicted prints · {planner.stack.total} layers · Swap limit {budget}").grid(
            row=2, column=0, columnspan=2, pady=10)

    def close():
        window.destroy()
        parent.grab_set()

    tabs.bind("<<NotebookTabChanged>>", compare)
    ttk.Button(panel, text="Close", command=close).pack(anchor="e", pady=(8, 0))
    window.protocol("WM_DELETE_WINDOW", close)
    window.bind("<Escape>", lambda event: close())
    window.grab_set()
