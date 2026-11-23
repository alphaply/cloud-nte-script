"""Entry state regression, including OCR replay from official browser captures."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.game.common import navigation
from cloud_nte.game.common.visual import TextHit, normalized_text
from cloud_nte.runtime.browser import TaskError


@pytest.fixture
def clock(monkeypatch):
    state = SimpleNamespace(now=0.0)

    async def sleep(seconds):
        state.now += seconds

    monkeypatch.setattr(navigation, "time", SimpleNamespace(monotonic=lambda: state.now))
    monkeypatch.setattr(navigation.asyncio, "sleep", sleep)
    return state


@pytest.fixture
def game():
    events = []
    return SimpleNamespace(
        tap=AsyncMock(),
        capture_evidence=AsyncMock(return_value="entry_failed.png"),
        ctx=SimpleNamespace(emit=events.append),
        events=events,
    )


def observed(phase, text=None):
    button = TextHit(
        text or ("开始挑战" if phase == "party" else "进入"), 0.99, 0.314, 0.926, 0.06, 0.03
    )
    return navigation.DomainEntryState(phase, button)


def sequence(monkeypatch, *states):
    queue = list(states)

    async def observe(*args):
        return queue.pop(0) if len(queue) > 1 else queue[0]

    monkeypatch.setattr(navigation, "observe_domain_entry", observe)


async def test_party_submit_requires_two_frames_and_confirmed_battle(game, clock, monkeypatch):
    party = observed("party")
    sequence(monkeypatch, party, party, observed("loading"), observed("battle"))
    result = await navigation.wait_domain_entry(game, "贵腐巢母")
    assert result["entry_phases"] == ["party", "loading", "battle"]
    game.tap.assert_awaited_once_with(party.button.x, party.button.y)
    game.capture_evidence.assert_not_awaited()
    assert [event["details"]["phase"] for event in game.events] == [
        "domain_party",
        "domain_party_submitted",
        "domain_loading",
        "domain_battle",
    ]


@pytest.mark.parametrize("phase,expected_clicks", [("entry", 1), ("party", 2)])
async def test_entry_retry_is_bounded_and_original_page_is_captured(
    game, clock, monkeypatch, phase, expected_clicks
):
    sequence(monkeypatch, observed(phase))
    with pytest.raises(TaskError) as error:
        await navigation.wait_domain_entry(game, "贵腐巢母")
    assert error.value.code == "domain_entry_unconfirmed"
    assert error.value.details["entry_phase"] == phase
    assert error.value.details["entry_evidence"] == "entry_failed.png"
    assert 12 <= clock.now < 13
    assert game.tap.await_count == expected_clicks
    game.capture_evidence.assert_awaited_once_with("domain_entry_failed")


async def test_normal_party_editor_is_not_submitted(game, clock, monkeypatch):
    sequence(monkeypatch, navigation.DomainEntryState("party"))
    with pytest.raises(TaskError, match="按钮响应未确认"):
        await navigation.wait_domain_entry(game, "贵腐巢母")
    game.tap.assert_not_awaited()


@pytest.mark.parametrize("phase", ["unknown", "loading", "matching"])
async def test_unrecognized_or_loading_frames_never_receive_guessed_input(
    game, clock, monkeypatch, phase
):
    sequence(monkeypatch, observed(phase, "领取奖励"))
    with pytest.raises(TaskError) as error:
        await navigation.wait_domain_entry(game, "贵腐巢母", timeout=3)
    assert error.value.code == "domain_entry_timeout"
    game.tap.assert_not_awaited()


async def test_matchmaking_does_not_click_solo_entry_when_queue_disappears(
    game, clock, monkeypatch
):
    sequence(monkeypatch, observed("entry"))
    with pytest.raises(TaskError) as error:
        await navigation.wait_domain_entry(game, "贵腐巢母", timeout=15, matchmaking=True)
    assert error.value.code == "domain_entry_timeout"
    game.tap.assert_not_awaited()


async def test_exhausted_weekly_dialog_requires_explicit_no_claim_probe(game, clock, monkeypatch):
    sequence(monkeypatch, observed("weekly_exhausted", "确认"))
    with pytest.raises(TaskError) as error:
        await navigation.wait_domain_entry(game, "贵腐巢母")
    assert error.value.code == "weekly_allowance_changed"
    game.tap.assert_not_awaited()


async def test_no_claim_probe_confirms_zero_dialog_before_loading(game, clock, monkeypatch):
    dialog = observed("weekly_exhausted", "确认")
    sequence(monkeypatch, dialog, dialog, observed("loading"), observed("battle"))
    result = await navigation.wait_domain_entry(game, "贵腐巢母", allow_zero=True)
    assert result["entry_phases"] == ["weekly_exhausted", "loading", "battle"]
    game.tap.assert_awaited_once_with(dialog.button.x, dialog.button.y)


def replay_game(hits):
    async def texts(region, **kwargs):
        x, y, w, h = region
        return [hit for hit in hits if x <= hit.x <= x + w and y <= hit.y <= y + h]

    async def find(labels, region, *, contains=False, score=0.75, **kwargs):
        labels = [labels] if isinstance(labels, str) else labels
        return next(
            (
                hit
                for hit in await texts(region)
                if hit.score >= score
                and any(
                    normalized_text(label) in normalized_text(hit.text)
                    if contains
                    else normalized_text(label) == normalized_text(hit.text)
                    for label in labels
                )
            ),
            None,
        )

    return SimpleNamespace(find=AsyncMock(side_effect=find), texts=AsyncMock(side_effect=texts))


@pytest.mark.parametrize(
    "capture,phase,button",
    [
        ("weekly_entry_panel", "entry", "进入"),
        ("weekly_enter_confirm", "weekly_exhausted", "确认"),
        ("weekly_team_or_arena", "battle", None),
        ("weekly_party_current", "party", "开始挑战"),
    ],
)
async def test_observer_replays_official_browser_ocr(capture, phase, button):
    fixture = Path(__file__).parent / "fixtures" / "domain_entry_ocr.json"
    hits = [TextHit(**hit) for hit in json.loads(fixture.read_text(encoding="utf-8"))[capture]]
    game = replay_game(hits)
    state = await navigation.observe_domain_entry(game, "贵腐巢母")
    assert state.phase == phase
    assert (state.button.text if state.button else None) == button
    assert sum(call.kwargs.get("fresh", False) for call in game.find.await_args_list) == 1


@pytest.mark.parametrize("label", ["已启用", "确认", "进入", "领取奖励", "快捷编队"])
async def test_party_page_does_not_repurpose_unrelated_buttons(label):
    game = replay_game(
        [
            TextHit("编队", 0.99, 0.08, 0.06, 0.05, 0.03),
            TextHit(label, 0.99, 0.3, 0.93, 0.1, 0.03),
        ]
    )
    state = await navigation.observe_domain_entry(game, "贵腐巢母")
    assert state.phase == "party" and state.button is None


async def test_party_crops_are_recognized_by_real_local_ocr():
    """Run when the packaged local models are available; never download in tests."""
    from cloud_nte.runtime.vision import Vision

    runtime = Path(__file__).resolve().parents[1] / ".runtime"
    if not (runtime / "ocr-config.yaml").is_file():
        pytest.skip("Local OCR runtime is not installed")
    pytest.importorskip("rapidocr")
    vision = Vision(runtime)
    hits = []
    root = Path(__file__).parent / "fixtures" / "domain_entry"
    for name, offset in [("weekly_party_title", (0, 0)), ("weekly_party_actions", (38, 918))]:
        frame = vision.decode((root / (name + ".png")).read_bytes())
        result = vision.text(frame)
        for text, score, box in zip(result["texts"], result["scores"], result["boxes"]):
            xs, ys = [point[0] for point in box], [point[1] for point in box]
            hits.append(
                TextHit(
                    text,
                    score,
                    (sum(xs) / len(xs) + offset[0]) / 1920,
                    (sum(ys) / len(ys) + offset[1]) / 1080,
                    (max(xs) - min(xs)) / 1920,
                    (max(ys) - min(ys)) / 1080,
                )
            )
    state = await navigation.observe_domain_entry(replay_game(hits), "贵腐巢母")
    assert state.phase == "party" and state.button.text == "开始挑战"
    assert 0.28 < state.button.x < 0.35 and 0.9 < state.button.y < 0.96


async def test_observe_domain_entry_detects_matchmaking_ready_and_rematch():
    ready_game = replay_game([TextHit("准备", 0.99, 0.12, 0.89, 0.08, 0.04)])
    ready_state = await navigation.observe_domain_entry(ready_game, "贵腐巢母", matchmaking=True)
    assert ready_state.phase == "ready" and ready_state.button.text == "准备"

    readied_game = replay_game([TextHit("取消准备", 0.99, 0.12, 0.89, 0.10, 0.04)])
    readied_state = await navigation.observe_domain_entry(readied_game, "贵腐巢母", matchmaking=True)
    assert readied_state.phase == "matching"

    rematch_game = replay_game(
        [
            TextHit("异象界域", 0.99, 0.08, 0.06, 0.08, 0.03),
            TextHit("贵腐巢母", 0.99, 0.75, 0.14, 0.10, 0.03),
            TextHit("匹配", 0.99, 0.72, 0.91, 0.08, 0.04),
            TextHit("进入", 0.99, 0.88, 0.91, 0.08, 0.04),
        ]
    )
    rematch_state = await navigation.observe_domain_entry(rematch_game, "贵腐巢母", matchmaking=True)
    assert rematch_state.phase == "rematch" and rematch_state.button.text == "匹配"


async def test_matchmaking_clicks_ready_and_rematches_instead_of_solo_entry(
    game, clock, monkeypatch
):
    ready = observed("ready", "准备")
    rematch = observed("rematch", "匹配")
    sequence(
        monkeypatch,
        observed("matching", "取消匹配"),
        ready,
        observed("matching", "取消准备"),
        rematch,
        rematch,
        observed("matching", "取消匹配"),
        observed("loading"),
        observed("battle"),
    )
    result = await navigation.wait_domain_entry(game, "贵腐巢母", timeout=30, matchmaking=True)
    assert [call.args for call in game.tap.await_args_list] == [
        (ready.button.x, ready.button.y),
        (rematch.button.x, rematch.button.y),
    ]
    assert result["entry_phases"] == ["matching", "ready", "matching", "rematch", "matching", "loading", "battle"]
