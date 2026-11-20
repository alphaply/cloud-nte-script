"""Minimap camera bearing in the bank lobby."""

import cv2
import numpy as np

from cloud_nte.game import overworld_field
from cloud_nte.game.combat_hud import reference_frame


def lobby_camera_view(pixels):
    # The lobby minimap has a dark floor behind the bright camera cone.
    mini = overworld_field.minimap(reference_frame(pixels))
    # The yellow player marker anchors the cone at the centre of the map.
    # Its arrow can turn independently of the camera during a skill.
    blue, green, red = cv2.split(mini[30:46, 30:46].astype(np.int16))
    yellow = (red >= 164) & (green >= 140) & (red-blue > 36) & (green-blue > 21)
    if not 15 <= np.count_nonzero(yellow) <= 150:
        return mini, None
    # The rectangular landing below the stairs is also bright. Read the
    # fan close to the arrow before its outer edge overlaps the landing.
    y, x = np.ogrid[-38:38, -38:38]
    radius = np.hypot(x, y)
    directions = np.exp(1j * np.arctan2(x, -y))
    gray = cv2.cvtColor(mini, cv2.COLOR_BGR2GRAY).astype(np.int16)
    inner_angle = None
    for lower, upper in ((9, 12), (12, 15), (7, 10)):
        band = (radius >= lower) & (radius < upper)
        values = gray[band]
        light = np.clip(values - np.median(values) - 3, 0, 37)
        vector = light @ directions[band]
        if light.sum() >= 500 and abs(vector) >= .75 * light.sum():
            angle = float(np.angle(vector, deg=True))
            if lower == 9:
                inner_angle = angle
            elif inner_angle is not None and abs((angle - inner_angle + 180) % 360 - 180) <= 10:
                return mini, inner_angle
    ring = overworld_field.cone_ring(mini)
    bearing = overworld_field.cone_bearing(ring, np.full_like(ring, round(np.median(ring))))
    return mini, bearing
