"""Manage a local filament collection and review print palette suggestions."""

from queue import Empty, Queue
from threading import Event, Thread
import tkinter as tk
from tkinter import colorchooser, messagebox, ttk

from PIL import Image, ImageTk

from filament_palette import DEFAULT_SHOW_THROUGH, HEX_COLOR, Filament
from filament_selection import LIBRARY, load_library, recommend, save_library, spool
from print_dimensions import fitted_image_size


def edit_selection(parent, current, planner, budget, accept):
    try:
        collection = load_library(LIBRARY, current)
    except (OSError, ValueError) as error:
        messagebox.showerror("Filament library", str(error), parent=parent)
        return

    window = tk.Toplevel(parent)
    window.title("Automatic filament selection")
    window.transient(parent)
    panel = ttk.Frame(window, padding=14)
    panel.pack(fill="both", expand=True)
    count = len(current.slots)
    summary = f"Select {count} from your collection"
    if planner:
        summary += f"   ·   {planner.stack.total} layers   ·   Swap limit {budget}"
    ttk.Label(panel, text=summary, font="TkHeadingFont").pack(anchor="w")
    status = tk.StringVar(window)
    body = ttk.Frame(panel)
    body.pack(fill="both", expand=True, pady=8)
    library = ttk.Frame(body)
    library.pack(side="left", fill="y")
    comparison = ttk.Frame(body)
    comparison.pack(side="left", padx=(18, 0), fill="both", expand=True)
    name = tk.StringVar(window)
    color = tk.StringVar(window, "#FFFFFF")
    amount = tk.StringVar(window, str(DEFAULT_SHOW_THROUGH))
    cancelled = Event()
    messages = Queue()
    results = []
    icons = []
    busy = False
    poll_id = None

    def close():
        cancelled.set()
        if poll_id is not None:
            window.after_cancel(poll_id)
        window.destroy()
        parent.grab_set()

    def pick(_event=None):
        if tree.selection():
            item = collection[int(tree.selection()[0])]
            name.set(item.name)
            color.set(item.color)
            amount.set(str(item.show_through))

    def choose_color():
        selected = colorchooser.askcolor(color.get() if HEX_COLOR.fullmatch(color.get()) else "#FFFFFF",
                                         parent=window)[1]
        if selected:
            color.set(selected.upper())

    def refresh():
        tree.delete(*tree.get_children())
        icons.clear()
        for index, item in enumerate(collection):
            icon = tk.PhotoImage(master=window, width=16, height=16)
            icon.put(item.color, to=(0, 0, 16, 16))
            icons.append(icon)
            tree.insert("", "end", iid=str(index), image=icon, text=item.name,
                        values=(item.color, f"{item.show_through:g}%"))
        tree.heading("#0", text=f"My filaments ({len(collection)})")
        results.clear()
        selector.set("")
        selector.configure(values=(), state="disabled")
        use.configure(state="disabled")
        for label in previews + captions + assignments:
            label.configure(image="", text="")
        status.set("Open an image to compare palettes." if planner is None else
                   "Library edits save on this Mac. Choose Find matches to compare predicted prints.")

    def change(action):
        if busy:
            return
        updated = collection.copy()
        try:
            if action == "active":
                for f in current.filaments:
                    if spool(f) not in updated:
                        updated.append(spool(f))
            else:
                if action != "add" and not tree.selection():
                    raise ValueError("Select a filament in the list first.")
                if action == "remove":
                    updated.pop(int(tree.selection()[0]))
                else:
                    item = Filament(1, name.get().strip(), color.get().strip().upper(), float(amount.get()))
                    if action == "add":
                        updated.append(item)
                    else:
                        updated[int(tree.selection()[0])] = item
                    if len(set(updated)) != len(updated):
                        raise ValueError("That filament is already in the collection.")
            save_library(LIBRARY, updated)
        except (OSError, ValueError) as error:
            status.set(str(error))
            return
        collection[:] = updated
        refresh()
        if action in ("add", "update"):
            tree.see(str(collection.index(item)))
        name.set("")

    def display(match, column):
        image = match.preview
        photo = ImageTk.PhotoImage(image.resize(fitted_image_size(image.size, 210), Image.Resampling.NEAREST),
                                   master=window)
        previews[column].photo = photo
        previews[column].configure(image=photo)
        captions[column].configure(text=f"ΔE00 {match.error:.2f} · {match.changes} changes")
        if column:
            for label, f in zip(assignments, sorted(match.palette.filaments, key=lambda f: f.slot), strict=True):
                label.configure(text=f"Slot {f.slot}    {f.name}    {f.color}")
                label.icon = tk.PhotoImage(master=window, width=16, height=16)
                label.icon.put(f.color, to=(0, 0, 16, 16))
                label.configure(image=label.icon, compound="left")
            source = "Measured palette" if match.palette.calibrated or match.palette.measurements else "Estimated colors"
            if match.palette == current:
                source = "Current selection"
            if planner.details and not match.protected:
                source += " · Detail protection unavailable"
            status.set(f"{source} · Lower ΔE00 means a closer preview match. Check slot assignments before printing.")

    def show_result(_event=None):
        display(results[selector.current()], 1)

    def use_result():
        accept(results[selector.current()].palette)
        close()

    def poll():
        nonlocal busy, poll_id
        poll_id = None
        try:
            while True:
                event, value = messages.get_nowait()
                if event == "progress":
                    status.set(value)
                    continue
                busy = False
                for button in actions:
                    button.configure(state="normal")
                if event == "error":
                    status.set(value)
                    return
                before, matches = value
                results[:] = matches
                display(before, 0)
                selector.configure(values=[f"Match {i}   ·   ΔE00 {match.error:.2f}"
                                           for i, match in enumerate(matches, 1)], state="readonly")
                selector.current(0)
                show_result()
                use.configure(state="normal")
                return
        except Empty:
            poll_id = window.after(60, poll)

    def search():
        nonlocal busy
        if busy:
            return
        busy = True
        for button in actions + [use, selector]:
            button.configure(state="disabled")
        status.set("Shortlisting combinations…")

        def work():
            try:
                result = recommend(planner, current, tuple(collection), budget,
                                   lambda text: messages.put(("progress", text)), cancelled.is_set)
                messages.put(("done", result))
            except Exception as error:
                messages.put(("error", str(error) or "Could not compare filament sets."))

        Thread(target=work, daemon=True, name="filament-selection").start()
        poll()

    listing = ttk.Frame(library)
    listing.pack(fill="both", expand=True)
    tree = ttk.Treeview(listing, columns=("color", "amount"), selectmode="browse", height=11)
    tree.column("#0", width=160)
    tree.heading("color", text="Color")
    tree.column("color", width=85)
    tree.heading("amount", text="Through")
    tree.column("amount", width=78)
    scrollbar = ttk.Scrollbar(listing, command=tree.yview)
    tree.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="right", fill="y")
    tree.pack(side="left", fill="both", expand=True)
    tree.bind("<<TreeviewSelect>>", pick)
    form = ttk.Frame(library)
    form.pack(fill="x", pady=6)
    for row, (title, variable) in enumerate((("Name", name), ("Color", color), ("Show-through %", amount))):
        ttk.Label(form, text=title).grid(row=row, column=0, sticky="w")
        ttk.Entry(form, textvariable=variable, width=16).grid(row=row, column=1, sticky="ew")
    ttk.Button(form, text="Pick…", command=choose_color).grid(row=1, column=2)
    buttons = ttk.Frame(library)
    buttons.pack(fill="x")
    actions = []
    for title, action in (("Add", "add"), ("Update", "update"), ("Remove", "remove")):
        button = ttk.Button(buttons, text=title, command=lambda a=action: change(a))
        button.pack(side="left")
        actions.append(button)
    add_active = ttk.Button(library, text="Add current filaments", command=lambda: change("active"))
    add_active.pack(anchor="w")
    actions.append(add_active)

    previews, captions, assignments = [], [], []
    for i, title in enumerate(("Current", "Suggested")):
        ttk.Label(comparison, text=title).grid(row=0, column=i)
        area = ttk.Frame(comparison, width=218, height=218)
        area.grid(row=1, column=i)
        preview = ttk.Label(area)
        preview.place(relx=.5, rely=.5, anchor="center")
        previews.append(preview)
        caption = ttk.Label(comparison)
        caption.grid(row=2, column=i)
        captions.append(caption)
    selector = ttk.Combobox(comparison, state="disabled", width=30)
    selector.grid(row=3, column=0, columnspan=2, pady=6)
    selector.bind("<<ComboboxSelected>>", show_result)
    for i in range(count):
        label = ttk.Label(comparison, width=48, anchor="w")
        label.grid(row=4+i, column=0, columnspan=2, sticky="w")
        assignments.append(label)

    ttk.Label(panel, textvariable=status, wraplength=760).pack(anchor="w")
    footer = ttk.Frame(panel)
    footer.pack(fill="x", pady=(8, 0))
    ttk.Button(footer, text="Close", command=close).pack(side="left")
    use = ttk.Button(footer, text="Use match", command=use_result)
    use.pack(side="right")
    find = ttk.Button(footer, text="Find matches", command=search)
    find.pack(side="right")
    actions.append(find)
    if planner is None:
        find.configure(state="disabled")
    refresh()
    window.protocol("WM_DELETE_WINDOW", close)
    window.bind("<Escape>", lambda event: close())
    window.grab_set()
