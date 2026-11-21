"""Local, observation-driven skill scheduling; no guessed successful casts."""

from dataclasses import dataclass, field

from cloud_nte.planning.combat_profiles import CharacterProfile, resolve_profiles


@dataclass
class SlotState:
    name: str
    profile: CharacterProfile
    last_seen: float = -1
    health: float = 1
    next_e: float = 0
    next_q: float = float("inf")
    last_e: float = -100
    last_q: float = -100
    q_lock: float = 0
    burst_until: float = 0
    e_was_unavailable: bool = False
    e_recovered: bool = False
    last_left: float = -100


@dataclass(frozen=True)
class Decision:
    kind: str
    key: str
    reason: str
    slot: int | None = None
    hold_seconds: float = 0.06
    cause: str = "normal"


@dataclass
class ReactionHandoff:
    source: int
    scheduled_at: float
    scheduled_frame: float
    deadline: float
    e_allowed: bool
    e_sent: bool = False
    input_finished_at: float = 0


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
    audio_active: bool = False
    audio_hit: bool = False
    last_dodge: float = 0
    dodge_count: int = 0
    enhanced_used: bool = False
    non_dodge_inputs: int = 0
    settle_until: float = 0
    profile_metadata: dict = field(init=False)
    reaction_handoff: ReactionHandoff | None = None
    reaction_latched: bool = False
    pending_switch_cause: str = "normal"
    reaction_window: ReactionHandoff | None = None
    switch_blocked_until: dict[int, float] = field(default_factory=dict)
    last_skill: tuple[int, str, float] | None = None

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
        if hud.cycle_full is False:
            self.reaction_latched = False
            self.reaction_window = None
        damaged = (
            self.active == current
            and not hud.health_approximate
            and state.health - hud.health_ratio >= 0.04
        )
        if self.last_dodge == 0:
            self.last_dodge = now
        if self.active != current:
            if self.pending_switch == current and self.pending_switch_cause == "reaction":
                self.reaction_latched = True
            if self.active in self.slots:
                self.slots[self.active].last_left = now
            self.active, self.entered_at = current, now
            self.served.clear()
            self.enhanced_used = False
            self.reaction_handoff = None
            self.reaction_window = None
            self.last_skill = None
        state.health, state.last_seen = hud.health_ratio, now
        if not hud.skill.ready:
            state.e_was_unavailable = True
        elif state.e_was_unavailable:
            state.e_recovered = True
        for reading, attribute in ((hud.skill, "next_e"), (hud.ultimate, "next_q")):
            # A dark Q with no readable cooldown may be energy-starved. Time
            # passing while off-field does not establish that it became ready.
            if attribute == "next_q" and not reading.ready and reading.cooldown is None:
                state.next_q = float("inf")
                continue
            remaining = (
                reading.cooldown
                if reading.cooldown is not None
                else (0 if reading.ready else state.profile.cooldown_recheck_seconds)
            )
            setattr(state, attribute, now + remaining)
        usable = [
            slot
            for slot in self.slots
            if hud.party_usable[slot - 1] is True
            and (not hud.switch_ready or hud.switch_ready[slot - 1] is True)
            and now >= self.switch_blocked_until.get(slot, 0)
        ]
        if self.pending_switch is not None:
            if current == self.pending_switch:
                self.pending_switch = None
                self.switch_retries = 0
            elif hud.party_usable[self.pending_switch - 1] is False:
                # A teammate can fall or become unavailable during the input's
                # animation. Do not keep reissuing that same switch.
                self.pending_switch = None
                self.switch_retries = 0
            elif now - self.switch_sent_at < 2.5:
                if now - self.switch_sent_at < 0.35 or now < self.settle_until:
                    return Decision("wait", "", "等待换人画面确认")
                return Decision(
                    "attack",
                    "attack",
                    "换人尚未确认，当前角色短普攻继续观察",
                    current,
                    cause="switch_wait",
                )
            elif self.pending_switch not in usable:
                # A dim switch key during the transition is not a failed switch.
                # Wait for the avatar first; only defer once the confirmation
                # window expires, without retrying an unavailable target.
                self.switch_blocked_until[self.pending_switch] = now + 1
                self.pending_switch = None
                self.switch_retries = 0
                return Decision(
                    "attack",
                    "attack",
                    "换人暂未开放，当前角色继续战斗",
                    current,
                    cause="switch_deferred",
                )
            elif self.switch_retries < 2:
                return Decision(
                    "switch",
                    str(self.pending_switch),
                    "换人尚未生效，等待动作结束后有限重试",
                    self.pending_switch,
                    cause=self.pending_switch_cause,
                )
            else:
                self.switch_blocked_until[self.pending_switch] = now + 5
                self.pending_switch = None
                self.switch_retries = 0
                return Decision(
                    "attack",
                    "attack",
                    "暂时无法切换目标，保留当前角色继续战斗",
                    current,
                    cause="switch_deferred",
                )
        if state.health <= self.config.switch_health_ratio:
            healthier = [
                s for s in usable if s != current and self.slots[s].health > state.health + 0.15
            ]
            if healthier:
                target = max(
                    healthier, key=lambda s: (self.slots[s].health, -self.slots[s].last_seen)
                )
                return Decision("switch", str(target), "当前角色血量偏低，切换可用队友", target)
        reaction_candidates = (
            [
                slot
                for slot in usable
                if slot != current
                and hud.reaction_ready[slot - 1] is True
                and now - self.slots[slot].last_left >= 1
            ]
            if hud.cycle_full is True and not self.reaction_latched
            else []
        )
        if self.reaction_handoff and not reaction_candidates:
            self.reaction_handoff = None
        if reaction_candidates and self.reaction_handoff is None:
            if self.reaction_window is None:
                self.reaction_window = ReactionHandoff(
                    current, now, hud.observed_at, now + 0.8, hud.skill.ready
                )
            self.reaction_handoff = self.reaction_window
        if self.config.auto_dodge and (
            (self.audio_hit and now - self.last_dodge >= .55)
            or (damaged and now - self.last_dodge >= 1)
            or (
                not self.audio_active and now - self.last_dodge >= self.config.dodge_interval_seconds
                and self.non_dodge_inputs >= 3
                and now >= self.settle_until
            )
        ):
            return Decision(
                "dodge",
                "a" if self.dodge_count % 2 == 0 else "d",
                "音频提示闪避" if self.audio_hit else "受击闪避" if damaged else "节奏闪避",
            )
        if now < self.settle_until and self.last_skill is not None:
            skill_slot, skill_key, skill_at = self.last_skill
            if skill_slot == current:
                reading = hud.skill if skill_key == "e" else hud.ultimate
                min_guard = 0.35 if skill_key == "e" else 0.90
                if (
                    hud.observed_at > skill_at + 0.1
                    and not reading.ready
                    and now >= skill_at + min_guard
                ):
                    self.settle_until = min(self.settle_until, now)
        if now < self.settle_until:
            return Decision("wait", "", "等待技能动作与新画面")
        in_burst = now < state.burst_until
        if self.reaction_handoff:
            handoff = self.reaction_handoff
            at_limit = now - self.entered_at >= state.profile.field_seconds and not in_burst
            if (
                not handoff.e_sent
                and handoff.e_allowed
                and not at_limit
                and hud.skill.ready
                and now - state.last_e >= 0.6
                and now + state.profile.e_hold_seconds + state.profile.e_settle_seconds
                <= handoff.deadline
            ):
                return Decision(
                    "skill",
                    "e",
                    "环合已满，补一次短 E 后换人",
                    current,
                    state.profile.e_hold_seconds,
                    "reaction_finish",
                )
            if hud.observed_at <= max(handoff.scheduled_frame, handoff.input_finished_at):
                return Decision("wait", "", "环合换人前等待新帧核对")
            target = max(
                reaction_candidates,
                key=lambda slot: (
                    self.expected_skills(slot, now),
                    self.slots[slot].profile.priority,
                    now - self.slots[slot].last_seen,
                ),
            )
            return Decision(
                "switch", str(target), "环合已满，切入可触发反应的队友", target, cause="reaction"
            )
        unvisited = [s for s in usable if s != current and self.slots[s].last_seen < 0]
        if unvisited and not in_burst:
            target = max(unvisited, key=lambda s: self.slots[s].profile.priority)
            if self.slots[target].profile.priority > state.profile.priority:
                return Decision("switch", str(target), "先准备队友的辅助与增益技能", target)
        # This guard precedes another E. Neither E refreshes nor attacks extend
        # entered_at. Only an explicitly bounded Q burst can defer this handoff.
        if not in_burst and now - self.entered_at >= state.profile.field_seconds:
            candidates = [
                slot
                for slot in usable
                if slot != current
                and now - self.slots[slot].last_left >= 1
                and (
                    self.slots[slot].last_seen < 0
                    or self.expected_skills(slot, now) > 0
                    or (
                        state.profile.role in {"support", "sub_dps"}
                        and self.slots[slot].profile.role == "main_dps"
                    )
                )
            ]
            if candidates:
                target = max(
                    candidates,
                    key=lambda slot: (
                        self.slots[slot].last_seen < 0,
                        self.expected_skills(slot, now),
                        self.slots[slot].profile.priority,
                        now - self.slots[slot].last_seen,
                    ),
                )
                return Decision(
                    "switch",
                    str(target),
                    "达到最长站场，交给可接技能的队友",
                    target,
                    cause="field_limit",
                )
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
        return Decision("attack", "attack", "短促普攻，等待技能或换人时机", current)

    def expected_skills(self, slot, now):
        state = self.slots[slot]
        return int(state.next_e <= now) + int(max(state.next_q, state.q_lock) <= now)

    def sent(self, decision, now):
        if decision.kind == "switch":
            if self.pending_switch != decision.slot:
                self.pending_switch_cause = decision.cause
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
            if decision.cause == "reaction_finish" and self.reaction_handoff:
                self.reaction_handoff.e_sent = True
                self.reaction_handoff.input_finished_at = now
            self.non_dodge_inputs += 1
            state = self.slots[decision.slot]
            self.last_skill = (decision.slot, decision.key, now)
            self.settle_until = now + (
                state.profile.q_settle_seconds
                if decision.key == "q"
                else state.profile.e_settle_seconds
            )
            if decision.key == "q":
                state.last_q, state.q_lock = now, now + state.profile.ultimate_lock_seconds
                # The pre-cast ready observation has been consumed. The input
                # debounce is not an observed Q cooldown or restored energy.
                state.next_q = float("inf")
                state.burst_until = now + state.profile.burst_seconds
            else:
                state.last_e = now
                state.next_e = max(state.next_e, now + state.profile.cooldown_recheck_seconds)
                state.e_was_unavailable = state.e_recovered = False
                if state.profile.enhanced_e_after_q and "q" in self.served:
                    self.enhanced_used = True
            self.served.add(decision.key)
        elif decision.kind == "attack":
            self.non_dodge_inputs += 1
