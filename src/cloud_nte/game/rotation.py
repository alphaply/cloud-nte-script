"""Local, observation-driven skill scheduling; no guessed successful casts."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class RoleProfile:
    order: tuple[str, ...] = ("e", "q")
    setup_priority: int = 10
    field_seconds: float = 4
    burst_seconds: float = 0
    ultimate_lock: float = 3


PROFILES = {
    "伊洛伊": RoleProfile(("e", "q"), 80, 2.5),
    "黑羽": RoleProfile(("e", "q"), 70, 3, ultimate_lock=15),
    "明音凛": RoleProfile(("q", "e"), 50, 2.5, burst_seconds=12, ultimate_lock=20),
    "安魂曲": RoleProfile(("q", "e"), 40, 2.5),
}


@dataclass
class SlotState:
    name: str
    last_seen: float = -1
    health: float = 1
    next_e: float = 0
    next_q: float = 0
    last_e: float = -100
    last_q: float = -100
    q_lock: float = 0

    @property
    def profile(self):
        return PROFILES.get(self.name, RoleProfile())


@dataclass(frozen=True)
class Decision:
    kind: str
    key: str
    reason: str
    slot: int | None = None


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

    def __post_init__(self):
        self.slots = {index: SlotState(name) for index, name in enumerate(self.names, 1)}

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
        for reading, attribute in ((hud.skill, "next_e"), (hud.ultimate, "next_q")):
            setattr(state, attribute, now + (reading.cooldown or (0 if reading.ready else 3)))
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
        unvisited = [s for s in usable if s != current and self.slots[s].last_seen < 0]
        if unvisited:
            target = max(unvisited, key=lambda s: self.slots[s].profile.setup_priority)
            if self.slots[target].profile.setup_priority > state.profile.setup_priority:
                return Decision("switch", str(target), "先准备队友的辅助与增益技能", target)
        in_burst = state.profile.burst_seconds and now - state.last_q < state.profile.burst_seconds
        for key in state.profile.order:
            reading = hud.skill if key == "e" else hud.ultimate
            if not reading.ready:
                continue
            if key == "q":
                eligible = now >= state.q_lock and "q" not in self.served
            else:
                enhanced = state.name == "黑羽" and "q" in self.served and not self.enhanced_used
                eligible = now - state.last_e >= 0.6 and (
                    "e" not in self.served or in_burst or enhanced
                )
            if eligible:
                return Decision(
                    "skill",
                    key,
                    f"{state.name}：{'技能' if key == 'e' else '终结技'}已点亮且无可见冷却",
                    current,
                )
        field_limit = state.profile.burst_seconds if in_burst else state.profile.field_seconds
        if now - self.entered_at >= field_limit:
            candidates = [
                s
                for s in usable
                if s != current
                and (
                    self.slots[s].last_seen < 0
                    or min(self.slots[s].next_e, max(self.slots[s].next_q, self.slots[s].q_lock))
                    <= now
                )
            ]
            if candidates:
                target = max(
                    candidates,
                    key=lambda s: (
                        self.slots[s].last_seen < 0,
                        self.slots[s].profile.setup_priority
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
            self.settle_until = now + (0.7 if decision.key == "q" else 0.35)
            state = self.slots[decision.slot]
            if decision.key == "q":
                state.last_q, state.q_lock = now, now + state.profile.ultimate_lock
            else:
                state.last_e = now
                if state.name == "黑羽" and "q" in self.served:
                    self.enhanced_used = True
            self.served.add(decision.key)
        elif decision.kind == "attack":
            self.non_dodge_inputs += 1
