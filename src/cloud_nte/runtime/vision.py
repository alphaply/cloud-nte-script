import hashlib
import os
import sys
import time
from collections import OrderedDict
from copy import deepcopy
from pathlib import Path
from threading import Lock

from cloud_nte.core.resources import available_cpus


def _ocr_threads(profile: str, cpu_count: int | None = None) -> int:
    # Keep the low-power profile single-threaded even on a four-core NAS.
    # The video decoder, browser and OpenCV share that same CPU budget.
    if profile == "low_cpu":
        return 1
    if cpu_count is None:
        cpu_count = max(1, int(available_cpus(os.cpu_count() or 2)))
    return min(4, cpu_count, max(2, cpu_count - 1))


def configure_vision_worker(profile):
    """Limit OpenCV once in the isolated game worker, before starting OCR."""
    import cv2

    cv2.setNumThreads(1 if profile == "low_cpu" else min(2, _ocr_threads(profile)))


def try_write_png(path: Path, pixels) -> bool:
    """Save optional evidence using Python's Unicode file API."""
    import cv2

    try:
        ok, encoded = cv2.imencode(".png", pixels)
        if not ok:
            return False
        path.write_bytes(encoded.tobytes())
        return True
    except (OSError, cv2.error):
        return False


def video_writer(path: Path, codec: str, fps: float, size: tuple[int, int]):
    """FFmpeg accepts UTF-8. Windows Media Foundation assumes the system code page."""
    import cv2

    filename = str(path)
    backend = cv2.CAP_FFMPEG if os.name == "nt" and not filename.isascii() else cv2.CAP_ANY
    return cv2.VideoWriter(filename, backend, cv2.VideoWriter_fourcc(*codec), fps, size)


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
        self._det_limit, self._strip_limit = (512, 960) if profile == "low_cpu" else (736, 1312)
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
                if keep_scale or min(frame.shape[:2]) <= self._det_limit:
                    result = self._recognize_strip(frame, keep_scale=keep_scale)
                else:
                    # Keep RapidOCR's original min policy for full frames (small HUD labels).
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

    def _recognize_strip(self, frame, *, keep_scale: bool):
        # RapidOCR loads the detector lazily, including after a recognition-only call.
        detector = getattr(self._ocr, "text_det", None)
        if detector is None and hasattr(self._ocr, "_load_det_model"):
            self._ocr._load_det_model()
            detector = self._ocr.text_det
        if detector is None:
            return self._ocr(frame)
        short, long = sorted(frame.shape[:2])
        limit, mode = detector.limit_side_len, detector.limit_type
        if not keep_scale and short < 260 and long > 0:
            # Tiny HUD glyphs (12px F1/B hotkeys on 640x180 over sunlit foliage,
            # HP on 640x86, 3m on 111x44) need upscaling up to 512 short-edge,
            # while capping the long edge at 1920 prevents narrow strips from
            # exploding into 3808x512 / 4576x512 tensors.
            target = min(512, short * 4, max(short, round(short * 1920 / long)))
            detector.limit_side_len = target
            detector.limit_type = "min"
        else:
            detector.limit_side_len = min(long, self._strip_limit)
            detector.limit_type = "max"
        try:
            result = self._ocr(frame)
            # Resampling tiny distance crops from 720p softens the strokes.
            # Retry empty micro-crops once with mild sharpening when edge energy is low.
            if not keep_scale and short < 48 and long <= 160 and not result.txts:
                import cv2

                if cv2.Laplacian(frame, cv2.CV_32F).var() < 0.5 * frame.var():
                    blurred = cv2.GaussianBlur(frame, (5, 5), 1.5)
                    frame = cv2.addWeighted(frame, 3, blurred, -2, 0)
                    result = self._ocr(frame)
            return result
        finally:
            detector.limit_side_len, detector.limit_type = limit, mode

    def text_strip(self, frame, roi: tuple[int, int, int, int] | None = None) -> dict:
        """Recognize at native scale up to the profile's long-edge cap."""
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
        params = {
            "Global.model_root_dir": str(self.runtime / "models"),
            "Global.use_cls": False,
            "Det.limit_side_len": self._det_limit,
            "EngineConfig.onnxruntime.intra_op_num_threads": _ocr_threads(self.profile),
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
        return RapidOCR(config_path=str(config), params=params)
