"""Read-only preflight, route traversal, lane combat and verified returns."""

import asyncio
import time

from cloud_nte.core.remote_catalog import load_cached_catalog
from cloud_nte.game.common.results import StepResult, complete, skip
from cloud_nte.runtime.browser import TaskError

from .config import LANE_LABELS, STATIONS, TracklessRealmConfig
from .encounter import SHARED_CLOCK_ALLOWANCE, clear_party, fight_lane
from .navigation import RealmNavigator
from .party import Strategy, solve_parties
from .receipts import RealmJournal, journal_path, team_hash
from .supplies import solve_supplies
from .vision import terminal_grade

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
            raise TaskError("trackless_party", f"{LANE_LABELS[lane]}槽位或出战人员不符，未开战")


def _blockers(config, view, parties, supplies, combat):
    blockers = parties.conflicts + supplies.conflicts
    if view.stars is None:
        blockers.append("未读清入站印鉴，未开始挑战")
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
        self.retest_full_star = getattr(navigator, "retest_full_star", False) is True
        self.journal = None
        self.details = {
            "route": self.config.route,
            "stop_after": self.config.stop_after,
            "team_mode": self.config.team_mode,
            "buff_mode": self.config.buff_mode,
            "max_attempts": self.config.max_attempts,
            "attempts": [],
            "lane_results": [],
            "retest_full_star": self.retest_full_star,
            "skipped_stations": [],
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

    def enough_time(self, view, *, terminal_lanes=None) -> bool:
        # Ordinary lanes share the ten-minute timer. Count their trigger
        # walks separately, without multiplying that timer by the lane count.
        lanes = len(view.lanes)
        battle = max(SHARED_CLOCK_ALLOWANCE, self.combat.timeout_seconds * lanes)
        duration = battle + 30 * lanes + EXIT_RESERVE
        if view.terminal:
            count = len(self.terminal_lanes(view)) if terminal_lanes is None else terminal_lanes
            duration = (max(300, self.combat.timeout_seconds) + 30 + EXIT_RESERVE) * count
        if self.deadline - time.monotonic() < duration:
            return False
        return not view.expires_at or view.expires_at - time.time() > duration

    def begin(self, action, view, **details):
        if not self.enough_time(view):
            raise TaskError("trackless_timeout", "提交前已达到时长或赛期边界，未继续")
        self.journal.record(action, evidence_frame=self.nav.last_frame, **details)

    async def apply_teams(self, view, parties):
        # Direct mode must never call a selection handler. In mixed mode,
        # verify unchanged rows even if they are listed *after* a changed row.
        verified = [lane for lane in view.lanes if parties.teams[lane].unchanged]
        for lane in parties.apply_order:
            team = parties.teams[lane]
            observed = await self.nav.apply_preset(
                lane,
                team.preset,
                before_submit=lambda lane=lane, team=team: self.begin(
                    "apply_preset", view, lane=lane, team_hash=team_hash(team.members)
                ),
            )
            for other in verified:
                if observed.lane_info(other).current != parties.teams[other].members:
                    raise TaskError(
                        "trackless_party", f"{LANE_LABELS[other]}成员被抽走或顺序变化，未开战"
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
            self.journal.observed(
                observed,
                "apply_preset_verified",
                lane=lane,
                team_hash=team_hash(team.members),
                evidence_frame=self.nav.last_frame,
            )

    def terminal_lanes(self, view):
        return [
            lane
            for lane in view.lanes
            if self.retest_full_star
            or (seconds := view.lane_info(lane).record_seconds) is None
            or terminal_grade(seconds) < 3
        ]

    async def terminal_lane(self, view, team, lane, attempt):
        """A terminal row is an independent challenge, record and return journey."""
        old = view.lane_info(lane).record_seconds
        self.phase("combat", f"终点站 · 选择{LANE_LABELS[lane]}，核对原队与分路记录")

        def submit():
            if not self.enough_time(view, terminal_lanes=1):
                raise TaskError("trackless_timeout", "终点站本行余量不足，未开战")
            self.journal.record(
                "challenge",
                lane=lane,
                team_hash=team_hash(team.members),
                evidence_frame=self.nav.last_frame,
                attempt=attempt,
            )

        await self.nav.start(view, lane=lane, before_submit=submit)
        self.journal.record("combat", attempt=attempt, lane=lane, team_hash=team_hash(team.members))
        try:
            result = await fight_lane(
                self.game,
                self.combat,
                self.strategy,
                view.station,
                lane,
                team,
                solo=False,
                following=None,
                terminal=True,
            )
        except TaskError as exc:
            if exc.code != "trackless_defeat":
                raise
            await self.nav.return_after_defeat()
            if not self.nav.world_verified:
                raise TaskError("trackless_exit", "终点站战败后尚未返程")
            self.journal.record("challenge_defeated", lane=lane, attempt=attempt)
            self.details["attempts"].append(
                {"station": view.station, "attempt": attempt, "defeated_lane": lane}
            )
            return view, 0, False

        self.journal.record("lane_cleared", attempt=attempt, lane=lane, wave=result.waves)
        self.phase("score", f"终点站 · 核对{LANE_LABELS[lane]}记录与返程")
        retained = await self.nav.finish()
        if not self.nav.world_verified:
            raise TaskError("trackless_exit", "终点站本行返程尚未确认")
        prompt = self.nav.comparison
        seconds = grade = None
        if prompt and prompt.lane == lane:
            seconds, grade = prompt.result_seconds, prompt.result
        elif not prompt and old is None and self.nav.settlement_seconds is not None:
            seconds = 300 - self.nav.settlement_seconds
            if 0 <= seconds < 300:
                grade = terminal_grade(seconds)
        after = view.model_copy(deep=True, update={"stars": retained})
        if grade and (not prompt or self.nav.comparison_saved):
            after.info[lane].record_seconds = seconds
            self.details["record_overwritten"] |= bool(prompt)
        self.journal.observed(
            after,
            "terminal_verified",
            lane=lane,
            attempt=attempt,
            evidence_frame=self.nav.last_frame,
        )
        self.details["lane_results"].append(
            {
                "station": view.station,
                "attempt": attempt,
                "lane": lane,
                "members": team.members,
                "supply_slot": view.lane_info(lane).supply_slot,
                "waves": result.waves,
                "seconds_left": 300 - seconds if seconds is not None else None,
                "elapsed": result.elapsed,
                "stars": grade,
                "record_seconds": seconds,
                "original_seconds": old,
                "retained_seconds": after.lane_info(lane).record_seconds,
            }
        )
        return after, grade, old is None

    async def run_terminal(self, view, parties):
        first_clear = None
        for attempt in range(1, self.config.max_attempts + 1):
            remaining = self.terminal_lanes(view)
            if not remaining:
                return self.pause("分路用时与终点印鉴不符，未选择已满星行")
            grades = []
            for index, lane in enumerate(remaining):
                if attempt > 1 or index > 0:
                    if not self.enough_time(view, terminal_lanes=len(remaining) - index):
                        return self.pause("终点站已返程，余量不足以继续下一行")
                    view = await self.nav.reopen_terminal(view, first_clear=first_clear)
                    first_clear = None
                self.journal.period.snapshot = view
                view, grade, is_new = await self.terminal_lane(
                    view, parties.teams[lane], lane, attempt
                )
                self.details.update(world_verified=True, record_after=view.stars, stars=view.stars)
                if is_new:
                    first_clear = lane
                grades.append(grade)
            if 0 not in grades:  # Defeats have their own per-lane attempt above.
                self.details["attempts"].append(
                    {
                        "station": view.station,
                        "attempt": attempt,
                        "stars": min(grades) if all(grades) else None,
                        "retained": view.stars,
                    }
                )
            if view.stars == 3 or not self.enough_time(view):
                break
        if all(grades):
            self.details["completed_stations"].append(
                {"station": view.station, "stars": view.stars}
            )
            self.details["stations_cleared"] += 1
        # A cancelled retest leaves the ticket at 3/3, even if this run
        # earned fewer marks or could not read the new score.
        if view.stars < 3 or any(grade != 3 for grade in grades):
            self.details["skipped_stations"].append(view.station)
        if skipped := self.details["skipped_stations"]:
            return self.skip(
                f"已安全返程，第 {', '.join(map(str, skipped))} 站未满星或未通关已跳过"
            )
        self.details["stop_reason"] = "终点站已逐路核分并安全返程"
        return complete(self.details["stop_reason"], **self.details)

    async def run(self):
        config = self.config
        maximum = config.max_stations if config.stop_after == "route" else 1
        requested = config.start.station
        attempt = 1
        previous = None
        visited = 0
        while visited < maximum:
            self.phase("route", "核对站台、环线名称与票头印鉴")
            await self.nav.enter()
            self.details.update(
                season=self.nav.season, ticket_total=list(self.nav.total), world_verified=False
            )
            ticket = await self.nav.select(requested)
            protected = getattr(self.nav, "protected", {})
            self.details["protected_stations"].update(protected)
            if not ticket:
                await self.nav.leave_map()
                self.details["world_verified"] = self.nav.world_verified
                if previous or self.retest_full_star:
                    return self.pause("未找到要复核的站票，未重复提交")
                if requested in protected and config.stop_after == "station":
                    return self.skip(f"第 {requested} 站已满星，已跳过")
                if visited:
                    break
                if requested and not self.nav.guide_only:
                    return self.skip(f"从第 {requested} 站起已满星，已跳过")
                return self.skip("全线已满星，未打开领奖面板")
            if previous and (ticket.number, ticket.stars) != previous:
                return self.pause("再次挑战前站号或上次印鉴发生变化，未重打")
            self.phase("prepare", f"核对第 {ticket.number} 站开放行、预设和补给")
            view = await self.nav.preparation()
            if (view.station, view.stars) != (
                ticket.number,
                ticket.stars,
            ) or (
                requested
                and (
                    ticket.number < requested
                    or (
                        (self.retest_full_star or config.stop_after != "route")
                        and ticket.number != requested
                    )
                )
            ):
                raise TaskError("trackless_identity", "站票与准备页不一致")
            if view.supply_station and not view.terminal and config.use_supplies(view.lanes):
                view = await self.nav.inspect_supplies(view)
            path = journal_path(self.game.browser.profile, self.game.ctx.expected_uid, config.route)
            self.journal = RealmJournal(path, config, view)
            self.details.update(
                station=view.station,
                stars=view.stars,
                record_before=view.stars if attempt == 1 else self.details["record_before"],
                record_after=None,
                open_lanes=view.lanes,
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
            if config.stop_after == "preview":
                if reasons := parties.conflicts + supplies.conflicts:
                    return self.pause("预演发现冲突，" + "。".join(reasons))
                return self.pause(
                    f"第 {view.station} 站已预演 {len(view.lanes)} 路，未套队、开战、消费或领奖",
                    preview=True,
                )
            if view.stars == 3 and not self.retest_full_star:
                return self.skip("本站已满星，已跳过")
            if self.retest_full_star and view.stars != 3:
                return self.pause("调试重测仅允许满星站点，未开战")
            if blockers := _blockers(config, view, parties, supplies, self.combat):
                return self.pause("。".join(blockers))
            if not self.enough_time(view):
                return self.pause("剩余时长不足以完成挑战和安全退场，未开始本站")

            final = view
            if config.team_mode == "custom":
                await self.apply_teams(view, parties)
                final = await self.nav.preparation()
                verify_rows(view, final, parties.teams, view.lanes)
                final = final.model_copy(
                    update={"supplies": view.supplies, "feathers": view.feathers}
                )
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
                        "supply", final, lane=lane, buff_id=pick.selected, planned_cost=pick.cost
                    ),
                )
                if config.team_mode == "custom":
                    verify_rows(final, updated, parties.teams, view.lanes)
                self.journal.observed(
                    updated,
                    "supply_verified",
                    lane=lane,
                    buff_id=pick.selected,
                    planned_cost=pick.cost,
                    evidence_frame=self.nav.last_frame,
                )
                self.details["feathers_spent"] += pick.cost
                final = updated
            if not self.enough_time(view):
                return self.pause("开战前已达到时长边界，未进入挑战")
            if final.terminal:
                return await self.run_terminal(final, parties)
            await self.nav.start(
                final, before_submit=lambda: self.begin("challenge", final, attempt=attempt)
            )
            defeated = None
            for index, lane in enumerate(view.lanes):
                team = parties.teams[lane]
                following = view.lanes[index + 1] if index + 1 < len(view.lanes) else None
                self.phase("combat", f"第 {view.station} 站 · {LANE_LABELS[lane]}交战")
                self.journal.record(
                    "combat", attempt=attempt, lane=lane, team_hash=team_hash(team.members)
                )
                try:
                    result = await fight_lane(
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
                    self.journal.record("challenge_defeated", lane=lane, attempt=attempt)
                    self.details["attempts"].append(
                        {"station": view.station, "attempt": attempt, "defeated_lane": lane}
                    )
                    self.nav.world_verified = False
                    defeated = lane
                    break
                wave = result.waves
                self.details["lane_results"].append(
                    {
                        "station": view.station,
                        "attempt": attempt,
                        "lane": lane,
                        "members": team.members,
                        "supply_slot": final.lane_info(lane).supply_slot,
                        "supply_name": next(
                            (item.name for item in final.supplies if item.equipped == lane), None
                        ),
                        "waves": wave,
                        "seconds_left": result.seconds_left,
                        "elapsed": result.elapsed,
                    }
                )
                self.journal.record("lane_cleared", attempt=attempt, lane=lane, wave=wave)
            if defeated:
                self.phase(
                    "skip", f"第 {view.station} 站{LANE_LABELS[defeated]}未通关，等待自动返程"
                )
                self.details["skipped_stations"].append(view.station)
                await self.nav.return_after_defeat()
                self.details.update(world_verified=self.nav.world_verified, record_after=view.stars)
                if not self.nav.world_verified:
                    return self.pause("尚未核对战败后返程，未继续")
                self.nav.prep = None
                visited += 1
                if view.station == STATIONS[config.route] or visited >= maximum:
                    break
                requested, attempt, previous = view.station + 1, 1, None
                continue
            self.phase("score", "核对新印鉴与离站回执")
            stars = await self.nav.finish()
            if not self.nav.world_verified:
                raise TaskError("trackless_exit", "返程尚未确认")
            comparison = getattr(self.nav, "comparison", None)
            result = comparison.result if comparison else stars
            self.journal.observed(
                final.model_copy(update={"stars": stars}),
                "challenge_verified",
                attempt=attempt,
                evidence_frame=self.nav.last_frame,
            )
            self.details["attempts"].append(
                {"station": view.station, "attempt": attempt, "stars": result, "retained": stars}
            )
            if (seconds := getattr(self.nav, "settlement_seconds", None)) is not None:
                self.details["attempts"][-1]["seconds_left"] = seconds
            self.details.update(
                world_verified=True,
                record_after=stars,
                stars=stars,
                record_overwritten=self.details["record_overwritten"]
                or bool(comparison and stars > view.stars),
            )
            self.nav.prep = None
            if stars < 3 and attempt < config.max_attempts and self.enough_time(view):
                previous = (view.station, stars)
                requested = view.station
                attempt += 1
                continue
            self.details["completed_stations"].append({"station": view.station, "stars": stars})
            self.details["stations_cleared"] += 1
            visited += 1
            if stars < 3 or result != 3:
                self.details["skipped_stations"].append(view.station)
                earned = f"本次 {result}/3" if result is not None else "本次印鉴未读清"
                reason = f"第 {view.station} 站已尝试 {attempt} 次，{earned}，保留 {stars}/3 印鉴，未满星已跳过"
                self.phase("skip", reason)
                if maximum == 1:
                    return self.skip(reason)
            if view.station == STATIONS[config.route] or visited >= maximum:
                break
            if not self.enough_time(view):
                return self.pause("已安全退场，余量不足以继续下一站")
            requested = view.station + 1
            previous = None
            attempt = 1
        if skipped := self.details["skipped_stations"]:
            return self.skip(
                f"已安全退场，第 {', '.join(map(str, skipped))} 站未满星或未通关已跳过"
            )
        self.details.update(stop_reason="已核分并安全退场")
        return complete(
            f"轨外之境已完成 {self.details['stations_cleared']} 站并返回大世界", **self.details
        )


async def trackless_realm(game, routine, *, collect_samples=False, retest_full_star=False):
    config = routine.trackless_realm
    if retest_full_star and (
        retest_full_star is not True
        or getattr(game.ctx, "run_id", None) != "inspection"
        or config.route != "limited"
        or config.start.station is None
        or config.stop_after == "preview"
        or config.team_mode != "game"
        or config.max_attempts != 1
        or config.policy.claim
        or config.policy.feather_budget > 200
        or (
            config.buff_mode != "skip"
            and (config.stop_after != "station" or config.start.station == STATIONS[config.route])
        )
    ):
        raise TaskError("trackless_debug", "满星重测仅限诊断台指定特别路线站号，沿用原队并取消保存")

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
    navigator.retest_full_star = retest_full_star
    navigator.collect_samples = collect_samples and (
        config.stop_after == "preview" or retest_full_star
    )
    task = RealmTask(game, routine, navigator, strategy, deadline)
    try:
        async with asyncio.timeout_at(deadline):
            return await task.run()
    except TimeoutError as exc:
        if task.journal:
            task.journal.record(
                "stopped", stop_reason="trackless_timeout", evidence_frame=navigator.last_frame
            )
        raise TaskError(
            "trackless_timeout", "轨外之境达到时长上限，停止后续操作", details=task.details
        ) from exc
    except TaskError as exc:
        if task.journal and exc.code != "state_unconfirmed":
            task.journal.record("stopped", stop_reason=exc.code, evidence_frame=task.nav.last_frame)
        exc.details = {**task.details, **exc.details}
        raise
    finally:
        await clear_party(game)
