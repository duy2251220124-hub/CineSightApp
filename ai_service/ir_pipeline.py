import cv2
import numpy as np
from seat_mapper import edge_seat_head_directions, process_ai_detections


_FLIP_SOLO_PENALTY = 0.92
_RECOVERY_VERIFY_THRESHOLD = 0.90


def preprocess_ir_frame(bgr_img: np.ndarray) -> tuple:
    """
    [Mục 6 & 13 - Tiền xử lý đồng nhất Training <-> Inference]:
    1. Chuẩn hóa 3 kênh xám đồng nhất (B=G=R) để triệt tiêu nhiễu sắc sai nén JPEG/RTSP,
       khớp 100% với miền ảnh huấn luyện hồng ngoại đơn sắc (hsv_h=0, hsv_s=0).
    2. Cân bằng sáng cục bộ CLAHE mềm khi khung hình thiếu sáng (brightness < 45).
    Trả về: (processed_bgr, brightness, sharpness, clahe_applied)
    """
    gray = cv2.cvtColor(bgr_img, cv2.COLOR_BGR2GRAY) if len(bgr_img.shape) == 3 else bgr_img.copy()
    brightness = round(float(np.mean(gray)), 2)
    sharpness = round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 2)
    clahe_applied = False
    if brightness < 45.0:
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        gray = clahe.apply(gray)
        clahe_applied = True
    clean_bgr = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    return clean_bgr, brightness, sharpness, clahe_applied


def _box_iou(a, b) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    aa = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
    ba = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / (aa + ba - inter)


def _tile_boxes(boxes, left, top, *, mirror_width=0) -> list:
    projected = []
    for box in boxes:
        x1, y1, x2, y2 = box.xyxy[0].tolist()
        if mirror_width:
            x1, x2 = mirror_width - x2, mirror_width - x1
        projected.append((x1 + left, y1 + top, x2 + left, y2 + top, float(box.conf[0])))
    return projected


def _duplicates_head(box, kept_boxes) -> bool:
    center_x = (box[0] + box[2]) / 2
    center_y = (box[1] + box[3]) / 2
    return any(
        _box_iou(box, kept) >= 0.28
        or (kept[0] <= center_x <= kept[2] and kept[1] <= center_y <= kept[3])
        for kept in kept_boxes
    )


def fuse_symmetric_flip_boxes(
    orig_boxes: list, flip_boxes: list, iou_thr: float = 0.42, solo_penalty: float = _FLIP_SOLO_PENALTY,
) -> list:
    """
    Hợp nhất Weighted Box Fusion (WBF) đối xứng Trái-Phải cho camera cố định rạp chiếu:
    - Nếu cả ảnh gốc và ảnh lật ngang đều phát hiện cùng 1 đầu người (IoU >= iou_thr):
      tọa độ được trung bình có trọng số theo conf, điểm tự tin lấy max(c1, c2) + thưởng đồng thuận nhẹ.
    - Nếu chỉ 1 chiều phát hiện (ví dụ khách nghiêng hẳn 1 bên ở ghế biên D11 hoặc C01):
      nhân hệ số solo_penalty nhẹ để giữ được người nghiêng thật mà vẫn chặn nhiễu đơn lẻ yếu.
    """
    used_f = [False] * len(flip_boxes)
    fused = []

    orig_sorted = sorted(orig_boxes, key=lambda x: -x[4])
    for ob in orig_sorted:
        best_j = -1
        best_iou = 0.0
        for j, fb in enumerate(flip_boxes):
            if used_f[j]:
                continue
            iou = _box_iou(ob, fb)
            if iou >= iou_thr and iou > best_iou:
                best_iou = iou
                best_j = j
        if best_j >= 0:
            used_f[best_j] = True
            fb = flip_boxes[best_j]
            w1, w2 = ob[4], fb[4]
            ws = max(1e-6, w1 + w2)
            fx1 = (ob[0] * w1 + fb[0] * w2) / ws
            fy1 = (ob[1] * w1 + fb[1] * w2) / ws
            fx2 = (ob[2] * w1 + fb[2] * w2) / ws
            fy2 = (ob[3] * w1 + fb[3] * w2) / ws
            fconf = min(0.995, max(w1, w2) + 0.04 * min(w1, w2))
            fused.append((fx1, fy1, fx2, fy2, fconf))
        else:
            fused.append((ob[0], ob[1], ob[2], ob[3], ob[4] * solo_penalty))

    for j, fb in enumerate(flip_boxes):
        if not used_f[j]:
            fused.append((fb[0], fb[1], fb[2], fb[3], fb[4] * solo_penalty))

    fused.sort(key=lambda x: -x[4])
    final_boxes = []
    for cand in fused:
        if any(_box_iou(cand, kept) >= 0.48 for kept in final_boxes):
            continue
        final_boxes.append(cand)
    return final_boxes


def _recover_lower_far_heads(model, frame, left, right, mirror_boxes, kept_boxes, verifier, iou):
    height = frame.shape[0]
    anchor_floor = 0.20 * height
    seeds = [
        box for box in mirror_boxes
        if box[1] + 0.78 * (box[3] - box[1]) >= anchor_floor
        and box[3] <= 0.245 * height
        and not _duplicates_head(box, kept_boxes)
    ]
    if not seeds:
        return []

    # Quét lại phần dưới vùng hàng xa với ngữ cảnh mở rộng theo chiều dọc.
    top, bottom = round(0.12 * height), round(0.35 * height)
    band = frame[top:bottom, left:right]
    results = model.predict(
        [band, cv2.flip(band, 1)], conf=0.10, iou=iou, imgsz=640, rect=True,
        classes=[0], augment=False, verbose=False,
    )
    direct = _tile_boxes(results[0].boxes, left, top)
    mirrored = _tile_boxes(results[1].boxes, left, top, mirror_width=right - left)
    candidates = [
        box for box in fuse_symmetric_flip_boxes(direct, mirrored)
        if box[1] + 0.78 * (box[3] - box[1]) >= anchor_floor
        and not _duplicates_head(box, kept_boxes)
        and any(_box_iou(box, seed) >= 0.42 for seed in seeds)
    ]
    if not candidates:
        return []

    scores = verifier.score_boxes(frame, candidates)
    legacy_scores = verifier.front_verifier.score_boxes(frame, candidates)
    recovered = []
    for box, score, legacy_score in zip(candidates, scores, legacy_scores):
        if (score >= verifier.prob_thresh and legacy_score >= _RECOVERY_VERIFY_THRESHOLD
                and not _duplicates_head(box, recovered)):
            recovered.append(box)
    return recovered


def _recover_repeated_group_heads(frame, pools, verifier, map_boxes, eligible, kept_boxes):
    matches = {}
    for view, boxes in enumerate(pools):
        for box in boxes:
            if box[4] < 0.14 or _duplicates_head(box, kept_boxes):
                continue
            seat = next(iter(map_boxes([box]) & eligible), None)
            if seat:
                matches.setdefault(seat, []).append((view, box))

    candidates = [(seat, box) for seat, entries in matches.items() for view, box in entries
                  if any(other_view != view and _box_iou(box, other) >= 0.42 for other_view, other in entries)]
    if not candidates:
        return []
    boxes = [box for _, box in candidates]
    scores = verifier.score_boxes(frame, boxes)
    compact = verifier.front_verifier.score_boxes(frame, boxes)
    confirmed = {box for box, score, legacy in zip(boxes, scores, compact)
                 if score >= max(0.80, verifier.prob_thresh) and legacy >= 0.95}
    remaining = [box for box in boxes if box not in confirmed]
    confirmed.update(verifier.review_group_head_contexts(frame, remaining))

    recovered = []
    for seat, box in sorted(candidates, key=lambda item: -item[1][4]):
        if seat in eligible and box in confirmed and not _duplicates_head(box, recovered):
            recovered.append(box)
            eligible.remove(seat)
    return recovered


def _recover_seat_group(model, frame, base_boxes, kept_boxes, original, mirrored, verifier, seats, iou):
    height, width = frame.shape[:2]
    scale_x, scale_y = 1920.0 / width, 1080.0 / height

    def map_boxes(boxes):
        anchors = [((a + c) / 2 * scale_x, (b + 0.78 * (d - b)) * scale_y, conf,
                    (c - a) * scale_x, (d - b) * scale_y) for a, b, c, d, conf in boxes]
        return process_ai_detections(anchors, seats)

    def agreement(box, views):
        return min(max((_box_iou(box, other) for other in view), default=0.0) for view in views)

    # Chỉ quét lại ở độ phân giải cao khi nhiều ghế liền nhau có khung YOLO
    # từ hai hướng nhưng cả nhóm bị bộ xác thực loại.
    pending = [box for box in base_boxes if box[4] >= 0.35 and not _duplicates_head(box, kept_boxes)
               and agreement(box, (original, mirrored)) >= 0.60]
    if len(pending) < 3:
        return []
    occupied = map_boxes(kept_boxes)
    missing = set().union(*(map_boxes([box]) for box in pending)) - occupied
    groups = set()
    for seat in sorted(missing):
        row = seat.rstrip("0123456789")
        column = seat[len(row):]
        if not column:
            continue
        run = {f"{row}{int(column) + offset:02d}" for offset in range(3)}
        if run <= missing:
            groups.update(run)
    if not groups:
        return []

    results = model.predict([frame, cv2.flip(frame, 1)], conf=0.12, iou=iou, imgsz=960,
                            classes=[0], augment=False, verbose=False)
    views = (_tile_boxes(results[0].boxes, 0, 0), _tile_boxes(results[1].boxes, 0, 0, mirror_width=width))
    higher_boxes = fuse_symmetric_flip_boxes(*views)
    candidates, candidate_seats = [], []
    for box in higher_boxes:
        if box[4] < 0.20 or agreement(box, views) < 0.60 or _duplicates_head(box, kept_boxes):
            continue
        seat = next(iter(map_boxes([box]) & groups), None)
        if seat:
            candidates.append(box)
            candidate_seats.append(seat)
    recovered = []
    if candidates:
        scores = verifier.score_boxes(frame, candidates)
        compact = verifier.front_verifier.score_boxes(frame, candidates)
        for box, seat, score, legacy in zip(candidates, candidate_seats, scores, compact):
            if seat in groups and score >= max(0.80, verifier.prob_thresh) and legacy >= 0.95:
                recovered.append(box)
                groups.remove(seat)

    if len(groups) >= 2:
        # Nếu cả cụm vẫn thiếu, xác nhận từng khung bằng độ chồng lấp giữa các
        # độ phân giải. Vùng xét lại gồm các ghế quanh cụm, không lấp ghế theo số đếm.
        nearby = set()
        for seat in groups:
            row = seat.rstrip("0123456789")
            column = seat[len(row):]
            if len(row) == 1:
                nearby.update(f"{chr(code)}{column}" for code in range(max(ord('A'), ord(row) - 2), ord(row) + 3))
        eligible = (groups | nearby) - occupied
        eligible.difference_update(map_boxes(recovered))
        extra = model.predict([frame, cv2.flip(frame, 1)], conf=0.08, iou=iou, imgsz=1024,
                              classes=[0], augment=False, verbose=False)
        extra_boxes = fuse_symmetric_flip_boxes(_tile_boxes(extra[0].boxes, 0, 0),
                                                _tile_boxes(extra[1].boxes, 0, 0, mirror_width=width))
        recovered.extend(_recover_repeated_group_heads(frame, (base_boxes, higher_boxes, extra_boxes), verifier,
                                                       map_boxes, eligible, [*kept_boxes, *recovered]))
    return recovered


def predict_heads_ir(
    yolo_model,
    bgr_img: np.ndarray,
    conf: float = 0.20,
    iou: float = 0.45,
    imgsz: int = 800,
    use_flip_wbf: bool = True,
    already_preprocessed: bool = False,
    verifier=None,
    use_far_zoom: bool = True,
    seats_config=None,
) -> list:
    """
    Chạy suy luận Tầng 1 + Tầng 2 tối ưu cho cả khung vắng lẫn khung đông khách:
    1. Suy luận đối xứng Trái-Phải (Batch-2 Symmetric Flip WBF) trên toàn khung.
    2. Xác thực qua HeadVsBagVerifier (4 kênh hình thái) nếu được cung cấp.
    3. Cửa sổ Phóng đại Hàng xa độ phân giải gốc 1:1 (Far-Row High-Res Tile cho vùng y < 0.245H:
       các hàng xa J, K, L của Rạp 1, 2, 4 nơi đầu người chỉ rộng 16-22px dễ bị thu nhỏ còn 7x7px
       khi resize toàn khung). Khung điểm thấp chỉ được bổ sung khi phòng đông
       và bộ xác thực xác nhận đầu người với điểm từ 0.90.
    """
    clean_bgr = bgr_img if already_preprocessed else preprocess_ir_frame(bgr_img)[0]
    h, w = clean_bgr.shape[:2]

    if not use_flip_wbf:
        res = yolo_model.predict(clean_bgr, conf=conf, iou=iou, imgsz=imgsz, classes=[0], augment=False, verbose=False)
        base_boxes = [
            (float(b.xyxy[0][0]), float(b.xyxy[0][1]), float(b.xyxy[0][2]), float(b.xyxy[0][3]), float(b.conf[0]))
            for r in res
            for b in r.boxes
        ]
    else:
        raw_conf = max(0.12, conf * 0.80)
        flip_bgr = cv2.flip(clean_bgr, 1)
        res = yolo_model.predict([clean_bgr, flip_bgr], conf=raw_conf, iou=iou, imgsz=imgsz, classes=[0], augment=False, verbose=False)
        orig_boxes = [
            (float(b.xyxy[0][0]), float(b.xyxy[0][1]), float(b.xyxy[0][2]), float(b.xyxy[0][3]), float(b.conf[0]))
            for b in res[0].boxes
        ]
        flip_boxes = [
            (w - float(b.xyxy[0][2]), float(b.xyxy[0][1]), w - float(b.xyxy[0][0]), float(b.xyxy[0][3]), float(b.conf[0]))
            for b in res[1].boxes
        ]
        fused_boxes = fuse_symmetric_flip_boxes(orig_boxes, flip_boxes)
        base_boxes = [box for box in fused_boxes if box[4] >= conf]

    kept_boxes = verifier.filter_head_boxes(clean_bgr, base_boxes) if (verifier is not None and base_boxes) else list(base_boxes)

    lower_far_mirrors = []
    if use_far_zoom and w >= 1280 and h >= 720:
        far_conf = 0.44
        recover_small_heads = len(kept_boxes) >= 40 and getattr(verifier, "model", None) is not None
        review_lower_far = (
            recover_small_heads and use_flip_wbf
            and getattr(verifier, "front_verifier", None) is not None
        )
        tx1, tx2 = int(round(0.25 * w)), int(round(0.75 * w))
        ty1, ty2 = 0, int(round(0.28 * h))
        tile = clean_bgr[ty1:ty2, tx1:tx2]
        tres = yolo_model.predict(tile, conf=0.20 if recover_small_heads else far_conf,
                                  iou=iou, imgsz=640, rect=True, classes=[0], augment=False, verbose=False)
        extra_far = []
        for b in tres[0].boxes:
            bx1, by1, bx2, by2 = b.xyxy[0].tolist()
            bconf = float(b.conf[0])
            gx1, gy1, gx2, gy2 = bx1 + tx1, by1 + ty1, bx2 + tx1, by2 + ty1
            if gy2 > 0.245 * h:
                continue
            cand = (gx1, gy1, gx2, gy2, bconf)
            # Vùng phóng đại có thể chỉ khoanh một phần của đầu đã thấy trên toàn ảnh.
            if not _duplicates_head(cand, kept_boxes):
                extra_far.append(cand)
        if verifier is None:
            kept_boxes.extend(extra_far)
        else:
            probs = verifier.score_boxes(clean_bgr, extra_far) if extra_far else []
            uncertain = [
                cand for cand, prob in zip(extra_far, probs)
                if cand[4] < far_conf and 0.50 <= prob < _RECOVERY_VERIFY_THRESHOLD
            ] if recover_small_heads and use_flip_wbf else []
            corroborated = set()
            if uncertain or review_lower_far:
                mirrored = yolo_model.predict(
                    cv2.flip(tile, 1), conf=0.12 if review_lower_far else 0.20,
                    iou=iou, imgsz=640, rect=True, classes=[0], augment=False, verbose=False,
                )
                mirror_boxes = _tile_boxes(mirrored[0].boxes, tx1, ty1, mirror_width=tx2 - tx1)
                if review_lower_far:
                    lower_far_mirrors = mirror_boxes
                # Giữ ngưỡng của lượt xác nhận hàng xa hiện hành.
                corroborated = {
                    cand for cand in uncertain
                    if any(box[4] >= 0.20 and _box_iou(cand, box) >= 0.42 for box in mirror_boxes)
                }
            for cand, pr in zip(extra_far, probs):
                required_prob = 0.50 if cand[4] >= far_conf else _RECOVERY_VERIFY_THRESHOLD
                if pr >= required_prob or cand in corroborated:
                    kept_boxes.append(cand)

    if (use_flip_wbf and getattr(verifier, "in_channels", 0) == 4
            and getattr(verifier, "model", None) is not None):
        # Chỉ phục hồi khung sát ngưỡng nếu bộ xác thực vẫn tin cậy khi bỏ tín hiệu vị trí.
        near_threshold = [
            box for box in fused_boxes
            if raw_conf <= box[4] < conf
            and all(_box_iou(box, kept) < 0.28 for kept in kept_boxes)
        ]
        if near_threshold:
            probs = verifier.score_boxes(clean_bgr, near_threshold)
            strong = [box for box, prob in zip(near_threshold, probs) if prob >= _RECOVERY_VERIFY_THRESHOLD]
            if strong:
                neutral_probs = verifier.score_boxes(clean_bgr, strong, neutral_position=True)
                for box, prob in zip(strong, neutral_probs):
                    if prob >= _RECOVERY_VERIFY_THRESHOLD and all(_box_iou(box, kept) < 0.28 for kept in kept_boxes):
                        kept_boxes.append(box)
            recover_front = getattr(verifier, "recover_front_heads", None)
            if recover_front is not None:
                pending = [
                    box for box in near_threshold
                    if all(_box_iou(box, kept) < 0.28 for kept in kept_boxes)
                ]
                for box in recover_front(clean_bgr, pending, weak=True):
                    if all(_box_iou(box, kept) < 0.28 for kept in kept_boxes):
                        kept_boxes.append(box)

    if lower_far_mirrors:
        kept_boxes.extend(_recover_lower_far_heads(
            yolo_model, clean_bgr, tx1, tx2, lower_far_mirrors, kept_boxes, verifier, iou,
        ))
    if use_flip_wbf and getattr(verifier, "front_verifier", None) is not None:
        pending = []
        edge_pending = []
        eligible = [box for box in fused_boxes if box[4] >= max(0.30, conf) or raw_conf <= box[4] < conf]
        edge_boxes = edge_seat_head_directions(eligible, seats_config, clean_bgr.shape)
        for box in eligible:
            if box[3] - box[1] < 0.025 * h or _duplicates_head(box, kept_boxes):
                continue
            # Giữ khung sát ngưỡng YOLO chỉ khi tọa độ hai chiều vẫn chồng khớp rõ.
            overlaps = [[(_box_iou(box, other), other[4]) for other in view] for view in (orig_boxes, flip_boxes)]
            support = min(max((overlap for overlap, confidence in view if confidence >= conf or overlap >= 0.42), default=0.0)
                          for view in overlaps)
            if box[4] >= max(0.30, conf) and support >= 0.20:
                pending.append((box, support))
            if box in edge_boxes:
                raw_support = min(max((overlap for overlap, _ in view), default=0.0) for view in overlaps)
                if box[4] < conf:
                    if raw_support >= 0.65 and edge_boxes[box]:
                        edge_pending.append((box, raw_support, edge_boxes[box]))
                elif raw_support >= 0.42 or box[4] >= 0.40:
                    edge_pending.append((box, raw_support, edge_boxes[box]))
        if pending:
            recovered = set(verifier.recover_upper_heads(clean_bgr, pending))
            for box, _ in pending:
                if box in recovered and not _duplicates_head(box, kept_boxes):
                    kept_boxes.append(box)
        edge_pending = [candidate for candidate in edge_pending if not _duplicates_head(candidate[0], kept_boxes)]
        if edge_pending:
            for box in verifier.recover_edge_heads(clean_bgr, edge_pending, detector_threshold=conf):
                if not _duplicates_head(box, kept_boxes):
                    kept_boxes.append(box)
        if seats_config and w >= 1920 and imgsz < 960 and len(kept_boxes) >= 40:
            kept_boxes.extend(_recover_seat_group(yolo_model, clean_bgr, fused_boxes, kept_boxes,
                                                  orig_boxes, flip_boxes, verifier, seats_config, iou))
    return kept_boxes
