from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.overworld_v2 import detention
from cloud_nte.runtime.browser import TaskError

FINE = "你应缴的罚款金额为30000方斯。自愿缴清罚款，你的羁押期提前结束。确定缴纳吗？"


@pytest.mark.parametrize(
    ("body", "amount"),
    [(FINE, 30000), (FINE.replace("方斯", "元"), None), (FINE.replace("羁押期", "活动"), None)],
)
def test_fine_requires_detention_text_and_game_currency(body, amount):
    assert detention.fine_amount(body) == amount


async def test_failed_release_does_not_pay_again(monkeypatch):
    monkeypatch.setattr(detention, "guard_dialogue_body", AsyncMock(return_value=FINE))
    monkeypatch.setattr(detention, "detention_portraits", AsyncMock(return_value=0))
    monkeypatch.setattr(detention.asyncio, "sleep", AsyncMock())
    confirm = TextHit("我确定。", .99, .73, .68, .04, .02)

    async def find(label, *args, **kwargs):
        return confirm if label == ["我确定", "我确定。"] else None

    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        frame=AsyncMock(),
        find=find,
        tap=AsyncMock(),
        map_ready=AsyncMock(return_value=False),
        wait_map=AsyncMock(side_effect=TaskError("map_not_ready", "未确认大世界")),
        capture_evidence=AsyncMock(return_value="evidence.png"),
    )
    with pytest.raises(TaskError) as error:
        await detention.leave_detention(game, teleport=True)
    assert error.value.code == "overworld_v2_detention_release_unconfirmed"
    assert error.value.details["state"]["amount"] == 30000
    game.tap.assert_awaited_once_with(confirm.x, confirm.y, settle=.8)


@pytest.mark.parametrize("body", [
    "好。希望你通过本次羁押能真正吸取教训，今后遵纪守法，做一名文明市民。",
    "Ethan，你的羁押期限已满，今天依法将你释放。",
])
async def test_resume_release_dialogue_skips_payment(monkeypatch, body):
    monkeypatch.setattr(detention, "guard_dialogue_body", AsyncMock(side_effect=[body, body, ""]))
    monkeypatch.setattr(detention, "detention_portraits", AsyncMock(side_effect=[0, 4]))
    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        frame=AsyncMock(),
        tap=AsyncMock(),
        map_ready=AsyncMock(return_value=False),
        wait_map=AsyncMock(),
        capture_evidence=AsyncMock(),
    )
    result = await detention.leave_detention(game)
    assert result["released"] is True and result["fine"] is None
    game.tap.assert_awaited_once_with(.50, .84, settle=1.0)


async def test_courtyard_opens_map_and_teleports_without_paying(monkeypatch):
    monkeypatch.setattr(detention, "guard_dialogue_body", AsyncMock(return_value=""))
    monkeypatch.setattr(detention, "detention_portraits", AsyncMock(return_value=4))
    phone = AsyncMock(return_value="active")
    monkeypatch.setattr(detention, "phone_gate", phone)
    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        frame=AsyncMock(),
        tap=AsyncMock(),
        press=AsyncMock(),
        wait_text=AsyncMock(),
        capture_evidence=AsyncMock(),
    )
    result = await detention.leave_detention(game, teleport=True)
    assert result["arrival"] == "演训场南侧电话亭"
    game.tap.assert_not_awaited()
    game.press.assert_awaited_once_with("m", settle=.65)
    phone.assert_awaited_once_with(game, teleport=True, map_open=True)


async def test_nighttime_cell_rests_on_bed_when_bars_have_no_guard_prompt(monkeypatch):
    monkeypatch.setattr(detention, "guard_dialogue_body", AsyncMock(side_effect=["", FINE, ""]))
    monkeypatch.setattr(detention, "detention_portraits", AsyncMock(side_effect=[1, 1, 4]))
    monkeypatch.setattr(detention.asyncio, "sleep", AsyncMock())
    confirm = TextHit("我确定。", .99, .73, .68, .04, .02)
    fine_opt = TextHit("我想交罚款", .99, .73, .60, .06, .02)
    bed_hit = TextHit("休息", .99, .62, .53, .04, .02)
    call_hit = TextHit("呼叫管教", .99, .62, .53, .06, .02)
    guard_hit = TextHit("管教", .99, .62, .53, .04, .02)
    held = []

    async def hold(key, seconds):
        held.append((key, seconds))

    rested = False

    async def find(label, *args, **kwargs):
        nonlocal rested
        if label == "休息":
            return bed_hit if ("d", .6) in held else None
        if label == ["呼叫管教", "管教"]:
            return None
        if label == "呼叫管教":
            return call_hit if rested else None
        if label == "管教":
            return guard_hit
        if label == detention.FINE_OPTION:
            return fine_opt
        if label == ["我确定", "我确定。"]:
            return confirm
        return None

    async def press(key, **kwargs):
        nonlocal rested
        if key == "f" and not rested:
            rested = True

    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock(side_effect=hold), release=AsyncMock())),
        frame=AsyncMock(),
        find=AsyncMock(side_effect=find),
        wait_text=AsyncMock(),
        press=AsyncMock(side_effect=press),
        tap=AsyncMock(),
        map_ready=AsyncMock(return_value=False),
        wait_map=AsyncMock(),
        capture_evidence=AsyncMock(return_value="evidence.png"),
    )
    result = await detention.leave_detention(game)
    assert result["released"] is True
    assert result["fine"] == 30000
    assert ("s", 1.0) in held
    assert ("d", .6) in held
    assert ("w", .87) in held
    assert ("d", .48) in held
    assert any(
        call.args[:2] == ("管教", detention.CELL_INTERACTION) and call.kwargs.get("timeout") == 14
        for call in game.wait_text.await_args_list
    )


async def test_wait_for_release_keeps_polling_without_resubmitting_modal(monkeypatch):
    confirm = AsyncMock(return_value=30000)
    monkeypatch.setattr(detention, "_confirm_fine_modal", confirm)
    monkeypatch.setattr(detention, "guard_dialogue_body", AsyncMock(return_value=""))
    monkeypatch.setattr(detention, "detention_portraits", AsyncMock(return_value=0))
    monkeypatch.setattr(detention.asyncio, "sleep", AsyncMock())
    game = SimpleNamespace(frame=AsyncMock(), map_ready=AsyncMock(side_effect=[False, False, True]))
    assert await detention.wait_for_release(game, 30000) == "world"
    confirm.assert_not_awaited()
