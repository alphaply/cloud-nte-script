import time
from pathlib import Path
from threading import Lock


class Vision:
    """Lazy CPU-only image recognition; one decoded frame can serve several checks."""

    def __init__(self, runtime: Path):
        self.runtime = runtime
        self._ocr = None
        self._ocr_lock = Lock()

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

    def text(self, frame, roi: tuple[int, int, int, int] | None = None) -> dict:
        if roi:
            x, y, w, h = roi
            if min(x, y) < 0 or min(w, h) <= 0 or x + w > frame.shape[1] or y + h > frame.shape[0]:
                raise ValueError("ROI outside frame")
            frame = frame[y : y + h, x : x + w]
        start = time.perf_counter()
        with self._ocr_lock:
            if self._ocr is None:
                from rapidocr import RapidOCR

                config = self.runtime / "ocr-config.yaml"
                if not config.is_file():
                    raise RuntimeError("OCR runtime missing; run scripts/prepare_runtime.py --models")
                self._ocr = RapidOCR(
                    config_path=str(config),
                    params={"Global.model_root_dir": str(self.runtime / "models")},
                )
            result = self._ocr(frame)
        return {
            "texts": list(result.txts or []),
            "boxes": result.boxes.tolist() if result.boxes is not None else [],
            "scores": [float(score) for score in result.scores]
            if result.scores is not None
            else [],
            "latency_ms": (time.perf_counter() - start) * 1000,
        }
