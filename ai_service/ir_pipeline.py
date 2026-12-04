import cv2
import numpy as np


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


def fuse_symmetric_flip_boxes(orig_boxes: list, flip_boxes: list, iou_thr: float = 0.42, solo_penalty: float = 0.92) -> list:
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
) -> list:
    """
    Chạy suy luận Tầng 1 + Tầng 2 tối ưu cho cả khung vắng lẫn khung đông khách:
    1. Suy luận đối xứng Trái-Phải (Batch-2 Symmetric Flip WBF) trên toàn khung.
    2. Xác thực qua HeadVsBagVerifier (4 kênh hình thái) nếu được cung cấp.
    3. Cửa sổ Phóng đại Hàng xa độ phân giải gốc 1:1 (Far-Row High-Res Tile cho vùng y < 0.245H:
       các hàng xa J, K, L của Rạp 1, 2, 4 nơi đầu người chỉ rộng 16-22px dễ bị thu nhỏ còn 7x7px
       khi resize toàn khung). Áp cổng nghiêm ngặt (conf >= 0.44 và P(head) >= 0.50) để cứu đầu người nhỏ
       ở hàng xa mà không sinh bất kỳ báo giả nào trên tựa ghế trống.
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
        base_boxes = [bx for bx in fuse_symmetric_flip_boxes(orig_boxes, flip_boxes) if bx[4] >= conf]

    kept_boxes = verifier.filter_head_boxes(clean_bgr, base_boxes) if (verifier is not None and base_boxes) else list(base_boxes)

    if use_far_zoom and w >= 1280 and h >= 720:
        tx1, tx2 = int(round(0.25 * w)), int(round(0.75 * w))
        ty1, ty2 = 0, int(round(0.28 * h))
        tile = clean_bgr[ty1:ty2, tx1:tx2]
        tres = yolo_model.predict(tile, conf=0.44, iou=iou, imgsz=640, rect=True, classes=[0], augment=False, verbose=False)
        extra_far = []
        for b in tres[0].boxes:
            bx1, by1, bx2, by2 = b.xyxy[0].tolist()
            bconf = float(b.conf[0])
            gx1, gy1, gx2, gy2 = bx1 + tx1, by1 + ty1, bx2 + tx1, by2 + ty1
            if gy2 > 0.245 * h:
                continue
            cand = (gx1, gy1, gx2, gy2, bconf)
            if all(_box_iou(cand, kb) < 0.28 for kb in kept_boxes):
                extra_far.append(cand)
        if extra_far:
            if verifier is not None:
                probs = verifier.score_boxes(clean_bgr, extra_far)
                for cand, pr in zip(extra_far, probs):
                    if pr >= 0.50:
                        kept_boxes.append(cand)
            else:
                kept_boxes.extend(extra_far)

    return kept_boxes
