from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image

from artwork_edits import Adjustments, ArtworkEdits, ArtworkGroup, Stroke, apply_artwork_edits, group_mask
from filament_palette import DEFAULT_PALETTE
from layer_stack import DEFAULT_STACK
from planner import BudgetPlanner
from print_dimensions import PrintSize
from project_file import ProjectSettings, load_project, save_project
from slicer_project import export_standalone, prepare_artwork


class ArtworkEditsTests(unittest.TestCase):
    def test_feather_erase_and_zero_strength(self):
        center = ((0.5, 0.5),)
        hard = Stroke(center, 0.25, 0, 1)
        feather = Stroke(center, 0.25, 1, 1)
        empty = Stroke(center, 0.25, 0, 0)
        hard_mask = group_mask((hard,), (101, 101))
        soft_mask = group_mask((feather,), (101, 101))
        self.assertEqual(hard_mask[50, 50], 1)
        self.assertEqual(hard_mask[50, 72], 1)
        self.assertEqual(soft_mask[50, 50], 1)
        self.assertTrue(0 < soft_mask[50, 72] < soft_mask[50, 60] < 1)
        self.assertEqual(soft_mask[50, 76], 0)
        self.assertFalse(group_mask((empty,), (101, 101)).any())
        erased = group_mask((hard, Stroke(center, 0.2, 1, 1, True)), (101, 101))
        self.assertEqual(erased[50, 50], 0)
        self.assertEqual(erased[50, 72], 1)
        connected = Stroke(((0.2, 0.25), (0.8, 0.25)), 0.06, 0, 1)
        self.assertEqual(group_mask((connected,), (101, 101))[25, 50], 1)

    def test_top_group_overrides_and_feather_blends(self):
        source = Image.new("RGB", (101, 101), (100, 100, 100))
        hard = Stroke(((0.5, 0.5),), 0.35, 0, 1)
        soft = Stroke(((0.5, 0.5),), 0.25, 1, 1)
        dark = ArtworkGroup("Dark", Adjustments(brightness=-50), (hard,))
        light = ArtworkGroup("Light", Adjustments(brightness=50), (soft,))
        first = apply_artwork_edits(source, ArtworkEdits(groups=(light, dark)))
        reversed_order = apply_artwork_edits(source, ArtworkEdits(groups=(dark, light)))
        self.assertEqual(first.getpixel((50, 50)), (150,) * 3)
        self.assertEqual(reversed_order.getpixel((50, 50)), (50,) * 3)
        self.assertTrue(50 < first.getpixel((65, 50))[0] < 150)
        self.assertEqual(source.tobytes(), apply_artwork_edits(source, ArtworkEdits()).tobytes())

    def test_saved_edits_drive_larger_preview_and_export(self):
        source = Image.new("RGB", (40, 20), "white")
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            path = folder / "source.png"
            source.save(path)
            original = BudgetPlanner(path)
            group = ArtworkGroup("Dark stripe", Adjustments(brightness=-100),
                                 (Stroke(((0.3, 0.5), (0.7, 0.5)), 0.2, 0, 1),))
            edits = ArtworkEdits(groups=(group,))
            edited = original.with_artwork_edits(edits)
            self.assertIs(original.with_artwork_edits(ArtworkEdits()), original)
            self.assertNotEqual(edited.preview(edited.choose(9)).tobytes(), original.preview(original.choose(9)).tobytes())
            self.assertEqual(edited.original.tobytes(), original.original.tobytes())
            project = folder / "project.filamentbudget"
            settings = ProjectSettings(DEFAULT_PALETTE, DEFAULT_STACK, 9, (), False,
                                       PrintSize(100), edits)
            save_project(project, path.name, path.read_bytes(), settings)
            path.unlink()
            name, data, restored = load_project(project)
            self.assertEqual(restored, settings)
            planner = BudgetPlanner(Path(name), restored.palette, restored.stack, image_bytes=data,
                                    print_size=restored.print_size, artwork_edits=restored.artwork_edits)
            for size in (160, 200):
                working = planner.artwork_image(size)
                self.assertEqual(working.getpixel((size // 2, size // 4)), (0,) * 3)
                self.assertEqual(working.getpixel((size // 2, 0)), (255,) * 3)
            prepared = prepare_artwork(planner, planner.choose(9), follow_edges=False)
            saved = []
            export_standalone(planner, 9, folder / "edited.3mf", prepared=prepared, follow_edges=False,
                              on_saved=saved.append)
            self.assertIs(saved[0], prepared)
            self.assertEqual(prepared.grid_layer(1).shape, (100, 200))
