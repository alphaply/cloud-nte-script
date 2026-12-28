"""Play city volleyball through observed menus and OK-NTE's match controls."""

import asyncio
import re
import time
from dataclasses import dataclass

from cloud_nte.game.combat.combat_capture import VideoTileSource
from cloud_nte.game.common.exit_dialog import ExitDialog
from cloud_nte.game.common.results import complete
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.daily.leisure import open_leisure
from cloud_nte.game.modules.daily.tycoon import observe_incentive
from cloud_nte.game.modules.volleyball.roster import (
    DEFAULT_NAMES,
    DEFAULT_PLAYERS,
    locate_pair,
    observe_players,
    roster_path,
)
from cloud_nte.game.modules.volleyball.talent import upgrade_weekly_talents
from cloud_nte.game.modules.volleyball.vision import (
    VOLLEYBALL_TILES,
    RallyHudState,
    color_ratio,
    court_camera,
    markers,
    near_server_has_ball,
    read_rally_hud_from_frame,
    read_rally_hud_from_tiles,
    settlement_won,
)
from cloud_nte.runtime.browser import TaskError

TITLE = (0, 0, 0.36, 0.16)
CARDS = (0.08, 0.42, 0.86, 0.37)
PROMPTS = (0.54, 0.42, 0.30, 0.25)
WEEK_FINISHED = ["本周赛事已结束", "本周联赛已完成", "本周联赛已结束", "本周赛程已结束"]
WEEK_PLACEMENTS = {
    "获得冠军": "champion", "冠军": "champion", "获得亚军": "runner_up", "亚军": "runner_up",
    "止步四强": "top_four", "止步八强": "top_eight", "止步小组赛": "group_exit",
}
WEEK_CARD_STATUS = (0.43, 0.622, 0.225, 0.084)
WEEK_STAGE_HEADER = (0.20, 0.02, 0.60, 0.14)
WEEK_STAGE_BUTTON = (0.36, 0.84, 0.28, 0.10)
WEEK_STAGE_NAMES = ["小组赛排名", "冠军赛", "四分之一决赛", "半决赛", "决赛"]
WEEK_PROMOTION = (0.30, 0.26, 0.33, 0.24)
WEEK_CHAMPIONSHIP_HEADER = (0.01, 0.04, 0.19, 0.12)
WEEK_RESULT_TITLE = (0.30, 0.27, 0.30, 0.17)
WEEK_RESULT_REWARDS = (0.23, 0.52, 0.28, 0.12)
DIFFICULTIES = ("热身时间", "小展身手", "渐入佳境", "职业赛场")

# Browser timings in seconds.
SERVE_TOSS_DELAY = 2.50
SERVE_KEY_HOLD = 0.06
SERVE_SETTLE = 3.0
SERVE_MAX_ATTEMPTS = 3
SERVE_TIMEOUT = 25
SPIKE_AIRBORNE_DELAY = 0.60
PASS_INTERVAL = 0.50
MOVE_HOLD = 0.60
RECEIVE_INTERVAL = 0.12
RECEIVE_DIRECTIONS = ("a", "d", "w", "s")
RECEIVE_BURST_COUNT = 3
EXIT_CHECK_INTERVAL = 0.25
POLL_INTERVAL = 0.065
UNCHANGED_POLL_INTERVAL = 0.015


async def leave_settlement(game):
    frame = (await game.frame(fresh=True)).pixels
    if not (markers(frame, "restart") or markers(frame, "wc_next")):
        return
    leave = await game.find("离开", (0, 0.76, 0.25, 0.20))
    if leave and await game.find("球员经验", (0.63, 0.18, 0.36, 0.24)):
        await game.tap(leave.x, leave.y, settle=1.2)


async def weekly_placement(game, *, fresh=False):
    title = await game.find(list(WEEK_PLACEMENTS), WEEK_RESULT_TITLE, fresh=fresh)
    if title and await game.find(["世界积分", "周赛奖励"], WEEK_RESULT_REWARDS, contains=True):
        return title
    return None


async def close_weekly_placement(game):
    # Escape alone may leave the trophy on screen. Only try the clear area
    # below it if a newer frame confirms the same placement and rewards.
    first = None
    for attempt in range(3):
        title = await weekly_placement(game, fresh=True)
        if not title or game.current.stale:
            if first or attempt:
                return
            await asyncio.sleep(.35)
            continue
        frame = game.current
        placement = WEEK_PLACEMENTS[normalized_text(title.text)]
        if first is None:
            first = placement, frame.video_frames
            await game.tap(title.x, title.y, settle=.8)
        elif placement != first[0] or first[1] is None:
            return
        elif frame.video_frames is not None and frame.video_frames > first[1]:
            game.ctx.log("周赛名次和奖励仍可见，点击下方空白处关闭结算")
            await game.tap(.36, .82, settle=.8)
            return


async def return_from_match(game, stop_reason):
    await leave_settlement(game)
    if stop_reason == "weekly_finished":
        await close_weekly_placement(game)
    if stop_reason == "minutes":
        frame = (await game.frame(fresh=True)).pixels
        if markers(frame, "exit_1") or markers(frame, "exit_2"):
            await game.press("Escape")
            dialog = ExitDialog(match=True)
            deadline = time.monotonic() + 20.
            while time.monotonic() < deadline:
                if not await dialog.observe(game):
                    pixels = game.current.pixels
                    if markers(pixels, "restart") or markers(pixels, "wc_next"):
                        await leave_settlement(game)
                        break
                    if not (markers(pixels, "exit_1") or markers(pixels, "exit_2")):
                        if await game.map_ready():
                            return
                        if await game.find("排球之星", TITLE):
                            break
                await asyncio.sleep(.5)
            else:
                raise TaskError("volleyball_exit_unconfirmed", "未确认排球比赛已退出")
    await game.ensure_map()


async def volleyball_open(game, config=None):
    await leave_settlement(game)
    await open_leisure(game, ["排球之星", "排球联赛"])
    await game.wait_text("排球之星", TITLE, contains=True, timeout=8)
    await game.wait_text("新秀赛事", CARDS, timeout=6)
    await game.wait_text("周常联赛", CARDS, timeout=6)
    await observe_incentive(game, "volleyball_hub")
    return {"activity": "排球之星", "panel_confirmed": True}


async def enter_court(game, weekly):
    await game.click_text("周常联赛" if weekly else "新秀赛事", CARDS)
    await game.wait_text(
        "理想馆排球场" if weekly else "碧波排球场", (0.72, 0, 0.28, 0.18), timeout=10
    )
    await game.click_text("传送", (0.7, 0.82, 0.3, 0.16))
    await game.wait_text("开始比赛", PROMPTS, timeout=65)
    await game.wait_text("排球之星", PROMPTS, timeout=5)
    await game.press("f")


async def rookie_stage(game, *, professional_first=False):
    await game.wait_text("选择难度", TITLE)
    hits = await game.texts((0.04, 0.49, 0.92, 0.32))
    tiers = []
    for name in DIFFICULTIES:
        label = next((h for h in hits if h.text == name and h.score >= 0.83), None)
        if not label:
            continue
        for hit in hits:
            progress = re.search(r"当前进度[：:]?(\d+)\s*/\s*(\d+)", hit.text)
            if progress and hit.score >= 0.80 and abs(hit.x - label.x) < 0.08:
                done, total = map(int, progress.groups())
                if 0 <= done <= total and total:
                    tiers.append((name, label, done, total))
                break
    if not tiers:
        raise TaskError("volleyball_progress_unknown", "未读到排球难度和当前进度")
    name, label, done, total = next((tier for tier in tiers if tier[2] < tier[3]), tiers[-1])
    if professional_first:
        target = next((tier for tier in tiers if tier[0] == "职业赛场"), None)
        if target is None:
            raise TaskError("volleyball_stage_missing", "未确认职业赛场难度")
        name, label, done, total = target
    await game.tap(label.x, label.y)
    await game.wait_text("选择关卡", TITLE)
    if done == total and not professional_first:
        # A fully completed tier opens with a playable stage selected. Respect that
        # selection rather than scrolling back through old stars.
        await game.click_text("开始比赛", (0.75, 0.85, 0.24, 0.13))
        return name + "（当前关）"
    stage = f"{name}01" if professional_first else f"{name}{done + 1:02d}"
    for page in range(12):
        selected = await game.find(stage, (0, 0.13, 0.28, 0.76), fresh=True, score=0.81)
        if selected:
            await game.tap(selected.x, selected.y)
            if not await game.find("选择参赛球员", PICKER, fresh=True):
                await game.click_text("开始比赛", (0.75, 0.85, 0.24, 0.13))
            return stage
        if page < 11:
            if professional_first:
                await game.drag((0.14, 0.36), (0.14, 0.79))
            else:
                await game.drag((0.14, 0.79), (0.14, 0.36))
    raise TaskError("volleyball_stage_missing", f"未找到排球关卡 {stage}")


PICKER = (0.22, 0.065, 0.65, 0.12)


def lineup_players(game, override=()):
    return override or (getattr(game.ctx, "account_state", None) or {}).get("volleyball_players") or DEFAULT_PLAYERS


async def pick_team(game, override=()):
    selected = lineup_players(game, override)
    if tuple(selected) == DEFAULT_PLAYERS and not roster_path(game.browser.profile, game.ctx.expected_uid).exists():
        try:
            await observe_players(game)
        except TaskError as exc:
            if exc.code != "volleyball_roster_unreadable":
                raise
    previous_roles = None
    for _ in range(7):
        try:
            visible = await locate_pair(game, selected)
        except TaskError as exc:
            if exc.code == "volleyball_player_missing" and tuple(selected) == DEFAULT_PLAYERS:
                raise TaskError(exc.code, "未找到默认阵容的「零」和残虹，请核对解锁情况或在账号常用配置选择球员") from exc
            raise
        roles = {}
        for hit in await game.texts((0.05, 0.07, 0.90, 0.80)):
            role = hit.text.strip()
            if hit.score < 0.75 or role not in {"主控", "队友"}:
                continue
            center = (hit.x + 0.025, hit.y + 0.043)
            key = next(
                (
                    key
                    for key, (x, y) in visible.items()
                    if abs(center[0] - x) < 0.028 and abs(center[1] - y) < 0.026
                ),
                None,
            )
            roles[role] = (key, center)
        lead = roles.get("主控", (None, None))[0]
        partner = roles.get("队友", (None, None))[0]
        if [lead, partner] == list(selected):
            return
        signature = tuple(
            (role, key, round(pos[0], 2), round(pos[1], 2))
            for role, (key, pos) in sorted(roles.items())
        )
        if previous_roles == signature:
            raise TaskError("volleyball_lineup_unknown", "点击后主控与队友标记未改变")
        previous_roles = signature
        if lead != selected[0]:
            # Clear selected slots from the end before assigning the lead.
            point = (roles.get("队友") or roles.get("主控") or (None, visible[selected[0]]))[1]
        elif "队友" in roles:
            point = roles["队友"][1]
        else:
            point = visible[selected[1]]
        await game.tap(*point)
    raise TaskError("volleyball_lineup_unknown", "未按指定顺序确认主控与队友")


@dataclass
class RallyInputs:
    spikes: int = 0
    direction_index: int = 0
    auto_spike_checked: bool = False
    auto_spike_off: bool = False
    move_during_receive: bool = True
    diagnostics: dict | None = None


def rally_visible(frame):
    return bool(markers(frame, "exit_1") or markers(frame, "exit_2"))


async def hit_key(game, key, duration=0.02):
    await game.checkpoint()
    await game.browser.input.hold(key, duration)


class VolleyballSampler:
    """High-rate VideoTileSource sampler with automatic fallback to full-frame capture."""

    def __init__(self, game):
        self.game = game
        self.samples = 0
        self.total_latency_ms = 0.0
        self._last_exit_check = 0.0
        self._source = None
        if getattr(getattr(game, "browser", None), "page", None) is not None:
            source = VideoTileSource(game, capture_key="__cloudNteVolleyballCapture")
            source.jpeg = True
            source.set_extra_regions(VOLLEYBALL_TILES, include_combat=False)
            self._source = source

    async def sample(self) -> RallyHudState | None:
        if self._source is not None:
            tiles = await self._source.capture()
            if tiles is None:
                return None
            self.samples += 1
            self.total_latency_ms += tiles.latency_ms
            now = time.monotonic()
            check_exit = now - self._last_exit_check >= EXIT_CHECK_INTERVAL
            if check_exit:
                self._last_exit_check = now
            return read_rally_hud_from_tiles(tiles, check_exit=check_exit)
        started = time.monotonic()
        frame = await self.game.frame(fresh=True)
        self.samples += 1
        self.total_latency_ms += (time.monotonic() - started) * 1000
        return read_rally_hud_from_frame(frame.pixels)

    @property
    def mean_latency_ms(self) -> float:
        return self.total_latency_ms / self.samples if self.samples else 0.0


async def _wait_state(sampler, timeout=0.6) -> RallyHudState | None:
    deadline = time.monotonic() + timeout
    while True:
        state = await sampler.sample()
        if state is not None:
            return state
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(UNCHANGED_POLL_INTERVAL)


async def _read_auto_spike_toast(game) -> str:
    if not hasattr(game, "texts"):
        return ""
    # The game can place this toast over either the center court or the right
    # control legend.  The old narrow crop missed the latter on the weekly
    # court, leaving a valid toggle looking unconfirmed.
    hits = await game.texts((0.05, 0.28, 0.90, 0.47), fresh=True)
    return " ".join(hit.text.strip() for hit in hits if hit.text.strip())


async def _poll_auto_spike_toast(game, expect_words=("关闭", "打开", "开启"), attempts=8) -> str:
    for _ in range(attempts):
        await asyncio.sleep(0.16)
        toast = await _read_auto_spike_toast(game)
        if "自动扣球" in toast and any(word in toast for word in expect_words):
            return toast
    return ""


async def _ensure_auto_spike_off(game) -> bool:
    """Press R and read the center toast banner to guarantee Auto Spike is OFF."""
    await hit_key(game, "r")
    toast = await _poll_auto_spike_toast(game)
    if toast:
        game.ctx.log(f"排球设置：按 R 提示「{toast}」")
    if "关闭" in toast:
        return True
    if "打开" in toast or "开启" in toast:
        await hit_key(game, "r")
        confirm = await _poll_auto_spike_toast(game, expect_words=("关闭",), attempts=8)
        if confirm:
            game.ctx.log(f"排球设置：再次按 R 提示「{confirm}」")
        return "关闭" in confirm
    return False


async def ensure_ball_camera(game, frame):
    """Recognize the opening view. On other courts use the game's own mode announcement."""
    current = court_camera(frame)
    if current is None:
        # The exit icon can precede both the end of the wipe and the settled camera.
        for _ in range(2):
            await asyncio.sleep(0.12)
            current = court_camera((await game.frame(fresh=True)).pixels)
            if current:
                break
    if current == "排球视角" or (
        current is None and getattr(game.browser, "volleyball_ball_camera", False)
    ):
        game.browser.volleyball_ball_camera = True
        return
    # Do not send Z during a transition that merely has the exit icon.
    await game.wait_text("切换视角", (0.86, 0.72, 0.14, 0.14), contains=True, timeout=5)
    game.browser.volleyball_ball_camera = False
    # A score or serve announcement can cover one camera toast. Allow two
    # full cycles through the three views to obtain positive confirmation.
    for attempt in range(6):
        # Consecutive camera changes share a short input cooldown in the game.
        if attempt:
            await asyncio.sleep(0.55)
        await hit_key(game, "z", 0.08)
        for _ in range(5):
            await asyncio.sleep(0.18)
            toast = "".join(h.text for h in await game.texts((0.3, 0.45, 0.4, 0.1), fresh=True))
            mode = next(
                (
                    name
                    for name in ("排球视角", "主控固定远视角", "主控视角")
                    if "切换" in toast and name in toast and name != current
                ),
                None,
            )
            if mode:
                break
        if not mode:
            mode = court_camera((await game.frame(fresh=True)).pixels)
            if not mode:
                game.ctx.log(f"排球开场：视角提示未读清（{toast}），重试确认")
                continue
            toast = f"场景识别为{mode}"
        game.ctx.log(f"排球开场：{toast}")
        if mode == "排球视角":
            game.browser.volleyball_ball_camera = True
            return
        current = mode
    raise TaskError("volleyball_camera_unknown", "未确认排球视角，停止发送比赛按键")


async def _serve_sample(sampler):
    state = await _wait_state(sampler, timeout=3)
    if state is None:
        raise TaskError("volleyball_video_stalled", "比赛画面未更新，已停止发球")
    return state


async def _play_serve(game, sampler, state, inputs, receive, *, own_serve):
    """Stay in the serve phase only while fresh HUD samples still show it."""
    started = time.monotonic()
    probe_at = started + SERVE_SETTLE
    attempts = held_frames = 0
    jump_at = None
    receive_at = 0.0
    while state.in_rally and state.serve_active:
        now = time.monotonic()
        if now - started >= SERVE_TIMEOUT:
            raise TaskError(
                "volleyball_serve_stalled",
                f"发球阶段持续 {SERVE_TIMEOUT} 秒，未确认进入接传，已停止按键",
                details={"serve_attempts": attempts},
            )

        if jump_at is not None:
            if now >= jump_at:
                await hit_key(game, "k", SERVE_KEY_HOLD)
                game.ctx.log(f"排球发球：抛球后 {SERVE_TOSS_DELAY:.2f}s 发球提示仍亮，已按 K 跳发")
                jump_at = None
                probe_at = time.monotonic() + SERVE_SETTLE
        elif now >= probe_at:
            # A slow serve animation or the opponent's serve must not trigger another K.
            frame = (await game.frame(fresh=True)).pixels
            hud = read_rally_hud_from_frame(frame)
            if not hud.in_rally or not hud.serve_active:
                return hud
            held_frames = held_frames + 1 if near_server_has_ball(frame) else 0
            probe_at = time.monotonic() + (0.25 if held_frames else 1.0)
            if held_frames >= 2:
                if attempts >= SERVE_MAX_ATTEMPTS:
                    raise TaskError(
                        "volleyball_serve_stalled",
                        f"尝试发球 {attempts} 次后仍确认近端持球，已停止按键",
                        details={"serve_attempts": attempts},
                    )
                own_serve = True
                held_frames = 0
                game.ctx.log("排球发球：连续两帧确认仍在发球阶段且近端持球，准备重新抛球")

        if own_serve:
            if not inputs.auto_spike_checked:
                inputs.auto_spike_off = await _ensure_auto_spike_off(game)
                inputs.auto_spike_checked = True
                if not inputs.auto_spike_off:
                    raise TaskError(
                        "volleyball_manual_jump_unknown", "未确认关闭自动扣球，停止发送比赛输入"
                    )
                state = await _serve_sample(sampler)
                if not state.in_rally or not state.serve_active:
                    return state
            attempts += 1
            await hit_key(game, "j", SERVE_KEY_HOLD)
            jump_at = time.monotonic() + SERVE_TOSS_DELAY
            own_serve = False
            game.ctx.log(f"排球开球：近端持球已确认，按 J 抛球（第 {attempts} 次）")
        elif not attempts and not held_frames and receive and now >= receive_at:
            receive_at = await receive("j")

        remaining = receive_at - time.monotonic()
        await asyncio.sleep(min(POLL_INTERVAL, remaining) if remaining > 0 else POLL_INTERVAL)
        state = await _serve_sample(sampler)

    if state.in_rally and attempts:
        game.ctx.log(f"排球发球：第 {attempts} 次抛球后已切至接传")
    return state


async def play_rally(game, repeat, inputs, sampler=None):
    """Play one point, receiving during movement and reserving the jump for a spike."""
    sampler = sampler or VolleyballSampler(game)
    started = time.monotonic()
    state = await _wait_state(sampler, timeout=0.6)
    if state is None or not state.in_rally:
        return
    own_serve = state.serve_active and near_server_has_ball((await game.frame(fresh=True)).pixels)
    report = inputs.diagnostics
    if state.serve_active and report is not None:
        side = "own_serve" if own_serve else "receive"
        if side not in report["openings"]:
            report["openings"][side] = await game.capture_evidence(
                f"weekly_group_{report['fixture']}_{side}", fresh=False, required=True
            )
    passes, spikes, moves = 0, 0, 0
    if state.serve_active and not own_serve and repeat:
        game.ctx.log("排球接发：未确认近端持球，按 J 接球")

    spike_due_at = None
    ring_consumed = False
    controls = game.browser.input
    moving = None
    move_until = 0.0
    move_contact = None
    next_at = 0.0
    burst_index = 0 if state.rally_active else None
    previous_contact = None
    receive_checked = None

    async def receive(key, *, released_at=None):
        nonlocal passes, previous_contact, receive_checked
        sent_at = time.monotonic()
        if released_at is None and (receive_checked is None or sent_at - receive_checked >= 2):
            await game.checkpoint()
            receive_checked = sent_at = time.monotonic()
        if report is not None:
            if previous_contact is not None:
                report["max_receive_gap_ms"] = max(
                    report["max_receive_gap_ms"], round((sent_at - previous_contact) * 1000, 1)
                )
            if released_at is not None:
                report["max_release_to_j_ms"] = max(
                    report["max_release_to_j_ms"], round((sent_at - released_at) * 1000, 1)
                )
        await controls.hold(key, 0.02)
        previous_contact = sent_at
        passes += 1
        return sent_at + RECEIVE_INTERVAL

    try:
        while state.in_rally:
            now = time.monotonic()
            if now - started > 600:
                raise TaskError("volleyball_match_stalled", "比赛超过十分钟，未确认结算")
            if not state.pre_spike and spike_due_at is None and now >= next_at:
                ring_consumed = False
            released_at = None
            if moving and (now >= move_until or state.pre_spike or not state.rally_active):
                if inputs.move_during_receive:
                    await controls.key_up(moving)
                    released_at = time.monotonic()
                moving = None
                move_contact = None
                if state.rally_active and not state.pre_spike:
                    if released_at is not None:
                        moves += 1
                    burst_index = 0
                    next_at = now
            if spike_due_at is not None:
                if now >= spike_due_at and state.airborne_spike:
                    await hit_key(game, "k")
                    spikes += 1
                    inputs.spikes += 1
                    spike_due_at = None
                    next_at = time.monotonic() + PASS_INTERVAL
                    game.ctx.log("排球扣球：空中扣球提示已亮，已发送 K")
                elif now - spike_due_at > 2.5:
                    spike_due_at = None
                    next_at = now + PASS_INTERVAL
                    game.ctx.log("排球扣球：未出现空中击球提示，已结束本次起跳等待")
            elif state.pre_spike:
                previous_contact = None
                burst_index = None
                if not ring_consumed and inputs.auto_spike_checked:
                    await hit_key(game, "Space")
                    spike_due_at = time.monotonic() + SPIKE_AIRBORNE_DELAY
                    ring_consumed = True
                    game.ctx.log("排球起跳：已发送一次空格")
            elif state.serve_active:
                state = await _play_serve(
                    game, sampler, state, inputs, receive if repeat else None, own_serve=own_serve
                )
                own_serve = False
                burst_index = 0
                next_at = 0.0
                continue
            elif repeat and state.rally_active:
                if moving:
                    if move_contact is not None and now >= move_contact:
                        await receive("j")
                        move_contact = None
                elif burst_index is not None and now >= next_at:
                    next_at = await receive("j", released_at=released_at)
                    burst_index += 1
                    if burst_index == RECEIVE_BURST_COUNT:
                        burst_index = None
                        next_at = time.monotonic()
                elif burst_index is None and now >= next_at:
                    moving = RECEIVE_DIRECTIONS[inputs.direction_index]
                    inputs.direction_index = (inputs.direction_index + 1) % len(RECEIVE_DIRECTIONS)
                    if inputs.move_during_receive:
                        await controls.key_down(moving)
                    move_started = time.monotonic()
                    move_until = move_started + MOVE_HOLD
                    move_contact = move_started + MOVE_HOLD / 2

            remaining = next_at - time.monotonic()
            await asyncio.sleep(min(POLL_INTERVAL, remaining) if remaining > 0 else POLL_INTERVAL)
            sample = await _wait_state(sampler)
            if sample is None:
                if moving and inputs.move_during_receive:
                    await controls.key_up(moving)
                moving = move_contact = spike_due_at = None
                sample = await _wait_state(sampler, timeout=3)
                if sample is None:
                    raise TaskError("volleyball_video_stalled", "比赛画面未更新，已松键并等待新帧")
            state = sample

    finally:
        if moving is not None and inputs.move_during_receive:
            await controls.key_up(moving)

    game.ctx.log(
        f"排球回合按键：接传 J 共 {passes} 次，扣球 K 共 {spikes} 次，方向键长按完成 {moves} 段"
        f"（采样均值 {sampler.mean_latency_ms:.1f}ms）"
    )


async def weekly_completion(game):
    if await game.find(WEEK_FINISHED, contains=True):
        return "finished"
    if title := await weekly_placement(game):
        return WEEK_PLACEMENTS[normalized_text(title.text)]
    return None


async def weekly_card_completion(game):
    # The activity hub shows the current week's result beneath its middle card.
    hit = await game.find([*WEEK_PLACEMENTS, *WEEK_FINISHED], WEEK_CARD_STATUS, fresh=True)
    if hit:
        return WEEK_PLACEMENTS.get(normalized_text(hit.text), "finished")
    return None


async def open_week_schedule(game):
    until = time.monotonic() + 20
    areas = ((0.264, 0.457, 0.449, 0.544), (0.570, 0.457, 0.765, 0.544))
    while time.monotonic() < until:
        frame = (await game.frame(fresh=True)).pixels
        if await game.find("赛程进度", (0.07, 0.22, 0.3, 0.19)):
            # The header fades in before the playable card and its yellow border.
            groups = [color_ratio(frame, area, (0, 115, 175), (125, 240, 255)) for area in areas]
            active = 0 if groups[0] > groups[1] else 1
            if groups[active] >= 0.015 and abs(groups[0] - groups[1]) >= 0.01:
                card = await game.find(("小组赛", "冠军赛")[active], (0.23, 0.44, 0.55, 0.13))
                if card:
                    await game.tap(card.x, card.y)
                    return
        # Returning to the same court can open the active lineup directly.
        if markers(frame, "wc_start") and await game.find("开始比赛", (0.31, 0.81, 0.4, 0.15)):
            return
        if await game.find("继续比赛", WEEK_STAGE_BUTTON) and await game.find(
            WEEK_STAGE_NAMES, WEEK_STAGE_HEADER, contains=True
        ):
            return
        if await game.find("晋级冠军赛", WEEK_PROMOTION, contains=True):
            return
        if await weekly_completion(game):
            return
        await asyncio.sleep(0.35)
    raise TaskError("volleyball_schedule_unknown", "未确认可进入的周赛阶段或当前参赛阵容")


async def wait_for_play(game, *, weekly, after_result=False, allow_picker=False, override=()):
    """After a single start/continue click, wait for a distinct observed state."""
    started = time.monotonic()
    skip_clicks = 0
    skip_confirm_clicks = 0
    next_skip_confirm = started
    until = started + 45
    picked = False
    advanced = set()
    last_page = "等待开场"

    def advanced_from(key, page):
        nonlocal until, last_page
        advanced.add(key)
        last_page = page
        until = time.monotonic() + 45

    while time.monotonic() < until:
        frame = (await game.frame(fresh=True)).pixels
        if skip_clicks and await game.find("是否跳过", (0.25, 0.32, 0.50, 0.22), contains=True):
            if time.monotonic() >= next_skip_confirm:
                button = await game.find(["确认", "确定"], (0.45, 0.48, 0.38, 0.24))
                if button:
                    if skip_confirm_clicks >= 3:
                        raise TaskError("volleyball_skip_stalled", "已点击三次，排球开场仍显示跳过确认框")
                    await game.tap(button.x, button.y, settle=.35)
                    skip_confirm_clicks += 1
                    next_skip_confirm = time.monotonic() + 3.
            await asyncio.sleep(.25)
            continue
        # The intro can already show the exit icon. Handle its right-hand skip first.
        icons = await game.markers("dialog_skip", (0.88, 0.015, 0.12, 0.135))
        skip = (
            icons[0]
            if len(icons) == 1
            else await game.find("跳过", (0.84, 0.0, 0.16, 0.18), contains=True)
        )
        if skip:
            if skip_clicks >= 3:
                raise TaskError("volleyball_skip_stalled", "开场跳过按钮点击后仍然可见")
            await game.tap(skip.x, skip.y, settle=0.35)
            game.ctx.log("排球开场：已点击右侧跳过，等候比赛画面")
            skip_clicks += 1
            continue
        if markers(frame, "exit_1") or markers(frame, "exit_2"):
            return "playing"
        if allow_picker and not picked and await game.find("选择参赛球员", PICKER):
            await pick_team(game, override)
            await game.click_text("开始比赛", (0, 0.83, 0.99, 0.14))
            picked = True
        elif (
            after_result
            and not weekly
            and "restart_retry" not in advanced
            and time.monotonic() - started >= 2.5
            and (restart_hits := markers(frame, "restart"))
        ):
            advanced.add("restart_retry")
            await park_pointer(game)
            await game.tap(restart_hits[0][0], restart_hits[0][1])
            continue
        elif weekly:
            start_button = markers(frame, "wc_start")
            if start_button and markers(frame, "empty_player"):
                game.ctx.log("周赛已到本场阵容页，准备选择两名球员")
                return "lineup"
            if await weekly_completion(game):
                return "finished"
            promotion = await game.find("晋级冠军赛", WEEK_PROMOTION, contains=True)
            if promotion:
                if "promotion" not in advanced:
                    await game.capture_evidence("weekly_championship_promotion", fresh=False, required=True)
                    await game.tap(promotion.x, promotion.y)
                    advanced_from("promotion", "晋级冠军赛")
                await asyncio.sleep(0.3)
                continue
            continuation = await game.find("继续比赛", WEEK_STAGE_BUTTON)
            if continuation:
                stage = await game.find(WEEK_STAGE_NAMES, WEEK_STAGE_HEADER, contains=True)
                if stage:
                    boundary = f"stage_result_{stage.text}"
                    if boundary not in advanced:
                        await game.capture_evidence(
                            f"weekly_stage_{'group' if '小组' in stage.text else 'championship'}_summary",
                            fresh=False,
                        )
                        await park_pointer(game)
                        await game.tap(continuation.x, continuation.y)
                        game.ctx.log(f"周常阶段结算「{stage.text}」：已点击继续比赛")
                        advanced_from(boundary, stage.text)
                    await asyncio.sleep(0.3)
                    continue
            if start_button and await game.find(
                "冠军赛", WEEK_CHAMPIONSHIP_HEADER, contains=True
            ) and await game.find("获得冠军", (0.37, 0.16, 0.25, 0.13)):
                if "championship_bracket" not in advanced:
                    start = await game.wait_text("开始比赛", WEEK_STAGE_BUTTON, timeout=5)
                    await game.capture_evidence("weekly_championship_bracket", fresh=False, required=True)
                    await game.tap(start.x, start.y)
                    advanced_from("championship_bracket", "冠军赛对阵表")
                await asyncio.sleep(0.3)
                continue
            if start_button:
                return "lineup"
            if (
                after_result
                and "schedule" not in advanced
                and await game.find("赛程进度", (0.07, 0.22, 0.3, 0.19))
            ):
                await open_week_schedule(game)
                advanced_from("schedule", "赛程进度")
                continue
            if after_result:
                prompt = await game.find(
                    ["点击空白处继续", "点击空白区域继续", "下一场比赛"],
                    (0, 0.72, 1, 0.24),
                    contains=True,
                )
                if prompt and prompt.text not in advanced:
                    advanced.add(prompt.text)
                    await game.tap(prompt.x, prompt.y)
        await asyncio.sleep(0.3)
    raise TaskError("volleyball_start_unknown", f"排球转场超时，最后确认阶段「{last_page}」",
                    details={"last_page": last_page})


async def park_pointer(game):
    # The streaming client forwards mouse-up even when Playwright holds no button, and ignores zero-delta clicks.
    # Move away from settlement/picker buttons before releasing inputs or tapping restart again.
    page = getattr(getattr(game, "browser", None), "page", None)
    if page is None:
        return
    box = await page.locator("#gameVideo video").bounding_box()
    if box:
        await page.mouse.move(box["x"] + 1, box["y"] + 1)
        await asyncio.sleep(0.18)


async def verify_weekly_lineup(game):
    frame = (await game.frame(fresh=True)).pixels
    buttons = markers(frame, "wc_start")
    if not buttons or markers(frame, "empty_player"):
        raise TaskError("volleyball_lineup_unknown", "周赛阵容仍有空位或未能确认开赛按钮")
    # Read both team nameplates as positive evidence, including when the chooser stays open.
    plates = await game.texts((0.20, 0.716, 0.24, 0.06))
    names = []
    for low, high in ((0.22, 0.32), (0.33, 0.42)):
        hits = [h.text.strip() for h in plates if low < h.x < high and h.score >= 0.65]
        if len(hits) != 1 or "选择" in hits[0] or "球员" in hits[0]:
            raise TaskError("volleyball_lineup_unknown", "未确认周赛的两名参赛球员")
        names.append(hits[0])
    return buttons[0], names


async def prepare_weekly(game, override=(), expected_names=()):
    frame = (await game.frame(fresh=True)).pixels
    start = markers(frame, "wc_start")
    if not start:
        raise TaskError("volleyball_start_missing", "未确认周赛的开赛按钮")
    empty = markers(frame, "empty_player")
    selected = lineup_players(game, override)
    if not await game.find("选择参赛球员", PICKER):
        await game.tap(*(empty[0] if empty else (0.27, 0.64)))
        await game.wait_text("选择参赛球员", PICKER)
    await pick_team(game, selected)
    button, names = await verify_weekly_lineup(game)
    # The schedule can show the partner on the left even when the picker correctly
    # labels the lead. pick_team verifies ordered role badges; nameplates confirm identity.
    displayed = {name.strip("「」 ") for name in names}
    using_default = tuple(selected) == DEFAULT_PLAYERS
    expected = {name.strip("「」 ") for name in (expected_names or (DEFAULT_NAMES if using_default else ()))}
    if expected and displayed != expected:
        raise TaskError("volleyball_lineup_unknown", f"赛前名牌为 {names}，与本次指定球员不符")
    game.ctx.log("周赛出场：主控「零」，队友残虹" if using_default else "周赛出场：" + "、".join(names))
    return button


async def start_weekly(game, override=(), expected_names=()):
    button = await prepare_weekly(game, override, expected_names)
    if expected_names:
        await game.capture_evidence("volleyball_weekly_named_lineup", fresh=True, required=True)
    await game.tap(*button)
    if await wait_for_play(game, weekly=False) != "playing":
        raise TaskError("volleyball_start_unknown", "周赛开赛结果不明")


async def settlement_stars(game, frame):
    # Cleared stages can still display three historical stars on a loss.
    if settlement_won(frame) is False:
        return 0
    if await game.find("未达成任何挑战目标", (0.68, 0.31, 0.31, 0.21), contains=True):
        return 0
    return len(markers(frame, "star"))


async def settlement_outcome(game, frame):
    """Read settlement win/loss flag, score ('7-3'), and stars."""
    won = settlement_won(frame)
    score_text = ""
    if hasattr(game, "texts"):
        # The score animates separately from the restart button. Only on a missed
        # read, use a fresh settlement frame and slightly different OCR padding.
        for index, region in enumerate(((0.64, 0.78, 0.28, 0.20), (0.64, 0.78, 0.28, 0.1995))):
            if index:
                await asyncio.sleep(.3)
            score_hits = await game.texts(region, fresh=bool(index))
            pair = None
            for hit in score_hits:
                match = re.search(r"(?<!\d)(\d{1,2})\s*[-–—]\s*(\d{1,2})(?!\d)", hit.text)
                if match:
                    pair = tuple(map(int, match.groups()))
                    break
            if pair is None:
                digits = sorted(
                    (hit for hit in score_hits if re.fullmatch(r"\d{1,2}", hit.text.strip())),
                    key=lambda hit: hit.x,
                )
                if len(digits) == 2:
                    pair = tuple(int(hit.text) for hit in digits)
            if pair is not None:
                ours, theirs = pair
                score_text = f"{ours}-{theirs}"
                if won is None:
                    won = ours > theirs
                break
        if won is None:
            for hit in await game.texts((0.63, 0.18, 0.36, 0.24)):
                if "+100" in hit.text:
                    won = True
                    break
                if "+50" in hit.text:
                    won = False
                    break
    if won is None:
        banner = await game.find(["WIN", "LOSE"], (0.60, 0.05, 0.40, 0.25), contains=True)
        if banner:
            won = "WIN" in banner.text.upper()
    stars = 0 if won is False else await settlement_stars(game, frame)
    return stars, score_text, won


async def match_result(game, weekly, repeat, *, move_during_receive=True, diagnostics=None):
    # Do not count a result until a match HUD has actually been seen.
    manual_jump = getattr(game.browser, "volleyball_manual_jump", False)
    inputs = RallyInputs(
        auto_spike_checked=manual_jump,
        auto_spike_off=manual_jump,
        move_during_receive=move_during_receive,
        diagnostics=diagnostics,
    )
    sampler = VolleyballSampler(game)
    camera_checked = False
    until = time.monotonic() + 45
    while time.monotonic() < until:
        frame = (await game.frame(fresh=True)).pixels
        if markers(frame, "exit_1") or markers(frame, "exit_2"):
            if not camera_checked:
                await ensure_ball_camera(game, frame)
                camera_checked = True
            await play_rally(game, repeat, inputs, sampler=sampler)
            if inputs.auto_spike_off:
                game.browser.volleyball_manual_jump = True
            until = time.monotonic() + 45
            continue
        kind = "wc_next" if weekly else "restart"
        result = markers(frame, kind)
        if weekly and not result:
            if camera_checked and await weekly_completion(game):
                return frame, None, inputs.spikes
            if settlement_won(frame) is not None:
                continuation = await game.find("继续比赛", (0, 0.76, 0.25, 0.17))
                if continuation and await game.find("球员经验", (0.63, 0.18, 0.36, 0.24)):
                    return frame, (continuation.x, continuation.y), inputs.spikes
        if result:
            await asyncio.sleep(0.8)
            frame = (await game.frame(fresh=True)).pixels
            refreshed = markers(frame, kind)
            return frame, refreshed[0] if refreshed else result[0], inputs.spikes
        await asyncio.sleep(0.3)
    raise TaskError("volleyball_result_unknown", "比赛画面消失后未识别到结算，请核对现场")


async def volleyball(
    game, config, *, experience_probe_rounds=None, expected_weekly_names=(), weekly_diagnostics=None,
    resume_current_match=False,
):
    settings = config.volleyball
    weekly = settings.mode == "weekly"
    players = lineup_players(game, settings.override_players or settings.players)
    seconds = (
        settings.minutes * 60
        if settings.mode == "challenge" and settings.limit == "minutes"
        else None
    )
    rounds, stage = 0, ""
    last_page = "排球入口"
    completion = None
    stop_reason = "weekly_finished" if weekly else settings.limit
    timer = asyncio.timeout(seconds)
    try:
        async with timer:
            resumed = False
            if weekly and weekly_diagnostics is not None:
                frame = (await game.frame(fresh=True)).pixels
                continuation = markers(frame, "wc_next")
                completion = await weekly_completion(game)
                if resume_current_match and read_rally_hud_from_frame(frame).in_rally:
                    state = "playing"
                    resumed = True
                elif completion:
                    state = "finished"
                    resumed = True
                elif continuation and await game.find("球员经验", (0.63, 0.18, 0.36, 0.24)):
                    weekly_diagnostics["resumed_receipt"] = await game.capture_evidence(
                        "weekly_full_previous_receipt", fresh=False, required=True
                    )
                    await park_pointer(game)
                    await game.tap(*continuation[0])
                    state = await wait_for_play(game, weekly=True, after_result=True)
                    resumed = True
                elif (
                    await game.find(WEEK_STAGE_NAMES, WEEK_STAGE_HEADER, contains=True)
                    or await game.find("晋级冠军赛", WEEK_PROMOTION, contains=True)
                    or await game.find("冠军赛", WEEK_CHAMPIONSHIP_HEADER, contains=True)
                ):
                    state = await wait_for_play(game, weekly=True, after_result=True)
                    resumed = True
            if not resumed:
                await volleyball_open(game)
                if weekly and (card_result := await weekly_card_completion(game)):
                    evidence = await game.capture_evidence("weekly_finished_card", fresh=False)
                    if weekly_diagnostics is not None:
                        weekly_diagnostics.update(completion=card_result, finished_evidence=evidence)
                    return complete(
                        "本周已获得冠军" if card_result == "champion" else "本周赛程已结束",
                        mode="weekly", matches=0, stop_reason="weekly_finished",
                        completion=card_result, already_finished=True, evidence=evidence,
                    )
                if weekly and settings.upgrade_talent:
                    last_page = "球员档案与才能"
                    names = expected_weekly_names or (DEFAULT_NAMES if tuple(players) == DEFAULT_PLAYERS else ())
                    if names:
                        await upgrade_weekly_talents(game, players, expected_names=names)
                    else:
                        await upgrade_weekly_talents(game, players)
                last_page = "排球入口"
                await enter_court(game, weekly)
            if weekly:
                if not resumed:
                    await open_week_schedule(game)
                    state = await wait_for_play(game, weekly=True)
            else:
                stage = await rookie_stage(game)
                state = await wait_for_play(
                    game, weekly=False, allow_picker=True, override=players
                )
            while state != "finished":
                report = None
                if weekly and weekly_diagnostics is not None:
                    report = dict(fixture=f"full_{rounds + 1}", openings={},
                                  max_release_to_j_ms=0.0, max_receive_gap_ms=0.0)
                    if state == "lineup":
                        header = await game.find(
                            WEEK_STAGE_NAMES, WEEK_STAGE_HEADER, contains=True
                        )
                        if header:
                            report["stage"] = header.text
                        report["before_start"] = await game.capture_evidence(
                            f"weekly_full_{rounds + 1}_fixture", required=True
                        )
                if state == "lineup":
                    last_page = "本场阵容"
                    await start_weekly(game, players, expected_weekly_names)
                last_page = "比赛画面"
                repeat = not weekly or settings.repeat_receive_pass
                if report is not None:
                    matched = await match_result(game, weekly, repeat, diagnostics=report)
                else:
                    matched = await match_result(game, weekly, repeat)
                frame, button, *extra = matched
                match_spikes = extra[0] if extra else 0
                rounds += 1
                last_page = "比赛结算"
                stars = None
                score_text = ""
                won = None
                if settings.mode == "challenge":
                    stars, score_text, won = await settlement_outcome(game, frame)
                if weekly and report is not None:
                    report["receipt"] = await game.capture_evidence(
                        f"weekly_full_{rounds}_receipt", fresh=False, required=True
                    )
                    completion = await weekly_completion(game) if button is None else None
                    if completion == "champion":
                        won = True
                    elif not completion:
                        _, score_text, won = await settlement_outcome(game, frame)
                    report.update(score=score_text, won=won, spikes=match_spikes)
                    weekly_diagnostics["results"].append(report)
                    game.ctx.log(f"周常第 {rounds} 场已结算：{score_text or '比分待核对'}")
                result_tag = "胜" if won is True else ("负" if won is False else "未知")
                game.ctx.log(
                    f"排球第 {rounds} 局已结算"
                    + (
                        f"：{result_tag}"
                        + (f"（{score_text}）" if score_text else "")
                        + f"，刷星判定 {stars} 星，扣球 {match_spikes} 次"
                        if stars is not None
                        else ""
                    )
                )
                game.ctx.emit(
                    {
                        "type": "task_phase",
                        "message": f"排球第 {rounds} 局已结算",
                        "details": {
                            "phase": "volleyball_settlement",
                            "matches": rounds,
                            "stars": stars,
                            "score": score_text or None,
                            "won": won,
                            "spikes": match_spikes,
                            "mode": settings.mode,
                        },
                    }
                )
                if (
                    settings.mode == "challenge"
                    and settings.limit == "matches"
                    and rounds >= settings.matches
                ):
                    break
                if weekly and button is None:
                    completion = completion or await weekly_completion(game)
                    if not completion:
                        raise TaskError("volleyball_weekly_finish_unknown", "周赛无继续按钮，且未确认赛程结束")
                    break
                if weekly and rounds == settings.weekly_matches:
                    stop_reason = "matches"
                    break
                if settings.mode == "experience" and rounds == experience_probe_rounds:
                    stop_reason = "inspection_limit"
                    break
                if stars == 3 and (following := markers(frame, "next")):
                    button = following[0]
                await park_pointer(game)
                await game.tap(*button)
                state = await wait_for_play(
                    game,
                    weekly=weekly,
                    after_result=True,
                    allow_picker=not weekly,
                    override=players,
                )
            details = dict(matches=rounds, mode=settings.mode, initial_stage=stage, stop_reason=stop_reason)
            message = f"排球已结算 {rounds} 局"
            if weekly and stop_reason == "weekly_finished":
                completion = completion or await weekly_completion(game)
                if completion in WEEK_PLACEMENTS.values():
                    await observe_incentive(game, "volleyball_placement")
                evidence = await game.capture_evidence(
                    "weekly_full_finished", fresh=False, required=weekly_diagnostics is not None
                )
                details.update(completion=completion, evidence=evidence)
                message = f"本周排球赛程已结束，本次结算 {rounds} 场"
                if weekly_diagnostics is not None:
                    weekly_diagnostics.update(completion=completion, finished_evidence=evidence)
            return complete(message, **details)
    except TimeoutError:
        if not timer.expired():
            raise
        return complete(
            f"排球已到 {settings.minutes} 分钟上限，已结算 {rounds} 局",
            matches=rounds,
            mode=settings.mode,
            initial_stage=stage,
            stop_reason="minutes",
        )
    except TaskError as exc:
        exc.details = {
            **(exc.details or {}),
            "last_page": (exc.details or {}).get("last_page", last_page),
            "matches": rounds,
            "mode": settings.mode,
            "initial_stage": stage,
        }
        if weekly_diagnostics is not None:
            exc.details.update(weekly_diagnostics)
            try:
                exc.details["failure_evidence"] = await game.capture_evidence(
                    "weekly_full_failed", required=True
                )
            except (TaskError, OSError):
                pass
        raise
    finally:
        await game.browser.input.release()
