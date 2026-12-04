import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from seat_mapper import process_ai_detections


class TestSeatMapperRegressions(unittest.TestCase):
    def test_collision_preserves_the_existing_margin_for_an_interior_seat(self):
        seats = {
            "K05": [(80, 90), (125, 90), (125, 140), (80, 140)],
            "K06": [(132, 90), (177, 90), (177, 140), (132, 140)],
            "K07": [(184, 90), (229, 90), (229, 140), (184, 140)],
        }
        detections = [
            (100, 110, 0.90, 30, 32),
            (114, 110, 0.65, 30, 32),
        ]

        occupied, boxes = process_ai_detections(detections, seats, return_details=True)

        self.assertEqual(occupied, {"K05", "K06"})
        self.assertEqual(boxes.keys(), occupied)

    def test_collision_does_not_promote_a_box_outside_the_seat_margin(self):
        seats = {
            "I09": [(33, 90), (78, 90), (78, 140), (33, 140)],
            "I10": [(80, 90), (125, 90), (125, 140), (80, 140)],
            "I11": [(132, 90), (177, 90), (177, 140), (132, 140)],
        }
        detections = [
            (100, 110, 0.90, 30, 32),
            (114, 110, 0.65, 30, 32),
        ]

        self.assertEqual(process_ai_detections(detections, seats), {"I10"})

    def test_collision_still_recovers_a_neighbor_inside_the_seat_margin(self):
        seats = {
            "G01": [(636, 272), (687, 272), (687, 334), (636, 334)],
            "G02": [(693, 273), (745, 273), (745, 338), (693, 338)],
        }
        detections = [
            (718, 289, 0.75, 34, 36),
            (698, 288, 0.42, 34, 35),
        ]

        self.assertEqual(process_ai_detections(detections, seats), {"G01", "G02"})
