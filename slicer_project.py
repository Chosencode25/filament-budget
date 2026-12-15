"""Write and locally verify a multipart slicer project."""

from collections.abc import Callable
from colorsys import rgb_to_hsv
from dataclasses import dataclass, replace
from functools import cached_property
from io import BytesIO
import json
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

import numpy as np
from PIL import Image

from mesh import make_face_mesh, make_mesh, verify_mesh
from filament_palette import DEFAULT_PALETTE, DEFAULT_SLOTS, HEX_COLOR, MAX_FILAMENTS, Filament, FilamentPalette
from layer_stack import LayerStack, StackPlan
from planner import WIDTH_MM, Plan
from print_dimensions import FIRST_LAYER_LINE_WIDTH_MM, FIRST_LAYER_MM, LAYER_MM, Z_LEVELS, fitted_image_size


CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
PRODUCTION = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"
RELATIONSHIPS = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
MODEL_RELATIONSHIP = "http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"
THUMBNAIL_RELATIONSHIP = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"
MODEL_CONTENT_TYPE = "application/vnd.ms-package.3dmanufacturing-3dmodel+xml"
CONFIG = "Metadata/project_settings.config"
MODEL_PATH = "3D/3dmodel.model"
PART_PATH = "3D/Objects/artwork.model"
PREVIEW_PATH = "Metadata/plate_1.png"
PALETTE_CONFIG = "Metadata/filament_budget_palette.config"
MODEL_SETTINGS = "Metadata/model_settings.config"
SWAP_COUNT = re.compile(r"^;\s*total filament change(?:\s+times)?\s*[:=]\s*(\d+)\s*$", re.IGNORECASE)
LAYER_COUNT = re.compile(r"^;\s*total layer number\s*[:=]\s*(\d+)\s*$", re.IGNORECASE)
FILAMENT_LIST = re.compile(r"^;\s*filament:\s*(\d+(?:\s*,\s*\d+)*)\s*$", re.IGNORECASE)


def default_slicer():
    app = Path("/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer")
    return shutil.which("orca-slicer") or (str(app) if app.is_file() else None)


def load_profile(path, slots=None, *, width=WIDTH_MM, depth=None):
    try:
        with ZipFile(path) as project:
            settings = json.loads(project.read(CONFIG))
            source_model = ET.fromstring(project.read(MODEL_PATH))
    except (BadZipFile, KeyError, json.JSONDecodeError, ET.ParseError) as error:
        raise ValueError("Choose a 3MF slicer project saved with your printer and filament presets.") from error
    application = source_model.findtext(f"{core('metadata')}[@name='Application']")

    if slots is not None and (not 1 <= len(slots) <= MAX_FILAMENTS or len(set(slots)) != len(slots) or min(slots) < 1):
        raise ValueError(f"Enter 1 to {MAX_FILAMENTS} distinct positive slicer filament slots.")
    if len(settings.get("filament_colour", [])) < (max(slots) if slots is not None else 1):
        raise ValueError("The selected project does not have enough configured filaments.")
    if not settings.get("printer_model"):
        raise ValueError("The selected project does not contain a printer profile.")
    area = settings.get("printable_area", [])
    try:
        points = [tuple(float(value) for value in point.split("x")) for point in area]
        xs, ys = zip(*points, strict=True)
    except (TypeError, ValueError) as error:
        raise ValueError("The selected profile does not describe a printable bed.") from error
    depth = width if depth is None else depth
    if max(xs) - min(xs) < width or max(ys) - min(ys) < depth:
        raise ValueError(f"The print needs a {width:g} × {depth:g} mm area.")
    origin = ((min(xs) + max(xs) - width) / 2, (min(ys) + max(ys) - depth) / 2)
    tower_y = settings.get("wipe_tower_y")
    if depth > WIDTH_MM and settings.get("enable_prime_tower") == "1" and isinstance(tower_y, list) and tower_y:
        # Leave a rear strip for the prime tower when the larger square reaches its usual position.
        front = min(ys) + 5
        rear = front + depth + 12
        if rear <= max(ys) - 25:
            origin = (origin[0], front)
            settings["wipe_tower_y"] = [f"{max(float(tower_y[0]), rear):g}", *tower_y[1:]]

    settings.update(
        {
            "layer_height": str(LAYER_MM),
            "initial_layer_print_height": f"{FIRST_LAYER_MM:.2f}",
            "sparse_infill_density": "100%",
            "sparse_infill_pattern": "rectilinear",
            "enable_support": "0",
            "print_sequence": "by layer",
        }
    )
    diameters = settings.get("nozzle_diameter")
    if isinstance(diameters, (str, int, float)):
        diameters = [diameters]
    try:
        if diameters and all(float(value) == 0.4 for value in diameters):
            settings["initial_layer_line_width"] = f"{FIRST_LAYER_LINE_WIDTH_MM:.2f}"
    except (TypeError, ValueError):
        # Keep the imported width when the nozzle size is unavailable.
        pass
    return settings, origin, application


def profile_palette(path, slots=None, *, reference=False, allow_portable=False):
    if allow_portable:
        try:
            with ZipFile(path) as project:
                names = project.namelist()
                if CONFIG not in names and PALETTE_CONFIG in names:
                    palette = FilamentPalette.decode(project.read(PALETTE_CONFIG))
                    if slots is not None:
                        by_slot = {filament.slot: filament for filament in palette.filaments}
                        if len(set(slots)) != len(slots) or not set(slots) <= by_slot.keys():
                            raise ValueError("Choose distinct slots from this model or import a printer project.")
                        if set(slots) != by_slot.keys():
                            return FilamentPalette.custom(by_slot[slot] for slot in slots), palette.filaments
                    return palette, palette.filaments
        except BadZipFile as error:
            raise ValueError("Choose a valid 3MF file with filament settings.") from error
    settings, _, _ = load_profile(path, slots)
    types = settings.get("filament_type", [])
    available = []
    for index, color in enumerate(settings["filament_colour"]):
        kind = types[index] if index < len(types) and types[index] else "Filament"
        color = color[:7] if isinstance(color, str) else ""
        available.append(Filament(index + 1, f"{kind} {index + 1}", color if HEX_COLOR.fullmatch(color) else "#808080"))
    with ZipFile(path) as project:
        if slots is None and PALETTE_CONFIG in project.namelist():
            palette = FilamentPalette.decode(project.read(PALETTE_CONFIG))
            if max(palette.slots) > len(available):
                raise ValueError("The saved color map refers to a missing slicer slot.")
            return palette, tuple(available)
    default_slots = DEFAULT_SLOTS if len(available) >= len(DEFAULT_SLOTS) else tuple(range(1, len(available) + 1))
    selected_slots = tuple(slots) if slots is not None else default_slots
    if reference and selected_slots == DEFAULT_SLOTS:
        return DEFAULT_PALETTE, tuple(available)
    return FilamentPalette.custom(available[slot - 1] for slot in selected_slots), tuple(available)


def core(name):
    return f"{{{CORE}}}{name}"


def production(name):
    return f"{{{PRODUCTION}}}{name}"


def add_mesh(resources, number, name, vertices, triangles, *, material=None, material_id=None):
    attributes = {"id": str(number), "type": "model", "name": name}
    if material is None:
        attributes[production("UUID")] = str(uuid4())
    else:
        attributes.update(pid=str(material_id), pindex=str(material))
    obj = ET.SubElement(
        resources, core("object"), attributes,
    )
    mesh = ET.SubElement(obj, core("mesh"))
    vertex_list = ET.SubElement(mesh, core("vertices"))
    for x, y, z in vertices:
        ET.SubElement(vertex_list, core("vertex"), x=f"{x:.3f}", y=f"{y:.3f}", z=f"{z:.3f}")
    triangle_list = ET.SubElement(mesh, core("triangles"))
    for a, b, c in triangles:
        ET.SubElement(triangle_list, core("triangle"), v1=str(a), v2=str(b), v3=str(c))


def material_meshes(layers, top_regions, color_count, z_levels, face_meshes, width, depth):
    # The planner keeps recipes in viewing order, from backing to face.
    # Reverse the stack and mirror the artwork for a face-down build.
    voxels = layers[::-1, ::-1, ::-1].transpose(1, 0, 2)
    if z_levels != Z_LEVELS and voxels.shape[2] > 1:
        starts = np.r_[True, np.any(voxels[:, :, 1:] != voxels[:, :, :-1], axis=(0, 1))]
        if top_regions:
            starts[1] = True
        voxels = voxels[:, :, starts]
        z_levels = tuple(np.asarray(z_levels)[np.r_[starts, True]])
    for material in range(color_count):
        occupied = voxels == material
        if top_regions:
            occupied[:, :, 0] = False
        if occupied.any():
            vertices, triangles = make_mesh(occupied, z_levels, width, depth=depth)
            verify_mesh(vertices, triangles, occupied, z_levels, width, depth=depth)
            yield material, False, vertices, triangles

    for material, polygons in top_regions or ():
        vertices, triangles = (make_face_mesh(polygons, z_levels, width, depth=depth)
                               if face_meshes is None else face_meshes[material])
        yield material, True, vertices, triangles


def artwork_meshes(layers, top_regions, names, z_levels=Z_LEVELS, face_meshes=None, *, width=WIDTH_MM, depth=None,
                   meshes=None):
    if meshes is None:
        meshes = material_meshes(layers, top_regions, len(names), z_levels, face_meshes, width, depth)
    for material, face, vertices, triangles in meshes:
        number = material + 1 + (len(names) if face else 0)
        name = f"{names[material]} artwork face" if face else names[material]
        yield number, material, name, vertices, triangles


def filament_part_names(palette, slots):
    """Name parts from their RGB swatches, with the configured slot as a disambiguator."""
    families = ((15, "Red"), (45, "Orange"), (72, "Yellow"), (155, "Green"),
                (195, "Cyan"), (255, "Blue"), (290, "Purple"), (330, "Pink"), (360, "Red"))
    names = []
    for filament, slot in zip(palette.filaments, slots, strict=True):
        hue, saturation, value = rgb_to_hsv(*(component / 255 for component in bytes.fromhex(filament.color[1:])))
        if value < 0.2:
            name = "Black"
        elif saturation < 0.16:
            name = "White" if value >= 0.92 else "Gray"
        else:
            name = next(label for end, label in families if hue * 360 < end)
            if name == "Orange" and value < 0.6:
                name = "Brown"
        names.append(f"{name} (slot {slot})")
    return tuple(names)


def write_package(destination, model, image, *, xml_parts=(), data_parts=()):
    types = ET.Element("Types", xmlns=CONTENT_TYPES)
    for extension, content_type in (
        ("rels", "application/vnd.openxmlformats-package.relationships+xml"),
        ("model", MODEL_CONTENT_TYPE),
        ("png", "image/png"),
        ("config", "application/octet-stream"),
    ):
        ET.SubElement(types, "Default", Extension=extension, ContentType=content_type)
    links = ET.Element("Relationships", xmlns=RELATIONSHIPS)
    ET.SubElement(links, "Relationship", Target="/" + MODEL_PATH, Id="model", Type=MODEL_RELATIONSHIP)
    ET.SubElement(links, "Relationship", Target="/" + PREVIEW_PATH, Id="thumbnail", Type=THUMBNAIL_RELATIONSHIP)
    thumbnail = BytesIO()
    image.resize(fitted_image_size(image.size, 320), Image.Resampling.NEAREST).save(thumbnail, format="PNG")

    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as project:
        for path, tree in (("[Content_Types].xml", types), ("_rels/.rels", links), (MODEL_PATH, model), *xml_parts):
            compression_level = 1 if path in (MODEL_PATH, PART_PATH) else None
            project.writestr(path, ET.tostring(tree, encoding="utf-8", xml_declaration=True),
                             compresslevel=compression_level)
        project.writestr(PREVIEW_PATH, thumbnail.getvalue())
        for path, content in data_parts:
            project.writestr(path, content)


def add_filament_assignment(obj, number, name, slot):
    part = ET.SubElement(obj, "part", id=str(number), subtype="normal_part")
    ET.SubElement(part, "metadata", key="name", value=name)
    ET.SubElement(part, "metadata", key="extruder", value=str(slot))


def build_project(destination, title, layers, image, profile, origin, application, slots, top_regions=None, *,
                  palette=None, z_levels=Z_LEVELS, face_meshes=None, width=WIDTH_MM, depth=None, prepared_meshes=None):
    ET.register_namespace("", CORE)
    ET.register_namespace("p", PRODUCTION)
    model = ET.Element(
        core("model"), {"unit": "millimeter", "xmlns:BambuStudio": "http://schemas.bambulab.com/package/2021",
                        "requiredextensions": "p"},
    )
    if application:
        ET.SubElement(model, core("metadata"), name="Application").text = application
    ET.SubElement(model, core("metadata"), name="BambuStudio:3mfVersion").text = "1"
    ET.SubElement(model, core("metadata"), name="Title").text = title
    resources = ET.SubElement(model, core("resources"))
    names = filament_part_names(palette or DEFAULT_PALETTE, slots)
    assembly_id = str(len(names) * (2 if top_regions else 1) + 1)
    assembly = ET.SubElement(
        resources, core("object"), {"id": assembly_id, "type": "model", production("UUID"): str(uuid4())},
    )
    components = ET.SubElement(assembly, core("components"))
    build = ET.SubElement(model, core("build"), {production("UUID"): str(uuid4())})
    transform = f"1 0 0 0 1 0 0 0 1 {origin[0]:g} {origin[1]:g} 0"
    ET.SubElement(
        build, core("item"),
        {"objectid": assembly_id, "transform": transform, "printable": "1", production("UUID"): str(uuid4())},
    )

    geometry = ET.Element(core("model"), unit="millimeter")
    meshes = ET.SubElement(geometry, core("resources"))
    settings = ET.Element("config")
    obj = ET.SubElement(settings, "object", id=assembly_id)
    ET.SubElement(obj, "metadata", key="name", value=title)
    for number, material, name, vertices, triangles in artwork_meshes(layers, top_regions, names, z_levels, face_meshes,
                                                                     width=width, depth=depth, meshes=prepared_meshes):
        add_mesh(meshes, number, name, vertices, triangles)
        ET.SubElement(
            components, core("component"),
            {production("path"): "/" + PART_PATH, "objectid": str(number), production("UUID"): str(uuid4())},
        )
        add_filament_assignment(obj, number, name, slots[material])

    plate = ET.SubElement(settings, "plate")
    ET.SubElement(plate, "metadata", key="plater_id", value="1")
    ET.SubElement(plate, "metadata", key="thumbnail_file", value=PREVIEW_PATH)
    instance = ET.SubElement(plate, "model_instance")
    ET.SubElement(instance, "metadata", key="object_id", value=assembly_id)
    ET.SubElement(instance, "metadata", key="instance_id", value="0")
    ET.SubElement(instance, "metadata", key="identify_id", value="1")
    assemble = ET.SubElement(settings, "assemble")
    ET.SubElement(assemble, "assemble_item", object_id=assembly_id, instance_id="0", transform=transform, offset="0 0 0")

    part_links = ET.Element("Relationships", xmlns=RELATIONSHIPS)
    ET.SubElement(part_links, "Relationship", Target="/" + PART_PATH, Id="geometry", Type=MODEL_RELATIONSHIP)
    data = [(CONFIG, json.dumps(profile))]
    if palette is not None:
        data.append((PALETTE_CONFIG, palette.encode()))
    write_package(destination, model, image, xml_parts=(
        ("3D/_rels/3dmodel.model.rels", part_links), (PART_PATH, geometry), (MODEL_SETTINGS, settings),
    ), data_parts=data)


def build_portable_project(destination, title, layers, image, palette, top_regions, estimated_changes, *,
                           z_levels=Z_LEVELS, face_meshes=None, width=WIDTH_MM, depth=None, prepared_meshes=None):
    ET.register_namespace("", CORE)
    model = ET.Element(core("model"), unit="millimeter")
    ET.SubElement(model, core("metadata"), name="Application").text = "Filament Budget"
    ET.SubElement(model, core("metadata"), name="Title").text = title
    ET.SubElement(model, core("metadata"), name="Description").text = (
        f"Face-down artwork. Use {FIRST_LAYER_MM:.2f} mm first-layer height and {LAYER_MM:.2f} mm regular layers. "
        f"Use {FIRST_LAYER_LINE_WIDTH_MM:.2f} mm first-layer width for a 0.4 mm nozzle. "
        f"Print height: {z_levels[-1]:.2f} mm. Planned filament changes: {estimated_changes}. "
        "Check the actual count in your slicer."
    )
    resources = ET.SubElement(model, core("resources"))
    assembly_id = str(2 * len(palette.filaments) + 1)
    material_id = str(int(assembly_id) + 1)
    materials = ET.SubElement(resources, core("basematerials"), id=material_id)
    for filament in palette.filaments:
        ET.SubElement(materials, core("base"), name=filament.name, displaycolor=filament.color + "FF")
    settings = ET.Element("config")
    obj = ET.SubElement(settings, "object", id=assembly_id)
    ET.SubElement(obj, "metadata", key="name", value=title)
    parts = []
    names = filament_part_names(palette, palette.slots)
    for number, material, name, vertices, triangles in artwork_meshes(layers, top_regions, names, z_levels, face_meshes,
                                                                     width=width, depth=depth, meshes=prepared_meshes):
        add_mesh(resources, number, name, vertices, triangles, material=material, material_id=material_id)
        add_filament_assignment(obj, number, name, palette.slots[material])
        parts.append(number)

    assembly = ET.SubElement(resources, core("object"), id=assembly_id, type="model", name=title)
    components = ET.SubElement(assembly, core("components"))
    for number in parts:
        ET.SubElement(components, core("component"), objectid=str(number))
    build = ET.SubElement(model, core("build"))
    ET.SubElement(build, core("item"), objectid=assembly_id)
    write_package(destination, model, image, xml_parts=((MODEL_SETTINGS, settings),),
                  data_parts=((PALETTE_CONFIG, palette.encode()),))


def verify_slice(project, folder, slicer, expected_layers):
    output = folder / "slice"
    output.mkdir()
    command = [
        str(slicer), "--datadir", str(folder / "slicer-data"), "--debug", "2",
        "--slice", "1", "--outputdir", str(output), str(project),
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=180, check=False)
    files = list(output.glob("*.gcode"))
    if result.returncode or len(files) != 1:
        detail = (result.stdout + result.stderr).strip().splitlines()
        suffix = "\n" + "\n".join(detail[-4:]) if detail else ""
        raise ValueError("OrcaSlicer could not verify this project." + suffix)
    layer_count = changes = filaments = None
    with files[0].open() as gcode:
        for line in gcode:
            if match := SWAP_COUNT.match(line):
                changes = int(match[1])
            if match := LAYER_COUNT.match(line):
                layer_count = int(match[1])
            if match := FILAMENT_LIST.match(line):
                filaments = {int(slot) for slot in match[1].split(",")}
            if layer_count is not None and changes is not None:
                break
    # OrcaSlicer omits the swap total on single-filament jobs. Require its
    # explicit single-filament report before accepting an omitted total.
    if changes is None and filaments is not None and len(filaments) == 1:
        changes = 0
    if layer_count != expected_layers or changes is None:
        raise ValueError(f"OrcaSlicer did not report {expected_layers} layers and an actual filament-change count.")
    return layer_count, changes


@dataclass(frozen=True)
class PreparedArtwork:
    plan: Plan | StackPlan
    stack: LayerStack
    layers: np.ndarray
    image: Image.Image
    regions: list | None
    z_levels: tuple
    face_meshes: dict | None
    follow_edges: bool
    width: float = WIDTH_MM
    depth: float = WIDTH_MM

    @cached_property
    def meshes(self):
        return tuple(material_meshes(self.layers, self.regions, int(self.layers.max()) + 1,
                                     self.z_levels, self.face_meshes, self.width, self.depth))

    def grid_layer(self, number):
        if not 1 <= number <= self.stack.total:
            raise ValueError("Layer number is outside the print stack.")
        low, high = self.stack.heights[number - 1:number + 1]
        index = np.searchsorted(self.z_levels, (low + high) / 2) - 1
        return self.layers[:, :, -1 - index]


def prepare_artwork(planner, plan, *, progress=lambda _: None, test_crop=None, follow_edges=True, on_grid=None):
    width, depth = planner.footprint
    columns, rows = planner.print_size.raster_size(planner.source_size)
    progress(f"Rendering {columns} × {rows} at {width:g} × {depth:g} mm with {plan.changes} estimated changes…")
    masks, grid_image = planner.render(plan)
    follow_edges = follow_edges and test_crop is None
    z_levels = planner.mesh_heights
    if on_grid is not None and test_crop is None:
        on_grid(PreparedArtwork(plan, planner.stack, masks, grid_image, None, z_levels, None,
                                follow_edges, width, depth))
    if follow_edges:
        progress("Following edges in the source image…")
    regions = planner.top_geometry(plan, masks, follow_edges=follow_edges)
    if test_crop is not None:
        from print_coupon import build_test_coupon

        masks, image, regions = build_test_coupon(planner, plan, test_crop, masks, grid_image, regions)
    try:
        face_meshes = {material: make_face_mesh(polygons, z_levels, width, depth=depth)
                       for material, polygons in regions} if regions else None
    except AssertionError:
        if not follow_edges or regions is None:
            raise
        progress("Using the grid outline after a mesh validation check…")
        regions = planner.top_geometry(plan, masks)
        face_meshes = {material: make_face_mesh(polygons, z_levels, width, depth=depth)
                       for material, polygons in regions} if regions else None
    if test_crop is None:
        image = planner.geometry_preview(masks, regions) if regions is not None else grid_image
    return PreparedArtwork(plan, planner.stack, masks, image, regions, z_levels, face_meshes, follow_edges, width, depth)


def artwork_for_export(planner, plan, prepared, progress, test_crop, follow_edges):
    if (test_crop is None and prepared is not None and prepared.plan is plan and prepared.follow_edges == follow_edges
            and (prepared.width, prepared.depth) == planner.footprint
            and prepared.layers.shape[:2][::-1] == planner.print_size.raster_size(planner.source_size)):
        return prepared
    return prepare_artwork(planner, plan, progress=progress, test_crop=test_crop, follow_edges=follow_edges)


def export_standalone(planner, budget, destination, *,
                      progress: Callable[[str], None] = lambda _: None, test_crop=None, follow_edges=True,
                      prepared=None, on_saved=None, project_template=None):
    """Write a portable model or a configured slicer project without running a slicer."""
    destination = Path(destination).resolve()
    if project_template is not None:
        template_path = Path(project_template)
        if destination == template_path.resolve() or (
            destination.exists() and template_path.exists() and destination.samefile(template_path)
        ):
            raise ValueError("Save the export to a different file from the slicer template.")
        width, depth = planner.footprint
        settings, origin, application = load_profile(template_path, planner.palette.slots, width=width, depth=depth)
        if application and application.startswith("BambuStudio") and settings["printer_model"].startswith("Bambu Lab "):
            # Bambu's equivalent of Orca's rectilinear token at 100% infill.
            settings["sparse_infill_pattern"] = "zig-zag"
        for filament in planner.palette.filaments:
            settings["filament_colour"][filament.slot - 1] = filament.color
    plan = planner.choose(budget)
    if test_crop is not None and not planner.has_protected_top(plan):
        raise ValueError("A comparison needs a protected detail and a filament-change cap that allows contrast.")
    with TemporaryDirectory(prefix=".filament-budget-", dir=destination.parent) as temporary:
        project = Path(temporary) / "candidate.3mf"
        artwork = artwork_for_export(planner, plan, prepared, progress, test_crop, follow_edges)
        if project_template is None:
            build_portable_project(project, destination.stem, artwork.layers, artwork.image, planner.palette,
                                   artwork.regions, plan.changes, z_levels=artwork.z_levels,
                                   width=artwork.width, depth=artwork.depth, prepared_meshes=artwork.meshes)
        else:
            if planner.has_protected_top(plan):
                settings["wall_generator"] = "arachne"
            build_project(project, destination.stem, artwork.layers, artwork.image, settings, origin, application,
                          planner.palette.slots, artwork.regions, palette=planner.palette,
                          z_levels=artwork.z_levels, width=artwork.width, depth=artwork.depth,
                          prepared_meshes=artwork.meshes)
        project.replace(destination)
    if on_saved is not None:
        on_saved(artwork)
    return plan, artwork.image, planner.stack.total, plan.changes


def export_verified(planner, budget, destination, profile, slicer, slots=None,
                    progress: Callable[[str], None] = lambda _: None, *, test_crop=None, follow_edges=True,
                    prepared=None, on_saved=None):
    title = Path(destination).stem
    palette = planner.palette
    slots = tuple(slots) if slots is not None else palette.slots
    width, depth = planner.footprint
    settings, origin, application = load_profile(profile, slots, width=width, depth=depth)
    if palette.slots != slots:
        remapped = tuple(replace(f, slot=slot) for f, slot in zip(palette.filaments, slots, strict=True))
        palette = FilamentPalette(remapped, calibrated=palette.calibrated)
    for filament in palette.filaments:
        settings["filament_colour"][filament.slot - 1] = filament.color
    if not slicer:
        raise ValueError("Could not find the OrcaSlicer command-line program.")
    estimate_cap = min(budget, planner.max_estimate)
    keep_protection = test_crop is not None or planner.has_protected_top(planner.choose(estimate_cap))
    for attempt in range(4):
        # Use the lowest feasible estimate if the slicer repeatedly spends more swaps.
        if attempt == 3:
            estimate_cap = planner.minimum_changes
        plan = planner.choose(estimate_cap)
        if keep_protection and not planner.has_protected_top(plan):
            raise ValueError("No protected print passed this filament-change cap. Try a higher cap.")
        # The variable-width walls retain the narrow letter strokes and
        # their openings in the sliced detail geometry.
        print_settings = settings | {"wall_generator": "arachne"} if planner.has_protected_top(plan) else settings
        destination = Path(destination).resolve()
        with TemporaryDirectory(prefix=".filament-budget-", dir=destination.parent) as temporary:
            folder = Path(temporary)
            project = folder / "candidate.3mf"

            artwork = artwork_for_export(planner, plan, prepared, progress, test_crop, follow_edges)
            build_project(project, title, artwork.layers, artwork.image, print_settings, origin, application, slots,
                          artwork.regions, palette=palette, z_levels=artwork.z_levels,
                          width=artwork.width, depth=artwork.depth, prepared_meshes=artwork.meshes)
            progress("Slicing to verify the filament-change count…")
            layers, changes = verify_slice(project, folder, slicer, planner.stack.total)
            if changes <= budget:
                project.replace(destination)
                if on_saved is not None:
                    on_saved(artwork)
                return plan, artwork.image, layers, changes
        if estimate_cap == planner.minimum_changes:
            break
        estimate_cap = max(planner.minimum_changes, min(estimate_cap - 1, plan.changes - max(1, changes - budget)))
    raise ValueError("No candidate passed the selected filament-change cap.")
