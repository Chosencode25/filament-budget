"""Physical dimensions for the artwork face and backing layers."""

from dataclasses import dataclass


WIDTH_MM = 80
GRID_SIDE = 160
MIN_PRINT_WIDTH = 40
MAX_PRINT_WIDTH = 200
QUALITY_LEVELS = {"Draft": 0.625, "Standard": 0.50, "Fine": 0.40}


def fitted_image_size(image_size, longest_side):
    return tuple(max(1, round(value * longest_side / max(image_size))) for value in image_size)


@dataclass(frozen=True)
class PrintSize:
    width: int = WIDTH_MM
    quality: str = "Standard"

    def __post_init__(self):
        if type(self.width) is not int or not MIN_PRINT_WIDTH <= self.width <= MAX_PRINT_WIDTH:
            raise ValueError(f"Choose a width from {MIN_PRINT_WIDTH} to {MAX_PRINT_WIDTH} mm.")
        if not isinstance(self.quality, str) or self.quality not in QUALITY_LEVELS:
            raise ValueError("Choose Draft, Standard, or Fine quality.")

    @property
    def grid_side(self):
        return round(self.width / QUALITY_LEVELS[self.quality])

    def raster_size(self, image_size):
        return fitted_image_size(image_size, self.grid_side)

    def footprint(self, image_size):
        return tuple(value * self.width / max(image_size) for value in image_size)


DEFAULT_PRINT_SIZE = PrintSize()

FIRST_LAYER_MM = 0.12
FIRST_LAYER_LINE_WIDTH_MM = 0.42
LAYER_MM = 0.08
ART_LAYER_COUNT = 3
BACKING_LAYER_COUNT = 10
ARTWORK_END_MM = round(FIRST_LAYER_MM + (ART_LAYER_COUNT - 1) * LAYER_MM, 2)
TOTAL_HEIGHT_MM = round(ARTWORK_END_MM + BACKING_LAYER_COUNT * LAYER_MM, 2)
Z_LEVELS = (0.0, FIRST_LAYER_MM, round(FIRST_LAYER_MM + LAYER_MM, 2), ARTWORK_END_MM, TOTAL_HEIGHT_MM)


def layer_heights(count):
    """Return the boundaries of every physical print layer in bed order."""
    return (0.0, *(round(FIRST_LAYER_MM + index * LAYER_MM, 2) for index in range(count)))
