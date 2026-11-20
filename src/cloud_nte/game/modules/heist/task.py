"""Run the OK-NTE heist recordings from the cloud browser's normal task entry."""

import asyncio
import re
import time
from contextlib import asynccontextmanager
from itertools import count

from cloud_nte.browser import TaskError
from cloud_nte.game import party
from cloud_nte.game.combat_hud import portrait_state, reference_frame
from cloud_nte.game.fountain import remember_skip_today
from cloud_nte.game.leisure import open_leisure
from cloud_nte.game.modules.heist.routes import vision
from cloud_nte.game.modules.heist.routes.browser import BrowserHeist, StageReached
from cloud_nte.game.modules.heist.routes.HeistPathA import HeistPathA
from cloud_nte.game.modules.heist.routes.HeistPathB import HeistPathB
from cloud_nte.game.modules.heist.routes.HeistPathC import HeistPathC
from cloud_nte.game.results import StepResult, complete
from cloud_nte.game.visual import normalized_text

JOIN = (.65, .36, .30, .23)
ENTRY_TITLE = (.57, .03, .39, .14)
ENTRY_BUTTON = (.60, .76, .34, .19)
EXIT_DIALOG = (.40, .28, .20, .13)
EXIT_BUTTON = (.55, .61, .14, .12)
EXIT_WORDS = ["确认退出", "退出挑战", "退出副本", "放弃挑战", "离开副本"]
EXTRACT_BUTTON = (.51, .64, .20, .12)
RECEIPT_TITLE = (.24, .20, .53, .22)
CAMERA = {"移动镜头修正": "禁用", "按下锁定镜头回正": "启用"}
STOPS = ("elevator1", "elevator2", "loot", "extraction")


ROUTES = {"A": HeistPathA, "B": HeistPathB, "C": HeistPathC}


def resolve_roles(config, members=()):
    def slot(number, name):
        if number is not None:
            if members and number > len(members):
                raise TaskError("heist_party_slot_missing", f"当前编队没有 {number} 号位")
            return number
        if name:
            if name not in members:
                raise TaskError("heist_party_slot_missing", f"编队中未找到{name}，请设置实际号位")
            return members.index(name) + 1

    runner = slot(config.runner_slot, config.runner)
    avoider = slot(config.avoider_slot, config.avoider)
    fighters = config.fighter_slots
    if fighters is None:
        fighters = [slot(None, name) for name in config.fighters]
    if members:
        for fighter in fighters:
            slot(fighter, "")
    if not runner or not 1 <= len(fighters) <= 2:
        raise TaskError("heist_roles_required", "请选择一个跑图位和一至两个战斗位")
    if config.route == "C" and (avoider is None or config.avoid_method != "g"):
        raise TaskError("heist_route_avoidance", "路线 C 需要选择残虹所在号位和点按 G")
    # if config.route == "C" and members and members[avoider - 1] != "残虹":
    # raise TaskError("heist_cankou_required", f"路线 C 的 {avoider} 号避战位需要编入残虹")
    # if config.route == "B" and avoider is not None and config.avoid_method == "g":
    # raise TaskError("heist_route_avoidance", "路线 B 支持长按 Shift 或长按攻击")
    return {"route": config.route, "runner": runner, "avoider": avoider,
            "fighters": list(fighters), "method": config.avoid_method}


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
    except BaseException:
        await party.close_party(game)
        raise
    should_restore = config.restore_party and selected != original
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
    finally:
        if (game.ctx.account_state or {}).get("party_recovery"):
            await party.finish_restore(game)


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


async def skip_intro(game, playback):
    title = (.33, .37, .34, .10)
    # A confirmation can cover the story with its toolbar still visible.
    modal = await game.find("是否跳过剧情", title, contains=True)
    if not modal:
        # Read the video itself. The cloud client's cursor can cover the
        # fast-forward glyph in a page screenshot after the first click.
        tile = (await playback.tiles()).tile("dialog_skip")
        icon = vision.intro_skip_button(tile)
        if not icon:
            return False
        await game.tap(*icon, settle=.4)
        game.ctx.log("粉爪 · 已点击剧情右上角跳过按钮")
        modal = await game.find("是否跳过剧情", title, contains=True, fresh=True)
    if modal:
        await remember_skip_today(game)
        await game.click_text("确认", (.55, .57, .18, .09), timeout=3, settle=.4)
        game.ctx.log("粉爪 · 已确认跳过剧情")
    return True


async def enter_panel(game, playback, *, at_npc=False):
    if await game.find("粉爪大劫案", ENTRY_TITLE, fresh=True) and await game.find(
            "挑战时间", (.59, .44, .34, .13)):
        return
    option = await game.find("我要参加", JOIN, fresh=True, score=.82)
    if not option:
        await game.ensure_map()
        frame = await game.frame(fresh=True)
        if vision.at_bank_front_steps(frame.pixels):
            await walk_from_bank_front(game, playback)
        elif not at_npc and not await game.find(["小吱", "小岐"], (.36, .24, .45, .50)):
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
    from cloud_nte.game.fountain import recenter

    game.ctx.log("粉爪 · 已识别总行正门台阶，回正后从正门前往小吱")
    await playback.switch_to_runner(check_switched=True)
    await recenter(game)
    await playback.send_key("w", down_time=10.2)
    await playback.send_key("d", down_time=1.2)
    await playback.sleep(.25)


async def entrance_from_teleport(game, playback):
    await open_leisure(game, "粉爪大劫案")
    await game.wait_text("粉爪总行", (.70, .02, .29, .20))
    await game.click_text("传送", (.70, .79, .29, .19))
    await game.wait_map()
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
        ready = (vision.on_screen(pixels, "heist_timer", .75)
                 and portrait_state(reference_frame(pixels))[0] is not None)
        if ready:
            if not seen_play:
                game.ctx.log("粉爪 · 已看到副本计时与队伍 HUD")
                seen_play = True
            steady_since = steady_since or time.monotonic()
            if time.monotonic() - steady_since >= (.2 if seen_intro else 1.0):
                return
        else:
            seen_intro = (await skip_intro(game, playback)) or seen_intro or seen_play
            steady_since = None
        await asyncio.sleep(.10)
    raise TaskError("heist_entry_unconfirmed", "未确认粉爪场景已加载")


async def enter_round(game, playback, *, at_npc=False):
    await enter_panel(game, playback, at_npc=at_npc)
    await game.click_text("进入", ENTRY_BUTTON, timeout=6, settle=0)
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


def settlement_amount(hits, *, require_cash_label=False):
    label = "本局收益" if require_cash_label else ""
    matches = [match for hit in hits if hit.score >= .85
               and (match := re.fullmatch(label + r"[xX×]?(\d+(?:,\d{3})*)", normalized_text(hit.text)))]
    return int(matches[0][1].replace(",", "")) if len(matches) == 1 else None


async def extract(game):
    await game.wait_text("安全撤离", (.16, .12, .66, .34), contains=True, timeout=5)
    button = await game.wait_text("确认撤离", EXTRACT_BUTTON, timeout=5)
    try:
        await game.tap(button.x, button.y, settle=.2)
        await game.wait_text(["本局用时", "本局藏品价值"], RECEIPT_TITLE, contains=True, timeout=20)
    except TaskError as error:
        if error.status == "waiting_login":
            raise
        raise TaskError("heist_extract_unconfirmed", "已提交撤离，结算画面未确认",
                        details={"cause": error.code}) from error
    rewards = {}
    # The large animated counter first reports a fraction of the payout. Its
    # final smaller label and amount fit in this region together.
    previous_cash = None
    for _ in range(4):
        await asyncio.sleep(.45)
        cash = settlement_amount(await game.texts((.365, .397, .282, .096), fresh=True),
                                 require_cash_label=True)
        if cash is not None and cash == previous_cash:
            rewards["heist_cash"] = cash
            break
        previous_cash = cash
    evidence = await game.capture_evidence(f"heist_settlement_{time.time_ns()}", fresh=False)
    for name, region in {"heist_coins": (.615, .556, .084, .060),
                         "heist_loot_value": (.546, .316, .079, .059)}.items():
        amount = settlement_amount(await game.texts(region))
        if amount is not None:
            rewards[name] = amount
    try:
        await game.wait_map(timeout=40)
        if await inside(game):
            raise TaskError("heist_exit_unconfirmed", "结算后仍在副本")
    except TaskError as error:
        if error.status == "waiting_login":
            raise
        raise TaskError("heist_extract_unconfirmed", "已看到结算，返回大世界未确认",
                        details={"cause": error.code, "settlement_evidence": evidence}) from error
    return {"reward_source": "settlement", "settled_at": time.time(),
            "settlement_evidence": evidence, **rewards}


async def replay_round(game, roles, *, at_npc=False, stop_after=None, trace=None):
    async with BrowserHeist(game, roles, stop_after=stop_after, trace=trace) as playback:
        await enter_round(game, playback, at_npc=at_npc)
        route = ROUTES[roles["route"]](playback)
        loot = route.lg2_wp4

        async def loot_checkpoint():
            await loot()
            playback.finish_stage("loot", verified=False)

        route.lg2_wp4 = loot_checkpoint
        try:
            await route.run_path()
            if playback.watch_result is not None:
                await playback.stop_interaction_watch()
        except StageReached:
            return {"stages": playback.stages, "stopped_after": stop_after,
                    "round_completed": False}
    rewards = await extract(game)
    return {"round_completed": True, "stages": playback.stages + [
        {"stage": "extraction", "floor": 2, "verified": True}], **rewards}


async def record_failure(game, error):
    diagnostic = dict(getattr(error, "details", {}))
    try:
        async with asyncio.timeout(2):
            diagnostic["evidence"] = await game.capture_evidence(f"heist_failure_{time.time_ns()}")
    except (TimeoutError, TaskError):
        pass
    return diagnostic


async def heist(game, routine):
    config = routine.heist
    started_at = time.time()
    rounds, failures = [], []
    async with asyncio.timeout(config.max_minutes * 60 if config.max_minutes else None):
        async with configured_party(game, config) as roles:
            camera = await verify_camera(game, config.check_camera)
            for number in count(1):
                if config.max_rounds and number > config.max_rounds:
                    break
                await game.checkpoint()
                started = time.monotonic()
                try:
                    result = await replay_round(game, roles)
                except (TaskError, TimeoutError) as error:
                    if isinstance(error, TaskError) and error.status == "waiting_login":
                        raise
                    code = getattr(error, "code", "heist_timeout")
                    game.ctx.log(f"粉爪 · 第 {number} 轮停止 · {code} · {error}")
                    failures.append({"round": number, "code": code, "seconds": time.monotonic() - started,
                                     "diagnostic": await record_failure(game, error)})
                    if not isinstance(error, TaskError) or error.code != "heist_route_interrupted":
                        break
                    await retreat_if_inside(game)
                    continue
                rounds.append({"round": number, "seconds": time.monotonic() - started, **result})
                game.ctx.log(f"粉爪 · 第 {number} 轮已确认安全撤离")
    details = {"rounds": rounds, "failures": failures, "attempted_rounds": len(rounds) + len(failures),
               "started_at": started_at, "elapsed_seconds": time.time() - started_at,
               "camera": camera, "route": config.route}
    if not failures and len(rounds) == config.max_rounds:
        return complete(f"粉爪完成 {len(rounds)} 轮", **details)
    return StepResult("partial" if rounds else "failed", "粉爪路线已停止", bool(rounds), details)
