"""Persist the account's observed portrait choices without storing full game frames."""

import base64
import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

from cloud_nte.runtime.browser import TaskError


DEFAULT_PLAYERS = ("zero", "canhong")
DEFAULT_NAMES = ("「零」", "残虹")


@lru_cache(maxsize=1)
def default_portraits():
    assets = Path(__file__).with_name("assets")
    return {role: base64.b64encode((assets / f"player_{role}.png").read_bytes()).decode("ascii")
            for role in DEFAULT_PLAYERS}


def selected_portraits(path, selected):
    if tuple(selected) == DEFAULT_PLAYERS:
        return default_portraits()
    return read_roster(path)


def roster_path(profile, uid):
    key = hashlib.sha256(str(uid).encode()).hexdigest()[:20]
    return Path(profile) / f"volleyball-{key}.json"


def read_roster(path):
    if not path.exists():
        return {}
    return json.loads(path.read_text("utf8"))


async def observe_players(game):
    import cv2
    import numpy as np

    # Level labels sit directly below portraits in both the rookie and league pickers.
    frame = await game.frame(fresh=True)
    hits = await game.texts((0.05, 0.07, 0.90, 0.80))
    levels = sorted(
        (
            h
            for h in hits
            if h.score >= 0.73 and re.fullmatch(r"L[vV][.．]?\s*\d+", h.text.strip(), re.I)
        ),
        key=lambda h: (h.y, h.x),
    )
    if not levels:
        raise TaskError("volleyball_roster_unreadable", "选人面板未识别到球员头像下的等级")
    path = roster_path(game.browser.profile, game.ctx.expected_uid)
    saved = read_roster(path)
    reference = {
        key: cv2.imdecode(np.frombuffer(base64.b64decode(value), np.uint8), cv2.IMREAD_COLOR)
        for key, value in saved.items()
    }
    visible = {}
    initial_size = len(saved)
    for h in levels:
        # Use the center of the face to exclude selection outlines and level labels.
        x, y = int(h.x * frame.width), int((h.y - 0.061) * frame.height)
        radius = round(0.032 * frame.height)
        if not radius < x < frame.width - radius or not radius < y < frame.height - radius:
            continue
        face = cv2.resize(
            frame.pixels[y - radius : y + radius, x - radius : x + radius],
            (40, 40),
            interpolation=cv2.INTER_AREA,
        )
        scores = [
            (float(cv2.matchTemplate(face, image, cv2.TM_CCOEFF_NORMED)[0, 0]), key)
            for key, image in reference.items()
        ]
        score, key = max(scores, default=(0, ""))
        if score < 0.80:
            data = cv2.imencode(".png", face)[1].tobytes()
            key = hashlib.sha256(data).hexdigest()[:20]
            if len(saved) >= 100 and key not in saved:
                raise TaskError("volleyball_roster_unreadable", "球员头像变化过多，请核对选人面板")
            saved[key] = base64.b64encode(data).decode("ascii")
            reference[key] = face
        if key in visible:
            raise TaskError("volleyball_roster_ambiguous", "两名球员头像无法可靠区分")
        visible[key] = (x / frame.width, y / frame.height)
    if len(saved) != initial_size:
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(saved), "utf8")
        temp.replace(path)
    return visible


async def locate_pair(game, selected):
    import cv2
    import numpy as np

    frame = await game.frame(fresh=True)
    title = await game.find("选择参赛球员", (0.22, 0.065, 0.65, 0.12))
    if not title:
        raise TaskError("volleyball_picker_missing", "未确认球员选择框")
    saved = selected_portraits(roster_path(game.browser.profile, game.ctx.expected_uid), selected)
    left = max(0, round((title.x - title.width / 2 - 0.015) * frame.width))
    top = round((title.y + 0.025) * frame.height)
    panel = frame.pixels[top : round(0.88 * frame.height), left : left + round(0.29 * frame.width)]
    visible = {}
    for key in selected:
        if key not in saved:
            break
        face = cv2.imdecode(np.frombuffer(base64.b64decode(saved[key]), np.uint8), cv2.IMREAD_COLOR)
        # The role badge overlaps the upper left of a selected portrait.
        icon = cv2.resize(face[7:33, 7:33], (max(1, round(0.0416 * frame.height)),) * 2)
        scores = cv2.matchTemplate(panel, icon, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score < 0.80:
            break
        visible[key] = (
            (x + left + icon.shape[1] / 2) / frame.width,
            (y + top + icon.shape[0] / 2) / frame.height,
        )
    if (
        len(visible) != 2
        or abs(visible[selected[0]][0] - visible[selected[1]][0])
        + abs(visible[selected[0]][1] - visible[selected[1]][1])
        < 0.05
    ):
        raise TaskError("volleyball_player_missing", "当前选人面板未识别到账号保存的两名不同球员")
    return visible
