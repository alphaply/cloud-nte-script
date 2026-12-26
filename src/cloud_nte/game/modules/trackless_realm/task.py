"""T0 read-only preflight and T1 ordinary station execution."""

import asyncio
import time

from cloud_nte.core.remote_catalog import load_cached_catalog
from cloud_nte.game.common.results import StepResult, complete, skip
from cloud_nte.runtime.browser import TaskError

from .config import LANE_LABELS, STATIONS, TracklessRealmConfig
from .encounter import clear_party, fight_lane
from .navigation import RealmNavigator
from .party import Strategy, solve_parties
from .receipts import RealmJournal, journal_path, team_hash
from .supplies import record_permitted, solve_supplies

EXIT_RESERVE = 90


def verify_rows(before, after, teams, lanes):
    if (before.route, before.season, before.station, before.lanes, before.stars) != (
        after.route,
        after.season,
        after.station,
        after.lanes,
        after.stars,
    ):
        raise TaskError("trackless_identity", "套队后站点、赛期或开放行变化")
    if (
        before.presets != after.presets
        or before.supply_station != after.supply_station
        or any(
            before.lane_info(lane).record_seconds != after.lane_info(lane).record_seconds
            for lane in before.lanes
        )
    ):
        raise TaskError("trackless_identity", "套队后预设列表、站点类型或旧成绩变化")
    for lane in lanes:
        if after.lane_info(lane).current != teams[lane].members:
            raise TaskError("trackless_party", f"{LANE_LABELS[lane]}四槽不符或被其他行抽走，未开战")


def _blockers(config, view, parties, supplies, combat):
    blockers = parties.conflicts + supplies.conflicts
    if view.supply_station:
        blockers.append("终点分路和补给仅供预演，未启动挑战")
    if not record_permitted(
        config.policy, has_record=None if view.stars is None else view.stars > 0
    ):
        blockers.append("已有成绩或成绩未读清，未授权覆盖")
    elif view.stars or any(view.lane_info(lane).record_seconds is not None for lane in view.lanes):
        blockers.append("单站验收仅挑战无旧记录的站点")
    if any(pick.selected != pick.previous for pick in supplies.picks.values()):
        blockers.append("当前版本仅预览补给，不会换装或兑换")
    for lane, team in parties.teams.items():
        if not team.unchanged and not team.preset:
            blockers.append(f"{LANE_LABELS[lane]}需先在游戏内配好同序四人队")
        elif not team.unchanged and team.preset not in view.confirmed_presets:
            blockers.append(f"{LANE_LABELS[lane]}第 {team.preset} 队未完成头像核对，所有行均未套用")
    if combat.mode != "automatic":
        blockers.append("单站挑战需要自动战斗策略")
    return blockers


class RealmTask:
    def __init__(self, game, routine, navigator, strategy: Strategy, deadline: float):
        self.game, self.nav = game, navigator
        self.config: TracklessRealmConfig = routine.trackless_realm
        self.combat, self.strategy = routine.combat, strategy
        self.deadline = deadline
        self.journal = None
        self.details = {
            "route": self.config.route,
            "stop_after": self.config.stop_after,
            "completed_stations": [],
            "stations_cleared": 0,
            "feathers_spent": 0,
            "claim_submitted": False,
            "record_overwritten": False,
            "world_verified": False,
        }

    def phase(self, name, message):
        self.game.ctx.emit(
            {
                "type": "task_phase",
                "message": message,
                "details": {"phase": "trackless_" + name, "step": "trackless_realm"},
            }
        )

    def pause(self, reason: str, *, preview=False):
        self.details.update(stop_reason=reason, world_verified=self.nav.world_verified)
        if self.journal:
            self.journal.record(
                "preview" if preview else "paused",
                stop_reason=reason,
                evidence_frame=self.nav.last_frame,
            )
        if preview:
            return complete(reason, **self.details)
        return StepResult("partial", reason, False, self.details)

    def enough_time(self, view) -> bool:
        duration = (self.combat.timeout_seconds + 30) * len(view.lanes) + EXIT_RESERVE
        if self.deadline - time.monotonic() < duration:
            return False
        return view.route == "permanent" or bool(
            view.expires_at and view.expires_at - time.time() > duration
        )

    def begin(self, action, view, **details):
        if not self.enough_time(view):
            raise TaskError("trackless_timeout", "提交前已达到时长或赛期边界，未继续")
        self.journal.begin(action, frame=self.nav.last_frame, **details)

    async def run(self):
        config = self.config
        maximum = config.max_stations if config.stop_after == "route" else 1
        requested = config.start.station
        for attempt in range(maximum):
            self.phase("route", "核对站台、环线名称与票头印鉴")
            await self.nav.enter()
            if attempt and self.details.get("season") != self.nav.season:
                return self.pause("赛期已切换，未运行后续站点")
            self.details.update(
                season=self.nav.season, ticket_total=list(self.nav.total), world_verified=False
            )
            ticket = await self.nav.select(requested)
            if not ticket:
                await self.nav.leave_map()
                self.details.update(world_verified=True, stop_reason="已核实全线满星")
                return (
                    complete("已完成并核对路线", **self.details)
                    if attempt
                    else skip("全线已满星，未打开领奖面板", verified=True, **self.details)
                )
            self.phase("prepare", f"核对第 {ticket.number} 站开放行、预设和补给")
            view = await self.nav.preparation()
            if (view.season, view.station, view.stars) != (
                self.nav.season,
                ticket.number,
                ticket.stars,
            ) or (requested and ticket.number != requested):
                raise TaskError("trackless_identity", "站票与准备页不一致")
            if view.supply_station:
                view = await self.nav.inspect_supplies(view)
            path = journal_path(self.game.browser.profile, self.game.ctx.expected_uid, config.route)
            self.journal = RealmJournal(path, config, view)
            reconciled = self.journal.reconcile()
            self.details.update(
                station=view.station,
                stars=view.stars,
                record_before=view.stars,
                record_after=None,
                open_lanes=view.lanes,
                pending_action=not reconciled,
            )
            parties = await asyncio.to_thread(solve_parties, config, view, self.strategy)
            supplies = solve_supplies(config, view, parties)
            self.details.update(
                parties=parties.model_dump(mode="json"),
                supplies=supplies.model_dump(mode="json"),
                lane_info={k: v.model_dump(mode="json") for k, v in view.info.items()},
                verified_presets=view.confirmed_presets,
            )
            for lane, team in parties.teams.items():
                pick = supplies.picks[lane]
                self.journal.record(
                    "planned",
                    lane=lane,
                    team_hash=team_hash(team.members),
                    buff_id=pick.selected,
                    previous_buff=pick.previous,
                    buff_reasons=pick.reasons,
                    planned_cost=pick.cost,
                    evidence_frame=self.nav.last_frame,
                )
            if not reconciled:
                return self.pause("上次操作结果待核对，未重复提交")
            if config.stop_after == "preview":
                if reasons := parties.conflicts + supplies.conflicts:
                    return self.pause("预演发现冲突，" + "。".join(reasons))
                return self.pause(
                    f"第 {view.station} 站已预演 {len(view.lanes)} 路，未套队、开战、消费或领奖",
                    preview=True,
                )
            if blockers := _blockers(config, view, parties, supplies, self.combat):
                return self.pause("。".join(blockers))
            if not self.enough_time(view):
                return self.pause("剩余时长不足以完成挑战和安全退场，未开始本站")

            verified = []
            for lane in view.lanes:
                team = parties.teams[lane]
                if not team.unchanged:
                    observed = await self.nav.apply_preset(
                        lane,
                        team.preset,
                        before_submit=lambda lane=lane, team=team: self.begin(
                            "apply_preset", view, lane=lane, members=team.members
                        ),
                    )
                    verify_rows(view, observed, parties.teams, [*verified, lane])
                    self.journal.confirm(
                        "apply_preset",
                        lane=lane,
                        members=observed.lane_info(lane).current,
                        frame=self.nav.last_frame,
                        observed=observed,
                    )
                verified.append(lane)
            final = await self.nav.preparation()
            verify_rows(view, final, parties.teams, view.lanes)
            if not self.enough_time(view):
                return self.pause("开战前已达到时长边界，未进入挑战")
            await self.nav.start(final, before_submit=lambda: self.begin("challenge", final))
            for index, lane in enumerate(view.lanes):
                team = parties.teams[lane]
                following = view.lanes[index + 1] if index + 1 < len(view.lanes) else None
                self.phase("combat", f"第 {view.station} 站 · {LANE_LABELS[lane]}交战")
                self.journal.record(
                    "combat", attempt=1, lane=lane, team_hash=team_hash(team.members)
                )
                wave = await fight_lane(
                    self.game,
                    self.combat,
                    self.strategy,
                    view.station,
                    lane,
                    team,
                    solo=len(view.lanes) == 1,
                    following=following,
                )
                self.journal.record("lane_cleared", attempt=1, lane=lane, wave=wave)
            self.phase("score", "核对新印鉴与离站回执")
            stars = await self.nav.finish()
            if not self.nav.world_verified or self.nav.season != view.season:
                raise TaskError("trackless_exit", "返程后赛期或大世界未确认")
            self.journal.confirm("challenge", stars=stars, frame=self.nav.last_frame)
            self.details["completed_stations"].append({"station": view.station, "stars": stars})
            self.details.update(
                stations_cleared=attempt + 1, world_verified=True, record_after=stars
            )
            if stars < 3 or view.station == STATIONS[config.route]:
                break
            if attempt + 1 < maximum and not self.enough_time(view):
                return self.pause("已安全退场，余量不足以继续下一站")
            requested = view.station + 1 if requested else None
            self.nav.prep = None
        self.details.update(stop_reason="已核分并安全退场")
        return complete(
            f"轨外之境已完成 {self.details['stations_cleared']} 站并返回大世界", **self.details
        )


async def trackless_realm(game, routine, *, collect_samples=False):
    config = routine.trackless_realm
    deadline = time.monotonic() + config.max_minutes * 60
    if getattr(game, "session_deadline", None):
        deadline = min(deadline, game.session_deadline - 5)
    catalog = getattr(game.ctx, "remote_catalog", None)
    pack, rules = load_cached_catalog(catalog.parent if catalog else None)
    strategy = Strategy(
        pack, rules, routine.combat.character_profiles, getattr(game.ctx, "protagonist_name", None)
    )
    navigator = RealmNavigator(game, config)
    navigator.aliases = strategy.aliases()
    navigator.collect_samples = collect_samples and config.stop_after == "preview"
    task = RealmTask(game, routine, navigator, strategy, deadline)
    try:
        async with asyncio.timeout_at(deadline):
            return await task.run()
    except TimeoutError as exc:
        if task.journal:
            task.journal.record(
                "stopped", stop_reason="trackless_timeout", evidence_frame=navigator.last_frame
            )
            task.details["pending_action"] = bool(task.journal.period.pending)
        raise TaskError(
            "trackless_timeout", "轨外之境达到时长上限，停止后续操作", details=task.details
        ) from exc
    except TaskError as exc:
        if task.journal and exc.code != "state_unconfirmed":
            task.journal.record("stopped", stop_reason=exc.code, evidence_frame=task.nav.last_frame)
            task.details["pending_action"] = bool(task.journal.period.pending)
        exc.details = {**task.details, **exc.details}
        raise
    finally:
        await clear_party(game)
