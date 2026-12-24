"""Minimap geometry on the 1920×1080 reference frame, independent of the world map."""

import math

LEGACY_MINIMAP_CENTER = (156.0, 138.0)
LEGACY_MINIMAP_RADIUS = 113.25
MINIMAP_CENTER = (170.0, 163.5)
MINIMAP_RADIUS = 123.33
MINIMAP_SCALE = MINIMAP_RADIUS / LEGACY_MINIMAP_RADIUS
MINIMAP_ICON_SCALE = 1.16
MINIMAP_ARROW_CENTER = tuple(map(round, MINIMAP_CENTER))
# The bright sector rotates slightly above the circular border's centre.
MINIMAP_CONE_CENTER = (MINIMAP_CENTER[0], MINIMAP_CENTER[1] - 3.5)


def map_legacy_minimap_point(x: float, y: float) -> tuple[float, float]:
    """Transform recorded 1080p waypoints without rounding subpixel targets."""
    return (
        MINIMAP_CENTER[0] + (x - LEGACY_MINIMAP_CENTER[0]) * MINIMAP_SCALE,
        MINIMAP_CENTER[1] + (y - LEGACY_MINIMAP_CENTER[1]) * MINIMAP_SCALE,
    )


def map_legacy_minimap_bounds(x1: float, y1: float, x2: float, y2: float):
    return (*map_legacy_minimap_point(x1, y1), *map_legacy_minimap_point(x2, y2))


def minimap_box(half_size_legacy: int) -> tuple[int, int, int, int]:
    """Even, centred (x, y, width, height) for both video tiles and whole frames."""
    r = round(half_size_legacy * MINIMAP_SCALE)
    x, y = MINIMAP_ARROW_CENTER
    return x - r, y - r, 2 * r, 2 * r


def minimap_norm_roi() -> tuple[float, float, float, float]:
    # Include the outer stroke and a few pixels of sampling margin.
    r = math.ceil(MINIMAP_RADIUS + 4)
    x, y = MINIMAP_ARROW_CENTER
    return (x - r) / 1920, (y - r) / 1080, 2 * r / 1920, 2 * r / 1080


MINIMAP_ROI = minimap_norm_roi()
MINIMAP_RIGHT = MINIMAP_ROI[0] + MINIMAP_ROI[2]
MINIMAP_BOTTOM = MINIMAP_ROI[1] + MINIMAP_ROI[3]
WALK_MINIMAP = (*minimap_box(76), 76, 76)
# The driving arrow rotates around (170, 160), four pixels above the
# rounded bezel centre. Measured in the original 1920×1080 stream.
VEHICLE_CENTER = (170, 160)
VEHICLE_MINIMAP = (VEHICLE_CENTER[0] - 96, VEHICLE_CENTER[1] - 96, 192, 192)


def minimap_tile(pixels, box=WALK_MINIMAP):
    """Keep atlas, movement and template measurements in their calibrated pixel units."""
    import cv2

    x, y, w, h, out_w, out_h = box
    return cv2.resize(pixels[y : y + h, x : x + w], (out_w, out_h), interpolation=cv2.INTER_AREA)


def centered_minimap(pixels, half_size: int):
    side = 2 * half_size
    return minimap_tile(pixels, (*minimap_box(half_size), side, side))


def vehicle_minimap_gray(pixels):
    import cv2

    tile = minimap_tile(pixels, (*VEHICLE_MINIMAP, 176, 176))
    return cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY)


def minimap_patch(pixels, x1, y1, x2, y2):
    """Extract an asymmetric legacy window, restoring its original resolution."""
    left, top, right, bottom = map(round, map_legacy_minimap_bounds(x1, y1, x2, y2))
    return minimap_tile(pixels, (left, top, right - left, bottom - top, x2 - x1, y2 - y1))


def wanted_minimap_pixels() -> tuple[int, int, int, int]:
    """Badge and first star, exclusive bottom-right corner."""
    return tuple(map(round, map_legacy_minimap_bounds(141, 244, 231, 283)))


# Capture the full circle and wanted badge template in a single top-left video tile.
WANTED_CORNER = (0, 0, math.ceil(MINIMAP_RIGHT * 1920), wanted_minimap_pixels()[3] + 8)


def detention_minimap_slice() -> tuple[slice, slice]:
    x1, y1, x2, y2 = map(round, map_legacy_minimap_bounds(62, 44, 206, 114))
    return slice(y1, y2), slice(x1, x2)


HEIST_EXIT_BOUNDS = (48, 32, 124, 98)
# Inside Heist instances the minimap arrow sits 7 px higher than the overworld HUD center.
HEIST_MINIMAP_CENTER = (MINIMAP_CENTER[0], 156.5)


def heist_minimap_box(bounds=HEIST_EXIT_BOUNDS):
    """Map a recorded 960×540 hall search window to the current preview."""
    x1, y1, x2, y2 = bounds
    left = round((HEIST_MINIMAP_CENTER[0] + (x1 * 2 - LEGACY_MINIMAP_CENTER[0]) * MINIMAP_SCALE) / 2)
    top = round((HEIST_MINIMAP_CENTER[1] + (y1 * 2 - LEGACY_MINIMAP_CENTER[1]) * MINIMAP_SCALE) / 2)
    right = round((HEIST_MINIMAP_CENTER[0] + (x2 * 2 - LEGACY_MINIMAP_CENTER[0]) * MINIMAP_SCALE) / 2)
    bottom = round((HEIST_MINIMAP_CENTER[1] + (y2 * 2 - LEGACY_MINIMAP_CENTER[1]) * MINIMAP_SCALE) / 2)
    return left, top, right - left, bottom - top, x2 - x1, y2 - y1
