from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from cloud_nte.game.modules.bagel import bagel as module
from cloud_nte.game.modules.bagel.bagel import bagel
from cloud_nte.game.modules.bagel.bagel_album import (
    backdrop,
    matches,
    overlap,
    signature,
    visible_photos,
)
from cloud_nte.game.modules.bagel.bagel_progress import BagelJournal
from cloud_nte.game.modules.bagel.bagel_social import heart_state, heart_template, invites_help
from cloud_nte.runtime.browser import TaskError


def test_module_is_available_without_parameters(client, account):
    catalog = client.get("/api/v1/modules").json()["modules"]
    entry = next(m for m in catalog if m["kind"] == "bagel")
    assert entry["available"] and entry["fields"] == []
    params = {"modules": [{"kind": "bagel"}]}
    run = client.post(
        "/api/v1/runs",
        json={
            "account_id": account["id"],
            "task_id": "routine_plan",
            "params": params,
        },
    )
    assert run.status_code == 202
    saved = client.get(f"/api/v1/runs/{run.json()['id']}/modules").json()
    assert saved[0]["params"] == {} and saved[0]["kind"] == "bagel"


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("海边随拍，欢迎互赞互评", True),
        ("互互互！", True),
        ("互粉", True),
        ("今天拍了夕阳", False),
        ("拒绝互关，别互赞", False),
        ("不求互评", False),
    ],
)
def test_selects_only_mutual_help_posts(content, expected):
    assert invites_help(content) == expected


def test_picker_distinguishes_occupied_slots_and_empty_album():
    im = np.zeros((720, 1280, 3), np.uint8)
    first, end = round(0.124 * 720), round(0.852 * 720)
    im[first:end] = cv2.resize(backdrop(), (1280, end - first))
    assert visible_photos(im) == []
    for x in (0.15, 0.382):
        im[
            round(0.14 * 720) : round(0.36 * 720),
            round((x - 0.11) * 1280) : round((x + 0.11) * 1280),
        ] = (25, 75, 240)
    cards = visible_photos(im)
    assert [x for _, x, _ in cards] == [0.15, 0.382]
    assert matches(cards[0][0], cards[1][0])


def test_picker_overlap_rejects_ambiguous_repeated_rows():
    stamps = [signature(np.full((10, 15, 3), i * 12, np.uint8)) for i in range(16)]
    assert overlap(stamps[:12], stamps[4:]) == 8
    with pytest.raises(TaskError):
        overlap([stamps[0]] * 12, [stamps[0]] * 12)


def test_recognizes_actual_selected_and_unselected_hearts():
    im = np.zeros((1080, 1920, 3), np.uint8)
    heart = module.crop(im, (0.523, 0.832, 0.021, 0.034))
    heart[:] = cv2.cvtColor(heart_template(), cv2.COLOR_GRAY2BGR)
    assert heart_state(im) == "available"
    selected = cv2.imread(str(Path(__file__).parent / "fixtures" / "bagel_liked.png"))
    heart[:] = cv2.resize(selected, (heart.shape[1], heart.shape[0]))
    assert heart_state(im) == "already"
    heart[:] = 0
    assert heart_state(im) is None


@pytest.mark.asyncio
async def test_pending_survives_restart_and_completed_day_skips_all_input():
    durable = {}

    async def persist(kind, day, data):
        assert kind == "bagel"
        durable[day] = deepcopy(data)

    ctx = SimpleNamespace(account_state={}, persist_state=persist)
    journal = BagelJournal(ctx)
    await journal.begin("photo", before=0, stamp="a")
    restarted = BagelJournal(
        SimpleNamespace(account_state={"bagel": durable}, persist_state=persist)
    )
    with pytest.raises(TaskError, match="尚待核对"):
        await restarted.begin("photo", before=0, stamp="a")
    await restarted.confirm(photo={"index": 0, "stamp": "a"})
    assert restarted.counts["photos"] == 1
    restarted.data.update(
        photos=[{}] * 5,
        published=list(range(5)),
        posts={
            str(i): {"like": "confirmed", "comment": "confirmed", "follow": "already"}
            for i in range(5)
        },
    )
    await restarted.save()
    game = SimpleNamespace(ctx=restarted.ctx, phone=AsyncMock())
    result = await bagel(game)
    assert result.status == "skipped"
    assert result.details["interacted"] == result.details["like"] == 5
    assert result.details["follow"] == 0
    game.phone.assert_not_awaited()


@pytest.mark.asyncio
async def test_publication_reconciles_without_repeating_submit(monkeypatch):
    ctx = SimpleNamespace(account_state={}, persist_state=AsyncMock())
    journal = BagelJournal(ctx)
    journal.data["photos"] = [{"index": 0, "stamp": "abc"}]
    game = SimpleNamespace(
        press=AsyncMock(),
        wait_text=AsyncMock(),
        find=AsyncMock(return_value=None),
        click_text=AsyncMock(),
        capture_evidence=AsyncMock(),
    )
    monkeypatch.setattr(module, "my_profile", AsyncMock(return_value="玩家"))
    monkeypatch.setattr(module, "open_compose", AsyncMock(return_value=1))
    await journal.begin("publish", slot=0, title="街头随拍261119", before=0)
    with pytest.raises(TaskError, match="尚未确认上次提交"):
        await module.verify_publication(game, journal)
    assert journal.data["pending"]["kind"] == "publish"
    game.find.return_value = True
    await module.verify_publication(game, journal)
    assert journal.data["published"] == [0] and journal.data["pending"] is None
    game.click_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_submit_requires_attached_photo_and_verified_text(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_album

    ctx = SimpleNamespace(account_state={}, persist_state=AsyncMock())
    journal = BagelJournal(ctx)
    journal.data["photos"] = [{"index": 0, "stamp": "abc"}]
    game = SimpleNamespace(
        click_text=AsyncMock(),
        press=AsyncMock(),
        wait_text=AsyncMock(return_value=SimpleNamespace(x=0.91, y=0.90)),
        tap=AsyncMock(),
        find=AsyncMock(return_value=None),
    )
    for name in ("open_picker", "input_text", "my_profile"):
        monkeypatch.setattr(module, name, AsyncMock())
    monkeypatch.setattr(module, "open_compose", AsyncMock(side_effect=[0, 1]))
    select = AsyncMock()
    monkeypatch.setattr(bagel_album, "album", select)
    await module.publish_photo(game, journal, 0)
    select.assert_awaited_once_with(game, select=journal.data["photos"][0])
    assert module.input_text.await_count == 2
    game.tap.assert_awaited_once_with(0.91, 0.90)
    assert journal.counts["published"] == 1


@pytest.mark.asyncio
async def test_unavailable_session_photos_preserve_daily_shutter_limit(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_album, bagel_social

    ctx = SimpleNamespace(account_state={}, persist_state=AsyncMock())
    journal = BagelJournal(ctx)
    journal.data["photos"] = [{"index": i, "stamp": "abc"} for i in range(5)]
    await journal.save()
    for name in ("enter_feed", "open_picker", "close_picker", "my_profile", "capture_batch"):
        monkeypatch.setattr(module, name, AsyncMock())
    monkeypatch.setattr(module, "open_compose", AsyncMock(return_value=0))
    monkeypatch.setattr(
        bagel_album, "album", AsyncMock(side_effect=TaskError("bagel_photo_missing", "相册为空"))
    )
    monkeypatch.setattr(bagel_social, "browse", AsyncMock())
    game = SimpleNamespace(
        ctx=ctx,
        ensure_map=AsyncMock(),
        capture_evidence=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
    )
    result = await bagel(game)
    assert result.status == "partial" and result.details["reason"] == "相册为空"
    module.capture_batch.assert_not_awaited()
    bagel_social.browse.assert_awaited_once()


@pytest.mark.asyncio
async def test_five_shots_in_one_camera_visit_before_first_post(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_album

    journal = BagelJournal(SimpleNamespace(account_state={}, persist_state=AsyncMock()))
    sequence = []
    pixels = np.full((720, 1280, 3), 90, np.uint8)
    stamp = signature(pixels)
    game = SimpleNamespace(
        wait_text=AsyncMock(),
        frame=AsyncMock(return_value=SimpleNamespace(pixels=pixels)),
    )

    async def press(key, **kwargs):
        if key == "f":
            sequence.append(("shutter", len(journal.data["photos"])))

    async def publish(game, journal, slot):
        sequence.append(("publish", slot))
        journal.data["published"].append(slot)

    game.press = press
    for name in ("open_picker", "close_picker", "feed_to_phone", "start_camera", "enter_feed"):
        monkeypatch.setattr(module, name, AsyncMock())
    monkeypatch.setattr(module, "open_compose", AsyncMock(return_value=0))
    monkeypatch.setattr(bagel_album, "album", AsyncMock(return_value=[]))
    monkeypatch.setattr(module, "publish_photo", publish)
    assert await module.photo_posts(game, journal) == ""
    assert sequence == [(action, i) for action in ("shutter", "publish") for i in range(5)]
    assert journal.data["photos"] == [
        {"index": i, "stamp": stamp, "preview": True} for i in range(5)
    ]
    assert journal.data["pending"] is None
    module.start_camera.assert_awaited_once_with(game)
    module.enter_feed.assert_awaited_once_with(game)


@pytest.mark.asyncio
async def test_recovers_fifth_shutter_from_album_and_publishes_only_outstanding(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_album

    journal = BagelJournal(SimpleNamespace(account_state={}, persist_state=AsyncMock()))
    pixels = np.full((720, 1280, 3), 90, np.uint8)
    stamp = signature(pixels)
    journal.data["photos"] = [{"index": i, "stamp": stamp} for i in range(4)]
    journal.data["published"] = [0, 1]
    await journal.begin("photo", before=4, previous=stamp, stamp=stamp)
    game = SimpleNamespace(press=AsyncMock())
    for name in ("open_picker", "close_picker", "start_camera"):
        monkeypatch.setattr(module, name, AsyncMock())
    monkeypatch.setattr(module, "open_compose", AsyncMock(return_value=2))
    monkeypatch.setattr(bagel_album, "album", AsyncMock(return_value=[stamp] * 5))
    publish = AsyncMock(return_value="")
    monkeypatch.setattr(module, "publish_photo", publish)
    assert await module.photo_posts(game, journal) == ""
    assert journal.data["pending"] is None
    assert journal.data["photos"][4] == {"index": 4, "stamp": stamp}
    module.start_camera.assert_not_awaited()
    assert [call.args[2] for call in publish.await_args_list] == [2, 3, 4]


@pytest.mark.asyncio
async def test_album_reset_does_not_publish_reused_thumbnail_twice(monkeypatch):
    journal = BagelJournal(SimpleNamespace(account_state={}, persist_state=AsyncMock()))
    journal.data["photos"] = [{"index": i, "stamp": "similar"} for i in (0, 1, 0, 1, 2)]
    publish = AsyncMock(return_value="")
    monkeypatch.setattr(module, "publish_photo", publish)
    assert "旧照片" in await module.photo_posts(None, journal)
    publish.assert_not_awaited()
    journal.data["published"] = [0, 1]
    assert "旧照片" in await module.photo_posts(None, journal)
    assert [call.args[2] for call in publish.await_args_list] == [2, 3, 4]


@pytest.mark.asyncio
async def test_full_album_checks_capacity_before_sending_shutter(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_album

    journal = BagelJournal(SimpleNamespace(account_state={}, persist_state=AsyncMock()))
    for name in ("open_picker", "close_picker", "start_camera"):
        monkeypatch.setattr(module, name, AsyncMock())
    monkeypatch.setattr(module, "open_compose", AsyncMock(return_value=0))
    monkeypatch.setattr(bagel_album, "album", AsyncMock(return_value=["00"] * 36))
    assert "相册已满" in await module.photo_posts(None, journal)
    module.start_camera.assert_not_awaited()
    assert journal.counts["photos"] == 0 and journal.data["pending"] is None


@pytest.mark.asyncio
async def test_completed_bagel_only_plan_skips_stream(monkeypatch):
    from unittest.mock import Mock

    from cloud_nte.game import runner
    from cloud_nte.planning.plans import PlanInput

    plan = PlanInput.model_validate({"name": "呗果", "modules": [{"kind": "bagel"}]})
    ctx = SimpleNamespace(
        account_state={}, persist_state=AsyncMock(), plan_config=plan.model_dump(), emit=Mock()
    )
    journal = BagelJournal(ctx)
    journal.data.update(
        photos=[{}] * 5,
        published=list(range(5)),
        posts={str(i): dict.fromkeys(("like", "follow", "comment"), "confirmed") for i in range(5)},
    )
    await journal.save()
    enter = AsyncMock()
    monkeypatch.setattr(runner, "run_game", enter)
    result = await runner.daily_task(ctx, SimpleNamespace())
    assert result["status"] == result["steps"][0]["status"] == "skipped"
    enter.assert_not_awaited()



def test_bagel_corpus_pairs_are_short_and_exclude_used_titles():
    from cloud_nte.game.modules.bagel.bagel_corpus import BAGEL_CORPUS, pick_corpus_caption

    assert len(BAGEL_CORPUS) >= 20
    for title, body in BAGEL_CORPUS:
        assert 2 <= len(title) <= 12
        assert 6 <= len(body) <= 28
    all_titles = {title for title, _ in BAGEL_CORPUS}
    first = BAGEL_CORPUS[0][0]
    picked_title, _ = pick_corpus_caption(exclude_titles=all_titles - {first})
    assert picked_title == first


@pytest.mark.asyncio
async def test_generate_bagel_caption_uses_vision_llm_and_falls_back(monkeypatch):
    import io
    import json

    import numpy as np

    from cloud_nte.game.modules.bagel import bagel_corpus as corpus_mod

    payload = json.dumps(
        {"choices": [{"message": {"content": '{"title":"街角微光","body":"傍晚散步拍到的小角落"}'}}]}
    ).encode("utf-8")

    class FakeResp:
        def __enter__(self):
            return io.BytesIO(payload)

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(corpus_mod.urllib.request, "urlopen", lambda req, timeout=8: FakeResp())
    game = SimpleNamespace(
        ctx=SimpleNamespace(
            vision_llm={
                "enabled": True,
                "base_url": "https://api.example.com/v1",
                "model": "gpt-4o-mini",
                "api_key": "k",
                "timeout_seconds": 3.0,
            }
        )
    )
    frame = np.full((120, 160, 3), 180, dtype=np.uint8)
    title, body = await corpus_mod.generate_bagel_caption(game, frame)
    assert title == "街角微光"
    assert body == "傍晚散步拍到的小角落"

    monkeypatch.setattr(
        corpus_mod.urllib.request,
        "urlopen",
        lambda req, timeout=8: (_ for _ in ()).throw(TimeoutError("llm timeout")),
    )
    fallback_title, fallback_body = await corpus_mod.generate_bagel_caption(game, frame)
    assert (fallback_title, fallback_body) in corpus_mod.BAGEL_CORPUS


@pytest.mark.asyncio
async def test_capture_batch_rotates_camera_across_five_shots(monkeypatch):
    import numpy as np

    from cloud_nte.game.modules.bagel import bagel_album

    monkeypatch.setattr(module, "open_compose", AsyncMock(return_value=0))
    monkeypatch.setattr(module, "open_picker", AsyncMock())
    monkeypatch.setattr(bagel_album, "album", AsyncMock(return_value=[]))
    monkeypatch.setattr(module, "close_picker", AsyncMock())
    monkeypatch.setattr(module, "feed_to_phone", AsyncMock())
    monkeypatch.setattr(module, "enter_feed", AsyncMock())
    monkeypatch.setattr(module, "start_camera", AsyncMock())
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())

    move_relative = AsyncMock()
    pixels = np.full((1080, 1920, 3), 64, dtype=np.uint8)
    journal = BagelJournal(SimpleNamespace(account_state={}, persist_state=AsyncMock()))
    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(pixels=pixels)),
        press=AsyncMock(),
        phone=AsyncMock(),
        wait_text=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(move_relative=move_relative)),
    )
    await module.capture_batch(game, journal)
    assert len(journal.data["photos"]) == 5
    assert [call.args for call in move_relative.await_args_list] == list(module.CAMERA_OFFSETS)


@pytest.mark.asyncio
async def test_input_text_tolerates_punctuation_and_captures_required_evidence_on_mismatch(monkeypatch):
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(module, "read_lines", AsyncMock(return_value=["晚霞落在街角"]))
    game = SimpleNamespace(
        tap=AsyncMock(),
        wait_text=AsyncMock(),
        click_text=AsyncMock(),
        capture_evidence=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(command=AsyncMock())),
    )
    await module.input_text(game, (0.8, 0.2), "晚霞落在街角！", (0.7, 0.19, 0.2, 0.08))
    game.capture_evidence.assert_not_awaited()

    monkeypatch.setattr(module, "read_lines", AsyncMock(return_value=["完全不匹配"]))
    with pytest.raises(module.TaskError, match="未能核对输入"):
        await module.input_text(game, (0.8, 0.2), "晚霞落在街角！", (0.7, 0.19, 0.2, 0.08))
    game.capture_evidence.assert_awaited_once_with("bagel_text_unconfirmed", required=True)
