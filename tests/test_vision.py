from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cloud_nte.runtime.vision import Vision


def test_ocr_reuses_only_identical_pixels_and_keeps_boxes_in_crop_coordinates(tmp_path):
    np = pytest.importorskip("numpy")
    vision = Vision(tmp_path)
    vision._ocr = Mock(return_value=SimpleNamespace(
        txts=("进入游戏",), boxes=np.array([[[2, 3], [8, 3], [8, 7], [2, 7]]]), scores=(.99,),
    ))
    frame = np.zeros((16, 24, 3), dtype=np.uint8)
    crop = (4, 2, 10, 9)
    first = vision.text(frame, crop)
    identical = vision.text(frame.copy(), crop)
    assert not first["cache_hit"] and identical["cache_hit"]
    assert identical["boxes"] == first["boxes"]
    identical["boxes"][0][0][0] = -1
    assert vision.text(frame, crop)["boxes"][0][0] == [2, 3]

    frame[2, 4, 0] = 1
    assert not vision.text(frame, crop)["cache_hit"]
    assert vision._ocr.call_count == 2


def test_low_cpu_ocr_keeps_512_detector_limit(tmp_path, monkeypatch):
    import rapidocr

    (tmp_path / "ocr-config.yaml").write_text("{}", encoding="utf-8")
    captured = {}

    def fake_rapid_ocr(*, config_path, params):
        captured["config_path"] = config_path
        captured["params"] = params
        return "ocr-instance"

    monkeypatch.setattr(rapidocr, "RapidOCR", fake_rapid_ocr)
    assert Vision(tmp_path, profile="low_cpu")._load_ocr() == "ocr-instance"
    assert captured["params"] == {
        "Global.model_root_dir": str(tmp_path / "models"),
        "Det.limit_side_len": 512,
        "EngineConfig.onnxruntime.intra_op_num_threads": 1,
    }

def test_single_line_restores_shared_engine_stages(tmp_path):
    import numpy as np

    engine = Mock(use_det=True, use_cls=True)
    def run(frame, *, use_det, use_cls):
        engine.use_det, engine.use_cls = use_det, use_cls
        return SimpleNamespace(txts=("1/3",), scores=(.99,))
    engine.side_effect = run
    vision = Vision(tmp_path)
    vision._ocr = engine
    assert vision.text_line(np.zeros((20, 80, 3), dtype=np.uint8)) == ("1/3", .99)
    assert engine.use_det and engine.use_cls
