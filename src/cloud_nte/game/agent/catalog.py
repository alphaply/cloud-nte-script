"""Read a provider's advertised model IDs and capabilities, without inference."""

import asyncio
import json
import re
from typing import Literal, get_args

import httpx

from .model import AgentError

Effort = Literal["auto", "none", "minimal", "low", "medium", "high", "xhigh", "max"]
EFFORTS = get_args(Effort)[1:]
MAX_CATALOG_BYTES = 2 * 1024**2
MAX_MODELS = 1000


def supported_efforts(kind, model, *, deepseek=False):
    name = model.lower().split("/")[-1]
    if kind == "anthropic":
        return ("low", "medium", "high", "xhigh", "max")
    if kind == "gemini":
        if name.startswith("gemini-3"):
            return ("minimal", "low", "medium", "high") if "flash" in name else ("low", "high")
        return ("low", "medium", "high") if name.startswith("gemini-4") else ()
    # A compatible gateway can route names containing "deepseek" to a group
    # with its own effort levels. Only the native host has a fixed contract.
    if deepseek:
        return ("none", "low", "high", "max")
    return EFFORTS


def apply_effort(body, profile):
    effort = getattr(profile, "effort", "auto")
    kind = getattr(profile, "kind", "openai")
    if kind == "openai" and profile.deepseek:
        body["thinking"] = {"type": "disabled" if effort in ("auto", "none") else "enabled"}
        if effort not in ("auto", "none"):
            body["reasoning_effort"] = effort
    elif effort == "auto":
        return
    elif kind == "anthropic":
        body["output_config"] = {"effort": effort}
    elif kind == "gemini":
        body["generationConfig"] = {"thinkingConfig": {"thinkingLevel": effort.upper()}}
    elif profile.effort_format == "reasoning":
        body["reasoning"] = {"effort": effort}
    else:
        body["reasoning_effort"] = effort


def _object(data):
    return data if isinstance(data, dict) else {}


def _capabilities(item, options):
    # Gateways may omit metadata entirely. Unknown is distinct from unsupported.
    capabilities = _object(item.get("capabilities"))
    inputs = _object(item.get("modalities")).get("input")
    if not isinstance(inputs, list):
        inputs = item.get(
            "input_modalities", _object(item.get("architecture")).get("input_modalities")
        )
    image = _object(capabilities.get("image_input")).get("supported")
    if isinstance(inputs, list):
        image = "image" in inputs
    params = item.get("supported_parameters")
    params = params if isinstance(params, list) else []
    tools = item.get("tool_call")
    if not isinstance(tools, bool) and "tools" in params:
        tools = True
    effort = _object(capabilities.get("effort", item.get("effort")))
    levels = item.get("reasoning_levels", item.get("supported_reasoning_levels"))
    if not isinstance(levels, list):
        levels = effort.get("supported_levels")
    if item.get("reasoning") is False or effort.get("supported") is False:
        levels = []
    elif not isinstance(levels, list) and any(key in effort for key in options):
        levels = [key for key in options if _object(effort.get(key)).get("supported") is True]
    elif isinstance(levels, list):
        levels = [v.get("effort") if isinstance(v, dict) else v for v in levels]
    else:
        levels = None
    return (
        image if isinstance(image, bool) else None,
        tools if isinstance(tools, bool) else None,
        params,
        levels,
    )


def _entry(profile, item):
    if not isinstance(item, dict) or item.get("status") == "retired":
        return None
    model = item.get("id") or item.get("name")
    if not isinstance(model, str):
        return None
    if profile.kind == "gemini":
        model = model.removeprefix("models/")
        methods = item.get("supportedGenerationMethods")
        if isinstance(methods, list) and "generateContent" not in methods:
            return None
    if (
        not re.fullmatch(r"[\w:~.@+/-]{1,128}", model)
        or profile.api_key
        and profile.api_key in model
    ):
        return None
    options = supported_efforts(profile.kind, model, deepseek=profile.deepseek)
    image, tools, params, levels = _capabilities(item, options)
    if levels is not None:
        if profile.deepseek and levels:
            levels.append("none")
        options = tuple(v for v in options if v in levels)
    nested = (
        profile.kind == "openai"
        and not profile.deepseek
        and "reasoning" in params
        and "reasoning_effort" not in params
    )
    return dict(
        id=model,
        image=image,
        tools=tools,
        efforts=options,
        effort_format="reasoning" if nested else "reasoning_effort",
    )


async def discover_models(profile, *, transport=None):
    kind = profile.kind
    base = profile.base_url.rstrip("/")
    headers, query = {}, {}
    if kind == "anthropic":
        if not base.endswith("/v1"):
            base += "/v1"
        headers = {"x-api-key": profile.api_key, "anthropic-version": "2023-06-01"}
        query = {"limit": 100}
    elif kind == "gemini":
        headers = {"x-goog-api-key": profile.api_key}
        query = {"pageSize": 100}
    elif profile.api_key:
        headers = {"Authorization": "Bearer " + profile.api_key}
    entries = {}
    more = False
    try:
        async with (
            asyncio.timeout(min(profile.timeout, 12)),
            httpx.AsyncClient(
                trust_env=False, follow_redirects=False, transport=transport
            ) as client,
        ):
            for _ in range(10):
                async with client.stream(
                    "GET", base + "/models", headers=headers, params=query
                ) as response:
                    if response.status_code in (401, 403):
                        raise AgentError("无法读取模型列表，请检查密钥和权限")
                    if not response.is_success:
                        raise AgentError(
                            f"模型列表接口返回 HTTP {response.status_code}，可手填模型 ID"
                        )
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(raw) + len(chunk) > MAX_CATALOG_BYTES:
                            raise AgentError("模型列表过大，请直接填写模型 ID")
                        raw.extend(chunk)
                page = json.loads(raw)
                items = page.get("models" if kind == "gemini" else "data")
                if not isinstance(items, list):
                    raise ValueError
                for item in items:
                    if row := _entry(profile, item):
                        entries[row["id"]] = row
                    if len(entries) >= MAX_MODELS:
                        return dict(models=list(entries.values()), truncated=True)
                token = page.get("nextPageToken") if kind == "gemini" else page.get("last_id")
                more = bool(token) if kind == "gemini" else page.get("has_more") is True
                if not more or not isinstance(token, str) or len(token) > 512 or kind == "openai":
                    break
                # The API can only supply a cursor, never an alternate destination.
                query["pageToken" if kind == "gemini" else "after_id"] = token
    except (httpx.TimeoutException, TimeoutError):
        raise AgentError("读取列表超时，可重试或手填模型 ID") from None
    except (httpx.HTTPError, ValueError, AttributeError, RecursionError, TypeError):
        raise AgentError("无法读取模型列表，请检查接口或手填模型 ID") from None
    if not entries:
        raise AgentError("未返回可用的模型 ID，请手动填写")
    return dict(models=list(entries.values()), truncated=more)
