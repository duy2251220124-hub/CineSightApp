import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from seat_mapper import edge_seat_head_directions, generate_alerts, process_ai_detections
from phone_usage import find_suspected_phone_seats
from bag_verifier import HeadVsBagVerifier
from ir_pipeline import _recover_lower_far_heads, _recover_repeated_group_heads, _recover_seat_group, predict_heads_ir


class TestSeatMapperRegressions(unittest.TestCase):
    def test_far_tile_ignores_duplicate_center_but_keeps_a_separate_head(self):
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        full = SimpleNamespace(xyxy=np.array([[740, 66, 766, 92]]), conf=[0.90])
        duplicate = SimpleNamespace(xyxy=np.array([[412, 70, 430, 95]]), conf=[0.55])
        neighbor = SimpleNamespace(xyxy=np.array([[442, 68, 460, 91]]), conf=[0.62])
        detector = Mock()
        detector.predict.side_effect = [
            [SimpleNamespace(boxes=[full])],
            [SimpleNamespace(boxes=[duplicate, neighbor])],
        ]

        boxes = predict_heads_ir(detector, frame, use_flip_wbf=False, already_preprocessed=True)

        self.assertEqual(boxes, [(740, 66, 766, 92, 0.90), (762, 68, 780, 91, 0.62)])

    def test_flip_recovery_requires_confirmation_without_the_position_channel(self):
        frame = np.zeros((120, 200, 3), dtype=np.uint8)
        normal = SimpleNamespace(xyxy=np.array([[20, 20, 40, 40]]), conf=[0.81])
        weak_head = SimpleNamespace(xyxy=np.array([[60, 20, 80, 40]]), conf=[0.197])
        ambiguous = SimpleNamespace(xyxy=np.array([[100, 20, 120, 40]]), conf=[0.207])
        detector = Mock()
        detector.predict.return_value = [
            SimpleNamespace(boxes=[normal, weak_head, ambiguous]),
            SimpleNamespace(boxes=[]),
        ]
        verifier = Mock(in_channels=4, model=object())
        verifier.filter_head_boxes.side_effect = lambda _, boxes: list(boxes)
        verifier.score_boxes.side_effect = [[0.96, 0.99], [0.83, 0.94]]
        verifier.recover_front_heads.return_value = []

        boxes = predict_heads_ir(detector, frame, already_preprocessed=True, verifier=verifier, use_far_zoom=False)

        self.assertEqual(boxes, [(20, 20, 40, 40, 0.81 * 0.92), (60, 20, 80, 40, 0.197 * 0.92)])
        self.assertEqual(verifier.score_boxes.call_args.kwargs, {"neutral_position": True})

    def test_crowded_far_tile_keeps_only_the_weak_head_supported_by_mirror(self):
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        full = [
            SimpleNamespace(xyxy=np.array([[x, 300, x + 15, 320]]), conf=[0.90])
            for x in range(25, 1025, 25)
        ]
        supported = SimpleNamespace(xyxy=np.array([[130, 40, 160, 60]]), conf=[0.34])
        unsupported = SimpleNamespace(xyxy=np.array([[230, 40, 260, 60]]), conf=[0.33])
        mirror = SimpleNamespace(xyxy=np.array([[480, 40, 510, 60]]), conf=[0.30])
        detector = Mock()
        detector.predict.side_effect = [
            [SimpleNamespace(boxes=full), SimpleNamespace(boxes=[])],
            [SimpleNamespace(boxes=[supported, unsupported])],
            [SimpleNamespace(boxes=[mirror])],
        ]
        verifier = Mock(in_channels=4, model=object(), front_verifier=None)
        verifier.filter_head_boxes.side_effect = lambda _, boxes: list(boxes)
        verifier.score_boxes.return_value = [0.74, 0.74]

        result = predict_heads_ir(detector, frame, already_preprocessed=True, verifier=verifier)

        self.assertEqual(len(result), 41)
        self.assertEqual(result[-1], (450, 40, 480, 60, 0.34))

    def test_overlapping_crop_recovery_checks_the_lower_part_of_far_rows(self):
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        upper = (450, 90, 475, 115, 0.25)
        lower = (500, 134, 529, 161, 0.14)
        detection = SimpleNamespace(xyxy=np.array([[180, 48, 209, 75]]), conf=[0.15])
        detector = Mock()
        detector.predict.return_value = [SimpleNamespace(boxes=[detection]), SimpleNamespace(boxes=[])]
        verifier = Mock(prob_thresh=0.215)
        verifier.score_boxes.return_value = [0.34]
        verifier.front_verifier.score_boxes.return_value = [0.97]

        self.assertEqual(_recover_lower_far_heads(detector, frame, 320, 960, [upper], [], verifier, 0.45), [])
        recovered = _recover_lower_far_heads(detector, frame, 320, 960, [upper, lower], [], verifier, 0.45)

        self.assertEqual(recovered, [(500, 134, 529, 161, 0.15 * 0.92)])
        detector.predict.assert_called_once()

    def test_single_seat_change_suggestion_preserves_both_alerts(self):
        result = generate_alerts({"C11", "A03"}, {"F11", "A03"}, "room1", 136)

        self.assertEqual(result["missing_guests"], ["C11"])
        self.assertEqual(result["illegal_occupants"], ["F11"])
        self.assertEqual(result["seat_change_suggestion"], {"from_seat": "C11", "to_seat": "F11"})

        same_tier = generate_alerts({"C11"}, {"C10"}, "room1", 136)
        self.assertEqual(same_tier["seat_change_suggestion"], {"from_seat": "C11", "to_seat": "C10"})

    def test_seat_change_suggestion_does_not_pair_ambiguous_alerts(self):
        for checked, occupied in (
            ({"C11"}, {"C11", "F11"}),
            ({"C11"}, {"F10", "F11"}),
            ({"C10", "C11"}, {"F10", "F11"}),
        ):
            with self.subTest(checked=checked, occupied=occupied):
                result = generate_alerts(checked, occupied, "room1", 136)
                self.assertIsNone(result["seat_change_suggestion"])

    def test_cross_row_collision_needs_vertical_overlap(self):
        seats = {
            "J13": [(885, 115), (914, 116), (914, 152), (882, 152)],
            "I09": [(892, 160), (928, 160), (927, 208), (887, 209)],
        }
        second = (919.34, 188.36, 0.50, 17.4, 16.67)
        near_i09 = (898.79, 173.35, 0.823, 27.94, 32.47)
        overlaps_j13 = (898.79, 163.0, 0.823, 27.94, 32.47)

        self.assertEqual(process_ai_detections([near_i09, second], seats), {"I09"})
        self.assertEqual(process_ai_detections([overlaps_j13, second], seats), {"I09", "J13"})

    def test_edge_fallback_does_not_skip_occupied_seats_to_another_row(self):
        seats = {
            "K04": [(100, 60), (120, 60), (120, 100), (100, 100)],
            "K05": [(124, 60), (144, 60), (144, 100), (124, 100)],
            "L06": [(112, 22), (132, 22), (132, 52), (112, 52)],
        }
        occupied = [(110, 76, 0.82, 17, 22), (134, 76, 0.78, 17, 22)]
        gap = (122, 64, 0.34, 18, 23)
        actual_head = (122, 48, 0.54, 18, 23)

        self.assertEqual(process_ai_detections([*occupied, gap], seats), {"K04", "K05"})
        self.assertEqual(process_ai_detections([*occupied, actual_head], seats), {"K04", "K05", "L06"})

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

    def test_phone_candidate_requires_local_colored_light_near_a_mapped_head(self):
        frame = np.full((1080, 1920, 3), 65, dtype=np.uint8)
        boxes = {"D10": (90, 90, 150, 150, 0.80), "D11": (160, 90, 220, 150, 0.81)}
        frame[132:147, 106:126] = (245, 220, 196)
        frame[132:147, 176:196] = (245, 245, 245)

        self.assertEqual(find_suspected_phone_seats(frame, boxes), ["D10"])
        self.assertEqual(find_suspected_phone_seats(frame, {}), [])

    def test_verifier_reviews_strong_rejected_boxes_without_their_position(self):
        class PerspectiveModel(torch.nn.Module):
            def forward(self, batch):
                return (0.55 - batch[:, 3, 0, 0]) * 20

        verifier = HeadVsBagVerifier(weights_path="")
        verifier.in_channels = 4
        verifier.model = PerspectiveModel()
        frame = np.full((120, 200), 65, dtype=np.uint8)
        accepted = (30, 20, 50, 40, 0.40)
        recovered = (74, 83, 94, 103, 0.68)
        weak = (100, 83, 120, 103, 0.34)
        bypassed = (133, 83, 153, 103, 0.72)
        boxes = [accepted, recovered, weak, bypassed]

        self.assertEqual(verifier.filter_head_boxes(frame, boxes), [accepted, recovered, bypassed])
        self.assertEqual(verifier.filter_head_boxes(frame, boxes, prob_thresh=0.90), [accepted, bypassed])

    def test_verifier_reviews_core_only_for_boxes_still_rejected(self):
        verifier = HeadVsBagVerifier(weights_path="")
        verifier.in_channels = 4
        verifier.model = torch.nn.Identity()
        frame = np.full((120, 200), 65, dtype=np.uint8)
        first = (30, 83, 50, 103, 0.68)
        second = (74, 83, 94, 103, 0.68)
        weak = (100, 83, 120, 103, 0.34)

        with patch.object(verifier, "_score_boxes", side_effect=[[0.04, 0.04, 0.04], [0.79, 0.12], [0.86]]) as score:
            self.assertEqual(verifier.filter_head_boxes(frame, [first, second, weak]), [first, second])

        score.assert_called_with(frame, [second], normalize_core=True)

    def test_verifier_requires_two_scales_and_keeps_the_original_box(self):
        verifier = HeadVsBagVerifier(weights_path="")
        verifier.in_channels = 4
        verifier.model = torch.nn.Identity()
        frame = np.full((120, 200), 65, dtype=np.uint8)
        confirmed = (30, 83, 50, 103, 0.44)
        inconsistent = (74, 83, 94, 103, 0.59)
        scores = [[0.10, 0.10], [0.12, 0.12], [0.12, 0.12],
                  [0.67, 0.25, 0.27, 0.61, 0.83, 0.20, 0.20, 0.20]]

        with patch.object(verifier, "_score_boxes", side_effect=scores) as score, patch.object(
            verifier, "_review_upper_part", return_value=[False]
        ):
            self.assertEqual(verifier.filter_head_boxes(frame, [confirmed, inconsistent]), [confirmed])

        review_boxes = score.call_args.args[1]
        self.assertEqual(len(review_boxes), 8)
        for x1, y1, x2, y2, _ in review_boxes[:4]:
            self.assertAlmostEqual((x1 + x2) / 2, 40)
            self.assertAlmostEqual((y1 + y2) / 2, 93)

    def test_upper_head_review_needs_two_votes(self):
        verifier = HeadVsBagVerifier(weights_path="")
        boxes = [(30, 80, 50, 100, 0.52), (70, 80, 90, 100, 0.55)]
        img = np.zeros((120, 160), dtype=np.uint8)
        with patch.object(verifier, "score_boxes", side_effect=[[0.91, 0.92], [0.60, 0.35]]) as score:
            self.assertEqual(verifier._review_upper_part(img, boxes, 0.50), [True, False])
        for call in score.call_args_list:
            self.assertLess(call.args[1][0][1], boxes[0][1])

    def test_shifted_review_requires_neutral_support_and_votes_on_both_axes(self):
        verifier = HeadVsBagVerifier(weights_path="")
        verifier.in_channels = 4
        verifier.model = torch.nn.Identity()
        frame = np.zeros((120, 180), dtype=np.uint8)
        confirmed = (20, 55, 46, 82, 0.476)
        no_neutral_agreement = (65, 55, 92, 82, 0.63)
        one_axis = (107, 55, 135, 82, 0.51)
        scores = [
            [0.172, 0.171, 0.18],
            [0.237, 0.199, 0.24],
            [0.15, 0.15, 0.15],
            [0.713, 0.319, 0.27, 0.602, 0.68, 0.49, 0.45, 0.40],
        ]

        with (patch.object(verifier, "_score_boxes", side_effect=scores) as score,
              patch.object(verifier, "_review_at_different_scales", return_value=[False] * 3),
              patch.object(verifier, "_review_upper_part", return_value=[False] * 3)):
            self.assertEqual(verifier.filter_head_boxes(frame, [confirmed, no_neutral_agreement, one_axis]), [confirmed])

        self.assertEqual(len(score.call_args.args[1]), 8)
        self.assertEqual(score.call_args.kwargs, {"neutral_position": True, "normalize_core": True})

    def test_front_review_limits_legacy_and_requires_context_for_weak_heads(self):
        verifier = HeadVsBagVerifier(weights_path="")
        verifier.front_verifier = Mock()
        verifier.front_verifier.score_boxes.return_value = [0.94, 0.95]
        img = np.zeros((120, 160), dtype=np.uint8)
        far = (12, 30, 28, 48, 0.65)
        confirmed = (40, 48, 55, 66, 0.20)
        rejected = (70, 66, 87, 84, 0.20)
        with patch.object(verifier, "score_boxes", return_value=[0.60, 0.10]):
            self.assertEqual(verifier.recover_front_heads(img, [far, confirmed, rejected], weak=True), [confirmed])
        verifier.front_verifier.score_boxes.assert_called_once_with(img, [confirmed, rejected])

    def test_upper_recovery_requires_compact_and_context_evidence(self):
        verifier = HeadVsBagVerifier(weights_path="")
        verifier.front_verifier = Mock()
        img = np.zeros((120, 240), dtype=np.uint8)
        supported = (10, 50, 30, 80, 0.51)
        false_bag = (50, 50, 70, 80, 0.68)
        weak = (90, 50, 110, 80, 0.33)
        low_overlap = (130, 50, 150, 80, 0.33)
        compact_failure = (170, 50, 190, 80, 0.45)
        candidates = [(supported, 0.26), (false_bag, 0.88), (weak, 0.74),
                      (low_overlap, 0.32), (compact_failure, 0.62)]
        verifier.front_verifier.score_boxes.side_effect = [[0.99] * 9 + [0.88], [0.95]]
        expanded = [0.70, 0.65, 0.12, 0.12, 0.12, 0.12] + [0.15] * 18
        with patch.object(verifier, "_score_boxes", side_effect=[expanded, [0.10, 0.23, 0.12]]):
            self.assertEqual(verifier.recover_upper_heads(img, candidates), [supported, weak])
        verifier.front_verifier.score_boxes.assert_called_with(img, [weak])

    def test_weak_upper_crop_uses_two_vertical_checks_on_the_same_side(self):
        verifier = HeadVsBagVerifier(weights_path="")
        verifier.front_verifier = Mock()
        img = np.zeros((120, 180), dtype=np.uint8)
        confirmed = (10, 45, 30, 70, 0.33)
        split_votes = (55, 45, 75, 70, 0.34)
        no_compact_pair = (95, 45, 115, 70, 0.33)
        pairs = [(confirmed, 0.86), (split_votes, 0.80), (no_compact_pair, 0.88)]
        verifier.front_verifier.score_boxes.side_effect = [
            [0.99, 0.96] * 3,
            [0.99, 0.50, 0.99, 0.55] * 2 + [0.99, 0.50, 0.55, 0.99],
        ]
        with patch.object(verifier, "_score_boxes", side_effect=[[0.73, 0.23, 0.73, 0.21],
                                                              [0.61, 0.12, 0.32, 0.67]]):
            self.assertEqual(verifier.recover_upper_heads(img, pairs), [confirmed])

    def test_upper_recovery_accepts_lower_raw_score_only_with_strong_overlap(self):
        frame = np.zeros((120, 200, 3), dtype=np.uint8)
        detector = Mock()
        detector.predict.return_value = [
            SimpleNamespace(boxes=[SimpleNamespace(xyxy=np.array([[18, 30, 40, 55]]), conf=[0.18]),
                                   SimpleNamespace(xyxy=np.array([[111, 30, 133, 55]]), conf=[0.18])]),
            SimpleNamespace(boxes=[SimpleNamespace(xyxy=np.array([[159, 30, 181, 55]]), conf=[0.44]),
                                   SimpleNamespace(xyxy=np.array([[82, 30, 104, 55]]), conf=[0.44])]),
        ]
        verifier = Mock(in_channels=4, model=object())
        verifier.filter_head_boxes.return_value = []
        verifier.score_boxes.return_value = [0.0]
        verifier.recover_front_heads.return_value = []
        verifier.recover_upper_heads.side_effect = lambda _, candidates: [box for box, _ in candidates]
        recovered = predict_heads_ir(detector, frame, use_far_zoom=False, verifier=verifier)
        self.assertEqual(len(recovered), 1)
        self.assertAlmostEqual(recovered[0][4], 0.44 + 0.04 * 0.18)

    def test_edge_review_uses_calibrated_position_and_head_width(self):
        seats = {
            "D13": [(550, 520), (600, 520), (600, 610), (550, 610)],
            "D12": [(612, 520), (662, 520), (662, 610), (612, 610)],
            "D11": [(672, 520), (722, 520), (722, 610), (672, 610)],
        }
        # Khung 960×540 có kích thước bằng một nửa sơ đồ hiệu chuẩn.
        left = (278, 250, 296, 275, 0.47)
        right = (337, 250, 355, 275, 0.42)
        interior = (312, 250, 330, 275, 0.69)
        overwide = (336, 250, 358, 275, 0.64)
        aisle = (251, 250, 270, 275, 0.60)
        edge_without_room_to_shift = (269, 250, 287, 275, 0.52)
        boxes = [left, right, interior, overwide, aisle, edge_without_room_to_shift]
        self.assertEqual(edge_seat_head_directions(boxes, seats, (540, 960)),
                         {left: -1, right: 1, edge_without_room_to_shift: 0})

    def test_phone_glow_works_in_grayscale_and_rejects_broad_brightness(self):
        frame = np.full((1080, 1920, 3), 65, dtype=np.uint8)
        boxes = {
            "A02": (90, 90, 142, 140, 0.80),
            "A03": (180, 90, 232, 140, 0.80),
            "A04": (270, 90, 322, 140, 0.80),
        }
        frame[142:154, 109:124] = 253
        frame[90:170, 180:232] = 253
        frame[118:121, 290:294] = 253
        self.assertEqual(find_suspected_phone_seats(frame, boxes), ["A02"])

    def test_small_screen_below_head_uses_the_complete_light_region(self):
        frame = np.full((1080, 1920, 3), 65, dtype=np.uint8)
        boxes = {"B03": (90, 90, 170, 170, 0.80)}
        frame[186:198, 124:136] = 231
        frame[186:194, 124:136] = 252
        self.assertEqual(find_suspected_phone_seats(frame, boxes), ["B03"])

    def test_higher_resolution_recheck_requires_three_adjacent_candidates(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        seats = {f"D{11+i}": [(x, 200), (x+40, 200), (x+40, 250), (x, 250)]
                 for i, x in enumerate((60, 115, 170))}
        boxes = [(x+9, 187, x+29, 222, 0.55) for x in (60, 115, 170)]
        def prediction(box, mirrored=False):
            x1, y1, x2, y2, conf = box
            rect = [1920-x2, y1, 1920-x1, y2] if mirrored else [x1, y1, x2, y2]
            return SimpleNamespace(xyxy=np.array([rect]), conf=[conf])
        detector = Mock()
        detector.predict.return_value = [SimpleNamespace(boxes=[prediction(box, flip) for box in boxes])
                                         for flip in (False, True)]
        verifier = Mock(prob_thresh=0.215)
        verifier.score_boxes.return_value = [0.92, 0.16, 0.97]
        verifier.front_verifier.score_boxes.return_value = [0.99, 0.99, 0.99]
        self.assertFalse(_recover_seat_group(detector, frame, boxes[:2], [], boxes, boxes, verifier, seats, 0.45))
        detector.predict.assert_not_called()
        found = _recover_seat_group(detector, frame, boxes, [], boxes, boxes, verifier, seats, 0.45)
        self.assertEqual([tuple(round(v) for v in box[:4]) for box in found],
                         [boxes[0][:4], boxes[2][:4]])
        self.assertEqual(detector.predict.call_args.kwargs["imgsz"], 960)

    def test_group_recheck_rejects_boxes_seen_at_only_one_resolution(self):
        frame = np.zeros((120, 240, 3), dtype=np.uint8)
        seen_twice = (20, 40, 48, 72, 0.24)
        at_higher_resolution = (22, 40, 49, 71, 0.19)
        seen_once = (72, 40, 95, 72, 0.54)
        overlapping_but_other_seat = (74, 40, 97, 72, 0.55)
        seat_by_box = {seen_twice: "D13", at_higher_resolution: "D13", seen_once: "D12",
                       overlapping_but_other_seat: "D11"}
        pools = ([seen_twice, seen_once], [at_higher_resolution, overlapping_but_other_seat])
        verifier = Mock(prob_thresh=0.215)
        verifier.score_boxes.return_value = [0.98, 0.99]
        verifier.front_verifier.score_boxes.return_value = [0.97, 0.98]
        verifier.review_group_head_contexts.return_value = []
        eligible = {"D11", "D12", "D13"}
        found = _recover_repeated_group_heads(frame, pools, verifier,
                                              lambda boxes: {seat_by_box[boxes[0]]}, eligible, [])
        self.assertEqual(found, [seen_twice])
        self.assertEqual(eligible, {"D11", "D12"})

    def test_edge_box_below_detector_threshold_requires_two_strong_crops(self):
        verifier = HeadVsBagVerifier(weights_path="")
        verifier.front_verifier = Mock()
        verifier.front_verifier.score_boxes.return_value = [0.99, 0.99, 0.99]
        img = np.zeros((160, 240), dtype=np.uint8)
        box = (80, 58, 110, 97, 0.18)
        self.assertEqual(verifier.recover_edge_heads(img, [(box, 0.64, -1)]), [])
        with patch.object(verifier, "_score_boxes", side_effect=[[0.96, 0.80, 0.98], [0.99, 0.80, 0.94]]):
            self.assertEqual(verifier.recover_edge_heads(img, [(box, 0.68, -1)]), [box])
        with patch.object(verifier, "_score_boxes", side_effect=[[0.96, 0.80, 0.98], [0.99, 0.80, 0.89]]):
            self.assertEqual(verifier.recover_edge_heads(img, [(box, 0.68, -1)]), [])
