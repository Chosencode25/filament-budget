"""Edit print-layer counts and filament rules."""

import tkinter as tk
from tkinter import ttk

from layer_stack import DEFAULT_ARTWORK_COLORS, MAX_ARTWORK_LAYERS, MAX_LAYERS, UNLIMITED_COLORS, LayerRule, LayerStack
from print_dimensions import layer_heights


def edit_layers(parent, initial, palette, apply):
    window = tk.Toplevel(parent)
    window.title("Layer settings")
    window.transient(parent)
    panel = ttk.Frame(window, padding=14)
    panel.pack(fill="both", expand=True)
    panel.columnconfigure(0, weight=1)
    window.minsize(470, 475)
    rules = dict(initial.overrides)
    total = tk.StringVar(window, str(initial.total))
    artwork = tk.StringVar(window, str(initial.artwork))
    multicolor = tk.StringVar(window, str(initial.multicolor_limit))
    thickness = tk.StringVar(window)
    status = tk.StringVar(window)
    mode = tk.StringVar(window, "Auto")
    maximum = tk.StringVar(window, "4")
    slots = sorted(palette.filaments, key=lambda filament: filament.slot)
    slot_labels = {f.slot: f"{f.slot} · {f.name}" for f in slots}
    slot_by_label = {label: slot for slot, label in slot_labels.items()}
    lock = tk.StringVar(window, slot_labels[slots[0].slot])
    allowed = {f.slot: tk.BooleanVar(window) for f in slots}
    current = None
    visible = 0

    header = ttk.Frame(panel)
    header.grid(row=0, column=0, sticky="ew")
    for row, (label, value, low, high) in enumerate((
        ("Total layers", total, 1, MAX_LAYERS),
        ("Artwork layers", artwork, 1, MAX_ARTWORK_LAYERS),
        ("Maximum multicolor layers", multicolor, 0, MAX_LAYERS),
    )):
        ttk.Label(header, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=2)
        spin = ttk.Spinbox(header, from_=low, to=high, width=5, textvariable=value)
        spin.grid(row=row, column=1, sticky="w")
        if value is artwork:
            artwork_control = spin
        elif value is multicolor:
            multicolor_control = spin
    ttk.Label(header, textvariable=thickness).grid(row=0, column=2, padx=12, sticky="w")

    table = ttk.Frame(panel)
    table.grid(row=1, column=0, sticky="nsew", pady=(10, 8))
    panel.rowconfigure(1, weight=1)
    table.columnconfigure(0, weight=1)
    table.rowconfigure(0, weight=1)
    tree = ttk.Treeview(table, columns=("layer", "type", "limit", "slots"), show="headings", selectmode="browse", height=7)
    for name, text, width in (("layer", "Layer", 52), ("type", "Type", 86),
                              ("limit", "Max colors", 84), ("slots", "Allowed slots", 178)):
        tree.heading(name, text=text)
        tree.column(name, width=width, stretch=name == "slots", anchor="w")
    tree.grid(row=0, column=0, sticky="nsew")
    scroll = ttk.Scrollbar(table, command=tree.yview)
    scroll.grid(row=0, column=1, sticky="ns")
    tree.configure(yscrollcommand=scroll.set)

    editor = ttk.LabelFrame(panel, padding=8, text="Layer 1")
    editor.grid(row=2, column=0, sticky="ew")
    mode_control = ttk.Combobox(editor, values=("Auto", "Allowed colors", "Lock one filament"),
                                textvariable=mode, state="readonly", width=18)
    mode_control.grid(row=0, column=0, padx=(0, 10), sticky="w")
    slot_controls = ttk.Frame(editor)
    slot_controls.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(6, 0))
    for index, filament in enumerate(slots):
        ttk.Checkbutton(slot_controls, text=slot_labels[filament.slot], variable=allowed[filament.slot]).grid(
            row=index // 3, column=index % 3, padx=(0, 8), sticky="w")
    maximum_label = ttk.Label(editor, text="Max colors")
    maximum_label.grid(row=0, column=1, padx=(0, 4), sticky="w")
    maximum_control = ttk.Combobox(editor, values=(*range(1, len(slots) + 1), "Unlimited"),
                                   width=11, textvariable=maximum, state="readonly")
    maximum_control.grid(row=0, column=2, sticky="w")
    lock_control = ttk.Combobox(editor, values=tuple(slot_by_label), textvariable=lock, state="readonly", width=24)
    lock_control.grid(row=0, column=1, columnspan=2, sticky="w")

    ttk.Label(panel, textvariable=status, wraplength=430).grid(row=3, column=0, sticky="w", pady=(6, 0))
    buttons = ttk.Frame(panel)
    buttons.grid(row=4, column=0, sticky="e", pady=(6, 0))
    ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side="left", padx=(0, 6))

    def default_limit(number):
        return DEFAULT_ARTWORK_COLORS if number <= int(artwork.get()) else 2

    def limit_label(rule, number):
        if rule.maximum == UNLIMITED_COLORS:
            return "Unlimited"
        return rule.maximum if rule.maximum is not None else default_limit(number)

    def update_editor():
        for widget in (maximum_label, maximum_control, slot_controls, lock_control):
            widget.grid_remove()
        if mode.get() == "Allowed colors":
            for widget in (maximum_label, maximum_control, slot_controls):
                widget.grid()
        elif mode.get() == "Lock one filament":
            lock_control.grid()

    def store_row():
        if current is None:
            return
        if mode.get() == "Lock one filament":
            rules[current] = LayerRule((slot_by_label[lock.get()],), 1)
        elif mode.get() == "Allowed colors":
            selected = tuple(slot for slot, enabled in allowed.items() if enabled.get())
            if not selected:
                raise ValueError(f"Select at least one allowed filament for layer {current}.")
            try:
                limit = UNLIMITED_COLORS if maximum.get() == "Unlimited" else int(maximum.get())
            except ValueError as error:
                raise ValueError(f"Choose a color limit or Unlimited for layer {current}.") from error
            rules[current] = LayerRule(selected, limit)
        else:
            rules.pop(current, None)

    def show_row(number):
        nonlocal current
        current = number
        editor.configure(text=f"Layer {number}")
        rule = rules.get(number, LayerRule())
        locked = len(rule.slots) == 1 and rule.maximum == 1
        mode.set("Lock one filament" if locked else "Allowed colors" if rule.slots or rule.maximum is not None else "Auto")
        lock.set(slot_labels[(rule.slots or (slots[0].slot,))[0]])
        maximum.set(str(limit_label(rule, number)))
        for slot, enabled in allowed.items():
            enabled.set(not rule.slots or slot in rule.slots)
        update_editor()

    def row_values(number):
        rule = rules.get(number, LayerRule())
        label = ", ".join(map(str, rule.slots)) if rule.slots else "Auto"
        if len(rule.slots) == 1 and rule.maximum == 1:
            label += " (locked)"
        return number, "Artwork" if number <= int(artwork.get()) else "Backing", limit_label(rule, number), label

    def select_row(_event=None):
        selected = tree.selection()
        if not selected or int(selected[0]) == current:
            return
        try:
            store_row()
        except ValueError as error:
            status.set(str(error))
            if tree.exists(str(current)):
                tree.selection_set(str(current))
            return
        if current is not None and tree.exists(str(current)):
            tree.item(str(current), values=row_values(current))
        show_row(int(selected[0]))
        status.set("")

    def counts_changed(*_):
        nonlocal visible
        try:
            count = int(total.get())
            art = int(artwork.get())
            limit = int(multicolor.get())
        except ValueError:
            return
        if not 1 <= count <= MAX_LAYERS or art < 1 or limit < 0:
            return
        if total_changed.get() != count:
            previous = total_changed.get()
            total_changed.set(count)
            if limit == previous or limit > count:
                multicolor.set(str(count))
            if art > count:
                artwork.set(str(count))
            art = int(artwork.get())
        thickness.set(f"{layer_heights(count)[-1]:.2f} mm thick")
        artwork_control.configure(to=min(MAX_ARTWORK_LAYERS, count))
        multicolor_control.configure(to=count)
        for number in range(count + 1, visible + 1):
            tree.delete(str(number))
        for number in range(1, count + 1):
            if tree.exists(str(number)):
                tree.item(str(number), values=row_values(number))
            else:
                tree.insert("", "end", iid=str(number), values=row_values(number))
        visible = count
        if current is None or current > count:
            show_row(count if current else 1)
            tree.selection_set(str(current))

    def finish():
        try:
            count = int(total.get())
            art = int(artwork.get())
            limit = int(multicolor.get())
        except ValueError:
            status.set("Enter a whole number for each layer count.")
            return
        try:
            store_row()
            stack = LayerStack(count, art, None if limit == count else limit,
                               tuple(sorted((number, rule) for number, rule in rules.items() if number <= count)))
            apply(stack)
        except ValueError as error:
            status.set(str(error))
            return
        window.destroy()

    ttk.Button(buttons, text="Apply layer settings", command=finish).pack(side="left")
    mode_control.bind("<<ComboboxSelected>>", lambda _event: update_editor())
    tree.bind("<<TreeviewSelect>>", select_row)
    total_changed = tk.IntVar(window, initial.total)
    for value in (total, artwork, multicolor):
        value.trace_add("write", counts_changed)
    counts_changed()
    window.bind("<Escape>", lambda _event: window.destroy())
    window.grab_set()
