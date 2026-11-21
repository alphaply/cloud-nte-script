import asyncio
from queue import Queue
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from cloud_nte.game.modules.heist.handoff import HeistHandoff
from cloud_nte.game.modules.heist.routes.base import HeistPath


async def test_pause_keeps_cursor_and_requires_same_floor_slot_and_owner():
    states = []
    gate = HeistHandoff(states.append)
    slot = 3
    route = SimpleNamespace(
        handoff=gate, segment="LG1 WP4", floor=1, tasks=(), held_buttons=set(),
        inputs=SimpleNamespace(held={"w"}, release=AsyncMock(), command=AsyncMock()),
        game=SimpleNamespace(checkpoint=AsyncMock(), ctx=SimpleNamespace(log=Mock())),
        check=Mock(), confirm_floor=AsyncMock(), tiles=AsyncMock(),
        active_slot=AsyncMock(side_effect=lambda _: slot), start_watchers=Mock(),
        send_key_down=AsyncMock(),
    )
    path = HeistPath(route)
    gate.attach(route)
    await gate.dispatch("first", "take")
    await gate.boundary()
    assert gate.mode == "pending"
    route.inputs.held.clear()
    action = asyncio.create_task(path.send_key_down("s"))
    await asyncio.sleep(0)
    assert gate.mode == "paused"
    assert not route.send_key_down.called
    await gate.dispatch("stranger", "input", {"type": "key_down", "key": "a"})
    assert not route.inputs.command.called
    await gate.dispatch("first", "input", {"type": "key_down", "key": "d"})
    route.inputs.command.assert_awaited_once()
    await gate.dispatch("first", "drop")
    assert gate.mode == "paused" and gate.owner is None
    await gate.dispatch("second", "take")
    slot = 4
    await gate.dispatch("second", "resume")
    await asyncio.sleep(0)
    assert gate.mode == "paused" and "3" in gate.reason
    assert not route.send_key_down.called
    slot = 3
    await gate.dispatch("second", "resume")
    await asyncio.wait_for(action, 1)
    route.send_key_down.assert_awaited_once_with("s")
    route.confirm_floor.assert_awaited_with(1)
    route.start_watchers.assert_called_once()
    assert gate.mode == "running" and not gate.owner


async def test_expired_pending_request_never_receives_inputs():
    gate = HeistHandoff(lambda _: None)
    gate.attach(SimpleNamespace(segment="LG2 WP1"))
    await gate.dispatch("tab", "take")
    gate.last_seen -= 10
    await gate.expire()
    assert gate.mode == "running" and not gate.owner
    await gate.dispatch("tab", "input", {"type":"release"})
    gate.detach()
    assert gate.mode == "unavailable"


def test_management_socket_scopes_input_and_disconnect_to_owner(client, app):
    controller = app.state.controller
    commands = Queue()
    run_id = "1" * 32
    state = {"state": "running", "segment": "LG1 WP4"}
    controller.active = {"run_id": run_id, "commands": commands, "handoff_state": state}
    try:
        path = f"/api/v1/runs/{run_id}/handoff"
        headers = {"Origin": "http://testserver"}
        with client.websocket_connect(path, headers=headers) as first:
            assert first.receive_json()["state"] == "running"
            first.send_json({"action": "take"})
            take = commands.get(timeout=2)
            assert take["action"] == "take"
            state.update(owner=take["owner"], state="paused")
            assert first.receive_json()["mine"]
            with client.websocket_connect(path, headers=headers) as second:
                assert not second.receive_json()["mine"]
                second.send_json({"action": "input", "data": {"type": "key_down", "key": "w"}})
            assert commands.get(timeout=2)["action"] == "drop"
            first.send_json({"action": "input", "data": {"type": "key_down", "key": "w"}})
            command = commands.get(timeout=2)
            assert command["action"] == "input" and command["owner"] == take["owner"]
        assert commands.get(timeout=2)["action"] == "drop"
    finally:
        controller.active = None
