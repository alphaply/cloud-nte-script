from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.visual import load_template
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


@pytest.mark.parametrize("overrides", [{}, {"follow": True, "comment": True, "like": False}])
def test_bagel_allows_default_or_custom_interactions(client, account, overrides):
    catalog = client.get("/api/v1/modules").json()["modules"]
    entry = next(m for m in catalog if m["kind"] == "bagel")
    assert entry["available"] and entry["fields"] == ["bagel"]
    params = {"modules": [{"kind": "bagel", "params": {"bagel": overrides} if overrides else {}}]}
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
    assert saved[0]["kind"] == "bagel"
    assert saved[0]["params"] == {
        "bagel": {"like": True, "favorite": True, "follow": False, "comment": False, **overrides}
    }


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
    selected = load_template(Path(__file__).parent / "fixtures" / "bagel_liked.png")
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
    assert not restarted.social_complete and restarted.counts["follow"] == 0
    for post in restarted.data["posts"].values():
        post["follow"] = "confirmed"
    assert not restarted.social_complete and restarted.counts["favorite"] == 0
    for post in restarted.data["posts"].values():
        post["favorite"] = "confirmed"
    await restarted.save()
    game = SimpleNamespace(ctx=restarted.ctx, phone=AsyncMock())
    result = await bagel(game)
    assert result.status == "skipped"
    assert result.details["interacted"] == result.details["like"] == 5
    assert result.details["follow"] == 5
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
@pytest.mark.parametrize("counter", [["今日发布次数：0/5"], ["今日发布次数:0", "0/5"]])
async def test_unchanged_quota_and_missing_post_resolve_without_replaying(monkeypatch, counter):
    ctx = SimpleNamespace(account_state={}, persist_state=AsyncMock())
    journal = BagelJournal(ctx)
    game = SimpleNamespace(press=AsyncMock(), wait_text=AsyncMock(), find=AsyncMock(return_value=None),
                           texts=AsyncMock(), tap=AsyncMock())
    monkeypatch.setattr(module, "my_profile", AsyncMock(return_value="玩家"))
    monkeypatch.setattr(module, "open_compose", AsyncMock(return_value=0))
    monkeypatch.setattr(module, "read_lines", AsyncMock(side_effect=[[], [], [], counter]))
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    await journal.begin("publish", slot=0, title="街头随拍", before=0)
    await module.verify_publication(game, journal)
    assert journal.data["pending"] is None and journal.counts["published"] == 0
    assert journal.data["last_unpublished"]["title"] == "街头随拍"
    game.tap.assert_not_awaited()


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
@pytest.mark.parametrize("already_published", [0, 2])
async def test_new_session_recaptures_only_unpublished_slots_and_keeps_social_intent(monkeypatch, already_published):
    from cloud_nte.game.modules.bagel import bagel_album, bagel_social

    ctx = SimpleNamespace(account_state={}, persist_state=AsyncMock())
    journal = BagelJournal(ctx)
    pixels = np.full((270, 480, 3), 85, np.uint8)
    journal.data["photos"] = [{"index": i, "stamp": signature(pixels)} for i in range(5)]
    journal.data["published"] = list(range(already_published))
    await journal.begin("comment", post="123", text="好看")
    for name in ("enter_feed", "open_picker", "close_picker", "feed_to_phone", "start_camera", "my_profile"):
        monkeypatch.setattr(module, name, AsyncMock())
    monkeypatch.setattr(module, "open_compose", AsyncMock(return_value=already_published))
    monkeypatch.setattr(bagel_album, "album", AsyncMock(return_value=[]))
    submitted = []
    async def publish(game, journal, slot):
        submitted.append(slot)
        await journal.begin("publish", slot=slot)
        await journal.confirm()
    monkeypatch.setattr(module, "publish_photo", publish)
    monkeypatch.setattr(bagel_social, "browse", AsyncMock())
    game = SimpleNamespace(
        ctx=ctx, frame=AsyncMock(return_value=SimpleNamespace(pixels=pixels)), press=AsyncMock(),
        wait_text=AsyncMock(), ensure_map=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
    )
    result = await bagel(game)
    assert result.status == "partial" and result.details["published"] == result.details["photos"] == 5
    assert result.details["unverified_social"] == 1
    assert submitted == list(range(already_published, 5))
    assert sum(c.args == ("f",) for c in game.press.await_args_list) == 5 - already_published
    assert BagelJournal(ctx).data["unverified_social"]["123"]["text"] == "好看"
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
        {"index": i, "from_end": 5 - i, "stamp": stamp, "preview": True} for i in range(5)
    ]
    assert journal.data["pending"] is None
    module.open_compose.assert_not_awaited()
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
async def test_duplicate_album_ordinals_are_not_used_twice(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_album
    journal = BagelJournal(SimpleNamespace(account_state={}, persist_state=AsyncMock()))
    journal.data["photos"] = [{"index": i, "stamp": "00"} for i in (0, 1, 0, 1, 2)]
    journal.data["published"] = [0, 1]
    for name in ("open_picker", "close_picker", "start_camera"):
        monkeypatch.setattr(module, name, AsyncMock())
    monkeypatch.setattr(module, "open_compose", AsyncMock(return_value=2))
    monkeypatch.setattr(bagel_album, "album", AsyncMock(return_value=["00"] * 3))
    publish = AsyncMock(return_value="")
    monkeypatch.setattr(module, "publish_photo", publish)
    assert await module.photo_posts(None, journal) == ""
    assert [c.args[2] for c in publish.await_args_list] == [2, 3, 4]
    module.start_camera.assert_not_awaited()


@pytest.mark.asyncio
async def test_full_album_checks_capacity_before_sending_shutter(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_album

    journal = BagelJournal(SimpleNamespace(account_state={}, persist_state=AsyncMock()))
    journal.data["photos"] = [{"index": 0, "stamp": "00"}]
    for name in ("open_picker", "close_picker", "start_camera"):
        monkeypatch.setattr(module, name, AsyncMock())
    monkeypatch.setattr(module, "open_compose", AsyncMock(return_value=0))
    monkeypatch.setattr(bagel_album, "album", AsyncMock(return_value=["00"] * 36))
    publish = AsyncMock(return_value="")
    monkeypatch.setattr(module, "publish_photo", publish)
    assert "相册已满" in await module.photo_posts(None, journal)
    publish.assert_awaited_once_with(None, journal, 0)
    module.start_camera.assert_not_awaited()
    assert journal.counts["photos"] == 1 and journal.data["pending"] is None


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
        posts={str(i): dict.fromkeys(("like", "favorite"), "confirmed") for i in range(5)},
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
        assert "日" not in title and "日" not in body
    all_titles = {title for title, _ in BAGEL_CORPUS}
    first = BAGEL_CORPUS[0][0]
    picked_title, _ = pick_corpus_caption(exclude_titles=all_titles - {first})
    assert picked_title == first


@pytest.mark.asyncio
async def test_generate_bagel_caption_uses_local_corpus_without_llm():
    from cloud_nte.game.modules.bagel import bagel_corpus as corpus_mod

    title, body = await corpus_mod.generate_bagel_caption()
    assert (title, body) in corpus_mod.BAGEL_CORPUS


@pytest.mark.asyncio
async def test_post_text_failure_still_continues_to_social_interactions(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_social

    ctx = SimpleNamespace(account_state={}, persist_state=AsyncMock(), log=Mock())
    monkeypatch.setattr(module, "enter_feed", AsyncMock())
    monkeypatch.setattr(module, "my_profile", AsyncMock(return_value="自己"))
    monkeypatch.setattr(
        module,
        "photo_posts",
        AsyncMock(side_effect=TaskError("bagel_unconfirmed", "未能核对输入到呗果的文字", details={"expected_text": "示例"})),
    )
    browse = AsyncMock()
    monkeypatch.setattr(bagel_social, "browse", browse)
    game = SimpleNamespace(
        ctx=ctx,
        find=AsyncMock(return_value=True),
        tap=AsyncMock(),
        ensure_map=AsyncMock(),
        capture_evidence=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
    )
    result = await bagel(game)
    assert result.status == "partial"
    assert "未能核对输入到呗果的文字（示例）" in result.details["reason"]
    game.tap.assert_awaited_once_with(.954, .063)
    browse.assert_awaited_once()
    game.ensure_map.assert_awaited()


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
async def test_input_text_accepts_noisy_ocr_but_rejects_placeholder(monkeypatch):
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(module, "read_lines", AsyncMock(return_value=["晚霞落在街角"]))
    game = SimpleNamespace(
        tap=AsyncMock(),
        wait_text=AsyncMock(),
        click_text=AsyncMock(),
        capture_evidence=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(command=AsyncMock(), release=AsyncMock())),
    )
    await module.input_text(game, (0.8, 0.2), "晚霞落在街角！", (0.7, 0.19, 0.2, 0.08))
    game.wait_text.assert_awaited_once_with("确认", (0.81, 0, 0.11, 0.065), timeout=15, include_overlay=True)
    game.browser.input.command.assert_awaited_once_with({"type": "text", "text": "晚霞落在街角！"})
    game.capture_evidence.assert_not_awaited()
    game.browser.input.release.assert_awaited_once()

    monkeypatch.setattr(module, "read_lines", AsyncMock(return_value=["完全不匹配"]))
    await module.input_text(game, (0.8, 0.2), "晚霞落在街角！", (0.7, 0.19, 0.2, 0.08))
    module.asyncio.sleep.assert_awaited_with(.5)
    monkeypatch.setattr(module, "read_lines", AsyncMock(return_value=["请输入标题"]))
    with pytest.raises(module.TaskError, match="未能核对输入"):
        await module.input_text(game, (0.8, 0.2), "晚霞落在街角！", (0.7, 0.19, 0.2, 0.08))
    game.capture_evidence.assert_awaited_once_with("bagel_text_unconfirmed", required=True)


def test_oknte_bagel_corpus_and_reply_author_substitution():
    from cloud_nte.game.modules.bagel.bagel_corpus import (
        BAGEL_CORPUS,
        OKNTE_PRESET_POSTS,
        OKNTE_PRESET_REPLIES,
        pick_reply_content,
    )

    assert len(OKNTE_PRESET_POSTS) == 13
    assert len(OKNTE_PRESET_REPLIES) == 30
    corpus_titles = {title for title, _ in BAGEL_CORPUS}
    assert set(OKNTE_PRESET_POSTS).issubset(corpus_titles)
    for phrase in OKNTE_PRESET_POSTS + OKNTE_PRESET_REPLIES:
        assert "日" not in phrase
    for reply in OKNTE_PRESET_REPLIES:
        assert len(reply) <= 25

    idx = OKNTE_PRESET_REPLIES.index("呗主主页还有其他好看的吗？")
    assert pick_reply_content("小林", index=idx, replace_author=True) == "小林主页还有其他好看的吗？"
    assert pick_reply_content("呗主", index=idx, replace_author=True) == "呗主主页还有其他好看的吗？"


def test_text_matches_handles_censorship_masks_placeholders_and_partial_ocr():
    assert module._text_matches("今日打卡", "今*打卡")
    assert module._text_matches("今日份的美图", "**份的美图")
    assert module._text_matches("直觉告诉我这篇在呗果要爆", "直觉告诉我这篇在")
    assert not module._text_matches("街头随拍", "请输入标题")
    assert not module._text_matches("随手一拍", "***")


def test_feed_cards_and_is_clean_post():
    from cloud_nte.game.modules.bagel.bagel_social import feed_cards, is_clean_post

    hits = [
        SimpleNamespace(text="今天份的美图", x=0.26, y=0.35, width=0.12, height=0.03, score=0.95),
        SimpleNamespace(text="路人甲", x=0.27, y=0.385, width=0.06, height=0.02, score=0.92),
        SimpleNamespace(text="这角色这衣服这场景绝配", x=0.47, y=0.36, width=0.15, height=0.03, score=0.96),
    ]
    kept = feed_cards(hits)
    assert [(c.title, c.author) for c in kept] == [("今天份的美图", "路人甲"), ("这角色这衣服这场景绝配", "")]

    assert is_clean_post("随手一拍")
    assert is_clean_post("yyds")
    assert is_clean_post("欢迎互赞互评")
    assert not is_clean_post("123456")
    assert not is_clean_post("abcdefg")
    assert not is_clean_post("...")
    assert not is_clean_post("嗯")


def _nas_preview():
    # Keep only the anonymous upper-right corner from 310b, excluding
    # the player photo, UID, name, posts and notification area.
    corner = load_template(Path(__file__).parent / "fixtures/bagel_310b_preview_corner.jpg")
    pixels = np.full((1080, 1920, 3), 70, np.uint8)
    pixels[:256, -224:] = corner
    return pixels


@pytest.mark.parametrize("width", [1920, 1280, 960])
@pytest.mark.parametrize("offset", [0, -8], ids=["photo", "video"])
def test_nas_310b_lightbox_requires_both_close_icon_and_obscured_panels(width, offset):
    from cloud_nte.game.modules.bagel.bagel_social import lightbox_visible

    # The live video player uses the same X at y=81 instead of y=89.
    original = np.roll(_nas_preview(), offset, axis=0)
    preview = cv2.resize(original, (width, width * 9 // 16), interpolation=cv2.INTER_AREA)
    assert lightbox_visible(preview)
    for x in (.01, .94):
        panel = preview.copy()
        panel[:, round(width*x):round(width*(x+.05))] = 238
        assert not lightbox_visible(panel)
    preview[:round(width*.08), -round(width*.1):] = 70
    assert not lightbox_visible(preview)
    assert not lightbox_visible(np.roll(original, -24, axis=0))


@pytest.mark.parametrize("fallback", [False, True])
async def test_nas_310b_close_only_visible_preview_and_wait_for_fresh_frame(monkeypatch, fallback):
    from cloud_nte.game.modules.bagel import bagel_social as social

    overlay = SimpleNamespace(pixels=_nas_preview(), stale=False)
    restored = SimpleNamespace(pixels=np.full_like(overlay.pixels, 236), stale=False)
    frames = [overlay] * (3 if fallback else 1) + [restored]
    game = SimpleNamespace(current=overlay, ctx=SimpleNamespace(log=Mock()), tap=AsyncMock(),
                           press=AsyncMock(), frame=AsyncMock(side_effect=frames))
    monkeypatch.setattr(social.asyncio, "sleep", AsyncMock())
    assert await social.dismiss_lightbox(game)
    game.tap.assert_awaited_once_with(1827 / 1920, 89 / 1080, settle=.55)
    assert all(call.kwargs["fresh"] for call in game.frame.await_args_list)
    if fallback:
        game.press.assert_awaited_once_with("Escape")
    else:
        game.press.assert_not_awaited()
    overlay.stale = True
    assert not await social.dismiss_lightbox(game)
    assert game.tap.await_count == 1


@pytest.mark.parametrize("underlay", ["detail", "list"])
async def test_nas_310b_list_walker_resumes_after_preview_without_replaying_card(monkeypatch, underlay):
    from cloud_nte.game.common.visual import VisualGame
    from cloud_nte.game.modules.bagel import bagel_social as social

    photos = {"preview": _nas_preview(), "detail": np.full((540, 960, 3), 65, np.uint8),
              "list": np.full((540, 960, 3), 235, np.uint8)}
    scene = "list"
    frames = SimpleNamespace(capture=AsyncMock(side_effect=lambda **kw: scene))
    game = VisualGame(SimpleNamespace(browser=SimpleNamespace(frames=frames, page=None), log=Mock(),
                                      vision=lambda: SimpleNamespace(decode=photos.get)))
    game.checkpoint = AsyncMock()
    game.press = AsyncMock()
    game.texts = AsyncMock(return_value=[
        SimpleNamespace(text=t, x=x, y=.54, height=.025, width=.06, score=.97)
        for t, x in [("春日街景", .21), ("晴天散步", .41)]])

    async def tap(x, y, **kwargs):
        nonlocal scene
        if (x, y) == social.LIGHTBOX_CLOSE:
            assert scene == "preview"
            scene = underlay
        else:
            assert scene == "list"
            scene = "preview" if x == .21 else "detail"
        game.current = None

    async def find(label, region, *, fresh=False, **kwargs):
        if fresh:
            await game.frame(fresh=True)
        return {"最新": "list", "说点什么": "detail"}[label] == scene

    game.tap, game.find = AsyncMock(side_effect=tap), find
    monkeypatch.setattr(social, "detail", AsyncMock(return_value=("71", "甲", "散步拍照")))
    monkeypatch.setattr(social.asyncio, "sleep", AsyncMock())
    visit = AsyncMock(return_value=True)
    assert not await social.walk_posts(game, "最新", social.SORT, (.165, .28, .827, .69),
                                       pages=1, visit=visit)
    assert [call.args for call in game.tap.await_args_list] == [
        (.21, .54), social.LIGHTBOX_CLOSE, *([(.41, .54)] if underlay == "list" else [])]
    visit.assert_awaited_once()
    game.press.assert_awaited_once_with("Escape")
    assert game._frame_handler is None


@pytest.mark.parametrize("code,reply,number", [
    ("game_page_not_recognized", True, True),
    ("game_page_not_recognized", True, False),
    ("game_page_not_recognized", False, False),
    ("account_in_use", True, True),
])
async def test_bagel_list_retry_only_exits_a_verified_detail(code, reply, number):
    from cloud_nte.game.modules.bagel import bagel_social as social

    error = TaskError(code, "missing tab")
    game = SimpleNamespace(wait_text=AsyncMock(side_effect=[error, True]), press=AsyncMock(),
                           find=AsyncMock(side_effect=[reply, number]), texts=AsyncMock(return_value=[]))
    walk = social.walk_posts(game, "最新", social.SORT, (.165, .28, .827, .69), pages=1, visit=AsyncMock())
    if code == "game_page_not_recognized" and reply and number:
        await walk
        game.press.assert_awaited_once_with("Escape")
        assert game.wait_text.await_count == 2
    else:
        with pytest.raises(TaskError) as failure:
            await walk
        assert failure.value is error
        game.press.assert_not_awaited()


async def test_slow_feed_ignores_text_inside_photo_and_rechecks_moved_caption(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_social as social

    def frame(y):
        pixels = np.full((540, 960, 3), 60, np.uint8)
        pixels[round(y * 540) - 12:round(y * 540) + 36] = 235
        return SimpleNamespace(width=960, height=540, pixels=pixels, captured_at=0.)

    def hit(text, x, y):
        return SimpleNamespace(text=text, x=x, y=y, height=.021, width=.06, score=.96)

    old, new = frame(.56), frame(.75)
    caption = [hit("风景照", .614, .75), hit("路人", .646, .797)]
    # A real feed put these two OCR hits *inside* the fishing screenshot.
    thumbnail = [hit("垂钓等级07", .644, .342), hit("点击空白区域关闭", .684, .687)]
    assert social.feed_cards(thumbnail + caption, new.pixels) == [
        social.FeedCard("风景照", "路人", .614, .75)]

    async def refresh(*, fresh):
        assert fresh
        game.current = new
        return new

    game = SimpleNamespace(current=old, frame=refresh, wait_text=AsyncMock(), tap=AsyncMock(),
                           texts=AsyncMock(side_effect=[[hit("风景照", .614, .56)], thumbnail + caption]),
                           find=AsyncMock(side_effect=[None, True]), press=AsyncMock())
    monkeypatch.setattr(social, "detail", AsyncMock(return_value=("123", "路人", "风景照")))
    monkeypatch.setattr(social.asyncio, "sleep", AsyncMock())
    visit = AsyncMock(return_value=True)
    assert not await social.walk_posts(game, "最新", social.SORT, (.165, .28, .827, .69),
                                       pages=1, visit=visit)
    game.tap.assert_awaited_once_with(.614, .75, settle=.7)
    visit.assert_awaited_once()


@pytest.mark.asyncio
async def test_browse_uses_latest_feed_directly_without_search_input(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_social

    journal = BagelJournal(SimpleNamespace(account_state={}, persist_state=AsyncMock()))
    hits = [
        SimpleNamespace(text="随手一拍看风景", x=0.26, y=0.40, width=0.12, height=0.03, score=0.9),
        SimpleNamespace(text="摄影师A", x=0.26, y=0.435, width=0.06, height=0.02, score=0.9),
    ]
    game = SimpleNamespace(
        click_text=AsyncMock(),
        wait_text=AsyncMock(),
        find=AsyncMock(side_effect=[True, True]),
        texts=AsyncMock(return_value=hits),
        tap=AsyncMock(),
        press=AsyncMock(),
        scroll=AsyncMock(),
    )
    input_spy = AsyncMock()
    interact_spy = AsyncMock()
    monkeypatch.setattr(bagel_social, "input_text", input_spy)
    monkeypatch.setattr(bagel_social, "resume_liked_post", AsyncMock())
    monkeypatch.setattr(bagel_social, "detail", AsyncMock(return_value=("10001", "摄影师A", "随手一拍看风景")))
    monkeypatch.setattr(bagel_social, "follow_state", AsyncMock(return_value="available"))

    async def fake_interact(g, j, number, own_name, author_name=""):
        await interact_spy(number, own_name, author_name)
        j.data["posts"] = {
            str(i): {"like": "confirmed", "favorite": "confirmed"}
            for i in range(5)
        }

    monkeypatch.setattr(bagel_social, "interact", fake_interact)
    await bagel_social.browse(game, journal, "我自己")
    input_spy.assert_not_awaited()
    interact_spy.assert_awaited_once_with("10001", "我自己", "摄影师A")


@pytest.mark.asyncio
@pytest.mark.parametrize("tab", ["最新", "点赞"])
async def test_feed_rereads_after_return_and_retries_missed_scroll(monkeypatch, tab):
    from cloud_nte.game.modules.bagel import bagel_social as social

    def row(title, x, y):
        return SimpleNamespace(text=title, x=x, y=y, width=.1, height=.03, score=.95)

    first = row("第一张照片", .26, .44)
    stale = row("第二张照片", .48, .61)
    shifted = row(stale.text, .48, .48)
    overlap = row(stale.text, .48, .32)
    last = row("第三张照片", .68, .69)
    frames = [[first, stale], [first, shifted], [first, shifted],
              [first, shifted], [overlap, last]]
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), wait_text=AsyncMock(), texts=AsyncMock(side_effect=frames),
                           tap=AsyncMock(), find=AsyncMock(return_value=True), press=AsyncMock(),
                           scroll=AsyncMock(), drag=AsyncMock())
    monkeypatch.setattr(social, "detail", AsyncMock(side_effect=[
        ("1", "甲", first.text), ("2", "乙", stale.text), ("3", "丙", last.text),
    ]))
    visit = AsyncMock(side_effect=[False, False, True])
    reason = await social.walk_posts(game, tab, (.1, .1, .3, .1), (.165, .28, .827, .69),
                                     pages=3, visit=visit)
    assert not reason
    assert [c.args for c in game.tap.await_args_list] == [(.26, .44), (.48, .48), (.68, .69)]
    game.scroll.assert_awaited_once()
    game.drag.assert_awaited_once_with((.578, .84), (.578, .37), settle=.65)
    assert game.press.await_count == visit.await_count == 3


@pytest.mark.asyncio
async def test_stalled_feed_does_not_reopen_a_card_on_ocr_jitter(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_social as social

    rows = [[SimpleNamespace(text="今天的风景", x=.26, y=y, width=.1, height=.03, score=.95)]
            for y in (.48, .49, .481, .485)]
    game = SimpleNamespace(wait_text=AsyncMock(), texts=AsyncMock(side_effect=rows),
                           tap=AsyncMock(), find=AsyncMock(return_value=True), press=AsyncMock(),
                           scroll=AsyncMock(), drag=AsyncMock())
    monkeypatch.setattr(social, "detail", AsyncMock(return_value=("25", "甲", "今天的风景")))
    reason = await social.walk_posts(game, "最新", social.SORT, (.165, .28, .827, .69),
                                     pages=12, visit=AsyncMock(return_value=False))
    assert "滚动后未见新帖子" in reason
    game.tap.assert_awaited_once()
    game.scroll.assert_awaited_once()
    game.drag.assert_awaited_once()


@pytest.mark.asyncio
async def test_latest_feed_skips_completed_card_on_restart_but_visits_another_author(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_social as social

    journal = BagelJournal(SimpleNamespace(account_state={}, persist_state=AsyncMock()))
    journal.data["posts"] = {str(i): dict.fromkeys(("like", "favorite"), "confirmed")
                             for i in range(4)}
    journal.data["feed_labels"] = {"1": {"title": "每日打卡", "author": "作者甲"}}
    rows = [SimpleNamespace(text=text, x=x, y=y, width=.08, height=.025, score=.98)
            for x, author in ((.26, "作者甲"), (.47, "作者乙"))
            for text, y in (("每日打卡", .55), (author, .59))]
    game = SimpleNamespace(wait_text=AsyncMock(), texts=AsyncMock(return_value=rows), find=AsyncMock(return_value=True),
                           click_text=AsyncMock(), tap=AsyncMock(), press=AsyncMock(), scroll=AsyncMock())
    monkeypatch.setattr(social, "detail", AsyncMock(return_value=("5", "作者乙", "今日互赞")))
    monkeypatch.setattr(social, "follow_state", AsyncMock(return_value="available"))

    async def interact(game, journal, number, own_name, author_name):
        journal.data["posts"][number] = dict.fromkeys(("like", "favorite"), "confirmed")

    monkeypatch.setattr(social, "interact", interact)
    await social.browse(game, journal, "自己")
    game.tap.assert_awaited_once_with(.47, .55, settle=.7)
    assert journal.data["feed_labels"]["5"] == {"title": "每日打卡", "author": "作者乙", "detail_author": "作者乙"}
    game.scroll.assert_not_awaited()


async def test_top_up_fifth_follow_past_twelve_screens_without_repeating_other_actions(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_social as social

    ctx = SimpleNamespace(account_state={}, persist_state=AsyncMock(), log=Mock())
    journal = BagelJournal(ctx, actions=("like", "follow", "comment"))
    journal.data.update(photos=list(range(5)), published=list(range(5)), posts={
        str(i): dict(like="confirmed", comment="confirmed", follow="confirmed" if i < 4 else "already")
        for i in range(5)
    })
    await journal.save()
    journal = BagelJournal(ctx, actions=("like", "follow", "comment"))
    screen = 0
    opened = []
    followed = []
    def author():
        return "老作者" if screen < 12 else "新作者"
    async def texts(*args, **kwargs):
        pixels = np.random.default_rng(screen).integers(0, 255, (320, 600, 3), dtype=np.uint8)
        pixels[171:194, 226:458] = 235  # The two cards have light caption strips.
        game.current = SimpleNamespace(pixels=pixels, height=320, width=600)
        return [SimpleNamespace(text=text, x=x, y=y, width=.09, height=.024, score=.95)
                for x in (.45, .68) for text, y in [(f"随手拍第{screen}张{x}", .55), (author(), .59)]]
    async def scroll(*args, **kwargs):
        nonlocal screen
        screen += 1
    async def tap(x, y, **kwargs):
        if x > .88:
            followed.append(author())
        else:
            opened.append(author())
    game = SimpleNamespace(ctx=ctx, texts=texts, scroll=scroll, wait_text=AsyncMock(return_value=SimpleNamespace(x=.92, y=.17)),
                           press=AsyncMock(), tap=tap, find=AsyncMock(return_value=True))
    monkeypatch.setattr(social, "open_latest", AsyncMock())
    monkeypatch.setattr(social, "detail", AsyncMock(side_effect=lambda _: (str(screen+10), author(), "互赞互关")))
    monkeypatch.setattr(social, "follow_state", AsyncMock(side_effect=lambda _: "already" if screen < 12 or followed else "available"))
    await social.browse(game, journal, "自己")
    assert opened == ["老作者", "新作者"] and followed == ["新作者"]
    assert journal.complete and journal.data["posts"]["22"] == {"follow": "confirmed"}
    assert journal.result("succeeded").details["this_run"] == dict(photos=0, published=0, interacted=1,
                                                                  like=0, favorite=0, follow=1, comment=0)


@pytest.mark.asyncio
async def test_fresh_bagel_opens_camera_before_entering_feed(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_social

    order = []
    pixels = np.full((720, 1280, 3), 90, np.uint8)
    ctx = SimpleNamespace(account_state={}, persist_state=AsyncMock())
    game = SimpleNamespace(
        ctx=ctx,
        wait_text=AsyncMock(),
        frame=AsyncMock(return_value=SimpleNamespace(pixels=pixels)),
        press=AsyncMock(side_effect=lambda k, **kw: order.append(f"key:{k}")),
        ensure_map=AsyncMock(),
        capture_evidence=AsyncMock(),
        browser=SimpleNamespace(
            input=SimpleNamespace(
                release=AsyncMock(),
                hold=AsyncMock(side_effect=lambda k, d: order.append(f"hold:{k}")),
                move_relative=AsyncMock(),
            )
        ),
    )
    monkeypatch.setattr(module, "start_camera", AsyncMock(side_effect=lambda g: order.append("start_camera")))
    monkeypatch.setattr(module, "enter_feed", AsyncMock(side_effect=lambda g: order.append("enter_feed")))
    monkeypatch.setattr(module, "publish_photo", AsyncMock(side_effect=lambda g, j, s: j.data["published"].append(s)))
    monkeypatch.setattr(module, "my_profile", AsyncMock(return_value="我"))

    async def finish_browse(g, j, own):
        j.data["posts"] = {
            str(i): {"like": "confirmed", "favorite": "confirmed"}
            for i in range(5)
        }

    monkeypatch.setattr(bagel_social, "browse", finish_browse)
    result = await bagel(game)
    assert result.status == "succeeded"
    assert order.index("start_camera") < order.index("enter_feed")
    assert any(item.startswith("hold:") for item in order)


@pytest.mark.asyncio
@pytest.mark.parametrize("copies", [1, 2])
async def test_album_relocation_requires_unique_matching_thumbnail(monkeypatch, copies):
    from cloud_nte.game.modules.bagel import bagel_album

    page = [("ff", .15, .25)] + [("42", x, .25) for x in (.382, .614)[:copies]]
    monkeypatch.setattr(bagel_album, "visible_photos", lambda _: page)
    tap = AsyncMock()
    monkeypatch.setattr(bagel_album, "_tap_and_confirm_photo", tap)
    game = SimpleNamespace(frame=AsyncMock(return_value=SimpleNamespace(pixels=None)))
    if copies == 1:
        await bagel_album.album(game, select={"index": 0, "stamp": "42"})
        tap.assert_awaited_once_with(game, .382, .25)
    else:
        with pytest.raises(TaskError) as exc:
            await bagel_album.album(game, select={"index": 0, "stamp": "42"})
        assert exc.value.details["candidates"] == 2
        tap.assert_not_awaited()


async def test_album_selects_from_end_and_allows_preview_compression(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_album

    old_stamp = signature(np.full((20, 20, 3), 30, np.uint8))
    target_stamp = signature(np.full((20, 20, 3), 200, np.uint8))
    noisy_target = signature(np.full((20, 20, 3), 224, np.uint8))
    page_cards = [(old_stamp, 0.15, 0.25), (old_stamp, 0.382, 0.25), (target_stamp, 0.614, 0.25)]
    monkeypatch.setattr(bagel_album, "visible_photos", lambda px: page_cards)
    monkeypatch.setattr(bagel_album, "_tap_and_confirm_photo", AsyncMock())
    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(pixels=np.zeros((10, 10, 3), np.uint8))),
        scroll=AsyncMock(),
    )
    stamps = await bagel_album.album(game, select={"index": 0, "from_end": 1, "stamp": noisy_target, "preview": True})
    assert len(stamps) == 3
    bagel_album._tap_and_confirm_photo.assert_awaited_once_with(game, 0.614, 0.25)

@pytest.mark.asyncio
async def test_resume_pending_comment_and_top_up_actions_independently(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_social as social

    ctx = SimpleNamespace(account_state={}, persist_state=AsyncMock())
    journal = BagelJournal(ctx, actions=("like", "follow", "comment"))
    journal.data["posts"] = {str(i): dict.fromkeys(("like", "follow", "comment"), "confirmed") for i in range(3)}
    journal.data["posts"]["3"] = {"like": "confirmed", "follow": "confirmed"}
    await journal.begin("comment", post="3", text="好看")
    await journal.defer_social()
    journal = BagelJournal(ctx, actions=("like", "follow", "comment"))
    game = SimpleNamespace(scroll=AsyncMock(), tap=AsyncMock())
    monkeypatch.setattr(social, "own_comment", AsyncMock(side_effect=[False, True]))
    await social.reconcile_social(game, journal, "3", "自己")
    game.tap.assert_not_awaited()
    assert not journal.data["unverified_social"] and journal.counts["comment"] == 4
    assert all(journal.needs_social(k) for k in ("like", "follow", "comment"))
    journal.data["posts"]["4"] = {"like":"confirmed", "follow":"already", "comment":"confirmed"}
    assert not journal.social_complete and journal.needs_social("follow")
    assert not journal.needs_social("like") and not journal.needs_social("comment")
    monkeypatch.setattr(social, "follow_state", AsyncMock(side_effect=["available", "already"]))
    game.wait_text = AsyncMock(return_value=SimpleNamespace(x=.92, y=.16))
    await social.interact(game, journal, "5", "自己")
    assert journal.social_complete
    assert journal.counts["follow"] == journal.counts["like"] == journal.counts["comment"] == 5
    game.tap.assert_awaited_once_with(.92, .16)

@pytest.mark.parametrize("visible_after_scroll", [True, False])
async def test_submitted_comment_below_fold_is_checked_without_resubmission(monkeypatch, visible_after_scroll):
    from cloud_nte.game.modules.bagel import bagel_social as social

    ctx = SimpleNamespace(account_state={}, persist_state=AsyncMock(), log=Mock())
    journal = BagelJournal(ctx, actions=("like", "follow", "comment"))
    journal.data["posts"]["123"] = {"like": "confirmed", "follow": "confirmed"}
    game = SimpleNamespace(
        find=AsyncMock(return_value=None), scroll=AsyncMock(), tap=AsyncMock(),
        wait_text=AsyncMock(return_value=SimpleNamespace(x=.92, y=.89)), ctx=ctx,
    )

    async def read_comment(*args, **kwargs):
        return visible_after_scroll and game.scroll.await_count > 0

    monkeypatch.setattr(social, "own_comment", read_comment)
    monkeypatch.setattr(social, "input_text", AsyncMock())
    monkeypatch.setattr(social, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    await social.interact(game, journal, "123", "Ethan")
    game.tap.assert_awaited_once()
    assert journal.data["pending"] is None
    assert journal.counts["comment"] == int(visible_after_scroll)
    assert ("123" in journal.data["unverified_social"]) != visible_after_scroll


def test_feed_scroll_requires_visual_progress_despite_replaced_ocr_labels():
    from cloud_nte.game.modules.bagel.bagel_social import FeedCard, advanced

    before = [FeedCard("早上好", "甲", .3, .4)]
    after = [FeedCard("早上奸", "", .3, .41), FeedCard("风景", "乙", .5, .8)]
    bitmap = np.random.default_rng(6).integers(0, 255, (240, 320), dtype=np.uint8)
    changed = bitmap[:160].copy()
    changed[:10, :70] = 0
    assert not advanced(before, after, bitmap[:160], changed)
    assert not advanced(before, after, bitmap[60:220], bitmap[:160])
    assert advanced(before, after, bitmap[:160], bitmap[60:220])


def test_numeric_title_is_distinct_from_like_counter_and_clipped_byline():
    from cloud_nte.game.modules.bagel.bagel_social import FeedCard, feed_cards

    def hit(text, x, y):
        return SimpleNamespace(text=text, x=x, y=y, width=.05, height=.027, score=.96)

    cards = feed_cards([hit("1234", .205, .4), hit("作者甲", .21, .44), hit("88", .34, .44)])
    assert cards == [FeedCard("1234", "作者甲", .205, .4)]
    assert cards[0].same_post(FeedCard("作者甲", "", .208, .30))
    assert not cards[0].same_post(FeedCard("1234", "作者乙", .205, .31))


async def test_duplicated_detail_after_a_changed_label_is_not_visited_twice(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_social as social

    rows = [SimpleNamespace(text=title, x=x, y=.45, height=.03, score=.98)
            for title, x in [("日出", .25), ("晨光", .46), ("夕阳", .66)]]
    game = SimpleNamespace(wait_text=AsyncMock(), texts=AsyncMock(return_value=rows),
                           tap=AsyncMock(), find=AsyncMock(return_value=True), press=AsyncMock())
    monkeypatch.setattr(social, "detail", AsyncMock(side_effect=[
        ("1", "甲", "日出"), ("1", "甲", "日出"), ("2", "甲", "夕阳")
    ]))
    visit = AsyncMock(side_effect=[False, True])
    assert not await social.walk_posts(game, "最新", social.SORT, (.165, .28, .827, .69),
                                       pages=1, visit=visit)
    assert [call.args[0][0] for call in visit.await_args_list] == ["1", "2"]


async def test_unreadable_like_skips_post_without_submission(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_social

    monkeypatch.setattr(bagel_social, "heart_state", lambda _: None)
    journal = SimpleNamespace(data={"posts": {}, "pending": None}, needs_social=lambda kind: kind == "like")
    game = SimpleNamespace(frame=AsyncMock(), tap=AsyncMock())
    await bagel_social.interact(game, journal, "42", "作者")
    assert journal.data["pending"] is None and not journal.data["posts"]["42"]
    game.tap.assert_not_awaited()


async def test_live_publication_uses_increment_without_profile_ocr(monkeypatch):
    journal = BagelJournal(SimpleNamespace(account_state={}, persist_state=AsyncMock()))
    await journal.begin("publish", slot=2, title="测试", before=2)
    game = SimpleNamespace(press=AsyncMock(), wait_text=AsyncMock())
    monkeypatch.setattr(module, "open_compose", AsyncMock(return_value=3))
    monkeypatch.setattr(module, "my_profile", AsyncMock())
    await module.verify_publication(game, journal, just_submitted=True)
    assert journal.data["published"] == [2]
    module.my_profile.assert_not_awaited()


async def test_fifth_comment_reserved_checks_liked_post_without_latest_scroll(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_social as social

    journal = BagelJournal(SimpleNamespace(account_state={}, persist_state=AsyncMock()),
                           actions=("like", "follow", "comment"))
    journal.data["posts"] = {str(i): dict.fromkeys(("like", "follow", "comment"), "confirmed") for i in range(4)}
    journal.data["posts"]["5"] = dict(like="confirmed", follow="confirmed")
    await journal.begin("comment", post="5", text="好看")
    await journal.defer_social()
    monkeypatch.setattr(social, "resume_liked_post", AsyncMock())
    monkeypatch.setattr(social, "open_latest", AsyncMock())
    with pytest.raises(TaskError, match="待确认"):
        await social.browse(SimpleNamespace(), journal, "自己")
    social.resume_liked_post.assert_awaited_once()
    social.open_latest.assert_not_awaited()
    assert journal.social_reserved and not journal.social_complete and journal.counts["comment"] == 4


async def test_full_external_quota_does_not_replay_social_actions(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_social

    ctx = SimpleNamespace(account_state={}, persist_state=AsyncMock())
    journal = BagelJournal(ctx)
    journal.data["photos"] = [{"index": 0, "stamp": "aa"}]
    await journal.save()
    game = SimpleNamespace(ctx=ctx, wait_text=AsyncMock(), press=AsyncMock(), ensure_map=AsyncMock(),
                           browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())))
    monkeypatch.setattr(module, "enter_feed", AsyncMock())
    monkeypatch.setattr(module, "open_compose", AsyncMock(return_value=5))
    monkeypatch.setattr(bagel_social, "browse", AsyncMock())
    result = await bagel(game)
    assert result.status == "partial" and result.details["observed_publish_quota"] == 5
    assert "已发帖 5/5" in result.message and "发帖 0/5" not in result.message
    assert result.details["this_run"]["published"] == 0
    bagel_social.browse.assert_not_awaited()


@pytest.mark.parametrize("scale", [1, 2 / 3, .5])
@pytest.mark.parametrize("selected", [False, True, None])
def test_star_requires_correct_silhouette_and_fill(scale, selected):
    from cloud_nte.game.modules.bagel.bagel_social import star_state

    image = np.zeros((1080, 1920, 3), np.uint8)
    angles = np.pi * np.arange(10) / 5 - np.pi / 2
    radius = np.array([15, 8] * 5)
    points = np.column_stack((1159 + radius * np.cos(angles), 918 + radius * np.sin(angles)))
    points = np.rint(points).astype(np.int32)
    if selected is True:
        cv2.fillPoly(image, [points], (75, 200, 250))
    elif selected is False:
        cv2.polylines(image, [points], True, (245, 245, 245), 2)
    else:
        cv2.rectangle(image, (1144, 903), (1174, 933), (255, 255, 255), 2)
    pixels = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    assert star_state(pixels) == {True: "already", False: "available", None: None}[selected]


async def test_default_social_only_taps_unselected_heart_and_star(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_social as social

    ctx = SimpleNamespace(account_state={}, persist_state=AsyncMock())
    journal = BagelJournal(ctx)
    game = SimpleNamespace(frame=AsyncMock(), tap=AsyncMock())
    monkeypatch.setattr(social, "heart_state", Mock(side_effect=["available", "already"]))
    monkeypatch.setattr(social, "favorite_state", AsyncMock(side_effect=["available", "already"]))
    monkeypatch.setattr(social, "follow_state", AsyncMock())
    monkeypatch.setattr(social, "input_text", AsyncMock())
    for _ in range(2):
        await social.interact(game, journal, "42", "本人")
    assert [c.args for c in game.tap.await_args_list] == [(.533, .849), social.FAVORITE_BUTTON]
    assert journal.data["posts"]["42"] == {"like": "confirmed", "favorite": "confirmed"}
    social.follow_state.assert_not_awaited()
    social.input_text.assert_not_awaited()


async def test_preexisting_star_does_not_count_or_toggle(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_social as social

    journal = BagelJournal(SimpleNamespace(account_state={}, persist_state=AsyncMock()), actions=("favorite",))
    game = SimpleNamespace(tap=AsyncMock())
    monkeypatch.setattr(social, "favorite_state", AsyncMock(side_effect=["already", None]))
    for number in ("42", "43"):
        await social.interact(game, journal, number, "本人")
    assert journal.counts["favorite"] == 0
    game.tap.assert_not_awaited()


async def test_disabled_unverified_comment_preserved_without_replay(monkeypatch):
    from cloud_nte.game.modules.bagel import bagel_social as social
    from cloud_nte.game.modules.bagel.bagel_progress import configured_actions
    from cloud_nte.planning.routine import BagelConfig

    ctx = SimpleNamespace(account_state={}, persist_state=AsyncMock())
    journal = BagelJournal(ctx, actions=("comment",))
    await journal.begin("comment", post="42", text="你好")
    actions = configured_actions(BagelConfig(like=False, favorite=False))
    assert actions == ()
    journal = BagelJournal(ctx, actions=actions)
    assert not journal.complete
    journal.data.update(photos=[{}] * 5, published=list(range(5)))
    assert journal.complete and not journal.needs_social("comment")
    await journal.defer_social()
    game = SimpleNamespace(click_text=AsyncMock(), tap=AsyncMock())
    await social.resume_liked_post(game, journal, "本人")
    game.click_text.assert_not_awaited()
    game.tap.assert_not_awaited()
    resumed = BagelJournal(ctx, actions=("comment",))
    assert not resumed.complete and resumed.active_intents["42"]["text"] == "你好"
