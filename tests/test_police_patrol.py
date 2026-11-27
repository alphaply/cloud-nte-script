from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.game.inspection.actions import overworld_scout
from cloud_nte.game.modules.overworld import police_patrol
from cloud_nte.game.modules.overworld.overworld_landmarks import GATE
from cloud_nte.runtime.browser import TaskError


async def test_survey_follows_outer_ring_then_barracks_with_optional_northwest_extension():
    command = {"phase": "police", "stage": "plan"}
    main = (await overworld_scout(None, command))["legs"]
    extended = (await overworld_scout(None, {**command, "include_northwest": True}))["legs"]
    assert main[0]["points"][0] == GATE
    assert [leg["to"] for leg in main] == [
        "西南营房", "西侧营道", "西北外环", "北环高点", "北侧过河口", "东北岸", "东岸弯道",
        "东南桥头", "中央南入口", "中央东南排", "中央东北角", "中央西北角", "中央西排", "中央内院",
    ]
    assert [(leg["from"], leg["to"]) for leg in main if leg["terrain"] == "crossing_survey"] == [
        ("北侧过河口", "东北岸"),
    ]
    assert extended[:-2] == main
    assert [leg["to"] for leg in extended[-2:]] == ["中央内街北口", "西北内侧末点"]
    for previous, following in zip(extended, extended[1:]):
        assert previous["points"][-1] == following["points"][0]
    for leg in extended:
        assert all(0 <= coord <= 1 for point in leg["points"] for coord in point)


async def test_prepare_stops_before_teleport_if_party_mismatches(monkeypatch):
    monkeypatch.setattr(police_patrol, "clear_quest", AsyncMock())
    monkeypatch.setattr(police_patrol, "prepare_combat_party", AsyncMock(return_value={"slot": 4}))
    phone = AsyncMock()
    monkeypatch.setattr(police_patrol, "phone_gate", phone)
    control = SimpleNamespace(release=AsyncMock())
    game = SimpleNamespace(browser=SimpleNamespace(input=control), capture_evidence=AsyncMock())
    with pytest.raises(TaskError, match="第 5 队"):
        await police_patrol.survey(game, {"stage": "prepare"})
    phone.assert_not_awaited()
    control.release.assert_awaited_once()
    game.capture_evidence.assert_awaited_once()


async def test_boarding_sample_only_reads_even_with_both_prompts():
    prompts = [SimpleNamespace(text=t) for t in ("配合调查", "驾驶")]
    game = SimpleNamespace(frame=AsyncMock(), texts=AsyncMock(side_effect=[prompts, []]),
                           capture_evidence=AsyncMock(return_value="sample.png"))
    result = await police_patrol.survey(game, {"stage": "boarding"})
    assert result["interactions"] == ["配合调查", "驾驶"]
    assert result["evidence"] == "sample.png"
