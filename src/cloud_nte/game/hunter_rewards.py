"""World Boss drops: locate the observed waypoint before opening any claim dialog."""

import asyncio
import time
from functools import lru_cache
from pathlib import Path

import cv2

from cloud_nte.browser import TaskError
from cloud_nte.game.visual import TextHit, normalized_text

INTERACTION = (0.58, 0.38, 0.28, 0.3)


@lru_cache(maxsize=1)
def marker_template():
    template = cv2.imread(str(Path(__file__).parent / "assets" / "boss_treasure.png"), 0)
    if template is None:
        raise TaskError("resource_missing", "Boss 掉落识别素材缺失")
    return template


def reward_waypoint(frame):
    """Match this project's captured drop glyph, excluding portraits and menus."""
    left, top = round(frame.width * 0.09), round(frame.height * 0.15)
    area = frame.pixels[top : round(frame.height * 0.82), left : round(frame.width * 0.89)]
    area = cv2.cvtColor(area, cv2.COLOR_BGR2GRAY)
    # Cloud video resampling shifts glyph edges even at a 1080p viewport.
    # Apply the same light prefilter at every size, keeping the match threshold.
    area = cv2.GaussianBlur(area, (3, 3), 0.5)
    # Try the common video sizes first. A threshold-confirmed glyph is enough;
    # scanning every remaining scale for a slightly better score adds no state.
    for factor in (1, 0.95, 1.05, 0.9, 1.1, 0.85, 1.15):
        scale = frame.width / 1920 * factor
        template = cv2.resize(marker_template(), None, fx=scale, fy=scale)
        template = cv2.GaussianBlur(template, (3, 3), 0.5)
        h, w = template.shape
        if h > area.shape[0] or w > area.shape[1]:
            continue
        scores = cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score >= 0.9:
            return TextHit(
                "boss_treasure",
                score,
                (left + x + w / 2) / frame.width,
                (top + y + h / 2) / frame.height,
                w / frame.width,
                h / frame.height,
            )
    return None


def reward_interaction(hits):
    return next(
        (
            h
            for h in hits
            if h.score >= 0.9
            and normalized_text(h.text) in {"炭团的谢礼", "收容"}
            and 0.58 < h.x < 0.86
            and 0.38 < h.y < 0.68
        ),
        None,
    )


async def approach_reward(game, *, timeout=30):
    from cloud_nte.game.hunter_combat import health_fill
    from cloud_nte.game.targets import turn

    started = time.monotonic()
    deadline, confirmed, previous_frame, direction = started + timeout, 0, None, 1
    observations = []
    while time.monotonic() < deadline:
        frame = await game.frame(fresh=True)
        reference = cv2.resize(frame.pixels, (1920, 1080))
        if (health_fill(reference[20:105, 580:1340]) or 0) > 0.01:
            raise TaskError("hunter_boss_returned", "Boss 血条重现，未继续靠近或领取掉落")
        marker = reward_waypoint(frame)
        interaction = reward_interaction(await game.texts(INTERACTION))
        observations.append(
            {
                "seconds": round(time.monotonic() - started, 2),
                "marker": {
                    "x": round(marker.x, 3),
                    "y": round(marker.y, 3),
                    "score": round(float(marker.score), 3),
                }
                if marker
                else None,
                "interaction": interaction.text if interaction else None,
            }
        )
        if marker and interaction and previous_frame != frame.captured_at:
            confirmed += 1
            if confirmed >= 2:
                return interaction
            previous_frame = frame.captured_at
            await asyncio.sleep(0.3)
            continue
        confirmed = 0
        if marker is None:
            await turn(game, direction * 60)
        elif abs(marker.x - 0.5) > 0.08:
            direction = 1 if marker.x > 0.5 else -1
            await turn(game, direction * min(100, max(30, abs(marker.x - 0.5) * 250)))
        else:
            await game.browser.input.hold("w", 0.3)
            game.current = None
    await game.capture_evidence("hunter_reward_unreachable")
    raise TaskError(
        "hunter_reward_unreachable",
        "未在时限内确认 Boss 掉落交互，未点击领取",
        details={"observations": observations[-30:]},
    )


async def inspect_reward(game):
    """Open one observed interaction for diagnostics; never submit a resource claim."""
    await game.ensure_map()
    interaction = await approach_reward(game)
    await game.browser.input.release()
    await game.press("f", settle=0.8)
    await game.capture_evidence("hunter_reward_dialog")
    return {"interaction": interaction.text, "claim_submitted": False, "reward_verified": False}
