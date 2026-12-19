from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.combat.automatic_combat import prepare
from cloud_nte.game.common import party
from cloud_nte.planning.routine import CombatConfig
from cloud_nte.runtime.browser import TaskError


class PartyMenu:
    def __init__(self, slot=1):
        self.ctx = SimpleNamespace(log=Mock())
        self.active = self.preview = slot
        self.open = False
        self.current = None
        self.actions = []
        self.capture_evidence = AsyncMock()
        self.find = AsyncMock(return_value=None)
        self.game_roster = ("甲", "乙")
        self.roster_reads = 0

    async def frame(self, *, fresh=False):
        image = np.zeros((540, 960, 3), dtype=np.uint8)
        if self.open:
            y = round(party.SLOT_Y[self.preview - 1] * 540)
            cv2.circle(image, (60, y), 12, (160, 52, 230), 3)
            for name, x in (("quick", 88), ("active", 272) if self.active == self.preview else ("select", 269)):
                template = party.button_template(name)
                h, w = template.shape
                image[490:490+h, x:x+w] = cv2.cvtColor(template, cv2.COLOR_GRAY2BGR)
        self.current = SimpleNamespace(pixels=image, height=540, width=960)
        return self.current

    async def press(self, key, **_):
        self.actions.append(key)
        assert key == ("Escape" if self.open else "l")
        self.open = not self.open
        self.preview = self.active
        self.current = None

    async def tap(self, x, y, **_):
        assert self.open
        if (x, y) == party.SELECT_BUTTON:
            self.active = self.preview
            self.actions.append("activate")
        else:
            self.preview = party.SLOT_Y.index(y) + 1
            self.actions.append(self.preview)
        self.current = None

    async def wait_map(self, **_):
        assert not self.open

    async def texts(self, _region):
        assert self.open and self.active == self.preview
        self.roster_reads += 1
        return [SimpleNamespace(x=x, text=name, score=1)
                for x, name in zip((.22, .40), self.game_roster)]


async def test_full_roster_waits_for_preset_highlight_after_footer_appears():
    game = PartyMenu()
    await game.press("l")
    entering = await game.frame()
    entering.pixels[:, :80] = 0
    assert party.panel_state(entering) == party.PartyPanel(None, True)
    assert await party.wait_panel(game, active=True, require_slot=True, reuse=True) == party.PartyPanel(1, True)
    assert game.actions == ["l"]


async def test_reread_middle_name_on_same_party_panel():
    game = PartyMenu()
    await game.press("l")
    row = [SimpleNamespace(x=x, text=name, score=score) for x, name, score in
           ((.21, "残虹", .97), (.39, "浔", .82), (.58, "薄荷", .98), (.79, "早雾", .96))]
    game.texts = AsyncMock(side_effect=[row, [SimpleNamespace(x=.39, text="浔", score=.94)]])
    party_read = await party.read_party(game, require_active=True)
    assert party_read["members"] == ["残虹", "浔", "薄荷", "早雾"]
    assert game.texts.await_count == 2
    assert game.texts.await_args.args[0] == pytest.approx((.33, .65, .12, .095))


@pytest.mark.parametrize("mode", ["automatic", "sequence"])
async def test_numbered_team_switches_in_one_visit_and_reuses_the_verified_roster(mode):
    game = PartyMenu()
    config = CombatConfig(mode=mode)
    await prepare(game, config, team_slot=5)
    await prepare(game, config, team_slot=5)
    assert game.actions == ["l", 5, "activate", "Escape"]
    assert game.active == game.ctx.combat_party_slot == 5
    assert game.ctx.combat_party == game.game_roster and game.roster_reads == 1
    await prepare(game, config, team_slot=1)
    assert game.actions[4:] == ["l", 1, "activate", "Escape"]
    assert game.active == game.ctx.combat_party_slot == 1


@pytest.mark.parametrize("slot", [None, 1])
async def test_current_team_never_clicks_a_preset_or_activation(slot):
    game = PartyMenu()
    await prepare(game, CombatConfig(), team_slot=slot)
    assert game.actions == ["l", "Escape"]
    assert game.ctx.combat_party_slot == 1 and game.roster_reads == 1


async def test_sequence_without_a_number_keeps_existing_no_menu_behavior():
    game = PartyMenu()
    await prepare(game, CombatConfig(mode="sequence"))
    assert game.actions == [] and game.roster_reads == 0


async def test_recovery_does_not_click_when_the_party_panel_disappears(monkeypatch):
    game = PartyMenu()
    await game.frame()
    monkeypatch.setattr(party, "wait_panel", AsyncMock(return_value=None))
    with pytest.raises(TaskError, match="编队页面"):
        await party.focus_preset(game, 5)
    assert game.actions == []


@pytest.mark.parametrize("observations,still_phone,taps", [
    ([None, party.PartyPanel(4, True)], True, 1),
    ([None, None, party.PartyPanel(4, True)], True, 2),
    ([None, None, party.PartyPanel(4, True)], False, 1),
])
async def test_phone_tile_retried_only_on_a_stable_phone(monkeypatch, observations, still_phone, taps):
    tile = SimpleNamespace(x=.868, y=.770)
    game = SimpleNamespace(ctx=SimpleNamespace(), press=AsyncMock(), phone=AsyncMock(),
                           wait_text=AsyncMock(return_value=tile), tap=AsyncMock(),
                           find=AsyncMock(return_value=tile if still_phone else None))
    monkeypatch.setattr(party, "wait_panel", AsyncMock(side_effect=observations))
    assert await party.open_party(game) == party.PartyPanel(4, True)
    game.phone.assert_awaited_once()
    assert game.tap.await_count == taps


async def test_a_lost_rail_click_retries_only_after_seeing_the_original_party(monkeypatch):
    game = PartyMenu()
    tap = game.tap
    async def drop_first_click(x, y, **kw):
        if game.actions == ["l"]:
            game.actions.append("missed")
            return
        await tap(x, y, **kw)
    game.tap = drop_first_click
    wait = party.wait_panel
    async def immediate(game, **kw):
        return await wait(game, **{**kw, "timeout": 0})
    monkeypatch.setattr(party, "wait_panel", immediate)
    await prepare(game, CombatConfig(), team_slot=5)
    assert game.actions == ["l", "missed", "activate", 5, "activate", "Escape"]
    assert game.active == 5 and game.roster_reads == 1


async def test_stuck_phone_preserves_focus_and_tap_evidence(monkeypatch):
    tile = SimpleNamespace(x=.87, y=.77)
    focus = {"has_focus": False, "active_tag": "BODY", "active_class": "", "active_id": ""}
    page = SimpleNamespace(evaluate=AsyncMock(return_value=focus), bring_to_front=AsyncMock())
    game = SimpleNamespace(ctx=SimpleNamespace(), browser=SimpleNamespace(page=page),
                           press=AsyncMock(), phone=AsyncMock(), tap=AsyncMock(),
                           wait_text=AsyncMock(return_value=tile), find=AsyncMock(return_value=tile),
                           capture_evidence=AsyncMock(return_value="party.png"))
    monkeypatch.setattr(party, "wait_panel", AsyncMock(return_value=None))
    with pytest.raises(TaskError) as exc:
        await party.open_party(game)
    page.bring_to_front.assert_awaited_once()
    assert exc.value.details["focus"] == focus
    assert exc.value.details["tap_point"] == pytest.approx((.87, .71))
    assert game.tap.await_count == 2
    assert all(c.kwargs["press_ms"] >= 140 and c.kwargs["hover_settle"] >= .25 for c in game.tap.await_args_list)
