"""Portable editable Filament Budget projects."""

from dataclasses import asdict, dataclass
import json
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from filament_palette import FilamentPalette
from layer_stack import LayerRule, LayerStack


@dataclass(frozen=True)
class ProjectSettings:
    palette: FilamentPalette
    stack: LayerStack
    budget: int
    marks: tuple
    follow_edges: bool


def save_project(path, image_name, image_bytes, settings):
    document = {
        "version": 1,
        "image_name": image_name,
        "palette": json.loads(settings.palette.encode()),
        "stack": asdict(settings.stack),
        "budget": settings.budget,
        "marks": settings.marks,
        "follow_edges": settings.follow_edges,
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
        return name, image_bytes, ProjectSettings(palette, stack, budget, tuple(marks), edges)
    except (BadZipFile, KeyError, TypeError, AttributeError, OverflowError, RuntimeError) as error:
        raise ValueError("Could not read the Filament Budget project.") from error
