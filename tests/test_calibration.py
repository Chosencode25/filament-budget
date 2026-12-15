import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import numpy as np
from PIL import Image, ImageOps

from calibration import MARKERS, card_grid, detect_markers, export_card, measure
from calibration_report import artwork_preview, demo_profile, held_out_predictions
from filament_budget import DEFAULT_PROFILE, P3C_PROFILE
from filament_palette import DEFAULT_PALETTE, FilamentPalette, generate_map, rgb_colors
from layer_stack import LayerStack
from planner import BudgetPlanner
from project_file import ProjectSettings, load_project, save_project
from slicer_project import CONFIG, CORE, MODEL_SETTINGS, PART_PATH, profile_palette


def synthetic_card():
    palette = FilamentPalette.custom(DEFAULT_PALETTE.filaments)
    grid = card_grid()
    swatches = generate_map(palette).reshape(2, 4, 4, 4, 3)
    colors = swatches[(grid[..., 0] == 3).astype(int), grid[..., 3], grid[..., 2], grid[..., 1]]
    colors[12, 3:19] = np.repeat(rgb_colors(f.color for f in palette.filaments), 4, axis=0)
    image = Image.fromarray(colors).resize((880, 640), Image.Resampling.NEAREST)
    return palette, ImageOps.expand(image, 60, "gray")


class CalibrationTests(unittest.TestCase):
    def test_demo_and_held_out_report(self):
        profile = demo_profile(DEFAULT_PALETTE)
        self.assertEqual(profile.uneven_samples, (0,))
        self.assertEqual(FilamentPalette.decode(profile.encode()), profile)
        predicted = held_out_predictions(profile)
        np.testing.assert_allclose(predicted, generate_map(profile), atol=2)
        from dataclasses import replace

        changed = replace(profile, measurements=("#FF0000", *profile.measurements[1:]))
        np.testing.assert_array_equal(predicted[0], held_out_predictions(changed)[0])

    def test_print_profiles_and_heights(self):
        grid = card_grid()
        self.assertEqual(len(np.unique(grid[3:11, 3:19].reshape(-1, 4), axis=0)), 128)
        with TemporaryDirectory() as folder:
            for profile in (DEFAULT_PROFILE, P3C_PROFILE):
                path = Path(folder) / "card.3mf"
                export_card(DEFAULT_PALETTE, profile, path)
                self.assertEqual(profile_palette(path)[0], DEFAULT_PALETTE)
                with ZipFile(path) as archive:
                    settings = json.loads(archive.read(CONFIG))
                    self.assertEqual(float(settings["layer_height"]), .08)
                    self.assertEqual(float(settings["initial_layer_print_height"]), .12)
                    parts = ET.fromstring(archive.read(MODEL_SETTINGS))
                    slots = [int(p.get("value")) for p in parts.findall(".//part/metadata[@key='extruder']")]
                    self.assertEqual(tuple(slots), DEFAULT_PALETTE.slots)
                    model = ET.fromstring(archive.read(PART_PATH))
                    vertices = list(model.iter(f"{{{CORE}}}vertex"))
                    self.assertEqual([max(float(v.get(axis)) for v in vertices) for axis in "xyz"], [110, 80, 1.08])

    def test_auto_alignment_and_profile_round_trip(self):
        palette, image = synthetic_card()
        measured, noisy = measure(palette, image, detect_markers(image))
        self.assertEqual(noisy, 0)
        np.testing.assert_array_equal(generate_map(measured), generate_map(palette))
        np.testing.assert_allclose(measured.transmission, .18, atol=.025)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "art.png"
            image.save(path)
            project = path.with_suffix(".filamentbudget")
            save_project(project, path.name, path.read_bytes(), ProjectSettings(measured, LayerStack(), 9, (), True))
            reopened = load_project(project)[2].palette
            self.assertEqual(reopened, measured)
            planner = BudgetPlanner(path, reopened)
            np.testing.assert_array_equal(planner.swatches, generate_map(measured))
            before = planner.preview(planner.choose(9))
            artwork_preview(planner, DEFAULT_PALETTE, 9)
            self.assertIs(planner.palette, reopened)
            self.assertIs(planner.preview(planner.choose(9)), before)
            planner.set_stack(LayerStack(6, 4))
            np.testing.assert_allclose(planner.custom.returned[1], measured.transmission)

    def test_perspective_and_wrong_orientation(self):
        palette, image = synthetic_card()
        transform = np.array([[1, .025, -25], [-.03, 1, 16], [.00004, -.000035, 1]])
        photo = image.transform(image.size, Image.Transform.PERSPECTIVE, transform.ravel()[:8])
        points = np.column_stack((MARKERS * 40 + 60, np.ones(4))) @ np.linalg.inv(transform).T
        centers = points[:, :2] / points[:, 2:] / image.size
        measured, _ = measure(palette, photo, centers)
        np.testing.assert_array_equal(generate_map(measured), generate_map(palette))
        with self.assertRaises(ValueError):
            measure(palette, image.transpose(Image.Transpose.ROTATE_180), (MARKERS * 40 + 60) / image.size)
