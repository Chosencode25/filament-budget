import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

import numpy as np
from PIL import Image

from filament_budget import main
from filament_palette import DEFAULT_PALETTE
from planner import GRID_SIDE, BudgetPlanner
from slicer_project import CONFIG, CORE, MODEL_PATH, MODEL_SETTINGS, PALETTE_CONFIG, PART_PATH, build_portable_project, export_standalone, profile_palette


class StandaloneTests(unittest.TestCase):
    def test_project_template_overrides_layer_heights_without_slicing(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source, template, output = (root / name for name in ("source.png", "template.3mf", "output.3mf"))
            Image.new("RGB", (4, 4), "white").save(source)
            profile = {
                "printer_model": "Test printer", "filament_colour": ["#777777"] * 4,
                "printable_area": ["0x0", "200x0", "200x200", "0x200"],
                "initial_layer_print_height": "0.24", "layer_height": "0.20",
            }
            with ZipFile(template, "w") as archive:
                archive.writestr(CONFIG, json.dumps(profile))
                archive.writestr(MODEL_PATH, f'<model xmlns="{CORE}"/>')
            before = template.read_bytes()
            with patch("slicer_project.subprocess.run", side_effect=AssertionError("external program called")):
                export_standalone(BudgetPlanner(source), 0, output, project_template=template)
            with ZipFile(output) as archive:
                settings = json.loads(archive.read(CONFIG))
                self.assertIn(MODEL_SETTINGS, archive.namelist())
            self.assertEqual((settings["initial_layer_print_height"], settings["layer_height"]), ("0.12", "0.08"))
            self.assertEqual(settings["printer_model"], profile["printer_model"])
            self.assertEqual(template.read_bytes(), before)

    def test_standalone_startup_skips_slicer_discovery(self):
        with patch("sys.argv", ["filament_budget_standalone.py"]), \
                patch("filament_budget.default_slicer", side_effect=AssertionError("slicer discovery called")), \
                patch("filament_budget.run_window") as run:
            main(standalone=True)
        self.assertTrue(run.call_args.kwargs["standalone"])

    def test_writes_standard_inline_colored_parts_without_slicing(self):
        layers = np.full((GRID_SIDE, GRID_SIDE, 4), 255, dtype=np.uint8)
        layers[4, 2] = (0, 1, 2, 3)
        with TemporaryDirectory() as folder:
            destination = Path(folder) / "test.3mf"
            with patch("slicer_project.subprocess.run", side_effect=AssertionError("external program called")):
                build_portable_project(destination, "Portable test", layers, Image.new("RGB", (1, 1)),
                                       DEFAULT_PALETTE, None, 3)
            with ZipFile(destination) as project:
                self.assertIsNone(project.testzip())
                self.assertNotIn(CONFIG, project.namelist())
                self.assertNotIn(PART_PATH, project.namelist())
                self.assertIn(PALETTE_CONFIG, project.namelist())
                root = ElementTree.fromstring(project.read(MODEL_PATH))
                settings = ElementTree.fromstring(project.read(MODEL_SETTINGS))
            palette, _ = profile_palette(destination, allow_portable=True)
            self.assertEqual(palette, DEFAULT_PALETTE)

        ns = {"m": CORE}
        self.assertNotIn("requiredextensions", root.attrib)
        materials = root.findall("m:resources/m:basematerials/m:base", ns)
        self.assertEqual([material.get("name") for material in materials], list(DEFAULT_PALETTE.names))
        objects = root.findall("m:resources/m:object", ns)
        self.assertEqual([part.get("pindex") for part in objects[:-1]], ["0", "1", "2", "3"])
        self.assertEqual(root.find("m:build/m:item", ns).get("objectid"), objects[-1].get("id"))
        self.assertEqual(len(objects[-1].findall("m:components/m:component", ns)), 4)
        assignment = settings.find("object")
        self.assertEqual(assignment.get("id"), objects[-1].get("id"))
        parts = {part.get("id"): int(part.find("metadata[@key='extruder']").get("value"))
                 for part in assignment.findall("part")}
        self.assertEqual(parts, {mesh.get("id"): slot for mesh, slot in zip(objects[:-1], DEFAULT_PALETTE.slots, strict=True)})
