"""Compare pinned upstream routes with browser ports without opening a game.

Only the reviewed route class bodies are loaded. Desktop task modules, plugins,
input backends and their imports are never imported or initialized. Both route
versions run against the same deterministic recorder. The committed trace hashes
then let CI repeat the browser side without checking out OK-NTE.
"""

import argparse
import ast
import asyncio
import hashlib
import importlib
import inspect
import json
import re
from pathlib import Path
from types import SimpleNamespace

from cloud_nte.game.heist_adapter import BrowserRoute
from cloud_nte.game.heist_routes.base import AbortException, HeistPath

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/heist_route_traces.json"
SYNC = {"avoider_strategy_index", "log_round_info", "log_error"}


class RouteTrace:
    """Deterministic boundary recorder; does not simulate game success."""

    ROLE_FIGHTER = "fighter"
    CONF_FIGHTER = "fighters"

    def __init__(self, method, exit_number, *, asynchronous=False):
        self.method, self.exit_number = method, exit_number
        self.asynchronous = asynchronous
        self.seconds = 0.0
        self.events = []
        self.exit_probes = 0
        self.config = {"fighters": ["1", "4"]}
        self._dead_fighter_keys = set()
        self.clock = SimpleNamespace(timer=self.timer, now=lambda: self.seconds)

    def timer(self, timeout, **_):
        end = self.seconds + timeout
        return SimpleNamespace(expired=lambda: self.seconds >= end)

    @staticmethod
    def serial(value):
        if isinstance(value, re.Pattern):
            return {"regex": value.pattern}
        if callable(value):
            name = value.__name__
            return {"callback": "lock_pick_finished" if name == "<lambda>" else name}
        if isinstance(value, (list, tuple)):
            return [RouteTrace.serial(v) for v in value]
        return value

    def invoke(self, name, *args, **kwargs):
        # Binding catches missing/renamed browser APIs and incompatible keyword
        # arguments, even on branches not exercised by the user's current team.
        inspect.signature(getattr(BrowserRoute, name)).bind(None, *args, **kwargs)
        if name == "enter_lobby_elevator_if_ready":
            # The explicit cloud-only shortcut has its own adapter tests. Audit
            # the original movement/combat branch when it does not apply.
            return False
        if name == "wait_for_laser_window":
            # Only normalize the added observations for the upstream trace.
            # The three real gate decisions are tested separately.
            if args[0] == "stairs":
                return
            self.invoke("sleep", {"corridor_1": 2.93, "corridor_2": .44}[args[0]])
            return 0
        if name == "scene_checkpoint" and args[0] in {"lg1_stair_arrival", "lg2_display_cases",
                "lg2_scan_alcove", "lg2_after_scan_aisle", "lg2_gallery_return"}:
            self.invoke("sleep", kwargs["wait"])
            return
        if name in {"wait_for_office_patrol", "wait_for_gallery_scanner"} or (
                name == "scene_checkpoint" and args == ("after_lg1_lasers",)):
            return
        self.events.append([name, self.serial(args),
                            {k: self.serial(v) for k, v in sorted(kwargs.items())}])
        if len(self.events) > 20000:
            raise AssertionError("Route did not terminate in the offline scenario")
        if name == "sleep":
            self.seconds += args[0]
        elif name in {"send_key", "click"}:
            self.seconds += kwargs.get("down_time", .02) + kwargs.get("after_sleep", 0)
        elif name in {"send_key_down", "send_key_up"}:
            self.seconds += kwargs.get("after_sleep", 0)
        elif name == "next_frame":
            self.seconds += .1
        elif name == "sleep_send_key":
            self.seconds += args[0]
        elif name == "loot_safes_while_walking":
            self.seconds += kwargs.get("time_out", 10)
        elif name == "avoider_strategy_index":
            return self.method
        elif name == "find_interac":
            return False  # No lingering door/combat prompt in the successful branch.
        elif name == "try_open_exit":
            self.exit_probes += 1
            return self.exit_probes == self.exit_number
        elif name == "clear_current_combat":
            raise AbortException("offline scenario reached combat fallback")
        return True

    def __getattr__(self, name):
        if not hasattr(BrowserRoute, name):
            raise AttributeError(f"Unported route operation: {name}")
        if self.asynchronous and name not in SYNC:
            async def operation(*args, **kwargs):
                return self.invoke(name, *args, **kwargs)
        else:
            def operation(*args, **kwargs):
                return self.invoke(name, *args, **kwargs)
        operation.__name__ = name
        return operation

    def digest(self):
        payload = json.dumps(self.events, ensure_ascii=False, separators=(",", ":"))
        return {"sha256": hashlib.sha256(payload.encode()).hexdigest(),
                "operations": len(self.events), "recorded_seconds": round(self.seconds, 2)}


def upstream_classes():
    from scripts.import_heist_routes import DEST, AsyncRoutes, read

    class RemoveImports(ast.NodeTransformer):
        def visit_ImportFrom(self, node):
            return None

    classes = {"HeistPath": HeistPath, "AbortException": AbortException, "re": re}
    hashes = {}
    for name in ("HeistPathA", "HeistPathB", "HeistPathC"):
        raw = read(f"src/heist_path/{name}.py")
        hashes[name] = hashlib.sha256(raw).hexdigest()
        expected = ast.fix_missing_locations(AsyncRoutes().visit(ast.parse(raw)))
        actual = ast.parse((DEST / f"{name}.py").read_text(encoding="utf-8"))
        if ast.dump(expected) != ast.dump(actual):
            raise AssertionError(f"{name} differs from the pinned conversion; regenerate first")
        tree = ast.parse(raw)
        tree.body = [node for node in tree.body if isinstance(node, ast.ClassDef)]
        tree = ast.fix_missing_locations(RemoveImports().visit(tree))
        exec(compile(tree, f"pinned/{name}.py", "exec"), classes)
    return classes, hashes


async def browser_digest(route, method, exit_number):
    trace = RouteTrace(method, exit_number, asynchronous=True)
    cls = getattr(importlib.import_module(f"cloud_nte.game.heist_routes.{route}"), route)
    await cls(trace).run_path()
    return trace.digest()


async def audit(output=None):
    from scripts.import_heist_routes import REVISION

    classes, sources = upstream_classes()
    scenarios = []
    for route, method in (("HeistPathB", 0), ("HeistPathB", 1), ("HeistPathC", 2)):
        for exit_number in (1, 2, 3):
            native = RouteTrace(method, exit_number)
            classes[route](native).run_path()
            expected = native.digest()
            actual = await browser_digest(route, method, exit_number)
            if actual != expected:
                raise AssertionError(f"Trace mismatch: {route}, method={method}, exit={exit_number}")
            scenarios.append({"route": route, "method": method, "exit": exit_number, **expected})
    report = {"upstream_revision": REVISION, "source_sha256": sources,
              "note": "Original route calls and branches match; adapter behavior and game success require separate checks.",
              "browser_adjustments": {"lobby": "Board a confirmed LG1 elevator before combat",
                                      "laser": "Observe both office patrol crossings and the stair gate. Align at the corridor entrance and wait for each gate before its recorded W segment."},
              "scenarios": scenarios}
    if output:
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        Path(output).write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    print(json.dumps({"scenarios": len(scenarios), "matched": True,
                      "operations": sum(item["operations"] for item in scenarios)}))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-fixture", action="store_true")
    args = parser.parse_args()
    asyncio.run(audit(FIXTURE if args.write_fixture else None))
