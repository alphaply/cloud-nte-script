import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.game.common.visual import TextHit, load_template
from cloud_nte.game.inspection.presets import load_presets, save_preset
from cloud_nte.game.inspection.studio_tools import (
    capture_template_and_match,
    export_sanitized_fixture,
    reload_status,
    roi_ocr,
)


def game(tmp_path):
    frame = SimpleNamespace(pixels=np.full((540, 960, 3), 255, np.uint8))
    return SimpleNamespace(
        ctx=SimpleNamespace(artifact_dir=tmp_path / "game-inspection"),
        current=frame,
        frame=AsyncMock(return_value=frame),
        vision=Mock(),
        texts=AsyncMock(),
    )


async def test_roi_copyable_code_and_normalized_boxes(tmp_path):
    g = game(tmp_path)
    g.texts.return_value = [TextHit("确'认", 0.98, 0.5, 0.4, 0.2, 0.1)]
    result = await roi_ocr(g, [0.2, 0.3, 0.6, 0.4])
    g.texts.assert_awaited_once_with((0.2, 0.3, 0.6, 0.4), fresh=True)
    (hit,) = result["hits"]
    assert hit["score"] == 0.98 and hit["box"] == pytest.approx((0.4, 0.35, 0.2, 0.1))
    compile(f"async def probe(game):\n    {hit['code']}", "probe", "exec")
    assert "await game.find(" in hit["code"] and "region=(0.2, 0.3, 0.6, 0.4)" in hit["code"]
    for region in [[0, 0, 0, 1], [0.5, 0.5, 1, 0.5], [-0.1, 0, 0.5, 1], (float("nan"), 0, 1, 1)]:
        with pytest.raises(ValueError):
            await roi_ocr(g, region)
    g.current.stale = True
    with pytest.raises(ValueError, match="未刷新"):
        await roi_ocr(g, [0, 0, 1, 1])


async def test_template_1080p_scoring_and_containment(tmp_path):
    g = game(tmp_path)
    g.current.pixels[108:162, 192:288] = np.random.default_rng(1).integers(0, 255, (54, 96, 3))
    region = (0.2, 0.2, 0.1, 0.1)
    result = await capture_template_and_match(g, region, "拍卖")
    assert Path(result["path"]) == g.ctx.artifact_dir / "draft-templates/拍卖.png"
    assert load_template(Path(result["path"])).shape == (108, 192, 3)
    assert len(result["hits"]) == 5
    assert result["hits"][0]["score"] > 0.999
    assert result["hits"][0]["box"] == pytest.approx(region)
    assert not (await capture_template_and_match(g, region, "test", match=False))["hits"]
    with pytest.raises(ValueError):
        await capture_template_and_match(g, region, "../escape")


@pytest.mark.parametrize("ocr", [False, True])
async def test_fixture_masks_before_ocr_without_touching_source(tmp_path, ocr):
    g = game(tmp_path)
    g.vision.text.return_value = {"texts": ["场景"]}
    export = await export_sanitized_fixture(g, "demo", with_ocr=ocr)
    folder = Path(export["path"])
    assert folder.parent == g.ctx.artifact_dir / "fixtures"
    pixels = load_template(folder / "frame.png")
    assert not pixels[round(540 * 0.95) :].any()
    assert not pixels[round(540 * 0.79) :, : round(960 * 0.23)].any()
    assert pixels[470, 700].all() and pixels[300, 80].all() and g.current.pixels.all()
    assert json.loads((folder / "meta.json").read_text())["masked"] == ["bottom_uid", "chat"]
    assert (folder / "ocr.json").exists() is ocr
    if ocr:
        assert np.array_equal(g.vision.text.call_args.args[0], pixels)
    else:
        g.vision.text.assert_not_called()
    with pytest.raises(ValueError):
        await export_sanitized_fixture(g, "../../test")


def test_revision_syntax_and_preset_roundtrip(tmp_path):
    code = tmp_path / "draft.py"
    code.write_text("x = 1")
    assert reload_status(tmp_path)["source_revision"]
    code.write_text("x = 1\nif :")
    bad = reload_status(tmp_path)
    assert not bad["ok"] and bad["file"] == "draft.py" and bad["line"] == 2
    groups = load_presets(tmp_path)
    assert list(groups) == [
        "常用诊断",
        "日常与体力",
        "轨外之境",
        "即刻落槌",
        "异象竞逐",
        "锄大地警车",
        "专项草稿",
        "自定义",
    ]
    assert len(groups["锄大地警车"]) == 20
    assert {steps[0]["name"] for steps in groups["轨外之境"].values()} == {"trackless_realm_preview"}
    steps = [{"name": "session_status"}]
    save_preset(tmp_path, "新玩法", steps)
    assert load_presets(tmp_path)["自定义"]["新玩法"] == steps
