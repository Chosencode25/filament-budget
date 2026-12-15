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
from layer_stack import DEFAULT_STACK
from planner import BudgetPlanner
from print_dimensions import DEFAULT_PRINT_SIZE, fitted_image_size
from print_coupon import ALBUM_TEST_CROP, validate_test_crop
from project_file import ProjectSettings, load_project, save_project
from slicer_project import default_slicer, export_standalone, export_verified, load_profile, prepare_artwork, profile_palette


DEFAULT_PROFILE = Path(__file__).resolve().with_name("kobra-s1-profile.3mf")
P3C_PROFILE = DEFAULT_PROFILE.with_name("bambu-p3c-profile.3mf")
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
    export_label = "Export 3MF…" if standalone else "Verify and export 3MF…"

    class BudgetWindow:
        def __init__(self, root):
            self.root = root
            self.source = None
            self.project_path = None
            self.saved_settings = None
            self.profile_check = None
            self.planner = None
            self.active = False
            self.stack = DEFAULT_STACK
            self.print_size = DEFAULT_PRINT_SIZE
            self.settled_plan = None
            self.prepared = None
            self.viewer = None
            self.refresh_id = None
            self.last_budget = args.max_swaps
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
            menu = tk.Menu(root)
            file_menu = tk.Menu(menu, tearoff=False)
            file_menu.add_command(label="Open Project…", command=self.open_project)
            file_menu.add_command(label="Save Project", command=self.save_project)
            file_menu.add_command(label="Save Project As…", command=lambda: self.save_project(save_as=True))
            if standalone:
                file_menu.add_separator()
                file_menu.add_command(label="Export portable 3MF…", command=self.export)
                file_menu.add_command(label="Export from slicer template…", command=self.export_project)
            menu.add_cascade(label="File", menu=file_menu)
            root.configure(menu=menu)
            root.protocol("WM_DELETE_WINDOW", self.close)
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
            self.layer_button = ttk.Button(toolbar, text="Layer settings…", command=self.edit_layer_settings)
            self.layer_button.grid(row=0, column=4, sticky="e", padx=(7, 0))
            self.size_button = ttk.Button(toolbar, text="Print size & quality…", command=self.edit_print_size)
            self.size_button.grid(row=0, column=5, sticky="e", padx=(7, 0))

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

            ttk.Label(panel, text="Source image").grid(row=2, column=0, sticky="w", pady=(0, 4))
            preview_header = ttk.Frame(panel)
            preview_header.grid(row=2, column=1, sticky="ew", pady=(0, 4))
            ttk.Label(preview_header, text="Predicted artwork face").pack(side="left")
            self.view_button = ttk.Button(preview_header, text="View layers…", command=self.view_layers, state="disabled")
            self.view_button.pack(side="right")
            self.artwork_button = ttk.Button(preview_header, text="Final Artwork…", command=self.edit_artwork, state="disabled")
            self.artwork_button.pack(side="right", padx=(6, 4))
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
            self.edges_button = ttk.Checkbutton(detail_tools, text="Follow original edges", variable=self.follow_edges,
                                               command=self.invalidate_artwork)
            self.edges_button.pack(side="right")
            footer = ttk.Frame(panel)
            footer.grid(row=6, column=0, columnspan=2, sticky="ew")
            footer.columnconfigure(0, weight=1)
            self.status = ttk.Label(footer, text=self.profile_status(), wraplength=460)
            self.status.grid(row=0, column=0, sticky="w")
            export_controls = ttk.Frame(footer)
            export_controls.grid(row=0, column=1, sticky="e")
            if standalone:
                choices = (("Export S1…", DEFAULT_PROFILE, "S1"), ("Export P3C…", P3C_PROFILE, "P3C"))
                self.export_buttons = [
                    ttk.Button(export_controls, text=label, state="disabled",
                               command=lambda path=path, name=name: self.export(project_template=path, printer=name))
                    for label, path, name in choices
                ]
            else:
                self.export_buttons = [ttk.Button(export_controls, text=export_label, command=self.export, state="disabled")]
            for button in self.export_buttons:
                button.pack(side="left", padx=(6, 0))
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
            if chosen and self.confirm_replace():
                self.load(Path(chosen))

        def open_profile(self):
            title = "Import filament colors" if standalone else "Open slicer profile"
            chosen = filedialog.askopenfilename(title=title, filetypes=[("3MF files", "*.3mf")])
            if chosen:
                path = Path(chosen)
                try:
                    palette, available = load_filaments(path, standalone=standalone)
                    if self.project_path is not None and not standalone:
                        width, depth = self.footprint()
                        load_profile(path, self.palette.slots, width=width, depth=depth)
                        palette = self.palette
                    self.stack.layer_options(palette)
                except APP_ERRORS as error:
                    messagebox.showerror("Could not open 3MF", str(error))
                    return
                self.profile, self.available_filaments, self.profile_error = path, available, ""
                self.profile_check = None
                self.apply_filaments(palette)
                self.status.configure(text=self.profile_status())

        def apply_filaments(self, palette, *, non_shading=False):
            stack = self.stack.non_shading(palette) if non_shading else self.stack
            stack.layer_options(palette)
            if self.planner is not None:
                self.planner.set_stack(stack, palette=palette)
            self.stack = stack
            self.palette = palette
            saved = {filament.slot: filament for filament in self.available_filaments}
            saved.update({filament.slot: filament for filament in palette.filaments})
            self.available_filaments = tuple(saved.values())
            self.invalidate_artwork()
            self.refresh()

        def edit_filaments(self):
            from palette_editor import edit_palette

            edit_palette(self.root, self.palette, self.available_filaments, self.apply_filaments,
                         allow_custom_slots=standalone, planner=self.planner, budget=self.current_budget())

        def edit_layer_settings(self):
            from layer_editor import edit_layers

            def apply(stack):
                stack.layer_options(self.palette)
                if self.planner is not None:
                    self.planner.set_stack(stack)
                self.stack = stack
                self.invalidate_artwork()
                self.refresh()

            edit_layers(self.root, self.stack, self.palette, apply)

        def load(self, path):
            try:
                planner = BudgetPlanner(path, self.palette, self.stack, image_bytes=path.read_bytes(),
                                        print_size=self.print_size)
            except APP_ERRORS as error:
                messagebox.showerror("Could not open image", str(error))
                return
            self.project_path = None
            self.install_planner(planner, path)
            self.saved_settings = self.project_settings()

        def install_planner(self, planner, source):
            self.planner, self.source = planner, source
            self.invalidate_artwork()
            self.detail_source = None
            self.file_name.configure(text=planner.path.name)
            self.draw(self.original, planner.original)
            self.status.configure(text=self.profile_status())
            self.refresh()

        def project_settings(self):
            return ProjectSettings(self.palette, self.stack, self.current_budget(),
                                   self.planner.detail_marks, self.follow_edges.get(), self.print_size,
                                   self.planner.artwork_edits)

        def confirm_replace(self):
            if self.planner is None or self.project_settings() == self.saved_settings:
                return True
            answer = messagebox.askyesnocancel("Unsaved project", "Save your changes before leaving this project?",
                                               parent=self.root)
            return self.save_project() if answer else answer is False

        def close(self):
            if not self.active and self.confirm_replace():
                self.root.destroy()

        def open_project(self):
            if self.active:
                return
            selected = filedialog.askopenfilename(title="Open project",
                                                   filetypes=[("Filament Budget projects", "*.filamentbudget")])
            if not selected:
                return
            path = Path(selected)
            same_project = self.project_path is not None and path.resolve() == self.project_path.resolve()
            if same_project and not self.confirm_replace():
                return
            try:
                name, data, settings = load_project(path)
                planner = BudgetPlanner(Path(name), settings.palette, settings.stack, image_bytes=data,
                                        print_size=settings.print_size, artwork_edits=settings.artwork_edits)
                if settings.marks:
                    planner.set_detail_marks(planner.source_image(size=640), settings.marks)
                if settings.budget >= planner.minimum_changes:
                    planner.preview(planner.choose(settings.budget))
            except (RuntimeError, *APP_ERRORS) as error:
                messagebox.showerror("Could not open project", str(error), parent=self.root)
                return
            if not same_project and not self.confirm_replace():
                return
            self.project_path = path
            self.stack, self.palette = settings.stack, settings.palette
            self.print_size = settings.print_size
            available = {f.slot: f for f in self.available_filaments}
            available.update({f.slot: f for f in self.palette.filaments})
            self.available_filaments = tuple(available.values())
            self.follow_edges.set(settings.follow_edges)
            self.planner = None
            self.budget_text.set(str(settings.budget))
            self.install_planner(planner, None)
            self.saved_settings = self.project_settings()

        def save_project(self, *, save_as=False):
            if self.active or self.planner is None:
                return False
            settings = self.project_settings()
            if settings.budget is None:
                messagebox.showerror("Could not save project", "Enter a valid filament-change limit.", parent=self.root)
                return False
            path = self.project_path
            if path is None or save_as:
                selected = filedialog.asksaveasfilename(
                    title="Save project", defaultextension=".filamentbudget",
                    initialfile=(path or self.planner.path).stem + ".filamentbudget",
                    filetypes=[("Filament Budget projects", "*.filamentbudget")])
                if not selected:
                    return False
                path = Path(selected)
            try:
                validate_destination(path, (self.source, self.profile))
                save_project(path, self.planner.path.name, self.planner.image_bytes, settings)
            except APP_ERRORS as error:
                messagebox.showerror("Could not save project", str(error), parent=self.root)
                return False
            self.project_path, self.saved_settings = path, settings
            self.status.configure(text=f"Saved {path.name}")
            return True

        def compatible_profile(self):
            if standalone:
                return True
            width, depth = self.footprint()
            key = self.profile, self.palette.slots, width, depth
            if self.profile_check is None or self.profile_check[0] != key:
                try:
                    load_profile(self.profile, self.palette.slots, width=width, depth=depth)
                except APP_ERRORS:
                    self.profile_check = (key, False)
                else:
                    self.profile_check = (key, True)
            return self.profile_check[1]

        def draw(self, widget, image):
            photo = ImageTk.PhotoImage(image.resize(fitted_image_size(image.size, 320), Image.Resampling.NEAREST))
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
            if budget == self.last_budget:
                return
            self.last_budget = budget
            self.invalidate_artwork()
            self.settled_plan = None
            if self.planner is not None and self.planner.custom is not None and budget is not None and budget >= self.planner.minimum_changes:
                self.update_ready()
                if self.refresh_id is not None:
                    self.root.after_cancel(self.refresh_id)
                self.refresh_id = self.root.after(140, self.refresh)
            else:
                self.refresh()

        def update_ready(self):
            budget = self.current_budget()
            has_image = self.planner is not None and not self.active
            has_profile = self.compatible_profile()
            planned = has_image and budget is not None and self.settled_plan is not None
            ready = planned and has_profile
            self.details_button.configure(state="normal" if has_image else "disabled")
            self.view_button.configure(state="normal" if planned else "disabled")
            self.artwork_button.configure(state="normal" if planned else "disabled")
            for button in self.export_buttons:
                button.configure(state="normal" if ready else "disabled")
            if planned and not has_profile:
                self.status.configure(text="Choose a printer profile that supports the selected filament slots.")
            can_test = ready and self.planner.has_protected_top(self.settled_plan)
            self.test_button.configure(state="normal" if can_test else "disabled")

        def protection_summary(self, plan):
            if self.planner.has_protected_top(plan):
                return "  ·  Protected details" if self.planner.detail_marks else "  ·  Protected bolt and title"
            if self.planner.details:
                return "  ·  Face needs two contrasting colors within the swap limit"
            return ""

        def refresh(self):
            if self.refresh_id is not None:
                self.root.after_cancel(self.refresh_id)
                self.refresh_id = None
            budget = self.current_budget()
            self.settled_plan = None
            if self.planner is not None and budget is not None and not self.active:
                if self.planner.custom is not None:
                    self.slider.configure(to=max(24, budget, self.planner.max_estimate))
                if budget < self.planner.minimum_changes:
                    self.preview.configure(image="")
                    self.summary.configure(text=f"Layer settings require at least {self.planner.minimum_changes} filament changes.")
                else:
                    self.settled_plan = plan = self.planner.choose(budget)
                    self.draw(self.preview, self.planner.preview(plan))
                    self.show_plan(plan, plan.changes, "estimated")
            self.update_ready()

        def show_plan(self, plan, changes, label):
            backing = f"{self.planner.backing_name(plan)} backing  ·  " if self.planner.custom is None else ""
            width, depth = self.footprint()
            self.summary.configure(text=f"{backing}{changes} {label} changes  ·  {self.stack.total} layers"
                                        f"  ·  {width:g} × {depth:g} mm{self.protection_summary(plan)}")

        def footprint(self):
            return self.print_size.footprint(self.planner.source_size if self.planner is not None else (1, 1))

        def edit_artwork(self):
            if self.active or self.settled_plan is None:
                return
            from artwork_editor import ArtworkEditor

            def apply(planner):
                if planner is not self.planner:
                    self.planner = planner
                    self.invalidate_artwork()
                    self.refresh()

            ArtworkEditor(self.root, self.planner, self.current_budget(), apply)

        def edit_print_size(self):
            from print_size_editor import edit_print_size

            def apply(size):
                if self.planner is not None:
                    self.planner.set_print_size(size)
                self.print_size = size
                self.invalidate_artwork()
                self.refresh()

            image_size = self.planner.source_size if self.planner is not None else (1, 1)
            edit_print_size(self.root, self.print_size, apply, image_size=image_size)

        def invalidate_artwork(self):
            self.prepared = None
            if self.viewer is not None:
                if self.viewer.window.winfo_exists():
                    self.viewer.window.destroy()
                self.viewer = None

        def open_viewer(self, artwork, *, preparing=False):
            from layer_viewer import LayerViewer

            if self.viewer is not None and self.viewer.window.winfo_exists():
                self.viewer.window.lift()
            else:
                self.viewer = LayerViewer(self.root, artwork, self.palette, preparing=preparing)

        def view_layers(self):
            if self.active or self.settled_plan is None:
                return
            if self.prepared is not None:
                self.open_viewer(self.prepared)
                return
            self.active = True
            self.set_controls("disabled")
            self.status.configure(text="Preparing layer preview…")
            planner, plan, edges = self.planner, self.settled_plan, self.follow_edges.get()

            def worker():
                try:
                    artwork = prepare_artwork(planner, plan, follow_edges=edges,
                                              on_grid=lambda grid: self.messages.put(("layer_grid", grid)))
                    self.messages.put(("layers", artwork))
                except (AssertionError, RuntimeError, *APP_ERRORS) as error:
                    self.messages.put(("preview_error", str(error) or "The layer geometry could not be prepared."))

            Thread(target=worker, name="filament-budget-preview", daemon=True).start()

        def open_editor(self, handler, **options):
            from detail_editor import edit_selection

            try:
                if self.detail_source is None:
                    self.detail_source = self.planner.source_image(size=640)
                edit_selection(self.root, self.detail_source, handler, **options)
            except APP_ERRORS as error:
                messagebox.showerror("Could not open editor", str(error))

        def edit_details(self):
            def apply(marks):
                self.planner.set_detail_marks(self.detail_source, marks)
                self.invalidate_artwork()
                self.refresh()

            self.open_editor(apply, marks=self.planner.detail_marks, allow_line=not standalone)

        def edit_test(self):
            def apply(bounds):
                validate_test_crop(self.planner, bounds)
                self.export(test_crop=bounds)

            self.open_editor(apply, crop=True, initial_crop=ALBUM_TEST_CROP if self.planner.cover else None)

        def export_project(self):
            if self.active or self.settled_plan is None:
                return
            selected = filedialog.askopenfilename(
                title="Choose a Bambu Studio or OrcaSlicer project template",
                filetypes=[("Slicer projects", "*.3mf")], parent=self.root)
            if selected:
                self.export(project_template=Path(selected))

        def export(self, *, test_crop=None, project_template=None, printer=None):
            budget = self.current_budget()
            if budget is None or self.settled_plan is None or self.active:
                return
            if printer is not None:
                try:
                    width, depth = self.footprint()
                    load_profile(project_template, self.palette.slots, width=width, depth=depth)
                except APP_ERRORS as error:
                    messagebox.showerror(f"Cannot export for {printer}", str(error), parent=self.root)
                    return
            suffix = "comparison-test" if test_crop is not None else f"{budget}-swaps"
            if printer is not None:
                suffix = f"{suffix}-{printer}"
            selected = filedialog.asksaveasfilename(
                title="Save 3MF", defaultextension=".3mf", filetypes=[("3MF files", "*.3mf")],
                initialfile=f"{self.planner.path.stem}-{suffix}.3mf",
            )
            if not selected:
                return
            path = Path(selected)
            try:
                validate_destination(path, (self.source, self.profile, self.project_path, project_template))
            except ValueError as error:
                messagebox.showerror("Cannot save 3MF", str(error))
                return

            self.active = True
            self.set_controls("disabled")
            self.status.configure(text="Preparing the print…")
            planner, profile, slicer = self.planner, self.profile, self.slicer
            follow_edges = self.follow_edges.get()
            prepared = self.prepared

            def worker():
                try:
                    saved = []
                    options = {"project_template": project_template} if standalone else {}
                    result = export_artwork(
                        planner, budget, path, profile, slicer,
                        standalone=standalone,
                        progress=lambda message: self.messages.put(("progress", message)),
                        test_crop=test_crop, follow_edges=follow_edges, prepared=prepared, on_saved=saved.append, **options,
                    )
                    self.messages.put(("test" if test_crop is not None else "done", (path, result, saved[0])))
                except (AssertionError, RuntimeError, *APP_ERRORS) as error:
                    self.messages.put(("error", str(error) or "The print geometry could not be verified."))

            Thread(target=worker, name="filament-budget-export").start()

        def set_controls(self, state):
            for control in (self.open_button, self.profile_button, self.filaments_button, self.slider, self.entry,
                            *self.export_buttons, self.edges_button, self.layer_button, self.size_button):
                control.configure(state=state)
            self.update_ready()

        def check_export(self):
            try:
                while True:
                    kind, value = self.messages.get_nowait()
                    if kind == "progress":
                        self.status.configure(text=value)
                        continue
                    if kind == "layer_grid":
                        self.open_viewer(value, preparing=True)
                        continue
                    self.active = False
                    self.set_controls("normal")
                    if kind in ("error", "preview_error"):
                        title = "Could not export 3MF" if kind == "error" else "Could not preview layers"
                        self.status.configure(text=title)
                        if kind == "preview_error" and self.viewer is not None and self.viewer.window.winfo_exists():
                            self.viewer.status.configure(text="Grid preview · print outlines unavailable")
                        messagebox.showerror(title, value)
                        continue
                    if kind == "layers":
                        self.prepared = value
                        self.status.configure(text=self.profile_status())
                        if self.viewer is not None and self.viewer.window.winfo_exists():
                            self.viewer.set_artwork(value)
                        continue
                    path, (plan, image, _, changes), artwork = value
                    if kind == "test":
                        self.status.configure(text=f"Saved {path.name}  ·  {changes} {count_label} changes  ·  Original on right in bed view")
                        continue
                    self.draw(self.preview, image)
                    self.prepared = artwork
                    if self.viewer is not None and self.viewer.window.winfo_exists():
                        self.viewer.set_artwork(artwork)
                    self.show_plan(plan, changes, count_label)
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
    template = getattr(args, "project_template", None)
    options = {"project_template": template} if standalone else {}
    if args.output:
        sources = (args.image, args.profile, args.preview, template)
        validate_destination(args.output, sources)
    if args.preview:
        validate_destination(args.preview, (args.image, args.profile, template))
    if args.output:
        plan, image, layers, changes = export_artwork(
            planner, args.max_swaps, args.output, args.profile, getattr(args, "slicer", None),
            standalone=standalone, progress=progress,
            test_crop=args.test_crop, follow_edges=not args.grid_edges, **options,
        )
        count_label = "estimated" if standalone else "verified"
        layer_label = "planned layers" if standalone else "layers"
        print(f"Saved {args.output} with {changes} {count_label} changes across {layers} {layer_label}.")
    else:
        image = planner.preview(plan)
        print(f"{planner.backing_name(plan)} backing, {plan.changes} estimated changes.")
    if args.preview:
        image.resize(fitted_image_size(image.size, 640), Image.Resampling.NEAREST).save(args.preview, format="PNG")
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
    if standalone:
        parser.add_argument("--project-template", type=Path, help="save printer settings from a slicer project in the exported 3MF")
    else:
        parser.add_argument("--slicer", default=default_slicer(), help="path to the OrcaSlicer executable")
    parser.add_argument("--slots", type=int, nargs="+", metavar="SLOT",
                        help=f"choose 1 to {MAX_FILAMENTS} slots from the printer project")
    args = parser.parse_args()
    if getattr(args, "project_template", None) and not args.output:
        parser.error("--project-template requires --output")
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
