"""Compare the active recorded movements with a local checkout of the pinned OK-NTE source."""

import argparse
import ast
import subprocess
from pathlib import Path

PIN = "d64b1bccaee217f010adf6d58635b2816127b344"
ROUTES = Path(__file__).resolve().parents[1] / "src/cloud_nte/game/modules/heist/routes"
STAGES = ("lobby_to_lg1", "lg1_to_lg2", "lg2_to_extraction")


def functions(source):
    cls = next(node for node in ast.parse(source).body if isinstance(node, ast.ClassDef))
    return {node.name: node for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


class Recording(ast.NodeTransformer):
    """Strip async transport and diagnostic-only arguments before comparing syntax trees."""

    def visit_Await(self, node):
        return self.visit(node.value)

    def visit_ImportFrom(self, node):
        if node.module == "cloud_nte.game.modules.heist.routes.base":
            node.module = "src.tasks.AutoHeistTask"
        return node

    def visit_Call(self, node):
        self.generic_visit(node)
        if isinstance(node.func, ast.Attribute):
            if node.func.attr == "wait_and_interact":
                node.keywords = [kw for kw in node.keywords if kw.arg not in {"allow_blocked", "allow_cash_pickup"}]
            if node.func.attr == "wait_team_ui_settle":
                node.args = []
        return node


def body(nodes):
    return ast.dump(Recording().visit(ast.Module(body=nodes, type_ignores=[])))


def fixed_branch(statements):
    # Specialize only the strategy selector. Preserve both exit probes and all three exits.
    for stmt in statements:
        if isinstance(stmt, ast.Assign) and ast.unparse(stmt.targets[0]) == "idx":
            continue
        if isinstance(stmt, ast.If) and ast.unparse(stmt.test).startswith("idx == "):
            side = stmt.body if ast.literal_eval(stmt.test.comparators[0]) == 0 else stmt.orelse
            yield from fixed_branch(side)
        elif isinstance(stmt, ast.Expr) and ast.unparse(stmt.value).startswith("self.log_round_info("):
            continue
        else:
            yield stmt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    args = parser.parse_args()
    count = 0
    for letter in ("A", "B"):
        filename = f"HeistPath{letter}.py"
        # git show reads the exact blob, even if the external checkout has local edits.
        source = subprocess.check_output(["git", "-C", str(args.checkout), "show",
                                          f"{PIN}:src/heist_path/{filename}"]).decode()
        upstream = functions(source)
        local = functions((ROUTES / filename).read_text(encoding="utf-8"))
        for name, method in local.items():
            if name in STAGES:
                continue
            if letter == "B" and name == "lg1_wp4_buster":
                move = next(i for i, s in enumerate(upstream[name].body)
                            if ast.unparse(s) == "self.sleep(3.38)")
                assert ast.unparse(upstream[name].body[move - 1]) == "self.send_key_down('w')"
                upstream[name].body[move - 1:move - 1] = ast.parse(
                    "if check_laser_exit:\n    self.align_office_laser_exit()").body
                assert method.args.kwonlyargs[0].arg == "check_laser_exit" and not method.args.kw_defaults[0].value
            if body(method.body) != body(upstream[name].body):
                raise SystemExit(f"{filename}: recorded actions differ in {name}")
            print(f"{filename}: {name} OK")
            count += 1
        if letter == "B":
            stages = [stmt for name in STAGES for stmt in local[name].body
                      if not ast.unparse(stmt).startswith("self.finish_stage(")]
            if body(stages) != body(list(fixed_branch(upstream["run_path"].body))):
                raise SystemExit("B/Sakiri stage or exit order differs")
    source = subprocess.check_output(["git", "-C", str(args.checkout), "show",
                                      f"{PIN}:src/heist_path/HeistPathC.py"]).decode()
    upstream = functions(source)
    local = functions((ROUTES / "HeistPathC.py").read_text(encoding="utf-8"))
    for name in upstream.keys() - {"run_path"}:
        if name == "goto_lg1_skip_Cankou":
            left_only = [s for s in upstream[name].body if ast.unparse(s) == "self.send_key_up('w', after_sleep=0.48)"]
            assert len(left_only) == 1
            left_only[0].value.keywords[0].value = ast.Constant(.38)
            # The cloud route reads the actual office label as soon as the lift interaction ends.
            assert ast.unparse(upstream[name].body[-1]) == "self.sleep(2.0)"
            upstream[name].body.pop()
            inner_lock = next(i for i, s in enumerate(upstream[name].body) if ast.unparse(s) ==
                              "self.wait_and_interact(direction='w', is_lock=True, time_out=5.2)")
            upstream[name].body.insert(inner_lock + 1, ast.parse("self.align_open_lobby_gate()").body[0])
            # Only the first lift's rightward lock approach can re-locate the red door lamp.
            gate = next(s for s in upstream[name].body if ast.unparse(s) ==
                        "self.wait_and_interact(direction='d', is_lock=True, time_out=3.2)")
            gate.value.keywords.append(ast.keyword(arg="locked_lift", value=ast.Constant(True)))
            # Combat can interrupt the lock with the red lamp still lit.
            # Relocate the door from its actual state after the last enemy falls.
            combat_if = next(s for s in upstream[name].body if isinstance(s, ast.If))
            assert ast.unparse(combat_if.body[0]) == "self.clear_current_combat()"
            assert ast.unparse(combat_if.body[-1].test).startswith("self.wait_ocr(")
            combat_if.body[1:] = ast.parse("self.board_lobby_lift_after_combat()\nreturn").body
            # Verify the office destination and re-align once if the normal lift approach misses.
            lift_interact = upstream[name].body[-1]
            assert ast.unparse(lift_interact) == "self.wait_and_interact(direction='w', is_lock=True, time_out=5.2)"
            upstream[name].body[-1:] = ast.parse(
                "if not self.wait_and_interact(direction='w', is_lock=False, time_out=3.2, raise_timeout=False, office_lift=True):\n"
                "    self.align_lobby_lift()\n"
                "    self.send_key_down('w')\n"
                "    self.wait_and_interact(direction='w', is_lock=False, time_out=3.2, raise_timeout=True, office_lift=True)\n"
            ).body
        if name == "lg1_wp5_Cankou":
            locks = [stmt for stmt in upstream[name].body if ast.unparse(stmt).startswith("self.wait_and_interact(")]
            assert [ast.unparse(s) for s in locks] == [
                "self.wait_and_interact(direction='a', is_lock=True, time_out=5.2)", "self.wait_and_interact(direction='w')"]
            for stmt, name_ in zip(locks, ("unlock_collection_lift", "board_collection_lift")):
                stmt.value = ast.parse(f"self.{name_}()", mode="eval").body
        if name == "lg2_wp1_to_exit1_Cankou":
            # The sole local movement adjustment caps the final W at exit 1.
            probe = upstream[name].body[-2]
            assert ast.unparse(probe) == "self.exit_state[1] = self.try_open_exit(direction='w')"
            probe.value = ast.parse("self.probe_exit1_after_approach()", mode="eval").body
        if name == "lg2_wp1_remains_Cankou":
            # Check the starting position and record the display-stand pickups at the first idle boundary.
            upstream[name].body[1:1] = ast.parse(
                "if self.exit_state[1]:\n    self.align_exit1_for_loot()\nloot_before = self.lobby_cash()"
            ).body
            last_strafe = next(i for i, stmt in enumerate(upstream[name].body)
                               if ast.unparse(stmt) == "self.send_key_up('s', after_sleep=4.04)")
            assert ast.unparse(upstream[name].body[last_strafe + 1]) == "self.send_key_up('d')"
            upstream[name].body.insert(last_strafe + 2, ast.parse("self.log_table_loot(loot_before)").body[0])
        if name == "lg2_wp2_to_exit2_Cankou":
            room = upstream[name].body
            cross = next(i for i, stmt in enumerate(room) if ast.unparse(stmt) ==
                         "self.send_key('d', down_time=1.07, after_sleep=0.23)")
            room.insert(cross, ast.parse("self.align_small_room_exit()").body[0])
            stairs = next(i for i, stmt in enumerate(room)
                          if ast.unparse(stmt) == "self.log_round_info('薄荷、前往撤离点2')")
            room.insert(stairs, ast.parse("self.confirm_small_room_stairs()").body[0])
        if body(local[name].body) != body(upstream[name].body):
            raise SystemExit(f"C recorded actions differ in {name}")
    stages = [stmt for stage in STAGES for stmt in local[stage].body
              if isinstance(stmt, (ast.Expr, ast.If)) and not ast.unparse(stmt).startswith(
                  ("self.finish_stage(", "if verified:"))]
    cankou_run = list(upstream["run_path"].body)
    wp4 = next(stmt for stmt in cankou_run if ast.unparse(stmt) == "self.lg1_wp4_buster()")
    wp4.value.keywords.append(ast.keyword(arg="check_laser_exit", value=ast.Constant(True)))
    wp5_index = next(i for i, stmt in enumerate(cankou_run) if ast.unparse(stmt) == "self.lg1_wp5_Cankou()")
    cankou_run.insert(wp5_index + 1, ast.parse("self.wait_team_ui_settle()").body[0])
    if body(stages) != body(cankou_run):
        raise SystemExit("C stage or exit order differs")
    print("C/Cankou matches apart from the inner gate clearance, pre-recenter A, first-lift recovery and destination checks,"
          " the office laser exit, second-lift lock and destination checks, the exit-1 W cap, display-stand alignment and loot checks,"
          " and the small-room doorway and stair checkpoints.")
    print(f"{count} method bodies and the B/Sakiri stage order match {PIN}.")


if __name__ == "__main__":
    main()
