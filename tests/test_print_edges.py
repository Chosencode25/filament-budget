import unittest

import numpy as np
from PIL import Image
from shapely import box, union_all
from shapely.geometry import Point

from cover_strokes import grid_regions
from print_edges import follow_source_edges, surface_labels


SIDE = 160
WIDTH = 80


def coordinates(side):
    y, x = np.indices((side, side))
    return x, y


def source_image(mask, low=20, high=245):
    return Image.fromarray(np.where(mask, high, low).astype(np.uint8)).convert("RGB")


class SourceEdgeTests(unittest.TestCase):
    def setUp(self):
        self.x, self.y = coordinates(SIDE)
        self.source_x, self.source_y = coordinates(SIDE * 4)
        self.diagonal = (self.y < self.x).astype(np.uint8)

    def test_diagonal_forms_one_straight_segment(self):
        source = source_image(self.source_y < self.source_x)
        regions = follow_source_edges(self.diagonal, source, WIDTH)
        self.assertIsNotNone(regions)
        points = np.array(regions[1].exterior.coords)
        edges = np.diff(points, axis=0)
        diagonals = edges[np.all(edges != 0, axis=1)]
        self.assertEqual(len(diagonals), 1)
        self.assertGreater(np.linalg.norm(diagonals[0]), WIDTH)
        self.assertEqual(regions[0].intersection(regions[1]).area, 0)
        self.assertTrue(union_all(list(regions.values())).equals(box(0, 0, WIDTH, WIDTH)))

    def test_source_staircase_keeps_grid_outline(self):
        source = source_image(self.source_y // 4 < self.source_x // 4)
        self.assertIsNone(follow_source_edges(self.diagonal, source, WIDTH))

    def test_low_contrast_diagonal_keeps_grid_outline(self):
        source = source_image(self.source_y < self.source_x, low=100, high=104)
        self.assertIsNone(follow_source_edges(self.diagonal, source, WIDTH))

    def test_corner_between_diagonal_arms_stays_sharp(self):
        mask = (self.y < np.abs(self.x - 80) + 35).astype(np.uint8)
        source = source_image(self.source_y < np.abs(self.source_x - 320) + 140)
        regions = follow_source_edges(mask, source, WIDTH)
        self.assertIsNotNone(regions)
        boundary = regions[1].boundary
        self.assertLessEqual(boundary.distance(Point(40, 17.5)), 0.40)
        self.assertFalse(regions[1].covers(Point(40, 18)))
        self.assertTrue(regions[1].covers(Point(38, 18.5)))
        self.assertTrue(regions[1].covers(Point(42, 18.5)))

    def test_protected_region_and_preview_agree_with_geometry(self):
        from shapely import intersects_xy
        from cover_strokes import grid_polygons

        source = source_image(self.source_y < self.source_x)
        lock = box(38, 38, 42, 42)
        regions = follow_source_edges(self.diagonal, source, WIDTH, lock)
        self.assertIsNotNone(regions)
        original = grid_polygons(self.diagonal, 1, WIDTH)
        self.assertTrue(regions[1].intersection(lock).equals(original.intersection(lock)))
        labels, _ = surface_labels(self.diagonal, [(n, [area]) for n, area in regions.items()], WIDTH)
        centers = (np.arange(labels.shape[0]) + 0.5) * WIDTH / labels.shape[0]
        for material, region in regions.items():
            membership = intersects_xy(region, centers[None, :], centers[:, None])
            other = intersects_xy(regions[1 - material], centers[None, :], centers[:, None])
            self.assertTrue(np.all(labels[membership & ~other] == material))

    def test_grid_regions_keep_holes_and_point_touching_components(self):
        labels = np.zeros((5, 7), dtype=np.uint8)
        labels[:3, :3] = 1
        labels[1, 1] = 0
        labels[3:, 3:5] = 1
        regions = grid_regions(labels, 7, depth=5)
        expected = box(0, 0, 3, 3).difference(box(1, 1, 2, 2)).union(box(3, 3, 5, 5))
        self.assertTrue(regions[1].equals(expected))
        self.assertEqual(regions[0].intersection(regions[1]).area, 0)
        self.assertTrue(union_all(list(regions.values())).equals(box(0, 0, 7, 5)))


if __name__ == "__main__":
    unittest.main()
