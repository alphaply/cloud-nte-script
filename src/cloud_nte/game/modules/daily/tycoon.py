"""Read the shared incentive counter on confirmed leisure screens."""

import asyncio
import re

from cloud_nte.game.common.visual import normalized_text
from cloud_nte.web.account_activity import observe_resource


# Bounds on the 1920 x 1080 reference captures. The volleyball hub card is tilted.
COUNTERS = {
    "volleyball_hub": (820, 320, 1177, 377),
    "volleyball_placement": (1546, 1004, 1800, 1049),
    "heist_settlement": (1072, 780, 1330, 820),
}
AMOUNT = r"(?:0|[1-9][0-9]{0,8}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,2})"


def read_counter(vision, pixels, source):
    height, width = pixels.shape[:2]
    x, y, right, bottom = COUNTERS[source]
    x, right = round(x * width / 1920), round(right * width / 1920)
    y, bottom = round(y * height / 1080), round(bottom * height / 1080)
    if source == "volleyball_hub":
        import cv2

        # Keep the ends of the sloped number in frame while straightening it.
        pad = round(24 * height / 1080)
        area = pixels[y - pad:bottom + pad, x:right]
        center = (998 * width / 1920 - x, 350 * height / 1080 - y + pad)
        rotation = cv2.getRotationMatrix2D(center, -5.5, 1)
        crop = cv2.warpAffine(area, rotation, (area.shape[1], area.shape[0]))[pad:pad + bottom - y]
    else:
        crop = pixels[y:bottom, x:right]
    text, score = vision.text_line(crop)
    match = re.fullmatch(f"({AMOUNT})/({AMOUNT})", normalized_text(text).replace(".", ","))
    if score >= .85 and match:
        value, capacity = (int(amount.replace(",", "")) for amount in match.groups())
        if 0 <= value <= capacity and capacity > 0:
            return value, capacity
    return None


async def observe_incentive(game, source):
    frame = getattr(game, "current", None)
    if frame is None:
        return
    reading = await asyncio.to_thread(read_counter, game.vision, frame.pixels, source)
    if reading is not None:
        observe_resource(game, "tycoon_incentive", *reading, source)
