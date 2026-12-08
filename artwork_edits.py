"""Non-destructive color adjustments and normalized brush masks."""

from dataclasses import dataclass
from math import isfinite

import numpy as np
from PIL import Image, ImageEnhance


CONTROLS = (("brightness", "Brightness", 100), ("contrast", "Contrast", 100),
            ("saturation", "Saturation", 100), ("hue", "Hue", 180), ("tint", "Tint", 100))


@dataclass(frozen=True)
class Adjustments:
    brightness: int = 0
    contrast: int = 0
    saturation: int = 0
    hue: int = 0
    tint: int = 0

    def __post_init__(self):
        for field, _, limit in CONTROLS:
            value = getattr(self, field)
            if type(value) is not int or not -limit <= value <= limit:
                raise ValueError("Invalid artwork adjustment.")


NEUTRAL = Adjustments()


@dataclass(frozen=True)
class Stroke:
    points: tuple
    radius: float
    feather: float
    strength: float
    erase: bool = False

    def __post_init__(self):
        if (not self.points or not 0 < self.radius <= 0.5
                or not 0 <= self.feather <= 1 or not 0 <= self.strength <= 1
                or type(self.erase) is not bool
                # Old projects can contain strokes that start outside the cropped artwork.
                or any(len(point) != 2 or not all(isfinite(v) and -160 <= v <= 161 for v in point)
                       for point in self.points)):
            raise ValueError("Invalid artwork brush stroke.")


@dataclass(frozen=True)
class ArtworkGroup:
    name: str
    adjustments: Adjustments = NEUTRAL
    strokes: tuple = ()

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Invalid artwork group name.")


@dataclass(frozen=True)
class ArtworkEdits:
    whole: Adjustments = NEUTRAL
    groups: tuple = ()  # Highest priority first.

    @classmethod
    def decode(cls, data):
        groups = []
        for group in data["groups"]:
            strokes = tuple(Stroke(tuple(map(tuple, stroke["points"])), stroke["radius"], stroke["feather"],
                                   stroke["strength"], stroke["erase"]) for stroke in group["strokes"])
            groups.append(ArtworkGroup(group["name"], Adjustments(**group["adjustments"]), strokes))
        return cls(Adjustments(**data["whole"]), tuple(groups))


NO_ARTWORK_EDITS = ArtworkEdits()


def paint_segment(mask, start, end, stroke):
    """Union a stroke segment into a coverage buffer using distance to its centerline."""
    height, width = mask.shape
    radius = stroke.radius * max(width, height)
    ax, ay = start[0] * width, start[1] * height
    bx, by = end[0] * width, end[1] * height
    x0, x1 = max(0, int(min(ax, bx) - radius)), min(width, int(max(ax, bx) + radius) + 1)
    y0, y1 = max(0, int(min(ay, by) - radius)), min(height, int(max(ay, by) + radius) + 1)
    if x0 >= x1 or y0 >= y1:
        return
    x = np.arange(x0, x1)[None, :] + 0.5 - ax
    y = np.arange(y0, y1)[:, None] + 0.5 - ay
    dx, dy = bx - ax, by - ay
    if dx or dy:
        along = np.clip((x * dx + y * dy) / (dx * dx + dy * dy), 0, 1)
        x, y = x - along * dx, y - along * dy
    distance = np.hypot(x, y) / radius
    if stroke.feather:
        coverage = np.clip((1 - distance) / stroke.feather, 0, 1)
        coverage = coverage * coverage * (3 - 2 * coverage)
    else:
        coverage = distance < 1
    area = mask[y0:y1, x0:x1]
    np.maximum(area, coverage * stroke.strength, out=area)


def combine_coverage(mask, stroke_mask, erase):
    return mask * (1 - stroke_mask) if erase else mask + (1 - mask) * stroke_mask


def group_mask(strokes, size):
    mask = np.zeros((size[1], size[0]), dtype=np.float32)
    for stroke in strokes:
        if not stroke.strength:
            continue
        painted = np.zeros_like(mask)
        previous = stroke.points[0]
        for point in stroke.points:
            paint_segment(painted, previous, point, stroke)
            previous = point
        mask = combine_coverage(mask, painted, stroke.erase)
    return mask


def adjust(image, sliders):
    for amount, enhancement in ((sliders.brightness, ImageEnhance.Brightness),
                                (sliders.contrast, ImageEnhance.Contrast),
                                (sliders.saturation, ImageEnhance.Color)):
        if amount:
            image = enhancement(image).enhance(1 + amount / 100)
    if sliders.hue:
        hsv = np.array(image.convert("HSV"))
        hsv[..., 0] = (hsv[..., 0].astype(np.int16) + round(sliders.hue * 256 / 360)) % 256
        image = Image.frombytes("HSV", image.size, hsv.tobytes()).convert("RGB")
    if sliders.tint:
        rgb = np.asarray(image, dtype=np.float32)
        shift = sliders.tint * 0.5
        image = Image.fromarray(np.clip(np.rint(rgb + [shift / 2, -shift, shift / 2]), 0, 255).astype(np.uint8))
    return image


def apply_artwork_edits(image, edits):
    base = adjust(image, edits.whole)
    output = base
    for group in reversed(edits.groups):
        if not group.strokes:
            continue
        target = adjust(base, group.adjustments)
        coverage = group_mask(group.strokes, image.size)
        alpha = Image.fromarray(np.rint(coverage * 255).astype(np.uint8))
        output = Image.composite(target, output, alpha)
    return output
