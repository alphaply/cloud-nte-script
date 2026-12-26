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
        or before.terminal != after.terminal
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
    if view.terminal:
        blockers.append("终点分路和补给仅供预演，未启动挑战")
    if not record_permitted(
        config.policy, has_record=None if view.stars is None else view.stars > 0
    ):
        blockers.append("已有成绩或成绩未读清，未授权覆盖")
    elif view.stars == 3 or any(
        view.lane_info(lane).record_seconds is not None for lane in view.lanes
    ):
        blockers.append("满星站与有独立分路成绩的站点不重打")
    for lane, pick in supplies.picks.items():
        if pick.selected != pick.previous and (
            not view.supply_station
            or view.feathers is None
            or view.lane_info(lane).supply_slot != ("occupied" if pick.previous else "empty")
        ):
            blockers.append(f"{LANE_LABELS[lane]}补给库存或装备位未核对，未换装")
    for lane, team in parties.teams.items():
        if team.verification not in {"current", "preset"}:
            blockers.append(LANE_LABELS[lane] + team.verification_message)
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
            "team_mode": self.config.team_mode,
            "buff_mode": self.config.buff_mode,
            "max_attempts": self.config.max_attempts,
            "attempts": [],
            "protected_stations": {},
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

    def skip(self, reason):
        self.details.update(stop_reason=reason, world_verified=self.nav.world_verified)
        if self.journal:
            self.journal.record("skipped", stop_reason=reason, evidence_frame=self.nav.last_frame)
        return skip(reason, verified=True, **self.details)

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

    async def apply_teams(self, view, parties):
        # Direct mode must never call a selection handler. In mixed mode,
        # verify unchanged rows even if they are listed *after* a changed row.
        verified = [lane for lane in view.lanes if parties.teams[lane].unchanged]
        if self.config.team_mode == "game" and len(verified) != len(view.lanes):
            raise TaskError("trackless_party", "沿用原队模式检测到换人计划，未套用")
        for lane in parties.apply_order:
            team = parties.teams[lane]
            observed = await self.nav.apply_preset(
                lane,
                team.preset,
                before_submit=lambda lane=lane, team=team: self.begin(
                    "apply_preset", view, lane=lane, members=team.members
                ),
            )
            verified.append(lane)
            verify_rows(view, observed, parties.teams, verified)
            for other in view.lanes:
                prior = view.lane_info(other).current
                if other not in verified and prior and observed.lane_info(other).current != prior:
                    raise TaskError(
                        "trackless_party", f"{LANE_LABELS[other]}原队被抽走，停止后续套用"
                    )
            observed = observed.model_copy(
                update={"supplies": view.supplies, "feathers": view.feathers}
            )
            self.journal.confirm(
                "apply_preset",
                lane=lane,
                members=observed.lane_info(lane).current,
                frame=self.nav.last_frame,
                observed=observed,
            )

    async def run(self):
        config = self.config
        maximum = config.max_stations if config.stop_after == "route" else 1
        requested = config.start.station
        attempt = 1
        previous = None
        while self.details["stations_cleared"] < maximum:
            self.phase("route", "核对站台、环线名称与票头印鉴")
            await self.nav.enter()
            if self.details.get("season") and self.details["season"] != self.nav.season:
                return self.pause("赛期已切换，未运行后续站点")
            self.details.update(
                season=self.nav.season, ticket_total=list(self.nav.total), world_verified=False
            )
            ticket = await self.nav.select(requested)
            protected = getattr(self.nav, "protected", {})
            self.details["protected_stations"].update(protected)
            if not ticket:
                await self.nav.leave_map()
                self.details["world_verified"] = self.nav.world_verified
                if requested in protected:
                    reason = "已满星" if protected[requested] == 3 else "已有印鉴，未授权覆盖"
                    return self.skip(f"第 {requested} 站{reason}，已跳过")
                if protected:
                    return self.skip("其余未满星站已有记录，未授权覆盖，已跳过")
                if self.details["stations_cleared"]:
                    break
                return self.skip("全线已满星，未打开领奖面板")
            if previous and (ticket.number, ticket.stars) != previous:
                return self.pause("再次挑战前站号或上次印鉴发生变化，未重打")
            self.phase("prepare", f"核对第 {ticket.number} 站开放行、预设和补给")
            view = await self.nav.preparation()
            if (view.season, view.station, view.stars) != (
                self.nav.season,
                ticket.number,
                ticket.stars,
            ) or (requested and ticket.number != requested):
                raise TaskError("trackless_identity", "站票与准备页不一致")
            if (
                config.buff_mode == "preferences"
                and view.supply_station
                and any(config.lanes[lane].buff.mode != "keep" for lane in view.lanes)
            ):
                view = await self.nav.inspect_supplies(view)
            path = journal_path(self.game.browser.profile, self.game.ctx.expected_uid, config.route)
            self.journal = RealmJournal(path, config, view)
            reconciled = self.journal.reconcile()
            self.details.update(
                station=view.station,
                stars=view.stars,
                record_before=view.stars if attempt == 1 else self.details["record_before"],
                record_after=None,
                open_lanes=view.lanes,
                pending_action=not reconciled,
            )
            parties = await asyncio.to_thread(solve_parties, config, view, self.strategy)
            supplies = solve_supplies(config, view, parties, spent=self.details["feathers_spent"])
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
            if view.stars == 3 or (view.stars and not config.policy.allow_record_overwrite):
                return self.skip("本站已满星或未授权覆盖原有印鉴，已跳过")
            if blockers := _blockers(config, view, parties, supplies, self.combat):
                return self.pause("。".join(blockers))
            if not self.enough_time(view):
                return self.pause("剩余时长不足以完成挑战和安全退场，未开始本站")

            await self.apply_teams(view, parties)
            final = await self.nav.preparation()
            verify_rows(view, final, parties.teams, view.lanes)
            final = final.model_copy(update={"supplies": view.supplies, "feathers": view.feathers})
            for lane, pick in supplies.picks.items():
                if not pick.selected or pick.previous == pick.selected:
                    continue
                self.phase("supplies", f"{LANE_LABELS[lane]}核对 {pick.selected} 和羽毛余额")
                updated = await self.nav.apply_supply(
                    final,
                    lane,
                    pick,
                    spent=self.details["feathers_spent"],
                    before_submit=lambda lane=lane, pick=pick, final=final: self.begin(
                        "supply", final, lane=lane, buff_id=pick.selected, cost=pick.cost
                    ),
                )
                verify_rows(final, updated, parties.teams, view.lanes)
                self.journal.confirm(
                    "supply",
                    lane=lane,
                    members=parties.teams[lane].members,
                    observed=updated,
                    frame=self.nav.last_frame,
                )
                self.details["feathers_spent"] += pick.cost
                final = updated
            if not self.enough_time(view):
                return self.pause("开战前已达到时长边界，未进入挑战")
            await self.nav.start(
                final, before_submit=lambda: self.begin("challenge", final, attempt=attempt)
            )
            for index, lane in enumerate(view.lanes):
                team = parties.teams[lane]
                following = view.lanes[index + 1] if index + 1 < len(view.lanes) else None
                self.phase("combat", f"第 {view.station} 站 · {LANE_LABELS[lane]}交战")
                self.journal.record(
                    "combat", attempt=attempt, lane=lane, team_hash=team_hash(team.members)
                )
                try:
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
                except TaskError as exc:
                    if exc.code != "trackless_defeat":
                        raise
                    self.journal.defeat(lane, attempt)
                    self.details["attempts"].append(
                        {"station": view.station, "attempt": attempt, "defeated_lane": lane}
                    )
                    self.nav.world_verified = False
                    return self.skip(
                        f"第 {view.station} 站{LANE_LABELS[lane]}未通关，已跳过。停在结算页，未点击重试"
                    )
                self.journal.record("lane_cleared", attempt=attempt, lane=lane, wave=wave)
            self.phase("score", "核对新印鉴与离站回执")
            stars = await self.nav.finish()
            if not self.nav.world_verified or self.nav.season != view.season:
                raise TaskError("trackless_exit", "返程后赛期或大世界未确认")
            comparison = getattr(self.nav, "comparison", None)
            result = comparison.result if comparison else stars
            self.journal.confirm(
                "challenge",
                stars=stars,
                frame=self.nav.last_frame,
                attempt=attempt,
                discarded_result=result if comparison and result <= view.stars else None,
            )
            self.details["attempts"].append(
                {"station": view.station, "attempt": attempt, "stars": result, "retained": stars}
            )
            self.details.update(
                world_verified=True,
                record_after=stars,
                stars=stars,
                record_overwritten=self.details["record_overwritten"]
                or bool(comparison and stars > view.stars),
            )
            self.nav.prep = None
            if (
                stars < 3
                and attempt < config.max_attempts
                and config.policy.allow_record_overwrite
                and self.enough_time(view)
            ):
                previous = (view.station, stars)
                requested = view.station
                attempt += 1
                continue
            self.details["completed_stations"].append({"station": view.station, "stars": stars})
            self.details["stations_cleared"] += 1
            if stars < 3:
                reason = (
                    f"第 {view.station} 站已尝试 {attempt} 次，保留 {stars}/3 印鉴，未满星已跳过"
                )
                if attempt < config.max_attempts:
                    reason += "。未授权覆盖或剩余时长不足，未再次开战"
                return self.skip(reason)
            if (
                view.station == STATIONS[config.route]
                or self.details["stations_cleared"] >= maximum
            ):
                break
            if not self.enough_time(view):
                return self.pause("已安全退场，余量不足以继续下一站")
            requested = view.station + 1 if config.start.station else None
            previous = None
            attempt = 1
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
            if task.journal.period.pending and task.journal.period.pending.kind == "supply":
                task.details["feathers_pending"] = task.journal.period.pending.cost
        exc.details = {**task.details, **exc.details}
        raise
    finally:
        await clear_party(game)
