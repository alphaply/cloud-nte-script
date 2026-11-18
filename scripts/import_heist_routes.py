"""Reproduce the pinned GPL-3.0 OK-NTE route import (no upstream code execution)."""

import ast
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REVISION = "e684d80fbbc360fc6bde7a5d7747b209432a362a"
SOURCE = ROOT / "build/references/ok-nte"
DEST = ROOT / "src/cloud_nte/game/heist_routes"


def read(path):
    return subprocess.check_output(["git", "-C", str(SOURCE), "show", f"{REVISION}:{path}"])


class AsyncRoutes(ast.NodeTransformer):
    def visit_ImportFrom(self, node):
        if node.module == "src.heist_path.HeistPath":
            node.module = "cloud_nte.game.heist_routes.base"
        elif node.module.startswith("src.heist_path."):
            node.module = "cloud_nte.game.heist_routes." + node.module.rsplit(".", 1)[1]
        elif node.module == "src.tasks.AutoHeistTask":
            node.module = "cloud_nte.game.heist_routes.base"
        return node

    def visit_Lambda(self, node):
        if ast.unparse(node) != "lambda: not self.is_lock_pick_active()":
            raise ValueError("Unreviewed upstream callback")
        return ast.Attribute(value=ast.Name(id="self", ctx=ast.Load()),
                             attr="lock_pick_finished", ctx=ast.Load())

    def visit_FunctionDef(self, node):
        if node.name in {"lg1_wp1", "lg1_wp1_safer"}:
            # Cross the patrol lane from the center carpet into the office.
            turn = next(i for i, s in enumerate(node.body) if ast.unparse(s) in {
                "self.send_key_down('d')", "self.send_key('d', down_time=1.72)"})
            node.body[turn:turn] = ast.parse("self.wait_for_office_patrol('carpet')").body
            walk_out = next(i for i, s in enumerate(node.body) if ast.unparse(s) == "self.sleep(2.01)") - 1
            assert ast.unparse(node.body[walk_out]) == "self.send_key_down('w')"
            node.body[walk_out:walk_out] = ast.parse("self.wait_for_office_patrol('door')").body
            approach = next(i for i, s in enumerate(node.body) if ast.unparse(s) == "self.sleep(2.02)") - 1
            assert ast.unparse(node.body[approach]) == "self.send_key_down('w')"
            node.body[approach:approach] = ast.parse("self.wait_for_office_patrol('stair_lane')").body
            # The last D in WP1 climbs the stairs past the wall of emitters.
            # Keep quick pickup across the waypoint, suspending it at the check.
            assert [ast.unparse(s) for s in node.body[-4:-1]] == [
                "self.send_key_down('d')", "self.sleep(3.21)", "self.send_key_up('d')"]
            node.body[-4:-4] = ast.parse("self.wait_for_laser_window('stairs')").body
            assert ast.unparse(node.body[-1]) == "self.sleep(0.12)"
            node.body[-1] = ast.parse("self.scene_checkpoint('lg1_stair_arrival', wait=.12)").body[0]
        if node.name == "lg1_wp2":
            waits = {"self.sleep(2.93)": "corridor_1", "self.sleep(0.44)": "corridor_2"}
            for index, child in enumerate(node.body):
                gate = waits.pop(ast.unparse(child), None)
                if gate:
                    prefix = "runup = " if gate == "corridor_1" else ""
                    node.body[index] = ast.parse(f"{prefix}self.wait_for_laser_window('{gate}')").body[0]
                    if gate == "corridor_1":
                        assert ast.unparse(node.body[index + 2]) == "self.sleep(2.01)"
                        node.body[index + 2] = ast.parse("self.sleep(2.01 + runup)").body[0]
            assert not waits, "Pinned laser crossings have changed"
            node.body.extend(ast.parse("self.scene_checkpoint('after_lg1_lasers')").body)
        if node.name == "lg2_wp1_to_exit1":
            stop = next(i for i, s in enumerate(node.body) if ast.unparse(s) == "self.sleep(2.8)")
            assert ast.unparse(node.body[stop - 1]) == "self.send_key_up('a')"
            node.body[stop] = ast.parse("self.scene_checkpoint('lg2_display_cases', wait=2.8)").body[0]
        if node.name == "lg2_wp1_remains":
            node.body[1:1] = ast.parse("self.wait_for_gallery_scanner()").body
            for hold, label in (("0.8", "lg2_scan_alcove"), ("3.06", "lg2_after_scan_aisle")):
                stop = next(i for i, s in enumerate(node.body) if ast.unparse(s) == f"self.sleep({hold})") + 2
                assert ast.unparse(node.body[stop - 1]) == "self.send_key_up('w')"
                assert ast.unparse(node.body[stop]) == "self.sleep(0.11)"
                node.body[stop] = ast.parse(f"self.scene_checkpoint('{label}', wait=.11)").body[0]
            assert ast.unparse(node.body[-1]) == "self.sleep(0.11)"
            node.body[-1] = ast.parse("self.scene_checkpoint('lg2_gallery_return', wait=.11)").body[0]
        if node.name == "goto_lg1_skip_Sakiri":
            # Cloud input may finish opening the door before the recording's
            # 'open door' OCR. Prefer the actual destination over combat.
            index = next(i for i, child in enumerate(node.body)
                         if isinstance(child, ast.If) and "开门" in ast.unparse(child.test))
            combat = node.body[index].orelse[0].body
            fought = next(i for i, step in enumerate(combat) if ast.unparse(step) == "self.clear_current_combat()")
            board = "if self.enter_lobby_elevator_if_ready():\n    return\n"
            combat[fought:fought + 1] = [ast.parse(board).body[0], combat[fought], ast.parse(board).body[0]]
            node.body[index:index] = ast.parse(board).body
        self.generic_visit(node)
        return ast.AsyncFunctionDef(name=node.name, args=node.args, body=node.body,
                                    decorator_list=node.decorator_list, returns=node.returns,
                                    type_comment=node.type_comment, type_params=node.type_params)

    def visit_Call(self, node):
        self.generic_visit(node)
        if (isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "self" and node.func.attr not in {
                    "avoider_strategy_index", "log_round_info", "log_error"}):
            return ast.Await(value=node)
        return node


def main():
    DEST.mkdir(parents=True, exist_ok=True)
    header = ('# SPDX-License-Identifier: GPL-3.0-only\n'
              '# Adapted from BnanZ0/ok-nte, revision ' + REVISION + '.\n'
              '# Route A attribution: Bilibili 早柚大魔王丶. See THIRD_PARTY_NOTICES.md.\n'
              '# Browser changes: async input, lobby elevator check, LG1 stair and corridor gates.\n\n')
    for name in ("HeistPathA", "HeistPathB", "HeistPathC"):
        source = read(f"src/heist_path/{name}.py").decode("utf-8")
        tree = ast.fix_missing_locations(AsyncRoutes().visit(ast.parse(source)))
        (DEST / f"{name}.py").write_text(header + ast.unparse(tree) + "\n", encoding="utf-8")
    subprocess.run([sys.executable, "-m", "ruff", "check", "--select", "I", "--fix",
                    *[str(DEST / f"{name}.py") for name in
                      ("HeistPathA", "HeistPathB", "HeistPathC")]], check=True)
    paths = subprocess.check_output(["git", "-C", str(SOURCE), "ls-tree", "-r", "--name-only",
                                     REVISION, "assets/templates"], text=True).splitlines()
    manifest = {}
    folder = DEST / "assets"
    folder.mkdir(exist_ok=True)
    for path in paths:
        name = Path(path).stem
        if not name.startswith(("heist_", "interactable_", "confirm_btn_")):
            continue
        label, resolution, x, y = name.rsplit("_", 3)
        (folder / f"{label}.png").write_bytes(read(path))
        manifest[label] = {"width": int(resolution.split("x")[0]), "x": int(x), "y": int(y)}
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (DEST / "LICENSE").write_bytes(read("LICENSE"))


if __name__ == "__main__":
    main()
