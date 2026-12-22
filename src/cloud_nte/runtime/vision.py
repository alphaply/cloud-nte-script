import hashlib
import sys
import time
from collections import OrderedDict
from copy import deepcopy
from pathlib import Path
from threading import Lock


def release_unused_working_memory():
    """Return freed native OCR and frame buffers to Linux at an idle task boundary."""
    if sys.platform == "linux":
        import ctypes

        trim = getattr(ctypes.CDLL(None), "malloc_trim", None)
        if trim is not None:
            trim(ctypes.c_size_t(0))


class Vision:
    """Lazy CPU-only image recognition; one decoded frame can serve several checks."""

    def __init__(self, runtime: Path, *, profile: str = "balanced"):
        self.runtime = runtime
        self.profile = profile
        self._ocr = None
        self._ocr_lock = Lock()
        self._text_cache = OrderedDict()

    @staticmethod
    def decode(data: bytes):
        import cv2
        import numpy as np

        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            raise ValueError("Invalid frame")
        return frame

    @staticmethod
    def match(frame, template, threshold: float = 0.9) -> dict:
        import cv2

        if template.shape[0] > frame.shape[0] or template.shape[1] > frame.shape[1]:
            raise ValueError("Template exceeds frame size")
        scores = cv2.matchTemplate(frame, template, cv2.TM_SQDIFF_NORMED)
        minimum, _, point, _ = cv2.minMaxLoc(scores)
        confidence = 1.0 - minimum
        return {"matched": confidence >= threshold, "confidence": confidence, "point": point}

    def text(self, frame, roi: tuple[int, int, int, int] | None = None, *, keep_scale: bool = False) -> dict:
        if roi:
            x, y, w, h = roi
            if min(x, y) < 0 or min(w, h) <= 0 or x + w > frame.shape[1] or y + h > frame.shape[0]:
                raise ValueError("ROI outside frame")
            frame = frame[y : y + h, x : x + w]
        start = time.perf_counter()
        pixels = frame if frame.flags.c_contiguous else frame.tobytes()
        key = (
            frame.shape,
            frame.dtype.str,
            keep_scale,
            hashlib.blake2b(pixels, digest_size=16).digest(),
        )
        with self._ocr_lock:
            reading = self._text_cache.get(key)
            cache_hit = reading is not None
            if reading is None:
                if self._ocr is None:
                    self._ocr = self._load_ocr()
                text_det = getattr(self._ocr, "text_det", None) if keep_scale else None
                if text_det is not None:
                    # Keep native 1:1 pixels on narrow horizontal strips instead of
                    # upscaling the short edge or padding black rows to the det limit.
                    limit_side_len, limit_type = text_det.limit_side_len, text_det.limit_type
                    text_det.limit_side_len = max(frame.shape[:2])
                    text_det.limit_type = "max"
                    try:
                        result = self._ocr(frame)
                    finally:
                        text_det.limit_side_len, text_det.limit_type = limit_side_len, limit_type
                else:
                    result = self._ocr(frame)
                reading = {
                    "texts": list(result.txts or []),
                    "boxes": result.boxes.tolist() if result.boxes is not None else [],
                    "scores": [float(score) for score in result.scores]
                    if result.scores is not None else [],
                }
                self._text_cache[key] = reading
                if len(self._text_cache) > 32:
                    self._text_cache.popitem(last=False)
            self._text_cache.move_to_end(key)
        return {
            **deepcopy(reading),
            "latency_ms": (time.perf_counter() - start) * 1000,
            "cache_hit": cache_hit,
        }

    def text_strip(self, frame, roi: tuple[int, int, int, int] | None = None) -> dict:
        """Detect and recognize a narrow strip at 1:1 scale without black-border padding."""
        return self.text(frame, roi, keep_scale=True)

    def text_line(self, crop):
        """Recognize an already located line without running the text detector."""
        with self._ocr_lock:
            if self._ocr is None:
                self._ocr = self._load_ocr()
            # RapidOCR retains per-call stage switches on its shared engine.
            det, cls = self._ocr.use_det, self._ocr.use_cls
            try:
                result = self._ocr(crop, use_det=False, use_cls=False)
            finally:
                self._ocr.use_det, self._ocr.use_cls = det, cls
        if result.txts and len(result.txts) == 1 and result.scores is not None:
            return result.txts[0], float(result.scores[0])
        return "", 0.

    def _load_ocr(self):
        from rapidocr import RapidOCR

        config = self.runtime / "ocr-config.yaml"
        if not config.is_file():
            raise RuntimeError("OCR runtime missing; run scripts/prepare_runtime.py --models-only")
        params = {"Global.model_root_dir": str(self.runtime / "models")}
        if self.profile == "low_cpu":
            # 384 drops small HUD hotkey labels (F1/B) on compressed frames; 512 preserves recall at lower CPU than 736.
            params.update({"Det.limit_side_len": 512, "EngineConfig.onnxruntime.intra_op_num_threads": 1})
        return RapidOCR(config_path=str(config), params=params)
