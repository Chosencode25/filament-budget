"""Precompute image matching and the lowest-error menu for every swap budget."""

from dataclasses import dataclass
from functools import cache
from hashlib import sha256
from io import BytesIO
from itertools import permutations
import numpy as np
from PIL import Image, ImageCms, ImageOps

from color_math import distance_matrix, srgb_to_lab
from filament_palette import DEFAULT_PALETTE, RECIPES, generate_map
from print_dimensions import BACKING_LAYER_COUNT
from regions import small_regions


IMAGE_BACKGROUND = "#EFF0F1"
WIDTH_MM = 80
GRID_SIDE = 160
COVER_IMAGE_HASH = "3fdcb8381c83599b5396dc48d4f3b4707760b27e73fae0785fe479ce814bd222"
LOWER_ISLAND_CELLS = 6
LOWER_ISLAND_MAX_COLOR_LOSS = 6


@dataclass(frozen=True)
class Plan:
    backing: int
    top: int
    middle: int
    bottom: int
    changes: int
    error: float


def load_source_image(path):
    with Image.open(path) as opened:
        oriented = ImageOps.exif_transpose(opened)
        image = oriented.convert("RGBA")
        rgb = image.convert("RGB")
        if profile := oriented.info.get("icc_profile"):
            profile = ImageCms.getOpenProfile(BytesIO(profile))
            source_space = profile.profile.xcolor_space.strip()
            if source_space in ("RGB", "CMYK", "GRAY"):
                mode = {"RGB": "RGB", "CMYK": "CMYK", "GRAY": "L"}[source_space]
                rgb = ImageCms.profileToProfile(oriented.convert(mode), profile, ImageCms.createProfile("sRGB"), outputMode="RGB")
        opaque = Image.new("RGB", image.size, IMAGE_BACKGROUND)
        opaque.paste(rgb, mask=image.getchannel("A"))
        return opaque


def fitted_image_size(source_size, side):
    longest = max(source_size)
    return tuple(max(1, round(value / longest * side)) for value in source_size)


def load_image(path, size=GRID_SIDE):
    return fit_source_image(load_source_image(path), size)


def fit_source_image(source, size=GRID_SIDE):
    fitted = fitted_image_size(source.size, size)
    result = Image.new("RGB", (size, size), IMAGE_BACKGROUND)
    result.paste(source.resize(fitted, Image.Resampling.LANCZOS), tuple(round((size - axis) / 2) for axis in fitted))
    return result


def recipe_numbers(layers):
    base, bottom, middle, top = layers.transpose(2, 0, 1)
    return (base == 3) * 64 + top * 16 + middle * 4 + bottom


def clean_lower_islands(layers, color_costs, rows, columns, weights):
    """Consolidate small buried islands when a neighbor keeps a similar visible color."""
    pixel_rows = rows.reshape(layers.shape[:2])
    weights = weights.reshape(layers.shape[:2])
    for layer_number, recipe_stride in ((1, 1), (2, 4)):
        layer = layers[:, :, layer_number]
        components = list(small_regions(layer, LOWER_ISLAND_CELLS))
        if not components:
            continue
        cells, boundary_edges = zip(*components)
        sizes = np.array([len(region) for region in cells])
        edges = np.asarray(boundary_edges)
        group = np.repeat(np.arange(len(sizes)), sizes)
        y, x = np.concatenate(cells).T

        original = recipe_numbers(layers)[y, x]
        candidates = original[:, None] + (np.arange(4) - layer[y, x, None]) * recipe_stride
        errors = color_costs[pixel_rows[y, x, None], columns[candidates]]
        original_error = color_costs[pixel_rows[y, x], columns[original]]
        loss = np.zeros(edges.shape)
        np.add.at(loss, group, (errors - original_error[:, None]) * weights[y, x, None])
        loss /= sizes[:, None]

        preference = loss - edges / edges.sum(axis=1, keepdims=True)
        preference[(edges == 0) | (loss > LOWER_ISLAND_MAX_COLOR_LOSS)] = np.inf
        replace = np.isfinite(preference).any(axis=1)[group]
        layer[y[replace], x[replace]] = preference.argmin(axis=1)[group[replace]]


def subset_minimum(data, axis):
    """Find minimum over every color subset while sharing intermediate results."""
    values = np.moveaxis(data, axis, -1)
    best = np.empty((*values.shape[:-1], 16), dtype=values.dtype)
    best[..., 0] = np.inf
    for mask in range(1, 16):
        first_bit = mask & -mask
        np.minimum(
            best[..., mask ^ first_bit],
            values[..., first_bit.bit_length() - 1],
            out=best[..., mask],
        )
    return np.moveaxis(best, -1, axis)


@cache
def estimated_menu_changes():
    """Precompute the cheapest sequence for every backing and art layer menu."""
    transitions = np.full((16, 4, 4), 99, dtype=np.int16)
    for mask in range(1, 16):
        allowed = [filament for filament in range(4) if mask & (1 << filament)]
        for sequence in permutations(allowed):
            for incoming in range(4):
                outgoing = sequence[-1]
                cost = len(sequence) - 1 + (incoming != sequence[0])
                transitions[mask, incoming, outgoing] = min(transitions[mask, incoming, outgoing], cost)

    top, middle, bottom = np.indices((15, 15, 15)).reshape(3, -1) + 1
    # The bed-facing artwork prints first, followed by the backing layers.
    artwork_cost = np.zeros((len(top), 4), dtype=np.int16)
    for layer in (top, middle, bottom):
        artwork_cost = (artwork_cost[:, :, None] + transitions[layer]).min(axis=1)
    results = []
    for backing in (1, 8, 9):
        transition = transitions[backing]
        backing_cost = transition
        for _ in range(BACKING_LAYER_COUNT - 1):
            backing_cost = (backing_cost[:, :, None] + transition).min(axis=1)
        costs = (artwork_cost[:, :, None] + backing_cost).min(axis=1)
        results.append(costs.min(axis=1).reshape(15, 15, 15))
    return np.stack(results)


class BudgetPlanner:
    def __init__(self, path, palette=DEFAULT_PALETTE):
        self.path = path
        self.original = load_image(path)
        self.cover = None
        if sha256(self.original.tobytes()).hexdigest() == COVER_IMAGE_HASH:
            try:
                from cover_strokes import CoverStrokes
            except ImportError as error:
                raise ValueError("The album-cover preset requires Shapely 2.1 or newer.") from error

            self.cover = CoverStrokes(WIDTH_MM)
        self.details = self.cover
        self.detail_marks = ()
        self.previews = {}
        self.recipes = RECIPES
        self.target_lab = srgb_to_lab(np.asarray(self.original).reshape(-1, 3))
        # Bright details get some extra weight, including light lettering and
        # lightning on the reference artwork.
        self.weights = 1 + 0.65 * np.clip((self.target_lab[:, 0] - 65) / 35, 0, 1)
        indexed = self.original.quantize(colors=256, dither=Image.Dither.NONE)
        self.index = np.asarray(indexed)
        bins = np.array(indexed.getpalette(), dtype=np.uint8).reshape(-1, 3)
        self.histogram = np.bincount(
            self.index.ravel(), weights=self.weights, minlength=len(bins)
        ).astype(np.float32)
        self.bin_lab = srgb_to_lab(bins)
        self.changes = estimated_menu_changes()
        self.max_estimate = int(self.changes.max())
        self.set_palette(palette)

    def set_palette(self, palette):
        self.palette = palette
        self.swatches = generate_map(palette)
        self.palette_lab = srgb_to_lab(self.swatches)
        self.bin_costs = distance_matrix(self.bin_lab, self.palette_lab)
        self.previews.clear()

        subset_costs = self.bin_costs.reshape(len(self.bin_lab), 2, 4, 4, 4)
        for axis in (2, 3, 4):
            subset_costs = subset_minimum(subset_costs, axis)
        light = subset_costs[:, 0, 1:, 1:, 1:]
        dark = subset_costs[:, 1, 1:, 1:, 1:]
        self.scores = np.stack([
            np.einsum("i,ijkl->jkl", self.histogram, mode) / self.histogram.sum()
            for mode in (light, dark, np.minimum(light, dark))
        ])
        self.update_budget_plans()

    def backing_name(self, plan):
        light, _, _, dark = self.palette.names
        return (light, dark, f"{light} and {dark}")[plan.backing]

    def set_detail_marks(self, image, marks):
        try:
            from cover_strokes import details_from_marks
        except ImportError as error:
            raise ValueError("Protect detail requires Shapely 2.1 or newer.") from error

        self.details = details_from_marks(WIDTH_MM, image, marks, self.cover)
        self.detail_marks = tuple(marks)
        self.previews.clear()
        self.update_budget_plans()

    def update_budget_plans(self):
        self.budget_plans = []
        top_masks = np.arange(1, 16)[None, :, None, None]
        supports_highlights = (top_masks & 1 != 0) & (top_masks != 1)
        for budget in range(self.max_estimate + 1):
            fits_budget = self.changes <= budget
            if self.details is not None and (fits_budget & supports_highlights).any():
                fits_budget &= supports_highlights
            feasible = np.where(fits_budget, self.scores, np.inf)
            indices = np.unravel_index(feasible.argmin(), self.scores.shape)
            base, top, middle, bottom = (int(value) for value in indices)
            actual = int(self.changes[indices])
            self.budget_plans.append(
                Plan(base, top + 1, middle + 1, bottom + 1, actual, float(self.scores[indices]))
            )

    def choose(self, budget):
        if budget < 0:
            raise ValueError("The maximum filament changes must be zero or greater.")
        return self.budget_plans[min(budget, self.max_estimate)]

    def allowed(self, plan):
        base, bottom, middle, top = self.recipes.T
        allowed = (((1 << top) & plan.top) != 0) & (((1 << middle) & plan.middle) != 0) & (((1 << bottom) & plan.bottom) != 0)
        if plan.backing != 2:
            allowed &= base == (0, 3)[plan.backing]
        return np.flatnonzero(allowed)

    def preview(self, plan):
        if plan in self.previews:
            return self.previews[plan]
        allowed = self.allowed(plan)
        chosen = allowed[self.bin_costs[:, allowed].argmin(axis=1)]
        layers = self.recipes[chosen[self.index]]
        clean_lower_islands(layers, self.bin_costs, self.index, np.arange(len(self.swatches)), self.weights)
        if self.has_protected_top(plan):
            self.clean_detail_top(layers)
            image = self.detail_preview(plan, layers)
        else:
            image = Image.fromarray(self.swatches[recipe_numbers(layers)])
        self.previews[plan] = image
        return image

    def render(self, plan, *, protect=True):
        allowed = self.allowed(plan)
        subset = self.recipes[allowed]
        costs = distance_matrix(self.target_lab, self.palette_lab[allowed])
        protected = protect and self.has_protected_top(plan)
        local_labels = smooth_assignments(costs * self.weights[:, None], self.target_lab, subset)
        layers = subset[local_labels].reshape(GRID_SIDE, GRID_SIDE, 4)
        columns = np.full(len(self.swatches), -1)
        columns[allowed] = np.arange(len(allowed))
        clean_lower_islands(layers, costs, np.arange(GRID_SIDE ** 2), columns, self.weights)
        if protected:
            self.clean_detail_top(layers)
            return layers, self.detail_preview(plan, layers)
        image = Image.fromarray(self.swatches[recipe_numbers(layers)])
        return layers, image

    def has_protected_top(self, plan):
        return self.details is not None and (plan.top & 1) != 0 and plan.top != 1

    def clean_detail_top(self, layers):
        from cover_strokes import merge_islands

        layers[:, :, -1] = merge_islands(layers[:, :, -1], preserve_wordmark=self.cover is not None)

    def detail_alternate(self, plan, top):
        allowed = self.allowed(plan)
        allowed = allowed[self.recipes[allowed, -1] != 0]
        alternate = self.recipes[allowed[self.bin_costs[:, allowed].argmin(axis=1)], -1][self.index]
        return np.where(top == 0, alternate, top)

    def detail_preview(self, plan, layers):
        top = layers[:, :, -1]
        alternate = self.detail_alternate(plan, top)
        colors = self.swatches.reshape(2, 4, 4, 4, 3)
        dark = max(material for material in (1, 2, 3) if (1 << material) & plan.top)
        return Image.fromarray(self.details.preview(layers, top, alternate, dark, colors))

    def top_geometry(self, plan, layers, *, follow_edges=False):
        protected = self.has_protected_top(plan)
        top = layers[:, :, -1]
        outlines = None
        if follow_edges and top.min() != top.max():
            try:
                from print_edges import follow_source_edges
            except ImportError as error:
                raise ValueError("Follow original edges requires Shapely 2.1 or newer. Turn it off to export grid edges.") from error

            margin = self.details.margin if protected else None
            try:
                source = load_source_image(self.path)
            except (OSError, ValueError, ImageCms.PyCMSError, Image.DecompressionBombError):
                source = None
            if source is not None and fit_source_image(source).tobytes() == self.original.tobytes():
                outlines = follow_source_edges(top, source, WIDTH_MM, margin)
        if protected:
            dark = max(material for material in (1, 2, 3) if (1 << material) & plan.top)
            alternate = self.detail_alternate(plan, top)
            if outlines is not None:
                try:
                    return self.details.geometry(top, alternate, dark, outlines=outlines)
                except ValueError:
                    pass
            return self.details.geometry(top, alternate, dark)
        if outlines is not None:
            from print_edges import polygon_parts

            return [(material, polygon_parts(shape)) for material, shape in outlines.items()]
        return None

    def geometry_preview(self, layers, regions):
        from print_edges import surface_labels

        labels, samples = surface_labels(layers[:, :, -1], regions, WIDTH_MM)
        recipes = layers[np.ix_(samples, samples)].copy()
        recipes[:, :, -1] = labels
        return Image.fromarray(self.swatches[recipe_numbers(recipes)])


def smooth_assignments(distances, target_lab, recipes):
    labels = distances.argmin(axis=1)
    transition_weights = np.array([3.5, 1.15, 0.95, 0.85], dtype=np.float32)
    transition = (recipes[:, None] != recipes[None, :]) @ transition_weights
    ys, xs = np.indices((GRID_SIDE, GRID_SIDE)).reshape(2, -1)
    sides = []
    for dy, dx in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
        row, column = ys + dy, xs + dx
        valid = (0 <= row) & (row < GRID_SIDE) & (0 <= column) & (column < GRID_SIDE)
        neighbor = np.where(valid, row * GRID_SIDE + column, ys * GRID_SIDE + xs)
        edge_strength = np.linalg.norm(target_lab - target_lab[neighbor], axis=1)
        sides.append((neighbor, (valid / (1 + (edge_strength / 12)**2)).astype(np.float32)))

    subsets = [np.flatnonzero((ys + xs) % 2 == parity) for parity in (0, 1)]
    for _ in range(14):
        changes = 0
        for subset in subsets:
            scores = distances[subset].copy()
            for neighbor, weight in sides:
                scores += transition[labels[neighbor[subset]]] * weight[subset, None]
            best = scores.argmin(axis=1)
            changes += np.count_nonzero(labels[subset] != best)
            labels[subset] = best
        if changes == 0:
            break
    return labels
