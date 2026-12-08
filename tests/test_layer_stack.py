from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import numpy as np
from PIL import Image
from shapely import box

from filament_palette import DEFAULT_PALETTE, Filament, FilamentPalette
from layer_stack import DEFAULT_STACK, UNLIMITED_COLORS, LayerRule, LayerStack
from layer_viewer import layer_view
from planner import BudgetPlanner, GRID_SIDE
from slicer_project import CORE, MODEL_PATH, PreparedArtwork, export_standalone, prepare_artwork


class LayerStackTests(unittest.TestCase):
    def test_non_shading_keeps_the_face_multicolor_and_every_other_layer_solid(self):
        from dataclasses import replace

        palette = FilamentPalette.custom(replace(filament, show_through=0)
                                          for filament in DEFAULT_PALETTE.filaments)
        stack = LayerStack(5, 3, overrides=((1, LayerRule((1,), 1)), (4, LayerRule((2,), 1))))
        preset = stack.non_shading(palette)
        self.assertEqual(preset.total, stack.total)
        self.assertEqual([maximum for _, maximum in preset.layer_options(palette)], [4, 1, 1, 1, 1])
        planner = BudgetPlanner(self.path, palette, preset)
        plan = planner.choose(9)
        layers, _ = planner.render(plan)
        self.assertGreater(len(np.unique(layers[:, :, -1])), 1)
        for layer in range(1, preset.total):
            self.assertEqual(len(np.unique(layers[:, :, -1 - layer])), 1)
        np.testing.assert_array_equal(planner.custom.returned, 0)

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "diagonal.png"
        y, x = np.indices((GRID_SIDE, GRID_SIDE))
        Image.fromarray(np.where(y < x, 240, 20).astype(np.uint8)).save(self.path)

    def test_layer_ranges_and_default_backing(self):
        default = BudgetPlanner(self.path)
        artwork = prepare_artwork(default, default.choose(0), follow_edges=False)
        self.assertEqual(artwork.stack, DEFAULT_STACK)
        np.testing.assert_array_equal(artwork.grid_layer(4), artwork.grid_layer(13))
        self.assertEqual(artwork.z_levels[-1], 1.08)
        palette = FilamentPalette.custom(DEFAULT_PALETTE.filaments[:1])
        for total, height in ((1, 0.12), (64, 5.16)):
            with self.subTest(total=total):
                planner = BudgetPlanner(self.path, palette, LayerStack(total, 1, 0))
                prepared = prepare_artwork(planner, planner.choose(0))
                self.assertEqual(prepared.layers.shape[-1], total)
                self.assertEqual(prepared.z_levels[-1], height)
                self.assertTrue(np.all(prepared.grid_layer(total) == 0))

    def test_swaps_and_allowed_slots_are_enforced(self):
        stack = LayerStack(11, 5, 1, ((2, LayerRule((3,), 1)), (3, LayerRule((1,), 1)),
                                       (4, LayerRule((3,), 1)), (5, LayerRule((1, 3), 2))))
        palette = FilamentPalette(tuple(reversed(DEFAULT_PALETTE.filaments)))
        planner = BudgetPlanner(self.path, palette, stack)
        self.assertEqual(planner.minimum_changes, 2)
        with self.assertRaisesRegex(ValueError, "at least 2"):
            planner.choose(1)
        plan = planner.choose(9)
        self.assertLessEqual(plan.changes, 9)
        self.assertLessEqual(sum(mask.bit_count() > 1 for mask in plan.menus), 1)
        self.assertTrue(all(mask.bit_count() <= (4 if index < 5 else 2) for index, mask in enumerate(plan.menus)))
        layers, _ = planner.render(plan)
        for index, mask in enumerate(plan.menus, 1):
            self.assertTrue(all(mask & (1 << int(color)) for color in np.unique(layers[:, :, -index])))
        for number, rule in stack.overrides:
            actual = {palette.slots[color] for color in np.unique(layers[:, :, -number])}
            self.assertLessEqual(actual, set(rule.slots))

    def test_custom_height_and_prepared_preview_are_used_by_export(self):
        stack = LayerStack(11, 5, 0, tuple((layer, LayerRule((slot,), 1))
                                           for layer, slot in ((1, 1), (2, 3), (3, 1), (9, 3), (10, 1), (11, 3))))
        planner = BudgetPlanner(self.path, stack=stack)
        prepared = prepare_artwork(planner, planner.choose(9), follow_edges=False)
        saved = []
        path = self.folder / "eleven.3mf"
        _, _, total, _ = export_standalone(planner, 9, path, prepared=prepared, on_saved=saved.append, follow_edges=False)
        self.assertEqual(total, 11)
        self.assertIs(saved[0], prepared)
        with ZipFile(path) as archive:
            model = ET.fromstring(archive.read(MODEL_PATH))
        zs = {float(vertex.get("z")) for vertex in model.iter(f"{{{CORE}}}vertex")}
        self.assertEqual(max(zs), 0.92)
        self.assertTrue({0.12, 0.20, 0.76, 0.84} <= zs)
        _, coverage = layer_view(prepared, planner.palette, 2)
        self.assertEqual(coverage[planner.palette.slots.index(3)], 1)

    def test_layer_view_mirrors_the_face_outlines_and_reports_areas(self):
        planner = BudgetPlanner(self.path, stack=LayerStack(1, 1))
        plan = planner.choose(2)
        masks = np.zeros((GRID_SIDE, GRID_SIDE, 1), dtype=np.uint8)
        regions = [(0, [box(0, 0, 20, 80)]), (1, [box(20, 0, 80, 80)])]
        prepared = PreparedArtwork(plan, planner.stack, masks, Image.new("RGB", (1, 1)), regions,
                                    planner.mesh_heights, None, True)
        image, coverage = layer_view(prepared, planner.palette, 1)
        self.assertEqual(image.getpixel((440, 240)), (239, 240, 241))
        self.assertEqual(image.getpixel((40, 240)), (55, 7, 122))
        np.testing.assert_array_equal(coverage, [0.25, 0.75, 0, 0])
    def test_unlimited_layer_can_use_all_nine_filaments_under_swap_limit(self):
        colors = ("#FFFFFF", "#FFFF00", "#00FFFF", "#00FF00", "#FF00FF", "#FF0000", "#0000FF", "#777777", "#000000")
        palette = FilamentPalette.custom(Filament(slot, str(slot), color)
                                          for slot, color in enumerate(colors, 1))
        blocks = np.array([tuple(bytes.fromhex(color[1:])) for color in colors], dtype=np.uint8).reshape(3, 3, 3)
        Image.fromarray(np.repeat(np.repeat(blocks, 40, axis=0), 40, axis=1)).save(self.path)
        stack = LayerStack(1, 1, overrides=((1, LayerRule(palette.slots, UNLIMITED_COLORS)),))
        planner = BudgetPlanner(self.path, palette, stack)
        plan = planner.choose(8)
        self.assertEqual(plan.changes, 8)
        rendered, _ = planner.render(plan)
        self.assertEqual(set(np.unique(rendered)), set(range(9)))
        self.assertLessEqual(planner.choose(4).menus[0].bit_count(), 5)
