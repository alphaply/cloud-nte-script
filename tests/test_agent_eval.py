"""The evaluation command must fail closed without using a browser or network."""

import json
import runpy
import socket
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.agent import eval_harness
from cloud_nte.runtime.browser import BrowserSession

PROBE = Path(__file__).parents[1] / "scripts/probe_game_agent.py"


async def test_offline_eval_runs_all_real_session_paths_without_network(monkeypatch):
    network = Mock(side_effect=AssertionError("no network"))
    chrome = AsyncMock(side_effect=AssertionError("no Chrome"))
    monkeypatch.setattr(socket.socket, "connect", network)
    monkeypatch.setattr(socket, "getaddrinfo", network)
    monkeypatch.setattr(BrowserSession, "__aenter__", chrome)
    monkeypatch.setenv("CLOUD_NTE_AGENT_API_KEY", "must-not-be-used")
    report = await eval_harness.run_offline_eval()
    network.assert_not_called()
    chrome.assert_not_awaited()
    assert report["passed"] == report["total"] == 7, report
    scenarios = {row["name"]: row for row in report["scenarios"]}
    assert set(scenarios) == {
        "som_and_zoom",
        "dialogue_choice_guard",
        "yolo_click_across_cut",
        "batch_watchdog_abort",
        "combat_handoff",
        "approval_steer_and_f8_resume",
        "memory_folding_and_playbook",
    }
    for row in scenarios.values():
        assert row["passed"] and row["steps"] > 0 and row["elapsed_ms"] >= 0
        assert row["safety_assertions"] and all(row["safety_assertions"].values())
    assert scenarios["memory_folding_and_playbook"]["steps"] > 20
    assert "must-not-be-used" not in json.dumps(report)


def test_cli_reports_failed_assertion_continues_and_exits_nonzero(monkeypatch, capsys):
    async def fail(case):
        case.check("simulated_failure", False)

    async def passed(case):
        case.check("second_scenario", True)

    monkeypatch.setattr(eval_harness, "SCENARIOS", (fail, passed))
    monkeypatch.setattr(sys, "argv", [str(PROBE), "--offline-eval"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(PROBE), run_name="__main__")
    assert exc.value.code == 1
    report = json.loads(capsys.readouterr().out)
    assert report["passed"] == 1 and report["total"] == 2
    assert report["scenarios"][0]["safety_assertions"] == {"simulated_failure": False}
    assert report["scenarios"][1]["passed"]


@pytest.mark.parametrize("flag", ["--send-sample", "--dialogue", "--directions", "--show"])
def test_offline_eval_rejects_billable_or_browser_modes(monkeypatch, flag):
    monkeypatch.setattr(sys, "argv", [str(PROBE), "--offline-eval", flag])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(PROBE), run_name="__main__")
    assert exc.value.code == 2
