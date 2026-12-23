"""L3 collaboration and terminal receipts do not send game inputs."""

from pydantic import Field, model_validator

from cloud_nte.game.agent.model import Parameters

from .input_tools import Unit
from .registry import AutonomyTier, ToolResult, ToolSpec


class Highlight(Parameters):
    x: Unit
    y: Unit
    w: Unit
    h: Unit
    label: str = Field(min_length=1, max_length=60)

    @model_validator(mode="after")
    def bounds(self):
        if not self.w or not self.h or self.x + self.w > 1 or self.y + self.h > 1:
            raise ValueError("高亮区域超出画面")
        return self


class Question(Parameters):
    question: str = Field(min_length=1, max_length=300, pattern=r"\S")


class Finish(Parameters):
    reason: str = Field(min_length=1, max_length=80, pattern=r"\S")
    summary: str = Field(min_length=1, max_length=500, pattern=r"\S")


async def highlight_region(ctx, args, preview):
    shape = dict(box=[args.x, args.y, args.w, args.h], label=args.label)
    return ToolResult(True, "已高亮目标区域", overlay_shapes=[shape])


async def ask_human(ctx, args, preview):
    if ctx.mode == AutonomyTier.AUTO_PLAY:
        return ToolResult(False, "缺少信息，已停止。" + args.question)
    approved, note = await ctx.ask(args.question, "ask_human", args.model_dump())
    return ToolResult(approved, "已收到人工回复" if approved else "人工拒绝", {"answer": note})


async def finish_task(ctx, args, preview):
    return ToolResult(True, args.summary, args.model_dump())


def register(registry):
    registry.register(
        ToolSpec("highlight_region", "L3", "在诊断台标注归一化矩形", Highlight, highlight_region)
    )
    registry.register(
        ToolSpec(
            "ask_human", "L3", "缺少必要信息时询问操作者。YOLO 直接汇报并结束", Question, ask_human
        )
    )
    registry.register(
        ToolSpec("finish_task", "L3", "结束本轮，汇报完成或终止原因", Finish, finish_task)
    )
