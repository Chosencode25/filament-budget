"""Protected paths for the supplied Ride the Lightning artwork."""

import json
from collections import defaultdict
from pathlib import Path

import numpy as np
from shapely import Polygon, box, contains_xy, get_parts, point_on_surface, polygonize, set_precision, union_all
from shapely.affinity import scale
from shapely.geometry import LineString, shape

from print_dimensions import WIDTH_MM, fitted_image_size
from regions import small_regions


PRECISION_MM = 0.001
STROKE_WIDTH_MM = 0.42
SMALL_ISLAND_CELLS = 9


def grid_polygons(labels, material, width, *, depth=None):
    return grid_regions(labels == material, width, depth=depth).get(True, Polygon())


def grid_regions(labels, width, *, depth=None):
    """Build all material outlines from runs, merging repeated rows of each run."""
    height, columns = labels.shape
    depth = width * height / columns if depth is None else depth
    step_x, step_y = width / columns, depth / height
    changes = labels[:, :-1] != labels[:, 1:]
    if not changes.any() and np.all(labels[:, 0] == labels[0, 0]):
        return {int(labels[0, 0]): box(0, 0, width, depth)}
    rectangles = defaultdict(list)
    active = {}

    def finish(key, start, stop):
        material, left, right = key
        rectangles[material].append((left * step_x, start * step_y, right * step_x, stop * step_y))

    for y, row in enumerate(changes):
        edges = [0, *(np.flatnonzero(row) + 1).tolist(), columns]
        current = {}
        for left, right in zip(edges, edges[1:]):
            key = int(labels[y, left]), left, right
            current[key] = active.pop(key, y)
        for key, start in active.items():
            finish(key, start, y)
        active = current
    for key, start in active.items():
        finish(key, start, height)
    return {material: union_all(box(*np.asarray(bounds).T), grid_size=PRECISION_MM)
            for material, bounds in rectangles.items()}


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


def lettering_shape(image, bounds, width, depth=None):
    """Isolate light glyphs within a tight selection, preserving enclosed holes."""
    pixels = np.asarray(image.convert("L"))
    step_x = width / image.width
    step_y = step_x if depth is None else depth / image.height
    left, top, right, bottom = np.rint(np.asarray(bounds) / (step_x, step_y, step_x, step_y)).astype(int)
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
    parts = [piece for piece in get_parts(grid_polygons(mask, True, width, depth=depth)) if piece.area > 0.06]
    result = union_all(parts).simplify(0.07, preserve_topology=True).buffer(0.055, quad_segs=2)
    if result.is_empty:
        raise ValueError("No printable lettering was found in that selection.")
    return result


class ProtectedDetails:
    def __init__(self, width, lines, lettering, *, depth=None):
        self.width = width
        self.depth = width if depth is None else depth
        self.canvas = box(0, 0, width, self.depth)
        self.lines, self.title = lines, lettering
        self.core = set_precision(self.canvas.intersection(lines.union(lettering)), PRECISION_MM)
        # Clear original white fragments immediately around the hand-drawn
        # silhouette so they cannot widen it or close an opening in a letter.
        self.title_margin = set_precision(self.canvas.intersection(lettering.buffer(0.45, quad_segs=2)), PRECISION_MM)
        margin = lines.buffer(0.24, quad_segs=2).union(self.title_margin)
        self.margin = set_precision(self.canvas.intersection(margin), PRECISION_MM)
        self.bolt_margin = self.margin.difference(self.title_margin, grid_size=PRECISION_MM)
        self.preview_size = fitted_image_size((width, self.depth), 480)
        sx, sy = self.preview_size
        x = ((np.arange(sx) + 0.5) * width / sx)[None, :]
        y = ((np.arange(sy) + 0.5) * self.depth / sy)[:, None]
        self.core_pixels = contains_xy(self.core, x, y)
        self.margin_pixels = contains_xy(self.margin, x, y)
        self.title_pixels = contains_xy(self.title_margin, x, y)

    def geometry(self, top, alternate, dark, *, outlines=None, highlight=0):
        """Partition the full top plane into disjoint printable filament regions."""
        materials = sorted(set(top.flat) | set(alternate.flat) | {highlight, dark})
        original_regions = outlines
        if original_regions is None:
            original_regions = grid_regions(top, self.width, depth=self.depth)
        alternate_regions = grid_regions(alternate, self.width, depth=self.depth)
        result = []
        for material in materials:
            original = original_regions.get(material, Polygon())
            outside = original.difference(self.margin, grid_size=PRECISION_MM)
            if material == highlight:
                inside = self.core
            else:
                inside = alternate_regions.get(material, Polygon()).intersection(self.bolt_margin, grid_size=PRECISION_MM)
                if material == dark:
                    inside = inside.union(self.title_margin, grid_size=PRECISION_MM)
                inside = inside.difference(self.core, grid_size=PRECISION_MM)
            area = outside.union(inside, grid_size=PRECISION_MM)
            polygons = [part for part in get_parts(area) if part.geom_type == "Polygon" and not part.is_empty]
            if polygons:
                result.append((int(material), polygons))
        if self.covers_canvas(result):
            return result

        # Node all input boundaries together when separate snap-rounded overlays disagree.
        boundaries = [self.canvas.boundary, self.margin.boundary, self.core.boundary, self.title_margin.boundary]
        boundaries.extend(area.boundary for area in (*original_regions.values(), *alternate_regions.values()))
        lines = get_parts(union_all(boundaries, grid_size=PRECISION_MM))
        faces = get_parts(polygonize(lines))
        points = point_on_surface(faces)
        x = np.array([point.x for point in points])
        y = np.array([point.y for point in points])
        indices = (np.minimum((y * top.shape[0] / self.depth).astype(np.intp), top.shape[0] - 1),
                   np.minimum((x * top.shape[1] / self.width).astype(np.intp), top.shape[1] - 1))
        labels = top[indices].copy()
        if outlines is not None:
            for material, area in original_regions.items():
                labels[contains_xy(area, x, y)] = material
        margin = contains_xy(self.margin, x, y)
        labels[margin] = alternate[indices][margin]
        labels[contains_xy(self.title_margin, x, y)] = dark
        labels[contains_xy(self.core, x, y)] = highlight
        result = [(int(material), list(get_parts(union_all(faces[labels == material], grid_size=PRECISION_MM))))
                  for material in np.unique(labels)]
        if not self.covers_canvas(result):
            raise ValueError("The protected top layer did not cover the full print area.")
        return result

    def covers_canvas(self, regions):
        parts = [part for _, polygons in regions for part in polygons]
        if abs(sum(part.area for part in parts) - self.canvas.area) > 0.001:
            return False
        combined = union_all(parts, grid_size=PRECISION_MM)
        return self.canvas.symmetric_difference(combined, grid_size=PRECISION_MM).area <= 0.001

    def preview_indices(self, layers):
        width, height = self.preview_size
        return np.ix_(np.arange(height) * layers.shape[0] // height, np.arange(width) * layers.shape[1] // width)

    def preview(self, layers, top, alternate, dark, colors):
        at = self.preview_indices(layers)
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


def details_from_marks(width, image, marks, preset, *, depth=None):
    lines = [preset.lines] if preset else []
    lettering = [preset.title] if preset else []
    scale_factor = max(width, depth or width) / WIDTH_MM
    for kind, points in marks:
        if kind == "line":
            trace = scale(LineString(points), scale_factor, scale_factor, origin=(0, 0)).simplify(0.12)
            lines.append(trace.buffer(STROKE_WIDTH_MM / 2, quad_segs=2))
        else:
            lettering.append(lettering_shape(image, np.asarray(points) * scale_factor, width, depth))
    if not marks:
        return preset
    return ProtectedDetails(width, union_all(lines) if lines else Polygon(),
                            union_all(lettering) if lettering else Polygon(), depth=depth)
