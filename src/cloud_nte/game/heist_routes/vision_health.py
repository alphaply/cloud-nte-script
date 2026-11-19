"""Read the party HUD on one video frame, including the front character's numeric HP."""

import asyncio
from dataclasses import dataclass

import cv2
import numpy as np

from cloud_nte.game.combat_hud import observe_fast, parse_health
from cloud_nte.game.combat_observer import text_hits


@dataclass(frozen=True)
class PartyHealth:
    active_slot: int | None
    hp: int | None
    hp_max: int | None
    ratio: float | None
    is_approximate: bool
    party_usable: tuple[bool | None, ...]


async def read_health(tiles, vision, *, exact: bool | None = None) -> PartyHealth:
    """Use OCR for an obscured bar by default. True forces OCR, False uses the bar only."""
    hud = observe_fast(tiles)
    if hud.active_slot is None:
        return PartyHealth(None, None, None, None, False, (None,) * 4)
    if exact or (exact is None and (hud.health_approximate or hud.health_ratio is None)):
        bar = tiles.tile("health")
        result = await asyncio.to_thread(vision.text, bar)
        hp, maximum = parse_health(text_hits(result, "health"))
        if hp is None and exact:
            # White bar ends can merge with the slash in compressed video. Retry
            # only a requested numeric confirmation, using the same frame.
            digits = cv2.copyMakeBorder(bar[:, 60:-60], 4, 4, 4, 4, cv2.BORDER_REPLICATE)
            result = await asyncio.to_thread(vision.text, digits)
            result = {**result, "boxes": [np.asarray(box) + (56, -4) for box in result["boxes"]]}
            hp, maximum = parse_health(text_hits(result, "health"))
        if hp is not None:
            usable = list(hud.party_usable)
            usable[hud.active_slot - 1] = hp > 0
            return PartyHealth(hud.active_slot, hp, maximum, hp / maximum, False, tuple(usable))
    ratio = hud.health_ratio
    return PartyHealth(hud.active_slot, None, None, ratio, ratio is not None, hud.party_usable)
