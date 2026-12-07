from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np


_BASE_DIR = Path(__file__).resolve().parent
_CALIBRATION_DIR = _BASE_DIR / "calibration_images"
_SEATS_DIR = _BASE_DIR / "seats_configs"
_MIN_MATCH = 0.60
_MATCH_MARGIN = 0.20


def _wall_features(image: np.ndarray) -> tuple[np.ndarray, ...]:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, (640, 360), interpolation=cv2.INTER_AREA)
    gray = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    gray = cv2.GaussianBlur(gray.astype(np.float32), (5, 5), 1.0)
    dx = cv2.Sobel(gray, cv2.CV_32F, 1, 0)
    dy = cv2.Sobel(gray, cv2.CV_32F, 0, 1)
    magnitude, angle = cv2.cartToPolar(dx, dy)

    # So sánh hướng cạnh của tường và lối đi, ngoài vùng ghế và chữ camera.
    angle = (angle % np.pi) * (6 / np.pi)
    magnitude = np.minimum(magnitude, 100)
    channels = []
    for orientation in range(6):
        distance = np.abs(angle - orientation)
        weight = np.maximum(0, 1 - np.minimum(distance, 6 - distance))
        channels.append(cv2.GaussianBlur(weight * magnitude, (0, 0), 4)[::3, ::3])
    features = np.stack(channels, axis=-1)

    patches = []
    for top in (38, 116, 194):
        for left in (44, 481):
            patch = features[top // 3:(top + 76) // 3, left // 3:(left + 115) // 3].ravel()
            centered = patch - patch.mean()
            patches.append(centered / max(np.linalg.norm(centered), 1.0))
    return tuple(patches)


@lru_cache(maxsize=32)
def _reference_features(path: Path, modified_ns: int, size: int) -> tuple[np.ndarray, ...]:
    frame = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    return _wall_features(frame) if frame is not None else ()


def match_camera_rooms(image: np.ndarray) -> tuple[str, ...]:
    """Trả các phòng có góc camera khớp trong phạm vi sai số của phép so sánh."""
    if image.shape[0] < 120 or image.shape[1] < 200:
        return ()

    features = _wall_features(image)
    scores = {}
    for config in sorted(_SEATS_DIR.glob("seats_config_*.json")):
        room_id = config.stem.removeprefix("seats_config_")
        path = _CALIBRATION_DIR / f"{room_id}.jpg"
        if not path.is_file():
            path = path.with_suffix(".png")
        try:
            stat = path.stat()
            reference = _reference_features(path, stat.st_mtime_ns, stat.st_size)
        except (OSError, cv2.error):
            continue
        if reference:
            scores[room_id] = float(np.median([
                np.dot(patch, sample) for patch, sample in zip(features, reference)
            ]))

    best = max(scores.values(), default=0.0)
    return tuple(
        room_id for room_id, score in scores.items()
        if score >= _MIN_MATCH and best - score < _MATCH_MARGIN
    )
