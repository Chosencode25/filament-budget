"""Print, photograph and reuse a reflected-light calibration card."""

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import numpy as np
from PIL import Image, ImageCms, ImageTk

from calibration import detect_markers, export_card, measure
from filament_palette import FilamentPalette
from planner import load_source_image
from print_dimensions import fitted_image_size

PROFILES = {"Kobra S1": "kobra-s1-profile.3mf", "Bambu P3C": "bambu-p3c-profile.3mf"}


def edit_calibration(parent, palette, apply, *, planner=None, budget=None):
    window = tk.Toplevel(parent)
    window.title("Calibrate four filaments")
    window.transient(parent)
    panel = ttk.Frame(window, padding=14)
    panel.pack(fill="both", expand=True)
    status = tk.StringVar(window)
    source = None
    centers = []
    result = None
    size = (580, 350)

    def report():
        from calibration_report import show_report

        show_report(window, palette, result, planner, budget)

    def close():
        window.destroy()
        parent.grab_set()

    def save_card():
        path = filedialog.asksaveasfilename(parent=window, title="Save calibration card",
            defaultextension=".3mf", initialfile="Filament-calibration.3mf",
            filetypes=[("3MF project", "*.3mf")])
        if path:
            try:
                export_card(palette, Path(__file__).with_name(PROFILES[printer.get()]), Path(path))
                status.set("Card saved. Keep these same four slots selected when importing the photo.")
            except (OSError, ValueError, AssertionError) as error:
                messagebox.showerror("Could not save card", str(error) or "Mesh validation failed.", parent=window)

    def review(profile, message):
        nonlocal result
        result = profile
        report_button.configure(text="Calibration report…")
        use.configure(state="normal")
        save.configure(state="normal")
        status.set(message)
        for label, filament in zip(swatches, profile.filaments, strict=True):
            label.configure(text=f"{filament.slot} · {filament.name} · {filament.show_through:g}%",
                            bg=filament.color, fg="white" if sum(bytes.fromhex(filament.color[1:])) < 380 else "black")

    def show_points():
        nonlocal result
        result = None
        report_button.configure(text="Demo report…")
        use.configure(state="disabled")
        save.configure(state="disabled")
        for label in swatches:
            label.configure(text="", bg="#dddddd")
        canvas.delete("point")
        for i, (x, y) in enumerate(centers, 1):
            x, y = x * size[0], y * size[1]
            canvas.create_oval(x-6, y-6, x+6, y+6, outline="#00ff98", width=2, tags="point")
            canvas.create_text(x+11, y-8, text=str(i), fill="#00ff98", tags="point")
        if len(centers) == 4:
            try:
                measured, noisy = measure(palette, source, centers)
            except (ValueError, np.linalg.LinAlgError) as error:
                status.set(f"{error} Click Reset markers to try again.")
                return
            message = "Check the four green circles. Percentages show average RGB transmission."
            if noisy:
                message = f"{noisy} uneven samples detected. Check for glare or retake the photo."
            review(measured, message)
        else:
            corner = ("top left", "top right", "bottom right", "bottom left")[len(centers)]
            status.set(f"Click the center of the {corner} dark corner square.")

    def reset():
        centers.clear()
        show_points()

    def mark(event):
        if source is not None and len(centers) < 4:
            centers.append((event.x / size[0], event.y / size[1]))
            show_points()

    def display(image):
        nonlocal source, size
        source = image
        scale = min(580 / image.width, 350 / image.height)
        size = fitted_image_size(image.size, round(max(image.size) * scale))
        canvas.configure(width=size[0], height=size[1])
        canvas.delete("all")
        canvas.photo = ImageTk.PhotoImage(image.resize(size, Image.Resampling.LANCZOS), master=window)
        canvas.create_image(0, 0, anchor="nw", image=canvas.photo)
        centers[:] = list(detect_markers(image))
        show_points()

    def load_photo():
        path = filedialog.askopenfilename(parent=window, title="Choose a card photo",
                                          filetypes=[("Photo", "*.jpg *.jpeg *.png *.tif *.tiff"), ("All files", "*")])
        if path:
            try:
                image = load_source_image(Path(path))
                if min(image.size) < 120:
                    raise ValueError("Choose a larger photo of the card.")
                display(image)
            except (OSError, ValueError, Image.DecompressionBombError, ImageCms.PyCMSError) as error:
                messagebox.showerror("Could not read photo", str(error), parent=window)

    def save_profile():
        path = filedialog.asksaveasfilename(parent=window, title="Save reusable calibration",
            defaultextension=".json", initialfile="Filament-calibration.json", filetypes=[("Calibration", "*.json")])
        if path:
            try:
                Path(path).write_text(result.encode())
                status.set("Profile saved. Use Load profile to reuse it in another project.")
            except OSError as error:
                messagebox.showerror("Could not save profile", str(error), parent=window)

    def load_profile():
        nonlocal source
        path = filedialog.askopenfilename(parent=window, title="Load calibration", filetypes=[("Calibration", "*.json")])
        if path:
            try:
                profile = FilamentPalette.decode(Path(path).read_text())
                if not profile.measurements or set(profile.slots) != set(palette.slots):
                    raise ValueError("Choose a calibrated profile with the same four slot numbers.")
            except (ValueError, OSError) as error:
                messagebox.showerror("Could not load profile", str(error), parent=window)
                return
            source = None
            canvas.delete("all")
            review(profile, "Check the saved filament names and slots before using this profile.")

    def accept():
        apply(result)
        close()

    ttk.Label(panel, text="1. Print the 110 × 80 mm card face down at 100% scale. Open the 3MF as a project.",
              wraplength=580).pack(anchor="w")
    ttk.Label(panel, text="   ·   ".join(f"{f.slot}  {f.name}" for f in palette.filaments), wraplength=580).pack(anchor="w")
    toolbar = ttk.Frame(panel)
    toolbar.pack(fill="x", pady=5)
    printer = ttk.Combobox(toolbar, values=list(PROFILES), state="readonly", width=14)
    printer.current(0)
    printer.pack(side="left")
    ttk.Button(toolbar, text="Save card 3MF…", command=save_card).pack(side="left")
    ttk.Button(toolbar, text="Load profile…", command=load_profile).pack(side="right")
    ttk.Label(panel, text="2. Photograph the smooth face on white paper in diffuse light. Fill the frame, include all corners and put the dark bar at the upper left.",
              wraplength=580).pack(anchor="w")
    controls = ttk.Frame(panel)
    controls.pack(fill="x", pady=4)
    ttk.Button(controls, text="Open photo…", command=load_photo).pack(side="left")
    ttk.Button(controls, text="Rotate 90°", command=lambda: display(source.transpose(Image.Transpose.ROTATE_270))
               if source else None).pack(side="left")
    ttk.Button(controls, text="Reset markers", command=lambda: reset() if source else None).pack(side="left")
    canvas = tk.Canvas(panel, width=580, height=140, highlightthickness=0, bg="#242424")
    canvas.pack()
    canvas.bind("<Button-1>", mark)
    status.set("Use a set with a clearly lighter and darker filament for the corner markers.")
    ttk.Label(panel, textvariable=status, wraplength=580).pack(anchor="w", pady=5)
    samples = tk.Frame(panel)
    samples.pack(fill="x")
    swatches = []
    for i in range(4):
        label = tk.Label(samples, width=18, wraplength=135, bg="#dddddd")
        label.grid(row=0, column=i, sticky="nsew")
        swatches.append(label)
    actions = ttk.Frame(panel)
    actions.pack(fill="x", pady=(8, 0))
    save = ttk.Button(actions, text="Save profile…", state="disabled", command=save_profile)
    save.pack(side="left")
    report_button = ttk.Button(actions, text="Demo report…", command=report)
    report_button.pack(side="left")
    use = ttk.Button(actions, text="Use calibration", state="disabled", command=accept)
    use.pack(side="right")
    ttk.Button(actions, text="Cancel", command=close).pack(side="right")
    window.protocol("WM_DELETE_WINDOW", close)
    window.bind("<Escape>", lambda event: close())
    if palette.measurements:
        review(palette, "Current calibration · Save this profile to reuse it in another project.")
    window.grab_set()
