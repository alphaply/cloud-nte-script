"""Run the OK-NTE heist recordings from the cloud browser's normal task entry."""

import asyncio
import re
import time
from contextlib import asynccontextmanager

from cloud_nte.game.combat.combat_hud import SLOT_Y, reference_frame
from cloud_nte.game.common import party
from cloud_nte.game.common.parsing import integer_amount
from cloud_nte.game.common.results import StepResult, complete
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.daily.fountain import confirm_story_skip
from cloud_nte.game.modules.daily.leisure import open_leisure
from cloud_nte.game.modules.daily.tycoon import observe_incentive
from cloud_nte.game.modules.heist.routes import vision
from cloud_nte.game.modules.heist.routes.browser import BrowserHeist, StageReached
from cloud_nte.game.modules.heist.routes.HeistPathB import HeistPathB
from cloud_nte.game.modules.heist.routes.HeistPathC import HeistPathC
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import release_unused_working_memory

JOIN = (.65, .36, .30, .23)
ENTRY_TITLE = (.57, .03, .39, .14)
ENTRY_BUTTON = (.60, .76, .34, .19)
EXIT_DIALOG = (.40, .28, .20, .13)
EXIT_BUTTON = (.55, .61, .14, .12)
EXIT_WORDS = ["确认退出", "退出挑战", "退出副本", "放弃挑战", "离开副本"]
EXTRACT_BUTTON = (.51, .64, .20, .12)
RECEIPT_TITLE = (.24, .20, .53, .22)
RECEIPT_COIN_ROWS = (.298, .47, .415, .24)
CAMERA = {"移动镜头修正": "禁用", "按下锁定镜头回正": "启用"}
STOPS = ("entry", "elevator1", "elevator2", "loot", "extraction")


def resolve_roles(config, members):
    slots = [config.runner_slot, *config.fighter_slots]
    if config.avoider_slot is not None:
        slots.append(config.avoider_slot)
    for slot in sorted(set(slots)):
        if slot < 1 or len(members) < slot:
            raise TaskError(
                "heist_party_mismatch",
                f"路线 {config.route} 需要第 {slot} 号位角色，当前编队仅 {len(members)} 人（{members}）",
            )
    return {
        "route": config.route,
        "runner": config.runner_slot,
        "avoider": config.avoider_slot,
        "fighters": list(config.fighter_slots),
        "method": config.avoid_method,
    }


@asynccontextmanager
async def configured_party(game, config):
    await party.restore_pending(game)
    await game.ensure_map()
    await party.open_party(game)
    try:
        original = await party.read_party(game, require_active=True, require_full=False, require_slot=True)
        selected = original
        if config.team_slot and config.team_slot != original["slot"]:
            selected = await party.inspect_preset(game, config.team_slot)
        roles = resolve_roles(config, selected["members"])
    except BaseException as error:
        if not isinstance(error, TaskError) or error.status != "waiting_login":
            await party.close_party(game)
        raise
    should_restore = config.restore_party and selected != original
    session_available = True
    try:
        await party.journal(game, {"original": original, "target": selected, "reason": "heist",
                                   "restore": should_restore})
        if selected != original:
            await party.activate(game, selected, previewed=True)
            game.ctx.combat_party = None
        else:
            await party.close_party(game)
        game.ctx.log(f"粉爪 · 队伍 {selected['slot']} · 跑图 {roles['runner']} 号"
                     f" · 避战 {roles['avoider'] or '未选'} · 战斗 {roles['fighters']}")
        yield roles
    except TaskError as error:
        session_available = error.status != "waiting_login"
        raise
    finally:
        if session_available and (game.ctx.account_state or {}).get("party_recovery"):
            await party.finish_restore(game, attempts=1)


async def verify_camera(game, enabled):
    if not enabled:
        return {}
    await game.phone()
    values = {}
    try:
        await game.tap(.809, .875)
        # Tabs are icons. Only the selected category has a text heading at
        # the upper left; the observed default page is Sound.
        heading = (0, 0, .20, .12)
        category = await game.wait_text(["声音", "控制", "按键", "其他"], heading, timeout=5)
        if normalized_text(category.text) != "控制":
            await game.tap(.422, .06)
            await game.wait_text("控制", heading, timeout=5)
        for page in range(12):
            hits = await game.texts((.06, .16, .88, .69), fresh=True)
            readable = [(normalized_text(hit.text), hit.x, hit.y) for hit in hits if hit.score >= .88]
            for name, x, y in readable:
                if name in CAMERA and x < .6:
                    choices = {value for value, column, row in readable
                               if column > .65 and abs(row - y) < .024 and value in {"启用", "禁用"}}
                    if len(choices) == 1:
                        values[name] = choices.pop()
            if len(values) == len(CAMERA):
                break
            if page < 11:
                await game.scroll(1330, x=.55, y=.68)
    finally:
        # This also covers a failure while identifying the initial tab.
        # Settings can return to either the phone menu or the world.
        await game.ensure_map()
    if len(values) != len(CAMERA):
        raise TaskError("heist_camera_unreadable", "未读清粉爪所需的两个镜头设置",
                        details={"observed": values, "required": CAMERA})
    if values != CAMERA:
        raise TaskError("heist_camera_mismatch", "粉爪路线需要禁用移动镜头修正并启用按下锁定镜头回正",
                        details={"observed": values, "required": CAMERA})
    return values


async def skip_intro(game, playback, pixels=None):
    if pixels is None:
        pixels = (await game.frame(fresh=True)).pixels
    screen = reference_frame(pixels)
    # SkipDialogTask checks the confirmation before clicking the toolbar again.
    if playback.intro_skip_attempts:
        box = screen[604:724, 1265:1408]
        if any(vision.match(box, name, .8) for name in ("confirm_btn_1", "confirm_btn_2")):
            if await game.find("是否跳过剧情", (.30, .32, .42, .22), fresh=True, contains=True):
                await confirm_story_skip(game, (.52, .55, .22, .14), settle=.4)
                return True
    x, y, w, h = vision.REGIONS["dialog_skip"]
    icon = vision.intro_skip_button(screen[y:y+h, x:x+w])
    if not icon:
        return False
    playback.intro_skip_attempts += 1
    playback.event("intro_skip_click", x=icon[0], y=icon[1], attempt=playback.intro_skip_attempts)
    if playback.intro_skip_attempts == 1:
        await game.tap(*icon, settle=.4)
    else:
        # The cloud cutscene shows a circular progress ring on the skip control.
        # Keep the cursor on it until the hold finishes, including during cancellation.
        bounds = await game.browser.page.locator("#gameVideo video").bounding_box()
        if not bounds:
            raise TaskError("no_video", "剧情跳过时游戏画面不可见")
        mouse = game.browser.page.mouse
        await mouse.move(bounds["x"] + icon[0] * bounds["width"], bounds["y"] + icon[1] * bounds["height"])
        try:
            await mouse.down()
            await asyncio.sleep(1.2)
        finally:
            await mouse.up()
        game.current = None
        await asyncio.sleep(.4)
    return True


async def teleport_to_bank(game):
    await open_leisure(game, "粉爪大劫案")
    await game.wait_text("粉爪总行", (.70, .02, .29, .20))
    await game.click_text("传送", (.70, .79, .29, .19))
    await game.wait_map()


async def ensure_bank_map(game) -> bool:
    """Teleport to the bank entrance before party switching when away from the bank."""
    await game.ensure_map()
    frame = await game.frame(fresh=True)
    if (
        vision.xiaozhi_interaction(frame.pixels)
        or await game.find(["小吱", "小岐"], (.36, .24, .45, .50), contains=True)
        or vision.at_bank_front_steps(frame.pixels)
    ):
        return False
    await teleport_to_bank(game)
    game.ctx.log("粉爪 · 已先传送到粉爪总行，再核对并切换编队")
    return True


async def enter_panel(game, playback, *, at_npc=False, at_bank_front=False):
    if await game.find("粉爪大劫案", ENTRY_TITLE, fresh=True) and await game.find(
            "挑战时间", (.59, .44, .34, .13)):
        return
    option = await game.find("我要参加", JOIN, fresh=True, score=.82)
    if not option:
        await game.ensure_map()
        # The pink option can reappear a few frames after closing the party menu.
        # Read this named interaction before choosing any walking/teleport action.
        deadline = time.monotonic() + 2
        while True:
            frame = await game.frame(fresh=True)
            nearby = vision.xiaozhi_interaction(frame.pixels)
            if nearby or time.monotonic() >= deadline:
                break
            await asyncio.sleep(.12)
        if nearby:
            game.ctx.log("粉爪 · 已看到小吱和交互提示，原地互动")
        elif at_npc:
            try:
                await game.wait_text(["小吱", "小岐"], (.36, .24, .45, .50), contains=True, timeout=5)
            except TaskError as error:
                if error.code != "game_page_not_recognized":
                    raise
                raise TaskError("heist_npc_unconfirmed", "已回到大世界，未确认小吱在旁，停止开下一轮") from error
            game.ctx.log("粉爪 · 已确认小吱在旁，原地互动")
        else:
            npc = await game.find(["小吱", "小岐"], (.36, .24, .45, .50), contains=True)
            if not npc:
                if at_bank_front or vision.at_bank_front_steps(frame.pixels):
                    await walk_from_bank_front(game, playback)
                else:
                    await entrance_from_teleport(game, playback)
        if not await playback.wait_until(playback.find_interac, time_out=3):
            raise TaskError("heist_entrance_missing", "未看到小吱处的交互提示")
        await playback.send_key("f", down_time=.08)
        async with asyncio.timeout(18):
            while not option:
                option = await game.find("我要参加", JOIN, fresh=True, score=.82)
                if option:
                    break
                if await game.find("粉爪大劫案", ENTRY_TITLE) and await game.find(
                        "挑战时间", (.59, .44, .34, .13)):
                    return
                await skip_intro(game, playback)
                await asyncio.sleep(.15)
    await game.tap(option.x, option.y, settle=.25)
    async with asyncio.timeout(18):
        while not await game.find("挑战时间", (.59, .44, .34, .13), fresh=True):
            await skip_intro(game, playback)
            await asyncio.sleep(.15)
    await game.wait_text("粉爪大劫案", ENTRY_TITLE, timeout=5)


async def walk_from_bank_front(game, playback):
    from cloud_nte.game.modules.daily.fountain import recenter

    game.ctx.log("粉爪 · 总行入口，核对跑图位和正门朝向")
    await playback.switch_to_runner(check_switched=True)
    await recenter(game)
    for attempt in range(25):
        offset = vision.bank_entrance_offset((await game.frame(fresh=True)).pixels)
        if offset is not None and abs(offset) <= 10:
            break
        if attempt == 24:
            raise TaskError("heist_bank_heading_unconfirmed", "未能对准总行正门雕像，已停止移动")
        dx = 120 if offset is None else max(-100, min(100, round(offset)))
        await game.browser.input.move_relative(dx, 0)
        await playback.sleep(.25)
    game.ctx.log("粉爪 · 已对准总行正门雕像，前往小吱")
    await playback.send_key("w", down_time=10.2)
    await playback.send_key("d", down_time=1.2)
    await playback.sleep(.25)


async def entrance_from_teleport(game, playback):
    await teleport_to_bank(game)
    # The leisure portal always drops at the bank front steps, in any time of
    # day or weather. Walk straight in rather than gating on a single-lighting crop.
    await walk_from_bank_front(game, playback)
    return


async def wait_round_ready(game, playback, *, timeout=90):
    deadline = time.monotonic() + timeout
    seen_play, seen_intro = False, False
    steady_since = None
    while time.monotonic() < deadline:
        pixels = (await game.frame(fresh=True)).pixels
        screen = reference_frame(pixels)
        ready = (vision.on_screen(pixels, "heist_timer", .75)
                 and vision.active_party_slot([screen[y-55:y+56, 1740:1851] for y in SLOT_Y],
                                              [screen[y-10:y+20, 1860:1890] for y in SLOT_Y]) is not None)
        if ready:
            if not seen_play:
                game.ctx.log("粉爪 · 已看到副本计时与队伍 HUD")
                seen_play = True
            steady_since = steady_since or time.monotonic()
            if time.monotonic() - steady_since >= (.2 if seen_intro else 1.0):
                return
        else:
            seen_intro = (await skip_intro(game, playback, pixels)) or seen_intro or seen_play
            steady_since = None
        await asyncio.sleep(.10)
    raise TaskError("heist_entry_unconfirmed", "未确认粉爪场景已加载")


async def enter_round(game, playback, *, at_npc=False, at_bank_front=False):
    playback.intro_skip_attempts = 0
    await enter_panel(game, playback, at_npc=at_npc, at_bank_front=at_bank_front)
    await game.click_text("进入", ENTRY_BUTTON, timeout=6, settle=0)
    playback.intro_skip_attempts = 0
    await wait_round_ready(game, playback)
    game.ctx.log("粉爪 · 接待大厅已就绪，开始按键回放")


async def inside(game):
    return bool(vision.on_screen((await game.frame(fresh=True)).pixels, "heist_timer", .75))


async def retreat_if_inside(game):
    """Release the old scene before a party restore or a new round."""
    await game.browser.input.release()
    if await game.find(["本局用时", "本局藏品价值"], RECEIPT_TITLE, fresh=True, contains=True):
        await game.wait_map(timeout=40)
        return
    in_round = await inside(game)
    prompt = await game.find(EXIT_WORDS, EXIT_DIALOG, contains=True)
    if not prompt:
        cancel = await game.find("暂不撤离", (.26, .62, .26, .18))
        if cancel:
            await game.tap(cancel.x, cancel.y, settle=.3)
            in_round = True
        elif await game.find("使用复活道具", (.30, .16, .40, .17), contains=True):
            await game.press("Escape")
            in_round = await inside(game)
    if not in_round and not prompt:
        option = await game.find("打扰了", (.62, .63, .35, .22), contains=True)
        if option:
            await game.tap(option.x, option.y)
        await game.ensure_map()
        if not await inside(game):
            return
    if not prompt:
        await game.press("Escape", settle=.4)
        await game.wait_text(EXIT_WORDS, EXIT_DIALOG, timeout=6, contains=True)
    await game.click_text(["确认", "确定", "退出"], EXIT_BUTTON, timeout=5)
    for _ in range(3):
        await asyncio.sleep(1.0)
        if not await game.find(EXIT_WORDS, EXIT_DIALOG, fresh=True, contains=True):
            break
        confirm = await game.find(["确认", "确定", "退出"], EXIT_BUTTON)
        if confirm:
            await game.tap(confirm.x, confirm.y, settle=.2)
    await game.wait_map(timeout=35)
    if await inside(game):
        raise TaskError("heist_exit_unconfirmed", "副本退出未确认，已停止后续粉爪操作")


def settlement_amount(hits, *, require_cash_label=False, min_score=.85):
    label = "本局收益" if require_cash_label else ""
    amounts = [value for hit in hits if hit.score >= min_score
               and (match := re.fullmatch(label + r"[xX×]?([\d,.]+)", normalized_text(hit.text)))
               and (value := integer_amount(match[1])) is not None]
    return amounts[0] if len(amounts) == 1 else None


async def settlement_row_amount(game, label, region, right, width):
    """Read the value beside this label while the settlement panel slides into place."""
    hits = await game.texts(region)
    labels = [hit for hit in hits if hit.score >= .75 and hit.x < right and normalized_text(hit.text) == label]
    if len(labels) != 1:
        return None
    y = labels[0].y
    cells = [hit for hit in hits if right <= hit.x <= right + width and abs(hit.y - y) <= .020]
    amount = settlement_amount(cells)
    if amount is not None:
        return amount
    # A separate crop can keep the currency icon out of a joined OCR result.
    narrow = await game.texts((right, y - .020, width, .040))
    weak = settlement_amount(cells, min_score=.78)
    if weak is not None:
        return weak if settlement_amount(narrow, min_score=.78) == weak else None
    return settlement_amount(narrow)


async def wait_settlement(game):
    deadline = time.monotonic() + 20
    first_seen = None
    confirmed = False
    while time.monotonic() < deadline:
        frame = await game.frame(fresh=True)
        if await game.find(["本局用时", "本局藏品价值"], RECEIPT_TITLE, contains=True):
            return
        button = vision.extraction_confirm(frame.pixels) if not confirmed else None
        if button:
            first_seen = first_seen or time.monotonic()
            if time.monotonic() - first_seen >= .25:
                await asyncio.sleep(.1)
                await game.tap(*button, settle=0)
                confirmed = True
                game.ctx.log("粉爪 · 已点击撤离二次确认")
        else:
            first_seen = None
        await asyncio.sleep(.1)
    raise TaskError("heist_receipt_missing", "撤离确认后未读到结算标题",
                    details={"second_confirm_clicked": confirmed})


async def extract(game):
    await game.wait_text("安全撤离", (.16, .12, .66, .34), contains=True, timeout=5)
    await asyncio.sleep(1)  # AutoHeistTask.exit_heist lets the preview settle.
    button = await game.wait_text("确认撤离", EXTRACT_BUTTON, timeout=5)
    try:
        await game.tap(button.x, button.y, settle=.2)
        await wait_settlement(game)
        evidence = await game.capture_evidence(f"heist_settlement_{time.time_ns()}", fresh=False)
    except TaskError as error:
        if error.status == "waiting_login":
            raise
        raise TaskError("heist_extract_unconfirmed", "已提交撤离，结算画面未确认",
                        details={"cause": error.code, **error.details}) from error
    rewards = {}
    # The large animated counter first reports a fraction of the payout. Its
    # final smaller label and amount fit in this region together.
    previous_cash = None
    previous_amounts = {}
    for attempt in range(5):
        if attempt:
            await asyncio.sleep(.45)
            await game.frame(fresh=True)
            if not await game.find(["本局用时", "本局藏品价值"], RECEIPT_TITLE, contains=True):
                continue
        for name, label, region, right, width in (
            ("heist_coins", "爪爪币", RECEIPT_COIN_ROWS, .615, .084),
            ("heist_loot_value", "本局藏品价值", RECEIPT_TITLE, .546, .079),
        ):
            if name not in rewards:
                amount = await settlement_row_amount(game, label, region, right, width)
                if amount is not None:
                    if previous_amounts.get(name) == amount:
                        rewards[name] = amount
                    previous_amounts[name] = amount
        cash = settlement_amount(await game.texts((.365, .397, .282, .096)),
                                 require_cash_label=True)
        if cash is not None and cash == previous_cash:
            rewards["heist_cash"] = cash
        if len(rewards) == 3:
            break
        previous_cash = cash
    await observe_incentive(game, "heist_settlement")
    try:
        await asyncio.sleep(1)
        await game.wait_map(timeout=600)
        if await inside(game):
            raise TaskError("heist_exit_unconfirmed", "结算后仍在副本")
    except TaskError as error:
        if error.status == "waiting_login":
            raise
        raise TaskError("heist_extract_unconfirmed", "已看到结算，返回大世界未确认",
                        details={"cause": error.code, "settlement_evidence": evidence}) from error
    return {"reward_source": "settlement", "settled_at": time.time(),
            "settlement_evidence": evidence, **rewards}


async def replay_round(game, roles, *, at_npc=False, at_bank_front=False, stop_after=None, trace=None,
                       max_minutes=None, verify_start=None):
    playback = BrowserHeist(game, roles, stop_after=stop_after, trace=trace, verify_start=verify_start)
    try:
        async with asyncio.timeout(max_minutes * 60 if max_minutes else None):
            async with playback:
                route = HeistPathC(playback) if roles["route"] == "C" else HeistPathB(playback)
                await enter_round(game, playback, at_npc=at_npc, at_bank_front=at_bank_front)
                playback.finish_stage("entry")
                if playback.handoff:
                    playback.handoff.attach(playback)
                await route.lobby_to_lg1()
                await route.lg1_to_lg2()
                await route.lg2_to_extraction()
                if playback.watch_result is not None:
                    await playback.stop_interaction_watch()
            playback.log_round_info("确认撤离与结算")
            rewards = await extract(game)
    except StageReached:
        return {"stages": playback.stages, "stopped_after": stop_after, "round_completed": False}
    except Exception as error:
        context = {"segment": playback.segment, "stages": list(playback.stages), "floor": playback.floor,
                   "interaction": playback.interaction_number, "recent_inputs": list(playback.recent)}
        if isinstance(error, TaskError):
            error.details.update(context)
            raise
        if isinstance(error, TimeoutError):
            raise TaskError("heist_timeout", f"{playback.segment} 等待超时", details=context) from error
        raise TaskError("heist_replay_error", f"{playback.segment} · {error}", details=context) from error
    return {"round_completed": True, "stages": playback.stages + [
        {"stage": "extraction", "floor": 2, "verified": True}], **rewards}


async def record_failure(game, error):
    diagnostic = dict(getattr(error, "details", {}))
    label = f"heist_failure_{time.time_ns()}"
    try:
        async with asyncio.timeout(2):
            diagnostic["evidence"] = await game.capture_evidence(label, required=True)
    except Exception as capture_error:
        # frame() can reject a stalled stream. Keep the visible game surface in
        # that case; it documents the failure, never confirms a route boundary.
        diagnostic["evidence_error"] = str(capture_error) or type(capture_error).__name__
        if game.ctx.artifact_dir:
            try:
                async with asyncio.timeout(2):
                    image = await game.browser.frames.capture(game_only=True)
                filename = f"{game.ctx.run_id}_{label}.png"
                (game.ctx.artifact_dir / filename).write_bytes(image)
                diagnostic.update(evidence=filename, evidence_source="last_visible_surface")
            except Exception as error:
                diagnostic["surface_error"] = str(error) or type(error).__name__
    return diagnostic


async def heist(game, routine):
    config = routine.heist
    started_at = time.time()
    deadline = time.monotonic() + config.max_minutes * 60 if config.max_minutes else None
    rounds, failures = [], []
    restore_warning = None
    try:
        teleported = await ensure_bank_map(game)
        async with configured_party(game, config) as roles:
            camera = await verify_camera(game, config.check_camera)
            at_npc = False
            while config.max_rounds is None or len(rounds) + len(failures) < config.max_rounds:
                number = len(rounds) + len(failures) + 1
                started = time.monotonic()
                remaining = (deadline - started) / 60 if deadline else None
                if remaining is not None and remaining <= 0:
                    break
                await game.checkpoint()
                game.ctx.log(f"粉爪 · 开始第 {number} 轮")
                try:
                    result = await replay_round(
                        game,
                        roles,
                        at_npc=at_npc,
                        at_bank_front=teleported and number == 1,
                        max_minutes=remaining,
                    )
                except (TaskError, TimeoutError) as error:
                    if isinstance(error, TaskError) and error.status == "waiting_login":
                        raise
                    code = getattr(error, "code", "heist_timeout")
                    game.ctx.log(f"粉爪 · 第 {number} 轮停止 · {code} · {error}")
                    failures.append({"round": number, "code": code, "reason": str(error),
                                     "seconds": time.monotonic() - started,
                                     "diagnostic": await record_failure(game, error)})
                    another = config.max_rounds is None or number < config.max_rounds
                    if config.continue_on_failure and another and code in {
                        "heist_route_interrupted", "heist_timeout", "heist_entry_unconfirmed"
                    }:
                        try:
                            await retreat_if_inside(game)
                            at_npc = bool(getattr(error, "details", {}).get("stages"))
                        except (TaskError, TimeoutError) as recovery:
                            if isinstance(recovery, TaskError) and recovery.status == "waiting_login":
                                raise
                            failures[-1]["return_error"] = str(recovery)
                            game.ctx.log(f"粉爪 · 第 {number} 轮返回大世界未确认 · {recovery}")
                            break
                        continue
                    break
                finally:
                    if getattr(game.ctx, "ocr_profile", None) == "low_cpu":
                        release_unused_working_memory()
                settled = {"round": number, "seconds": time.monotonic() - started, **result}
                at_npc = True
                rounds.append(settled)
                game.ctx.emit({"type": "heist_round", "message": f"粉爪 · 第 {number} 轮已确认安全撤离",
                               "details": settled})
    except TaskError as error:
        if error.code != "party_restore_unconfirmed" or not (rounds or failures):
            raise
        restore_warning = {"code": error.code, "message": str(error), **error.details}
        game.ctx.emit({"type": "log", "level": "warning",
                       "message": f"粉爪 · 已撤离 {len(rounds)} 轮；收尾警告：{error}"})
    details = {"rounds": rounds, "failures": failures, "attempted_rounds": len(rounds) + len(failures),
               "started_at": started_at, "elapsed_seconds": time.time() - started_at,
               "camera": camera, "route": config.route}
    if restore_warning:
        details["restore_warning"] = restore_warning
    if failures:
        return StepResult("partial" if rounds else "failed",
                          f"尝试 {len(rounds) + len(failures)} 轮，已撤离 {len(rounds)} 轮，失败 {len(failures)} 轮", False, details)
    if config.max_rounds is not None and len(rounds) < config.max_rounds:
        return StepResult("partial", f"已撤离 {len(rounds)} 轮，达到模块时限", False, details)
    message = f"粉爪完成 {len(rounds)} 轮" + ("，原队伍恢复待确认" if restore_warning else "")
    return complete(message, **details)
