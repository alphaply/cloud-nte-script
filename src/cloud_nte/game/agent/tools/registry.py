"""Typed game tools. All effectful calls pass through one policy and frame gate."""

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from cloud_nte.game.agent.model import AgentError, Parameters
from cloud_nte.game.agent.perception import RISK, FrameWatchdog, Observation, Observer
from cloud_nte.game.agent.som import SomMap
from cloud_nte.game.common.cloud_editor import editor_state
from cloud_nte.game.common.visual import GameFrame
from cloud_nte.runtime.browser import TaskError

NUMBERED_TOOLS = frozenset({
    "click_mark", "zoom_inspect", "read_hud_state", "click_text", "find_text", "check_frame_delta",
})
PIN_TOOLS = frozenset({"click_point", "finish_task", "wait_ms", "ask_human"})
MAP_TOOLS = PIN_TOOLS | NUMBERED_TOOLS | {"drag", "scroll", "press_key", "highlight_region"}


CONCISE_TOOLS = {
    "click_point": "点击中心，count=2 双击，hold_ms 控制按住时间",
    "drag": "左键平滑拖动，地图向反方向拖空白处，距离至少 0.025",
    "scroll": "列表上下翻，地图缩放",
    "turn_camera": "相对像素，右、下为正",
    "press_key": "按键，可附加 Shift 修饰键",
    "move_direction": "连续移动，可冲刺跳跃和转弯，共 ≤6 秒，角度与像素二选一",
    "run_input_sequence": "依次按住、等待、转镜头或短按。≤12 秒，结束自动松键",
    "type_text": "仅向已确认的游戏输入框插入文字，不提交",
    "wait_ms": "原地等待",
    "finish_task": "汇报结果并结束",
    "ask_human": "缺信息时询问，自动模式下停止",
}


def concise_names(combat=False, surface=""):
    names = set(CONCISE_TOOLS)
    if combat:
        names.add("run_auto_combat")
    if surface == "pin":
        return names & PIN_TOOLS
    return names & MAP_TOOLS if surface == "map" else names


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
    som: SomMap | None = field(default=None, repr=False)
    menu: str = ""

    def public(self):
        return dict(
            scene=self.scene,
            risk=self.risk,
            prompt=self.prompt,
            frame_id=self.frame.video_frames,
            text_field_visible=self.input_ready,
            **({"menu": self.menu} if self.menu else {}),
        )


@dataclass
class ToolContext:
    game: Any
    control: Any
    hud: Hud
    previous: GameFrame | None = None
    verify: Callable[[], Awaitable[Hud]] | None = None
    ask: Callable[..., Awaitable[tuple[bool, str]]] | None = None
    read_frame: Callable[[], Awaitable[GameFrame]] | None = None
    observe: Callable[[], Awaitable[Hud]] | None = None
    som: SomMap | None = None
    som_frame: GameFrame = field(init=False, repr=False)
    extra_images: list[bytes] = field(default_factory=list, repr=False)
    input_started: bool = field(default=False, init=False)
    mode: AutonomyTier = AutonomyTier.SUGGEST
    batch_watchdog: FrameWatchdog | None = field(default=None, repr=False)
    fatal_error: TaskError | None = field(default=None, repr=False)
    interrupted_result: "ToolResult | None" = field(default=None, repr=False)
    on_dispatch: Callable[[], None] | None = None
    on_progress: Callable[[str], None] | None = None
    # A full second scan may overlap model or operator latency. Verification
    # always consumes a new frame after the decision, even with a prepared HUD.
    prepared_hud: Hud | None = None

    def __post_init__(self):
        self.som = self.som or self.hud.som
        self.som_frame = self.hud.frame

    async def next_frame(self):
        if not self.read_frame:
            observer = Observer(self.game)
            observer.last_id = self.hud.frame.video_frames or 0
            self.read_frame = observer.read
        return await self.read_frame()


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
    cancel_pin: bool = False

    def matches(self, other):
        # OCR confidence and rectangle edges can jitter without changing the label.
        if (self.risk, self.safe, self.target, self.cancel_pin) != (
            other.risk,
            other.safe,
            other.target,
            other.cancel_pin,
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
    delegates: bool = False  # Composite only: each subcall goes through execute independently.
    direct_params: type[Parameters] | None = None

    def allows(self, scene):
        return not self.scenes or scene in self.scenes


def _compact_schema(value):
    if isinstance(value, list):
        return [_compact_schema(v) for v in value]
    if isinstance(value, dict):
        return {k: _compact_schema(v) for k, v in value.items() if k != "title"}
    return value


def tool_schema(kind, name, description, params, *, compact=False):
    schema = params.model_json_schema()
    schema.pop("title", None)
    if compact:
        schema = _compact_schema(schema)
    fn = dict(name=name, description=description)
    if kind == "anthropic":
        return dict(**fn, input_schema=schema)
    if kind == "gemini":
        # The native parametersJsonSchema accepts JSON Schema, including extra=forbid.
        return dict(**fn, parametersJsonSchema=schema)
    return dict(type="function", function=dict(**fn, parameters=schema))


def input_risk(spec, args, hud, preview):
    """Guard a multi-action plan independently of the user's approval mode."""
    if hud.risk or preview.risk:
        return hud.risk or preview.risk
    if hud.scene == "unknown":
        return "场景或弹窗未确认"
    if spec.name != "scroll_to_text" and RISK.search(str(args.model_dump())):
        return "参数命中敏感操作"
    if spec.risk == RiskLevel.CONFIRM:
        return "此工具在当前模式需要人工确认"
    return ""


def approval_reason(spec, args, hud, preview, mode):
    if mode == AutonomyTier.AUTO_PLAY:
        return ""
    if risk := input_risk(spec, args, hud, preview):
        return risk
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

    def schemas(self, provider_kind, scene: str | None, *, map_view="", concise=False, combat=False):
        if concise:
            allowed = concise_names(combat, map_view)
            return [
                tool_schema(provider_kind, s.name, CONCISE_TOOLS.get(s.name, s.description),
                            s.params, compact=True)
                for s in self.specs.values() if s.name in allowed
            ]
        # In direct mode the model judges the picture itself. No scene query
        # or numbered targets are advertised, regardless of provider.
        allowed = {"map": MAP_TOOLS, "pin": PIN_TOOLS}.get(map_view)
        return [
            tool_schema(
                provider_kind, s.name, s.description,
                s.direct_params if scene is None and s.direct_params else s.params,
            )
            for s in self.specs.values()
            if (s.name not in NUMBERED_TOOLS if scene is None else s.allows(scene))
            and (allowed is None or s.name in allowed)
        ]

    def describe(self):
        return [
            dict(
                name=s.name,
                level=s.level,
                description=s.description,
                risk=s.risk,
                mutated=s.mutated,
                numbered_only=s.name in NUMBERED_TOOLS,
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
        context.input_started = False
        mode = context.mode = AutonomyTier(mode)
        spec, params = self.validate(name, args, context.hud.scene)
        start = time.monotonic()
        preview = await spec.preview(context, params) if spec.preview else Preview()
        context.control.set_overlay(preview.shapes)
        try:
            result = await self._invoke(spec, params, context, preview, mode)
        finally:
            duration = round((time.monotonic() - start) * 1000)
            if context.interrupted_result is not None:
                context.interrupted_result.duration_ms = duration
            self.stats[name]["count"] += 1
            self.stats[name]["duration_ms"] += duration
        result.duration_ms = duration
        result.overlay_shapes = result.overlay_shapes or preview.shapes
        context.control.set_overlay(result.overlay_shapes)
        return result

    async def _invoke(self, spec, params, ctx, preview, mode):
        if preview.error:
            return ToolResult(False, preview.error)
        batch = ctx.batch_watchdog
        if not spec.mutated:
            if batch:
                return await batch.guard(lambda: spec.handler(ctx, params, preview), frames=True)
            return await spec.handler(ctx, params, preview)
        if mode == AutonomyTier.SUGGEST:
            return ToolResult(True, "仅建议，未发送输入", {"suggestion": True})
        if spec.delegates:
            return await spec.handler(ctx, params, preview)
        if batch and input_risk(spec, params, ctx.hud, preview):
            return ToolResult(False, "微批禁止执行需确认的动作")
        reason = approval_reason(spec, params, ctx.hud, preview, mode)
        if reason:

            async def ask():
                if ctx.ask:
                    return await ctx.ask(reason, spec.name, params.model_dump())
                return await ctx.control.wait_for_approval(), ""

            approved, note = await batch.guard(ask) if batch else await ask()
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
        if batch and input_risk(spec, params, ctx.hud, preview):
            return ToolResult(False, "微批复核发现敏感操作")

        async def dispatch():
            if not preview.cancel_pin and await editor_state(getattr(ctx.game.browser, "page", None)):
                raise AgentError("云端输入框挡住了游戏，未发送输入")
            if ctx.on_dispatch:
                ctx.on_dispatch()
            ctx.input_started = True
            return await spec.handler(ctx, params, preview)

        watchdog = batch or FrameWatchdog(ctx)
        # Gestures and pin cancellation read their own result frame.
        # A competing scan would race the intentional page motion.
        result = await watchdog.guard(
            dispatch,
            frames=(spec.level == "L0" and spec.name not in {"scroll", "drag"} and not preview.cancel_pin)
            or spec.name == "replay_recorded_skill",
        )
        result.mutated = result.mutated or result.ok
        return result
