"""Convert the registered filament masks into closed triangle meshes."""

from collections import Counter, defaultdict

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


def boundary_faces(occupied):
    padded = np.pad(occupied, 1)
    shape = occupied.shape
    faces, cells = [], []
    for offset, corners in CELL_FACES:
        neighbor = padded[tuple(slice(1 + value, 1 + value + end) for value, end in zip(offset, shape, strict=True))]
        for cell in np.argwhere(occupied & ~neighbor).tolist():
            x, y, z = cell
            faces.append(tuple((x + dx, y + dy, z + dz) for dx, dy, dz in corners))
            cells.append((x, y, z))
    return faces, cells


def make_mesh(occupied, z_levels=Z_LEVELS, width=WIDTH_MM, *, depth=None):
    faces, cells = boundary_faces(occupied)
    edge_uses = defaultdict(list)
    for face_index, corners in enumerate(faces):
        for edge, start in enumerate(corners):
            end = corners[(edge + 1) % 4]
            edge_uses[tuple(sorted((start, end)))].append((face_index, edge))

    parents = list(range(len(faces) * 4))

    def find(vertex):
        while parents[vertex] != vertex:
            parents[vertex] = parents[parents[vertex]]
            vertex = parents[vertex]
        return vertex

    def pair(first, second):
        face_a, edge_a = first
        face_b, edge_b = second
        next_a, next_b = (edge_a + 1) % 4, (edge_b + 1) % 4
        assert faces[face_a][edge_a] == faces[face_b][next_b]
        assert faces[face_a][next_a] == faces[face_b][edge_b]
        parents[find(4 * face_a + edge_a)] = find(4 * face_b + next_b)
        parents[find(4 * face_a + next_a)] = find(4 * face_b + edge_b)

    # Two diagonally adjacent cells can meet at a geometric edge without
    # sharing a face. Keep their boundary edges separate in the mesh topology.
    split_edges = []
    for ends, uses in edge_uses.items():
        if len(uses) == 2:
            pair(*uses)
            continue
        assert len(uses) == 4
        uses_by_cell = defaultdict(list)
        for face_index, edge_index in uses:
            uses_by_cell[cells[face_index]].append((face_index, edge_index))
        assert len(uses_by_cell) == 2
        for matching in uses_by_cell.values():
            pair(*matching)
            split_edges.append((ends, matching))

    depth = width if depth is None else depth
    step_x, step_y = width / occupied.shape[0], depth / occupied.shape[1]

    def world(point):
        x, y, z = point
        return x * step_x, y * step_y, z_levels[z]

    indices, vertices, triangles = {}, [], []
    for face_index, corners in enumerate(faces):
        for corner, point in enumerate(corners):
            root = find(4 * face_index + corner)
            if root not in indices:
                indices[root] = len(vertices)
                vertices.append(world(point))

    midpoints = {}
    for ends, matching in split_edges:
        a, b = (world(point) for point in ends)
        index = len(vertices)
        vertices.append(tuple((first + second) / 2 for first, second in zip(a, b, strict=True)))
        for use in matching:
            midpoints[use] = index

    for face_index, corners in enumerate(faces):
        perimeter = []
        for corner in range(4):
            perimeter.append(indices[find(4 * face_index + corner)])
            midpoint = midpoints.get((face_index, corner))
            if midpoint is not None:
                perimeter.append(midpoint)
        if len(perimeter) == 4:
            a, b, c, d = perimeter
            triangles.extend(((a, b, c), (a, c, d)))
        else:
            center = len(vertices)
            vertices.append(tuple(sum(axis) / 4 for axis in zip(*(world(point) for point in corners), strict=True)))
            triangles.extend((center, start, end) for start, end in zip(perimeter, perimeter[1:] + perimeter[:1], strict=True))
    return vertices, triangles


def verify_mesh(vertices, triangles, occupied, z_levels=Z_LEVELS, width=WIDTH_MM, *, depth=None):
    depth = width if depth is None else depth
    cell_area = (width / occupied.shape[0]) * (depth / occupied.shape[1])
    expected = cell_area * np.sum(occupied.sum(axis=(0, 1)) * np.diff(z_levels))
    return verify_volume(vertices, triangles, expected)


def verify_volume(vertices, triangles, expected):
    directed = Counter(
        pair for a, b, c in triangles for pair in ((a, b), (b, c), (c, a))
    )
    assert all(count == 1 and directed[b, a] == 1 for (a, b), count in directed.items())
    a, b, c = np.array(vertices)[np.array(triangles)].transpose(1, 0, 2)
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
