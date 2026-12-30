import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.visual import TextHit, load_template, pixel_roi
from cloud_nte.game.modules.city import city_staff_ui as ui
from cloud_nte.game.modules.city.city_party import PortraitScope, StaffPortraitCatalog
from cloud_nte.runtime.browser import TaskError


def replay(name):
    root = Path(__file__).parent / "fixtures" / "owner_staff"
    data = json.loads((root / f"{name}.json").read_text(encoding="utf-8"))
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    left, top, right, bottom = data["crop"]
    pixels[top:bottom, left:right] = load_template(root / f"{name}.png")
    hits = []
    for entry in data["ocr"]:
        box = entry["box"]
        hits.append(
            TextHit(
                entry["text"],
                entry["score"],
                sum(point[0] for point in box) / 4 / 1920,
                sum(point[1] for point in box) / 4 / 1080,
                (max(point[0] for point in box) - min(point[0] for point in box)) / 1920,
                (max(point[1] for point in box) - min(point[1] for point in box)) / 1080,
            )
        )
    return SimpleNamespace(pixels=pixels, width=1920, height=1080), hits


def catalog():
    return StaffPortraitCatalog(PortraitScope("test", 1920, 1080))


@pytest.mark.parametrize("width,height", [(1280, 720), (1920, 1080), (2560, 1440)])
def test_staff_title_excludes_logo_and_keeps_all_four_glyphs(width, height):
    # In a live 1080p frame the logo and title were read together as “A辅助雇员”.
    # The visible glyphs span x=702..857, y=181..218.
    left, top, span, rows = pixel_roi(ui.TITLE, width, height)
    assert round(700 * width / 1920) <= left <= round(702 * width / 1920)
    assert left + span >= round(858 * width / 1920)
    assert top <= round(181 * height / 1080)
    assert top + rows >= round(219 * height / 1080)


@pytest.mark.parametrize("height", [720, 1080, 1440])
def test_staff_row_covers_the_name_strips_without_portrait_noise(height):
    left, top, span, rows = pixel_roi(ui.STAFF_ROW, height * 16 // 9, height)
    scale = height / 1080
    assert left <= 1080 * scale and left + span >= 1580 * scale
    assert 870 * scale <= top <= 895 * scale and top + rows >= 921 * scale


@pytest.mark.parametrize("score,accepted", [(0.806, False), (0.999, True)])
async def test_cropped_row_still_requires_three_confident_names(score, accepted):
    names = [
        TextHit("娜娜莉", 0.997, 0.584, 0.841, 0.04, 0.02),
        TextHit("白藏", 0.999, 0.694, 0.841, 0.03, 0.02),
        TextHit("海月", score, 0.802, 0.841, 0.03, 0.02),
    ]
    game = SimpleNamespace(texts=AsyncMock(return_value=names))
    assert await ui.read_staff_row(game) == (["娜娜莉", "白藏", "海月"] if accepted else [])
    game.texts.assert_awaited_once_with(ui.STAFF_ROW, fresh=True)


@pytest.mark.parametrize(
    "name,selected,preview",
    [
        ("current", {"海月", "娜娜莉"}, 3),
        ("removed", {"海月"}, 2),
        ("selected", {"海月", "早雾"}, 3),
        ("lower", {"海月", "娜娜莉", "白藏"}, 3),
    ],
)
def test_real_replay_distinguishes_numbered_selection_from_hover(name, selected, preview):
    frame, hits = replay(name)
    cards = ui.detect_staff_cards(frame, catalog(), hits, cache_fallback=False)
    assert {card.name for card in cards if card.selected} == selected
    assert len(cards) == 6  # Partial rows at both scroll edges are excluded.
    assert ui.selected_preview_count(frame) == preview
    if name == "lower":
        assert next(card for card in cards if card.name == "早雾").selected is False


def test_real_portraits_reuse_cache_across_selection_outline_changes():
    frame, hits = replay("current")
    store = catalog()
    cards = ui.detect_staff_cards(frame, store, hits, cache_fallback=False)
    for card in cards:
        if card.name:
            store.remember(
                card.name,
                card.name,
                card.portrait,
                name_score=card.name_score,
                confirmation_score=card.name_score,
            )
    changed, _ = replay("selected")
    cached = ui.detect_staff_cards(changed, store)
    assert {card.name for card in cached if card.selected} == {"海月", "早雾"}
    # A cache hit must not substitute for explicit OCR immediately before input.
    assert all(
        card.name is None for card in ui.detect_staff_cards(changed, store, cache_fallback=False)
    )


def test_locked_or_greyscale_card_is_not_a_selectable_candidate():
    frame, hits = replay("current")
    # Text evidence independently blocks a full-colour portrait.
    hits.append(TextHit("未解锁", 0.99, 960 / 1920, 680 / 1080, 0.04, 0.02))
    cards = ui.detect_staff_cards(frame, catalog(), hits)
    assert not next(card for card in cards if card.name == "早雾").available
    frame.pixels[439:571, 389:509] = cv2.cvtColor(
        cv2.cvtColor(frame.pixels[439:571, 389:509], cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR
    )
    cards = ui.detect_staff_cards(frame, catalog(), hits)
    assert not next(card for card in cards if card.name == "薄荷").available


@pytest.mark.parametrize("dimmed", [False, True])
def test_activation_card_skipped_even_if_button_ocr_is_missing(dimmed):
    frame, hits = replay("current")
    hits = [h for h in hits if h.text != "薄荷"]
    hits.append(TextHit("达芙蒂尔", .99, 560 / 1920, 468 / 1080, .05, .02))
    # Reproduce the Dec 28 panel: a colourful portrait with a pink button,
    # dark description background and a perfectly legible name.
    frame.pixels[521:550, 401:501] = (165, 98, 255)
    if dimmed:
        frame.pixels[439:571, 642:750] = 91
        cv2.rectangle(frame.pixels, (514, 442), (748, 569), (78, 78, 78), 2)
    else:
        hits.append(TextHit("激活", .99, 451 / 1920, 535 / 1080, .04, .02))
    cards = ui.detect_staff_cards(frame, catalog(), hits)
    assert not next(c for c in cards if c.name == "达芙蒂尔").available
    names = [c.name for c in cards if c.available and c.name] + ["安魂曲", "白藏", "娜娜莉", "海月"]
    assert ui.choose_staff(names, prefer_fast=True) == ("白藏", "娜娜莉", "海月")


def setup_ui(monkeypatch, tmp_path, current=("薄荷", "早雾", "海月"), *, ignore_input=False):
    frame, _ = replay("current")
    state = {"current": list(current), "confirmed": False}
    names = ["白藏", "早雾", "海月", "薄荷"]
    samples = {
        name: np.random.default_rng(index).integers(0, 255, (132, 120, 3), dtype=np.uint8)
        for index, name in enumerate(names)
    }

    async def page(*args, **kwargs):
        return ui.StaffPage(
            [
                ui.StaffCard(
                    name,
                    0.99,
                    389 + index * 100,
                    450,
                    name in state["current"],
                    True,
                    samples[name],
                )
                for index, name in enumerate(names)
            ],
            frame,
        )

    async def row(*args, **kwargs):
        return list(state["current"]) if len(state["current"]) == 3 else []

    async def tap(x, y):
        if ignore_input:
            return
        name = names[round((x * 1920 - 65 - 389) / 100)]
        if name in state["current"]:
            state["current"].remove(name)
        elif len(state["current"]) < 3:
            state["current"].append(name)

    game = SimpleNamespace(
        browser=SimpleNamespace(profile=tmp_path),
        ctx=SimpleNamespace(expected_uid="test", log=Mock(), emit=Mock()),
        frame=AsyncMock(return_value=frame),
        find=AsyncMock(return_value=True),
        click_text=AsyncMock(),
        wait_text=AsyncMock(),
        scroll=AsyncMock(),
        tap=AsyncMock(side_effect=tap),
        capture_evidence=AsyncMock(),
    )
    monkeypatch.setattr(ui, "read_staff_page", page)
    monkeypatch.setattr(ui, "read_staff_row", row)
    monkeypatch.setattr(ui, "selected_preview_count", lambda frame: len(state["current"]))
    monkeypatch.setattr(ui, "asyncio", SimpleNamespace(sleep=AsyncMock(), timeout=asyncio.timeout))
    return game, state


@pytest.mark.parametrize("prefer_fast", [False, True])
async def test_supported_team_is_preserved_without_opening_selection(monkeypatch, tmp_path, prefer_fast):
    game, _ = setup_ui(monkeypatch, tmp_path, ("白藏", "娜娜莉", "海月"))
    assert await ui.ensure_afk_staff(game, prefer_fast=prefer_fast) == sorted(["白藏", "娜娜莉", "海月"])
    game.tap.assert_not_awaited()
    game.click_text.assert_not_awaited()


async def test_selection_removes_unwanted_then_adds_and_confirms_main_row(monkeypatch, tmp_path):
    game, state = setup_ui(monkeypatch, tmp_path)
    assert await ui.ensure_afk_staff(game) == sorted(["白藏", "早雾", "海月"])
    assert set(state["current"]) == {"白藏", "早雾", "海月"}
    assert game.tap.await_count == 2
    assert [call.args[0] for call in game.click_text.call_args_list] == ["替换雇员", "确认"]
    assert (tmp_path / "cloud-nte-owner-staff.json").is_file()


async def test_partial_party_is_completed_only_when_preview_count_agrees(monkeypatch, tmp_path):
    game, state = setup_ui(monkeypatch, tmp_path, ("早雾", "海月"))
    assert await ui.ensure_afk_staff(game) == sorted(["白藏", "早雾", "海月"])
    assert len(state["current"]) == 3 and game.tap.await_count == 1


async def test_unconfirmed_click_is_never_repeated_or_followed_by_start(monkeypatch, tmp_path):
    game, _ = setup_ui(monkeypatch, tmp_path, ignore_input=True)
    with pytest.raises(TaskError) as error:
        await ui.ensure_afk_staff(game)
    assert error.value.code == "owner_staff_change_unconfirmed"
    assert game.tap.await_count == 1
    assert [call.args[0] for call in game.click_text.call_args_list] == ["替换雇员"]
    game.capture_evidence.assert_awaited_once()


async def test_unknown_occupied_slot_prevents_mutation(monkeypatch, tmp_path):
    game, _ = setup_ui(monkeypatch, tmp_path, ("早雾", "海月"))
    monkeypatch.setattr(ui, "selected_preview_count", lambda frame: 3)
    with pytest.raises(TaskError) as error:
        await ui.ensure_afk_staff(game)
    assert error.value.code == "owner_staff_current_unknown"
    game.tap.assert_not_awaited()


@pytest.mark.parametrize("operation", ["scan", "locate"])
async def test_unknown_panel_is_rejected_before_any_scroll(operation):
    game = SimpleNamespace(find=AsyncMock(return_value=None), scroll=AsyncMock())
    with pytest.raises(TaskError) as error:
        if operation == "scan":
            await ui.scan_staff(game, catalog())
        else:
            await ui.locate_staff(game, catalog(), "白藏")
    assert error.value.code == "owner_staff_panel_missing"
    game.find.assert_awaited_once_with("辅助雇员", ui.TITLE, fresh=True, score=0.85)
    game.scroll.assert_not_awaited()
