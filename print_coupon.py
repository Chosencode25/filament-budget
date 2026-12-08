"""Build two same-scale print samples from matching areas of an artwork."""

from math import isfinite

import numpy as np
from PIL import Image

from planner import GRID_SIDE, WIDTH_MM


ALBUM_TEST_CROP = (21, 68.5, 35.5, 78)


def crop_cells(bounds, *, grid=(GRID_SIDE, GRID_SIDE), footprint=(WIDTH_MM, WIDTH_MM)):
    if not all(isfinite(value) for value in bounds):
        raise ValueError("Select a rectangle inside the image.")
    columns, rows = grid
    physical_width, depth = footprint
    x_step, y_step = physical_width / columns, depth / rows
    gap = round(4 / x_step)
    scale = max(footprint) / WIDTH_MM
    left, top, right, bottom = (round(value * scale / step)
                                for value, step in zip(bounds, (x_step, y_step, x_step, y_step), strict=True))
    width, height = right - left, bottom - top
    if not (0 <= left < right <= columns and 0 <= top < bottom <= rows):
        raise ValueError("Select a rectangle inside the image.")
    if min(width * x_step, height * y_step) < 2:
        raise ValueError("Select an area at least 2 mm wide and tall.")
    if 2 * width + gap > columns:
        raise ValueError(f"The sample can be up to {(columns - gap) // 2 * x_step:g} mm wide so both copies fit.")
    return left, top, right, bottom


def validate_test_crop(planner, bounds):
    from shapely import box

    size = planner.print_size
    grid = size.raster_size(planner.source_size)
    cells = crop_cells(bounds, grid=grid, footprint=planner.footprint)
    x_step, y_step = (length / count for length, count in zip(planner.footprint, grid, strict=True))
    shape = box(*(coordinate * step for coordinate, step in zip(cells, (x_step, y_step, x_step, y_step), strict=True)))
    if planner.details is None or planner.details.core.intersection(shape).area <= 0:
        raise ValueError("Include a protected line or lettering in the test crop.")
    return cells, shape


def build_test_coupon(planner, plan, bounds, protected, protected_image, protected_regions):
    from shapely import get_parts
    from shapely.affinity import translate

    from cover_strokes import PRECISION_MM, grid_polygons

    (left, top, right, bottom), shape = validate_test_crop(planner, bounds)
    columns, rows = planner.print_size.raster_size(planner.source_size)
    print_width, depth = planner.footprint
    x_step, y_step = print_width / columns, depth / rows
    gap = round(4 / x_step)
    width, height = right - left, bottom - top
    left_sample = (columns - (2 * width + gap)) // 2
    right_sample = left_sample + width + gap
    row = (rows - height) // 2
    baseline, baseline_image = planner.render(plan, protect=False)
    canvas = np.full_like(baseline, 255)
    preview = Image.new("RGB", (columns * 3, rows * 3), "#333333")
    regions = [[] for _ in planner.palette.filaments]

    baseline_regions = [(material, get_parts(grid_polygons(baseline[:, :, -1], material, print_width, depth=depth)))
                        for material in np.unique(baseline[top:bottom, left:right, -1])]
    for column, layers, image, parts in (
        (left_sample, baseline, baseline_image, baseline_regions),
        (right_sample, protected, protected_image, protected_regions),
    ):
        canvas[row:row + height, column:column + width] = layers[top:bottom, left:right]
        sx, sy = image.width / columns, image.height / rows
        sample = image.crop((round(left * sx), round(top * sy), round(right * sx), round(bottom * sy)))
        preview.paste(sample.resize((width * 3, height * 3), Image.Resampling.NEAREST), (column * 3, row * 3))
        for material, polygons in parts:
            for polygon in polygons:
                overlap = polygon.intersection(shape, grid_size=PRECISION_MM)
                regions[material].extend(translate(part, (column - left) * x_step, (row - top) * y_step)
                                         for part in get_parts(overlap) if part.geom_type == "Polygon" and part.area > 0)

    return canvas, preview, [(material, parts) for material, parts in enumerate(regions) if parts]
