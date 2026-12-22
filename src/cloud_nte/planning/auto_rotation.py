"""Resolve the same, data-only team plan for previews and live combat."""

from collections.abc import Sequence
from typing import Literal

from pydantic import Field

from cloud_nte.core.catalog_schema import (
    CharacterProfileV2,
    HeavyAttackSpec,
    ProfilesV2Pack,
    Role,
    SynergiesCatalog,
    TeamRules,
    build_alias_map,
    normalize_character_name,
)
from cloud_nte.core.schemas import StrictModel
from cloud_nte.planning.combat_profiles import (
    LEGACY_ALIASES,
    CharacterProfile,
    ProfilePack,
    builtin_profiles,
)

COLORS = dict(zip("光灵咒暗魂相", "白绿红紫蓝黄"))
ROLES = {
    "sustain": "生存",
    "buffer": "增益",
    "support": "辅助",
    "sub_dps": "副输出",
    "main_dps": "主输出",
    "balanced": "均衡",
}


class SlotPlan(CharacterProfile):
    slot: int
    source: Literal["generic", "builtin", "remote", "account"]
    role: Role = "balanced"
    variant: str | None = None
    element: str | None = None
    color: str | None = None
    tags: list[str] = Field(default_factory=list)
    heavy_attack: HeavyAttackSpec | None = None
    jump_attack: bool = False
    quick_swap_after_skills: bool = False
    prefer_reaction_entry: bool = False
    reaction_weight: float = 0


class TeamPlan(StrictModel):
    slot_plans: list[SlotPlan]
    opening_order: list[int]
    active_reactions: list[str]
    summary_lines: list[str]


def team_aliases(profiles, custom=()):
    aliases = build_alias_map(profiles)
    for item in [*builtin_profiles().profiles, *custom]:
        aliases.setdefault(normalize_character_name(item.character), item.character)
    for alias, name in LEGACY_ALIASES.items():
        aliases.setdefault(normalize_character_name(alias), name)
    return aliases


def detect_protagonist_candidate(names, elements, alias_map):
    """Only HUD evidence can nominate a nickname. Missing slots are never names."""
    unknown = [
        (i, name.strip())
        for i, name in enumerate(names)
        if name
        and name.strip()
        and not name.startswith("未知槽位")
        and normalize_character_name(name) not in alias_map
    ]
    if len(unknown) == 1:
        index, name = unknown[0]
        if index < len(elements) and elements[index] in ("光", "白"):
            return name
    return None


def merged_profiles(pack):
    remote = {p.character: p for p in pack.profiles} if pack else {}
    for profile in builtin_profiles().profiles:
        remote.setdefault(profile.character, profile)
    return [p.model_dump(mode="json") for p in remote.values()]


def _opening_order(plans, rules, ring):
    remaining = plans.copy()
    order = []
    neighbors = set()

    def rank(p):
        first = (p.role == "sustain" and rules.prioritize_sustain) or (
            p.role == "buffer" and rules.prioritize_buffer
        )
        return (
            first,
            p.source != "generic",
            p.priority + p.reaction_weight + 5 * (p.element in neighbors),
            -p.slot,
        )

    while remaining:
        member = max(remaining, key=rank)
        order.append(member.slot)
        remaining.remove(member)
        neighbors.clear()
        if member.element in ring:
            pos = ring.index(member.element)
            neighbors.update([ring[pos - 1], ring[(pos + 1) % len(ring)]])
    return order


class AutoTeamScheduler:
    @staticmethod
    def plan_team(
        names: Sequence[str],
        *,
        v2_profiles: ProfilesV2Pack | Sequence[CharacterProfileV2] | None = None,
        synergies: SynergiesCatalog | None = None,
        custom_overrides: ProfilePack | None = None,
        protagonist_name: str | None = None,
        preferred_main_dps: str | None = None,
    ) -> TeamPlan:
        if not 1 <= len(names) <= 4:
            raise ValueError("队伍需要 1–4 个槽位")
        profiles = (
            v2_profiles.profiles if isinstance(v2_profiles, ProfilesV2Pack) else v2_profiles or []
        )
        custom = ProfilePack.model_validate(custom_overrides or {})
        aliases = team_aliases(profiles, custom.profiles)
        protagonist = next((p.character for p in profiles if p.is_protagonist), None)

        def canonical(name):
            name = (name or "").strip()
            if protagonist and protagonist_name and name == protagonist_name.strip():
                return protagonist
            return aliases.get(normalize_character_name(name), name)

        remote = {p.character: p for p in profiles}
        builtin = {p.character: p for p in builtin_profiles().profiles}
        overrides = {canonical(p.character): p for p in custom.profiles}
        rules = (
            synergies.team_rules
            if synergies
            else TeamRules(
                demote_extra_main_dps=True,
                prioritize_buffer=True,
                prioritize_sustain=True,
                instant_cycle_weight=1.5,
            )
        )
        colors = synergies.element_color_map if synergies else COLORS
        plans = []
        for slot, raw in enumerate(names, 1):
            name = canonical(raw) or f"未知槽位{slot}"
            base, item, override = builtin.get(name), remote.get(name), overrides.get(name)
            data = {"slot": slot, "character": name, "source": "generic"}
            if not name.startswith("未知槽位"):
                if item:
                    data.update(
                        item.model_dump(include=set(SlotPlan.model_fields)),
                        source="remote",
                        color=colors[item.element],
                    )
                elif base:
                    data.update(base.model_dump(), source="builtin")
                if override:
                    data.update(
                        override.model_dump(exclude_unset=True), source="account", character=name
                    )
            plans.append(SlotPlan.model_validate(data))

        mains = [p for p in plans if p.role == "main_dps"]
        primary = max(
            mains,
            key=lambda p: (p.character == canonical(preferred_main_dps), p.priority),
            default=None,
        )
        notes = []
        for plan in plans:
            item = remote.get(plan.character)
            patch = {}
            if plan.role == "main_dps" and (rules.demote_extra_main_dps or plan is primary):
                role = "main_dps" if plan is primary else "sub_dps"
                variant = "as_" + role
                if item and variant in item.role_variants and plan.source != "account":
                    patch = {**item.role_variants[variant], "role": role, "variant": variant}
                elif role == "sub_dps":
                    patch = {
                        "role": role,
                        "field_seconds": min(plan.field_seconds, 4.5),
                        "burst_seconds": min(plan.burst_seconds, 4.5),
                    }
                if role == "sub_dps":
                    notes.append(
                        f"{primary.character}负责主输出，{plan.character}改打副输出，驻场 {patch.get('field_seconds', plan.field_seconds):g} 秒。"
                    )
            values = {
                **plan.model_dump(),
                **{k: v for k, v in patch.items() if k in SlotPlan.model_fields},
            }
            if (base := builtin.get(plan.character)) and base.mechanics:
                values["mechanics"] = {**values["mechanics"], **base.mechanics}
            weight = rules.instant_cycle_weight if "instant_cycle" in plan.tags else 0
            values["reaction_weight"] = weight + int(values["prefer_reaction_entry"])
            plans[plan.slot - 1] = SlotPlan.model_validate(values)

        elements = {p.element for p in plans}
        reactions = (
            [r.name for r in synergies.reactions if elements.issuperset(r.elements)]
            if synergies
            else []
        )
        order = _opening_order(plans, rules, synergies.element_ring if synergies else list(colors))
        opening = " → ".join(f"{i} 号 {plans[i - 1].character}" for i in order)
        lines = [f"建议顺序为 {opening}。", *notes]
        for i in order:
            p = plans[i - 1]
            if p.source == "generic":
                lines.append(f"{i} 号 {p.character}使用通用策略，按技能亮起、血量和环合状态换人。")
                continue
            skills = " → ".join(k.upper() for k in p.skill_order)
            swap = (
                "可用技能放完就换人"
                if p.quick_swap_after_skills
                else f"通常驻场 {p.field_seconds:g} 秒"
            )
            lines.append(f"{p.character}负责{ROLES[p.role]}，按 {skills} 施放已就绪技能，{swap}。")
        if reactions:
            lines.append("队伍可触发" + "、".join(reactions) + "，环合满时优先切换匹配属性的队友。")
        return TeamPlan(
            slot_plans=plans, opening_order=order, active_reactions=reactions, summary_lines=lines
        )
