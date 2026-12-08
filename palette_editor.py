"""Edit a four-slot filament set and inspect its 128 ordered combinations."""

import tkinter as tk
from tkinter import colorchooser, ttk

from filament_palette import Filament, FilamentPalette, RECIPES, generate_map
from print_dimensions import FIRST_LAYER_MM, LAYER_MM


def edit_palette(parent, initial, available, apply):
    window = tk.Toplevel(parent)
    window.title("Filaments and color map")
    window.transient(parent)
    panel = ttk.Frame(window, padding=14)
    panel.pack(fill="both", expand=True)
    options = {filament.slot: filament for filament in available}
    options.update({filament.slot: filament for filament in initial.filaments})
    rows, grids, labels = [], [], []
    status = tk.StringVar(window)
    recipe = tk.StringVar(window, value="Point at a swatch to see its layer order.")
    visible_palette = None
    redraw_id = None
    cell = 24

    table = ttk.Frame(panel)
    table.grid(row=0, column=0, columnspan=2, sticky="ew")
    table.columnconfigure(1, weight=1)
    for column, header in enumerate(("Slicer slot", "Filament name", "Solid color", "Show-through %")):
        ttk.Label(table, text=header).grid(row=0, column=column, padx=5, sticky="w")

    def selected_filaments():
        try:
            amounts = [float(amount.get()) for _, _, _, amount in rows]
        except ValueError as error:
            raise ValueError("Enter a show-through percentage for each filament.") from error
        return tuple(Filament(int(slot.get()), name.get().strip(), color.get(), amount)
                     for (slot, name, color, _), amount in zip(rows, amounts, strict=True))

    def current_palette():
        filaments = selected_filaments()
        if set(filaments) == set(initial.filaments):
            return initial
        by_slot = {f.slot: f for f in filaments}
        if initial.calibrated and by_slot.keys() == set(initial.slots):
            ordered = tuple(by_slot[slot] for slot in initial.slots)
            if all((chosen.color.upper(), chosen.show_through) == (old.color.upper(), old.show_through)
                   for chosen, old in zip(ordered, initial.filaments, strict=True)):
                return FilamentPalette(ordered, calibrated=True)
        return FilamentPalette.custom(filaments)

    def update_map():
        nonlocal redraw_id, visible_palette
        redraw_id = None
        try:
            visible_palette = current_palette()
        except ValueError as error:
            visible_palette = None
            status.set(str(error) if str(error) else "Check the four slot settings.")
            use_button.configure(state="disabled")
            return
        swatches = generate_map(visible_palette)
        for backing, (canvas, label) in enumerate(zip(grids, labels, strict=True)):
            label.configure(text=f"{visible_palette.names[backing * 3]} backing")
            canvas.delete("swatch")
            for index, color in enumerate(swatches[backing * 64:(backing + 1) * 64]):
                row, column = divmod(index, 8)
                x, y = column * cell, row * cell
                fill = "#" + bytes(color).hex()
                canvas.create_rectangle(x, y, x + cell, y + cell, fill=fill, outline="", tags="swatch")
        status.set("Original swatch calibration, adjusted for the thicker artwork face."
                   if visible_palette.calibrated else "Estimated from solid colors and show-through")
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

    def hover(event, backing):
        if visible_palette is None:
            return
        column, row = event.x // cell, event.y // cell
        if 0 <= column < 8 and 0 <= row < 8:
            _, bottom, middle, top = RECIPES[backing * 64 + row * 8 + column]
            names = visible_palette.names
            recipe.set(f"Face {names[top]}  ·  Middle {names[middle]}  ·  Inner {names[bottom]}")

    def finish():
        try:
            apply(current_palette())
        except ValueError as error:
            status.set(str(error))
            return
        close()

    def close():
        if redraw_id is not None:
            window.after_cancel(redraw_id)
        window.destroy()

    for row, filament in enumerate(sorted(initial.filaments, key=lambda f: f.slot), 1):
        values = (tk.StringVar(window, value=str(filament.slot)), tk.StringVar(window, value=filament.name),
                  tk.StringVar(window, value=filament.color), tk.StringVar(window, value=str(filament.show_through)))
        slot, name, color, amount = values
        rows.append(values)
        selector = ttk.Combobox(table, values=sorted(options), textvariable=slot, state="readonly", width=5)
        selector.grid(row=row, column=0, padx=5, pady=3, sticky="w")
        ttk.Entry(table, width=20, textvariable=name).grid(row=row, column=1, padx=5, sticky="ew")
        color_group = ttk.Frame(table)
        color_group.grid(row=row, column=2, padx=5, sticky="w")
        preview = tk.Canvas(color_group, width=16, height=16, highlightthickness=0, background=filament.color)
        preview.pack(side="left", padx=(0, 3))
        ttk.Button(color_group, text="Choose…", command=lambda c=color, p=preview: choose_color(c, p)).pack(side="left")
        selector.bind("<<ComboboxSelected>>", lambda event, v=values, p=preview: change_slot(v, p))
        ttk.Spinbox(table, from_=0, to=100, increment=1, width=6, textvariable=amount).grid(row=row, column=3, padx=5)
        for variable in values:
            variable.trace_add("write", schedule)

    ttk.Label(panel, text=f"Show-through applies to a {LAYER_MM:.2f} mm layer. The map accounts for the {FIRST_LAYER_MM:.2f} mm artwork face.",
              wraplength=450).grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 10))
    for index in range(2):
        label = ttk.Label(panel)
        label.grid(row=2, column=index, pady=(0, 4))
        canvas = tk.Canvas(panel, width=8 * cell, height=8 * cell, highlightthickness=0)
        canvas.grid(row=3, column=index, padx=8)
        canvas.bind("<Motion>", lambda event, backing=index: hover(event, backing))
        labels.append(label)
        grids.append(canvas)
    ttk.Label(panel, textvariable=recipe, wraplength=440).grid(row=4, column=0, columnspan=2, sticky="w", pady=8)
    ttk.Label(panel, textvariable=status, wraplength=270).grid(row=5, column=0, sticky="w")
    controls = ttk.Frame(panel)
    controls.grid(row=5, column=1, sticky="e")
    ttk.Button(controls, text="Cancel", command=close).pack(side="left")
    use_button = ttk.Button(controls, text="Use these filaments", command=finish)
    use_button.pack(side="left", padx=(6, 0))
    update_map()
    window.protocol("WM_DELETE_WINDOW", close)
    window.bind("<Escape>", lambda event: close())
    window.grab_set()
