"""Local spool collection and bounded search for a matching print palette."""

from copy import copy
from dataclasses import dataclass, replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from color_math import delta_e_2000, distance_matrix, srgb_to_lab
from filament_palette import Filament, FilamentPalette, generate_map, rgb_colors

LIBRARY = Path.home() / "Library/Application Support/Filament Budget/filaments.json"


def spool(filament):
    """Library entries are independent of the printer slot they came from."""
    return replace(filament, slot=1, color=filament.color.upper())


def load_library(path, palette):
    if not path.exists():
        return list(dict.fromkeys(spool(f) for f in sorted(palette.filaments, key=lambda f: f.slot)))
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        return list(dict.fromkeys(spool(Filament(1, **row)) for row in rows))
    except (ValueError, TypeError, KeyError) as error:
        raise ValueError(f"Could not read the filament library at {path}.") from error


def save_library(path, collection):
    rows = [dict(name=f.name, color=f.color, show_through=f.show_through) for f in collection]
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as folder:
        temporary = Path(folder) / path.name
        temporary.write_text(json.dumps(rows, indent=2), encoding="utf-8")
        temporary.replace(path)


@dataclass
class Match:
    palette: FilamentPalette
    preview: Image.Image
    error: float
    changes: int
    protected: bool


def evaluate(planner, palette, budget):
    # Keep the image histogram, masks and edits. Candidate plans have their own caches.
    trial = copy(planner)
    trial.previews = {}
    trial.set_palette(palette)
    if budget < trial.minimum_changes:
        raise ValueError(f"Layer settings need at least {trial.minimum_changes} changes.")
    plan = trial.choose(budget)
    preview = trial.preview(plan)
    image = preview.resize(trial.original.size, Image.Resampling.NEAREST)
    lab = srgb_to_lab(np.asarray(image).reshape(-1, 3))
    error = np.average(delta_e_2000(trial.target_lab, lab), weights=trial.weights)
    return Match(palette, preview, float(error), plan.changes, trial.has_protected_top(plan))


def shortlist(planner, current, collection, pinned, budget):
    count = len(current.slots)
    entries = list(dict.fromkeys(map(spool, collection)))
    flat = all(f.show_through == 0 for f in current.filaments)
    if flat:
        entries = list(dict.fromkeys(replace(f, show_through=0) for f in entries))
    if len(entries) < count:
        raise ValueError(f"Add at least {count} different filaments to the library.")
    fixed = set()
    for f in current.filaments:
        if f.slot in pinned:
            if spool(f) not in entries:
                raise ValueError(f"Add {f.name} to the library to keep layer rules for slot {f.slot}.")
            fixed.add(entries.index(spool(f)))
    if len(fixed) != len(pinned):
        raise ValueError("Each reserved slot needs a distinct filament.")

    def palette_for(indices):
        available = [entries[i] for i in sorted(indices)]
        assigned = {}
        for f in current.filaments:
            if spool(f) in available:
                assigned[f.slot] = f
                available.remove(spool(f))
        if not available:
            return current
        for slot, f in zip(sorted(set(current.slots) - assigned.keys()), available, strict=True):
            assigned[slot] = replace(f, slot=slot)
        return FilamentPalette.custom(assigned[slot] for slot in sorted(assigned))

    present = planner.histogram > 0
    weights = planner.histogram[present]
    target = planner.bin_lab[present]
    solids = srgb_to_lab(rgb_colors(f.color for f in entries))
    costs = distance_matrix(target, solids)
    # Grow a set by the marginal reduction in weighted image error.
    selected = set(fixed)
    best = np.full(len(target), np.inf)
    if selected:
        best = costs[:, sorted(selected)].min(axis=1)
    while len(selected) < count:
        scores = weights @ np.minimum(costs, best[:, None])
        scores[list(selected)] = np.inf
        index = int(scores.argmin())
        selected.add(index)
        best = np.minimum(best, costs[:, index])

    def solid_error(group):
        return float(weights @ costs[:, sorted(group)].min(axis=1))

    groups = {tuple(sorted(selected))}
    current_spools = set(map(spool, current.filaments))
    active = {i for i, item in enumerate(entries) if item in current_spools}
    if len(active) == count:
        groups.add(tuple(sorted(active)))
    # Explore replacements near both starting sets, then estimate the effect of
    # layering before spending time on the full constrained planner.
    for group in sorted(groups):
        for old in set(group) - fixed:
            for new in set(range(len(entries))) - set(group):
                groups.add(tuple(sorted(set(group) - {old} | {new})))
    ranked = sorted(groups, key=lambda group: (solid_error(group), group))
    candidates = [palette_for(group) for group in ranked[:32]]
    frequent = np.argsort(-weights)[:32]

    def blend_error(palette):
        swatches = srgb_to_lab(generate_map(palette))
        diff = target[frequent, None] - swatches
        closest = np.sqrt(np.einsum("ijk,ijk->ij", diff, diff).min(axis=1))
        return float(weights[frequent] @ closest)

    limit = 5 if count <= 4 else 3
    choices = candidates[:limit]
    if budget and not flat:
        choices += sorted(candidates, key=blend_error)[:limit]
    if len(active) == count:
        choices.append(current)
    return list(dict.fromkeys(choices))


def recommend(planner, current, collection, budget, progress=lambda _: None, cancelled=lambda: False):
    if planner is None:
        raise ValueError("Open an image to find matching filaments.")
    if budget is None or budget < 0:
        raise ValueError("Set a valid swap limit first.")
    planner.stack.layer_options(current)
    pinned = {rule.slots[0] for _, rule in planner.stack.overrides if len(rule.slots) == 1}
    choices = shortlist(planner, current, collection, pinned, budget)
    before = evaluate(planner, current, budget)
    results = []
    for number, palette in enumerate(choices, 1):
        if cancelled():
            return None
        progress(f"Comparing palette {number} of {len(choices)}…")
        match = before if palette == current else evaluate(planner, palette, budget)
        results.append(match)
    results.sort(key=lambda item: (before.protected and not item.protected, item.error, item.changes,
                                  item.palette != current))
    return before, results
