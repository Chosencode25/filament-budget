from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import numpy as np
from PIL import Image
from shapely import box

from filament_palette import Filament, FilamentPalette, generate_map, layer_recipes
from planner import BudgetPlanner, GRID_SIDE, recipe_numbers
from slicer_project import CORE, MODEL_PATH, PART_PATH, build_portable_project, build_project, profile_palette


COLORS = ("#FFFFFF", "#FFFF00", "#00FFFF", "#00FF00", "#FF00FF", "#FF0000", "#0000FF", "#777777", "#000000")


def palette_for(count):
    return FilamentPalette.custom(Filament(slot, f"Slot {slot}", color)
                                  for slot, color in enumerate(COLORS[:count], 1))


class FilamentCountTests(unittest.TestCase):
    def test_single_and_nine_color_planning(self):
        palette = palette_for(9)
        recipes = layer_recipes(9)
        self.assertEqual(len(generate_map(palette)), 2 * 9 ** 3)
        np.testing.assert_array_equal(recipe_numbers(recipes, 9), np.arange(len(recipes)))
        with TemporaryDirectory() as folder:
            source = Path(folder) / "dark.png"
            Image.new("RGB", (8, 8), "#000000").save(source)
            planner = BudgetPlanner(source, palette)
            plan = planner.choose(0)
            self.assertEqual(plan.changes, 0)
            layers, rendered = planner.render(plan)
            self.assertTrue(np.all(layers == 8))
            self.assertEqual(rendered.getpixel((0, 0)), (0, 0, 0))
            for budget in (1, 9, 25):
                plan = planner.choose(budget)
                self.assertLessEqual(plan.changes, budget)
                self.assertTrue(all(mask.bit_count() <= 4 for mask in (plan.top, plan.middle, plan.bottom)))

            planner.set_palette(palette_for(1))
            plan = planner.choose(9)
            self.assertEqual(plan.changes, 0)
            self.assertEqual(planner.preview(plan).getpixel((0, 0)), (255, 255, 255))

    def test_nine_color_mesh_and_material_ids_are_unique(self):
        palette = palette_for(9)
        layers = np.full((GRID_SIDE, GRID_SIDE, 4), 255, dtype=np.uint8)
        regions = []
        for material in range(9):
            layers[0, material] = material
            left = material / 2
            regions.append((material, [box(left, 0, left + 0.5, 0.5)]))
        image = Image.new("RGB", (1, 1))
        ns = {"m": CORE}
        with TemporaryDirectory() as folder:
            portable = Path(folder) / "portable.3mf"
            build_portable_project(portable, "Nine color test", layers, image, palette, regions, 9)
            with ZipFile(portable) as project:
                model = ET.fromstring(project.read(MODEL_PATH))
            resources = model.find("m:resources", ns)
            ids = [resource.get("id") for resource in resources]
            self.assertEqual(len(ids), len(set(ids)))
            objects = resources.findall("m:object", ns)
            assembly = objects[-1]
            self.assertEqual(len(assembly.findall("m:components/m:component", ns)), 18)
            self.assertEqual({int(part.get("pindex")) for part in objects[:-1]}, set(range(9)))
            self.assertEqual(palette, profile_palette(portable, allow_portable=True)[0])

            sliced = Path(folder) / "slicer.3mf"
            profile = {"printer_model": "Test printer", "printable_area": ["0x0", "200x0", "200x200", "0x200"],
                       "filament_colour": [filament.color for filament in sorted(palette.filaments, key=lambda f: f.slot)]}
            build_project(sliced, "Nine color test", layers, image, profile, (0, 0), None,
                          palette.slots, regions, palette=palette)
            with ZipFile(sliced) as project:
                meshes = ET.fromstring(project.read(PART_PATH)).findall("m:resources/m:object", ns)
                project_settings = ET.fromstring(project.read("Metadata/model_settings.config"))
            self.assertEqual(len({mesh.get("id") for mesh in meshes}), 18)
            self.assertEqual({int(slot.get("value")) for slot in project_settings.findall(".//metadata[@key='extruder']")},
                             set(range(1, 10)))
            self.assertEqual(palette, profile_palette(sliced)[0])
