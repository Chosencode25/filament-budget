from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree
from zipfile import ZipFile

import numpy as np
from PIL import Image
from shapely import box

from color_math import linear_to_srgb, srgb_to_linear
from filament_budget import DEFAULT_PROFILE
from filament_palette import DEFAULT_PALETTE, RECIPES, Filament, FilamentPalette, calibrated_map, generate_map, rgb_colors
from planner import GRID_SIDE
from print_dimensions import Z_LEVELS
from slicer_project import CORE, PART_PATH, build_project, load_profile


class FaceDownTests(unittest.TestCase):
    def test_thin_first_layer_preserves_total_thickness(self):
        self.assertEqual(Z_LEVELS, (0, 0.12, 0.20, 0.28, 1.08))

    def test_nozzle_profile_uses_narrower_first_layer(self):
        profile, _, _ = load_profile(DEFAULT_PROFILE, DEFAULT_PALETTE.slots)
        self.assertEqual(profile["initial_layer_line_width"], "0.42")
        self.assertEqual(profile["initial_layer_print_height"], "0.12")

    def test_grid_and_polygon_artwork_both_face_the_bed(self):
        layers = np.full((GRID_SIDE, GRID_SIDE, 4), 255, dtype=np.uint8)
        layers[4, 2] = (0, 1, 2, 3)
        image = Image.new("RGB", (1, 1))
        with TemporaryDirectory() as directory:
            project = Path(directory) / "test.3mf"
            for outlined in (False, True):
                with self.subTest(outlined=outlined):
                    regions = [(3, [box(1, 2, 1.5, 2.5)])] if outlined else None
                    build_project(project, "Face-down test", layers, image, {}, (0, 0), None,
                                  DEFAULT_PALETTE.slots, regions)
                    with ZipFile(project) as archive:
                        root = ElementTree.fromstring(archive.read(PART_PATH))
                    objects = {obj.get("name"): obj for obj in root.findall(f".//{{{CORE}}}object")}
                    names = ["Black (slot 2) artwork face" if outlined else "Black (slot 2)",
                             "Blue (slot 3)", "Purple (slot 4)", "White (slot 1)"]
                    for index, name in enumerate(names):
                        vertices = objects[name].findall(f".//{{{CORE}}}vertex")
                        bounds = [{float(v.get(axis)) for v in vertices} for axis in "xyz"]
                        self.assertEqual(bounds, [{78.5, 79.0}, {77.5, 78.0}, set(Z_LEVELS[index:index + 2])])

    def test_custom_map_applies_extra_thickness_to_only_the_face(self):
        palette = FilamentPalette.custom(Filament(i, str(i), color, 50.0) for i, color in enumerate(
            ("#FFFFFF", "#CC3300", "#0066CC", "#111111"), start=1,
        ))
        solids = srgb_to_linear(rgb_colors(f.color for f in palette.filaments))
        example = (3, 0, 1, 2)
        recipe = np.flatnonzero((RECIPES == example).all(axis=1))[0]
        color = solids[3] * 0.5 + solids[0] * 0.5
        color = color * 0.5 + solids[1] * 0.5
        expected = color * 0.5 ** 1.5 + solids[2] * (1 - 0.5 ** 1.5)
        np.testing.assert_array_equal(generate_map(palette)[recipe], linear_to_srgb(expected))

    def test_photo_based_map_has_less_backing_show_through(self):
        original = calibrated_map().astype(float)
        revised = generate_map(DEFAULT_PALETTE).astype(float)
        self.assertLess(np.abs(revised[:64] - revised[64:]).mean(),
                        np.abs(original[:64] - original[64:]).mean())
