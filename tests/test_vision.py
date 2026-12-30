import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cloud_nte.runtime.vision import Vision, _ocr_threads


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


@pytest.mark.parametrize(("cores", "low", "balanced"), [
    (1, 1, 1), (2, 1, 2), (3, 1, 2), (4, 1, 3), (5, 1, 4), (16, 1, 4),
])
def test_ocr_threads(cores, low, balanced):
    assert _ocr_threads("low_cpu", cores) == low
    assert _ocr_threads("balanced", cores) == balanced


def test_ocr_threads_unknown_cpu_count(monkeypatch):
    monkeypatch.setattr("os.cpu_count", lambda: None)
    monkeypatch.setattr("cloud_nte.runtime.vision.available_cpus", lambda n: n)
    assert _ocr_threads("low_cpu") == 1
    assert _ocr_threads("balanced") == 2


@pytest.mark.parametrize(("files", "expected"), [
    ({"cpu.max": "200000 100000"}, 2),
    ({"cpu.max": "50000 100000"}, .5),
    ({"cpu.max": "max 100000"}, 6),
    ({"cpu.max": "0 100000"}, 6),
    ({"cpu.cfs_period_us": "100000", "cpu.cfs_quota_us": "300000"}, 3),
])
def test_native_pools_respect_quota_and_affinity(monkeypatch, files, expected):
    import cv2

    from cloud_nte.core.resources import available_cpus
    from cloud_nte.runtime.vision import configure_vision_worker

    monkeypatch.setattr("os.sched_getaffinity", lambda _: set(range(6)), raising=False)
    monkeypatch.setattr("os.cpu_count", lambda: 10)
    def read(path):
        return files.get(Path(path).name, "")

    assert available_cpus(10, read) == expected
    monkeypatch.setattr("cloud_nte.runtime.vision.available_cpus", lambda n: available_cpus(n, read))
    assert _ocr_threads("low_cpu") == 1
    assert _ocr_threads("balanced") <= max(1, int(expected))
    set_threads = Mock()
    monkeypatch.setattr(cv2, "setNumThreads", set_threads)
    configure_vision_worker("low_cpu")
    set_threads.assert_called_once_with(1)


@pytest.mark.parametrize(("profile", "limit", "threads"), [("low_cpu", 512, 1), ("balanced", 736, 3)])
def test_ocr_profile_on_four_cores(tmp_path, monkeypatch, profile, limit, threads):
    import rapidocr

    (tmp_path / "ocr-config.yaml").write_text("{}", encoding="utf-8")
    monkeypatch.setattr("os.cpu_count", lambda: 4)
    monkeypatch.setattr("cloud_nte.runtime.vision.available_cpus", lambda n: n)
    factory = Mock()
    monkeypatch.setattr(rapidocr, "RapidOCR", factory)
    Vision(tmp_path, profile=profile)._load_ocr()
    assert factory.call_args.kwargs["params"] == {
        "Global.model_root_dir": str(tmp_path / "models"),
        "Global.use_cls": False,
        "Det.limit_side_len": limit,
        "EngineConfig.onnxruntime.intra_op_num_threads": threads,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
    }


@pytest.mark.parametrize(("profile", "limit", "cap"), [("low_cpu", 512, 960), ("balanced", 736, 1312)])
@pytest.mark.parametrize("keep_scale", [False, True])
def test_lazy_detector_scaling_on_first_crop_and_later_frames(tmp_path, profile, limit, cap, keep_scale):
    import numpy as np

    vision = Vision(tmp_path, profile=profile)
    engine = Mock(text_det=None)
    vision._ocr = engine
    settings = []

    def load():
        engine.text_det = SimpleNamespace(limit_side_len=limit, limit_type="min")

    def recognize(frame):
        settings.append((engine.text_det.limit_side_len, engine.text_det.limit_type))
        return SimpleNamespace(txts=(), scores=None, boxes=None)

    engine._load_det_model.side_effect = load
    engine.side_effect = recognize
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    vision.text(frame, (580, 20, 760, 85), keep_scale=keep_scale)
    vision.text(frame, (1113, 410, 537, 324))
    vision.text(frame, (0, 0, 1920, limit))
    vision.text(frame, (0, 0, 1920, limit + 1))
    vision.text_strip(frame)
    vision.text(frame)
    engine._load_det_model.assert_called_once_with()
    first = (760, "max") if keep_scale else (215, "min")
    assert settings == [first, (537, "max"), (cap, "max"), (limit, "min"), (cap, "max"), (limit, "min")]
    assert (engine.text_det.limit_side_len, engine.text_det.limit_type) == (limit, "min")


@pytest.mark.parametrize(("width", "height", "keep_scale", "first_setting", "retries"), [
    (111, 44, False, (176, "min"), True),
    (160, 30, False, (120, "min"), True),
    (111, 44, True, (111, "max"), False),
    (161, 44, False, (176, "min"), False),
    (111, 48, False, (192, "min"), False),
    (760, 85, False, (215, "min"), False),
])
def test_empty_micro_crop_retries_only_once_with_bounded_scale(tmp_path, width, height, keep_scale, first_setting, retries):
    import numpy as np

    vision = Vision(tmp_path, profile="low_cpu")
    detector = SimpleNamespace(limit_side_len=512, limit_type="min")
    settings = []

    def recognize(frame):
        settings.append((detector.limit_side_len, detector.limit_type))
        return SimpleNamespace(txts=(), scores=None, boxes=None)

    vision._ocr = Mock(text_det=detector, side_effect=recognize)
    # Give the synthetic image non-zero contrast with low edge energy so the sharpen retry triggers.
    crop = np.linspace(0, 200, height * width * 3, dtype=np.uint8).reshape(height, width, 3)
    vision.text(crop, keep_scale=keep_scale)
    expected = [first_setting, first_setting] if retries else [first_setting]
    assert settings == expected
    assert (detector.limit_side_len, detector.limit_type) == (512, "min")


def test_real_micro_crop_reads_distance_with_original_coordinates(tmp_path):
    source = Path(".runtime")
    if not (source / "ocr-config.yaml").is_file():
        pytest.skip("OCR runtime not prepared")
    runtime = tmp_path / "中文 用户" / "AppData" / "Local" / "CloudNTE" / "runtime" / "assets"
    shutil.copytree(source / "models", runtime / "models")
    shutil.copyfile(source / "ocr-config.yaml", runtime / "ocr-config.yaml")
    vision = Vision(runtime, profile="low_cpu")
    fixture = Path(__file__).parent / "fixtures" / "treasure_chess_close.png"
    result = vision.text(vision.decode(fixture.read_bytes()), (1, 9, 111, 44))
    assert result["texts"] == ["3m"]
    assert result["scores"][0] >= 0.85
    assert all(0 <= x <= 111 and 0 <= y <= 44 for x, y in result["boxes"][0])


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
