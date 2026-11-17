"""Structured, verifiable outcomes for independent daily steps."""

from dataclasses import dataclass, field
from typing import Literal


@dataclass
class StepResult:
    status: Literal["succeeded", "partial", "skipped", "failed"]
    message: str
    verified: bool = False
    details: dict = field(default_factory=dict)


def complete(message: str, **details) -> StepResult:
    return StepResult("succeeded", message, True, details)


def skip(message: str, *, verified=False, **details) -> StepResult:
    return StepResult("skipped", message, verified, details)
