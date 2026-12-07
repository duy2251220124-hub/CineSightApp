import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import room_image_check


def _camera_frame(shift: int) -> np.ndarray:
    frame = np.full((360, 640, 3), 64, dtype=np.uint8)
    for left in (44, 481):
        for top in (38, 116, 194):
            cv2.rectangle(frame, (left + shift, top + 12), (left + shift + 23, top + 64), (190,) * 3, -1)
            cv2.line(frame, (left + shift, top + 12), (left + shift + 30, top + 64), (245,) * 3, 3)
    return frame


class TestRoomImageCheck(unittest.TestCase):
    def test_matches_camera_view_instead_of_occupants_and_allows_shared_reference(self):
        room1 = _camera_frame(5)
        room3 = _camera_frame(72)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for room, frame in (("room1", room1), ("room2", room1), ("room3", room3)):
                (root / f"seats_config_{room}.json").write_text("{}", encoding="utf-8")
                (root / f"{room}.jpg").write_bytes(cv2.imencode(".jpg", frame)[1].tobytes())

            with (
                patch.object(room_image_check, "_CALIBRATION_DIR", root),
                patch.object(room_image_check, "_SEATS_DIR", root),
            ):
                occupied = room3.copy()
                occupied[75:330, 165:474] = (210, 210, 210)
                self.assertEqual(room_image_check.match_camera_rooms(occupied), ("room3",))
                self.assertEqual(room_image_check.match_camera_rooms(room1), ("room1", "room2"))
                self.assertEqual(room_image_check.match_camera_rooms(np.zeros_like(room1)), ())
