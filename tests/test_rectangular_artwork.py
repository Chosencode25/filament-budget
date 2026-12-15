from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from PIL import Image

from artwork_edits import ArtworkEdits, ArtworkGroup, Stroke
from layer_viewer import layer_view
from planner import BudgetPlanner
from print_dimensions import PrintSize
from project_file import migrate_padded_selections
from slicer_project import CORE, MODEL_PATH, export_standalone, prepare_artwork


class RectangularArtworkTests(unittest.TestCase):
    def test_landscape_and_portrait_export_match_source_aspect(self):
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            source = folder / "source.png"
            for index, dimensions in enumerate(((90, 30), (30, 90))):
                with self.subTest(dimensions=dimensions):
                    Image.new("RGB", dimensions, "#FFFFFF").save(source)
                    planner = BudgetPlanner(source, print_size=PrintSize(60))
                    self.assertEqual(max(planner.original.size), 160)
                    self.assertEqual(planner.original.getextrema(), ((255, 255),) * 3)
                    plan = planner.choose(0)
                    provisional = []
                    artwork = prepare_artwork(planner, plan, follow_edges=False, on_grid=provisional.append)
                    self.assertEqual(len(provisional), 1)
                    self.assertIs(provisional[0].layers, artwork.layers)
                    self.assertEqual(artwork.layers.shape[:2][::-1], tuple(value * 4 // 3 for value in dimensions))
                    view, _ = layer_view(artwork, planner.palette, 1)
                    self.assertEqual(view.size, artwork.layers.shape[:2][::-1])
                    target = folder / f"{index}.3mf"
                    export_standalone(planner, 0, target, follow_edges=False, prepared=artwork)
                    with ZipFile(target) as archive:
                        model = ET.fromstring(archive.read(MODEL_PATH))
                    points = list(model.iter(f"{{{CORE}}}vertex"))
                    self.assertEqual(len(points), 8)
                    spans = [max(float(p.get(axis)) for p in points) - min(float(p.get(axis)) for p in points)
                             for axis in "xy"]
                    self.assertEqual(spans, [dimension * 2 / 3 for dimension in dimensions])
                    with patch("slicer_project.make_mesh", side_effect=AssertionError("Mesh rebuilt")):
                        export_standalone(planner, 0, target, follow_edges=False, prepared=artwork)

    def test_opening_old_projects_repositions_selections_from_the_padded_canvas(self):
        from io import BytesIO

        image = BytesIO()
        Image.new("RGB", (160, 80), "white").save(image, format="PNG")
        group = ArtworkGroup("Selection 1", strokes=(Stroke(((0.5, 0.25), (0.5, 0.75)), 0.1, 0.5, 1),))
        marks = [("letters", (20, 25, 60, 45))]
        cropped, edits = migrate_padded_selections(image.getvalue(), marks, ArtworkEdits(groups=(group,)))
        self.assertEqual(cropped, [("letters", (20, 5, 60, 25))])
        self.assertEqual(edits.groups[0].strokes[0].points, ((0.5, 0.0), (0.5, 1.0)))
