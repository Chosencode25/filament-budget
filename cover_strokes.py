"""Protected paths for the supplied Ride the Lightning artwork."""

import json
from pathlib import Path

import numpy as np
from shapely import Polygon, box, contains_xy, get_parts, set_precision, union_all
from shapely.affinity import scale
from shapely.geometry import LineString, shape

from regions import small_regions


PRECISION_MM = 0.001
STROKE_WIDTH_MM = 0.42
SMALL_ISLAND_CELLS = 9


def grid_polygons(labels, material, width):
    step = width / labels.shape[0]
    rectangles = []
    for y, row in enumerate(labels == material):
        edges = np.flatnonzero(np.diff(np.pad(row, 1)))
        rectangles.extend(box(left * step, y * step, right * step, (y + 1) * step)
                          for left, right in edges.reshape(-1, 2))
    return union_all(rectangles, grid_size=PRECISION_MM)


def merge_islands(top, limit=SMALL_ISLAND_CELLS, *, preserve_wordmark=False):
    """Merge small four-connected islands into the region sharing most of their edge."""
    result = top.copy()
    for cells, edges in small_regions(top, limit):
        # Keep larger details in the original band wordmark at the top.
        rows, columns = cells.T
        if preserve_wordmark and len(cells) > 3 and rows.min() + 1 <= top.shape[0] * 0.36:
            continue
        result[rows, columns] = edges.argmax()
    return result


def lettering_shape(image, bounds, width):
    """Isolate light glyphs within a tight selection, preserving enclosed holes."""
    pixels = np.asarray(image.convert("L"))
    step = width / image.width
    left, top, right, bottom = np.rint(np.asarray(bounds) / step).astype(int)
    selection = pixels[top:bottom, left:right]
    if not selection.size or np.ptp(selection.astype(np.int16)) < 30:
        raise ValueError("Select light lettering and a little of its darker background.")
    levels = np.arange(256)
    counts = np.bincount(selection.ravel(), minlength=256)
    fractions = np.cumsum(counts) / counts.sum()
    means = np.cumsum(counts * levels) / counts.sum()
    separation = np.zeros(256)
    denominator = fractions * (1 - fractions)
    np.divide((means[-1] * fractions - means) ** 2, denominator,
              out=separation, where=denominator > 0)
    mask = np.zeros(pixels.shape, dtype=bool)
    mask[top:bottom, left:right] = selection > separation.argmax()
    parts = [piece for piece in get_parts(grid_polygons(mask, True, width)) if piece.area > 0.06]
    result = union_all(parts).simplify(0.07, preserve_topology=True).buffer(0.055, quad_segs=2)
    if result.is_empty:
        raise ValueError("No printable lettering was found in that selection.")
    return result


class ProtectedDetails:
    def __init__(self, width, lines, lettering):
        self.width = width
        self.canvas = box(0, 0, width, width)
        self.lines, self.title = lines, lettering
        self.core = set_precision(self.canvas.intersection(lines.union(lettering)), PRECISION_MM)
        # Clear original white fragments immediately around the hand-drawn
        # silhouette so they cannot widen it or close an opening in a letter.
        self.title_margin = set_precision(self.canvas.intersection(lettering.buffer(0.45, quad_segs=2)), PRECISION_MM)
        margin = lines.buffer(0.24, quad_segs=2).union(self.title_margin)
        self.margin = set_precision(self.canvas.intersection(margin), PRECISION_MM)
        self.bolt_margin = self.margin.difference(self.title_margin, grid_size=PRECISION_MM)
        self.preview_size = 480
        coords = (np.arange(self.preview_size) + 0.5) * width / self.preview_size
        self.core_pixels = contains_xy(self.core, coords[None, :], coords[:, None])
        self.margin_pixels = contains_xy(self.margin, coords[None, :], coords[:, None])
        self.title_pixels = contains_xy(self.title_margin, coords[None, :], coords[:, None])

    def geometry(self, top, alternate, dark, *, outlines=None):
        """Partition the full top plane into disjoint printable filament regions."""
        materials = sorted(set(top.flat) | set(alternate.flat) | {0, dark})
        result = []
        for material in materials:
            original = grid_polygons(top, material, self.width) if outlines is None else outlines.get(material, Polygon())
            outside = original.difference(self.margin, grid_size=PRECISION_MM)
            if material == 0:
                inside = self.core
            else:
                inside = grid_polygons(alternate, material, self.width).intersection(self.bolt_margin, grid_size=PRECISION_MM)
                if material == dark:
                    inside = inside.union(self.title_margin, grid_size=PRECISION_MM)
                inside = inside.difference(self.core, grid_size=PRECISION_MM)
            area = outside.union(inside, grid_size=PRECISION_MM)
            polygons = [part for part in get_parts(area) if part.geom_type == "Polygon" and not part.is_empty]
            if polygons:
                result.append((int(material), polygons))
        parts = [part for _, polygons in result for part in polygons]
        combined = union_all(parts, grid_size=PRECISION_MM)
        if (abs(sum(part.area for part in parts) - self.canvas.area) > 0.001
                or self.canvas.symmetric_difference(combined, grid_size=PRECISION_MM).area > 0.001):
            raise ValueError("The protected top layer did not cover the full print area.")
        return result

    def preview(self, layers, top, alternate, dark, colors):
        samples = (np.arange(self.preview_size) * layers.shape[0] // self.preview_size)
        at = np.ix_(samples, samples)
        recipe = layers[at].copy()
        recipe[:, :, 3] = np.where(self.margin_pixels, alternate[at], top[at])
        recipe[self.title_pixels, 3] = dark
        recipe[self.core_pixels, 3] = 0
        backing = (recipe[:, :, 0] == colors.shape[1] - 1).astype(np.intp)
        return colors[backing, recipe[:, :, 3], recipe[:, :, 2], recipe[:, :, 1]]


class CoverStrokes(ProtectedDetails):
    def __init__(self, width):
        data = json.loads(Path(__file__).with_name("album-cover-strokes.json").read_text())
        factor = width / 316
        self.centerline = scale(LineString(data["bolt"]), factor, factor, origin=(0, 0))
        title = scale(shape(data["title"]), factor, factor, origin=(0, 0)).buffer(0.055, quad_segs=2)
        super().__init__(width, self.centerline.buffer(STROKE_WIDTH_MM / 2, quad_segs=2), title)


def details_from_marks(width, image, marks, preset):
    lines = [preset.lines] if preset else []
    lettering = [preset.title] if preset else []
    for kind, points in marks:
        if kind == "line":
            trace = LineString(points).simplify(0.12)
            lines.append(trace.buffer(STROKE_WIDTH_MM / 2, quad_segs=2))
        else:
            lettering.append(lettering_shape(image, points, width))
    if not marks:
        return preset
    return ProtectedDetails(width, union_all(lines) if lines else Polygon(),
                            union_all(lettering) if lettering else Polygon())
