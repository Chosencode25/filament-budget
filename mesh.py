"""Convert the registered filament masks into closed triangle meshes."""

from collections import defaultdict

import numpy as np

from print_dimensions import WIDTH_MM, Z_LEVELS


CELL_FACES = (
    ((-1, 0, 0), ((0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0))),
    ((1, 0, 0), ((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1))),
    ((0, -1, 0), ((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1))),
    ((0, 1, 0), ((0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0))),
    ((0, 0, -1), ((0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0))),
    ((0, 0, 1), ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1))),
)


def rectangles(mask):
    """Join identical horizontal runs in consecutive rows of an exposed plane."""
    transitions = np.diff(np.pad(mask, ((0, 0), (1, 1))), axis=1)
    active = {}
    for row, changes in enumerate(transitions):
        current = {}
        ends = np.flatnonzero(changes).tolist()
        for span in zip(ends[::2], ends[1::2], strict=True):
            current[span] = active.pop(span, row)
        for (left, right), start in active.items():
            yield left, start, right, row
        active = current
    for (left, right), start in active.items():
        yield left, start, right, len(mask)


def boundary_faces(occupied):
    """Merge exposed cells on each plane and split edges at shared corners."""
    padded = np.pad(occupied, 1)
    corners = np.zeros(tuple(size + 1 for size in occupied.shape), dtype=bool)
    panels = []
    for offset, template in CELL_FACES:
        slices = tuple(slice(1 + delta, 1 + delta + size)
                       for delta, size in zip(offset, occupied.shape, strict=True))
        exposed = occupied & ~padded[slices]
        axis = next(i for i, delta in enumerate(offset) if delta)
        planes = np.moveaxis(exposed, axis, 0)
        for level in np.flatnonzero(planes.any(axis=(1, 2))).tolist():
            for left, bottom, right, top in rectangles(planes[level]):
                low = [bottom, left]
                high = [top, right]
                low.insert(axis, level)
                high.insert(axis, level + 1)
                bounds = low, high
                points = [tuple(bounds[side][i] for i, side in enumerate(corner)) for corner in template]
                for point in points:
                    corners[point] = True
                panels.append((points, low, high))

    # A long edge may meet several shorter edges. Give both sides the same
    # subdivision so the final triangles share edges without T-junctions.
    for points, low, high in panels:
        perimeter = []
        for start, end in zip(points, points[1:] + points[:1], strict=True):
            perimeter.append(start)
            for axis in range(3):
                if abs(end[axis] - start[axis]) <= 1:
                    continue
                direction = 1 if end[axis] > start[axis] else -1
                line = list(start)
                first = start[axis] + direction
                line[axis] = slice(first, end[axis], direction)
                for distance in np.flatnonzero(corners[tuple(line)]).tolist():
                    line[axis] = first + direction * distance
                    perimeter.append(tuple(line))
        yield perimeter, low, high


def make_mesh(occupied, z_levels=Z_LEVELS, width=WIDTH_MM, *, depth=None):
    points = []
    faces = []
    bounds = []
    edge_uses = defaultdict(list)
    for perimeter, low, high in boundary_faces(occupied):
        first = len(points)
        points.extend(perimeter)
        face = list(range(first, len(points)))
        for start, end in zip(face, face[1:] + face[:1], strict=True):
            a, b = points[start], points[end]
            edge_uses[min(a, b), max(a, b)].append((len(faces), start, end))
        faces.append(face)
        bounds.append((low, high))

    parents = list(range(len(points)))

    def find(vertex):
        while parents[vertex] != vertex:
            parents[vertex] = parents[parents[vertex]]
            vertex = parents[vertex]
        return vertex

    def pair(first, second):
        _, a, b = first
        _, c, d = second
        assert points[a] == points[d] and points[b] == points[c]
        parents[find(a)] = find(d)
        parents[find(b)] = find(c)

    split_edges = []
    for ends, uses in edge_uses.items():
        if len(uses) == 2:
            pair(*uses)
            continue
        # Diagonally touching solids need separate edge fans. Clamp the
        # segment's low endpoint to each panel's occupied cell range.
        assert len(uses) == 4
        by_cell = defaultdict(list)
        for use in uses:
            low, high = bounds[use[0]]
            cell = tuple(min(max(value, lower), upper - 1)
                         for value, lower, upper in zip(ends[0], low, high, strict=True))
            by_cell[cell].append(use)
        assert len(by_cell) == 2
        for matching in by_cell.values():
            pair(*matching)
            split_edges.append((ends, matching))

    depth = width if depth is None else depth
    step_x, step_y = width / occupied.shape[0], depth / occupied.shape[1]

    def world(point):
        x, y, z = point
        return x * step_x, y * step_y, z_levels[z]

    indices, vertices, triangles = {}, [], []
    for corner, point in enumerate(points):
        root = find(corner)
        if root not in indices:
            indices[root] = len(vertices)
            vertices.append(world(point))

    midpoints = {}
    for ends, matching in split_edges:
        a, b = (world(point) for point in ends)
        index = len(vertices)
        vertices.append(tuple((first + second) / 2 for first, second in zip(a, b, strict=True)))
        for _, start, _ in matching:
            midpoints[start] = index

    for face in faces:
        perimeter = []
        for corner in face:
            perimeter.append(indices[find(corner)])
            if corner in midpoints:
                perimeter.append(midpoints[corner])
        if len(perimeter) == 4:
            a, b, c, d = perimeter
            triangles.extend(((a, b, c), (a, c, d)))
        else:
            # A center fan retains every subdivision, even on collinear edges.
            center = len(vertices)
            coordinates = [vertices[index] for index in perimeter]
            vertices.append(tuple((min(axis) + max(axis)) / 2 for axis in zip(*coordinates, strict=True)))
            triangles.extend((center, start, end) for start, end in zip(perimeter, perimeter[1:] + perimeter[:1], strict=True))
    return vertices, triangles


def verify_mesh(vertices, triangles, occupied, z_levels=Z_LEVELS, width=WIDTH_MM, *, depth=None):
    depth = width if depth is None else depth
    cell_area = (width / occupied.shape[0]) * (depth / occupied.shape[1])
    expected = cell_area * np.sum(occupied.sum(axis=(0, 1)) * np.diff(z_levels))
    return verify_volume(vertices, triangles, expected)


def verify_volume(vertices, triangles, expected):
    faces = np.asarray(triangles, dtype=np.int64)
    count = len(vertices)
    assert faces.min() >= 0 and faces.max() < count
    # Encode directed edges as integers so sorting checks both winding and
    # manifold edge use without a Python dictionary entry for every edge.
    following = faces[:, (1, 2, 0)]
    directed = np.sort((faces * count + following).ravel())
    reversed_edges = np.sort((following * count + faces).ravel())
    assert np.all(directed[:-1] != directed[1:]) and np.array_equal(directed, reversed_edges)
    a, b, c = np.asarray(vertices)[faces].transpose(1, 0, 2)
    assert np.all(np.linalg.norm(np.cross(b - a, c - a), axis=1) > 0)
    measured = np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6
    assert np.isclose(measured, expected)
    return measured


def make_face_mesh(polygons, z_levels=Z_LEVELS, width=WIDTH_MM, *, depth=None):
    from shapely import constrained_delaunay_triangles, get_parts, orient_polygons
    from shapely.affinity import scale

    low, high = z_levels[:2]
    depth = width if depth is None else depth
    vertices, triangles = [], []
    for area in polygons:
        # Mirror X for the bed-facing artwork. The image coordinate system
        # points down in Y, so its rows are reversed for printer coordinates.
        area = orient_polygons(scale(area, -1, -1, origin=(width / 2, depth / 2)))
        faces = [tuple(face.exterior.coords[:3])
                 for face in get_parts(orient_polygons(constrained_delaunay_triangles(area)))]
        points = [point for face in faces for point in face]
        edges = {(points[start], points[end]): (start, end)
                 for first in range(0, len(points), 3)
                 for start, end in ((first, first + 1), (first + 1, first + 2), (first + 2, first))}
        parents = list(range(len(points)))

        def find(vertex):
            while parents[vertex] != vertex:
                parents[vertex] = parents[parents[vertex]]
                vertex = parents[vertex]
            return vertex

        # Merge corners through shared triangle edges. Fans that meet only
        # at a point must get distinct vertical edges in the solid.
        for (a, b), (start, end) in edges.items():
            if opposite := edges.get((b, a)):
                parents[find(start)] = find(opposite[1])
                parents[find(end)] = find(opposite[0])

        indexes = {}
        for corner, point in enumerate(points):
            root = find(corner)
            if root not in indexes:
                indexes[root] = len(vertices)
                vertices.extend((round(point[0], 3), round(point[1], 3), height) for height in (low, high))
        for first in range(0, len(points), 3):
            a, b, c = [indexes[find(corner)] for corner in range(first, first + 3)]
            triangles.extend(((a + 1, b + 1, c + 1), (c, b, a)))
        # Use the triangulation boundary so that caps and side walls have
        # identical edge subdivisions, even at collinear outline points.
        for (a, b), (start, end) in edges.items():
            if (b, a) in edges:
                continue
            first, second = indexes[find(start)], indexes[find(end)]
            triangles.extend(((first, second, second + 1), (first, second + 1, first + 1)))

    verify_volume(vertices, triangles, sum(area.area for area in polygons) * (high - low))
    return vertices, triangles
