import json
from pathlib import Path

import pytest

from cloud_nte.game.agent.memory import AgentPlaybook, PlaybookStore, TaskLedger, fold_history
from cloud_nte.game.agent.som import SomMap, SomMark
from cloud_nte.game.agent.tools.registry import Hud


def receipt(name, *, ok=True, args=None, summary="完成", **data):
    return dict(
        role="tool",
        kind="tool_result",
        text=summary,
        tool_name=name,
        tool_args=args or {},
        tool_result=dict(ok=ok, summary=summary, data=data),
    )


def draft(**kwargs):
    return dict(
        dict(name="站台-1", title="车站路线", description="在车站检查地图", tags=["车站"]), **kwargs
    )


def test_ledger_observation_and_combat_report_survive_folding_without_stale_marks():
    ledger = TaskLedger()
    frame = type("Frame", (), {"video_frames": 17})()
    hud = Hud("combat", frame, line="对白不应进入记忆", prompt="靠近路标")
    som = SomMap((SomMark(23, "路标", (0.4, 0.4, 0.1, 0.1), (0.45, 0.45), "text", 1.0),), 640, 360)
    ledger.record_observation(hud, som)
    assert ledger.facts["hud"] == {"scene": "combat", "prompt": "靠近路标"}
    assert ledger.facts["som"] == ["路标"]
    ledger.record_observation(Hud("world", frame), None)
    assert ledger.facts["hud"] == {"scene": "world"} and "som" not in ledger.facts
    report = receipt(
        "run_auto_combat",
        hud_hz=10,
        skill_inputs=7,
        attack_clicks=22,
        elapsed_seconds=4.5,
        profiles={"evidence": "原始报告"},
    )
    ledger.update_from_message(dict(report, tool_level="L2"))
    ledger.update_from_message(
        receipt("run_daily_module", module="mail", status="skipped", verified=False)
    )
    ledger.update_from_message(dict(receipt("move_direction"), kind="suggestion"))
    assert ledger.turns == 3 and ledger.completed_count == 1
    assert ledger.completed_steps == ["L2 run_auto_combat：完成"]
    assert ledger.facts["run_auto_combat"]["hud_hz"] == 10
    assert "原始报告" not in str(ledger.summary())


def test_interrupted_batch_keeps_confirmed_prefix_and_deduplicates_failures():
    batch = receipt(
        "run_action_batch",
        ok=False,
        args={
            "actions": [
                {"tool": "press_key", "args": {"key": "m"}},
                {"tool": "move_direction", "args": {"direction": "w", "duration_ms": 500}},
            ]
        },
        executed_count=1,
        total_count=2,
        stopped_reason="人工接管",
        steps=[
            dict(tool="press_key", ok=True, summary="已按 m"),
            dict(tool="move_direction", ok=False, summary="人工接管", mutated=True),
        ],
    )
    ledger = TaskLedger()
    ledger.update_from_message(dict(batch, kind="interrupted"))
    assert ledger.completed_steps == ["press_key：已按 m"]
    assert ledger.facts["run_action_batch"]["executed_count"] == 1
    assert [name for name, *_ in ledger.attempted_failures] == [
        "move_direction",
        "run_action_batch",
    ]
    ledger.update_from_message(
        receipt(
            "move_direction",
            ok=False,
            args={"duration_ms": 500, "direction": "w"},
            summary="人工接管",
        )
    )
    assert len(ledger.attempted_failures) == 2
    for _ in range(3):
        ledger.update_from_message(
            receipt("press_key", ok=False, summary="已拒绝", args={"key": "q"})
        )
    assert len(ledger.attempted_failures) == 3
    assert "q" in ledger.attempted_failures[-1][1]


def test_long_history_is_bounded_structured_and_does_not_mutate_transcript():
    messages = [
        dict(kind="goal", text="去车站"),
        dict(kind="summary", text="旧原文" * 500),
        dict(kind="steer", text="走左边"),
        dict(kind="approval_reply", text="已拒绝：别点确认"),
    ]
    for i in range(30):
        messages.append(receipt("press_key", summary=f"按键 {i}", args={"key": "m"}))
        messages.append(receipt("find_text", ok=False, args={"query": "车站"}, summary="未找到"))
    messages.append(
        receipt(
            "zoom_inspect",
            texts=["车站", "Bearer unsafe"],
            native_size=[512, 320],
            jpeg=b"pixels",
            api_key="secret",
            overlay_shapes=["extra"],
        )
    )
    folded = fold_history(messages)
    ledger = folded["ledger"]
    assert ledger["goal"] == "去车站" and ledger["completed_count"] == 31
    assert ledger["human_notes"] == ["走左边", "已拒绝：别点确认"]
    assert len(ledger["completed_steps"]) <= 12 and len(ledger["attempted_failures"]) == 1
    assert len(folded["recent_history"]) == 10 and not fold_history(messages, 0)["recent_history"]
    payload = json.dumps(folded, ensure_ascii=False)
    assert len(payload) < 4500 and "车站" in payload
    assert all(s not in payload for s in ("旧原文", "unsafe", "secret", "pixels", "extra"))
    assert messages[-1]["tool_result"]["data"]["jpeg"] == b"pixels"


@pytest.mark.parametrize(
    "name", ["..", "../outside", "..\\outside", "/absolute", "X:/dir", "file.json", "x" * 65, ""]
)
def test_playbook_paths_rejected_for_all_operations(tmp_path, name):
    store = PlaybookStore(tmp_path)
    for operation in (
        store.get,
        store.delete,
        lambda n: store.save(draft(name=n)),
        lambda n: store.save(draft(linked_demo=n)),
    ):
        with pytest.raises(ValueError):
            operation(name)
    assert not store.directory.exists()


@pytest.mark.parametrize(
    "invalid",
    [
        dict(title=" "),
        dict(title="标题" * 41),
        dict(description=""),
        dict(description="a" * 301),
        dict(tags=["路标"] * 9),
        dict(tags=["超" * 25]),
        dict(notes=["步骤"] * 17),
        dict(notes=["收" * 201]),
        dict(notes=["sk-invalid-secret"]),
        dict(notes=["API_KEY=abc"]),
        dict(description="Bearer leaked"),
        dict(notes=["<script>alert(1)</script>"]),
        dict(notes=["import os"]),
        dict(notes=["exec('bad')"]),
        dict(notes=["data:image/jpeg;base64,abc"]),
        dict(verified_count=True),
        dict(updated_at=float("inf")),
        dict(script="操作"),
        dict(notes=[dict(tool="press_key")]),
    ],
)
def test_playbook_accepts_only_bounded_plain_data(invalid):
    with pytest.raises(ValueError):
        AgentPlaybook(**draft(**invalid))


def test_text_and_file_size_limits_are_independent(tmp_path):
    store = PlaybookStore(tmp_path)
    book = store.save(
        draft(
            name="s" * 64,
            title="t" * 80,
            description="d" * 300,
            tags=["站台"] * 8,
            notes=["n" * 200] * 16,
        )
    )
    assert store.get(book.name) == book
    store.MAX_BYTES = 100
    with pytest.raises(ValueError, match="过大"):
        store.save(draft(notes=["内容" * 100]))


def test_distill_retains_dialogue_guard_but_not_an_explicitly_failed_goal(tmp_path):
    store = PlaybookStore(tmp_path)
    messages = [
        receipt("advance_dialogue", executed_count=2, stopped_reason="存在对白分支，请人工选择")
    ]
    book = store.distill_from_session("talk", "对话", "推进普通对白", messages)
    assert "人工选择" in str(book.notes)
    messages.append(receipt("finish_task", reason="stuck"))
    with pytest.raises(ValueError, match="成功工具回执"):
        store.distill_from_session("stuck", "对话", "推进普通对白", messages)


def test_save_is_atomic_even_on_error_and_ignores_macros(tmp_path, monkeypatch):
    store = PlaybookStore(tmp_path)
    store.MAX_BOOKS = 1
    macro = store.directory / "macros" / "站台-1.json"
    macro.parent.mkdir(parents=True)
    macro.write_text("[]")
    book = store.save(AgentPlaybook(**draft(linked_demo="站台-1")))
    assert store.list() == [book] and store.get(book.name) == book
    with pytest.raises(ValueError, match="已满"):
        store.save(draft(name="另一份"))
    changed = store.save(draft(title="修订的路线"))
    with monkeypatch.context() as m:

        def interrupted(*_):
            raise OSError("中断")

        m.setattr(Path, "replace", interrupted)
        with pytest.raises(OSError):
            store.save(draft(title="未写完"))
    assert store.get(book.name) == changed and len(list(store.directory.iterdir())) == 2
    changed.notes.append("import os")
    with pytest.raises(ValueError):
        store.save(changed)
    store.delete(book.name)
    assert store.get(book.name) is None and macro.read_text() == "[]"


def test_oversize_corrupt_and_symlinked_files_are_not_recalled(tmp_path):
    store = PlaybookStore(tmp_path)
    store.directory.mkdir()
    (store.directory / "huge.json").write_bytes(b" " * (store.MAX_BYTES + 1))
    (store.directory / "bad.json").write_text("{broken")
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(draft()))
    (store.directory / "站台-1.json").symlink_to(outside)
    with pytest.raises(ValueError):
        store.get("huge")
    with pytest.raises(ValueError):
        store.delete("站台-1")
    with pytest.raises(ValueError):
        store.save(draft())
    assert not store.match("车站") and outside.exists()
    nested = PlaybookStore(tmp_path / "nested")
    nested.directory.parent.mkdir()
    nested.directory.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        nested.save(draft())
    assert nested.list() == []


def test_match_is_keyword_based_ranked_and_limited(tmp_path):
    store = PlaybookStore(tmp_path)
    for i in range(5):
        store.save(draft(name=f"guide_{i}", tags=[], verified_count=i))
    best = store.save(draft(tags=["车站", "Station"]))
    assert store.match("请在车站检查地图", limit=1) == [best]
    results = store.match("车站")
    assert len(results) == 3 and results[1].verified_count == 4
    assert store.match("STATION") == [best]
    assert store.match("自动战斗") == store.match("车站", limit=0) == []


def test_distill_latest_goal_successes_only_never_model_prose_or_sensitive_text(tmp_path):
    store = PlaybookStore(tmp_path)
    messages = [
        receipt("old_tool"),
        dict(kind="goal", text="去车站"),
        dict(kind="steer", text="贴左侧走"),
        dict(kind="steer", text="私聊：秘密"),
        dict(kind="approval_reply", text="已拒绝：改走正门"),
        dict(kind="summary", text="原始模型文本"),
        receipt("click_text", ok=False, summary="失败"),
        dict(receipt("run_action_batch"), kind="interrupted"),
        receipt("type_text", args={"text": "用户输入"}),
        receipt("finish_task", args={"summary": "模型自称成功"}),
    ]
    with pytest.raises(ValueError, match="成功工具回执"):
        store.distill_from_session("路线", "车站", "去车站", messages)
    messages += [
        receipt("move_direction", args={"direction": "w", "duration_ms": 500}, summary="密码内容"),
        receipt("run_action_batch", steps=[dict(tool="press_key", ok=True)]),
    ]
    book = store.distill_from_session("路线", "车站", "去车站", messages, linked_demo="站台")
    assert book.verified_count == 1 and book.linked_demo == "站台"
    assert all(s in str(book.notes) for s in ("贴左侧走", "改走正门", "direction=w", "press_key"))
    raw = (store.directory / "路线.json").read_text()
    assert all(
        s not in raw
        for s in (
            "原始模型",
            "失败",
            "用户输入",
            "密码",
            "秘密",
            "old_tool",
            "finish_task",
            "已拒绝",
        )
    )
    assert PlaybookStore(tmp_path).match("车站") == [book]
