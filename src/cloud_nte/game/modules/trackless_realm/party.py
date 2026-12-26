"""Allocate complete teams jointly, then resolve rotations for the chosen four slots."""

from dataclasses import dataclass
from itertools import combinations, permutations, zip_longest
from typing import Literal

from pydantic import Field

from cloud_nte.core.catalog_schema import ProfilesV2Pack, SynergiesCatalog, normalize_character_name
from cloud_nte.planning.auto_rotation import AutoTeamScheduler, TeamPlan, team_aliases
from cloud_nte.planning.combat_profiles import CharacterProfile, ProfilePack, builtin_profiles

from .config import LANE_LABELS, Lane, RealmModel, RosterMember, TracklessRealmConfig
from .snapshot import Lineup, RealmSnapshot


@dataclass(frozen=True)
class Strategy:
    pack: ProfilesV2Pack | None = None
    rules: SynergiesCatalog | None = None
    custom: ProfilePack | None = None
    nickname: str | None = None

    def aliases(self):
        remote = self.pack.profiles if self.pack else []
        aliases = team_aliases(remote, self.custom.profiles if self.custom else [])
        for profile in remote:
            aliases.setdefault(normalize_character_name(profile.id), profile.character)
            if profile.is_protagonist and self.nickname:
                aliases[normalize_character_name(self.nickname)] = profile.character
        return aliases

    def overrides(self, main: str | None) -> ProfilePack:
        custom = self.custom or ProfilePack()
        if not main:
            return custom
        # The scheduler chooses among main DPS profiles. A player's explicit nomination
        # can also promote a generic/support profile without replacing its skill timing.
        overrides = list(custom.profiles)
        for index, item in enumerate(overrides):
            if item.character == main:
                overrides[index] = item.model_copy(update={"role": "main_dps"})
                break
        else:
            overrides.append(CharacterProfile(character=main, role="main_dps"))
        return custom.model_copy(update={"profiles": overrides})

    def plan(self, members, main) -> TeamPlan:
        return AutoTeamScheduler.plan_team(
            members,
            v2_profiles=self.pack,
            synergies=self.rules,
            protagonist_name=self.nickname,
            custom_overrides=self.overrides(main),
            preferred_main_dps=main,
        )


class LaneParty(RealmModel):
    members: Lineup
    preset: int | None
    unchanged: bool
    main: str | None
    score: int
    breakdown: dict[str, int]
    rotation: TeamPlan
    elements: list[str]
    verification: Literal["current", "preset", "unverified", "manual"] = "unverified"
    mismatched_slots: list[int] = Field(default_factory=list)
    verification_message: str = ""


class PartySolution(RealmModel):
    teams: dict[Lane, LaneParty] = Field(default_factory=dict)
    conflicts: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    apply_order: list[Lane] = Field(default_factory=list)


def _application_order(lanes, current, chosen, unresolved=()):
    """Free a member on their original row before assigning them to another row."""
    pending = [k for k in lanes if not chosen[k].unchanged]
    order = []
    while pending:
        ready = next(
            (
                k
                for k in pending
                if all(
                    other == k
                    or (
                        other not in unresolved
                        and set(chosen[k].members).isdisjoint(current[other])
                    )
                    for other in pending
                )
            ),
            None,
        )
        if ready is None:
            return None
        order.append(ready)
        pending.remove(ready)
    return order


@dataclass(frozen=True, slots=True)
class _Candidate:
    members: tuple[str, ...]
    preset: int | None
    unchanged: bool
    score: int


class _Options:
    """Bits denote candidate ranks. Removing four players only needs four intersections."""

    def __init__(self, candidates):
        self.ranked = sorted(
            candidates, key=lambda c: (-c.score, not c.unchanged, c.preset or 7, c.members)
        )
        self.all = (1 << len(self.ranked)) - 1
        by_name = {}
        for rank, candidate in enumerate(self.ranked):
            for name in candidate.members:
                if name not in by_name:
                    by_name[name] = bytearray((len(self.ranked) + 7) // 8)
                by_name[name][rank // 8] |= 1 << (rank % 8)
        self.by_name = {n: int.from_bytes(bits, "little") for n, bits in by_name.items()}

    def first(self, mask: int) -> _Candidate:
        return self.ranked[(mask & -mask).bit_length() - 1]


def _quality(rows):
    scores = [c.score for c in rows]
    return min(scores), sum(scores), sum(c.unchanged for c in rows)


def _preset_allocation(candidates):
    """All distinct preset tuples, at most 6 × 5 × 4. Sharing a member also disqualifies a tuple."""
    lanes = list(candidates)
    by_slot = [{team.preset: team for team in candidates[lane]} for lane in lanes]
    answer = {}
    best = (-1, -1, -1)
    for slots in permutations(range(1, 7), len(lanes)):
        if any(slot not in eligible for slot, eligible in zip(slots, by_slot)):
            continue
        rows = [eligible[slot] for slot, eligible in zip(slots, by_slot)]
        if len({name for row in rows for name in row.members}) != 4 * len(lanes):
            continue
        if (value := _quality(rows)) > best:
            best, answer = value, dict(zip(lanes, rows))
    return answer


def _allocate(candidates: dict[Lane, list[_Candidate]]) -> dict[Lane, _Candidate]:
    """Exact max-min, then total score, then fewest changes. Never relax a lock."""
    if not candidates or not all(candidates.values()):
        return {}
    if all(team.preset is not None for rows in candidates.values() for team in rows):
        return _preset_allocation(candidates)
    lanes = sorted(candidates, key=lambda lane: len(candidates[lane]))
    options = [_Options(candidates[lane]) for lane in lanes]
    for count in range(2, len(lanes) + 1):
        for group in combinations(options, count):
            if len(set().union(*(opt.by_name for opt in group))) < sum(
                len(opt.ranked[0].members) for opt in group
            ):
                return {}
    names = {n: 1 << i for i, n in enumerate(sorted(set().union(*(o.by_name for o in options))))}
    seen = set()
    best = (-1, -1, -1)
    answer = {}

    def search(masks, exclusions):
        nonlocal best, answer
        if exclusions in seen:
            return
        seen.add(exclusions)
        top = [opt.first(mask) for opt, mask in zip(options, masks)]
        bound = _quality(top)
        if bound <= best:
            return
        # If two row maxima share a character, every feasible assignment must
        # omit them from at least one row. Branch on that conflict, not on C(n,4)
        # nearly identical lineups. No conflict means the bound is attained.
        owner = {}
        for index, candidate in enumerate(top):
            for name in candidate.members:
                if name in owner:
                    for row in (index, owner[name]):
                        reduced = masks[row] & ~options[row].by_name[name]
                        if reduced:
                            updated = list(exclusions)
                            updated[row] |= names[name]
                            search([*masks[:row], reduced, *masks[row + 1 :]], tuple(updated))
                    return
                owner[name] = index
        best, answer = bound, dict(zip(lanes, top))

    search([opt.all for opt in options], (0,) * len(lanes))
    return answer


def _safe_alternative(candidates, current, unresolved):
    """Try each release order when the strongest allocation makes a cycle."""
    best = None
    quality = (-1, -1, -1)
    for order in permutations(candidates):
        # An unrecognized partial lineup can only be replaced first. Otherwise
        # another row might take one of its unidentified members.
        if unresolved.difference(order[:1]):
            continue
        options = {}
        for i, lane in enumerate(order):
            later = set().union(*(current[k] for k in order[i + 1 :]))
            options[lane] = [team for team in candidates[lane] if later.isdisjoint(team.members)]
        answer = _allocate(options)
        if answer and (score := _quality(answer.values())) > quality:
            best, quality = answer, score
    return best


def solve_parties(
    config: TracklessRealmConfig, view: RealmSnapshot, strategy: Strategy = Strategy()
) -> PartySolution:
    result = PartySolution()
    remote = strategy.pack.profiles if strategy.pack else []
    custom = strategy.custom.profiles if strategy.custom else []
    aliases = strategy.aliases()

    def canonical(name):
        return aliases.setdefault(normalize_character_name(name), name) if name else None

    profiles = {p.character: p for p in [*builtin_profiles().profiles, *remote]}
    roles = {name: item.role for name, item in profiles.items()}
    roles.update({canonical(p.character): p.role for p in custom if "role" in p.model_fields_set})
    elements = {p.character: p.element for p in remote}
    roster: dict[str, RosterMember] = {}
    user_pool = config.team_pool if config.team_mode == "custom" else None
    excluded = {canonical(n) for n in user_pool.exclude} if user_pool else set()
    for item in [*(user_pool.roster if user_pool else []), *view.roster]:
        name = canonical(item.name)
        if not item.owned or not item.available:
            excluded.add(name)
        roster[name] = item
        if item.element:
            elements[name] = item.element
        if item.role:
            roles[name] = item.role
    presets = {p.slot: tuple(map(canonical, p.members)) for p in view.presets}
    current = {
        lane: tuple(map(canonical, view.lane_info(lane).current or ())) for lane in view.lanes
    }
    if config.team_mode == "game":
        # Never choose, reorder or fill an original team. A missing portrait only
        # affects the corresponding skill profile, not access to the challenge.
        for lane, lineup in current.items():
            members = list(lineup) or [
                f"未知槽位{slot}·{lane}" for slot in view.lane_info(lane).occupied_slots
            ]
            if not members:
                result.conflicts.append(f"{LANE_LABELS[lane]}尚未读取到原队，请在游戏内配队")
                continue
            message = f"直接沿用原队 {len(members)} 人"
            unknown = sum(name.startswith("未知槽位") for name in members)
            if unknown:
                message += f"，{unknown} 个未识别槽位使用通用轮转"
            result.teams[lane] = LaneParty(
                members=members,
                preset=next((n for n, row in presets.items() if row == lineup), None),
                unchanged=True,
                main=None,
                score=0,
                breakdown={},
                rotation=strategy.plan(members, None),
                elements=[elements[n] for n in members if n in elements],
                verification="current",
                verification_message=message,
            )
        return result
    unresolved = {
        lane for lane in view.lanes if not current[lane] and view.lane_info(lane).occupied_slots
    }
    owned = set(roster).union(*presets.values(), *current.values()) - excluded
    pool_names = (
        {canonical(m.name) for m in config.team_pool.roster} & owned
        if user_pool and user_pool.roster
        else owned
    )
    ring = strategy.rules.element_ring if strategy.rules else list("光灵咒暗魂相")
    pairs = {(e, ring[i - 1]) for i, e in enumerate(ring)}
    fixed: dict[Lane, tuple[str, ...]] = {}
    locks: dict[Lane, set[str]] = {}
    for lane in view.lanes:
        team = config.team(lane)
        label = LANE_LABELS[lane]
        locked_slots = [canonical(n) for n in team.members if n]
        if len(set(locked_slots)) != len(locked_slots):
            result.conflicts.append(f"{label}锁定槽位中有重复角色或别名")
        if team.mode == "manual":
            fixed[lane] = tuple(map(canonical, team.members))
        elif team.mode == "keep":
            fixed[lane] = current[lane]
        elif team.mode == "preset":
            fixed[lane] = presets.get(team.preset, ())
        if lane in fixed:
            members = fixed[lane]
            if not members or (
                len(members) != 4
                and (
                    team.mode != "keep"
                    or view.lane_info(lane).occupied_slots != list(range(1, len(members) + 1))
                )
            ):
                result.conflicts.append(
                    f"{label}未读清第 {team.preset} 队的四人"
                    if team.preset
                    else f"{label}未确认当前出战成员，请核对原队槽位与角色列表"
                )
            elif len(set(members)) != len(members):
                result.conflicts.append(f"{label}队内有重复角色或别名")
            elif team.preferred_main_dps and canonical(team.preferred_main_dps) not in members:
                result.conflicts.append(f"{label}指定主输出不属于本队")
        required = set(map(canonical, team.locks())).union(fixed.get(lane, ()))
        if unavailable := sorted(required & excluded):
            result.conflicts.append(f"{label}角色不可出战或已排除，{'、'.join(unavailable)}")
        for other, reserved in locks.items():
            if overlap := sorted(reserved & required):
                result.conflicts.append(
                    f"{label}与{LANE_LABELS[other]}角色冲突，{'、'.join(overlap)}"
                )
        locks[lane] = required
    if result.conflicts:
        return result

    def score(lane, members):
        info = view.lane_info(lane)
        attrs = {elements.get(n) for n in members} - {None}
        team_roles = {roles.get(n) for n in members}
        resonance = "".join(info.resonance)
        return {
            "练度": sum((roster[n].level or 0) // 5 for n in members if n in roster),
            "弱点": 12 * sum(elements.get(n) in info.weaknesses for n in members),
            "环合": 7 * sum(a in attrs and b in attrs for a, b in pairs),
            "生存": (24 if info.losses else 14) if "sustain" in team_roles else 0,
            "分工": 10 * int("main_dps" in team_roles) + 5 * int("buffer" in team_roles),
            "共鸣": 6 * sum(bool(elements.get(n)) and elements[n] in resonance for n in members),
            "偏好": 8 * len(preferred[lane].intersection(members)),
        }

    preferred = {lane: set(map(canonical, config.team(lane).prefer)) for lane in view.lanes}
    available_presets = {
        i: row for i, row in presets.items() if not user_pool or i in user_pool.presets
    }
    candidates = {}
    for lane in view.lanes:
        team = config.team(lane)
        label = LANE_LABELS[lane]
        reserved = set().union(*(names for other, names in locks.items() if other != lane))
        slots = tuple(map(canonical, team.members))
        options = []
        matched_by_set = {
            frozenset(row): row for row in [*reversed(available_presets.values()), current[lane]]
        }

        def consider(row, slot=None):
            names = set(row)
            if (
                len(names) != (len(current[lane]) if team.mode == "keep" else 4)
                or names & (excluded | reserved)
                or not names.issuperset(locks[lane])
                or any(n and n != row[i] for i, n in enumerate(slots))
            ):
                return
            if team.require_sustain and not any(roles.get(n) == "sustain" for n in row):
                return
            if slot is None:
                eligible = presets if team.mode in {"manual", "keep"} else available_presets
                slot = min(
                    (i for i, p in eligible.items() if p == row),
                    key=lambda i: (i not in view.confirmed_presets, i),
                    default=None,
                )
            options.append(
                _Candidate(row, slot, row == current[lane], sum(score(lane, row).values()))
            )

        if lane in fixed:
            consider(fixed[lane], team.preset)
        elif team.pool == "presets":
            for index, row in available_presets.items():
                consider(row, index)
        elif len(pool_names) > 40:
            result.conflicts.append(f"{label}请先将候选角色池缩小至 40 人以内")
        elif locks[lane] <= pool_names and len(locks[lane]) <= 4:
            pool = sorted(pool_names - reserved - locks[lane])
            for rest in combinations(pool, 4 - len(locks[lane])):
                group = frozenset(rest).union(locks[lane])
                row = matched_by_set.get(group)
                if not row or any(n and n != row[i] for i, n in enumerate(slots)):
                    fill = iter(sorted(group.difference(slots)))
                    row = tuple(n or next(fill) for n in slots)
                consider(row)
        if not options:
            reason = (
                "需要生存角色" if team.require_sustain else "缺少可出战的四人或存在跨路角色冲突"
            )
            if team.mode == "auto" and team.pool == "presets" and not available_presets:
                reason = "尚未读取已选预设，请先只读预演或填写账号角色池"
            elif missing := locks[lane] - owned:
                reason = "尚未确认拥有" + "、".join(sorted(missing))
            result.conflicts.append(f"{label}无法配队，{reason}")
        candidates[lane] = options
    if result.conflicts:
        return result
    # A shortage can be specific to a pair of lanes even with three healers
    # in the full roster, e.g. when only one of them is in an allowed preset.
    sustain = {
        lane: {
            name for row in candidates[lane] for name in row.members if roles.get(name) == "sustain"
        }
        for lane in view.lanes
        if config.team(lane).require_sustain
    }
    for size in range(2, len(sustain) + 1):
        for group in combinations(sustain, size):
            members = set().union(*(sustain[lane] for lane in group))
            if len(members) < size:
                labels = "、".join(LANE_LABELS[lane] for lane in group)
                result.conflicts.append(
                    f"{labels}各需生存角色，可用人员仅 {len(members)} 名（{'、'.join(sorted(members))}）"
                )
                return result
    chosen = _allocate(candidates)
    if not chosen:
        result.conflicts.append(
            "、".join(LANE_LABELS[lane] for lane in view.lanes)
            + "之间角色冲突，无法同时组成互不重复的四人队"
        )
        return result
    order = _application_order(view.lanes, current, chosen, unresolved)
    if order is None and any(config.team(k).mode == "auto" for k in view.lanes):
        if alternative := _safe_alternative(candidates, current, unresolved):
            chosen = alternative
            order = _application_order(view.lanes, current, chosen, unresolved)
            result.warnings.append("最高分方案会抽走其他行角色，已改用可安全套用的组合")
    for lane in view.lanes:
        item = chosen[lane]
        main = canonical(config.team(lane).preferred_main_dps)
        if missing := set(item.members) - owned:
            result.warnings.append(f"{LANE_LABELS[lane]}待核实拥有{'、'.join(sorted(missing))}")
        differences = [
            i
            for i, (old, new) in enumerate(zip_longest(current[lane], item.members), 1)
            if current[lane] and old != new
        ]
        if item.unchanged:
            status, message = "current", f"原队 {len(item.members)} 人与槽位顺序一致，直接沿用"
        elif not item.preset:
            status, message = "manual", "没有同序满员预设，请先在游戏内配好同序四人队"
            result.warnings.append(LANE_LABELS[lane] + message)
        elif item.preset not in view.confirmed_presets:
            status, message = "unverified", f"第 {item.preset} 队未完成头像核对，所有行均未套用"
        else:
            status, message = "preset", f"第 {item.preset} 队四槽头像已核实，套用后将复核所有行"
        result.teams[lane] = LaneParty(
            members=list(item.members),
            preset=item.preset,
            unchanged=item.unchanged,
            main=main,
            score=item.score,
            breakdown=score(lane, item.members),
            rotation=strategy.plan(item.members, main),
            elements=[elements[n] for n in item.members if n in elements],
            verification=status,
            verification_message=message,
            mismatched_slots=differences,
        )
    if order is None and unresolved:
        labels = "、".join(LANE_LABELS[lane] for lane in view.lanes if lane in unresolved)
        result.conflicts.append(f"{labels}有未核实的原队角色，无法排除跨路抢人，请先在游戏内核对")
    elif order is None:
        result.conflicts.append("拟套用的队伍会互相抽走原队角色，请在游戏内先完成换位")
    else:
        result.apply_order = order
    return result
