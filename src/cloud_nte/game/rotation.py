"""Local, observation-driven skill scheduling; no guessed successful casts."""

from dataclasses import dataclass, field

from cloud_nte.combat_profiles import CharacterProfile, resolve_profiles


@dataclass
class SlotState:
    name: str
    profile: CharacterProfile
    last_seen: float = -1
    health: float = 1
    next_e: float = 0
    next_q: float = 0
    last_e: float = -100
    last_q: float = -100
    q_lock: float = 0
    burst_until: float = 0
    e_was_unavailable: bool = False
    e_recovered: bool = False


@dataclass(frozen=True)
class Decision:
    kind: str
    key: str
    reason: str
    slot: int | None = None
    hold_seconds: float = 0.06


@dataclass
class RotationPlanner:
    names: tuple[str, ...]
    config: object
    slots: dict[int, SlotState] = field(init=False)
    active: int | None = None
    entered_at: float = 0
    served: set[str] = field(default_factory=set)
    pending_switch: int | None = None
    switch_sent_at: float = 0
    switch_retries: int = 0
    last_dodge: float = 0
    dodge_count: int = 0
    enhanced_used: bool = False
    non_dodge_inputs: int = 0
    settle_until: float = 0
    profile_metadata: dict = field(init=False)

    def __post_init__(self):
        profiles, self.profile_metadata = resolve_profiles(
            self.names, self.config.character_profiles
        )
        self.slots = {
            index: SlotState(name, profiles[index]) for index, name in enumerate(self.names, 1)
        }

    def decide(self, hud, now):
        if hud.active_slot not in self.slots or hud.health_ratio is None:
            return Decision("wait", "", "等待清晰的角色与生命值画面")
        current = hud.active_slot
        state = self.slots[current]
        damaged = (
            self.active == current
            and not hud.health_approximate
            and state.health - hud.health_ratio >= 0.04
        )
        if self.last_dodge == 0:
            self.last_dodge = now
        if self.active != current:
            self.active, self.entered_at = current, now
            self.served.clear()
            self.enhanced_used = False
        state.health, state.last_seen = hud.health_ratio, now
        if not hud.skill.ready:
            state.e_was_unavailable = True
        elif state.e_was_unavailable:
            state.e_recovered = True
        for reading, attribute in ((hud.skill, "next_e"), (hud.ultimate, "next_q")):
            remaining = reading.cooldown or (
                0 if reading.ready else state.profile.cooldown_recheck_seconds
            )
            setattr(state, attribute, now + remaining)
        if self.pending_switch is not None:
            if current == self.pending_switch:
                self.pending_switch = None
                self.switch_retries = 0
            elif now - self.switch_sent_at < 2.5:
                return Decision("wait", "", "等待换人画面确认")
            elif self.switch_retries < 2:
                return Decision(
                    "switch",
                    str(self.pending_switch),
                    "换人尚未生效，等待动作结束后有限重试",
                    self.pending_switch,
                )
            else:
                return Decision("switch_failed", "", "换人后未确认目标角色", self.pending_switch)
        usable = [slot for slot in self.slots if hud.party_usable[slot - 1] is True]
        if state.health <= self.config.switch_health_ratio:
            healthier = [
                s for s in usable if s != current and self.slots[s].health > state.health + 0.15
            ]
            if healthier:
                target = max(
                    healthier, key=lambda s: (self.slots[s].health, -self.slots[s].last_seen)
                )
                return Decision("switch", str(target), "当前角色血量偏低，切换可用队友", target)
        if self.config.auto_dodge and (
            (damaged and now - self.last_dodge >= 1)
            or (
                now - self.last_dodge >= self.config.dodge_interval_seconds
                and self.non_dodge_inputs >= 3
                and now >= self.settle_until
            )
        ):
            return Decision(
                "dodge",
                "a" if self.dodge_count % 2 == 0 else "d",
                "受击闪避" if damaged else "节奏闪避",
            )
        if now < self.settle_until:
            return Decision("wait", "", "等待技能动作与新画面")
        in_burst = now < state.burst_until
        unvisited = [s for s in usable if s != current and self.slots[s].last_seen < 0]
        if unvisited and not in_burst:
            target = max(unvisited, key=lambda s: self.slots[s].profile.priority)
            if self.slots[target].profile.priority > state.profile.priority:
                return Decision("switch", str(target), "先准备队友的辅助与增益技能", target)
        for key in state.profile.skill_order:
            reading = hud.skill if key == "e" else hud.ultimate
            if not reading.ready:
                continue
            if key == "q":
                eligible = now >= state.q_lock and "q" not in self.served
            else:
                enhanced = (
                    state.profile.enhanced_e_after_q
                    and "q" in self.served
                    and not self.enhanced_used
                )
                eligible = now - state.last_e >= 0.6 and (
                    "e" not in self.served
                    or (in_burst and state.profile.repeat_e_during_burst)
                    or enhanced
                    or state.e_recovered
                )
            if eligible:
                return Decision(
                    "skill",
                    key,
                    f"{state.name}：{'技能' if key == 'e' else '终结技'}已点亮且无可见冷却",
                    current,
                    state.profile.e_hold_seconds if key == "e" else state.profile.q_hold_seconds,
                )
        # The burst begins at the Q input, which can happen late in a visit.
        # Emergency health switches still take priority above this constraint.
        if not in_burst and now - self.entered_at >= state.profile.field_seconds:

            def expected_ready(slot):
                candidate = self.slots[slot]
                return min(candidate.next_e, max(candidate.next_q, candidate.q_lock)) <= now

            candidates = [
                s
                for s in usable
                if s != current
                and (
                    self.slots[s].last_seen < 0
                    or expected_ready(s)
                    or (
                        state.profile.role in {"support", "sub_dps"}
                        and self.slots[s].profile.role == "main_dps"
                    )
                )
            ]
            if candidates:
                target = max(
                    candidates,
                    key=lambda s: (
                        self.slots[s].last_seen < 0,
                        expected_ready(s),
                        self.slots[s].profile.priority
                        if self.slots[s].last_seen < 0
                        else now - self.slots[s].last_seen,
                    ),
                )
                return Decision("switch", str(target), "切换并重新检查队友技能冷却", target)
        return Decision("attack", "attack", "短促普攻，等待技能或换人时机", current)

    def sent(self, decision, now):
        if decision.kind == "switch":
            self.switch_retries = (
                self.switch_retries + 1 if self.pending_switch == decision.slot else 0
            )
            self.pending_switch, self.switch_sent_at = decision.slot, now
        elif decision.kind == "dodge":
            self.last_dodge = now
            self.dodge_count += 1
            self.non_dodge_inputs = 0
            self.settle_until = now + 0.2
        elif decision.kind == "skill":
            self.non_dodge_inputs += 1
            state = self.slots[decision.slot]
            self.settle_until = now + (
                state.profile.q_settle_seconds
                if decision.key == "q"
                else state.profile.e_settle_seconds
            )
            if decision.key == "q":
                state.last_q, state.q_lock = now, now + state.profile.ultimate_lock_seconds
                state.burst_until = now + state.profile.burst_seconds
            else:
                state.last_e = now
                state.e_was_unavailable = state.e_recovered = False
                if state.profile.enhanced_e_after_q and "q" in self.served:
                    self.enhanced_used = True
            self.served.add(decision.key)
        elif decision.kind == "attack":
            self.non_dodge_inputs += 1
