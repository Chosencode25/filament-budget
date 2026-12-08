"""CIE color conversions and perceptual color distance."""

import numpy as np


SRGB_TO_XYZ = np.array([
    [0.4124564, 0.3575761, 0.1804375],
    [0.2126729, 0.7151522, 0.0721750],
    [0.0193339, 0.1191920, 0.9503041],
])
D65_WHITE = np.array([0.95047, 1.0, 1.08883])


def srgb_to_linear(rgb):
    srgb = np.asarray(rgb) / 255.0
    return np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(rgb):
    linear = np.clip(rgb, 0, 1)
    srgb = np.where(linear <= 0.0031308, linear * 12.92, 1.055 * linear ** (1 / 2.4) - 0.055)
    return np.rint(srgb * 255).astype(np.uint8)


def srgb_to_lab(rgb):
    linear = srgb_to_linear(rgb)
    xyz = (linear @ SRGB_TO_XYZ.T) / D65_WHITE
    delta = 6 / 29
    x, y, z = np.where(xyz > delta**3, np.cbrt(xyz), xyz / (3 * delta**2) + 4 / 29).T
    return np.column_stack((116 * y - 16, 500 * (x - y), 200 * (y - z)))


def delta_e_2000(first, second):
    """Broadcast CIEDE2000 between arrays of CIELAB colors."""
    light_first, a_first, b_first = np.moveaxis(first, -1, 0)
    light_second, a_second, b_second = np.moveaxis(second, -1, 0)
    chroma_average = (np.hypot(a_first, b_first) + np.hypot(a_second, b_second)) / 2
    strength = chroma_average**7
    a_factor = 1.5 - 0.5 * np.sqrt(strength / (strength + 25**7))
    a_first = a_first * a_factor
    a_second = a_second * a_factor
    chroma_first = np.hypot(a_first, b_first)
    chroma_second = np.hypot(a_second, b_second)
    hue_first = np.rad2deg(np.arctan2(b_first, a_first)) % 360
    hue_second = np.rad2deg(np.arctan2(b_second, a_second)) % 360
    chroma_product = chroma_first * chroma_second
    hue_difference = hue_second - hue_first
    short_difference = np.where(
        np.abs(hue_difference) <= 180, hue_difference,
        hue_difference - np.copysign(360, hue_difference),
    )
    short_difference = np.where(chroma_product == 0, 0, short_difference)
    delta_hue = 2 * np.sqrt(chroma_product) * np.sin(np.deg2rad(short_difference) / 2)
    delta_light = light_second - light_first
    delta_chroma = chroma_second - chroma_first
    light_average = (light_first + light_second) / 2
    chroma_average = (chroma_first + chroma_second) / 2
    hue_sum = hue_first + hue_second
    hue_average = np.where(
        chroma_product == 0, hue_sum,
        np.where(np.abs(hue_difference) <= 180, hue_sum, hue_sum + np.where(hue_sum < 360, 360, -360)) / 2,
    )
    radians = np.deg2rad(hue_average)
    hue_scale = (
        1 - 0.17 * np.cos(radians - np.deg2rad(30)) + 0.24 * np.cos(2 * radians)
        + 0.32 * np.cos(3 * radians + np.deg2rad(6)) - 0.20 * np.cos(4 * radians - np.deg2rad(63))
    )
    light_center = (light_average - 50)**2
    normalized_light = delta_light / (1 + 0.015 * light_center / np.sqrt(20 + light_center))
    normalized_chroma = delta_chroma / (1 + 0.045 * chroma_average)
    normalized_hue = delta_hue / (1 + 0.015 * chroma_average * hue_scale)
    theta = np.deg2rad(30 * np.exp(-((hue_average - 275) / 25)**2))
    chroma_term = chroma_average**7
    rotation = -2 * np.sqrt(chroma_term / (chroma_term + 25**7)) * np.sin(2 * theta)
    return np.sqrt(normalized_light**2 + normalized_chroma**2 + normalized_hue**2
                   + rotation * normalized_chroma * normalized_hue)


def distance_matrix(image_lab, palette_lab):
    distances = np.empty((len(image_lab), len(palette_lab)), dtype=np.float32)
    for start in range(0, len(image_lab), 2048):
        batch = slice(start, start + 2048)
        distances[batch] = delta_e_2000(image_lab[batch, None, :], palette_lab[None, :, :])
    return distances
