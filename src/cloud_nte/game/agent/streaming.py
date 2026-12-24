"""Collect a single model decision. Partial output never reaches the input controller."""

import asyncio
import json
import time

from .model import MAX_RESPONSE_BYTES, AgentError


def _fragment(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError
    return value


def _single(items):
    if len(items) != 1 or items[0].get("index", 0) != 0:
        raise AgentError("模型一次返回多个工具或候选，本步全部丢弃，未重试")
    return items[0]


class _OpenAI:
    def __init__(self):
        self.text = []
        self.name = []
        self.arguments = []
        self.usage = {}
        self.finish = self.call_id = None
        self.done = False

    def update(self, packet):
        if packet.get("usage"):
            self.usage = packet["usage"]
        if not packet.get("choices"):
            return False
        item = _single(packet["choices"])
        if self.finish is not None:
            raise ValueError
        delta = item.get("delta") or {}
        text = _fragment(delta.get("content"))
        self.text.append(text)
        # Reasoning tokens count as progress. Do not retain or publish their contents.
        progress = text.strip() or delta.get("reasoning_content") or delta.get("reasoning")
        if calls := delta.get("tool_calls"):
            call = _single(calls)
            if call.get("type") not in (None, "function"):
                raise ValueError
            if key := call.get("id"):
                if self.call_id and self.call_id != key:
                    raise ValueError
                self.call_id = key
            fn = call.get("function") or {}
            self.name.append(_fragment(fn.get("name")))
            self.arguments.append(_fragment(fn.get("arguments")))
            progress = progress or self.name[-1] or self.arguments[-1].strip()
        self.finish = item.get("finish_reason")
        return bool(progress)

    def result(self):
        if not self.finish or not self.done:
            raise AgentError("模型的流式响应未完成，已丢弃本步，不重放")
        msg = dict(content="".join(self.text))
        if self.name:
            fn = dict(name="".join(self.name), arguments="".join(self.arguments))
            msg["tool_calls"] = [dict(type="function", id=self.call_id, function=fn)]
        return dict(choices=[dict(message=msg, finish_reason=self.finish)], usage=self.usage)


class _Anthropic:
    def __init__(self):
        self.blocks = []
        self.usage = {}
        self.finish = self.active = None
        self.done = False

    def update(self, packet):
        kind = packet["type"]
        if kind == "message_start":
            self.usage = packet["message"].get("usage", {})
        if kind == "content_block_start":
            if self.active is not None or packet["index"] != len(self.blocks):
                raise ValueError
            block = packet["content_block"]
            self.active = block["type"]
            self.parts = []
            # Never accumulate hidden blocks or signatures.
            if self.active == "tool_use":
                self.blocks.append(dict(type="tool_use", id=block.get("id"), name=block["name"], input=block["input"]))
                return True
            if self.active == "text":
                self.parts.append(_fragment(block.get("text")))
            self.blocks.append(dict(type=self.active))
            return bool(self.parts and self.parts[-1].strip())
        if kind in ("content_block_delta", "content_block_stop"):
            if self.active is None or packet["index"] != len(self.blocks) - 1:
                raise ValueError
            if kind == "content_block_delta":
                delta = packet["delta"]
                if self.active == "text":
                    self.parts.append(_fragment(delta.get("text")))
                elif self.active == "tool_use":
                    self.parts.append(_fragment(delta.get("partial_json")))
                else:
                    return bool(delta.get("thinking"))
                return bool(self.parts[-1].strip())
            if self.active == "text":
                self.blocks[-1]["text"] = "".join(self.parts)
            if self.active == "tool_use" and self.parts:
                self.blocks[-1]["input"] = json.loads("".join(self.parts))
            self.active = None
        if kind == "message_delta":
            self.finish = packet["delta"].get("stop_reason")
        if kind == "message_stop":
            self.done = True
        return False

    def result(self):
        if not self.done or self.active is not None or not self.finish:
            raise ValueError
        return dict(content=self.blocks, stop_reason=self.finish, usage=self.usage)


class _Gemini:
    def __init__(self):
        self.parts = []
        self.usage = {}
        self.finish = None
        self.done = False

    def update(self, packet):
        if packet.get("usageMetadata"):
            self.usage = packet["usageMetadata"]
        if not packet.get("candidates"):
            return False
        item = _single(packet["candidates"])
        parts = item.get("content", {}).get("parts", [])
        self.parts.extend(p for p in parts if not p.get("thought"))
        self.finish = item.get("finishReason")
        self.done = bool(self.finish)
        return any(p.get("text") or p.get("functionCall") for p in parts)

    def result(self):
        if not self.finish:
            raise ValueError
        text = "".join(p.get("text", "") for p in self.parts)
        parts = [dict(text=text), *(p for p in self.parts if "functionCall" in p)]
        candidate = dict(content=dict(parts=parts), finishReason=self.finish)
        return dict(candidates=[candidate], usageMetadata=self.usage)


class ReplyStream:
    """One deadline for first content, then an idle deadline refreshed by useful deltas."""

    def __init__(self, kind, timeout, on_first=None):
        self.decoder = {"openai": _OpenAI, "anthropic": _Anthropic, "gemini": _Gemini}[kind]()
        self.first_timeout = timeout
        self.idle_timeout = max(30, timeout)
        self.first_ms = None
        self.on_first = on_first
        self.start = time.monotonic()
        self.deadline = asyncio.timeout(timeout)

    def progress(self):
        self.deadline.reschedule(asyncio.get_running_loop().time() + self.idle_timeout)
        if self.first_ms is None:
            self.first_ms = round((time.monotonic() - self.start) * 1000)
            if self.on_first:
                self.on_first(self.first_ms)

    def timeout_error(self):
        if self.first_ms is None:
            return AgentError(f"等待模型首个有效内容超过 {self.first_timeout:g} 秒，本步未发送输入")
        return AgentError(f"模型连续 {self.idle_timeout:g} 秒未返回新内容，已丢弃不完整的操作")

    async def read(self, response):
        # Some compatible gateways ignore stream=true and send a single JSON
        # document. Detect that without submitting the request a second time.
        buffered = None
        pending = bytearray()
        data = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > 16 * MAX_RESPONSE_BYTES:
                raise AgentError("模型响应过大")
            pending.extend(chunk)
            if buffered is None:
                prefix = pending.lstrip()
                if prefix:
                    buffered = prefix.startswith((b"{", b"["))
            if buffered is not False:
                if size > MAX_RESPONSE_BYTES:
                    raise AgentError("模型响应过大")
                if buffered and chunk.strip():
                    self.progress()
                continue
            while (end := pending.find(b"\n")) != -1:
                line = bytes(pending[:end]).rstrip(b"\r")
                del pending[: end + 1]
                if line.startswith(b"data:"):
                    data.append(line[5:].lstrip(b" "))
                if line or not data:
                    continue
                event = b"\n".join(data)
                data.clear()
                if event == b"[DONE]" and isinstance(self.decoder, _OpenAI):
                    self.decoder.done = True
                elif event.strip():
                    packet = json.loads(event)
                    if not isinstance(packet, dict) or "error" in packet:
                        raise AgentError("模型流返回错误，未执行不完整的操作")
                    if self.decoder.update(packet):
                        self.progress()
                if self.decoder.done:
                    return self.decoder.result()
        if buffered:
            return json.loads(pending)
        raise AgentError("模型的流式响应中断，已丢弃本步，不重放")
