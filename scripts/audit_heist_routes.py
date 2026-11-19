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

from cloud_nte.game.heist_routes.base import AbortException, HeistPath
from cloud_nte.game.heist_routes.browser import BrowserHeist

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/heist_route_traces.json"
SYNC = {"avoider_strategy_index", "log_round_info", "log_error"}


class RouteTrace:
    """Deterministic boundary recorder; does not simulate game success."""

    ROLE_FIGHTER = "fighter"
    CONF_FIGHTER = "战斗角色"

    def __init__(self, method, exit_number, *, asynchronous=False, combat=False):
        self.method, self.exit_number = method, exit_number
        self.asynchronous = asynchronous
        self.seconds = 0.0
        self.events = []
        self.exit_probes = 0
        self.config = {self.CONF_FIGHTER: ["2", "4"]}
        self._dead_fighter_keys = set()
        self.combat = combat
        self.ocr_checks = 0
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
        inspect.signature(getattr(BrowserHeist, name)).bind(None, *args, **kwargs)
        self.events.append([name, self.serial(args),
                            {k: self.serial(v) for k, v in sorted(kwargs.items())}])
        if len(self.events) > 20000:
            raise AssertionError("Route did not terminate in the offline scenario")
        if name == "sleep":
            self.seconds += args[0]
        elif name in {"send_key", "click", "click_relative"}:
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
            return self.combat
        elif name == "wait_ocr":
            self.ocr_checks += 1
            return not self.combat or self.method != 0 or self.ocr_checks > 1
        elif name == "try_open_exit":
            self.exit_probes += 1
            return self.exit_probes == self.exit_number
        return True

    def __getattr__(self, name):
        if not hasattr(BrowserHeist, name):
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


def upstream_classes(names):
    from scripts.import_heist_routes import DEST, browser_source, read

    class RemoveImports(ast.NodeTransformer):
        def visit_ImportFrom(self, node):
            return None

    classes = {"HeistPath": HeistPath, "AbortException": AbortException, "re": re}
    hashes = {}
    for name in names:
        raw = read(f"src/heist_path/{name}.py")
        hashes[name] = hashlib.sha256(raw).hexdigest()
        actual = (DEST / f"{name}.py").read_bytes().replace(b"\r\n", b"\n")
        if browser_source(raw) != actual:
            raise AssertionError(f"{name} differs from the pinned conversion; regenerate first")
        tree = ast.parse(raw)
        tree.body = [node for node in tree.body if isinstance(node, ast.ClassDef)]
        tree = ast.fix_missing_locations(RemoveImports().visit(tree))
        exec(compile(tree, f"pinned/{name}.py", "exec"), classes)
    return classes, hashes


async def browser_digest(route, method, exit_number, *, combat=False):
    trace = RouteTrace(method, exit_number, asynchronous=True, combat=combat)
    cls = getattr(importlib.import_module(f"cloud_nte.game.heist_routes.{route}"), route)
    await cls(trace).run_path()
    return trace.digest()


async def audit(output=None, *, through="C"):
    from scripts.import_heist_routes import REVISION

    names = ["HeistEntrancePath", "HeistPathA", "HeistPathB"]
    routes = [("HeistPathB", -1, False), ("HeistPathB", 0, False),
              ("HeistPathB", 0, True), ("HeistPathB", 1, False)]
    if through == "C":
        names.append("HeistPathC")
        routes.extend([("HeistPathC", 2, False), ("HeistPathC", 2, True)])
    classes, sources = upstream_classes(names)
    scenarios = []
    routes.append(("HeistEntrancePath", 0, False))
    for route, method, combat in routes:
        for exit_number in ((0,) if route == "HeistEntrancePath" else (1, 2, 3)):
            native = RouteTrace(method, exit_number, combat=combat)
            classes[route](native).run_path()
            expected = native.digest()
            actual = await browser_digest(route, method, exit_number, combat=combat)
            if actual != expected:
                raise AssertionError(f"Trace mismatch: {route}, method={method}, exit={exit_number}")
            scenarios.append({"route": route, "method": method, "exit": exit_number,
                              "combat": combat, **expected})
    report = {"upstream_revision": REVISION, "source_sha256": sources,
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
    parser.add_argument("--through", choices=("B", "C"), default="C")
    args = parser.parse_args()
    asyncio.run(audit(FIXTURE if args.write_fixture else None, through=args.through))
