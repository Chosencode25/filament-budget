"""Edit the active filament slots and inspect their layer combinations."""

from math import ceil, sqrt
import tkinter as tk
from tkinter import colorchooser, ttk

from filament_palette import MAX_FILAMENTS, Filament, FilamentPalette, generate_map, layer_recipes
from print_dimensions import FIRST_LAYER_MM, LAYER_MM


def edit_palette(parent, initial, available, apply, *, allow_custom_slots=False, planner=None, budget=None):
    window = tk.Toplevel(parent)
    window.title("Filaments and color map")
    window.transient(parent)
    panel = ttk.Frame(window, padding=14)
    panel.pack(fill="both", expand=True)
    options = {filament.slot: filament for filament in available}
    options.update({filament.slot: filament for filament in initial.filaments})
    if allow_custom_slots:
        starter_colors = ("#FFFFFF", "#222222", "#2456B5", "#762CAF", "#E63C32",
                          "#EC9727", "#F2D650", "#428C53", "#1899A9")
        for slot, color in enumerate(starter_colors, start=1):
            if slot not in options and len(options) < MAX_FILAMENTS:
                options[slot] = Filament(slot, f"Filament {slot}", color)
    row_filaments = sorted(initial.filaments, key=lambda f: f.slot)
    active_slots = set(initial.slots)
    row_filaments.extend(options[slot] for slot in sorted(options) if slot not in active_slots)
    maximum = min(MAX_FILAMENTS, len(row_filaments))
    count = tk.IntVar(window, value=len(initial.filaments))
    previous_count = count.get()
    rows, row_widgets, previews, grids, labels = [], [], [], [], []
    status = tk.StringVar(window)
    recipe = tk.StringVar(window, value="Point at a swatch to see its layer order.")
    visible_palette = None
    redraw_id = None
    map_size = 192
    columns, cell = 8, 24
    recipes = None
    measured = initial if initial.measurements else None

    selection = ttk.Frame(panel)
    selection.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
    ttk.Label(selection, text="Number of colors").pack(side="left", padx=(0, 8))
    count_selector = ttk.Combobox(selection, values=tuple(range(1, maximum + 1)),
                                  textvariable=count, width=4, state="readonly")
    count_selector.pack(side="left")
    if maximum < MAX_FILAMENTS:
        ttk.Label(selection, text="Available slots in the printer profile").pack(side="left", padx=(8, 0))

    table = ttk.Frame(panel)
    table.grid(row=1, column=0, columnspan=2, sticky="ew")
    table.columnconfigure(1, weight=1)
    for column, header in enumerate(("Slicer slot", "Filament name", "Solid color", "Show-through %")):
        ttk.Label(table, text=header).grid(row=0, column=column, padx=5, sticky="w")

    def selected_filaments():
        active = rows[:count.get()]
        try:
            amounts = [float(amount.get()) for _, _, _, amount in active]
        except ValueError as error:
            raise ValueError("Enter a show-through percentage for each filament.") from error
        return tuple(Filament(int(slot.get()), name.get().strip(), color.get(), amount)
                     for (slot, name, color, _), amount in zip(active, amounts, strict=True))

    def current_palette():
        filaments = selected_filaments()
        if measured and set(filaments) == set(measured.filaments) and len(filaments) == 4:
            return measured
        if len(filaments) == len(initial.filaments) and set(filaments) == set(initial.filaments):
            return initial
        by_slot = {f.slot: f for f in filaments}
        if initial.calibrated and len(by_slot) == len(filaments) and by_slot.keys() == set(initial.slots):
            ordered = tuple(by_slot[slot] for slot in initial.slots)
            if all((chosen.color.upper(), chosen.show_through) == (old.color.upper(), old.show_through)
                   for chosen, old in zip(ordered, initial.filaments, strict=True)):
                return FilamentPalette(ordered, calibrated=True)
        return FilamentPalette.custom(filaments)

    def review_palette(*, automatic=False):
        def accept(profile):
            nonlocal measured
            if profile.measurements:
                measured = profile
            by_slot = {f.slot: f for f in profile.filaments}
            size = len(profile.slots)
            for (slot, name, color, amount), preview in zip(rows[:size], previews[:size], strict=True):
                filament = by_slot[int(slot.get())]
                name.set(filament.name)
                color.set(filament.color)
                amount.set(str(filament.show_through))
                preview.configure(background=filament.color)

        try:
            palette = current_palette()
        except ValueError as error:
            status.set(str(error))
            return
        if automatic:
            from selection_editor import edit_selection

            edit_selection(window, palette, planner, budget, accept)
        else:
            from calibration_editor import edit_calibration

            edit_calibration(window, palette, accept, planner=planner, budget=budget)

    calibration = ttk.Button(selection, text="Calibrate filaments…", command=review_palette)
    calibration.pack(side="left", padx=8)
    ttk.Button(selection, text="Auto-select…", command=lambda: review_palette(automatic=True)).pack(side="left")

    def update_map():
        nonlocal redraw_id, visible_palette, columns, cell, recipes
        redraw_id = None
        for canvas in grids:
            canvas.delete("swatch")
        recipe.set("Point at a swatch to see its layer order.")
        try:
            visible_palette = current_palette()
        except ValueError as error:
            visible_palette = None
            status.set(str(error) or "Check the filament settings.")
            use_button.configure(state="disabled")
            return
        swatches = generate_map(visible_palette)
        size = len(visible_palette.filaments)
        area = size ** 3
        recipes = layer_recipes(size)
        columns = ceil(sqrt(area))
        cell = map_size // columns
        for backing, (canvas, label) in enumerate(zip(grids, labels, strict=True)):
            if backing == 1 and size == 1:
                canvas.grid_remove()
                label.grid_remove()
                continue
            canvas.grid()
            label.grid()
            material = 0 if backing == 0 else size - 1
            label.configure(text=f"{visible_palette.names[material]} backing")
            for index, color in enumerate(swatches[backing * area:(backing + 1) * area]):
                row, column = divmod(index, columns)
                x, y = column * cell, row * cell
                fill = "#" + bytes(color).hex()
                canvas.create_rectangle(x, y, x + cell, y + cell, fill=fill, outline="", tags="swatch")
        status.set("Original swatch calibration, adjusted for the thicker artwork face."
                   if visible_palette.calibrated else "Estimated from solid colors and show-through")
        if visible_palette.measurements:
            status.set("128 measured colors · Editing colors or percentages clears calibration.")
        use_button.configure(state="normal")

    def schedule(*_):
        nonlocal redraw_id
        if redraw_id is not None:
            window.after_cancel(redraw_id)
        redraw_id = window.after(80, update_map)

    def choose_color(color, preview):
        chosen = colorchooser.askcolor(color.get(), parent=window)[1]
        if chosen:
            color.set(chosen.upper())
            preview.configure(background=color.get())

    def change_slot(values, preview):
        slot, name, color, amount = values
        source = options[int(slot.get())]
        name.set(source.name)
        color.set(source.color)
        amount.set(str(source.show_through))
        preview.configure(background=source.color)

    def change_count(_event=None):
        nonlocal previous_count
        visible = count.get()
        calibration.configure(state="normal" if visible == 4 else "disabled")
        used = {int(slot.get()) for slot, _, _, _ in rows[:previous_count]}
        for index, widgets in enumerate(row_widgets):
            if index < visible:
                slot = rows[index][0]
                if index >= previous_count:
                    if int(slot.get()) in used:
                        replacement = next(candidate for candidate in sorted(options) if candidate not in used)
                        slot.set(str(replacement))
                        change_slot(rows[index], previews[index])
                    used.add(int(slot.get()))
                for widget in widgets:
                    widget.grid()
            else:
                for widget in widgets:
                    widget.grid_remove()
        previous_count = visible
        schedule()

    def hover(event, backing):
        if visible_palette is None:
            return
        column, row = event.x // cell, event.y // cell
        area = len(visible_palette.filaments) ** 3
        index = row * columns + column
        if 0 <= column < columns and 0 <= index < area:
            _, bottom, middle, top = recipes[backing * area + index]
            names = visible_palette.names
            recipe.set(f"Face {names[top]}  ·  Middle {names[middle]}  ·  Inner {names[bottom]}")

    def finish(*, non_shading=False):
        if non_shading:
            for _, _, _, amount in rows[:count.get()]:
                amount.set("0")
        try:
            apply(current_palette(), non_shading=non_shading)
        except ValueError as error:
            status.set(str(error))
            return
        close()

    def close():
        if redraw_id is not None:
            window.after_cancel(redraw_id)
        window.destroy()

    for row, filament in enumerate(row_filaments[:maximum], 1):
        values = (tk.StringVar(window, value=str(filament.slot)), tk.StringVar(window, value=filament.name),
                  tk.StringVar(window, value=filament.color), tk.StringVar(window, value=str(filament.show_through)))
        slot, name, color, amount = values
        rows.append(values)
        selector = ttk.Combobox(table, values=sorted(options), textvariable=slot, state="readonly", width=5)
        selector.grid(row=row, column=0, padx=5, pady=3, sticky="w")
        name_entry = ttk.Entry(table, width=20, textvariable=name)
        name_entry.grid(row=row, column=1, padx=5, sticky="ew")
        color_group = ttk.Frame(table)
        color_group.grid(row=row, column=2, padx=5, sticky="w")
        preview = tk.Canvas(color_group, width=16, height=16, highlightthickness=0, background=filament.color)
        preview.pack(side="left", padx=(0, 3))
        ttk.Button(color_group, text="Choose…", command=lambda c=color, p=preview: choose_color(c, p)).pack(side="left")
        selector.bind("<<ComboboxSelected>>", lambda event, v=values, p=preview: change_slot(v, p))
        amount_entry = ttk.Spinbox(table, from_=0, to=100, increment=1, width=6, textvariable=amount)
        amount_entry.grid(row=row, column=3, padx=5)
        row_widgets.append((selector, name_entry, color_group, amount_entry))
        previews.append(preview)
        for variable in values:
            variable.trace_add("write", schedule)

    ttk.Label(panel, text=f"Show-through applies to a {LAYER_MM:.2f} mm layer. The map accounts for the {FIRST_LAYER_MM:.2f} mm artwork face.",
              wraplength=450).grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 10))
    for index in range(2):
        label = ttk.Label(panel)
        label.grid(row=3, column=index, pady=(0, 4))
        canvas = tk.Canvas(panel, width=map_size, height=map_size, highlightthickness=0)
        canvas.grid(row=4, column=index, padx=8)
        canvas.bind("<Motion>", lambda event, backing=index: hover(event, backing))
        labels.append(label)
        grids.append(canvas)
    ttk.Label(panel, textvariable=recipe, wraplength=440).grid(row=5, column=0, columnspan=2, sticky="w", pady=8)
    ttk.Label(panel, textvariable=status, wraplength=270).grid(row=6, column=0, sticky="w")
    controls = ttk.Frame(panel)
    controls.grid(row=6, column=1, sticky="e")
    ttk.Button(controls, text="Cancel", command=close).pack(side="left")
    ttk.Button(controls, text="Non-shading mode", command=lambda: finish(non_shading=True)).pack(side="left", padx=(6, 0))
    use_button = ttk.Button(controls, text="Use these filaments", command=finish)
    use_button.pack(side="left", padx=(6, 0))
    count_selector.bind("<<ComboboxSelected>>", change_count)
    change_count()
    window.protocol("WM_DELETE_WINDOW", close)
    window.bind("<Escape>", lambda event: close())
    window.grab_set()
