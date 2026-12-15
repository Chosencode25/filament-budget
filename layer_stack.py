"""Physical layer rules and bounded color matching for custom print stacks."""

from dataclasses import dataclass
from functools import cache
from itertools import combinations

import numpy as np

from color_math import delta_e_2000, distance_matrix, linear_to_srgb, srgb_to_lab, srgb_to_linear
from filament_palette import CALIBRATED_FILAMENTS, MAX_FILAMENTS, calibrated_optics, rgb_colors
from print_dimensions import ART_LAYER_COUNT, BACKING_LAYER_COUNT, FIRST_LAYER_MM, LAYER_MM, layer_heights


MAX_LAYERS = 64
MAX_ARTWORK_LAYERS = 16
DEFAULT_ARTWORK_COLORS = 4
UNLIMITED_COLORS = 0
DETAIL_LIGHTNESS_GAP = 20


@dataclass(frozen=True)
class LayerRule:
    slots: tuple[int, ...] = ()
    maximum: int | None = None

    def __post_init__(self):
        if self.maximum is not None and not UNLIMITED_COLORS <= self.maximum <= MAX_FILAMENTS:
            raise ValueError(f"Choose 1 to {MAX_FILAMENTS} colors or Unlimited for each layer.")
        if len(set(self.slots)) != len(self.slots) or any(slot < 1 for slot in self.slots):
            raise ValueError("Choose distinct positive filament slots.")


@dataclass(frozen=True)
class LayerStack:
    total: int = ART_LAYER_COUNT + BACKING_LAYER_COUNT
    artwork: int = ART_LAYER_COUNT
    multicolor: int | None = None
    overrides: tuple[tuple[int, LayerRule], ...] = ()  # One-based print-layer numbers.

    def __post_init__(self):
        if not 1 <= self.total <= MAX_LAYERS:
            raise ValueError(f"Choose 1 to {MAX_LAYERS} total layers.")
        if not 1 <= self.artwork <= min(MAX_ARTWORK_LAYERS, self.total):
            raise ValueError(f"Choose 1 to {min(MAX_ARTWORK_LAYERS, self.total)} artwork layers.")
        if self.multicolor is not None and not 0 <= self.multicolor <= self.total:
            raise ValueError("The multicolor limit must be between zero and the total layer count.")
        numbers = [number for number, _ in self.overrides]
        if len(set(numbers)) != len(numbers) or any(not 1 <= number <= self.total for number in numbers):
            raise ValueError("Each layer can have one rule within the print stack.")

    @property
    def heights(self):
        return layer_heights(self.total)

    @property
    def multicolor_limit(self):
        return self.total if self.multicolor is None else self.multicolor

    def rule(self, number):
        return next((rule for index, rule in self.overrides if index == number), LayerRule())

    def non_shading(self, palette):
        """Allow the full palette on the face and keep every deeper layer solid."""
        active = set(palette.slots)
        overrides = [(1, LayerRule(maximum=UNLIMITED_COLORS))]
        for number in range(2, self.total + 1):
            allowed = tuple(slot for slot in self.rule(number).slots if slot in active)
            overrides.append((number, LayerRule(allowed, 1)))
        return LayerStack(self.total, 1, 1, tuple(overrides))

    def layer_options(self, palette):
        result = []
        for number in range(1, self.total + 1):
            rule = self.rule(number)
            if rule.slots:
                missing = set(rule.slots) - set(palette.slots)
                if missing:
                    slots = ", ".join(map(str, sorted(missing)))
                    raise ValueError(f"Layer {number} uses unavailable filament slots ({slots}). Edit its layer rule.")
            allowed = tuple(index for index, slot in enumerate(palette.slots) if not rule.slots or slot in rule.slots)
            maximum = rule.maximum
            if maximum is None:
                maximum = DEFAULT_ARTWORK_COLORS if number <= self.artwork else 2
            elif maximum == UNLIMITED_COLORS:
                maximum = len(allowed)
            result.append((allowed, min(maximum, len(allowed))))
        return tuple(result)


DEFAULT_STACK = LayerStack()


@dataclass(frozen=True)
class StackPlan:
    menus: tuple[int, ...]
    changes: int
    error: float
    highlight: int | None
    shadow: int | None


def apply_optics(labels, opaque, returned):
    """Composite a bed-first array of material indices to a face image in linear RGB."""
    result = opaque[labels[..., -1]]
    for layer in range(labels.shape[-1] - 2, -1, -1):
        weight = returned[layer, labels[..., layer]]
        result = opaque[labels[..., layer]] * (1 - weight) + result * weight
    return result


@cache
def menu_options(allowed, maximum):
    choices = [group for size in range(1, min(len(allowed), maximum) + 1) for group in combinations(allowed, size)]
    masks = np.array([sum(1 << color for color in group) for group in choices])
    columns = np.array([group + (group[0],) * (min(len(allowed), maximum) - len(group)) for group in choices])
    return masks, columns, np.array([len(group) > 1 for group in choices])


class StackPlanner:
    """Optimize one layer at a time against the image histogram and the swap budget."""

    def __init__(self, stack, palette, bins, histogram, transitions):
        self.stack = stack
        self.options = stack.layer_options(palette)
        self.transitions = np.where(transitions >= 100, 1000, transitions)
        self.present = histogram > 0
        self.target = bins[self.present]
        self.weights = histogram[self.present] / histogram.sum()
        solid = rgb_colors(f.color for f in palette.filaments)
        self.lightness = srgb_to_lab(solid)[:, 0]
        self.opaque = srgb_to_linear(solid)
        returned = np.repeat([[f.show_through / 100] for f in palette.filaments], 3, axis=1)
        references = {(f.name, f.color, f.show_through): index for index, f in enumerate(CALIBRATED_FILAMENTS)}
        for index, filament in enumerate(palette.filaments):
            if palette.transmission:
                returned[index] = palette.transmission[index]
                continue
            key = (filament.name, filament.color.upper(), filament.show_through)
            reference = index if palette.calibrated else references.get(key)
            if reference is not None:
                measured_opaque, measured_return = calibrated_optics()
                self.opaque[index], returned[index] = measured_opaque[reference], measured_return[reference]
        thickness = np.array([FIRST_LAYER_MM / LAYER_MM] + [1.0] * (stack.total - 1))
        self.returned = returned[None, :, :] ** thickness[:, None, None]
        self.reflectance = self.opaque * (1 - self.returned)
        self.solid_cost = self.weights @ distance_matrix(self.target, srgb_to_lab(linear_to_srgb(self.opaque)))
        self.seed = self.solid_seed()
        self.minimum_changes = self.seed[1]
        self.protected_seeds = None

    def solid_seed(self, face=None):
        """Find the smallest feasible change count, including when layers are locked."""
        count = len(self.opaque)
        changes = np.zeros(count, dtype=np.int16)
        errors = np.zeros(count)
        parents = []
        for layer, (allowed, _) in enumerate(self.options):
            menus = np.array([1 << material if layer or face is None else face for material in range(count)])
            # Only the outgoing color names a state. A protected face can start with either color.
            eligible = [color for color in allowed if layer or face is None or face & (1 << color)]
            costs = changes[:, None] + self.transitions[menus, :, np.arange(count)].T
            costs[:, [color for color in range(count) if color not in eligible]] = 1000
            scores = errors[:, None] + self.solid_cost
            incoming = np.lexsort((np.broadcast_to(scores, costs.shape), costs), axis=0)[0]
            changes = costs[incoming, np.arange(count)]
            errors = scores[incoming, np.arange(count)]
            parents.append(incoming)
        current = int(np.lexsort((errors, changes))[0])
        minimum = int(changes[current])
        labels = []
        for incoming in reversed(parents):
            labels.append(current)
            current = int(incoming[current])
        colors = tuple(reversed(labels))
        menus = tuple(1 << material for material in colors)
        if face is not None:
            menus = (face, *menus[1:])
        return menus, minimum, colors

    def protection_seed(self, budget):
        if self.protected_seeds is None:
            allowed, maximum = self.options[0]
            self.protected_seeds = []
            if maximum >= 2 and self.stack.multicolor_limit:
                for first, second in combinations(allowed, 2):
                    light, dark = sorted((first, second), key=lambda material: -self.lightness[material])
                    if self.lightness[light] - self.lightness[dark] >= DETAIL_LIGHTNESS_GAP:
                        seed = self.solid_seed((1 << light) | (1 << dark))
                        self.protected_seeds.append((light, dark, seed))
            self.protected_seeds.sort(key=lambda item: (-self.lightness[item[0]], self.lightness[item[1]], item[2][1]))
        return next((item for item in self.protected_seeds if item[2][1] <= budget), (None, None, self.seed))

    def color_errors(self, labels, layer):
        """Score possible choices on one layer with the other layer assignments held fixed."""
        upper = np.zeros((len(labels), 3))
        transmission = np.ones_like(upper)
        for index in range(layer):
            upper += transmission * self.reflectance[index, labels[:, index]]
            transmission *= self.returned[index, labels[:, index]]
        if layer == self.stack.total - 1:
            incoming = self.opaque
        else:
            below = self.opaque[labels[:, -1]]
            for index in range(self.stack.total - 2, layer, -1):
                below = self.reflectance[index, labels[:, index]] + below * self.returned[index, labels[:, index]]
            incoming = self.reflectance[layer] + below[:, None, :] * self.returned[layer]
        linear = upper[:, None, :] + transmission[:, None, :] * incoming
        lab = srgb_to_lab(linear_to_srgb(linear.reshape(-1, 3))).reshape(linear.shape)
        return delta_e_2000(self.target[:, None, :], lab).T

    def swap_costs(self, menus, layer, alternatives):
        start = np.zeros(len(self.opaque), dtype=np.int16)
        end = start.copy()
        for menu in menus[:layer]:
            start = (start[:, None] + self.transitions[menu]).min(axis=0)
        for menu in reversed(menus[layer + 1:]):
            end = (self.transitions[menu] + end).min(axis=1)
        return (start[None, :, None] + self.transitions[alternatives] + end).min(axis=(1, 2))

    def choose(self, budget, *, protect):
        if budget < self.minimum_changes:
            raise ValueError(f"Layer settings require at least {self.minimum_changes} filament changes.")
        highlight, shadow, seed = self.protection_seed(budget) if protect else (None, None, self.seed)
        starting_menus, _, colors = seed
        menus = list(starting_menus)
        labels = np.tile(np.asarray(colors, dtype=np.uint8), (len(self.target), 1))
        color_columns = np.arange(len(self.target))
        for layer in (*range(self.stack.total), *reversed(range(self.stack.total))):
            options, choices, multicolor = menu_options(*self.options[layer])
            other_multicolor = sum(menu.bit_count() > 1 for index, menu in enumerate(menus) if index != layer)
            changes = self.swap_costs(menus, layer, options)
            feasible = (changes <= budget) & (other_multicolor + multicolor.astype(int) <= self.stack.multicolor_limit)
            if layer == 0 and highlight is not None:
                required = (1 << highlight) | (1 << shadow)
                feasible &= (options & required) == required
            errors = self.color_errors(labels, layer)
            scores = errors[choices].min(axis=1) @ self.weights
            index = np.lexsort((options, changes, np.where(feasible, scores, np.inf)))[0]
            menus[layer] = int(options[index])
            offered = choices[index]
            labels[:, layer] = offered[errors[offered].argmin(axis=0)]

        changes = int(self.swap_costs(menus, 0, [menus[0]])[0])
        rgb = linear_to_srgb(apply_optics(labels, self.opaque, self.returned))
        error = float(delta_e_2000(self.target, srgb_to_lab(rgb)) @ self.weights)
        recipes = np.zeros((len(self.present), self.stack.total), dtype=np.uint8)
        recipes[self.present] = labels
        return StackPlan(tuple(menus), changes, error, highlight, shadow), recipes

    def composite(self, labels):
        return linear_to_srgb(apply_optics(labels, self.opaque, self.returned))
