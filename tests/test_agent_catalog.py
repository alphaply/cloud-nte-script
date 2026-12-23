"""Provider catalog and effort routing, independent of any game or external API."""

from dataclasses import replace

import httpx
import pytest

from cloud_nte.game.agent.catalog import discover_models
from cloud_nte.game.agent.model import AgentError
from cloud_nte.game.agent.providers import AgentProfile, AgentProfileStore, make_provider

KEY = "private-test-token"
URL = "https://example.invalid/v1"
PROFILE = AgentProfile(URL, "vision", KEY)


@pytest.mark.asyncio
async def test_gateway_catalog_selected_before_inference(tmp_path):
    requests = []

    def gateway(req):
        requests.append(req)
        assert req.method == "GET" and str(req.url) == URL + "/models"
        assert req.headers["authorization"] == "Bearer " + KEY
        return httpx.Response(
            200,
            json=dict(
                data=[
                    dict(
                        id="vendor/~deepseek-flash",
                        modalities=dict(input=["image", "text"]),
                        supported_parameters=["tools", "reasoning"],
                        reasoning_levels=["none", "low", "high", "max", "arbitrary"],
                    ),
                    dict(id="txt", input_modalities=["text"], tool_call=False, reasoning=False),
                    dict(id="legacy/model"),
                    dict(id="legacy/model"),
                    None,
                    dict(id="bad\nname"),
                    dict(id=KEY),
                    dict(id="x" * 129),
                    dict(id="<img>"),
                ]
            ),
        )

    store = AgentProfileStore(tmp_path)
    draft = dict(base_url=URL, api_key=KEY)
    response = await discover_models(
        store.discovery_profile(draft), transport=httpx.MockTransport(gateway)
    )
    assert not response["truncated"] and len(response["models"]) == 3
    assert len(requests) == 1 and not store.path.exists()
    chosen, text, legacy = response["models"]
    assert chosen == dict(
        id="vendor/~deepseek-flash",
        image=True,
        tools=True,
        efforts=("none", "low", "high", "max"),
        effort_format="reasoning",
    )
    assert text["image"] is text["tools"] is False and not text["efforts"]
    assert legacy["image"] is legacy["tools"] is None
    saved = store.save(
        dict(
            draft,
            name="网关",
            model=chosen["id"],
            effort="none",
            effort_format=chosen["effort_format"],
        )
    )
    persisted = AgentProfileStore(tmp_path)
    assert persisted.get(saved.id) == saved and KEY not in str(persisted.public())
    assert persisted.public()[0]["effort"] == "none"
    body = make_provider(saved).request("test", [], [])[2]
    assert body["reasoning"] == {"effort": "none"} and "reasoning_effort" not in body
    assert store.discovery_profile(dict(id=saved.id, base_url=URL + "/")).api_key == KEY
    for change in (
        dict(base_url="https://other.invalid"),
        dict(kind="anthropic"),
        dict(base_url=URL + "/else"),
    ):
        with pytest.raises(AgentError, match="重新填写"):
            store.discovery_profile({**dict(id=saved.id, base_url=URL), **change})


@pytest.mark.asyncio
async def test_gateway_uses_actual_effort_levels_for_group_and_individual_models(tmp_path):
    def gateway(req):
        return httpx.Response(200, json={"data": [
            dict(id="group/deepseek", reasoning_levels=["none", "low", "medium", "high", "max"],
                 supported_parameters=["reasoning", "tools"]),
            dict(id="vendor/deepseek-flash", reasoning_levels=["none", "low", "high", "max"]),
            dict(id="vendor/deepseek-pro", reasoning_levels=["none", "high", "xhigh"]),
        ]})

    store = AgentProfileStore(tmp_path)
    result = await discover_models(PROFILE, transport=httpx.MockTransport(gateway))
    group, flash, pro = result["models"]
    assert "medium" in group["efforts"] and "medium" not in flash["efforts"]
    assert pro["efforts"] == ("none", "high", "xhigh")
    profile = store.save(dict(name="网关", base_url=URL, model=group["id"], api_key=KEY,
                              effort="medium", effort_format=group["effort_format"]))
    saved = AgentProfileStore(tmp_path).get(profile.id)
    assert make_provider(saved).request("test", [], [])[2]["reasoning"] == {"effort": "medium"}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["anthropic", "gemini"])
async def test_provider_pagination(kind):
    calls = []

    def page(req):
        calls.append(req)
        assert str(req.url).startswith(URL + "/models?") and KEY not in str(req.url)
        assert req.headers["x-api-key" if kind == "anthropic" else "x-goog-api-key"] == KEY
        if kind == "gemini":
            if len(calls) == 1:
                return httpx.Response(
                    200, json=dict(models=[dict(name="models/gemini-3-flash")], nextPageToken="abc")
                )
            assert req.url.params["pageToken"] == "abc"
            return httpx.Response(
                200,
                json=dict(
                    models=[
                        dict(name="models/no", supportedGenerationMethods=["embedContent"]),
                        dict(
                            name="models/gemini-3-pro",
                            supportedGenerationMethods=["generateContent"],
                        ),
                    ]
                ),
            )
        if len(calls) == 1:
            return httpx.Response(
                200,
                json=dict(
                    data=[dict(id="claude-a", effort=dict(supported_levels=["low", "high"]))],
                    has_more=True,
                    last_id="a",
                ),
            )
        assert req.url.params["after_id"] == "a"
        return httpx.Response(200, json=dict(data=[dict(id="claude-b")], has_more=False))

    response = await discover_models(
        replace(PROFILE, kind=kind), transport=httpx.MockTransport(page)
    )
    assert not response["truncated"] and len(calls) == 2
    first, second = response["models"]
    if kind == "gemini":
        assert first["id"] == "gemini-3-flash" and "minimal" in first["efforts"]
        assert second["efforts"] == ("low", "high")
    else:
        assert first["efforts"] == ("low", "high") and second["id"] == "claude-b"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 302, 401, 403, 404, 503])
async def test_invalid_catalog_does_not_expose_body_or_follow_redirects(status):
    calls = []

    def respond(req):
        calls.append(req)
        return httpx.Response(
            status, headers={"location": "https://example.invalid/unsafe"}, text=KEY
        )

    with pytest.raises(AgentError) as error:
        await discover_models(PROFILE, transport=httpx.MockTransport(respond))
    assert KEY not in str(error) and len(calls) == 1


@pytest.mark.parametrize(
    ("kind", "model", "effort", "field", "value"),
    [
        ("openai", "gpt", "high", "reasoning_effort", "high"),
        ("anthropic", "claude", "max", "output_config", {"effort": "max"}),
        (
            "gemini",
            "gemini-3-flash",
            "minimal",
            "generationConfig",
            {"thinkingConfig": {"thinkingLevel": "MINIMAL"}},
        ),
    ],
)
def test_provider_specific_effort(kind, model, effort, field, value):
    profile = replace(PROFILE, kind=kind, model=model)
    assert field not in make_provider(profile).request("", [], [])[2]
    assert make_provider(replace(profile, effort=effort)).request("", [], [])[2][field] == value


def test_official_deepseek_preserves_default_and_validates_level():
    profile = replace(PROFILE, base_url="https://api.deepseek.com", model="deepseek-flash")
    for effort in ("none", "auto", "low", "high", "max"):
        body = make_provider(replace(profile, effort=effort)).request("", [], [])[2]
        if effort in ("none", "auto"):
            assert body["thinking"] == {"type": "disabled"} and "reasoning_effort" not in body
        else:
            assert body["thinking"] == {"type": "enabled"} and body["reasoning_effort"] == effort
    with pytest.raises(AgentError):
        replace(profile, effort="minimal")


@pytest.mark.asyncio
async def test_detailed_capabilities_and_explicit_empty_lists():
    def respond(req):
        return httpx.Response(
            200,
            json=dict(
                data=[
                    dict(
                        id="claude-a",
                        capabilities={
                            "image_input": {"supported": True},
                            "effort": {
                                "supported": True,
                                "low": {"supported": True},
                                "high": {"supported": False},
                                "medium": {"supported": True},
                            },
                        },
                    ),
                    dict(id="claude-b", capabilities={"effort": {"supported": False}}),
                    dict(id="claude-retired", status="retired"),
                    dict(
                        id="via-router",
                        architecture=dict(input_modalities=["image", "text"]),
                        supported_parameters=["tools"],
                        reasoning_levels=[],
                    ),
                ]
            ),
        )

    result = await discover_models(
        replace(PROFILE, kind="anthropic"), transport=httpx.MockTransport(respond)
    )
    a, b, c = result["models"]
    assert a["efforts"] == ("low", "medium") and a["image"] and a["tools"] is None
    assert b["efforts"] == () and b["image"] is None
    assert c["image"] and c["tools"] and not c["efforts"]
