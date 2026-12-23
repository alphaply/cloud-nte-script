"""Streaming transport never dispatches partial model output."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from cloud_nte.game.agent.model import AgentError
from cloud_nte.game.agent.providers import AgentProfile, make_provider
from cloud_nte.game.agent.streaming import ReplyStream


class Events(httpx.AsyncByteStream):
    def __init__(self, *events):
        self.events = events
        self.closed = False

    async def __aiter__(self):
        for data in self.events:
            if isinstance(data, bytes):
                yield data
            else:
                await data

    async def aclose(self):
        self.closed = True


def packet(**data):
    return ("data: " + json.dumps(data, ensure_ascii=False) + "\r\n\r\n").encode()


def choice(reason=None, **delta):
    return packet(choices=[dict(index=0, delta=delta, finish_reason=reason)])


def call(name=None, args="", index=0):
    return dict(index=index, type="function", function=dict(name=name, arguments=args))


DONE = b"data: [DONE]\n\n"


def make_stream(events, *, kind="openai", on_first=None, timeout=20):
    def receive(request):
        body = json.loads(request.content)
        if kind != "gemini":
            assert body["stream"] is True
        return httpx.Response(200, stream=events, headers={"Content-Type": "text/event-stream"})

    profile = AgentProfile("http://localhost:9123/v1", "vision", "", timeout=timeout, kind=kind)
    return make_provider(profile, transport=httpx.MockTransport(receive), on_first=on_first)


async def run(provider):
    return await provider.decide(prompt="前往", jpeg=b"test", tools=[])


async def test_split_utf8_and_split_tool_call_assembled_once_after_finish():
    first = []
    payload = b"".join([
        b": keep-alive\n\n",
        choice(role="assistant", content=""),
        choice(reasoning_content="hidden"),
        choice(content="往"),
        choice(content="左走"),
        choice(tool_calls=[call("move_direction", '{"dir')]),
        choice(tool_calls=[call(args='ection":"a","durat')]),
        choice(tool_calls=[call(args='ion_ms":1200}')]),
        choice("tool_calls"),
        packet(choices=[], usage=dict(prompt_tokens=157, completion_tokens_details=dict(
            reasoning_tokens=0
        ))),
        DONE,
    ])
    events = Events(*(bytes([v]) for v in payload))
    got = await run(make_stream(events, on_first=first.append))
    assert first == [got.first_ms] and got.first_ms >= 0
    assert got.text == "往左走" and got.tool_name == "move_direction"
    assert got.tool_args == dict(direction="a", duration_ms=1200)
    assert got.input_tokens == 157 and got.reasoning_tokens == 0
    assert events.closed and "hidden" not in str(got)


@pytest.mark.parametrize("end", [
    (),
    (DONE,),
    (choice("tool_calls"),),
    (choice("tool_calls"), packet(error=dict(message="secret")), DONE),
    (choice(tool_calls=[call("press_key", index=1)]), choice("tool_calls"), DONE),
    (choice(tool_calls=[dict(index=0, id="other", function={})]), DONE),
    (b"data: not-json\n\n",),
])
async def test_truncated_error_or_multiple_calls_do_not_become_decisions(end):
    events = Events(choice(tool_calls=[dict(call("press_key", '{"key":"m"}'), id="original")]), *end)
    with pytest.raises(AgentError) as exc:
        await run(make_stream(events))
    assert events.closed and "secret" not in str(exc.value)


async def test_first_content_timeout_and_idle_timeout_are_independent():
    # Use short test budgets. Timing logic is identical for a 20-second profile.
    for after_first in (False, True):
        received = []
        reader = ReplyStream("openai", 0.1, on_first=received.append)
        reader.idle_timeout = 0.1

        async def chunks():
            if after_first:
                yield choice(content="准备")
            for _ in range(12):
                yield b": keep alive\n\n" + choice(role="assistant", content="")
                await asyncio.sleep(0.02)
        with pytest.raises(TimeoutError):
            async with reader.deadline:
                await reader.read(SimpleNamespace(aiter_bytes=chunks))
        assert bool(received) == after_first
        assert ("未返回新内容" if after_first else "首个有效内容") in str(reader.timeout_error())


async def test_stream_can_extend_past_first_and_idle_budgets_while_progressing():
    stream = ReplyStream("openai", 0.20)
    stream.idle_timeout = 0.20

    async def chunks():
        for _ in range(5):
            yield choice(content="走")
            await asyncio.sleep(0.065)
        yield choice("stop") + DONE

    async with stream.deadline:
        result = await stream.read(SimpleNamespace(aiter_bytes=chunks))
    assert result["choices"][0]["message"]["content"] == "走" * 5


async def test_emergency_cancels_an_open_stream_before_any_input():
    first = asyncio.Event()
    gate = asyncio.Event()
    events = Events(choice(tool_calls=[call("press_key", '{"key":')]), gate.wait())
    task = asyncio.create_task(run(make_stream(events, on_first=lambda _: first.set())))
    await asyncio.wait_for(first.wait(), 2)
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events.closed


async def test_anthropic_tool_fragments_and_token_usage():
    events = Events(
        packet(type="message_start", message=dict(usage=dict(input_tokens=27))),
        packet(type="content_block_start", index=0, content_block=dict(
            type="tool_use", name="press_key", input={}
        )),
        packet(type="content_block_delta", index=0,
               delta=dict(type="input_json_delta", partial_json='{"key":')),
        packet(type="content_block_delta", index=0,
               delta=dict(type="input_json_delta", partial_json='"m"}')),
        packet(type="content_block_stop", index=0),
        packet(type="message_delta", delta=dict(stop_reason="tool_use")),
        packet(type="message_stop"),
    )
    got = await run(make_stream(events, kind="anthropic"))
    assert got.tool_name == "press_key" and got.tool_args == dict(key="m")
    assert got.input_tokens == 27


async def test_gemini_tool_fragments_and_token_usage():
    events = Events(
        packet(candidates=[dict(content=dict(parts=[dict(text="前")]))]),
        packet(candidates=[dict(content=dict(parts=[
            dict(text="进"), dict(functionCall=dict(name="press_key", args=dict(key="w")))
        ]), finishReason="STOP")], usageMetadata=dict(promptTokenCount=13)),
    )
    got = await run(make_stream(events, kind="gemini"))
    assert got.text == "前进" and got.tool_name == "press_key" and got.input_tokens == 13
