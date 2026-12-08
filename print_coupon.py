"""Build two same-scale print samples from matching areas of an artwork."""

from math import isfinite

import numpy as np
from PIL import Image

from planner import GRID_SIDE, WIDTH_MM


CELL_MM = WIDTH_MM / GRID_SIDE
GAP_CELLS = round(4 / CELL_MM)
ALBUM_TEST_CROP = (21, 68.5, 35.5, 78)


def crop_cells(bounds):
    if not all(isfinite(value) for value in bounds):
        raise ValueError("Select a rectangle inside the image.")
    left, top, right, bottom = (round(value / CELL_MM) for value in bounds)
    width, height = right - left, bottom - top
    if not (0 <= left < right <= GRID_SIDE and 0 <= top < bottom <= GRID_SIDE):
        raise ValueError("Select a rectangle inside the image.")
    if min(width, height) * CELL_MM < 2:
        raise ValueError("Select an area at least 2 mm wide and tall.")
    if 2 * width + GAP_CELLS > GRID_SIDE:
        raise ValueError("The sample can be up to 38 mm wide so both copies fit on the plate.")
    return left, top, right, bottom


def validate_test_crop(planner, bounds):
    from shapely import box

    cells = crop_cells(bounds)
    shape = box(*(coordinate * CELL_MM for coordinate in cells))
    if planner.details is None or planner.details.core.intersection(shape).area <= 0:
        raise ValueError("Include a protected line or lettering in the test crop.")
    return cells, shape


def build_test_coupon(planner, plan, bounds, protected, protected_image, protected_regions):
    from shapely import get_parts
    from shapely.affinity import translate

    from cover_strokes import PRECISION_MM, grid_polygons

    (left, top, right, bottom), shape = validate_test_crop(planner, bounds)
    width, height = right - left, bottom - top
    left_sample = (GRID_SIDE - (2 * width + GAP_CELLS)) // 2
    right_sample = left_sample + width + GAP_CELLS
    row = (GRID_SIDE - height) // 2
    baseline, baseline_image = planner.render(plan, protect=False)
    canvas = np.full_like(baseline, 255)
    preview = Image.new("RGB", (GRID_SIDE * 3, GRID_SIDE * 3), "#333333")
    regions = [[] for _ in planner.palette.filaments]

    baseline_regions = [(material, get_parts(grid_polygons(baseline[:, :, -1], material, WIDTH_MM)))
                        for material in np.unique(baseline[top:bottom, left:right, -1])]
    for column, layers, image, parts in (
        (left_sample, baseline, baseline_image, baseline_regions),
        (right_sample, protected, protected_image, protected_regions),
    ):
        canvas[row:row + height, column:column + width] = layers[top:bottom, left:right]
        scale = image.width / GRID_SIDE
        sample = image.crop(tuple(round(v * scale) for v in (left, top, right, bottom)))
        preview.paste(sample.resize((width * 3, height * 3), Image.Resampling.NEAREST), (column * 3, row * 3))
        for material, polygons in parts:
            for polygon in polygons:
                overlap = polygon.intersection(shape, grid_size=PRECISION_MM)
                regions[material].extend(translate(part, (column - left) * CELL_MM, (row - top) * CELL_MM)
                                         for part in get_parts(overlap) if part.geom_type == "Polygon" and part.area > 0)

    return canvas, preview, [(material, parts) for material, parts in enumerate(regions) if parts]
