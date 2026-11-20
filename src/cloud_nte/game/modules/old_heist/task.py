"""Run the OK-NTE heist recordings from the cloud browser's normal task entry."""

import asyncio
import re
import time
from contextlib import asynccontextmanager

from cloud_nte.browser import TaskError
from cloud_nte.game import party
from cloud_nte.game.combat_hud import portrait_state, reference_frame
from cloud_nte.game.fountain import remember_skip_today
from cloud_nte.game.modules.old_heist.routes import vision, vision_health, vision_lift
from cloud_nte.game.modules.old_heist.lobby_lift import LobbyLiftBoarded
from cloud_nte.game.modules.old_heist.routes.browser import BrowserHeist, StageReached
from cloud_nte.game.modules.old_heist.routes.HeistPathB import HeistPathB
from cloud_nte.game.modules.old_heist.routes.HeistPathC import HeistPathC
from cloud_nte.game.leisure import open_leisure
from cloud_nte.game.results import StepResult, complete
from cloud_nte.game.modules.old_heist.gallery_entry import fight_at_gallery_entry, gallery_map_offset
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


class CloudHeistPathB(HeistPathB):
    async def walk_to_office_stair_safe(self):
        for attempt in range(3):
            await super().walk_to_office_stair_safe()
            frame = await self.task.game.frame(fresh=True)
            if not vision_lift.still_inside_office_stair_door(frame.pixels):
                return
            self.task.event("office_stair_jamb", attempt=attempt + 1)
            if attempt == 2:
                raise TaskError("heist_office_stair_door", "办公层 WP4：两次绕门柱后仍在侧门内")
            self.task.game.ctx.log("粉爪 · 办公层 WP4 仍在侧门内，后退再向右绕开门柱")
            await self.send_key("s", down_time=.60)
            await self.send_key("d", down_time=.86)

    async def walk_out_of_gallery_lift(self):
        self.task.game.ctx.log("粉爪 · 藏品层先出电梯，前往门外红毯")
        await self.switch_to_runner(check_switched=True)
        await super().walk_out_of_gallery_lift()
        await fight_at_gallery_entry(self.task)
        self.log_round_info("LG2 WP1尝试出口1")

    async def wait_at_first_gallery_turn(self):
        deadline = time.monotonic() + 2.80
        await gallery_map_offset(self.task, "first_turn")
        await self.sleep(max(0, deadline - time.monotonic()))

    async def cross_gallery_to_alcove(self):
        if self.task.roles["method"] != "shift":
            return await super().cross_gallery_to_alcove()
        await gallery_map_offset(self.task, "alcove_turn")
        # The settled run reached the niche with this shorter lateral sprint.
        await self.send_key_down("d")
        try:
            await self.sleep(.20)
            await self.send_key("lshift", down_time=.06)
            await self.sleep(1.22)
        finally:
            await self.send_key_up("d")
        await self.sleep(1.59)

    async def cross_reception_aisle(self):
        """Stay on the avoider until the second gate is within reach."""
        await self.send_key_down("w")
        try:
            await self.sleep(.08)
            await self.send_key_down("lshift")
            try:
                await self.sleep(.85)
                await self.send_key("d", down_time=1.15)
                # Clear the desk before angling back from the planters towards the gate.
                await self.sleep(1.70)
                await self.send_key("a", down_time=.35)
            finally:
                await self.send_key_up("lshift")
            await self.send_key("a", down_time=.35)
            await self.sleep(2.0)
        finally:
            await self.send_key_up("w")
        # Shift key-up can precede the end of the burrow. The grille is
        # visible then, while the F prompt is only needed after switching.
        frame = await self.task.game.frame(fresh=True)
        center = vision.framed_security_gate_center(frame.pixels)
        if center is None and not await self.task.force_open_prompt():
            raise TaskError("heist_reception_gate", "绕桌终点未能确认第二道铁栅门")
        self.task.event("reception_gate_reached")
        self.task.game.ctx.log("粉爪 · 已到第二道铁栅门，松开移动和潜行，切早雾后交互")

    async def switch_to_fighter(self, check_switched=False, mode="all_desc"):
        # The two control casts in the Shift lobby recording belong to Sakiri.
        # Resolve her within the configured fighters, independent of preset order.
        slot = self.task.roles.get("sakiri_slot")
        if mode == 1 and self.task.segment == "早雾、大厅前往LG1" and slot is not None:
            return await self.task._begin_character_switch("fighter", [str(slot)], check_switched)
        return await super().switch_to_fighter(check_switched=check_switched, mode=mode)

    async def goto_lg1_skip_Sakiri(self):
        try:
            await super().goto_lg1_skip_Sakiri()
        except LobbyLiftBoarded:
            # run_path now verifies the LG1 floor label before leaving the car.
            return

    async def find_interac(self):
        if getattr(self.task, "door2_just_opened", False):
            self.task.door2_just_opened = False
            return False
        return await self.task.find_interac()


class CloudHeistPathC(HeistPathC):
    """Browser adapter for OK-NTE Route C (残虹 G stealth)."""

    async def goto_lg1_skip_Cankou(self):
        try:
            await super().goto_lg1_skip_Cankou()
        except LobbyLiftBoarded:
            return

    async def clear_current_combat(self):
        if self.task.floor == 0:
            await self.task.clear_and_board_lobby_lift()
            return
        await super().clear_current_combat()

    async def lg1_wp5_Cankou(self):
        self.log_round_info("LG1 WP5 残虹 开始避战路线")
        await self.switch_to_avoider(check_switched=True)
        await self.sleep(0.50)
        await self.perform_avoidance_action()
        await self.sleep(0.10)
        await self.send_key_down("w")
        try:
            await self.sleep(1.00)
            await self.send_key_down("shift")
            await self.sleep(0.30)
            await self.send_key_up("shift")
            await self.sleep(0.30)
            # Release W cleanly when approaching the LG2 lift lock (upstream held W
            # and passed direction="a" without releasing W).
            await self.wait_and_interact(direction="w", is_lock=True, time_out=5.2)
        finally:
            await self.send_key_up("w")
        await self.sleep(0.10)
        await self.send_key_down("w")
        try:
            await self.sleep(0.30)
            await self.wait_and_interact(direction="w")
        finally:
            await self.send_key_up("w")
        await self.task.wait_team_ui_settle()


ROUTES = {"B": CloudHeistPathB, "C": CloudHeistPathC}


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
    if not runner or not avoider or len(fighters) != 2:
        raise TaskError("heist_roles_required", "请选择一个跑图位、一个避战位和两个战斗位")
    if config.route == "C" and (avoider is None or config.avoid_method != "g"):
        raise TaskError("heist_route_avoidance", "路线 C 需要选择残虹所在号位和点按 G")
    if config.route == "C" and members and members[avoider - 1] != "残虹":
        raise TaskError("heist_cankou_required", f"路线 C 的 {avoider} 号避战位需要编入残虹")
    if config.route == "B" and avoider is not None and config.avoid_method == "g":
        raise TaskError("heist_route_avoidance", "路线 B 支持长按 Shift 或长按攻击")
    return {"route": config.route, "runner": runner, "avoider": avoider,
            "fighters": list(fighters), "method": config.avoid_method,
            "floor_delays": {1: config.office_delay_seconds, 2: 0 if config.route == "B" else config.gallery_delay_seconds}}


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
        names = selected["members"]
        roles["party_size"] = len(names)
        roles["sakiri_slot"] = next((s for s in roles["fighters"] if names[s - 1] == "早雾"), None)
        game.ctx.log(f"粉爪 · 队伍 {selected['slot']} · 跑图 {roles['runner']} 号"
                     f" · 避战 {roles['avoider'] or '未选'} · 战斗 {roles['fighters']}")
        if roles["route"] == "B" and roles["avoider"] and roles["method"] == "shift":
            game.ctx.log(f"粉爪 · {roles['avoider']} 号长按 Shift 避战，第一部电梯前两名战斗角色"
                         "依次点按 E，早雾留场跳攻")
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


async def entry_slot_health(game, playback, slot, *, exact=False):
    async def selected():
        return await playback.active_slot() == slot

    if not await selected():
        if not await playback.wait_until(selected, time_out=4, settle_time=.20,
                                         pre_action=lambda: playback.send_key(str(slot), interval=.8)):
            if await playback.revive_dialog():
                await game.press("Escape")
                await game.wait_map(timeout=6)
                return 0.0
            raise TaskError("heist_health_unreadable", f"入场前未确认 {slot} 号位切到台前")

    first = await vision_health.read_health(await playback.tiles(), game.vision, exact=False)
    if not exact and first.active_slot == slot and first.ratio is not None and first.ratio >= .70:
        return first.ratio
    # The numeric label hides the middle of the bar. A 50% estimate can mask
    # HP on either side of the recovery threshold. Confirm against the digits.
    for _ in range(3):
        await playback.sleep(.22)
        second = await vision_health.read_health(await playback.tiles(), game.vision, exact=True)
        if second.active_slot == slot:
            if second.hp is not None:
                return second.ratio
            if (first.active_slot == slot and first.ratio is not None and second.ratio is not None
                    and first.ratio < .20 and second.ratio < .20):
                return second.ratio
            if not exact and second.ratio is not None and second.ratio >= .70:
                return second.ratio
    raise TaskError("heist_health_unreadable", f"入场前未读清 {slot} 号位生命值")


async def prepare_entry_health(game, playback, roles, *, first_round):
    from cloud_nte.game.city import teleport_owner_tower

    slots = list(range(1, roles.get("party_size", 4) + 1))
    slots.remove(roles["runner"])
    slots.append(roles["runner"])
    ratios = {slot: await entry_slot_health(game, playback, slot, exact=first_round) for slot in slots}
    playback.event("entry_health", ratios=ratios.copy())
    game.ctx.log("粉爪 · 入场生命 · " + "，".join(f"{s}号 {r:.0%}" for s, r in sorted(ratios.items())))
    low = [slot for slot in slots if ratios[slot] <= .20 or (first_round and ratios[slot] < 1)]
    if not low:
        return False
    game.ctx.log("粉爪 · 传送至维特海默塔补满生命")
    await teleport_owner_tower(game)
    for slot in slots:
        deadline = time.monotonic() + 15
        while (ratio := await entry_slot_health(game, playback, slot, exact=True)) < 1:
            if time.monotonic() >= deadline:
                raise TaskError("heist_health_not_restored", f"传送后 {slot} 号位生命仍未补满")
            await playback.sleep(1)
        ratios[slot] = ratio
    playback.event("entry_health_recovered", ratios=ratios, recovered_slots=low)
    game.ctx.log("粉爪 · 已核对海默塔恢复，重新前往总行入口")
    return True


async def replay_round(game, roles, *, at_npc=False, stop_after=None, trace=None, first_round=True):
    async with BrowserHeist(game, roles, stop_after=stop_after, trace=trace) as playback:
        if await prepare_entry_health(game, playback, roles, first_round=first_round):
            await entrance_from_teleport(game, playback)
            at_npc = True
        await enter_round(game, playback, at_npc=at_npc)
        route = ROUTES[roles["route"]](playback)
        loot = route.lg2_wp4

        async def loot_checkpoint():
            await loot()
            playback.finish_stage("loot", verified=False)

        route.lg2_wp4 = loot_checkpoint
        try:
            await route.run_path()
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
    async with asyncio.timeout(config.max_minutes * 60):
        async with configured_party(game, config) as roles:
            camera = await verify_camera(game, config.check_camera)
            for number in range(1, config.max_rounds + 1):
                started = time.monotonic()
                try:
                    result = await replay_round(game, roles, first_round=number == 1)
                except (TaskError, TimeoutError) as error:
                    if isinstance(error, TaskError) and error.status == "waiting_login":
                        raise
                    code = getattr(error, "code", "heist_timeout")
                    game.ctx.log(f"粉爪 · 第 {number} 轮停止 · {code} · {error}")
                    failures.append({"round": number, "code": code, "seconds": time.monotonic() - started,
                                     "diagnostic": await record_failure(game, error)})
                    break
                rounds.append({"round": number, "seconds": time.monotonic() - started, **result})
                game.ctx.log(f"粉爪 · 第 {number} 轮已确认安全撤离")
    details = {"rounds": rounds, "failures": failures, "attempted_rounds": len(rounds) + len(failures),
               "started_at": started_at, "elapsed_seconds": time.time() - started_at,
               "camera": camera, "route": config.route}
    if len(rounds) == config.max_rounds:
        return complete(f"粉爪完成 {len(rounds)} 轮", **details)
    return StepResult("partial" if rounds else "failed", "粉爪路线已停止", bool(rounds), details)
