"""Replace supported grid stair-steps with shared, printable straight edges."""

from collections import defaultdict
from math import ceil, hypot

import numpy as np
from shapely import STRtree, box, get_num_interior_rings, get_parts, get_type_id, intersects_xy, polygonize, union_all
from shapely.errors import GEOSException
from shapely.geometry import LineString, MultiPoint

from cover_strokes import PRECISION_MM, grid_regions
from print_dimensions import fitted_image_size


MAX_MOVE = 0.40
MIN_LENGTH = 2.0
SAMPLE_SPACING = 0.20
MAX_GAP = 0.50
MIN_CONTRAST = 12.0
MAX_SLOPE = 0.55


class SourceEdges:
    def __init__(self, image, width, depth):
        self.pixels = np.asarray(image)
        self.pixels_per_mm = np.array(image.size) / (width, depth)
        self.probe = max(0.12, 0.55 / min(self.pixels_per_mm))
        self.offsets = np.linspace(-MAX_MOVE, MAX_MOVE, 9)

    def sample(self, points):
        positions = points * self.pixels_per_mm - 0.5
        height, width = self.pixels.shape[:2]
        bounds = np.array((width - 1, height - 1))
        valid = ((positions >= 0) & (positions <= bounds)).all(axis=-1)
        positions = np.clip(positions, 0, bounds)
        lower = positions.astype(np.intp)
        upper = np.minimum(lower + 1, bounds)
        x, y = np.moveaxis(lower, -1, 0)
        next_x, next_y = np.moveaxis(upper, -1, 0)
        dx, dy = np.moveaxis((positions - lower)[..., None], -2, 0)
        near = self.pixels[y, x] * (1 - dx) + self.pixels[y, next_x] * dx
        far = self.pixels[next_y, x] * (1 - dx) + self.pixels[next_y, next_x] * dx
        return np.where(valid[..., None], near * (1 - dy) + far * dy, np.nan)

    def supports(self, start, end, *, corner_arm=False):
        length = hypot(*(end - start))
        tangent = (end - start) / length
        normal = np.array((-tangent[1], tangent[0]))
        count = 2 if corner_arm else max(2, ceil(length / SAMPLE_SPACING))
        fractions = (np.arange(count) + 0.5) / count
        samples = start + fractions[:, None, None] * (end - start) + self.offsets[None, :, None] * normal
        across_probe, along_probe = normal * self.probe, tangent * self.probe
        probes = np.array((across_probe, -across_probe, along_probe, -along_probe))
        across_high, across_low, along_high, along_low = self.sample(samples + probes[:, None, None, :])
        cross, along = across_high - across_low, along_high - along_low
        contrast = np.linalg.norm(cross, axis=-1) / np.sqrt(3)
        drift = np.linalg.norm(along, axis=-1) / np.sqrt(3)
        valid = (contrast >= MIN_CONTRAST) & (drift <= MAX_SLOPE * contrast)
        # Pick the strongest compatible edge at each station. A stable offset
        # accepts a shifted straight edge, but rejects drifting or parallel ones.
        best = np.where(valid, contrast, -np.inf).argmax(axis=1)
        rows = np.arange(count)
        supported = valid[rows, best]
        if supported.mean() < 0.9:
            return False
        selected = self.offsets[best]
        supported &= np.abs(selected - np.median(selected[supported])) <= (0.17 if corner_arm else 0.22)
        if supported.mean() < 0.9:
            return False
        contrast_direction = cross[rows, best]
        reference = np.median(contrast_direction[supported], axis=0)
        supported &= (contrast_direction @ reference) > 0
        gap = np.diff(np.flatnonzero(np.r_[True, supported, True])).max() - 1
        return supported.mean() >= 0.9 and gap * length / count <= MAX_GAP


def shared_edges(labels):
    edges, pairs = [], []
    for y, x in zip(*np.nonzero(labels[:, :-1] != labels[:, 1:]), strict=True):
        edges.append(((x + 1, y), (x + 1, y + 1)))
        pairs.append(tuple(sorted((labels[y, x], labels[y, x + 1]))))
    for y, x in zip(*np.nonzero(labels[:-1] != labels[1:]), strict=True):
        edges.append(((x, y + 1), (x + 1, y + 1)))
        pairs.append(tuple(sorted((labels[y, x], labels[y + 1, x]))))
    return edges, pairs


def boundary_chains(edges, pairs, width, height):
    incident = defaultdict(list)
    for index, (a, b) in enumerate(edges):
        incident[a].append(index)
        incident[b].append(index)
    anchors = {point for point, links in incident.items() if len(links) != 2
               or pairs[links[0]] != pairs[links[-1]] or point[0] in (0, width) or point[1] in (0, height)}
    visited = set()

    def walk(point, edge):
        points, indexes = [point], []
        while edge not in visited:
            visited.add(edge)
            indexes.append(edge)
            a, b = edges[edge]
            point = b if point == a else a
            points.append(point)
            if point in anchors:
                break
            edge = next(link for link in incident[point] if link != edge)
        return points, indexes

    for point in sorted(anchors):
        for edge in incident[point]:
            if edge not in visited:
                yield walk(point, edge)
    for edge, (point, _) in enumerate(edges):
        if edge not in visited:
            yield walk(point, edge)


def polygon_parts(shape):
    return [part for part in get_parts(shape) if part.geom_type == "Polygon" and not part.is_empty]


def topology(shape):
    from shapely import GeometryType, is_empty

    parts = get_parts(shape)
    polygons = parts[(get_type_id(parts) == GeometryType.POLYGON) & ~is_empty(parts)]
    return np.sort(get_num_interior_rings(polygons)).tolist()


def crosses_other_edges(sweep, line, anchors, indexes, lines, tree, previous):
    affected = union_all((sweep, line), grid_size=PRECISION_MM)
    excluded = set(indexes)
    nearby = [lines[index] for index in tree.query(affected, predicate="intersects") if index not in excluded]
    left, top, right, bottom = affected.bounds
    nearby.extend(shape for (x1, y1, x2, y2), shape in previous if x1 <= right and x2 >= left and y1 <= bottom and y2 >= top)
    return any(not affected.intersection(other).difference(anchors).is_empty for other in nearby)


def exchange_strip(first, second, strip):
    originals = first, second
    covered = sum(region.intersection(strip, grid_size=PRECISION_MM).area for region in originals)
    if abs(covered - strip.area) > 1e-6:
        return None
    # Within a strip covered by these two materials, toggle membership on both sides.
    result = tuple(region.symmetric_difference(strip, grid_size=PRECISION_MM) for region in originals)
    if all(region.is_valid and topology(region) == topology(original)
           for region, original in zip(result, originals, strict=True)):
        return result
    return None


def straighten_chain(points, indexes, materials, regions, source, lines, tree, previous, locked):
    supported_arms = {}

    def supports_arm(index):
        if index not in supported_arms:
            supported_arms[index] = source.supports(points[index], points[index + 1], corner_arm=True)
        return supported_arms[index]

    start = 0
    while start < len(indexes) - 2:
        stop = min(start + 24, len(indexes))
        for end in range(stop, start + 2, -1):
            vertices = points[start:end + 1]
            origin, target = vertices[0], vertices[-1]
            dx, dy = target - origin
            length = hypot(dx, dy)
            if not dx or not dy or length < MIN_LENGTH:
                continue
            x, y = (vertices - origin).T
            if np.max(np.abs(dx * y - dy * x)) > MAX_MOVE * length + 1e-9:
                continue
            if (np.any(np.diff(x) * dx < 0) or np.any(np.diff(y) * dy < 0)
                    or not source.supports(origin, target)):
                continue
            moves = np.diff(vertices, axis=0)
            turns = np.flatnonzero(np.any(moves[:-1] != moves[1:], axis=1)) + 1
            if any(supports_arm(start + i - 1) and supports_arm(start + i) for i in turns):
                continue
            line = LineString((origin, target))
            if locked is not None and line.intersects(locked):
                continue
            network = union_all((LineString(vertices), line), grid_size=PRECISION_MM)
            strip = union_all(get_parts(polygonize(get_parts(network))), grid_size=PRECISION_MM)
            if strip.is_empty or (locked is not None and strip.intersects(locked)):
                continue
            anchors = MultiPoint((origin, target))
            if crosses_other_edges(strip, line, anchors, indexes[start:end], lines, tree, previous):
                continue
            first, second = (regions[material] for material in materials)
            replacement = exchange_strip(first, second, strip)
            if replacement is None:
                continue
            for material, region in zip(materials, replacement, strict=True):
                regions[material] = region
            previous.append((strip.bounds, strip))
            start = end
            break
        else:
            start += 1


def follow_source_edges(labels, image, width, locked=None, *, depth=None):
    edges, pairs = shared_edges(labels)
    if not edges:
        return None
    rows, columns = labels.shape
    depth = width * rows / columns if depth is None else depth
    cell = (width / columns, depth / rows)
    lines = [LineString(np.array(edge) * cell) for edge in edges]
    tree = STRtree(lines)
    source = SourceEdges(image, width, depth)
    previous = []
    try:
        regions = grid_regions(labels, width, depth=depth)
        for points, indexes in boundary_chains(edges, pairs, columns, rows):
            if len(indexes) >= 3:
                straighten_chain(np.array(points) * cell, indexes, pairs[indexes[0]], regions,
                                 source, lines, tree, previous, locked)
        if previous:
            # Strip overlays insert collinear vertices at every former grid
            # step. Remove those exact subdivisions before triangulation.
            regions = {material: region.simplify(0) for material, region in regions.items()}
            canvas = box(0, 0, width, depth)
            combined = union_all(list(regions.values()), grid_size=PRECISION_MM)
            if (abs(sum(region.area for region in regions.values()) - canvas.area) <= 0.001
                    and combined.symmetric_difference(canvas, grid_size=PRECISION_MM).area <= 0.001):
                return regions
    except GEOSException:
        # A precision or overlay failure leaves the verified grid geometry usable.
        return None
    return None


def surface_labels(top, regions, width, preview_side=480, *, depth=None):
    rows, columns = top.shape
    depth = width * rows / columns if depth is None else depth
    view_width, view_height = fitted_image_size((width, depth), preview_side)
    x_centers = (np.arange(view_width) + 0.5) * width / view_width
    y_centers = (np.arange(view_height) + 0.5) * depth / view_height
    indices = (np.floor(y_centers * rows / depth).astype(np.intp),
               np.floor(x_centers * columns / width).astype(np.intp))
    labels = top[np.ix_(*indices)].copy()
    for material, polygons in regions:
        for area in polygons:
            left, top_edge, right, bottom = area.bounds
            x = np.flatnonzero((x_centers >= left) & (x_centers <= right))
            y = np.flatnonzero((y_centers >= top_edge) & (y_centers <= bottom))
            hit = intersects_xy(area, x_centers[x][None, :], y_centers[y][:, None])
            row, column = np.nonzero(hit)
            labels[y[row], x[column]] = material
    return labels, indices
