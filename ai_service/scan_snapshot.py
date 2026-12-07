import datetime
import json
import os
import re
from typing import Optional

import cv2
import numpy as np

from database import get_active_alerts, get_room_by_id, get_seats
from seat_mapper import load_seats_config, normalize_seat

_TZ_VN = datetime.timezone(datetime.timedelta(hours=7))
_BASE_DIR = os.path.dirname(__file__)
SCAN_SNAPSHOTS_DIR = os.path.join(_BASE_DIR, "uploads", "scan_snapshots")
CALIBRATION_DIR = os.path.join(_BASE_DIR, "calibration_images")
MAX_SAVED_SESSIONS = 60

VIOLATION_ALERT_TYPES = frozenset({"illegal_occupant", "duplicate_scan", "forged_ticket"})


def _clean_room_id(room_id: str) -> str:
    raw = str(room_id or "").replace("seats_config_", "").strip().lower()
    return re.sub(r"[^a-z0-9_]", "", raw)


def _safe_show_key(show_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(show_id or "").strip())


def _snapshot_paths(clean_room: str, show_id: str) -> tuple[str, str]:
    key = f"{clean_room}__{_safe_show_key(show_id)}"
    return (
        os.path.join(SCAN_SNAPSHOTS_DIR, f"{key}_raw.jpg"),
        os.path.join(SCAN_SNAPSHOTS_DIR, f"{key}_meta.json"),
    )


def _prune_old_snapshots(max_sessions: int = MAX_SAVED_SESSIONS) -> None:
    if not os.path.isdir(SCAN_SNAPSHOTS_DIR):
        return
    metas = []
    for fname in os.listdir(SCAN_SNAPSHOTS_DIR):
        if fname.endswith("_meta.json"):
            fpath = os.path.join(SCAN_SNAPSHOTS_DIR, fname)
            try:
                metas.append((os.path.getmtime(fpath), fname[:-10]))
            except OSError:
                continue
    if len(metas) <= max_sessions:
        return
    metas.sort(key=lambda x: x[0])
    for _, prefix in metas[: len(metas) - max_sessions]:
        for suffix in ("_raw.jpg", "_meta.json"):
            target = os.path.join(SCAN_SNAPSHOTS_DIR, f"{prefix}{suffix}")
            try:
                if os.path.isfile(target):
                    os.remove(target)
            except OSError:
                pass


def save_scan_snapshot(
    room_id: str,
    show_id: str,
    raw_bgr: np.ndarray,
    tap_A: set,
    tap_B: set,
    alert_result: dict,
    seat_boxes_1920: dict,
    trigger_source: str = "MANUAL",
) -> Optional[dict]:
    """Lưu khung hình gốc lúc chưa quét và siêu dữ liệu phát hiện AI để dựng ảnh so sánh Trước/Sau."""
    clean_room = _clean_room_id(room_id)
    clean_show = str(show_id or "").strip()
    if not clean_room or not clean_show or raw_bgr is None or raw_bgr.size == 0:
        return None

    os.makedirs(SCAN_SNAPSHOTS_DIR, exist_ok=True)
    raw_path, meta_path = _snapshot_paths(clean_room, clean_show)

    frame = raw_bgr
    h_img, w_img = frame.shape[:2]
    if w_img > 1920:
        scale = 1920.0 / float(w_img)
        frame = cv2.resize(frame, (1920, max(1, int(round(h_img * scale)))), interpolation=cv2.INTER_AREA)
        h_img, w_img = frame.shape[:2]

    ok, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    if not ok:
        return None
    with open(raw_path, "wb") as f:
        f.write(encoded.tobytes())

    captured_at = datetime.datetime.now(_TZ_VN).isoformat(timespec="seconds")
    meta = {
        "room_id": clean_room,
        "show_id": clean_show,
        "captured_at": captured_at,
        "trigger_source": str(trigger_source or "MANUAL").strip().upper(),
        "image_width": int(w_img),
        "image_height": int(h_img),
        "tap_A": sorted(normalize_seat(s) for s in (tap_A or [])),
        "tap_B": sorted(normalize_seat(s) for s in (tap_B or [])),
        "illegal_occupants": sorted(normalize_seat(s) for s in (alert_result or {}).get("illegal_occupants", [])),
        "missing_guests": sorted(normalize_seat(s) for s in (alert_result or {}).get("missing_guests", [])),
        "phone_usage_seats": sorted(normalize_seat(s) for s in (alert_result or {}).get("phone_usage_seats", [])),
        "seat_boxes": {
            normalize_seat(k): [round(float(v), 1) for v in vals[:4]] + ([round(float(vals[4]), 3)] if len(vals) >= 5 else [])
            for k, vals in (seat_boxes_1920 or {}).items()
            if vals and len(vals) >= 4
        },
    }
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    _prune_old_snapshots()
    return meta


def _compute_seat_rect(
    seat_id: str,
    seats_config: dict,
    seat_boxes_1920: dict,
    img_w: int,
    img_h: int,
) -> Optional[tuple[int, int, int, int]]:
    """Tính khung hình chữ nhật nổi bật quanh hành khách/ghế trong tọa độ pixel ảnh."""
    sx = float(img_w) / 1920.0
    sy = float(img_h) / 1080.0

    poly = seats_config.get(seat_id)
    poly_rect = None
    if poly and len(poly) >= 3:
        pts = np.array(poly, dtype=np.float32)
        px1 = float(pts[:, 0].min()) * sx
        py1 = float(pts[:, 1].min()) * sy
        px2 = float(pts[:, 0].max()) * sx
        py2 = float(pts[:, 1].max()) * sy
        poly_rect = (px1, py1, px2, py2)

    box = (seat_boxes_1920 or {}).get(seat_id)
    box_rect = None
    if box and len(box) >= 4:
        bx1 = float(box[0]) * sx
        by1 = float(box[1]) * sy
        bx2 = float(box[2]) * sx
        by2 = float(box[3]) * sy
        bw = max(8.0, bx2 - bx1)
        bh = max(8.0, by2 - by1)
        # Mở rộng nhẹ khung đầu người để bao gọn cả phần đầu và vai/lưng ghế
        box_rect = (
            bx1 - 0.14 * bw,
            by1 - 0.10 * bh,
            bx2 + 0.14 * bw,
            by2 + 0.42 * bh,
        )

    if poly_rect and box_rect:
        x1 = min(poly_rect[0], box_rect[0])
        y1 = min(poly_rect[1], box_rect[1])
        x2 = max(poly_rect[2], box_rect[2])
        y2 = max(poly_rect[3], box_rect[3])
    elif box_rect:
        x1, y1, x2, y2 = box_rect
    elif poly_rect:
        x1, y1, x2, y2 = poly_rect
    else:
        return None

    rx1 = max(2, min(img_w - 4, int(round(x1))))
    ry1 = max(2, min(img_h - 4, int(round(y1))))
    rx2 = max(rx1 + 8, min(img_w - 2, int(round(x2))))
    ry2 = max(ry1 + 8, min(img_h - 2, int(round(y2))))
    return (rx1, ry1, rx2, ry2)


def _resolve_empty_room_image_path(clean_room: str) -> Optional[str]:
    """Trả về ảnh gốc phòng chiếu lúc ghế trống để đối chiếu với ảnh hành khách vi phạm."""
    candidates = [
        os.path.join(CALIBRATION_DIR, f"{clean_room}.jpg"),
    ]
    if clean_room != "room3":
        candidates.append(os.path.join(CALIBRATION_DIR, "room_empty.jpg"))
    candidates.append(os.path.join(CALIBRATION_DIR, f"{clean_room}_annotated.jpg"))
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def build_snapshot_context(room_id: str, show_id: Optional[str] = None) -> dict:
    """Tổng hợp nguồn ảnh gốc + danh sách ghế vi phạm thực tế hiện hành để dựng ảnh đối chiếu."""
    clean_room = _clean_room_id(room_id)
    if not clean_room:
        raise ValueError("Thiếu mã phòng chiếu hợp lệ.")

    seats_config = load_seats_config(clean_room)
    room_rec = get_room_by_id(clean_room)
    if not room_rec and not seats_config:
        raise LookupError(f"Không tìm thấy phòng chiếu '{clean_room}'.")

    clean_show = str(show_id or "").strip()
    empty_path = _resolve_empty_room_image_path(clean_room)
    raw_path = None
    meta = None
    snapshot_source = "calibration_fallback"

    if clean_show:
        cand_raw, cand_meta = _snapshot_paths(clean_room, clean_show)
        if os.path.isfile(cand_raw):
            raw_path = cand_raw
            snapshot_source = "live_scan"
            if os.path.isfile(cand_meta):
                try:
                    with open(cand_meta, "r", encoding="utf-8") as f:
                        meta = json.load(f)
                except Exception:
                    meta = None

    if raw_path is None:
        if empty_path:
            raw_path = empty_path
        else:
            raise LookupError(f"Chưa có hình ảnh camera nào cho phòng '{clean_room}'.")
    if empty_path is None:
        empty_path = raw_path

    # Đọc kích thước ảnh thật
    img_probe = cv2.imread(raw_path)
    if img_probe is None or img_probe.size == 0:
        raise LookupError(f"Không thể đọc tệp ảnh camera cho phòng '{clean_room}'.")
    img_h, img_w = img_probe.shape[:2]

    # Lấy trạng thái cảnh báo ĐANG MỞ trong SQLite để ảnh tự cập nhật ngay khi admin xử lý từng ghế
    active_alerts = get_active_alerts(clean_room)
    if clean_show:
        active_alerts = [a for a in active_alerts if str(a.get("show_id") or "").strip() == clean_show]

    viol_set = set()
    miss_set = set()
    phone_set = set()
    for a in active_alerts:
        sid = a.get("seat_id")
        if not sid:
            continue
        ns = normalize_seat(sid)
        atype = str(a.get("alert_type") or "").strip().lower()
        if atype == "missing_guest":
            miss_set.add(ns)
        elif atype in VIOLATION_ALERT_TYPES:
            viol_set.add(ns)
        elif atype == "suspected_phone_usage":
            phone_set.add(ns)

    # Nếu phiên đã xử lý xong (lịch sử) và có meta snapshot thì giữ nguyên dữ liệu lúc quét
    if not active_alerts and meta:
        viol_set = {normalize_seat(s) for s in meta.get("illegal_occupants", [])}
        miss_set = {normalize_seat(s) for s in meta.get("missing_guests", [])}
        phone_set = {normalize_seat(s) for s in meta.get("phone_usage_seats", [])}

    live_tap_A = get_seats(clean_room, clean_show) if clean_show else set()
    meta_tap_B = {normalize_seat(s) for s in (meta or {}).get("tap_B", [])}
    phone_set.intersection_update((meta or {}).get("phone_usage_seats", []))
    valid_seated = sorted((meta_tap_B & live_tap_A) - viol_set - miss_set - phone_set)
    violation_seats = sorted(viol_set)
    missing_seats = sorted(miss_set - viol_set)

    seat_boxes = (meta or {}).get("seat_boxes") or {}
    seat_regions = []
    for status_label, seat_list in (
        ("violation", violation_seats),
        ("missing", missing_seats),
        ("phone_usage", sorted(phone_set - viol_set - miss_set)),
        ("valid", valid_seated),
    ):
        for sid in seat_list:
            rect = _compute_seat_rect(sid, seats_config, seat_boxes, img_w, img_h)
            if not rect:
                continue
            rx1, ry1, rx2, ry2 = rect
            seat_regions.append({
                "seat_id": sid,
                "status": status_label,
                "rect_px": [rx1, ry1, rx2, ry2],
                "x_pct": round((rx1 / float(img_w)) * 100.0, 2),
                "y_pct": round((ry1 / float(img_h)) * 100.0, 2),
                "w_pct": round(((rx2 - rx1) / float(img_w)) * 100.0, 2),
                "h_pct": round(((ry2 - ry1) / float(img_h)) * 100.0, 2),
            })

    return {
        "room_id": clean_room,
        "show_id": clean_show,
        "raw_path": raw_path,
        "empty_path": empty_path,
        "snapshot_source": snapshot_source,
        "has_live_snapshot": snapshot_source == "live_scan",
        "captured_at": (meta or {}).get("captured_at"),
        "trigger_source": (meta or {}).get("trigger_source"),
        "image_width": int(img_w),
        "image_height": int(img_h),
        "seats_config": seats_config,
        "seat_boxes": seat_boxes,
        "violation_seats": violation_seats,
        "missing_seats": missing_seats,
        "valid_seated_seats": valid_seated,
        "seat_regions": seat_regions,
    }


def _fit_label_scale(label: str, font: int, max_width: int, base_scale: float, min_scale: float = 0.36) -> tuple[float, int, int, int]:
    """Tự co giãn cỡ chữ vừa khít bên trong chiều ngang ô ghế để không bao giờ đè sang ghế kế bên."""
    scale = base_scale
    while scale >= min_scale:
        thick = 2 if scale >= 0.50 else 1
        (tw, th), _ = cv2.getTextSize(label, font, scale, thick)
        if tw + 6 <= max_width or scale <= min_scale:
            return scale, thick, tw, th
        scale = round(scale - 0.04, 2)
    (tw, th), _ = cv2.getTextSize(label, font, min_scale, 1)
    return min_scale, 1, tw, th


def render_annotated_snapshot_bytes(ctx: dict) -> bytes:
    """Vẽ nổi bật hành khách vi phạm bằng ô màu đỏ + mã ghế gắn gọn ngay trên từng ô ghế."""
    img = cv2.imread(ctx["raw_path"])
    if img is None or img.size == 0:
        raise LookupError("Không thể đọc khung hình camera để dựng ảnh đối soát.")

    img_h, img_w = img.shape[:2]
    sx = float(img_w) / 1920.0
    sy = float(img_h) / 1080.0
    seats_config = ctx.get("seats_config") or {}

    overlay = img.copy()
    regions = ctx.get("seat_regions") or []

    # 1. Tô nền bán trong suốt cho các vùng ghế (giữ rõ gương mặt/đầu người phía sau)
    for reg in regions:
        sid = reg["seat_id"]
        st = reg["status"]
        rx1, ry1, rx2, ry2 = reg["rect_px"]
        if st == "violation":
            cv2.rectangle(overlay, (rx1, ry1), (rx2, ry2), (38, 38, 220), -1)
        elif st == "missing":
            poly = seats_config.get(sid)
            if poly and len(poly) >= 3:
                pts = np.array([[int(round(p[0] * sx)), int(round(p[1] * sy))] for p in poly], dtype=np.int32)
                cv2.fillPoly(overlay, [pts], (11, 158, 245))
            else:
                cv2.rectangle(overlay, (rx1, ry1), (rx2, ry2), (11, 158, 245), -1)
        elif st == "valid":
            cv2.rectangle(overlay, (rx1, ry1), (rx2, ry2), (105, 185, 16), -1)
        elif st == "phone_usage":
            cv2.rectangle(overlay, (rx1, ry1), (rx2, ry2), (170, 70, 135), -1)

    cv2.addWeighted(overlay, 0.28, img, 0.72, 0.0, img)

    border_thick = max(3, int(round(img_w / 540.0)))
    thin_thick = max(2, int(round(img_w / 850.0)))
    font = cv2.FONT_HERSHEY_SIMPLEX
    viol_base_scale = max(0.48, min(0.72, img_w / 2800.0))
    sub_base_scale = max(0.40, min(0.56, img_w / 3400.0))

    # 2. Vẽ khung ghế hợp lệ (xanh lá) và ghế có vé nhưng trống (cam) trước
    for reg in regions:
        st = reg["status"]
        sid = reg["seat_id"]
        rx1, ry1, rx2, ry2 = reg["rect_px"]
        box_w = max(24, rx2 - rx1)

        if st in {"valid", "phone_usage"}:
            border, fill = ((188, 105, 160), (120, 45, 110)) if st == "phone_usage" else ((118, 200, 34), (65, 130, 22))
            cv2.rectangle(img, (rx1, ry1), (rx2, ry2), border, thin_thick, cv2.LINE_AA)
            sc, thk, tw, th = _fit_label_scale(sid, font, box_w, sub_base_scale)
            ph = th + 6
            ly1 = max(ry1, ry2 - ph)
            cv2.rectangle(img, (rx1, ly1), (rx2, ry2), fill, -1)
            tx = rx1 + max(2, (box_w - tw) // 2)
            ty = ry2 - max(3, (ph - th) // 2)
            cv2.putText(img, sid, (tx, ty), font, sc, (255, 255, 255), thk, cv2.LINE_AA)
        elif st == "missing":
            poly = seats_config.get(sid)
            if poly and len(poly) >= 3:
                pts = np.array([[int(round(p[0] * sx)), int(round(p[1] * sy))] for p in poly], dtype=np.int32)
                cv2.polylines(img, [pts], True, (11, 158, 245), thin_thick + 1, cv2.LINE_AA)
            else:
                cv2.rectangle(img, (rx1, ry1), (rx2, ry2), (11, 158, 245), thin_thick + 1, cv2.LINE_AA)
            label = f"{sid}?"
            sc, thk, tw, th = _fit_label_scale(label, font, box_w, sub_base_scale)
            ph = th + 8
            ly1 = max(ry1, ry2 - ph)
            cv2.rectangle(img, (rx1, ly1), (rx2, ry2), (12, 118, 234), -1)
            cv2.rectangle(img, (rx1, ly1), (rx2, ry2), (255, 255, 255), 1, cv2.LINE_AA)
            tx = rx1 + max(2, (box_w - tw) // 2)
            ty = ry2 - max(3, (ph - th) // 2)
            cv2.putText(img, label, (tx, ty), font, sc, (255, 255, 255), thk, cv2.LINE_AA)

    # 3. Vẽ NỔI BẬT ô đỏ + nhãn số ghế gắn trực tiếp ở chân trong của chính ô ghế đó (không bao giờ đè hàng trên/dưới)
    for reg in regions:
        if reg["status"] != "violation":
            continue
        sid = reg["seat_id"]
        rx1, ry1, rx2, ry2 = reg["rect_px"]
        box_w = max(28, rx2 - rx1)

        # Viền tối mảnh ngoài + khung đỏ đậm rực rỡ
        cv2.rectangle(img, (rx1 - 1, ry1 - 1), (rx2 + 1, ry2 + 1), (15, 15, 35), border_thick + 2, cv2.LINE_AA)
        cv2.rectangle(img, (rx1, ry1), (rx2, ry2), (48, 48, 248), border_thick, cv2.LINE_AA)

        # Góc nhấn trắng sắc nét ở phía trên (nơi có đầu hành khách)
        corner_len = max(5, min(11, box_w // 4, (ry2 - ry1) // 4))
        for cx0, cy0, dx, dy in ((rx1, ry1, 1, 1), (rx2, ry1, -1, 1)):
            cv2.line(img, (cx0, cy0), (cx0 + dx * corner_len, cy0), (255, 255, 255), 2, cv2.LINE_AA)
            cv2.line(img, (cx0, cy0), (cx0, cy0 + dy * corner_len), (255, 255, 255), 2, cv2.LINE_AA)

        # Dải nhãn số ghế đỏ đậm chữ trắng đặt gọn ở mép dưới bên trong chính ô ghế đó
        sc, thk, tw, th = _fit_label_scale(sid, font, box_w, viol_base_scale)
        ph = th + 8
        pill_w = max(box_w, tw + 8)
        cx = (rx1 + rx2) // 2
        lx1 = max(2, min(img_w - pill_w - 2, cx - pill_w // 2))
        lx2 = lx1 + pill_w
        ly2 = min(img_h - 2, ry2)
        ly1 = max(ry1, ly2 - ph)

        cv2.rectangle(img, (lx1, ly1), (lx2, ly2), (32, 32, 215), -1)
        cv2.rectangle(img, (lx1, ly1), (lx2, ly2), (255, 255, 255), 1, cv2.LINE_AA)
        tx = lx1 + max(2, (pill_w - tw) // 2)
        ty = ly2 - max(4, (ph - th) // 2)
        cv2.putText(img, sid, (tx, ty), font, sc, (255, 255, 255), thk, cv2.LINE_AA)

    ok, encoded = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
    if not ok:
        raise RuntimeError("Không thể nén ảnh JPEG đã đánh dấu cảnh báo.")
    return encoded.tobytes()


def load_raw_snapshot_bytes(ctx: dict) -> bytes:
    with open(ctx["raw_path"], "rb") as f:
        return f.read()


def load_empty_snapshot_bytes(ctx: dict) -> bytes:
    with open(ctx["empty_path"], "rb") as f:
        return f.read()
