"""Generate the ordered layer recipes for the selected filaments."""

from dataclasses import asdict, dataclass
from functools import cache
from itertools import product
import json
from math import isfinite
from pathlib import Path
import re

import numpy as np

from color_math import linear_to_srgb, srgb_to_lab, srgb_to_linear
from print_dimensions import FIRST_LAYER_MM, LAYER_MM


DEFAULT_SLOTS = (1, 4, 3, 2)
MAX_FILAMENTS = 9
DEFAULT_SHOW_THROUGH = 70.0
HEX_COLOR = re.compile(r"#[0-9a-f]{6}", re.IGNORECASE)


@cache
def layer_recipes(count):
    backings = (0, count - 1) if count > 1 else (0,)
    colors = range(count)
    return np.array([(base, bottom, middle, top) for base, top, middle, bottom
                     in product(backings, colors, colors, colors)], dtype=np.uint8)


RECIPES = layer_recipes(len(DEFAULT_SLOTS))


@dataclass(frozen=True)
class Filament:
    slot: int
    name: str
    color: str
    show_through: float = DEFAULT_SHOW_THROUGH

    def __post_init__(self):
        if type(self.slot) is not int or self.slot < 1:
            raise ValueError("Choose a positive slicer slot number.")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Enter a name for each filament.")
        if not isinstance(self.color, str) or not HEX_COLOR.fullmatch(self.color):
            raise ValueError("Choose a valid RGB color for each filament.")
        if not isfinite(self.show_through) or not 0 <= self.show_through <= 100:
            raise ValueError("Show-through must be between 0 and 100 percent.")


def rgb_colors(colors):
    return np.array([tuple(bytes.fromhex(color[1:])) for color in colors], dtype=np.uint8)


@dataclass(frozen=True)
class FilamentPalette:
    filaments: tuple
    calibrated: bool = False
    measurements: tuple = ()
    transmission: tuple = ()
    uneven_samples: tuple | None = None

    def __post_init__(self):
        if self.uneven_samples is not None and (not self.measurements or
                any(type(i) is not int or not 0 <= i < 160 for i in self.uneven_samples)):
            raise ValueError("Invalid calibration sample locations.")
        if not 1 <= len(self.filaments) <= MAX_FILAMENTS or len(set(self.slots)) != len(self.slots):
            raise ValueError(f"Select 1 to {MAX_FILAMENTS} distinct slicer slots.")
        if self.measurements or self.transmission:
            if (self.calibrated or len(self.filaments) != 4 or len(self.measurements) != len(RECIPES)
                    or not all(HEX_COLOR.fullmatch(color) for color in self.measurements)
                    or len(self.transmission) != 4
                    or any(len(row) != 3 or not all(0 <= value <= 1 for value in row)
                           for row in self.transmission)):
                raise ValueError("Invalid four-filament calibration.")
        if self.calibrated:
            if len(self.filaments) != len(DEFAULT_SLOTS):
                raise ValueError("The measured map belongs to the original filament set.")
            for filament, reference in zip(self.filaments, CALIBRATED_FILAMENTS, strict=True):
                if (filament.color.upper(), filament.show_through) != (reference.color, reference.show_through):
                    raise ValueError("The measured map belongs to the original filament set.")

    @classmethod
    def custom(cls, filaments):
        filaments = tuple(filaments)
        if not 1 <= len(filaments) <= MAX_FILAMENTS:
            raise ValueError(f"Select 1 to {MAX_FILAMENTS} filaments.")
        lightness = srgb_to_lab(rgb_colors(f.color for f in filaments))[:, 0]
        order = np.argsort(-lightness, kind="stable")
        # Place the lightest and darkest filaments at the ends for backing.
        return cls(tuple(filaments[index] for index in order))

    @property
    def slots(self):
        return tuple(filament.slot for filament in self.filaments)

    @property
    def names(self):
        return tuple(filament.name for filament in self.filaments)

    def encode(self):
        return json.dumps({"version": 1, "filaments": [asdict(f) for f in self.filaments],
                           "calibrated": self.calibrated, "measurements": self.measurements,
                           "transmission": self.transmission, "uneven_samples": self.uneven_samples})

    @classmethod
    def decode(cls, document):
        try:
            values = json.loads(document)
            if values["version"] != 1:
                raise ValueError("Unknown palette format")
            filaments = tuple(Filament(**entry) for entry in values["filaments"])
            if values.get("measurements") or values.get("transmission"):
                uneven = values.get("uneven_samples")
                return cls(filaments, measurements=tuple(values["measurements"]),
                           uneven_samples=None if uneven is None else tuple(uneven),
                           transmission=tuple(tuple(row) for row in values["transmission"]))
            if values.get("calibrated", False):
                return cls(filaments, calibrated=True)
            return cls.custom(filaments)
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("The project contains an invalid filament map.") from error


CALIBRATED_FILAMENTS = (
    # Preserve the bundled measured preset and its saved-project representation.
    Filament(1, "White", "#EFF0F1", show_through=18.0),
    Filament(4, "Interstellar Violet", "#37077A", show_through=18.0),
    Filament(3, "Blue", "#003594", show_through=18.0),
    Filament(2, "Black", "#212721", show_through=18.0),
)
DEFAULT_PALETTE = FilamentPalette(CALIBRATED_FILAMENTS, calibrated=True)


@cache
def calibrated_map():
    lookup = json.loads(Path(__file__).with_name("calibrated-palette.json").read_text())
    return rgb_colors(lookup["white" if base == 0 else "black"][top][middle][bottom]
                      for base, bottom, middle, top in RECIPES)


def generate_map(palette):
    if palette.measurements:
        return rgb_colors(palette.measurements)
    face_thickness = FIRST_LAYER_MM / LAYER_MM
    if palette.calibrated:
        return calibrated_face_map(face_thickness)
    recipes = layer_recipes(len(palette.filaments))
    solid = srgb_to_linear(rgb_colors(p.color for p in palette.filaments))
    show_through = np.array([p.show_through / 100 for p in palette.filaments])[:, None]
    result = solid[recipes[:, 0]]
    for layer in range(1, 4):
        material = recipes[:, layer]
        weight = show_through[material] ** (face_thickness if layer == 3 else 1.0)
        result = solid[material] * (1 - weight) + result * weight
    return linear_to_srgb(result)


@cache
def calibrated_optics():
    optics = json.loads(Path(__file__).with_name("calibrated-optics.json").read_text())
    returned = np.asarray(optics["return_linear_rgb"])
    reflected = np.asarray(optics["reflection_linear_rgb"])
    opaque = np.divide(reflected, 1 - returned, out=np.zeros_like(reflected), where=returned < 1)
    return opaque, returned


@cache
def calibrated_face_map(face_thickness):
    if face_thickness == 1:
        return calibrated_map()
    opaque, returned = calibrated_optics()
    face = RECIPES[:, -1]
    # The original map already includes one 0.08 mm pass. Apply the fitted
    # optical model to the remaining thickness in front of that stack.
    extra_return = returned[face] ** (face_thickness - 1)
    return linear_to_srgb(srgb_to_linear(calibrated_map()) * extra_return + opaque[face] * (1 - extra_return))
