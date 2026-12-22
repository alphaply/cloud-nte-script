"""Typed game tools. All effectful calls pass through one policy and frame gate."""

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from cloud_nte.game.agent.model import AgentError, Parameters
from cloud_nte.game.agent.perception import RISK, Observation
from cloud_nte.game.common.visual import GameFrame


class AutonomyTier(StrEnum):
    SUGGEST = "suggest"
    STEP = "step"
    COPILOT = "copilot"
    AUTO_PLAY = "auto_play"


class RiskLevel(StrEnum):
    SAFE = "safe"
    MODERATE = "moderate"
    CONFIRM = "confirm"


@dataclass(frozen=True)
class Hud(Observation):
    risk: str = ""
    prompt: str = ""
    input_ready: bool = False

    def public(self):
        return dict(
            scene=self.scene,
            risk=self.risk,
            prompt=self.prompt,
            frame_id=self.frame.video_frames,
            input_ready=self.input_ready,
        )


@dataclass
class ToolContext:
    game: Any
    control: Any
    hud: Hud
    previous: GameFrame | None = None
    verify: Callable[[], Awaitable[Hud]] | None = None
    ask: Callable[..., Awaitable[tuple[bool, str]]] | None = None
    valid_until: float = float("inf")

    def check_age(self):
        if time.monotonic() > self.valid_until:
            raise AgentError("旧建议已丢弃，请重新核对现场")


@dataclass
class ToolResult:
    ok: bool
    summary: str
    data: dict = field(default_factory=dict)
    overlay_shapes: list[dict] = field(default_factory=list)
    duration_ms: int = 0
    mutated: bool = False


@dataclass
class Preview:
    shapes: list[dict] = field(default_factory=list)
    risk: str = ""
    point: tuple[float, float] | None = None
    error: str = ""
    safe: bool = False
    target: str = ""

    def matches(self, other):
        # OCR confidence and rectangle edges can jitter without changing the label.
        if (self.risk, self.safe, self.target) != (
            other.risk,
            other.safe,
            other.target,
        ) or other.error:
            return False
        if not self.point or not other.point:
            return self.point == other.point
        return all(abs(a - b) <= 0.002 for a, b in zip(self.point, other.point))


@dataclass(frozen=True)
class ToolSpec:
    name: str
    level: str
    description: str
    params: type[Parameters]
    handler: Callable[[ToolContext, Any, Preview], Awaitable[ToolResult]]
    risk: RiskLevel = RiskLevel.SAFE
    mutated: bool = False
    scenes: tuple[str, ...] = ()
    preview: Callable[[ToolContext, Any], Awaitable[Preview]] | None = None

    def allows(self, scene):
        return not self.scenes or scene in self.scenes


def tool_schema(kind, name, description, params):
    schema = params.model_json_schema()
    schema.pop("title", None)
    fn = dict(name=name, description=description)
    if kind == "anthropic":
        return dict(**fn, input_schema=schema)
    if kind == "gemini":
        # The native parametersJsonSchema accepts JSON Schema, including extra=forbid.
        return dict(**fn, parametersJsonSchema=schema)
    return dict(type="function", function=dict(**fn, parameters=schema))


def approval_reason(spec, args, hud, preview, mode):
    if hud.risk or preview.risk:
        return hud.risk or preview.risk
    if hud.scene == "unknown":
        return "场景或弹窗未确认"
    if RISK.search(str(args.model_dump())):
        return "参数命中敏感操作"
    if spec.risk == RiskLevel.CONFIRM:
        return "此工具始终需要人工确认"
    if mode == AutonomyTier.STEP:
        return "单步模式：每次输入需批准"
    if mode == AutonomyTier.COPILOT and spec.risk != RiskLevel.SAFE and not preview.safe:
        return "协作模式：中风险输入"
    return ""


class ToolRegistry:
    def __init__(self):
        self.specs: dict[str, ToolSpec] = {}
        self.stats: dict[str, dict] = {}

    def register(self, spec: ToolSpec):
        if spec.name in self.specs or not issubclass(spec.params, Parameters):
            raise ValueError("工具名重复或参数类型无效")
        self.specs[spec.name] = spec
        self.stats[spec.name] = dict(count=0, duration_ms=0)

    def schemas(self, provider_kind, scene):
        return [
            tool_schema(provider_kind, s.name, s.description, s.params)
            for s in self.specs.values()
            if s.allows(scene)
        ]

    def describe(self):
        return [
            dict(
                name=s.name,
                level=s.level,
                description=s.description,
                risk=s.risk,
                mutated=s.mutated,
                scenes=s.scenes,
                **self.stats[s.name],
            )
            for s in self.specs.values()
        ]

    def validate(self, name, args, scene):
        spec = self.specs.get(name)
        if not spec or not spec.allows(scene):
            raise AgentError("当前场景不允许该工具")
        try:
            return spec, spec.params.model_validate(args)
        except ValueError:
            raise AgentError("工具参数不符合约束，未执行") from None

    async def execute(self, name, args, context: ToolContext, mode: AutonomyTier):
        mode = AutonomyTier(mode)
        spec, params = self.validate(name, args, context.hud.scene)
        start = time.monotonic()
        preview = await spec.preview(context, params) if spec.preview else Preview()
        context.control.set_overlay(preview.shapes)
        try:
            result = await self._invoke(spec, params, context, preview, mode)
        finally:
            duration = round((time.monotonic() - start) * 1000)
            self.stats[name]["count"] += 1
            self.stats[name]["duration_ms"] += duration
        result.duration_ms = duration
        result.overlay_shapes = result.overlay_shapes or preview.shapes
        context.control.set_overlay(result.overlay_shapes)
        return result

    async def _invoke(self, spec, params, ctx, preview, mode):
        if preview.error:
            return ToolResult(False, preview.error)
        if not spec.mutated:
            return await spec.handler(ctx, params, preview)
        if mode == AutonomyTier.SUGGEST:
            return ToolResult(True, "仅建议，未发送输入", {"suggestion": True})
        ctx.check_age()
        reason = approval_reason(spec, params, ctx.hud, preview, mode)
        if reason:
            if ctx.ask:
                approved, note = await ctx.ask(reason, spec.name, params.model_dump())
            else:
                approved, note = await ctx.control.wait_for_approval(), ""
            if not approved:
                return ToolResult(False, "操作已拒绝，禁止重放", {"reason": note})
        # Never apply permission granted to one scene/target to its replacement.
        if ctx.verify:
            ctx.hud = await ctx.verify()
            if spec.preview:
                latest = await spec.preview(ctx, params)
                if not preview.matches(latest):
                    raise AgentError("目标或风险提示变化，旧建议已丢弃")
                preview = latest
        ctx.check_age()
        result = await spec.handler(ctx, params, preview)
        result.mutated = result.ok
        return result
