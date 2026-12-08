from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from filament_palette import DEFAULT_PALETTE, FilamentPalette
from layer_stack import LayerRule, LayerStack
from planner import BudgetPlanner
from project_file import ProjectSettings, load_project, save_project


class ProjectFileTests(unittest.TestCase):
    def test_portable_project_rebuilds_preview_and_layers(self):
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            image = folder / "source.png"
            Image.new("RGB", (24, 24), "navy").save(image)
            palette = FilamentPalette.custom(DEFAULT_PALETTE.filaments[:3])
            stack = LayerStack(5, 4, 2, ((2, LayerRule((3,), 1)),))
            marks = (("line", ((16, 16), (32, 32))),)
            settings = ProjectSettings(palette, stack, 9, marks, True)
            original = BudgetPlanner(image, palette, stack)
            original.set_detail_marks(original.source_image(640), marks)
            target = folder / "original.filamentbudget"
            save_project(target, image.name, image.read_bytes(), settings)
            image.unlink()
            moved = folder / "moved.filamentbudget"
            target.rename(moved)
            name, data, reopened = load_project(moved)
            self.assertEqual(reopened, settings)
            restored = BudgetPlanner(Path(name), reopened.palette, reopened.stack, image_bytes=data)
            restored.set_detail_marks(restored.source_image(640), reopened.marks)
            expected, preview = original.render(original.choose(settings.budget))
            actual, actual_preview = restored.render(restored.choose(reopened.budget))
            np.testing.assert_array_equal(expected, actual)
            np.testing.assert_array_equal(preview, actual_preview)

    def test_save_as_and_failed_save_preserve_existing_projects(self):
        with TemporaryDirectory() as folder:
            target = Path(folder) / "project.filamentbudget"
            copy = Path(folder) / "copy.filamentbudget"
            settings = ProjectSettings(DEFAULT_PALETTE, LayerStack(), 9, (), True)
            save_project(target, "image.png", b"image", settings)
            before = target.read_bytes()
            save_project(copy, "image.png", b"other", settings)
            self.assertEqual(load_project(copy)[1], b"other")
            with patch.object(Path, "replace", side_effect=OSError("failed write")):
                with self.assertRaises(OSError):
                    save_project(target, "image.png", b"replacement", settings)
            self.assertEqual(target.read_bytes(), before)
            copy.write_bytes(b"damaged")
            with self.assertRaises(ValueError):
                load_project(copy)
