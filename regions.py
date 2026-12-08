"""Connected filament regions on a print layer."""

import numpy as np


def small_regions(layer, limit, *, color_count=0):
    """Yield small components and the boundary edges they share with larger ones."""
    if layer.min() == layer.max():
        return
    height, width = layer.shape
    stride = width + 2
    colors = np.pad(layer.astype(np.int16), 1, constant_values=-1).ravel().tolist()
    regions = [-1] * len(colors)
    sizes, small = [], []
    for y in range(1, height + 1):
        for start in range(y * stride + 1, y * stride + width + 1):
            if regions[start] >= 0:
                continue
            number = len(sizes)
            color = colors[start]
            cells, edges = [start], []
            regions[start] = number
            for cell in cells:
                for neighbor in (cell - stride, cell + stride, cell - 1, cell + 1):
                    other = colors[neighbor]
                    if other == color and regions[neighbor] < 0:
                        regions[neighbor] = number
                        cells.append(neighbor)
                    elif len(cells) <= limit and other >= 0 and other != color:
                        edges.append(neighbor)
            sizes.append(len(cells))
            if len(cells) <= limit:
                small.append((cells, edges))

    for cells, edges in small:
        adjacent = [colors[neighbor] for neighbor in edges if sizes[regions[neighbor]] > limit]
        if adjacent:
            rows, columns = np.divmod(cells, stride)
            yield np.column_stack((rows - 1, columns - 1)), np.bincount(adjacent, minlength=color_count)
