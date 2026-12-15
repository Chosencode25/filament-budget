"""Reflected-light calibration for a four-slot, face-down print."""

from dataclasses import replace
from itertools import permutations, product
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from color_math import srgb_to_linear
from filament_palette import FilamentPalette, RECIPES, generate_map, rgb_colors
from print_dimensions import FIRST_LAYER_MM, LAYER_MM, Z_LEVELS
from slicer_project import build_project, load_profile

COLUMNS, ROWS = 22, 16
PITCH = 5
WIDTH, DEPTH = COLUMNS * PITCH, ROWS * PITCH
MARKERS = np.array([[1.5, 1.5], [20.5, 1.5], [20.5, 14.5], [1.5, 14.5]])
PAIRS = np.array([(0, 0, middle, face) for face, middle in product(range(4), repeat=2)])
REFERENCES = [(x, y) for y in (1, 14) for x in (7, 11, 15)]


def card_grid():
    # Same backing-to-face order as layer_recipes. Each half has its own
    # backing, with the face color held constant across each group of 16.
    grid = np.zeros((ROWS, COLUMNS, 4), dtype=np.uint8)
    for half, left in enumerate((3, 11)):
        grid[3:11, left:left + 8] = RECIPES[64 * half:64 * (half + 1)].reshape(8, 8, 4)
    grid[11, 3:19] = PAIRS
    grid[12, 3:19] = np.repeat(np.arange(4), 4)[:, None]
    for x, y in MARKERS.astype(int):
        grid[y, x] = 3
    grid[1, 3:6] = 3  # Orientation bar by the top-left marker.
    for x, y in REFERENCES:
        grid[y, x + 1] = 3
    return grid


def export_card(palette, profile, destination):
    if len(palette.slots) != 4:
        raise ValueError("Select four distinct filaments for calibration.")
    solids = rgb_colors(f.color for f in palette.filaments).astype(float)
    if (solids[0] - solids[-1]) @ [0.299, 0.587, 0.114] < 20:
        raise ValueError("The card needs more contrast between the lightest and darkest filament for readable markers.")
    destination = Path(destination).resolve()
    if destination == profile.resolve():
        raise ValueError("Save the card separately from the printer template.")
    settings, origin, application = load_profile(profile, palette.slots, width=WIDTH, depth=DEPTH)
    if application and application.startswith("BambuStudio"):
        settings["sparse_infill_pattern"] = "zig-zag"
    for filament in palette.filaments:
        settings["filament_colour"][filament.slot - 1] = filament.color
    grid = card_grid()
    colors = generate_map(palette).reshape(2, 4, 4, 4, 3)
    image = colors[(grid[..., 0] == 3).astype(int), grid[..., 3], grid[..., 2], grid[..., 1]]
    image[12, 3:19] = np.repeat(solids, 4, axis=0)
    with TemporaryDirectory(dir=destination.parent) as folder:
        candidate = Path(folder) / "card.3mf"
        build_project(candidate, "Four-filament calibration", grid, Image.fromarray(image),
                      settings, origin, application, palette.slots, palette=palette,
                      width=WIDTH, depth=DEPTH, z_levels=Z_LEVELS)
        candidate.replace(destination)


def detect_markers(image):
    """Look for isolated dark squares inside a light surround in each quadrant."""
    image = image.convert("L")
    image.thumbnail((720, 540))
    pixels = np.asarray(image, dtype=float)
    height, width = pixels.shape
    centers = []
    for x, y in ((0, 0), (1, 0), (1, 1), (0, 1)):
        left, top = x * width * 2 // 3, y * height * 2 // 3
        patch = pixels[top:top + height // 3, left:left + width // 3]
        best = 0
        center = None
        for size in range(max(3, width // 95), width // 21 + 1, 2):
            if min(patch.shape) <= size * 2:
                break
            def offset(dx, dy):
                return patch[size + dy:patch.shape[0] - size + dy, size + dx:patch.shape[1] - size + dx]

            ring = np.minimum.reduce([offset(i * size, j * size)
                                      for i, j in product((-1, 0, 1), repeat=2) if i or j])
            inner = np.maximum.reduce([offset(i * size // 3, j * size // 3)
                                       for i, j in product((-1, 0, 1), repeat=2)])
            score = ring - inner
            # Prefer the outermost marks over equally dark swatches.
            yy, xx = np.indices(score.shape)
            distance = (abs(xx - x * score.shape[1]) + abs(yy - y * score.shape[0]))
            score *= 1 - distance / (width + height)
            row, col = np.unravel_index(score.argmax(), score.shape)
            if score[row, col] > 20 and score[row, col] * size > best:
                best = score[row, col] * size
                center = (left + col + size, top + row + size)
        if center is None:
            return []
        centers.append(center)
    return np.array(centers) / (width, height)


def sample_card(image, centers):
    """Map patch interiors to the original photo with a projective transform."""
    points = np.array(centers, dtype=float) * image.size
    sides = np.roll(points, -1, axis=0) - points
    cross = sides[:, 0] * np.roll(sides[:, 1], -1) - sides[:, 1] * np.roll(sides[:, 0], -1)
    if np.any(cross <= 0) or np.any(np.linalg.norm(sides, axis=1) < [152, 104, 152, 104]):
        raise ValueError("Use a larger photo and mark all four centers clockwise from top left.")
    matrix, target = [], []
    for (x, y), (u, v) in zip(MARKERS, points, strict=True):
        matrix.extend(([x, y, 1, 0, 0, 0, -u*x, -u*y], [0, 0, 0, x, y, 1, -v*x, -v*y]))
        target.extend((u, v))
    transform = np.append(np.linalg.solve(matrix, target), 1).reshape(3, 3)
    y, x = np.indices((ROWS, COLUMNS))
    offsets = np.linspace(0.28, 0.72, 9)
    dx, dy = np.meshgrid(offsets, offsets)
    coords = np.stack((x[..., None] + dx.ravel(), y[..., None] + dy.ravel(),
                       np.ones((ROWS, COLUMNS, dx.size))), axis=-1)
    projected = coords @ transform.T
    xy = projected[..., :2] / projected[..., 2:]
    if not np.isfinite(xy).all() or (xy < 0).any() or (xy >= image.size).any():
        raise ValueError("Include the entire card in the photo and check the marker positions.")
    u, v = np.moveaxis(xy.astype(int), -1, 0)
    samples = np.asarray(image)[v, u].astype(float)
    colors = np.median(samples, axis=2)
    light = np.array([colors[y, x] for x, y in REFERENCES])
    dark = np.array([colors[y, x + 1] for x, y in REFERENCES])
    contrast = np.median(light - dark, axis=0)
    luma = np.array([.299, .587, .114])
    bar = np.median(colors[1, 3:6], axis=0)
    if contrast @ luma < 15 or (bar - np.median(dark, axis=0)) @ luma > (contrast @ luma) * .45:
        raise ValueError("Check marker centers and put the dark bar at top left. Use contrasting filaments.")
    for mx, my in MARKERS.astype(int):
        if (colors[my, mx + 1] - colors[my, mx]) @ luma < 0.4 * (contrast @ luma):
            raise ValueError("Check the four corner markers and try again.")
    # Normalize illumination to the median of the repeated light filament.
    # Its actual hue stays intact even when the set has no neutral white.
    design = np.array([[1, x, y] for x, y in REFERENCES])
    gains = np.linalg.lstsq(design, light.mean(axis=1), rcond=None)[0]
    field = gains[0] + gains[1]*x + gains[2]*y
    if field.min() < 0.55 * field.max():
        raise ValueError("Lighting varies too much. Retake the photo in even, diffuse light.")
    corrected = np.clip(colors * (np.median(field) / field)[..., None], 0, 255)
    spread = np.percentile(np.abs(samples - colors[:, :, None]), 85, axis=2)
    noisy = np.flatnonzero(spread[3:13, 3:19].max(axis=-1) > 24).tolist()
    if len(noisy) > 12:
        raise ValueError("Too many uneven samples. Check alignment, focus and glare.")
    return np.rint(corrected).astype(np.uint8), tuple(noisy)


def fit_transmission(solids, recipes, observed):
    """Fit effective RGB transmission per 0.08 mm using bounded coordinate descent."""
    solid = srgb_to_linear(solids)
    target = srgb_to_linear(observed)
    values = np.full((4, 3), 0.5)
    candidates = np.linspace(0, 1, 101)[:, None, None]
    for _ in range(6):
        previous = values.copy()
        for index in range(4):
            predicted = solid[recipes[:, 0]]
            for layer in (1, 2, 3):
                label = recipes[:, layer]
                weight = np.where((label == index)[:, None], candidates, values[label])
                if layer == 3:
                    weight = weight ** (FIRST_LAYER_MM / LAYER_MM)
                predicted = solid[label] + weight * (predicted - solid[label])
            errors = np.mean((predicted - target) ** 2, axis=1)
            values[index] = errors.argmin(axis=0) / 100
        if np.array_equal(previous, values):
            break
    return values


def measure(palette, image, centers):
    colors, noisy = sample_card(image, centers)
    solids = np.rint(np.median(colors[12, 3:19].reshape(4, 4, 3), axis=1)).astype(np.uint8)
    expected = rgb_colors(f.color for f in palette.filaments).astype(float)
    distances = np.linalg.norm(expected[:, None] - solids[None, :], axis=2)
    best = min(distances[range(4), order].sum() for order in permutations(range(4)))
    if distances.trace() > best + 75:
        raise ValueError("The solid samples appear out of order. Check the card's slot assignments and colors.")
    triples = np.concatenate([colors[3:11, left:left + 8].reshape(64, 3) for left in (3, 11)])
    observed = np.vstack((triples, colors[11, 3:19]))
    transmission = fit_transmission(solids, np.vstack((RECIPES, PAIRS)), observed)
    def hex_color(rgb):
        return "#" + bytes(rgb).hex().upper()

    filaments = tuple(replace(f, color=hex_color(rgb), show_through=round(float(t.mean()) * 100, 1))
                      for f, rgb, t in zip(palette.filaments, solids, transmission, strict=True))
    result = FilamentPalette(filaments, measurements=tuple(map(hex_color, triples)), uneven_samples=noisy,
                             transmission=tuple(map(tuple, transmission.tolist())))
    return result, len(noisy)
