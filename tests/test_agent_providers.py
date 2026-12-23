"""Provider contracts run only through httpx.MockTransport."""

import base64
import json
import sqlite3
import stat
from unittest.mock import Mock

import cv2
import httpx
import numpy as np
import pytest

from cloud_nte.game.agent.model import AgentError
from cloud_nte.game.agent.providers import (
    PROVIDER_PRESETS,
    AgentProfile,
    AgentProfileStore,
    Decision,
    make_provider,
    probe_provider,
)
from cloud_nte.game.agent.tools import build_registry

KEY = "offline-secret-private"
DRAFT = dict(name="代理", base_url="https://example.invalid/v1", model="vision", api_key=KEY)


def test_encrypted_crud_and_protected_blank_edits(tmp_path):
    store = AgentProfileStore(tmp_path)
    assert not store.path.exists() and not store.secret.exists()
    first = store.save(DRAFT)
    second = store.save(dict(name="本机", base_url="http://[::1]:9123/v1", model="local"))
    assert first.id != second.id and store.selected == second.id
    for path in (store.path, store.secret):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert KEY not in path.read_text()
    assert KEY not in repr(first) + str(store.public())
    assert first.public()["has_api_key"] and not second.public()["has_api_key"]
    edit = dict(DRAFT, id=first.id, api_key="", model="revised")
    for field in [dict(base_url="https://else.invalid/v1"), dict(kind="gemini")]:
        with pytest.raises(AgentError, match="重填|重新填写"):
            store.draft({**edit, **field})
    assert store.save(edit).api_key == KEY
    assert store.select(second.id).id == second.id
    restored = AgentProfileStore(tmp_path)
    assert restored.selected == second.id
    assert restored.get(first.id).model == "revised" and restored.get(first.id).api_key == KEY
    restored.delete(second.id)
    assert not AgentProfileStore(tmp_path).selected
    store.secret.write_text("invalid")
    with pytest.raises(AgentError):
        AgentProfileStore(tmp_path)


def test_legacy_profiles_never_persisted(tmp_path, monkeypatch):
    store = AgentProfileStore(tmp_path)
    monkeypatch.setenv("CLOUD_NTE_AGENT_BASE_URL", DRAFT["base_url"])
    monkeypatch.setenv("CLOUD_NTE_AGENT_API_KEY", KEY)
    with sqlite3.connect(tmp_path / "cloud-nte.db") as db:
        db.execute("CREATE TABLE app_preferences(key,value)")
        db.execute(
            "INSERT INTO app_preferences VALUES ('vision_llm', ?)",
            (json.dumps(dict(DRAFT, enabled=True)),),
        )
    for source in ("env", "settings"):
        p = store.select(source)
        assert p.api_key == KEY and KEY not in str(p.public())
        assert not store.path.exists()
        with pytest.raises(AgentError):
            store.delete(source)
    assert {p["kind"] for p in PROVIDER_PRESETS} == {"openai", "anthropic", "gemini"}


@pytest.mark.parametrize(
    "url",
    [
        "https://name:pass@bad.invalid",
        "https://a.invalid/?",
        "https://a.invalid/?secret",
        "https://a.invalid/#fragment",
        "http://[::2]",
        "http://127.0.0.2:9000",
        "http://localhost\\@bad.invalid",
        "http://localhost.example.org",
        "http://localhost:0",
        "https://bad host",
        "http://localhost%2Fbad.invalid",
    ],
)
def test_reject_unsafe_url_without_echo(tmp_path, url):
    with pytest.raises(AgentError) as error:
        AgentProfileStore(tmp_path).save(dict(DRAFT, base_url=url))
    assert KEY not in str(error.value) and url not in str(error.value)


def test_tailnet_http_is_opt_in_per_profile(tmp_path):
    store = AgentProfileStore(tmp_path)
    draft = dict(DRAFT, base_url="http://100.64.1.2:8080/v1")
    with pytest.raises(AgentError):
        store.save(draft)
    with pytest.raises(AgentError):
        store.save(dict(draft, allow_tailnet_http="true"))
    with pytest.raises(AgentError):
        store.save(dict(draft, allow_tailnet_http=True, api_key=""))
    profile = store.save(dict(draft, allow_tailnet_http=True))
    restored = AgentProfileStore(tmp_path)
    assert restored.get(profile.id) == profile
    assert restored.public()[0]["allow_tailnet_http"] is True
    assert KEY not in str(restored.public()) + store.path.read_text()
    with pytest.raises(AgentError, match="重新填写"):
        restored.draft(
            dict(
                draft,
                id=profile.id,
                allow_tailnet_http=True,
                api_key="",
                base_url="http://100.64.1.2:8888/v1",
            )
        )


@pytest.mark.parametrize(
    "url",
    [
        "http://100.63.255.255:8080",
        "http://100.128.0.0:8080",
        "http://100.64.1.2/v1",
        "http://100.64.1.2:0",
        "http://100.64.1.2:8080?param",
        "http://100.64.1.2:8080#part",
        "http://100.64.1.2.example.org:8080",
        "http://100.64.1.2@else.invalid:8080",
        "http://key@100.64.1.2:8080",
        "http://[::ffff:100.64.1.2]:8080",
        "http://192.168.0.1:8080",
        "http://example.invalid:8080",
        "ftp://100.64.1.2:8080",
    ],
)
def test_tailnet_permission_cannot_allow_other_urls(tmp_path, url):
    with pytest.raises(AgentError) as error:
        AgentProfileStore(tmp_path).draft(dict(DRAFT, base_url=url, allow_tailnet_http=True))
    assert KEY not in str(error.value) and url not in str(error.value)


def response(name, args, text="可见对话提示"):
    call = dict(type="function", function=dict(name=name, arguments=json.dumps(args)))
    return dict(
        choices=[dict(finish_reason="tool_calls", message=dict(content=text, tool_calls=[call]))]
    )


@pytest.mark.parametrize("kind", ["openai", "anthropic", "gemini", "deepseek", "local"])
async def test_native_vision_and_tool_response(kind):
    profile = {
        "deepseek": AgentProfile("https://api.deepseek.com", "deepseek-flash", KEY),
        "local": AgentProfile("http://localhost:11434/v1", "local", ""),
    }.get(kind, AgentProfile("https://example.invalid/v1", "vision", KEY, kind=kind))
    name, args = "press_key", {"key": "f"}

    def receive(request):
        body = json.loads(request.content)
        assert KEY not in str(request.url) + str(body)
        if kind == "anthropic":
            assert request.headers["x-api-key"] == KEY and request.headers["anthropic-version"]
            assert request.url.path == "/v1/messages"
            assert body["messages"][0]["content"][1]["source"]["data"] == "YWJj"
            assert body["tools"][0]["input_schema"]["additionalProperties"] is False
            result = dict(
                stop_reason="tool_use",
                content=[
                    dict(type="text", text="可见对话提示"),
                    dict(type="tool_use", name=name, input=args),
                ],
            )
        elif kind == "gemini":
            assert request.headers["x-goog-api-key"] == KEY
            assert request.url.path == "/v1/models/vision:streamGenerateContent"
            assert request.url.params["alt"] == "sse"
            assert body["contents"][0]["parts"][1]["inlineData"]["data"] == "YWJj"
            assert body["tools"][0]["functionDeclarations"][0]["parametersJsonSchema"]
            parts = [
                dict(thought=True, text="private"),
                dict(text="可见对话提示"),
                dict(functionCall=dict(name=name, args=args)),
            ]
            result = dict(candidates=[dict(finishReason="STOP", content=dict(parts=parts))])
        else:
            if kind == "local":
                assert "authorization" not in request.headers
            else:
                assert request.headers["authorization"] == "Bearer " + KEY
            assert (body.get("thinking") == {"type": "disabled"}) == (kind == "deepseek")
            assert body["parallel_tool_calls"] is False
            assert request.url.path.endswith("/chat/completions")
            assert (
                body["messages"][0]["content"][1]["image_url"]["url"]
                == "data:image/jpeg;base64,YWJj"
            )
            assert body["tools"][0]["function"]["parameters"]
            result = response(name, args)
            result["choices"][0]["message"]["reasoning_content"] = "x" * 70000
        if kind == "anthropic":
            result["usage"] = {"input_tokens": 128}
        elif kind == "gemini":
            result["usageMetadata"] = {"promptTokenCount": 128}
        elif kind == "openai":
            result["usage"] = {"prompt_tokens": 128}
        elif kind == "local":
            result["usage"] = {"prompt_tokens": "private data"}
        return httpx.Response(200, json=result)

    provider = make_provider(profile, transport=httpx.MockTransport(receive))
    result = await provider.decide(
        prompt="test", jpeg=b"abc", tools=build_registry().schemas(provider.kind, "talk")
    )
    expected = 128 if kind in {"openai", "anthropic", "gemini"} else None
    assert result == Decision("可见对话提示", name, args, input_tokens=expected)


@pytest.mark.parametrize(
    "case", ["redirect", "error", "timeout", "oversize", "multiple", "mirrored", "malformed"]
)
async def test_fail_closed_no_retry_no_key(case):
    bad = response("walk", {}, KEY if case == "mirrored" else "")
    if case == "multiple":
        bad["choices"][0]["message"]["tool_calls"] *= 2
    handler = Mock(
        return_value={
            "redirect": httpx.Response(307, headers={"Location": "https://other.invalid"}),
            "error": httpx.Response(403, text=KEY),
            "oversize": httpx.Response(200, content=b" " * 262145),
            "malformed": httpx.Response(200, text=KEY),
        }.get(case, httpx.Response(200, json=bad))
    )
    if case == "timeout":
        handler.side_effect = httpx.ReadTimeout(KEY)
    with pytest.raises(AgentError) as exc:
        await probe_provider(AgentProfile(**DRAFT), transport=httpx.MockTransport(handler))
    assert KEY not in str(exc.value)
    if case == "multiple":
        assert "多个工具" in str(exc.value) and "全部丢弃" in str(exc.value)
    handler.assert_called_once()


async def test_probe_checks_picture_and_call_without_game():
    def receive(request):
        body = json.loads(request.content)
        assert [item["function"]["name"] for item in body["tools"]] == ["probe"]
        image = body["messages"][0]["content"][1]["image_url"]["url"]
        raw = base64.b64decode(image.split(",")[1])
        pixels = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        assert pixels.shape == (96, 96, 3)
        color = "red" if pixels[0, 0, 2] > 200 else "blue"
        return httpx.Response(200, json=response("probe", {"color": color}))

    result = await probe_provider(AgentProfile(**DRAFT), transport=httpx.MockTransport(receive))
    assert result["ok"] and KEY not in str(result)
