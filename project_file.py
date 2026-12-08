"""Portable editable Filament Budget projects."""

from dataclasses import asdict, dataclass, replace
from io import BytesIO
import json
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from PIL import Image

from artwork_edits import ArtworkEdits, NO_ARTWORK_EDITS
from filament_palette import FilamentPalette
from layer_stack import LayerRule, LayerStack
from print_dimensions import DEFAULT_PRINT_SIZE, GRID_SIDE, WIDTH_MM, PrintSize, fitted_image_size


@dataclass(frozen=True)
class ProjectSettings:
    palette: FilamentPalette
    stack: LayerStack
    budget: int
    marks: tuple
    follow_edges: bool
    print_size: PrintSize = DEFAULT_PRINT_SIZE
    artwork_edits: ArtworkEdits = NO_ARTWORK_EDITS


def save_project(path, image_name, image_bytes, settings):
    document = {
        "version": 1,
        "image_name": image_name,
        "image_layout": "native",
        "palette": json.loads(settings.palette.encode()),
        "stack": asdict(settings.stack),
        "budget": settings.budget,
        "marks": settings.marks,
        "follow_edges": settings.follow_edges,
        "print_size": asdict(settings.print_size),
        "artwork_edits": asdict(settings.artwork_edits),
    }
    with TemporaryDirectory(prefix=".filament-budget-", dir=path.parent) as folder:
        temporary = Path(folder) / "project"
        with ZipFile(temporary, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("project.json", json.dumps(document, allow_nan=False))
            archive.writestr("source-image", image_bytes)
        temporary.replace(path)


def load_project(path):
    try:
        with ZipFile(path) as archive:
            document = json.loads(archive.read("project.json"))
            image_bytes = archive.read("source-image")
        if document["version"] != 1:
            raise ValueError("This project format requires a compatible version of Filament Budget.")
        name = document["image_name"]
        if not isinstance(name, str) or not name or Path(name).name != name or name in (".", ".."):
            raise ValueError("Invalid project image name.")
        palette = FilamentPalette.decode(json.dumps(document["palette"]))
        raw = document["stack"]
        if (type(raw["total"]) is not int or type(raw["artwork"]) is not int
                or raw["multicolor"] is not None and type(raw["multicolor"]) is not int):
            raise ValueError("Invalid project layer counts.")
        for number, rule in raw["overrides"]:
            if (type(number) is not int or any(type(slot) is not int for slot in rule["slots"])
                    or rule["maximum"] is not None and type(rule["maximum"]) is not int):
                raise ValueError("Invalid project layer rule.")
        overrides = tuple((number, LayerRule(tuple(rule["slots"]), rule["maximum"]))
                          for number, rule in raw["overrides"])
        stack = LayerStack(raw["total"], raw["artwork"], raw["multicolor"], overrides)
        stack.layer_options(palette)
        budget, edges = document["budget"], document["follow_edges"]
        if type(budget) is not int or budget < 0 or type(edges) is not bool:
            raise ValueError("Invalid project print settings.")
        marks = []
        for kind, points in document["marks"]:
            if kind == "line":
                coordinates = tuple(tuple(point) for point in points)
                valid = len(coordinates) >= 2 and all(len(point) == 2 and all(map(isfinite, point)) for point in coordinates)
            elif kind == "letters":
                coordinates = tuple(points)
                valid = len(coordinates) == 4 and all(map(isfinite, coordinates))
                valid = valid and coordinates[0] < coordinates[2] and coordinates[1] < coordinates[3]
            else:
                valid = False
            if not valid:
                raise ValueError("Invalid protected detail in project.")
            marks.append((kind, coordinates))
        size = PrintSize(**document.get("print_size", {}))
        edits = ArtworkEdits.decode(document["artwork_edits"]) if "artwork_edits" in document else NO_ARTWORK_EDITS
        if "image_layout" not in document and (marks or edits.groups):
            marks, edits = migrate_padded_selections(image_bytes, marks, edits)
        return name, image_bytes, ProjectSettings(palette, stack, budget, tuple(marks), edges, size, edits)
    except (BadZipFile, KeyError, TypeError, AttributeError, OverflowError, RuntimeError) as error:
        raise ValueError("Could not read the Filament Budget project.") from error


def migrate_padded_selections(image_bytes, marks, edits):
    with Image.open(BytesIO(image_bytes)) as image:
        source_size = image.size
        if image.getexif().get(274) in (5, 6, 7, 8):
            source_size = source_size[::-1]
    if source_size[0] == source_size[1]:
        return marks, edits

    fitted = fitted_image_size(source_size, 640)
    offset = tuple(round((640 - value) / 2) * WIDTH_MM / 640 for value in fitted)
    limits = tuple(value * WIDTH_MM / 640 for value in fitted)
    cropped = []
    for kind, coordinates in marks:
        if kind == "line":
            points = tuple((x - offset[0], y - offset[1]) for x, y in coordinates)
        else:
            points = tuple(max(0, min(limits[axis % 2], value - offset[axis % 2]))
                           for axis, value in enumerate(coordinates))
            if points[0] >= points[2] or points[1] >= points[3]:
                continue
        cropped.append((kind, points))

    fitted = fitted_image_size(source_size, GRID_SIDE)
    left, top = (round((GRID_SIDE - value) / 2) for value in fitted)
    width, height = fitted
    groups = tuple(replace(group, strokes=tuple(
        replace(stroke, points=tuple(((x * GRID_SIDE - left) / width, (y * GRID_SIDE - top) / height)
                                     for x, y in stroke.points))
        for stroke in group.strokes)) for group in edits.groups)
    return cropped, replace(edits, groups=groups)
