"""Bounded, provider-independent working memory and local, data-only playbooks."""

import hashlib
import json
import math
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

from pydantic import Field, StringConstraints, field_validator, model_validator

from cloud_nte.game.inspection.studio_tools import safe_name

from .model import Parameters

# Drop the whole field, not just a prefix of a credential or a fragment of an image.
_PRIVATE = re.compile(
    r"api[ _-]?key|authorization|bearer\s|password|cookie|access[_-]?token|(?:secret|token)\s*[:=]|"
    r"(?<![a-z0-9])sk-[a-z0-9_-]+|密钥|口令|密码|验证码|私聊|uid\b|uid\d|\d{8,}|https?://|"
    r"data:image|base64|/9j/|iVBORw0K|R0lGOD|UklGR|eyJ[\w-]+\.eyJ|"
    r"(?=[a-z+/=_-]{0,47}\d)(?=[0-9+/=_-]{0,47}[a-z])[a-z0-9+/=_-]{48,}",
    re.I,
)
_CODE = re.compile(
    r"[`{}<>$]|\b(?:import|def|class|function|async|await|sudo|curl|bash|powershell|rm|python3?|sh)\s|"
    r"[a-z_][\w.]*\s*\(|javascript:|__\w+__|[;&|]{2}",
    re.I,
)
_REDACTED = "[已脱敏]"
STORY_GOAL = re.compile("剧情|主线|支线|正篇|任务消息|委托任务")
_REPORT = (
    "executed_count",
    "total_count",
    "stopped_reason",
    "elapsed_seconds",
    "attack_clicks",
    "skill_inputs",
    "hud_hz",
    "module",
    "status",
    "verified",
    "weekly_remaining",
)


def public_data(value, keys=()):
    """Only JSON values from public HUD/SoM and typed receipts may enter a transcript."""
    if isinstance(value, str):
        if any(key in value for key in keys) or _PRIVATE.search(value):
            return _REDACTED
        return value
    if isinstance(value, dict):
        return {
            k: public_data(v, keys)
            for k, v in value.items()
            if isinstance(k, (str, int))
            and k not in keys
            and (
                (k == "reasoning_tokens" and type(v) is int and v >= 0)
                or not re.search(r"image|jpeg|pixels|secret|token|private|credential", str(k), re.I)
            )
            and not _PRIVATE.search(str(k))
            and not isinstance(v, (bytes, bytearray))
        }
    if isinstance(value, (list, tuple)):
        return [public_data(v, keys) for v in value if not isinstance(v, (bytes, bytearray))]
    if isinstance(value, (int, bool)) or isinstance(value, float) and math.isfinite(value):
        return value
    return None


def _short(value, length=100):
    return " ".join(value.split())[:length] if isinstance(value, str) else ""


def _args_digest(args):
    value = json.dumps(args, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if len(value) <= 96:
        return value
    # Batches can differ only in their last argument. Keep a recognisable prefix and id.
    return value[:80] + "…" + hashlib.sha256(value.encode()).hexdigest()[:12]


def _remember(items, value, limit):
    if value in items:
        items.remove(value)
    items.append(value)
    del items[:-limit]


def _report(data):
    return {
        k: _short(v) if isinstance(v, str) else v
        for k in _REPORT
        if isinstance((v := data.get(k)), (str, int, float)) and v != ""
    }


def _receipt(entry):
    entry = public_data(entry)
    row = {k: entry[k] for k in ("role", "kind", "tool_level", "tool_name") if k in entry}
    if text := _short(entry.get("text"), 160):
        row["text"] = text
    if args := entry.get("tool_args"):
        row["args_digest"] = _args_digest(args)
    if result := entry.get("tool_result"):
        data = result.get("data", {})
        receipt = _report(data)
        # Keep the actionable part of recent perception, never old overlays or image payloads.
        for key in (
            "scene",
            "visual_delta",
            "map_shift",
            "native_size",
            "box",
            "x",
            "y",
            "target",
            "travel_button",
            "gestures",
        ):
            if key in data:
                receipt[key] = data[key]
        if hits := data.get("hits"):
            receipt["hits"] = [
                dict(text=_short(h.get("text"), 40), x=h.get("x"), y=h.get("y")) for h in hits[:4]
            ]
        if texts := data.get("texts"):
            receipt["texts"] = [_short(t, 48) for t in texts[:6]]
        if steps := data.get("steps"):
            receipt["steps"] = [(s.get("tool"), s.get("ok")) for s in steps[:5]]
        row["tool_result"] = dict(ok=result.get("ok"), data=receipt)
    return row


@dataclass
class TaskLedger:
    goal: str = ""
    completed_steps: list[str] = field(default_factory=list)
    completed_count: int = 0
    attempted_failures: list[tuple[str, str, str]] = field(default_factory=list)
    facts: dict = field(default_factory=dict)
    human_notes: list[str] = field(default_factory=list)
    turns: int = 0

    def record_observation(self, hud, som_map, *, keys=()):
        # No frame, dialogue contents, old mark ids or coordinates. SomMap only exposes
        # OCR boxes which passed public_ocr's mask checks on the native video.
        info = hud.public()
        # Direct vision sends the current screenshot while its local HUD
        # scan runs. Keep only confirmed scene changes across decisions.
        if hud.scene not in {"visual", "unknown"}:
            scene = hud.menu or hud.scene
            recent = self.facts.setdefault("recent_scenes", [])
            if not recent or recent[-1] != scene:
                recent.append(scene)
                del recent[:-6]
        self.facts["hud"] = public_data(
            {
                k: info[k]
                for k in ("scene", "menu", "prompt", "risk", "text_field_visible")
                if info.get(k)
            },
            keys,
        )
        self.facts.pop("som", None)
        if som_map and (marks := som_map.legend()):
            self.facts["som"] = [_short(public_data(m["text"], keys), 24) for m in marks[:5]]

    def _completed(self, step):
        self.completed_count += 1
        self.completed_steps.append(_short(step, 96))
        del self.completed_steps[:-12]

    def _failure(self, name, args, reason):
        _remember(self.attempted_failures, (name, _args_digest(args), _short(reason, 80)), 12)

    def note_map_miss(self, args):
        self._failure("click_point", args, "此处打开了图钉窗口，换位置或拖动后重新定位")

    def update_from_message(self, entry):
        entry = public_data(entry)
        kind, text = entry.get("kind"), _short(entry.get("text"), 300)
        if kind == "goal":
            self.goal = text
            self.facts.pop("story_progress", None)
            self.facts.pop("last_teleport_report", None)
            self.human_notes.clear()
        if kind == "summary" and re.search("已传送到|传送完成|传送成功", text):
            self.facts["last_teleport_report"] = text[:100]
        if (
            kind == "summary" and entry.get("role") == "assistant"
            and STORY_GOAL.search(self.goal)
            and re.search("任务|目标|对话|对白|「.+?」", text)
        ):
            # Keep a few model observations through long walks, never old images.
            _remember(self.facts.setdefault("story_progress", []), text[:96], 3)
        if kind in {"steer", "approval_reply", "resume"} and text:
            _remember(self.human_notes, text[:160], 8)
        if kind in {"reply", "suggestion", "tool_result", "interrupted"}:
            self.turns += 1
        if kind not in {"tool_result", "interrupted"}:
            return
        name = entry.get("tool_name", "")
        args = entry.get("tool_args", {})
        result = entry.get("tool_result", {})
        data = result.get("data", {})
        if data.get("suggestion"):
            return
        reason = data.get("stopped_reason") or text or result.get("summary") or "执行中断"
        if report := _report(data):
            self.facts[name] = report
        if name == "run_action_batch":
            actions = args.get("actions", [])
            for i, step in enumerate(data.get("steps", [])):
                tool = step["tool"]
                if step.get("ok") is True:
                    self._completed(f"{tool}：{step.get('summary', '')}")
                else:
                    subargs = actions[i]["args"] if i < len(actions) else {}
                    self._failure(tool, subargs, step.get("summary") or reason)
        failed = kind == "interrupted" or result.get("ok") is not True
        if failed or data.get("stopped_reason"):
            self._failure(name, args, reason)
        if not failed and name not in {"run_action_batch", "finish_task", "ask_human"}:
            if data.get("verified") is not False and data.get("status") != "skipped":
                level = "L2 " if entry.get("tool_level") == "L2" else ""
                self._completed(f"{level}{name}：{text or result.get('summary', '')}")

    def summary(self):
        return dict(
            goal=self.goal,
            turns=self.turns,
            completed_count=self.completed_count,
            completed_steps=self.completed_steps[-6:],
            facts=self.facts.copy(),
            attempted_failures=self.attempted_failures[:],
            human_notes=self.human_notes[:],
        )

    def fold_history(self, messages, keep_recent=10):
        recent = messages[-keep_recent:] if keep_recent > 0 else []
        return dict(ledger=self.summary(), recent_history=[_receipt(m) for m in recent])


def fold_history(messages, keep_recent=10):
    """Rebuild the same summary from a transcript when there is no live session."""
    ledger = TaskLedger()
    for entry in messages:
        ledger.update_from_message(entry)
    return ledger.fold_history(messages, keep_recent)


Tag = Annotated[str, StringConstraints(min_length=1, max_length=24)]
Note = Annotated[str, StringConstraints(min_length=1, max_length=200)]


def _plain(text):
    return (
        text.strip()
        and text.isprintable()
        and _REDACTED not in text
        and not _PRIVATE.search(text)
        and not _CODE.search(text)
    )


class AgentPlaybook(Parameters):
    name: str
    title: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=300)
    tags: list[Tag] = Field(default_factory=list, max_length=8)
    notes: list[Note] = Field(default_factory=list, max_length=16)
    linked_demo: str | None = None
    verified_count: int = Field(default=0, ge=0, le=1_000_000)
    updated_at: float = Field(default_factory=time.time, ge=0, allow_inf_nan=False)

    @field_validator("name", "linked_demo")
    @classmethod
    def validate_name(cls, value):
        return safe_name(value) if value is not None else None

    @model_validator(mode="after")
    def plain_data(self):
        texts = [self.name, self.title, self.description, *self.tags, *self.notes]
        if self.linked_demo:
            texts.append(self.linked_demo)
        if not all(_plain(text) for text in texts):
            raise ValueError("仅支持非空单行经验文本，不得包含代码、链接或凭据")
        return self

    def reference(self):
        return dict(
            name=self.name,
            title=self.title,
            description=self.description[:100],
            notes=[s[:100] for s in self.notes[:5]],
            linked_demo=self.linked_demo,
        )


def _keywords(text):
    words = set(re.findall(r"[a-z0-9_]+", text.casefold()))
    for phrase in re.findall(r"[\u3400-\u9fff]+", text):
        words.update(phrase[i : i + 2] for i in range(len(phrase) - 1))
    return words


class PlaybookStore:
    """One writer on the control loop. The macros subdirectory is never searched."""

    MAX_BOOKS = 64
    MAX_BYTES = 16 * 1024

    def __init__(self, data_dir):
        self.directory = Path(data_dir).resolve() / "agent-skills"

    def _path(self, name):
        path = self.directory / f"{safe_name(name)}.json"
        if path.resolve() != path or self.directory.is_symlink() or path.is_symlink():
            raise ValueError("禁止经验目录或文件使用符号链接")
        return path

    def get(self, name):
        path = self._path(name)
        if not path.exists():
            return None
        if not path.is_file() or path.stat().st_size > self.MAX_BYTES:
            raise ValueError("经验文件无效或过大")
        book = AgentPlaybook.model_validate_json(path.read_bytes())
        if book.name != name:
            raise ValueError("经验名称与文件名不符")
        return book

    def list(self):
        books = []
        if self.directory.is_symlink():
            return books
        for path in sorted(self.directory.glob("*.json"))[: self.MAX_BOOKS]:
            try:
                if book := self.get(path.stem):
                    books.append(book)
            except (OSError, ValueError, RuntimeError):
                continue  # A damaged local note must not prevent using the console.
        return sorted(books, key=lambda b: -b.updated_at)

    def save(self, playbook):
        if isinstance(playbook, AgentPlaybook):
            playbook = playbook.model_dump()  # Revalidate mutable lists even on typed input.
        book = AgentPlaybook.model_validate(playbook)
        book.updated_at = time.time()
        path = self._path(book.name)
        self.directory.mkdir(parents=True, exist_ok=True)
        if not path.exists() and sum(1 for _ in self.directory.glob("*.json")) >= self.MAX_BOOKS:
            raise ValueError("经验库已满")
        payload = book.model_dump_json().encode()
        if len(payload) > self.MAX_BYTES:
            raise ValueError("经验过大")
        fd, name = tempfile.mkstemp(dir=self.directory)
        tmp = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
        return book

    def delete(self, name):
        self._path(name).unlink(missing_ok=True)

    def match(self, goal, *, limit=3):
        words = _keywords(goal)
        ranked = []
        for book in self.list():
            tags = [tag.casefold() for tag in book.tags]
            score = sum(5 for tag in tags if tag in goal.casefold())
            score += 2 * len(words & _keywords(" ".join([book.name, book.title, *tags])))
            score += len(words & _keywords(book.description))
            if score:
                ranked.append((score, book))
        ranked.sort(key=lambda item: (item[0], item[1].verified_count), reverse=True)
        return [book for _, book in ranked[: max(0, limit)]]

    def distill_from_session(self, name, title, goal, messages, *, linked_demo=None):
        """Explicit human confirmation only. Never persist model prose, OCR or typed input."""
        steps, notes = [], []
        for entry in messages:
            kind = entry.get("kind")
            # One chat can span multiple unrelated goals. F8/resume keeps the same goal.
            if kind == "goal":
                steps.clear()
                notes.clear()
            if kind in {"steer", "resume", "approval_reply"}:
                text = entry.get("text", "").removeprefix("人工核对后继续。")
                if kind == "approval_reply":
                    text = text.partition("：")[2]
                if _plain(text):
                    _remember(notes, "人工提示：" + _short(text, 180), 4)
            if kind in {"stop", "error"}:
                steps.clear()
            if kind != "tool_result":
                continue
            tool = entry.get("tool_name", "")
            result = entry.get("tool_result", {})
            data = result.get("data", {})
            if tool == "finish_task" and data.get("reason") in {
                "unclear",
                "stuck",
                "risk",
                "failed",
            }:
                steps.clear()
            choice = tool == "advance_dialogue" and "分支" in data.get("stopped_reason", "")
            if (
                result.get("ok") is not True
                or data.get("suggestion")
                or (data.get("stopped_reason") and not choice)
                or data.get("verified") is False
                or data.get("status") == "skipped"
                or tool in {"ask_human", "finish_task", "type_text", "highlight_region"}
            ):
                continue
            # Only reusable, non-textual arguments; never store frame-local SoM ids.
            args = entry.get("tool_args", {})
            details = [
                f"{k}={args[k]}"
                for k in (
                    "direction",
                    "key",
                    "duration_ms",
                    "module",
                    "max_lines",
                    "dx",
                    "dy",
                    "yaw_deg",
                    "pitch_deg",
                    "team_slot",
                )
                if k in args
            ]
            if choice:
                details.append("出现分支交给人工选择")
            if tool == "run_action_batch":
                details = [s["tool"] for s in data.get("steps", []) if s.get("ok")]
            step = " · ".join([tool, *details])
            if _plain(step) and (not steps or step != steps[-1]):
                steps.append(step[:200])
        if not steps:
            raise ValueError("没有可沉淀的成功工具回执")
        if self.get(name):
            raise ValueError("经验名称已存在，请换一个名称")
        return self.save(
            AgentPlaybook(
                name=name,
                title=title,
                description=goal if _plain(goal) else title,
                linked_demo=linked_demo,
                verified_count=1,
                notes=notes + steps[: 16 - len(notes)],
            )
        )
