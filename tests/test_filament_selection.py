from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from calibration_report import demo_profile
from filament_palette import DEFAULT_PALETTE, Filament, FilamentPalette
from filament_selection import load_library, recommend, save_library, spool
from layer_stack import LayerRule, LayerStack
from planner import BudgetPlanner


class SelectionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "red.png"
        Image.new("RGB", (80, 40), "#FF0000").save(self.path)
        self.red = Filament(8, "Red", "#FF0000", 0)
        self.collection = [*DEFAULT_PALETTE.filaments, self.red]

    def test_library_keeps_more_than_nine_spools_independent_of_slot(self):
        path = self.path.with_suffix(".json")
        collection = [Filament(i+1, f"Spool {i}", f"#{i:06X}", i) for i in range(15)]
        save_library(path, collection)
        self.assertEqual(load_library(path, DEFAULT_PALETTE), list(map(spool, collection)))

    def test_exact_color_and_preview_isolation(self):
        planner = BudgetPlanner(self.path)
        plan = planner.choose(9)
        preview = planner.preview(plan)
        before, results = recommend(planner, DEFAULT_PALETTE, self.collection, 9)
        self.assertLess(results[0].error, before.error)
        self.assertIn("Red", results[0].palette.names)
        self.assertEqual(set(results[0].palette.slots), set(DEFAULT_PALETTE.slots))
        self.assertEqual(results[0].preview.size, (160, 80))
        self.assertIs(planner.palette, DEFAULT_PALETTE)
        self.assertIs(planner.preview(plan), preview)
        self.assertTrue(all(match.changes <= 9 for match in results))

    def test_non_shading_and_slot_lock(self):
        palette = FilamentPalette.custom(replace(f, show_through=0) for f in DEFAULT_PALETTE.filaments)
        stack = LayerStack(2, 1, 1, ((2, LayerRule((3,), 1)),))
        planner = BudgetPlanner(self.path, palette, stack)
        _, matches = recommend(planner, palette, self.collection, 1)
        for match in matches:
            self.assertEqual(match.palette.names[match.palette.slots.index(3)], "Blue")
            self.assertTrue(all(f.show_through == 0 for f in match.palette.filaments))
            self.assertLessEqual(match.changes, 1)
        with self.assertRaisesRegex(ValueError, "slot 3"):
            recommend(planner, palette, [f for f in self.collection if f.slot != 3], 1)

    def test_preserves_measured_set_and_rejects_too_few_spools(self):
        measured = demo_profile(DEFAULT_PALETTE)
        planner = BudgetPlanner(self.path, measured)
        _, matches = recommend(planner, measured, measured.filaments, 9)
        self.assertIs(matches[0].palette, measured)
        with self.assertRaisesRegex(ValueError, "at least 4"):
            recommend(planner, measured, measured.filaments[:3], 9)
