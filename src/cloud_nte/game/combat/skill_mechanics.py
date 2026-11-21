"""Bounded special-skill ownership, independent of ordinary rotation and OCR cadence."""

from dataclasses import dataclass

from cloud_nte.planning.combat_profiles import SkillMechanic


@dataclass(frozen=True)
class Choice:
    identity: str
    slot: int | None = None
    available: bool = False
    key: str | None = None
    point: tuple[float, float] | None = None
    auto_submit: bool = False
    confirm_key: str | None = None


@dataclass(frozen=True)
class MechanicReading:
    at: float
    interface: str | None = None
    normal: bool = False
    choices: tuple[Choice, ...] = ()
    selected: str | None = None
    overload: bool = False
    completed_stages: int | None = None
    followup_ready: bool = False
    followup_key: str | None = None
    automatic: bool = False
    combo_feedback: bool = False
    cancel_key: str | None = None


@dataclass(frozen=True)
class MechanicAction:
    kind: str = "wait"
    key: str | None = None
    point: tuple[float, float] | None = None
    reason: str = "等待特殊技能反馈"


class SkillTakeover:
    def __init__(self, spec: SkillMechanic, slot: int, now: float):
        self.spec, self.slot = spec, slot
        self.started_at, self.deadline = now, now + spec.timeout_seconds
        self.phase = "await_interface"
        self.choice = None
        self.entered = False
        self.released = False
        self.selected_confirmed = False
        self.last_input_at = now
        self.normal_frames = 0
        self.last_frame = None
        self.stages = 0
        self.stage_pending = False
        self.stage_inputs = 0
        self.selection_attempts = 0
        self.cancelling = False

    def emergency(self, reading, now):
        if self.cancelling:
            return None
        if reading is None or now - reading.at > 0.4 or not reading.cancel_key:
            return MechanicAction("fail", reason="特殊技能期间生命危险，未核实取消方式，停止输入")
        self.cancelling = True
        self.deadline = min(self.deadline, now + 2)
        self.last_input_at = now
        return MechanicAction("key", key=reading.cancel_key, reason="紧急结束已识别的特殊技能")

    def decide(self, reading, now, usable=()):
        if now >= self.deadline:
            return MechanicAction("fail", reason="特殊技能界面超时，停止本轮并保存诊断")
        if not self.released:
            self.released = True
            return MechanicAction("release", reason="特殊技能接管，释放普通输入")
        if reading is None or now - reading.at > 0.4:
            return MechanicAction()
        if reading.at == self.last_frame:
            return MechanicAction()
        self.last_frame = reading.at
        if self.cancelling:
            self.normal_frames = self.normal_frames + 1 if reading.normal else 0
            return (
                MechanicAction("finish", reason="特殊技能已取消，恢复保命轮换")
                if self.normal_frames >= 2
                else MechanicAction()
            )
        if reading.interface not in (None, self.spec.interface):
            return MechanicAction("fail", reason="出现未注册的特殊界面，未发送猜测按键")
        if reading.interface == self.spec.interface:
            self.entered = True
        if reading.completed_stages is not None:
            if reading.completed_stages < self.stages:
                return MechanicAction("fail", reason="特殊技能阶段回退，画面状态不一致")
            if reading.completed_stages > self.stages:
                self.stages = reading.completed_stages
                self.stage_pending = False
        # Explicit automatic feedback must be observed; absence of a wheel is insufficient.
        if reading.automatic and reading.combo_feedback:
            self.entered = True
            self.selected_confirmed = True
        if reading.choices:
            self.normal_frames = 0
            if self.spec.kind == "staged":
                return MechanicAction("fail", reason="过载阶段出现普通选人轮盘，停止以避免错误合击")
            if self.choice is None:
                options = [
                    c
                    for c in reading.choices
                    if c.available
                    and (c.slot is None or (c.slot <= len(usable) and usable[c.slot - 1] is True))
                ]
                preference = self.spec.preferred_slots
                options.sort(
                    key=lambda c: (
                        0 if c.slot in preference else 1 if c.slot is not None else 2,
                        preference.index(c.slot) if c.slot in preference else c.slot or 5,
                    )
                )
                if not options:
                    return MechanicAction()
                self.choice = options[0]
            current = next(
                (c for c in reading.choices if c.identity == self.choice.identity and c.available),
                None,
            )
            if current is None:
                if self.selection_attempts:
                    return MechanicAction("fail", reason="已选择的特殊技能目标失效")
                self.choice = None
                return MechanicAction()
            if reading.selected == self.choice.identity:
                self.selected_confirmed = True
                if not self.choice.auto_submit and self.phase != "confirming":
                    if not self.choice.confirm_key:
                        return MechanicAction("fail", reason="未核实此选择界面的确认操作")
                    self.phase = "confirming"
                    self.last_input_at = now
                    return MechanicAction(
                        "key", key=self.choice.confirm_key, reason="确认特殊技能选择"
                    )
            elif self.phase not in ("selecting", "confirming") or (
                self.phase == "selecting"
                and now - self.last_input_at > 1.2
                and self.selection_attempts < 2
            ):
                if self.choice.key is None and self.choice.point is None:
                    return MechanicAction("fail", reason="未核实此选择界面的方向或点击操作")
                self.selection_attempts += 1
                self.phase = "selecting"
                self.last_input_at = now
                return MechanicAction(
                    "key" if self.choice.key else "click",
                    key=self.choice.key,
                    point=self.choice.point,
                    reason=f"选择合击目标：{self.choice.identity}",
                )
            return MechanicAction()
        if reading.overload:
            self.entered = True
            self.phase = "overload"
            self.normal_frames = 0
            if reading.automatic:
                return MechanicAction(reason="游戏自动合击，等待阶段反馈")
            if self.stage_pending and now - self.last_input_at > 3:
                return MechanicAction("fail", reason="合击输入后未确认阶段推进，未重复发送")
            if (
                reading.followup_ready
                and not self.stage_pending
                and self.stage_inputs < self.spec.max_stages
                and self.stages < self.spec.max_stages
            ):
                if not reading.followup_key:
                    return MechanicAction("fail", reason="未核实过载阶段的后续技能键")
                self.stage_pending = True
                self.stage_inputs += 1
                self.last_input_at = now
                return MechanicAction("key", key=reading.followup_key, reason="过载阶段追加合击")
            return MechanicAction()
        if reading.combo_feedback:
            self.selected_confirmed = True
        if (
            reading.normal
            and self.entered
            and (self.spec.kind == "staged" or self.selected_confirmed)
        ):
            self.normal_frames += 1
            if self.normal_frames >= 2 and reading.at > self.last_input_at:
                if self.stage_pending:
                    return MechanicAction(
                        "fail", reason="过载已退出，但最后一次合击未确认，停止本轮"
                    )
                return MechanicAction("finish", reason="已确认特殊技能结束，恢复普通战斗")
        else:
            self.normal_frames = 0
        return MechanicAction()
