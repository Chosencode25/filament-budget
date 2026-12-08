"""Precompute image matching and the lowest-error menu for every swap budget."""

from copy import copy
from dataclasses import dataclass
from functools import cache
from hashlib import sha256
from io import BytesIO
import numpy as np
from PIL import Image, ImageCms, ImageOps

from artwork_edits import NO_ARTWORK_EDITS, apply_artwork_edits
from color_math import distance_matrix, srgb_to_lab
from filament_palette import DEFAULT_PALETTE, generate_map, layer_recipes
from layer_stack import DEFAULT_STACK, StackPlanner
from print_dimensions import BACKING_LAYER_COUNT, DEFAULT_PRINT_SIZE, GRID_SIDE, WIDTH_MM, Z_LEVELS, fitted_image_size
from regions import small_regions


IMAGE_BACKGROUND = "#EFF0F1"
COVER_IMAGE_HASH = "3fdcb8381c83599b5396dc48d4f3b4707760b27e73fae0785fe479ce814bd222"
LOWER_ISLAND_CELLS = 6
LOWER_ISLAND_MAX_COLOR_LOSS = 6
ART_LAYER_COLOR_LIMIT = 4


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


def load_image(path, size=GRID_SIDE):
    return fit_source_image(load_source_image(path), size)


def fit_source_image(source, size=GRID_SIDE):
    return source.resize(fitted_image_size(source.size, size), Image.Resampling.LANCZOS)


def recipe_numbers(layers, color_count):
    base, bottom, middle, top = np.moveaxis(layers.astype(np.intp), -1, 0)
    return (((base != 0) * color_count + top) * color_count + middle) * color_count + bottom


def clean_lower_islands(layers, color_costs, rows, columns, weights, color_count, *, limit=LOWER_ISLAND_CELLS):
    """Consolidate small buried islands when a neighbor keeps a similar visible color."""
    pixel_rows = rows.reshape(layers.shape[:2])
    weights = weights.reshape(layers.shape[:2])
    for layer_number, recipe_stride in ((1, 1), (2, color_count)):
        layer = layers[:, :, layer_number]
        components = list(small_regions(layer, limit, color_count=color_count))
        if not components:
            continue
        cells, boundary_edges = zip(*components)
        sizes = np.array([len(region) for region in cells])
        edges = np.asarray(boundary_edges)
        group = np.repeat(np.arange(len(sizes)), sizes)
        y, x = np.concatenate(cells).T

        original = recipe_numbers(layers, color_count)[y, x]
        candidates = original[:, None] + (np.arange(color_count) - layer[y, x, None]) * recipe_stride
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
    count = 1 << values.shape[-1]
    best = np.empty((*values.shape[:-1], count), dtype=values.dtype)
    best[..., 0] = np.inf
    for mask in range(1, count):
        first_bit = mask & -mask
        np.minimum(
            best[..., mask ^ first_bit],
            values[..., first_bit.bit_length() - 1],
            out=best[..., mask],
        )
    return np.moveaxis(best, -1, axis)


@cache
def menu_transitions(color_count):
    bits = 1 << np.arange(color_count)
    members = (np.arange(1 << color_count)[:, None] & bits) != 0
    sizes = members.sum(axis=1)[:, None, None]
    # A layer's first and last colors can coincide only on a single-color layer.
    same_color = np.eye(color_count, dtype=bool)
    can_start_with_incoming = members[:, :, None] & (same_color == (sizes == 1))
    transitions = np.where(members[:, None, :], sizes - can_start_with_incoming, 100).astype(np.int16)
    backing_masks = (1, bits[-1], 1 | bits[-1]) if color_count > 1 else (1,)
    backings = transitions[list(backing_masks)]
    backing_cost = backings
    for _ in range(BACKING_LAYER_COUNT - 1):
        backing_cost = (backing_cost[:, :, :, None] + backings[:, None, :, :]).min(axis=2)
    return transitions, backing_cost.min(axis=-1)


def menu_changes(menus, color_count):
    transitions, backing_costs = menu_transitions(color_count)
    backing, top, middle, bottom = menus.T
    # The bed-facing artwork prints first, followed by the backing layers.
    artwork_cost = np.zeros((len(top), color_count), dtype=np.int16)
    for layer in (top, middle, bottom):
        artwork_cost = (artwork_cost[:, :, None] + transitions[layer]).min(axis=1)
    return (artwork_cost + backing_costs[backing]).min(axis=1)


@cache
def exact_menus(color_count):
    masks = (1 << color_count) - 1
    menus = np.indices((1 if color_count == 1 else 3, masks, masks, masks)).reshape(4, -1).T
    menus[:, 1:] += 1
    return menus, menu_changes(menus, color_count)


def search_menus(bin_costs, histogram, color_count):
    """Grow a bounded set of menus from all single-color-per-layer starting points."""
    bits = tuple(1 << index for index in range(color_count))
    masks = [np.flatnonzero(mask & np.asarray(bits)) for mask in range(1 << color_count)]
    # Keep the histogram axis contiguous for scoring each selected recipe.
    present = histogram > 0
    weights = histogram[present] / histogram.sum()
    costs = np.ascontiguousarray(bin_costs[present].T).reshape(2, color_count, color_count, color_count, -1)
    backing_options = ((0,), (1,), (0, 1))
    best = {}
    # Evaluate each backing with every possible single-color choice on the three art layers.
    indexes = np.indices((3, color_count, color_count, color_count)).reshape(4, -1).T
    indexes[:, 1:] = np.asarray(bits)[indexes[:, 1:]]
    candidates = set(map(tuple, indexes.tolist()))
    seen = set()
    for _ in range(3 * (ART_LAYER_COLOR_LIMIT - 1) + 1):
        if not candidates:
            break
        batch = sorted(candidates)
        seen.update(candidates)
        changes = menu_changes(np.asarray(batch), color_count)
        beam = {}
        for menu, change in zip(batch, changes, strict=True):
            backing, top, middle, bottom = menu
            selected = costs[np.ix_(backing_options[backing], masks[top], masks[middle], masks[bottom])]
            error = float(selected.reshape(-1, len(weights)).min(axis=0) @ weights)
            # Track protected-compatible menus independently so light details stay available.
            group = (int(change), bool(top & 1 and top != 1))
            rank = (error, menu)
            if group not in best or rank < best[group]:
                best[group] = rank
            if group not in beam or rank < beam[group]:
                beam[group] = rank
        candidates = set()
        for _, menu in beam.values():
            for layer in (1, 2, 3):
                if menu[layer].bit_count() == ART_LAYER_COLOR_LIMIT:
                    continue
                for bit in bits:
                    if not menu[layer] & bit:
                        candidates.add((*menu[:layer], menu[layer] | bit, *menu[layer + 1:]))
        candidates.difference_update(seen)

    ranked = sorted((menu, change, score) for (change, _), (score, menu) in best.items())
    menus, changes, scores = zip(*ranked)
    return np.asarray(menus), np.asarray(changes), np.asarray(scores)


class BudgetPlanner:
    def __init__(self, path, palette=DEFAULT_PALETTE, stack=DEFAULT_STACK, *, image_bytes=None,
                 print_size=DEFAULT_PRINT_SIZE, artwork_edits=NO_ARTWORK_EDITS):
        self.path = path
        self.image_bytes = image_bytes
        source = self.source_image(size=None)
        self.source_size = source.size
        self.original = fit_source_image(source)
        self.print_size = print_size
        self.cover = None
        if sha256(self.original.tobytes()).hexdigest() == COVER_IMAGE_HASH:
            try:
                from cover_strokes import CoverStrokes
            except ImportError as error:
                raise ValueError("The album-cover preset requires Shapely 2.1 or newer.") from error

            self.cover = CoverStrokes(print_size.width)
        self.details = self.cover
        self.detail_marks = ()
        self.previews = {}
        self.stack = stack
        self.artwork_edits = artwork_edits
        self.plan_artwork(palette)

    def with_artwork_edits(self, edits):
        if edits == self.artwork_edits:
            return self
        planner = copy(self)
        planner.artwork_edits = edits
        planner.previews = {}
        planner.plan_artwork(self.palette)
        return planner

    def plan_artwork(self, palette):
        working = apply_artwork_edits(self.original, self.artwork_edits)
        self.target_lab = srgb_to_lab(np.asarray(working).reshape(-1, 3))
        # Bright details get some extra weight, including light lettering and
        # lightning on the reference artwork.
        self.weights = 1 + 0.65 * np.clip((self.target_lab[:, 0] - 65) / 35, 0, 1)
        indexed = working.quantize(colors=256, dither=Image.Dither.NONE)
        self.index = np.asarray(indexed)
        bins = np.array(indexed.getpalette(), dtype=np.uint8).reshape(-1, 3)
        self.histogram = np.bincount(
            self.index.ravel(), weights=self.weights, minlength=len(bins)
        ).astype(np.float32)
        self.bin_lab = srgb_to_lab(bins)
        self.set_palette(palette)

    def source_image(self, size=GRID_SIDE):
        source = load_source_image(BytesIO(self.image_bytes) if self.image_bytes is not None else self.path)
        return source if size is None else fit_source_image(source, size)

    def artwork_image(self, size):
        return apply_artwork_edits(self.source_image(size), self.artwork_edits)

    @property
    def footprint(self):
        return self.print_size.footprint(self.source_size)

    def set_print_size(self, print_size):
        if print_size == self.print_size:
            return
        if self.cover is not None or self.detail_marks:
            from cover_strokes import CoverStrokes, details_from_marks

            cover = CoverStrokes(print_size.width) if self.cover is not None else None
            width, depth = print_size.footprint(self.source_size)
            details = details_from_marks(width, self.source_image(640), self.detail_marks, cover, depth=depth)
            self.cover, self.details = cover, details
        self.print_size = print_size
        self.previews.clear()

    def set_palette(self, palette):
        custom = None
        if self.stack != DEFAULT_STACK:
            transitions, _ = menu_transitions(len(palette.filaments))
            custom = StackPlanner(self.stack, palette, self.bin_lab, self.histogram, transitions)
        self.palette = palette
        self.color_count = count = len(palette.filaments)
        self.custom = custom
        self.previews.clear()
        if custom is not None:
            self.stack_plans = {}
            self.stack_recipes = {}
            self.max_estimate = sum(maximum for _, maximum in custom.options) - 1
            return
        self.recipes = layer_recipes(count)
        self.swatches = generate_map(palette)
        self.palette_lab = srgb_to_lab(self.swatches)
        self.bin_costs = distance_matrix(self.bin_lab, self.palette_lab)
        if count <= ART_LAYER_COLOR_LIMIT:
            self.menus, self.changes = exact_menus(count)
            subset_costs = self.bin_costs.reshape(len(self.bin_lab), -1, count, count, count)
            for axis in (2, 3, 4):
                subset_costs = subset_minimum(subset_costs, axis)
            light = subset_costs[:, 0, 1:, 1:, 1:]
            modes = (light,)
            if count > 1:
                dark = subset_costs[:, 1, 1:, 1:, 1:]
                modes = (light, dark, np.minimum(light, dark))
            self.scores = np.concatenate([
                np.einsum("i,ijkl->jkl", self.histogram, mode).ravel() / self.histogram.sum()
                for mode in modes
            ])
        else:
            self.menus, self.changes, self.scores = search_menus(self.bin_costs, self.histogram, count)
        self.max_estimate = int(self.changes.max())
        self.update_budget_plans()

    def set_stack(self, stack, *, palette=None):
        palette = self.palette if palette is None else palette
        stack.layer_options(palette)
        self.stack = stack
        self.set_palette(palette)

    @property
    def minimum_changes(self):
        return self.custom.minimum_changes if self.custom is not None else 0

    @property
    def mesh_heights(self):
        return self.stack.heights if self.custom is not None else Z_LEVELS

    def backing_name(self, plan):
        if self.custom is not None:
            return "Custom stack"
        light, dark = self.palette.names[0], self.palette.names[-1]
        return (light, dark, f"{light} and {dark}")[plan.backing]

    def set_detail_marks(self, image, marks):
        try:
            from cover_strokes import details_from_marks
        except ImportError as error:
            raise ValueError("Protect detail requires Shapely 2.1 or newer.") from error

        width, depth = self.footprint
        self.details = details_from_marks(width, image, marks, self.cover, depth=depth)
        self.detail_marks = tuple(marks)
        self.previews.clear()
        if self.custom is not None:
            self.stack_plans.clear()
            self.stack_recipes.clear()
        else:
            self.update_budget_plans()

    def update_budget_plans(self):
        self.budget_plans = []
        top_masks = self.menus[:, 1]
        supports_highlights = (top_masks & 1 != 0) & (top_masks != 1)
        for budget in range(self.max_estimate + 1):
            fits_budget = self.changes <= budget
            if self.details is not None and (fits_budget & supports_highlights).any():
                fits_budget &= supports_highlights
            feasible = np.where(fits_budget, self.scores, np.inf)
            index = feasible.argmin()
            base, top, middle, bottom = map(int, self.menus[index])
            actual = int(self.changes[index])
            self.budget_plans.append(
                Plan(base, top, middle, bottom, actual, float(self.scores[index]))
            )

    def choose(self, budget):
        if budget < 0:
            raise ValueError("The maximum filament changes must be zero or greater.")
        budget = min(budget, self.max_estimate)
        if self.custom is None:
            return self.budget_plans[budget]
        if budget not in self.stack_plans:
            plan, recipes = self.custom.choose(budget, protect=self.details is not None)
            self.stack_plans[budget] = plan
            self.stack_recipes[plan] = recipes
        return self.stack_plans[budget]

    def allowed(self, plan):
        base, bottom, middle, top = self.recipes.astype(np.uint16).T
        allowed = (((1 << top) & plan.top) != 0) & (((1 << middle) & plan.middle) != 0) & (((1 << bottom) & plan.bottom) != 0)
        if plan.backing != 2:
            allowed &= base == (0, self.color_count - 1)[plan.backing]
        return np.flatnonzero(allowed)

    def preview(self, plan):
        if plan in self.previews:
            return self.previews[plan]
        if self.custom is not None:
            layers = self.stack_recipes[plan][self.index, ::-1]
            image = self.custom_preview(plan, layers, protect=True)
            self.previews[plan] = image
            return image
        allowed = self.allowed(plan)
        chosen = allowed[self.bin_costs[:, allowed].argmin(axis=1)]
        layers = self.recipes[chosen[self.index]]
        clean_lower_islands(layers, self.bin_costs, self.index, np.arange(len(self.swatches)), self.weights,
                            self.color_count, limit=self.island_limit(LOWER_ISLAND_CELLS, GRID_SIDE))
        if self.has_protected_top(plan):
            self.clean_detail_top(layers)
            image = self.detail_preview(plan, layers)
        else:
            image = Image.fromarray(self.swatches[recipe_numbers(layers, self.color_count)])
        self.previews[plan] = image
        return image

    def render(self, plan, *, protect=True):
        side = self.print_size.grid_side
        width, height = self.print_size.raster_size(self.source_size)
        shape = (height, width)
        target = self.target_lab if side == GRID_SIDE else srgb_to_lab(np.asarray(self.artwork_image(side)).reshape(-1, 3))
        weights = self.weights if side == GRID_SIDE else 1 + 0.65 * np.clip((target[:, 0] - 65) / 35, 0, 1)
        if self.custom is not None:
            recipes = np.unique(self.stack_recipes[plan][self.custom.present], axis=0)
            colors = srgb_to_lab(self.custom.composite(recipes))
            costs = distance_matrix(target, colors)
            labels = smooth_assignments(costs, target, recipes, bed_first=True, shape=shape, weights=weights)
            layers = recipes[labels].reshape(*shape, self.stack.total)[:, :, ::-1].copy()
            if protect and self.has_protected_top(plan):
                self.clean_detail_top(layers)
            return layers, self.custom_preview(plan, layers, protect=protect)
        allowed = self.allowed(plan)
        subset = self.recipes[allowed]
        costs = distance_matrix(target, self.palette_lab[allowed])
        protected = protect and self.has_protected_top(plan)
        local_labels = smooth_assignments(costs, target, subset, shape=shape, weights=weights)
        layers = subset[local_labels].reshape(*shape, 4)
        columns = np.full(len(self.swatches), -1)
        columns[allowed] = np.arange(len(allowed))
        clean_lower_islands(layers, costs, np.arange(height * width), columns, weights, self.color_count,
                            limit=self.island_limit(LOWER_ISLAND_CELLS, side))
        if protected:
            self.clean_detail_top(layers)
            return layers, self.detail_preview(plan, layers)
        image = Image.fromarray(self.swatches[recipe_numbers(layers, self.color_count)])
        return layers, image

    def has_protected_top(self, plan):
        if self.custom is not None:
            return self.details is not None and plan.highlight is not None
        return self.details is not None and (plan.top & 1) != 0 and plan.top != 1

    def island_limit(self, cells, side):
        return max(1, round(cells * (0.50 * side / self.print_size.width) ** 2))

    def clean_detail_top(self, layers):
        from cover_strokes import SMALL_ISLAND_CELLS, merge_islands

        layers[:, :, -1] = merge_islands(layers[:, :, -1], self.island_limit(SMALL_ISLAND_CELLS, max(layers.shape[:2])),
                                         preserve_wordmark=self.custom is None and self.cover is not None)

    def detail_alternate(self, plan, top):
        samples = [np.arange(size) * old // size for size, old in zip(top.shape, self.index.shape, strict=True)]
        index = self.index[np.ix_(*samples)]
        if self.custom is not None:
            labels = self.stack_recipes[plan][self.custom.present]
            offered = [material for material in range(self.color_count)
                       if plan.menus[0] & (1 << material) and material != plan.highlight]
            choices = np.zeros(len(self.histogram), dtype=np.uint8)
            errors = self.custom.color_errors(labels, 0)
            choices[self.custom.present] = np.asarray(offered)[errors[offered].argmin(axis=0)]
            return np.where(top == plan.highlight, choices[index], top)
        allowed = self.allowed(plan)
        allowed = allowed[self.recipes[allowed, -1] != 0]
        alternate = self.recipes[allowed[self.bin_costs[:, allowed].argmin(axis=1)], -1][index]
        return np.where(top == 0, alternate, top)

    def detail_preview(self, plan, layers):
        top = layers[:, :, -1]
        alternate = self.detail_alternate(plan, top)
        count = self.color_count
        colors = self.swatches.reshape(2, count, count, count, 3)
        dark = plan.top.bit_length() - 1
        return Image.fromarray(self.details.preview(layers, top, alternate, dark, colors))

    def custom_preview(self, plan, layers, *, protect):
        if protect and self.has_protected_top(plan):
            details = self.details
            at = details.preview_indices(layers)
            top = layers[:, :, -1]
            alternate = self.detail_alternate(plan, top)
            layers = layers[at].copy()
            layers[:, :, -1] = np.where(details.margin_pixels, alternate[at], top[at])
            layers[details.title_pixels, -1] = plan.shadow
            layers[details.core_pixels, -1] = plan.highlight
        return Image.fromarray(self.custom.composite(layers[:, :, ::-1]))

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
                source = self.source_image(size=None)
            except (OSError, ValueError, ImageCms.PyCMSError, Image.DecompressionBombError):
                source = None
            if source is not None and fit_source_image(source).tobytes() == self.original.tobytes():
                if self.artwork_edits != NO_ARTWORK_EDITS:
                    source = apply_artwork_edits(fit_source_image(source, max(640, 2 * max(top.shape))), self.artwork_edits)
                width, depth = self.footprint
                outlines = follow_source_edges(top, source, width, margin, depth=depth)
        if protected:
            dark = plan.top.bit_length() - 1 if self.custom is None else plan.shadow
            highlight = 0 if self.custom is None else plan.highlight
            alternate = self.detail_alternate(plan, top)
            if outlines is not None:
                try:
                    return self.details.geometry(top, alternate, dark, outlines=outlines, highlight=highlight)
                except ValueError:
                    pass
            return self.details.geometry(top, alternate, dark, highlight=highlight)
        if outlines is not None:
            from print_edges import polygon_parts

            return [(material, polygon_parts(shape)) for material, shape in outlines.items()]
        return None

    def geometry_preview(self, layers, regions):
        from print_edges import surface_labels

        width, depth = self.footprint
        labels, samples = surface_labels(layers[:, :, -1], regions, width, depth=depth)
        recipes = layers[np.ix_(*samples)].copy()
        recipes[:, :, -1] = labels
        if self.custom is not None:
            return Image.fromarray(self.custom.composite(recipes[:, :, ::-1]))
        return Image.fromarray(self.swatches[recipe_numbers(recipes, self.color_count)])


def smooth_assignments(distances, target_lab, recipes, *, bed_first=False, shape=(GRID_SIDE, GRID_SIDE), weights=None):
    labels = distances.argmin(axis=1)
    if bed_first:
        transition_weights = np.full(recipes.shape[1], 2.1 / max(1, recipes.shape[1] - 1), dtype=np.float32)
        transition_weights[0] = 0.85
        transition = np.zeros((len(recipes), len(recipes)), dtype=np.float32)
        for labels_at_layer, weight in zip(recipes.T, transition_weights, strict=True):
            transition += (labels_at_layer[:, None] != labels_at_layer) * weight
    else:
        transition_weights = np.array([3.5, 1.15, 0.95, 0.85], dtype=np.float32)
        transition = (recipes[:, None] != recipes[None, :]) @ transition_weights
    height, width = shape
    ys, xs = np.indices(shape).reshape(2, -1)
    sides = []
    for dy, dx in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
        row, column = ys + dy, xs + dx
        valid = (0 <= row) & (row < height) & (0 <= column) & (column < width)
        neighbor = np.where(valid, row * width + column, ys * width + xs)
        edge_strength = np.linalg.norm(target_lab - target_lab[neighbor], axis=1)
        sides.append((neighbor, (valid / (1 + (edge_strength / 12)**2)).astype(np.float32)))

    subsets = [np.flatnonzero((ys + xs) % 2 == parity) for parity in (0, 1)]
    for _ in range(14):
        changes = 0
        for parity in subsets:
            for start in range(0, len(parity), 8192):
                subset = parity[start:start + 8192]
                scores = distances[subset]
                if weights is not None:
                    scores = scores * weights[subset, None]
                for neighbor, weight in sides:
                    scores += transition[labels[neighbor[subset]]] * weight[subset, None]
                best = scores.argmin(axis=1)
                changes += np.count_nonzero(labels[subset] != best)
                labels[subset] = best
        if changes == 0:
            break
    return labels
