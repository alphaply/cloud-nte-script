"""Provider-neutral visual decisions and local, encrypted model profiles."""

import base64
import json
import os
import re
import secrets
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol
from urllib.parse import quote

import httpx
from cryptography.fernet import Fernet, InvalidToken
from pydantic import Field

from .catalog import Effort, apply_effort, supported_efforts
from .model import DEEPSEEK, AgentError, Parameters, Provider, post_model
from .streaming import ReplyStream

if TYPE_CHECKING:
    from .history import VisualContext

ProviderKind = Literal["openai", "anthropic", "gemini"]
PROVIDER_PRESETS = [
    dict(name="OpenAI 兼容网关", kind="openai", base_url="https://api.openai.com/v1", model=""),
    dict(name="DeepSeek 官方", kind="openai", base_url=DEEPSEEK, model="deepseek-flash"),
    dict(name="本地 Ollama", kind="openai", base_url="http://localhost:11434/v1", model=""),
    dict(name="本地 vLLM", kind="openai", base_url="http://127.0.0.1:8000/v1", model=""),
    dict(name="本地 LM Studio", kind="openai", base_url="http://localhost:1234/v1", model=""),
    dict(
        name="Anthropic",
        kind="anthropic",
        base_url="https://api.anthropic.com/v1",
        model="claude-fable-5-2",
    ),
    dict(
        name="Gemini",
        kind="gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta",
        model="gemini-2.5-flash",
    ),
]


@dataclass(frozen=True)
class AgentProfile(Provider):
    kind: ProviderKind = "openai"
    name: str = ""
    id: str = ""
    effort: Effort = "auto"
    effort_format: Literal["reasoning_effort", "reasoning"] = "reasoning_effort"

    def __post_init__(self):
        super().__post_init__()
        if self.effort != "auto" and self.effort not in supported_efforts(
            self.kind, self.model, deepseek=self.deepseek
        ):
            raise AgentError("当前模型不支持这个推理强度，请选择默认或更换档位")
        if self.api_key and any(
            self.api_key in value for value in (self.name, self.model, self.base_url)
        ):
            raise AgentError("密钥不能出现在公开档案字段中")

    def public(self):
        return dict(
            super().public(),
            id=self.id,
            kind=self.kind,
            has_api_key=bool(self.api_key),
            effort=self.effort,
            effort_format=self.effort_format,
        )


class ProfileDraft(Parameters):
    id: str = Field(default="", pattern=r"^(?:[0-9a-f]{16})?$")
    name: str = Field(min_length=1, max_length=60, pattern=r"\S")
    kind: ProviderKind = "openai"
    base_url: str = Field(min_length=1, max_length=512)
    model: str = Field(min_length=1, max_length=128, pattern=r"\S")
    timeout: float = Field(default=20, ge=2, le=180)
    api_key: str = Field(default="", max_length=4096, repr=False)
    allow_tailnet_http: bool = False
    effort: Effort = "auto"
    effort_format: Literal["reasoning_effort", "reasoning"] = "reasoning_effort"

    def build(self, previous=None):
        url = self.base_url.rstrip("/")
        key = self.api_key.strip()
        if previous and not key and previous.api_key:
            # A blank edit must never forward a stored key to another endpoint.
            if (previous.base_url, previous.kind) != (url, self.kind):
                raise AgentError("切换接口或协议请重新填写密钥")
            key = previous.api_key
        return AgentProfile(
            url,
            self.model.strip(),
            key,
            self.timeout,
            self.kind,
            self.name.strip(),
            self.id or secrets.token_hex(8),
            allow_tailnet_http=self.allow_tailnet_http,
            effort=self.effort,
            effort_format=self.effort_format,
        )


class AgentProfileStore:
    """The console has one writer. Only explicitly saved custom profiles go to disk."""

    def __init__(self, data_dir):
        self.directory = Path(data_dir)
        self.path = self.directory / "agent_profiles.json"
        self.secret = self.directory / ".agent-secret"
        self.profiles: dict[str, AgentProfile] = {}
        self.selected = ""
        self.planner_id = ""
        if self.path.exists():
            try:
                cipher = self._cipher(create=False)
                state = json.loads(self.path.read_bytes())
                for record in state["profiles"]:
                    key = cipher.decrypt(record.pop("encrypted_key")).decode()
                    profile = ProfileDraft(**record, api_key=key).build()
                    self.profiles[profile.id] = profile
                self.selected = state["selected"] if state["selected"] in self.profiles else ""
                if state.get("planner") in self.profiles:
                    self.planner_id = state["planner"]
            except (
                OSError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                InvalidToken,
                RecursionError,
            ):
                raise AgentError("无法读取模型档案，请检查档案与本机密钥文件") from None

    def _cipher(self, *, create):
        if create and not self.secret.exists():
            with os.fdopen(
                os.open(self.secret, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
            ) as f:
                f.write(Fernet.generate_key())
        return Fernet(self.secret.read_bytes())

    @property
    def planner(self):
        return self.profiles.get(self.planner_id)

    def _commit(self, profiles, selected, planner_id):
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            cipher = self._cipher(create=True)
            rows = [
                dict(
                    id=p.id,
                    name=p.name,
                    kind=p.kind,
                    base_url=p.base_url,
                    model=p.model,
                    timeout=p.timeout,
                    allow_tailnet_http=p.allow_tailnet_http,
                    effort=p.effort,
                    effort_format=p.effort_format,
                    encrypted_key=cipher.encrypt(p.api_key.encode()).decode(),
                )
                for p in profiles.values()
            ]
            # mkstemp is 0600 from creation, including before the atomic rename.
            fd, name = tempfile.mkstemp(dir=self.directory)
            tmp = Path(name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(dict(profiles=rows, selected=selected, planner=planner_id), f)
                tmp.replace(self.path)
            finally:
                tmp.unlink(missing_ok=True)
        except (OSError, ValueError, TypeError):
            raise AgentError("模型档案保存失败，请检查目录权限与本机密钥") from None
        self.profiles, self.selected, self.planner_id = profiles, selected, planner_id

    def public(self):
        # Only custom drafts are editable. State broadcasts and legacy sources omit paths.
        return [
            dict(
                p.public(),
                name=p.name,
                timeout=p.timeout,
                base_url=p.base_url,
                allow_tailnet_http=p.allow_tailnet_http,
            )
            for p in self.profiles.values()
        ]

    def get(self, profile_id):
        if profile_id in ("env", "settings"):
            try:
                if profile_id == "env":
                    p = Provider.load("env")
                else:
                    url = (self.directory / "cloud-nte.db").resolve().as_uri()
                    with closing(sqlite3.connect(url + "?mode=ro", uri=True, timeout=0.1)) as db:
                        p = Provider.load("settings", db)
                return AgentProfile(
                    p.base_url, p.model, p.api_key, p.timeout, id=profile_id, name=profile_id
                )
            except (sqlite3.Error, TypeError, ValueError, KeyError, AttributeError):
                raise AgentError("请检查管理页或环境变量中的模型配置") from None
        if not isinstance(profile_id, str) or profile_id not in self.profiles:
            raise AgentError("模型档案不存在")
        return self.profiles[profile_id]

    def draft(self, data):
        try:
            draft = ProfileDraft.model_validate(data)
        except ValueError:
            raise AgentError("请检查档案名称、协议、模型、密钥与首段超时（2 至 180 秒）") from None
        return draft.build(self.get(draft.id) if draft.id else None)

    def discovery_profile(self, data):
        if not isinstance(data, dict):
            raise AgentError("请填写接口地址")
        # Validate the endpoint and any saved credential against the same
        # policy as a real request, before the user has chosen a model ID.
        return self.draft(dict(data, model="catalog", name="catalog", effort="auto"))

    def save(self, data, *, duplicate=False, planner=False):
        profile = self.draft(data)
        # Editing one role must never silently change the other role's endpoint
        # or effort, even if both were initially using the same saved profile.
        if duplicate or profile.id == (self.selected if planner else self.planner_id):
            # draft() first binds the retained key to the original endpoint.
            profile = replace(profile, id=secrets.token_hex(8))
        if profile.id not in self.profiles and len(self.profiles) >= 32:
            raise AgentError("最多可保存 32 个模型档案")
        self._commit(
            {**self.profiles, profile.id: profile},
            self.selected if planner else profile.id,
            profile.id if planner else self.planner_id,
        )
        return profile

    def select(self, profile_id, *, planner=False):
        if planner and profile_id in ("env", "settings"):
            raise AgentError("Planner 请选择已保存的模型档案")
        profile = self.get(profile_id) if profile_id else None
        selected = profile_id if profile_id in self.profiles else ""
        if planner:
            if self.planner_id != selected:
                self._commit(self.profiles, self.selected, selected)
        elif self.selected != selected:
            self._commit(self.profiles, selected, self.planner_id)
        return profile

    def delete(self, profile_id):
        if not isinstance(profile_id, str) or profile_id not in self.profiles:
            raise AgentError("只能删除已保存的自定义档案")
        remaining = self.profiles.copy()
        del remaining[profile_id]
        self._commit(
            remaining,
            self.selected if self.selected != profile_id else "",
            self.planner_id if self.planner_id != profile_id else "",
        )


@dataclass(frozen=True)
class Decision:
    text: str = ""
    tool_name: str = ""
    tool_args: dict = field(default_factory=dict)
    input_tokens: int | None = None
    first_ms: int | None = field(default=None, compare=False)
    reasoning_tokens: int | None = None
    call_id: str = field(default="", compare=False, repr=False)
    signature: str = field(default="", compare=False, repr=False)
    source: tuple = field(default=(), compare=False, repr=False)


class LLMProvider(Protocol):
    kind: ProviderKind

    async def decide(
        self,
        *,
        prompt: str,
        jpeg: bytes,
        tools: list[dict],
        extra_images: tuple[bytes, ...] | list[bytes] = (),
        context: "VisualContext | None" = None,
    ) -> Decision: ...


def _exchanges(prompt, images, context):
    """Only the last observation gets the full current image (and any local crops)."""
    if not context or not context.turns:
        yield None, prompt, images
        return
    yield None, prompt + ("\n[起始画面]" if context.initial else ""), (
        [context.initial] if context.initial else []
    )
    for turn in context.turns:
        if turn is context.turns[-1]:
            yield turn, turn.label + " 最新画面", images
        else:
            yield turn, turn.label, [turn.preview] if turn.preview else []


class _HTTPProvider:
    def __init__(self, profile: Provider, *, transport=None, on_first=None):
        self.profile = profile
        self.transport = transport
        self.on_first = on_first

    @property
    def source(self):
        return self.kind, self.profile.base_url, self.profile.model

    async def decide(self, *, prompt, jpeg, tools, extra_images=(), context=None):
        images = [base64.b64encode(data).decode("ascii") for data in (jpeg, *extra_images)]
        path, headers, body = self.request(prompt, images, tools, context)
        stream = ReplyStream(self.kind, self.profile.timeout, self.on_first)
        try:
            async with (
                stream.deadline,
                httpx.AsyncClient(
                    trust_env=False, transport=self.transport,
                    timeout=httpx.Timeout(self.profile.timeout, read=None),
                ) as client,
            ):
                result = await post_model(
                    client, self.profile, path, headers, body, reader=stream.read
                )
            decision = replace(self.parse(result), first_ms=stream.first_ms)
            name, args, text = decision.tool_name, decision.tool_args, decision.text
            if (
                not isinstance(name, str)
                or not isinstance(text, str)
                or not isinstance(args, dict)
                or not (name or text.strip())
                or len(name) > 64
                or len(text) > 4000
            ):
                raise ValueError
            # Do not expose a mirrored credential, even in a successful tool response.
            key = self.profile.api_key
            call_id = decision.call_id or ""
            if not isinstance(call_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{0,128}", call_id):
                call_id = ""
            signature = decision.signature or ""
            if not isinstance(signature, str) or len(signature) > 65536:
                raise ValueError
            decision = replace(decision, call_id=call_id, signature=signature, source=self.source)
            payload = json.dumps([text, name, args, call_id, signature], ensure_ascii=False, allow_nan=False)
            if key and json.dumps(key)[1:-1] in payload:
                raise AgentError("模型返回包含凭据，已丢弃")
            # Only count usage actually reported by this endpoint. Image
            # pricing and tokenization vary even among compatible gateways.
            usage = result.get("usage") or result.get("usageMetadata")
            if isinstance(usage, dict):
                details = usage.get("completion_tokens_details")
                reasoning = (
                    details.get("reasoning_tokens") if isinstance(details, dict)
                    else usage.get("thoughtsTokenCount")
                )
                if type(reasoning) is int and reasoning >= 0:
                    decision = replace(decision, reasoning_tokens=reasoning)
                for key in ("prompt_tokens", "input_tokens", "promptTokenCount"):
                    tokens = usage.get(key)
                    if type(tokens) is int and tokens >= 0:
                        return replace(decision, input_tokens=tokens)
            return decision
        except (TimeoutError, httpx.TimeoutException):
            raise stream.timeout_error() from None
        except (
            httpx.HTTPError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            RecursionError,
            IndexError,
        ):
            raise AgentError("模型连接异常或未返回单个完整决策，未重试") from None


class OpenAICompatibleProvider(_HTTPProvider):
    kind = "openai"

    def request(self, prompt, images, tools, context=None):
        messages = [dict(role="system", content=context.system)] if context else []
        for turn, label, photos in _exchanges(prompt, images, context):
            if turn:
                fn = dict(name=turn.name, arguments=json.dumps(turn.args, ensure_ascii=False))
                call = dict(id=turn.call_id, type="function", function=fn)
                messages.append(dict(role="assistant", content=None, tool_calls=[call]))
                # Compatible gateways (including DeepSeek) require plain text tool results.
                messages.append(dict(role="tool", tool_call_id=turn.call_id, content=turn.receipt))
                if not photos:
                    continue
            content = [dict(type="text", text=label)]
            content.extend(
                dict(type="image_url", image_url=dict(url="data:image/jpeg;base64," + image))
                for image in photos
            )
            messages.append(dict(role="user", content=content))
        # One camera frame grants at most one decision. Some compatible
        # gateways otherwise issue several independent zooms or inputs at once.
        body = dict(
            model=self.profile.model,
            messages=messages,
            tools=tools,
            parallel_tool_calls=False,
            stream=True,
            stream_options={"include_usage": True},
        )
        apply_effort(body, self.profile)
        headers = (
            {"Authorization": "Bearer " + self.profile.api_key} if self.profile.api_key else {}
        )
        return "/chat/completions", headers, body

    def parse(self, result):
        (choice,) = result["choices"]
        msg = choice["message"]
        text = msg.get("content") or ""
        if choice["finish_reason"] == "stop" and not msg.get("tool_calls"):
            return Decision(text)
        calls = msg["tool_calls"]
        if isinstance(calls, list) and len(calls) > 1:
            raise AgentError("模型一次返回多个工具，本步全部丢弃，未重试")
        (call,) = calls
        if choice["finish_reason"] != "tool_calls" or call["type"] != "function":
            raise ValueError
        fn = call["function"]
        return Decision(text, fn["name"], json.loads(fn["arguments"]), call_id=call.get("id"))


class AnthropicProvider(_HTTPProvider):
    kind = "anthropic"

    def request(self, prompt, images, tools, context=None):
        headers = {"x-api-key": self.profile.api_key, "anthropic-version": "2023-06-01"}
        messages = []
        for turn, label, photos in _exchanges(prompt, images, context):
            if turn:
                use = dict(type="tool_use", id=turn.call_id, name=turn.name, input=turn.args)
                messages.append(dict(role="assistant", content=[use]))
                label = turn.receipt + ("\n" + label if photos else "")
            content = [dict(type="text", text=label)]
            content.extend(
                dict(type="image", source=dict(type="base64", media_type="image/jpeg", data=image))
                for image in photos
            )
            if turn:
                content = [dict(type="tool_result", tool_use_id=turn.call_id, content=content)]
            messages.append(dict(role="user", content=content))
        path = "/messages" if self.profile.base_url.rstrip("/").endswith("/v1") else "/v1/messages"
        body = dict(
            model=self.profile.model,
            max_tokens=2048,
            **({"system": context.system} if context else {}),
            stream=True,
            tools=tools,
            messages=messages,
        )
        apply_effort(body, self.profile)
        return path, headers, body

    def parse(self, result):
        content = result["content"]
        text = "\n".join(b["text"] for b in content if b["type"] == "text")
        calls = [b for b in content if b["type"] == "tool_use"]
        if result["stop_reason"] == "end_turn" and not calls:
            return Decision(text)
        (call,) = calls
        if result["stop_reason"] != "tool_use":
            raise ValueError
        return Decision(text, call["name"], call["input"], call_id=call.get("id"))


class GeminiProvider(_HTTPProvider):
    kind = "gemini"

    def request(self, prompt, images, tools, context=None):
        contents = []
        for turn, label, photos in _exchanges(prompt, images, context):
            if turn:
                call = dict(functionCall=dict(name=turn.name, args=turn.args))
                if turn.signature and turn.source == self.source:
                    call["thoughtSignature"] = turn.signature
                contents.append(dict(role="model", parts=[call]))
                result = turn.receipt + ("\n" + label if photos else "")
                parts = [dict(functionResponse=dict(name=turn.name, response=dict(result=result)))]
            else:
                parts = [dict(text=label)]
            parts.extend(dict(inlineData=dict(mimeType="image/jpeg", data=image)) for image in photos)
            contents.append(dict(role="user", parts=parts))
        path = "/models/" + quote(self.profile.model, safe="") + ":streamGenerateContent?alt=sse"
        body = dict(
            contents=contents, tools=[dict(functionDeclarations=tools)],
            **({"systemInstruction": dict(parts=[dict(text=context.system)])} if context else {}),
        )
        apply_effort(body, self.profile)
        return path, {"x-goog-api-key": self.profile.api_key}, body

    def parse(self, result):
        (candidate,) = result["candidates"]
        if candidate["finishReason"] != "STOP":
            raise ValueError
        parts = candidate["content"]["parts"]
        text = "\n".join(p["text"] for p in parts if "text" in p and not p.get("thought"))
        calls = [p for p in parts if "functionCall" in p]
        if not calls:
            return Decision(text)
        (part,) = calls
        call = part["functionCall"]
        return Decision(text, call["name"], call.get("args", {}), signature=part.get("thoughtSignature"))


def make_provider(profile, *, transport=None, on_first=None) -> LLMProvider:
    adapters = dict(
        openai=OpenAICompatibleProvider, anthropic=AnthropicProvider, gemini=GeminiProvider
    )
    return adapters[getattr(profile, "kind", "openai")](
        profile, transport=transport, on_first=on_first
    )


async def probe_provider(profile, *, transport=None):
    """Only called by an explicit probe command. No game data or history."""
    import cv2
    import numpy as np

    from .tools.registry import tool_schema

    class Probe(Parameters):
        color: Literal["red", "blue"]

    color = secrets.choice(["red", "blue"])
    pixels = np.zeros((96, 96, 3), np.uint8)
    pixels[:, :, 2 if color == "red" else 0] = 255
    provider = make_provider(profile, transport=transport)
    result = await provider.decide(
        prompt="调用 probe，报告图片颜色。",
        jpeg=cv2.imencode(".jpg", pixels)[1].tobytes(),
        tools=[tool_schema(provider.kind, "probe", "报告图片颜色", Probe)],
    )
    if result.tool_name != "probe" or result.tool_args != {"color": color}:
        raise AgentError("已连接，但未通过图片与工具调用测试")
    return {"ok": True, "message": "连接成功，图片与工具调用测试通过"}
