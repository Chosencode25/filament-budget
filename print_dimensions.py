"""Physical dimensions for the artwork face and backing layers."""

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
