"""Import OK-NTE's licensed route recordings with asynchronous browser calls."""

import argparse
import ast
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REVISION = "e684d80fbbc360fc6bde7a5d7747b209432a362a"
SOURCE = ROOT / "build/references/ok-nte"
DEST = ROOT / "src/cloud_nte/game/heist_routes"
SYNC_CALLS = {"avoider_strategy_index", "log_round_info", "log_error"}
ASSETS = {"close_button", "skip_dialog", "interactable", "health_bar_slash",
          "map_big_teleport", "map_small_teleport"}


def read(path):
    return subprocess.check_output(["git", "-C", str(SOURCE), "show", f"{REVISION}:{path}"])


def browser_source(source):
    """Keep upstream formatting, comments, branches and literal input timings."""
    source = source.replace(b"\r\n", b"\n")
    line_starts = [0]
    for line in source.splitlines(keepends=True):
        line_starts.append(line_starts[-1] + len(line))
    edits = []
    tree = ast.parse(source)
    callbacks = {child for node in ast.walk(tree) if isinstance(node, ast.Lambda)
                 for child in ast.walk(node.body)}
    for node in ast.walk(tree):
        if node in callbacks:
            continue
        if not hasattr(node, "lineno"):
            continue
        start = line_starts[node.lineno - 1] + node.col_offset
        end = line_starts[node.end_lineno - 1] + node.end_col_offset
        if isinstance(node, ast.FunctionDef):
            edits.append((start, start, b"async "))
        elif isinstance(node, ast.ImportFrom):
            name = node.module
            if name in {"src.heist_path.HeistPath", "src.tasks.AutoHeistTask"}:
                name = "cloud_nte.game.heist_routes.base"
            elif name.startswith("src.heist_path."):
                name = name.replace("src.heist_path.", "cloud_nte.game.heist_routes.")
            edits.append((start, end, f"from {name} import {node.names[0].name}".encode()))
        elif isinstance(node, ast.Lambda):
            if ast.unparse(node) != "lambda: not self.is_lock_pick_active()":
                raise ValueError("Unexpected route callback")
            edits.append((start, end, b"self.lock_pick_finished"))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = node.func.value
            if (isinstance(owner, ast.Name) and owner.id == "self"
                    and node.func.attr not in SYNC_CALLS):
                edits.append((start, start, b"await "))
    occupied = len(source) + 1
    for start, end, replacement in sorted(edits, reverse=True):
        if end > occupied:
            raise ValueError("Overlapping route edits")
        source = source[:start] + replacement + source[end:]
        occupied = start
    header = ("# SPDX-License-Identifier: GPL-3.0-only\n"
              f"# Generated from BnanZ0/ok-nte at {REVISION}.\n"
              "# Route A attribution: Bilibili 早柚大魔王丶. See THIRD_PARTY_NOTICES.md.\n\n")
    result = header.encode() + source
    if b"class HeistPathA(" in result:
        crossing = (b'        await self.send_key_down("d")\n        await self.sleep(0.2)\n'
                    b'        await self.send_key("lshift")\n        await self.sleep(1.43)\n'
                    b'        await self.send_key_up("d")\n')
        begin = result.index(crossing, result.index(b'    async def lg2_wp1_remains('))
        result = result[:begin] + b'        await self.cross_gallery_to_alcove()\n' + result[begin+len(crossing):]
        pos = result.index(b'    async def lg2_wp2_to_exit2(')
        result = result[:pos] + b'    async def cross_gallery_to_alcove(self):\n' + crossing + b'\n' + result[pos:]
        enter = (b'        await self.send_key_down("w")\n        await self.sleep(1.01)\n'
                 b'        await self.send_key_up("w")\n')
        begin = result.index(enter, result.index(b'        await self.cross_gallery_to_alcove()\n'))
        result = (result[:begin] + b'        await self.enter_gallery_alcove()\n' + result[begin+len(enter):]
                  + b'\n    async def enter_gallery_alcove(self):\n' + enter)
        # Insert the browser lookout at the last stationary moment before the
        # lateral double jump. Keep the original delay in the base recording.
        delay = b'        await self.sleep(0.11)\n'
        counter = result.index(b'        await self.sleep(5.56)\n', result.index(b'    async def lg2_wp1_remains('))
        pos = result.index(delay, result.index(b'        await self.switch_to_runner()', counter))
        result = result[:pos] + b'        await self.wait_at_gallery_register()\n' + result[pos+len(delay):]
        result += b'\n    async def wait_at_gallery_register(self):\n' + delay
        crossing = (b'        await self.send_key_down("d")\n        await self.sleep(3.36)\n'
                    b'        await self.send_key_up("d")\n')
        begin = result.index(crossing, result.index(b'    async def lg2_wp1_remains('))
        result = result[:begin] + b'        await self.cross_central_gallery()\n' + result[begin+len(crossing):]
        pos = result.index(b'    async def lg2_wp2_to_exit2(')
        result = result[:pos] + b'    async def cross_central_gallery(self):\n' + crossing + b'\n' + result[pos:]
        walk = b'        await self.sleep(7.46)\n'
        begin = result.index(walk, result.index(b'        await self.cross_central_gallery()\n'))
        result = result[:begin] + b'        await self.walk_past_gallery_knight()\n' + result[begin+len(walk):]
        pos = result.index(b'    async def lg2_wp2_to_exit2(')
        result = result[:pos] + b'    async def walk_past_gallery_knight(self):\n' + walk + b'\n' + result[pos:]
        turn = (b'        await self.send_key_down("d")\n        await self.sleep(1.31)\n'
                b'        await self.send_key_up("d")\n        await self.sleep(0.11)\n'
                b'        await self.send_key_up("w")\n')
        begin = result.index(turn, result.index(b'        await self.cross_central_gallery()\n'))
        result = result[:begin] + b'        await self.pass_end_of_gallery_counter()\n' + result[begin+len(turn):]
        pos = result.index(b'    async def lg2_wp2_to_exit2(')
        result = result[:pos] + b'    async def pass_end_of_gallery_counter(self):\n' + turn + b'\n' + result[pos:]
        departure = (b'        await self.send_key_down("s")\n        await self.sleep(0.90)\n'
                     b'        await self.send_key_up("s")\n        await self.sleep(0.11)\n'
                     b'        await self.send_key_down("d")\n        await self.sleep(2.02)\n'
                     b'        await self.send_key_up("d")\n')
        begin = result.index(departure, result.index(b'    async def lg2_wp1_remains('))
        result = result[:begin] + b'        await self.leave_gallery_side_alcove()\n' + result[begin+len(departure):]
        pos = result.index(b'    async def lg2_wp2_to_exit2(')
        result = result[:pos] + b'    async def leave_gallery_side_alcove(self):\n' + departure + b'\n' + result[pos:]
        vault = result.index(b'    async def lg2_wp3_in_layzer_room(')
        start = result.index(b'        await self.send_key_down("a")\n        await self.sleep(0.51)\n', vault)
        end = result.index(b'        await self.send_key_down("d")\n', start)
        corner = result[start:end]
        result = (result[:start] + b'        await self.round_front_vault_case()\n' + result[end:]
                  + b'\n    async def round_front_vault_case(self):\n' + corner)
        start = result.index(b'        await self.send_key_down("d")\n        await self.sleep(1.30)\n', vault)
        end = result.index(b'        await self.send_key_down("a")\n', start)
        approach = result[start:end]
        result = (result[:start] + b'        await self.reach_vault_jump_lane()\n' + result[end:]
                  + b'\n    async def reach_vault_jump_lane(self):\n' + approach)
        start = result.index(b'        await self.send_key_down("a")\n', result.index(b'        await self.reach_vault_jump_lane()\n', vault))
        end = result.index(b'        await self.wait_for_safe_loot(raise_timeout=True)\n', start)
        jumps = result[start:end]
        result = (result[:start] + b'        await self.jump_to_rear_vault_safe()\n' + result[end:]
                  + b'\n    async def jump_to_rear_vault_safe(self):\n' + jumps)
        walk = (b'        await self.send_key_down("a")\n        await self.sleep(2.40)\n'
                b'        await self.send_key_up("a")\n')
        begin = result.index(walk, result.index(b'    async def lg2_wp3_in_layzer_room('))
        result = (result[:begin] + b'        await self.cross_rear_safe_aisle()\n' + result[begin+len(walk):]
                  + b'\n    async def cross_rear_safe_aisle(self):\n' + walk)
        walk = (b'        await self.send_key_down("w")\n        await self.sleep(4.40)\n'
                b'        await self.send_key_up("w")\n')
        begin = result.index(walk, result.index(b'    async def lg2_wp4('))
        result = result[:begin] + b'        await self.leave_laser_room()\n' + result[begin+len(walk):]
        pos = result.index(b'    async def lg2_wp4_to_exit1(')
        result = result[:pos] + b'    async def leave_laser_room(self):\n' + walk + b'\n' + result[pos:]
        begin = result.index(b'        await self.send_key_down("s")\n', result.index(b'    async def lg2_wp4_to_exit1('))
        end = result.index(b'        await self.send_key_up("s")\n', begin) + len(b'        await self.send_key_up("s")\n')
        approach = result[begin:end]
        result = (result[:begin] + b'        await self.pass_first_exit_knights()\n' + result[end:]
                  + b'\n    async def pass_first_exit_knights(self):\n' + approach)
    if b"class HeistPathB(" in result:
        start = result.index(b'    async def goto_lg1_skip_Sakiri(')
        begin = result.index(b'        await self.send_key_down("d")\n', start)
        end = result.index(b'        await self.send_key_down("w")\n', begin)
        turn = result[begin:end]
        result = (result[:begin] + b'        await self.turn_to_first_lobby_gate()\n' + result[end:]
                  + b'\n    async def turn_to_first_lobby_gate(self):\n' + turn)
        # Keep the original reception crossing callable for the parity audit.
        # The cloud route overrides this one stretch between confirmed doors.
        begin = result.index(b'        await self.send_key_down("w")\n        await self.sleep(0.15)\n')
        end = result.index(b"        await self.switch_to_fighter(", begin)
        crossing = result[begin:end]
        result = (result[:begin] + b"        await self.cross_reception_aisle()\n"
                  + result[end:] + b"\n    async def cross_reception_aisle(self):\n" + crossing)
        turn = b'        await self.send_key("a", down_time=3.80)\n'
        begin = result.index(turn, result.index(b'    async def goto_lg1_skip_Sakiri('))
        result = (result[:begin] + b"        await self.turn_to_lobby_stairs()\n"
                  + result[begin+len(turn):] + b"\n    async def turn_to_lobby_stairs(self):\n" + turn)
        begin = result.index(b'        await self.send_key("d", down_time=1.72)\n',
                             result.index(b'    async def lg1_wp1_safer('))
        end = result.index(b'        await self.send_key_down("f")', begin)
        door = result[begin:end]
        result = (result[:begin] + b"        await self.enter_office_side_room()\n"
                  + result[end:] + b"\n    async def enter_office_side_room(self):\n" + door)
        passage = (b'        await self.send_key_down("w")\n        await self.sleep(2.01)\n'
                   b'        await self.send_key_up("w")\n')
        begin = result.index(passage, result.index(b'    async def lg1_wp1_safer('))
        result = (result[:begin] + b"        await self.leave_first_office_room()\n"
                  + result[begin+len(passage):] + b"\n    async def leave_first_office_room(self):\n" + passage)
        stair = (b'        await self.send_key_down("w")\n        await self.sleep(3.38)\n'
                 b'        await self.send_key_up("w")\n')
        begin = result.index(stair, result.index(b'    async def lg1_wp4_buster('))
        result = (result[:begin] + b"        await self.walk_to_office_stair_safe()\n"
                  + result[begin+len(stair):] + b"\n    async def walk_to_office_stair_safe(self):\n" + stair)
        archive = (b'        await self.send_key_down("w")\n        await self.sleep(2.60)\n'
                   b'        await self.send_key_up("w")\n')
        begin = result.index(archive, result.index(b'    async def lg2_wp2_to_exit2_safer('))
        result = (result[:begin] + b"        await self.approach_archive_door()\n"
                  + result[begin+len(archive):] + b"\n    async def approach_archive_door(self):\n" + archive)
        begin = result.index(b'        await self.sleep(0.24)\n        await self.send_key("s", down_time=0.10)\n'
                             b'        await self.sleep(1.14)\n        await self.send_key("e", down_time=2.60)')
        end = result.index(b'        await self.send_key_down("w")', begin)
        control = result[begin:end]
        result = (result[:begin] + b"        await self.lobby_lift_guard_action()\n"
                  + result[end:] + b"\n    async def lobby_lift_guard_action(self):\n" + control)
    compile(result, "<browser route>", "exec")
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--through", choices=("B", "C"), default="C")
    args = parser.parse_args()
    names = ["HeistEntrancePath", "HeistPathA", "HeistPathB"]
    if args.through == "C":
        names.append("HeistPathC")
    for name in names:
        (DEST / f"{name}.py").write_bytes(browser_source(read(f"src/heist_path/{name}.py")))
    paths = subprocess.check_output(
        ["git", "-C", str(SOURCE), "ls-tree", "-r", "--name-only", REVISION, "assets/templates"],
        text=True,
    ).splitlines()
    folder = DEST / "assets"
    folder.mkdir(exist_ok=True)
    manifest = {}
    for path in paths:
        parts = Path(path).stem.rsplit("_", 3)
        if len(parts) != 4:
            continue
        label, resolution, x, y = parts
        if label not in ASSETS and not label.startswith(("heist_", "confirm_btn_")):
            continue
        (folder / f"{label}.png").write_bytes(read(path))
        manifest[label] = {"width": int(resolution.split("x")[0]), "x": int(x), "y": int(y)}
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (DEST / "LICENSE").write_bytes(read("LICENSE"))


if __name__ == "__main__":
    main()
