#!/usr/bin/env python3
"""Preview and export a filament painting under a maximum swap count."""

import argparse
from collections.abc import Callable
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Thread

from PIL import Image, ImageCms

from filament_palette import DEFAULT_PALETTE, MAX_FILAMENTS, FilamentPalette
from planner import BudgetPlanner, load_image
from print_coupon import ALBUM_TEST_CROP, validate_test_crop
from slicer_project import default_slicer, export_standalone, export_verified, profile_palette


DEFAULT_PROFILE = Path(__file__).resolve().with_name("kobra-s1-profile.3mf")
APP_ERRORS = (OSError, ValueError, Image.DecompressionBombError, ImageCms.PyCMSError, subprocess.SubprocessError)


def load_filaments(path, slots=None, *, standalone=False):
    reference = path.resolve() == DEFAULT_PROFILE.resolve()
    if standalone and reference:
        available = DEFAULT_PALETTE.filaments
        if slots is None or tuple(slots) == DEFAULT_PALETTE.slots:
            return DEFAULT_PALETTE, available
        by_slot = {filament.slot: filament for filament in available}
        if not set(slots) <= by_slot.keys():
            raise ValueError("Import a 3MF with those filament slots using --profile, or add colors in the app.")
        return FilamentPalette.custom(by_slot[slot] for slot in slots), available
    return profile_palette(path, slots, reference=reference, allow_portable=standalone)


def export_artwork(planner, budget, path, profile, slicer, *, standalone, **options):
    if standalone:
        return export_standalone(planner, budget, path, **options)
    return export_verified(planner, budget, path, profile, slicer, **options)


def validate_destination(destination, sources):
    for source in sources:
        if source is None:
            continue
        if destination.resolve() == source.resolve() or (
            destination.exists() and source.exists() and destination.samefile(source)
        ):
            raise ValueError("Choose a different output file to preserve the source image or slicer profile.")


def budget_value(text):
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("choose zero or more filament changes")
    return value


def run_window(args, *, standalone=False):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    from PIL import ImageTk

    count_label = "estimated" if standalone else "verified"
    layer_label = "planned layers" if standalone else "layers"
    export_label = "Export 3MF…" if standalone else "Verify and export 3MF…"

    class BudgetWindow:
        def __init__(self, root):
            self.root = root
            self.source = None
            self.planner = None
            self.active = False
            self.profile = args.profile
            self.slicer = getattr(args, "slicer", None)
            self.messages = Queue()
            self.photos = {}
            self.detail_source = None
            self.palette = DEFAULT_PALETTE
            self.available_filaments = DEFAULT_PALETTE.filaments
            self.profile_error = ""
            try:
                self.palette, self.available_filaments = load_filaments(self.profile, args.slots, standalone=standalone)
            except APP_ERRORS as error:
                self.profile_error = str(error)

            root.title("Filament Budget — Standalone" if standalone else "Filament Budget")
            root.minsize(700, 505)
            panel = ttk.Frame(root, padding=(18, 14))
            panel.grid(row=0, column=0, sticky="nsew")
            root.rowconfigure(0, weight=1)
            root.columnconfigure(0, weight=1)
            panel.columnconfigure(0, weight=1)
            panel.columnconfigure(1, weight=1)

            toolbar = ttk.Frame(panel)
            toolbar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
            toolbar.columnconfigure(1, weight=1)
            self.open_button = ttk.Button(toolbar, text="Open image…", command=self.open_image)
            self.open_button.grid(row=0, column=0, sticky="w")
            self.file_name = ttk.Label(toolbar, text="Choose a PNG, JPEG, or other image")
            self.file_name.grid(row=0, column=1, sticky="w", padx=8)
            self.profile_button = ttk.Button(toolbar, text="Import filament colors…" if standalone else "Printer profile…",
                                             command=self.open_profile)
            self.profile_button.grid(row=0, column=2, sticky="e")
            self.filaments_button = ttk.Button(toolbar, text="Filaments & color map…", command=self.edit_filaments)
            self.filaments_button.grid(row=0, column=3, sticky="e", padx=(7, 0))

            controls = ttk.Frame(panel)
            controls.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 7))
            controls.columnconfigure(1, weight=1)
            budget_label = "Estimated change limit" if standalone else "Maximum filament changes"
            ttk.Label(controls, text=budget_label).grid(row=0, column=0, sticky="w")
            self.slider_value = tk.DoubleVar(value=args.max_swaps)
            self.budget_text = tk.StringVar(value=str(args.max_swaps))
            self.slider = ttk.Scale(
                controls, from_=0, to=max(24, args.max_swaps), variable=self.slider_value,
                command=self.slider_changed,
            )
            self.slider.grid(row=0, column=1, sticky="ew", padx=12)
            self.entry = ttk.Spinbox(controls, from_=0, to=9999, textvariable=self.budget_text, width=6)
            self.entry.grid(row=0, column=2, sticky="e")
            self.budget_text.trace_add("write", self.budget_changed)

            for column, label in enumerate(("Source image", "Predicted artwork face")):
                ttk.Label(panel, text=label).grid(row=2, column=column, sticky="w", pady=(0, 4))
            self.original = ttk.Label(panel, anchor="center")
            self.original.grid(row=3, column=0, sticky="nsew", padx=(0, 7))
            self.preview = ttk.Label(panel, anchor="center")
            self.preview.grid(row=3, column=1, sticky="nsew", padx=(7, 0))
            panel.rowconfigure(3, weight=1)

            self.summary = ttk.Label(panel, text="Choose an image to see the estimated colors.")
            self.summary.grid(row=4, column=0, columnspan=2, sticky="w", pady=(10, 6))
            detail_tools = ttk.Frame(panel)
            detail_tools.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(0, 7))
            self.details_button = ttk.Button(detail_tools, text="Protect detail…", command=self.edit_details, state="disabled")
            self.details_button.pack(side="left")
            self.test_button = ttk.Button(detail_tools, text="Export comparison test…", command=self.edit_test, state="disabled")
            self.test_button.pack(side="left", padx=8)
            self.follow_edges = tk.BooleanVar(value=not getattr(args, "grid_edges", False))
            self.edges_button = ttk.Checkbutton(detail_tools, text="Follow original edges", variable=self.follow_edges)
            self.edges_button.pack(side="right")
            footer = ttk.Frame(panel)
            footer.grid(row=6, column=0, columnspan=2, sticky="ew")
            footer.columnconfigure(0, weight=1)
            self.status = ttk.Label(footer, text=self.profile_status(), wraplength=460)
            self.status.grid(row=0, column=0, sticky="w")
            self.export_button = ttk.Button(footer, text=export_label, command=self.export, state="disabled")
            self.export_button.grid(row=0, column=1, sticky="e")
            root.after(80, self.check_export)
            if args.image:
                self.load(args.image)

        def profile_status(self):
            if standalone:
                return "Portable 3MF  ·  Check the actual change count in your slicer"
            if not self.profile.is_file():
                return "Choose a saved 3MF project with your printer and filament slots."
            if self.profile_error:
                return self.profile_error
            return f"Printer profile  ·  {self.profile.name}"

        def open_image(self):
            chosen = filedialog.askopenfilename(
                title="Open image",
                filetypes=[("Images", ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.tif", "*.bmp")),
                           ("All files", "*")],
            )
            if chosen:
                self.load(Path(chosen))

        def open_profile(self):
            title = "Import filament colors" if standalone else "Open slicer profile"
            chosen = filedialog.askopenfilename(title=title, filetypes=[("3MF files", "*.3mf")])
            if chosen:
                path = Path(chosen)
                try:
                    palette, available = load_filaments(path, standalone=standalone)
                except APP_ERRORS as error:
                    messagebox.showerror("Could not open 3MF", str(error))
                    return
                self.profile, self.available_filaments, self.profile_error = path, available, ""
                self.apply_filaments(palette)
                self.status.configure(text=self.profile_status())

        def apply_filaments(self, palette):
            if self.planner is not None:
                self.planner.set_palette(palette)
            self.palette = palette
            saved = {filament.slot: filament for filament in self.available_filaments}
            saved.update({filament.slot: filament for filament in palette.filaments})
            self.available_filaments = tuple(saved.values())
            self.refresh()

        def edit_filaments(self):
            from palette_editor import edit_palette

            edit_palette(self.root, self.palette, self.available_filaments, self.apply_filaments,
                         allow_custom_slots=standalone)

        def load(self, path):
            try:
                planner = BudgetPlanner(path, self.palette)
            except APP_ERRORS as error:
                messagebox.showerror("Could not open image", str(error))
                return
            self.planner, self.source = planner, path
            self.detail_source = None
            self.file_name.configure(text=path.name)
            self.draw(self.original, planner.original)
            self.status.configure(text=self.profile_status())
            self.refresh()

        def draw(self, widget, image):
            photo = ImageTk.PhotoImage(image.resize((320, 320), Image.Resampling.NEAREST))
            self.photos[widget] = photo
            widget.configure(image=photo)

        def slider_changed(self, value):
            self.budget_text.set(str(round(float(value))))

        def current_budget(self):
            try:
                value = int(self.budget_text.get())
            except ValueError:
                return None
            return value if value >= 0 else None

        def budget_changed(self, *_):
            budget = self.current_budget()
            if budget is not None:
                if budget > float(self.slider.cget("to")):
                    self.slider.configure(to=budget)
                self.slider_value.set(budget)
            self.refresh()

        def update_ready(self):
            budget = self.current_budget()
            has_image = self.planner is not None and not self.active
            has_profile = standalone or (self.profile.is_file() and not self.profile_error)
            ready = has_image and budget is not None and has_profile
            self.details_button.configure(state="normal" if has_image else "disabled")
            self.export_button.configure(state="normal" if ready else "disabled")
            can_test = ready and self.planner.has_protected_top(self.planner.choose(budget))
            self.test_button.configure(state="normal" if can_test else "disabled")

        def protection_summary(self, plan):
            if self.planner.has_protected_top(plan):
                return "  ·  Protected details" if self.planner.detail_marks else "  ·  Protected bolt and title"
            return "  ·  Detail protection needs a filament change" if self.planner.details else ""

        def refresh(self):
            budget = self.current_budget()
            if self.planner is not None and budget is not None and not self.active:
                plan = self.planner.choose(budget)
                self.draw(self.preview, self.planner.preview(plan))
                protected = self.protection_summary(plan)
                self.summary.configure(
                    text=f"{self.planner.backing_name(plan)} backing  ·  {plan.changes} estimated changes{protected}",
                )
            self.update_ready()

        def open_editor(self, handler, **options):
            from detail_editor import edit_selection

            try:
                if self.detail_source is None:
                    self.detail_source = load_image(self.source, size=640)
                edit_selection(self.root, self.detail_source, handler, **options)
            except APP_ERRORS as error:
                messagebox.showerror("Could not open editor", str(error))

        def edit_details(self):
            def apply(marks):
                self.planner.set_detail_marks(self.detail_source, marks)
                self.refresh()

            self.open_editor(apply, marks=self.planner.detail_marks, allow_line=not standalone)

        def edit_test(self):
            def apply(bounds):
                validate_test_crop(self.planner, bounds)
                self.export(test_crop=bounds)

            self.open_editor(apply, crop=True, initial_crop=ALBUM_TEST_CROP if self.planner.cover else None)

        def export(self, *, test_crop=None):
            budget = self.current_budget()
            if budget is None or self.planner is None or self.active:
                return
            suffix = "comparison-test" if test_crop is not None else f"{budget}-swaps"
            selected = filedialog.asksaveasfilename(
                title="Save 3MF", defaultextension=".3mf", filetypes=[("3MF files", "*.3mf")],
                initialfile=f"{self.source.stem}-{suffix}.3mf",
            )
            if not selected:
                return
            path = Path(selected)
            try:
                validate_destination(path, (self.source, self.profile))
            except ValueError as error:
                messagebox.showerror("Cannot save 3MF", str(error))
                return

            self.active = True
            self.set_controls("disabled")
            self.status.configure(text="Preparing the print…")
            planner, profile, slicer = self.planner, self.profile, self.slicer
            follow_edges = self.follow_edges.get()

            def worker():
                try:
                    result = export_artwork(
                        planner, budget, path, profile, slicer,
                        standalone=standalone,
                        progress=lambda message: self.messages.put(("progress", message)),
                        test_crop=test_crop, follow_edges=follow_edges,
                    )
                    self.messages.put(("test" if test_crop is not None else "done", (path, result)))
                except (AssertionError, RuntimeError, *APP_ERRORS) as error:
                    self.messages.put(("error", str(error) or "The print geometry could not be verified."))

            Thread(target=worker, name="filament-budget-export").start()

        def set_controls(self, state):
            for control in (self.open_button, self.profile_button, self.filaments_button, self.slider, self.entry,
                            self.export_button, self.edges_button):
                control.configure(state=state)
            self.update_ready()

        def check_export(self):
            try:
                while True:
                    kind, value = self.messages.get_nowait()
                    if kind == "progress":
                        self.status.configure(text=value)
                        continue
                    self.active = False
                    self.set_controls("normal")
                    if kind == "error":
                        self.status.configure(text="Export failed.")
                        messagebox.showerror("Could not export 3MF", value)
                        continue
                    path, (plan, image, layers, changes) = value
                    if kind == "test":
                        self.status.configure(text=f"Saved {path.name}  ·  {changes} {count_label} changes  ·  Original on right in bed view")
                        continue
                    self.draw(self.preview, image)
                    protected = self.protection_summary(plan)
                    self.summary.configure(text=f"{self.planner.backing_name(plan)} backing  ·  "
                                                f"{changes} {count_label} changes  ·  {layers} {layer_label}{protected}")
                    self.status.configure(text=f"Saved {path.name}  ·  Artwork prints face down")
            except Empty:
                pass
            self.root.after(80, self.check_export)

    root = tk.Tk()
    BudgetWindow(root)
    root.mainloop()


def run_cli(args, progress: Callable[[str], None] = print, *, standalone=False):
    palette, _ = load_filaments(args.profile, args.slots, standalone=standalone)
    planner = BudgetPlanner(args.image, palette)
    plan = planner.choose(args.max_swaps)
    if args.output:
        sources = (args.image, args.profile, args.preview)
        validate_destination(args.output, sources)
    if args.preview:
        validate_destination(args.preview, (args.image, args.profile))
    if args.output:
        plan, image, layers, changes = export_artwork(
            planner, args.max_swaps, args.output, args.profile, getattr(args, "slicer", None),
            standalone=standalone, progress=progress,
            test_crop=args.test_crop, follow_edges=not args.grid_edges,
        )
        count_label = "estimated" if standalone else "verified"
        layer_label = "planned layers" if standalone else "layers"
        print(f"Saved {args.output} with {changes} {count_label} changes across {layers} {layer_label}.")
    else:
        image = planner.preview(plan)
        print(f"{planner.backing_name(plan)} backing, {plan.changes} estimated changes.")
    if args.preview:
        image.resize((640, 640), Image.Resampling.NEAREST).save(args.preview, format="PNG")
        print(f"Saved preview to {args.preview}.")


def main(*, standalone=False):
    description = "Preview artwork and export portable 3MF models." if standalone else __doc__
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--image", type=Path, help="source image to open")
    parser.add_argument("--max-swaps", type=budget_value, default=9,
                        help=f"{'estimated' if standalone else 'total'} filament-change cap (default 9)")
    parser.add_argument("--output", type=Path, help="save a 3MF without opening the window")
    parser.add_argument("--preview", type=Path, help="save the predicted image as a PNG")
    parser.add_argument("--test-crop", type=float, nargs=4, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"),
                        help="export a same-scale comparison using crop coordinates in millimeters")
    parser.add_argument("--grid-edges", action="store_true", help="keep the original grid outlines for full-size export")
    profile_help = "3MF file to import filament colors from" if standalone else "3MF slicer project with filament presets"
    parser.add_argument("--profile", type=Path, default=DEFAULT_PROFILE, help=profile_help)
    if not standalone:
        parser.add_argument("--slicer", default=default_slicer(), help="path to the OrcaSlicer executable")
    parser.add_argument("--slots", type=int, nargs="+", metavar="SLOT",
                        help=f"choose 1 to {MAX_FILAMENTS} slots from the printer project")
    args = parser.parse_args()
    if (args.output or args.preview) and not args.image:
        parser.error("--image is required for command-line output")
    if args.test_crop is not None and (not args.output or not args.image):
        parser.error("--test-crop requires --image and --output")
    try:
        if args.output or args.preview:
            run_cli(args, standalone=standalone)
        else:
            run_window(args, standalone=standalone)
    except (AssertionError, RuntimeError, *APP_ERRORS) as error:
        parser.exit(1, f"{parser.prog}: {error or 'the print could not be verified'}\n")


if __name__ == "__main__":
    main()
