"""Regression and safety tests for low-CPU auction OCR, keypad, and transition optimizations."""

import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.account_guard import account_in_use
from cloud_nte.game.common.visual import GameFrame, TextHit, VisualGame, load_template
from cloud_nte.game.modules.auction import session as session_mod
from cloud_nte.game.modules.auction import task, templates
from cloud_nte.game.modules.auction.config import AuctionConfig
from cloud_nte.game.modules.auction.controls import Controls
from cloud_nte.game.modules.auction.vision import Sample, Screen
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import Vision

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")


def _live_frame(vf=1, ts=10.0, fill=30, width=1920, height=1080):
    pixels = np.full((height, width, 3), fill, dtype=np.uint8)
    frame = GameFrame(pixels, f"f-{vf}-{ts}".encode(), width, height, ts, video_frames=vf)
    frame._immutable_pixels = True
    return frame


def test_vision_text_strip_uses_native_max_scale_and_restores_detector(tmp_path):
    vision = Vision(tmp_path, profile="low_cpu")
    seen = []

    class FakeDet:
        limit_side_len = 512
        limit_type = "min"

    class FakeOCR:
        text_det = FakeDet()

        def __call__(self, img):
            seen.append((img.shape[:2], self.text_det.limit_side_len, self.text_det.limit_type))
            if img[0, 0, 0] == 99:
                raise RuntimeError("boom")
            return SimpleNamespace(
                txts=["测试"],
                boxes=np.array([[[10, 10], [50, 10], [50, 30], [10, 30]]]),
                scores=[0.98],
            )

    vision._ocr = FakeOCR()
    strip = np.zeros((175, 960, 3), dtype=np.uint8)
    res = vision.text_strip(strip)
    assert res["texts"] == ["测试"]
    assert seen == [((175, 960), 960, "max")]
    assert vision._ocr.text_det.limit_side_len == 512
    assert vision._ocr.text_det.limit_type == "min"

    # Regular text() has its own cache and caps narrow-strip upscaling at 1920px long edge.
    res2 = vision.text(strip)
    assert res2["cache_hit"] is False
    assert seen[-1] == ((175, 960), 350, "min")

    # Detector settings must also be restored if OCR raises.
    bad = np.full((175, 960, 3), 99, dtype=np.uint8)
    with pytest.raises(RuntimeError, match="boom"):
        vision.text_strip(bad)
    assert vision._ocr.text_det.limit_side_len == 512
    assert vision._ocr.text_det.limit_type == "min"


def test_notice_lines_uses_text_strip_for_real_vision(tmp_path):
    vision = Vision(tmp_path, profile="low_cpu")
    called = []

    def fake_strip(img, roi=None):
        called.append(img.shape)
        return {"texts": ["提示"], "boxes": [[[10, 10], [40, 10], [40, 30], [10, 30]]], "scores": [0.99]}

    vision.text_strip = fake_strip
    frame = _live_frame()
    hits = task.notice_lines(frame, vision)
    assert called == [(175, 960, 3)]
    assert len(hits) == 1 and hits[0].text == "提示"


async def test_check_notice_anchor_skips_unchanged_and_rechecks_on_change_or_ttl(monkeypatch):
    calls = 0
    response = []

    def fake_notice(frame, vision):
        nonlocal calls
        calls += 1
        return list(response)

    monkeypatch.setattr(task, "notice_lines", fake_notice)
    game = SimpleNamespace(vision=Mock(), browser=SimpleNamespace(input=AsyncMock()))

    f1 = _live_frame(vf=10, ts=100.0)
    assert await task.check_notice(game, f1, None) is True
    assert calls == 1

    # Advancing frame within TTL and identical NOTICE_REGION reuses anchor without OCR.
    f2 = _live_frame(vf=11, ts=102.0)
    assert await task.check_notice(game, f2, None) is True
    assert calls == 1

    # A popup changing pixels in NOTICE_REGION immediately forces a fresh OCR check.
    f3 = _live_frame(vf=12, ts=103.0)
    f3.pixels[500:540, 700:1200] = 240
    response = [TextHit("确认购买", 0.99, 0.5, 0.5, 0.1, 0.04)]
    assert await task.check_notice(game, f3, None) is False
    assert calls == 2
    assert game._notice_clean_frame is None

    # After an unclean read, the next frame must run OCR again even if pixels match f1.
    response = []
    f4 = _live_frame(vf=13, ts=104.0)
    assert await task.check_notice(game, f4, None) is True
    assert calls == 3

    # Anchor expires strictly after TTL (no chaining).
    f5 = _live_frame(vf=14, ts=104.0 + task.NOTICE_ANCHOR_TTL + 0.1)
    assert await task.check_notice(game, f5, None) is True
    assert calls == 4

    # Forced logout still raises immediately when NOTICE_REGION changes.
    f6 = _live_frame(vf=15, ts=104.0 + task.NOTICE_ANCHOR_TTL + 1.0)
    f6.pixels[500:540, 700:1200] = 245
    response = [TextHit("账号已在其他设备登录，此客户端被强制下线", 0.99, 0.5, 0.5, 0.4, 0.04)]
    with pytest.raises(TaskError) as exc:
        await task.check_notice(game, f6, None)
    assert exc.value.code == "account_in_use"
    game.browser.input.release.assert_awaited_once()


def test_static_label_reuse_only_applies_to_unchanged_static_headers():
    prev = _live_frame(vf=1, ts=1.0)
    curr = _live_frame(vf=2, ts=1.4)

    def box_hit(box, text):
        x, y, r, b = box
        return TextHit(text, 0.99, (x + r) / 1920, (y + b) / 1080, (r - x) / 960, (b - y) / 540)

    # Include both static labels and dynamic headers in prior hits.
    prev_hits = [
        box_hit(templates.BOARD_HEADER[0], "00:38"),
        box_hit(templates.BOARD_HEADER[1], "我的资产"),
        box_hit(templates.BOARD_HEADER[2], "10,000,000"),
        box_hit(templates.BOARD_HEADER[3], "竞拍第1回合"),
        box_hit(templates.BOARD_HEADER[4], "当前估价:"),
        box_hit(templates.BOARD_HEADER[5], "123,456"),
    ]
    curr._prior_cropped = (prev, prev_hits)

    vision = Mock()
    vision.text_line.side_effect = [
        ("00:37", 0.99),       # clock (dynamic - must read)
        ("10,000,000", 0.99),  # wallet (dynamic - must read)
        ("竞拍第1回合", 0.99),  # round (dynamic - must read)
        ("123,456", 0.99),     # estimate (dynamic - must read)
    ]
    hits = templates.fixed_lines(curr, vision, (), templates.BOARD_HEADER)
    assert [h.text for h in hits] == ["00:37", "我的资产", "10,000,000", "竞拍第1回合", "当前估价:", "123,456"]
    assert vision.text_line.call_count == 4  # 2 static labels reused, all 4 dynamic lines read

    # Mutating a static label region forces fresh OCR for that box.
    x, y, r, b = templates.BOARD_HEADER[1]
    curr.pixels[y * 2 : b * 2, x * 2 : r * 2] = 250
    vision.text_line.reset_mock()
    vision.text_line.side_effect = [
        ("00:37", 0.99),
        ("我的资产", 0.99),
        ("10,000,000", 0.99),
        ("竞拍第1回合", 0.99),
        ("123,456", 0.99),
    ]
    hits2 = templates.fixed_lines(curr, vision, (), templates.BOARD_HEADER)
    assert len(hits2) == 6
    assert vision.text_line.call_count == 5


def test_dimmed_keypad_estimate_skips_extra_zoom_retries():
    frame = _live_frame()
    vision = Mock()
    vision.text_line.side_effect = [
        ("00:35", 0.99),
        ("我的资产", 0.99),
        ("10,000,000", 0.99),
        ("竞拍第1回合", 0.99),
        ("当前估价:", 0.95),
        ("14,217", 0.85),  # dimmed below MONEY_SCORE (0.88) on keypad overlay
        ("请输入你愿意出的价格", 0.99),
        ("430,000", 0.99),
    ]
    hits = templates.fixed_lines(frame, vision, (), templates.KEYPAD_LINES)
    assert len(hits) == 8
    # Exactly 8 reads (no extra zoom/canonical retries on the optional dimmed estimate).
    assert vision.text_line.call_count == 8


async def test_controls_tap_skips_double_checkpoint_and_uses_fast_digit_timing(monkeypatch):
    monkeypatch.setattr("cloud_nte.game.modules.auction.controls.asyncio.sleep", AsyncMock())
    game = object.__new__(VisualGame)
    game.checkpoint = AsyncMock()
    game.last_video = (1.0, 50)
    game.tap = AsyncMock()
    controls = Controls(game)
    controls.last_sample = Sample(49, time.monotonic(), "d", [])

    await controls.tap(0.24, 0.535, digit=True, settle=0.1)
    game.tap.assert_awaited_once_with(
        0.24, 0.535, settle=0, hover_settle=0.12, press_ms=90, focus_game=False, checked=True
    )
    game.checkpoint.assert_awaited_once()

    game.tap.reset_mock()
    game.checkpoint.reset_mock()
    game.last_video = (1.1, 51)
    await controls.tap(0.68, 0.88, deliberate=True, settle=0.35)
    game.tap.assert_awaited_once_with(
        0.68, 0.88, settle=0, hover_settle=0.32, press_ms=160, checked=True
    )
    game.checkpoint.assert_awaited_once()

    # 700 ms fits the default tap but not the fixed-price hover, hold and margin.
    game.tap.reset_mock()
    game.last_video = (1.2, 52)
    with pytest.raises(TaskError):
        await controls.tap(
            0.68, 0.88, deliberate=True, hover=0.48, press_ms=220, deadline=time.monotonic() + 0.7
        )
    game.tap.assert_not_awaited()


@pytest.mark.parametrize(
    "plan", [AuctionConfig(mode="red"), AuctionConfig(mode="dividend", dividend_bid=10_000)]
)
async def test_opening_and_post_reveal_probes_exit_immediately_on_controls_or_alerts(
    tmp_path, monkeypatch, plan
):
    monkeypatch.setattr(session_mod.asyncio, "sleep", AsyncMock())
    ctx = SimpleNamespace(
        expected_uid="u", artifact_dir=tmp_path / "artifacts", run_id="r", emit=Mock()
    )
    vision = Vision(tmp_path, profile="low_cpu")
    frames = [_live_frame(vf=i, ts=100.0 + i * 0.4) for i in range(1, 6)]
    game = SimpleNamespace(
        ctx=ctx,
        vision=vision,
        frame=AsyncMock(side_effect=frames),
        texts=AsyncMock(),
    )
    sess = session_mod.AuctionSession(game, plan)

    # Opening probe exits as soon as board controls become visible without full OCR.
    monkeypatch.setattr(session_mod, "board_controls_visible", lambda f: f.video_frames == 3)
    monkeypatch.setattr(session_mod, "check_notice", AsyncMock(return_value=True))
    await sess._probe_opening_board()
    assert game.frame.await_count == 3
    game.texts.assert_not_awaited()

    # Post-reveal probe returns "board" immediately when next round controls appear.
    game.frame = AsyncMock(side_effect=frames[:3])
    monkeypatch.setattr(session_mod, "board_controls_visible", lambda f: f.video_frames == 2)
    monkeypatch.setattr(session_mod, "skip_animation_visible", lambda f: False)
    assert await sess._probe_post_reveal(1) == "board"
    assert game.frame.await_count == 2
    game.texts.assert_not_awaited()

    # Post-reveal probe returns "reveal" immediately when settlement skip appears.
    game.frame = AsyncMock(side_effect=frames[:3])
    monkeypatch.setattr(session_mod, "board_controls_visible", lambda f: False)
    monkeypatch.setattr(session_mod, "skip_animation_visible", lambda f: f.video_frames == 2)
    assert await sess._probe_post_reveal(2) == "reveal"
    assert game.frame.await_count == 2
    game.texts.assert_not_awaited()


@pytest.mark.parametrize("limit,expected", [(2.5, None), (9.5, "reveal")])
async def test_settling_probe_ignores_lingering_bid_controls_and_never_taps(
    tmp_path, monkeypatch, limit, expected
):
    now = 0.0

    async def advance(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(session_mod, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(session_mod.asyncio, "sleep", advance)
    monkeypatch.setattr(session_mod, "board_controls_visible", lambda frame: True)
    monkeypatch.setattr(session_mod, "skip_animation_visible", lambda frame: now >= 8.5)
    monkeypatch.setattr(session_mod, "check_notice", AsyncMock(return_value=True))
    ctx = SimpleNamespace(expected_uid="u", artifact_dir=tmp_path, run_id="r", emit=Mock())
    game = SimpleNamespace(
        ctx=ctx,
        vision=Vision(tmp_path),
        frame=AsyncMock(side_effect=lambda **kw: _live_frame(vf=1 + int(10 * now), ts=now)),
        tap=AsyncMock(),
    )
    sess = session_mod.AuctionSession(game, AuctionConfig(mode="red"))
    assert await sess._probe_post_reveal(limit=limit) == expected
    assert (8.5 <= now < limit) if expected else (limit <= now < limit + 0.36)
    game.tap.assert_not_awaited()


@pytest.mark.parametrize(
    "case,probes",
    [
        ("changed", 2),
        ("stuck", 10),
        ("notice", 1),
        ("missing", 1),
        ("interrupted", 1),
        ("rollback", 1),
        ("pre_match", 0),
        ("no_percent", 0),
        ("mismatch", 2),
    ],
)
async def test_return_loading_only_waits_and_requires_a_new_balanced_hall(
    tmp_path, monkeypatch, case, probes
):
    monkeypatch.setattr(session_mod.asyncio, "sleep", AsyncMock())
    notice = AsyncMock(return_value=case != "notice")
    monkeypatch.setattr(session_mod, "check_notice", notice)
    ctx = SimpleNamespace(expected_uid="u", artifact_dir=tmp_path, run_id="r", emit=Mock())
    initial = _live_frame(vf=12, width=960, height=540)
    changed = _live_frame(vf=13, width=960, height=540, fill=165)
    frames = [initial, changed]
    if case == "stuck":
        frames = [initial] * 10
    if case == "rollback":
        frames = [_live_frame(vf=11)]
    if case == "missing":
        frames = [_live_frame(vf=None)]
    if case == "interrupted":
        frames = [_live_frame(vf=12)]
        frames[0].after_interruption = True
    game = SimpleNamespace(
        ctx=ctx,
        current=initial,
        vision=Vision(tmp_path),
        frame=AsyncMock(side_effect=frames),
        tap=AsyncMock(),
    )
    sess = session_mod.AuctionSession(game, AuctionConfig(mode="red"))
    mark = TextHit("105s" if case == "no_percent" else "100%", 0.98, 0.94, 0.93, 0.05, 0.03)
    pair = [Sample(i, i, str(i), [mark]) for i in (11, 12)]
    hall = Screen("lobby", "", assets=1_200_000 + (case == "mismatch"), venue=sess.venue)
    sess.read = AsyncMock(side_effect=[(Screen("unknown", ""), pair), (hall, [])])
    visit = sess.lobby(
        venue=sess.venue, assets=1_200_000, attempts=2, after_exit=case != "pre_match"
    )
    if case in {"rollback", "mismatch"}:
        with pytest.raises(TaskError, match="计数倒退|未核对会场和资产"):
            await visit
    else:
        assert await visit == (hall, [])
    assert game.frame.await_count == probes
    assert sess.read.await_count == (1 if case == "rollback" else 2)
    game.tap.assert_not_awaited()


@pytest.mark.parametrize(
    "case", ["loading", "full", "timer", "weak", "notice", "reset", "rollback"]
)
async def test_exit_footer_is_a_passive_hint_never_a_lobby_read(tmp_path, monkeypatch, case):
    monkeypatch.setattr(session_mod.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(session_mod, "check_notice", AsyncMock(return_value=case != "notice"))
    label = {"timer": "105s", "full": "100%"}.get(case, "0%")
    score = 0.84 if case == "weak" else 0.99
    ctx = SimpleNamespace(expected_uid="u", artifact_dir=tmp_path, run_id="r", emit=Mock())
    scale = 1 if case == "full" else 2
    frame = _live_frame(
        vf=7 if case == "rollback" else 10, width=960 * scale, height=540 * scale, fill=0
    )
    frame.pixels[489 * scale : 515 * scale, 874 * scale : 929 * scale] = 255
    frame.after_interruption = case == "reset"
    game = SimpleNamespace(
        ctx=ctx, vision=Vision(tmp_path), frame=AsyncMock(return_value=frame), tap=AsyncMock()
    )
    reader = Mock(return_value=(label, score))
    monkeypatch.setattr(game.vision, "text_line", reader)
    active = session_mod.AuctionSession(game, AuctionConfig(mode="red"))
    active.controls.last_input = 8
    hall = Screen("lobby", "", assets=1_200_000, venue=active.venue)
    active.read = AsyncMock(return_value=(hall, []))
    active._wait_return_loading = AsyncMock()
    result = active.lobby(
        venue=active.venue, assets=hall.assets, after_exit=True, exit_card=Screen("settlement", "")
    )
    if case == "rollback":
        with pytest.raises(TaskError, match="计数倒退"):
            await result
    else:
        assert await result == (hall, [])
        active.read.assert_awaited_once()
    if case in {"reset", "rollback"}:
        reader.assert_not_called()
    else:
        reader.assert_called_once()
        strip = reader.call_args.args[0]
        assert strip.shape[:2] == (26, 55) and np.all(strip == 255)
    if case in {"loading", "full"}:
        active._wait_return_loading.assert_awaited_once_with(early=True)
    else:
        active._wait_return_loading.assert_not_awaited()
    game.tap.assert_not_awaited()


async def test_spectator_polls_slow_only_on_a_verified_live_board(tmp_path, monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr(session_mod.asyncio, "sleep", sleep)
    ctx = SimpleNamespace(expected_uid="u", artifact_dir=tmp_path, run_id="r", emit=Mock())
    game = SimpleNamespace(ctx=ctx, tap=AsyncMock())
    sess = session_mod.AuctionSession(game, AuctionConfig(mode="dividend", dividend_bid=10_000))
    sess.read = AsyncMock(
        side_effect=[
            (Screen("bidding", "", seconds=46), []),
            (Screen("waiting", "", seconds=29), []),
            (Screen("waiting", "", seconds=5), []),
            (Screen("unknown", ""), []),
            (Screen("blocked", "网络异常"), []),
        ]
    )
    with pytest.raises(TaskError, match="未读到本局结算"):
        await sess.settle(Screen("lobby", "", assets=8_243_160))
    assert [call.args[0] for call in sleep.await_args_list] == [3, 3, 0.75, 0.75]
    game.tap.assert_not_awaited()


def test_real_low_cpu_notice_strip_detects_forced_logout():
    runtime = Path(".runtime")
    if not (runtime / "ocr-config.yaml").is_file():
        pytest.skip("OCR runtime not prepared")
    from PIL import Image, ImageDraw, ImageFont

    font_path = next(
        (
            p
            for p in (
                "/System/Library/Fonts/STHeiti Medium.ttc",
                "/System/Library/Fonts/Hiragino Sans GB.ttc",
                "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            )
            if Path(p).exists()
        ),
        None,
    )
    if not font_path:
        pytest.skip("No CJK system font available for synthetic notice test")
    pil = Image.new("RGB", (1920, 1080), (24, 24, 30))
    draw = ImageDraw.Draw(pil)
    draw.rectangle([500, 320, 1420, 760], fill=(245, 245, 248))
    draw.text(
        (620, 505),
        "账号已在其他设备登录，此客户端被强制下线",
        fill=(30, 30, 35),
        font=ImageFont.truetype(font_path, 28),
    )
    img = cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)
    frame = GameFrame(img, b"logout", 1920, 1080, 1.0, video_frames=1)
    vision = Vision(runtime, profile="low_cpu")
    hits = task.notice_lines(frame, vision)
    assert account_in_use(hits)


async def test_high_bid_warning_rereads_moving_confirm_button_before_booking(tmp_path, monkeypatch):
    monkeypatch.setattr(session_mod.asyncio, "sleep", AsyncMock())
    ctx = SimpleNamespace(
        expected_uid="u", artifact_dir=tmp_path / "artifacts", run_id="r", emit=Mock()
    )
    game = SimpleNamespace(ctx=ctx, tap=AsyncMock(), checkpoint=AsyncMock(), last_video=(1.0, 10))
    sess = session_mod.AuctionSession(game, AuctionConfig(mode="red"))
    sess.book = Mock()
    sess.log.index = 6
    sess.log.rounds[3] = {"round_no": 3, "planned": 2_155_952, "ceiling": 2_155_952}
    sess.pending = 2_155_952
    sess.controls.button = AsyncMock()

    now = time.monotonic()

    def warn_hits(confirm_y):
        return [
            TextHit("提示", 0.99, 0.50, 0.34, 0.04, 0.04),
            TextHit("检测到当前出价2,155,952疑似异常过高，是否确认出价？", 0.96, 0.50, 0.50, 0.41, 0.03),
            TextHit("取消", 0.99, 0.396, confirm_y, 0.033, 0.034),
            TextHit("确认", 0.99, 0.604, confirm_y, 0.033, 0.035),
        ]

    moving_pair = [
        Sample(11, now - 1.0, "m1", warn_hits(0.642), numbers={"warning": 2_155_952}, warning_button=True),
        Sample(12, now - 0.65, "m2", warn_hits(0.659), numbers={"warning": 2_155_952}, warning_button=True),
    ]
    settled_pair = [
        Sample(13, now - 0.35, "s1", warn_hits(0.659), numbers={"warning": 2_155_952}, warning_button=True),
        Sample(14, now - 0.01, "s2", warn_hits(0.659), numbers={"warning": 2_155_952}, warning_button=True),
    ]
    revealed = Screen(
        "revealed",
        "",
        round_no=3,
        seat_no=2,
        assets=13_300_000,
        seconds=20,
        displayed_bid=2_155_952,
    )
    settlement = Screen("settlement", "", assets=11_144_048, sale_price=2_155_952, actual_value=2_300_000)
    warn_screen = Screen("bid_warning", "", entered=2_155_952)

    sess.read = AsyncMock(
        side_effect=[
            (warn_screen, moving_pair),
            (warn_screen, settled_pair),
            (revealed, settled_pair),
            (settlement, settled_pair),
        ]
    )
    board = Screen(
        "bidding",
        "",
        round_no=3,
        seat_no=2,
        assets=13_300_000,
        seconds=32,
        field="标准对局",
        lot="保险箱",
        estimate=1_130_564,
    )
    bid = {"round_no": 3, "estimate": 1_130_564, "bid": 2_155_952, "verified": False}
    result = await sess.next_board(board, bid, now + 26)
    assert result is None
    assert bid["verified"] is True
    # Only booked and clicked ONCE, on the settled pair, never on the moving pair.
    sess.book.action.assert_called_once_with(6, "high_bid_3", 13_300_000, 2_155_952)
    sess.controls.button.assert_awaited_once()
    assert sess.controls.button.await_args.args[0] is settled_pair


async def test_read_history_retries_transient_unknown_without_reclicking(monkeypatch):
    from cloud_nte.game.modules.auction import history as history_mod
    from cloud_nte.game.modules.auction.vision import Screen

    monkeypatch.setattr(history_mod.asyncio, "sleep", AsyncMock())
    now = time.monotonic()
    lobby_hits = [TextHit("我的信息", 0.99, 0.48, 0.06, 0.06, 0.03)]
    profile_hits = [TextHit("竞拍历史", 0.99, 0.87, 0.88, 0.08, 0.04)]
    lobby = Screen("lobby", "", venue="真珠场", assets=12_145_224)
    profile = Screen("profile", "", assets=12_145_224)
    lobby_pair = [Sample(1, now - 0.3, "l1", lobby_hits), Sample(2, now, "l2", lobby_hits)]
    profile_pair = [Sample(3, now - 0.3, "p1", profile_hits), Sample(4, now, "p2", profile_hits)]

    monkeypatch.setattr(
        history_mod,
        "read_pair",
        AsyncMock(
            side_effect=[
                (profile, profile_pair, None),
                (profile, profile_pair, None),
                (lobby, lobby_pair, None),
            ]
        ),
    )
    obs = AsyncMock(
        side_effect=[
            {"observation": {"phase": "unknown", "reason": "竞拍记录缺列、错位或金额不完整"}},
            {"observation": {"phase": "history", "records": [{"venue": "真珠场"}]}},
        ]
    )
    monkeypatch.setattr(history_mod, "observe", obs)
    game = SimpleNamespace(tap=AsyncMock(), press=AsyncMock())

    result = await history_mod.read_history(game, confirmed=(lobby, lobby_pair))
    assert result["lobby_restored"] is True
    assert result["assets"] == 12_145_224
    assert obs.await_count == 2
    assert game.tap.await_count == 2  # 我的信息 + 竞拍历史 once each, never reclicked


def test_history_numbers_recovers_dropped_red_zero_only_on_lost_row():
    tile = load_template(Path(__file__).parent / "fixtures/auction/history-income-zero-live.png")
    f = _live_frame(width=960, height=540)
    f.pixels[236:254, 777:859] = cv2.resize(tile, (82, 18), interpolation=cv2.INTER_AREA)

    lost_hits = [
        TextHit("竞拍失败", 0.99, 432 / 960, 239 / 540, 0.08, 0.04),
        TextHit("最高出价", 0.99, 714 / 960, 227 / 540, 0.08, 0.03),
        TextHit("收益", 0.99, 818 / 960, 227 / 540, 0.04, 0.03),
    ]
    fixed = templates.history_numbers(f, Mock(), lost_hits)
    assert any(h.text == "0" and h.score >= 0.94 for h in fixed)

    # Must never synthesize '0' on an aborted ('退出竞拍') row.
    aborted_hits = [
        TextHit("退出竞拍", 0.99, 432 / 960, 239 / 540, 0.08, 0.04),
        *lost_hits[1:],
    ]
    assert templates.history_numbers(f, Mock(), aborted_hits) == aborted_hits


