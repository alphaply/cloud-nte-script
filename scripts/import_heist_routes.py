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
        # The first lift on the cloud client needs Sakiri control followed by
        # jump attacks. All other locks and the LG1 -> LG2 lift keep their path.
        if node.name == "goto_lg1_skip_Sakiri":
            # Only the top-level cast before the lift. The earlier cast in the
            # interrupted-lock branch stays exactly as recorded.
            casts = [s.value for s in node.body if isinstance(s, ast.Expr)
                     and ast.unparse(s.value) == "self.send_key('e', down_time=2.6)"]
            if len(casts) != 1:
                raise ValueError("Expected one recorded Sakiri cast at the first elevator")
            cast, = casts
            cast.func.attr = "clear_first_elevator"
            cast.args = []
            index = next(i for i, s in enumerate(node.body) if getattr(s, "value", None) is cast)
            node.body.insert(index + 1, ast.parse("if self.board_cleared_lobby_lift(): return").body[0])
        if node.name == "lg1_wp5_buster":
            walks = [s.value for s in node.body if isinstance(s, ast.Expr)
                     and ast.unparse(s.value) == "self.sleep(6.0)"]
            if len(walks) != 1:
                raise ValueError("Expected one six-second approach to the second lift")
            walks[0].func.attr = "finish_second_lift_approach"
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
              '# Browser port: asynchronous I/O; movements and timing come from the pinned route.\n\n')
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
