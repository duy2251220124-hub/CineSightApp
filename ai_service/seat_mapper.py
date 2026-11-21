import cv2
import json
import numpy as np
import os
import re
from datetime import datetime

def to_show_id(date: str, start_time: str) -> str:
    """
    Chuyển ngày (yyyy-MM-dd hoặc dd/MM/yyyy) và giờ bắt đầu (HH:mm)
    thành chuỗi show_id chuẩn: "yyyy-MM-ddTHH:mm"
    
    Ví dụ:
        to_show_id("2026-09-29", "19:30")  -> "2026-09-29T19:30"
        to_show_id("29/09/2026", "19:30")  -> "2026-09-29T19:30"
    """
    # Thử parse định dạng dd/MM/yyyy
    for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            d = datetime.strptime(date.strip(), fmt)
            h, m = start_time.strip().split(":")
            return f"{d.strftime('%Y-%m-%d')}T{int(h):02d}:{int(m):02d}"
        except ValueError:
            continue
    raise ValueError(f"Không parse được ngày: '{date}'")

def normalize_seat(code: str) -> str:
    """Chuẩn hóa mã ghế về dạng Chữ + 2 số (VD: C04)"""
    m = re.match(r'([a-zA-Z]+)\s*(\d+)', str(code).strip())
    if m:
        return f"{m.group(1).upper()}{int(m.group(2)):02d}"
    return str(code).strip().upper()


# Quy ước hạng ghế mặc định (fallback khi phòng chưa tùy biến trong bảng room_seats):
# - Hàng F, G, H, I, J: Ghế VIP (trung tâm tầm nhìn chuẩn)
# - Hàng A, B, C, D, E, K, L: Ghế Thường (STANDARD)
VIP_ROWS = ("F", "G", "H", "I", "J")

_SEAT_TIER_CACHE: dict = {}


def invalidate_seat_tier_cache(room_id: str = None):
    """Xóa bộ nhớ đệm hạng ghế khi quản lý cập nhật sơ đồ ghế của phòng."""
    if room_id is None:
        _SEAT_TIER_CACHE.clear()
    else:
        clean = str(room_id).replace("seats_config_", "").strip()
        _SEAT_TIER_CACHE.pop(clean, None)


def get_seat_tier(seat_code: str, room_id: str = None) -> str:
    """Trả về hạng ghế ('STANDARD', 'VIP', hoặc 'COUPLE') ưu tiên đọc từ bảng room_seats theo phòng."""
    norm = normalize_seat(seat_code)
    if room_id:
        clean_room = str(room_id).replace("seats_config_", "").strip()
        if clean_room:
            if clean_room not in _SEAT_TIER_CACHE:
                try:
                    from database import get_seat_tier_map
                    _SEAT_TIER_CACHE[clean_room] = get_seat_tier_map(clean_room)
                except Exception:
                    _SEAT_TIER_CACHE[clean_room] = {}
            tier_map = _SEAT_TIER_CACHE.get(clean_room) or {}
            if norm in tier_map:
                return tier_map[norm]
    m = re.match(r"([A-Z]+)", norm)
    row_letter = m.group(1) if m else ""
    if row_letter in VIP_ROWS:
        return "VIP"
    return "STANDARD"


def load_seats_config(room_id: str):
    """
    Đọc file cấu hình ghế của MỘT PHÒNG CỤ THỂ.
    Mỗi phòng có 1 file JSON riêng trong thư mục seats_configs/
    """
    config_path = os.path.join(os.path.dirname(__file__), "seats_configs", f"seats_config_{room_id}.json")
    try:
        with open(config_path, "r", encoding='utf-8') as f:
            data = json.load(f)
            # Chuẩn hóa keys
            normalized_data = {normalize_seat(k): v for k, v in data.items()}
            print(f"[OK] Đã tải bản đồ ghế phòng '{room_id}': {len(normalized_data)} ghế.")
            return normalized_data
    except FileNotFoundError:
        print(f"[-] Chưa có file cấu hình cho phòng '{room_id}'.")
        print(f"    Hãy chạy: python calibrate_seats.py {room_id}")
        return {}

def suppress_bag_overlapping_heads(head_boxes, bag_boxes, iou_thresh: float = 0.40, containment_thresh: float = 0.55):
    """
    Loại bỏ các dự đoán giả ở lớp 'head' (class 0) trùng chồng lên vật thể lớp 'bag' (class 1:
    balo, túi xách, áo khoác vắt lưng ghế, mũ bảo hiểm) từ mô hình YOLOv8 2 lớp.
    - Mỗi phần tử trong head_boxes / bag_boxes có dạng (x1, y1, x2, y2, conf).
    - Giữ nguyên đầu người ngồi phía trên balo để trên đùi (độ chồng lấn thấp), chỉ loại khi:
      (IoU >= iou_thresh HOẶC diện_tích_giao / diện_tích_head >= containment_thresh)
      VÀ bag_conf >= head_conf * 0.85.
    """
    if not head_boxes or not bag_boxes:
        return list(head_boxes)

    kept = []
    for hx1, hy1, hx2, hy2, hconf in head_boxes:
        h_area = max(1.0, (hx2 - hx1) * (hy2 - hy1))
        suppressed = False
        for bx1, by1, bx2, by2, bconf in bag_boxes:
            ix1 = max(hx1, bx1)
            iy1 = max(hy1, by1)
            ix2 = min(hx2, bx2)
            iy2 = min(hy2, by2)
            iw = max(0.0, ix2 - ix1)
            ih = max(0.0, iy2 - iy1)
            inter = iw * ih
            if inter <= 0.0:
                continue
            b_area = max(1.0, (bx2 - bx1) * (by2 - by1))
            iou = inter / (h_area + b_area - inter)
            containment = inter / h_area
            if (iou >= iou_thresh or containment >= containment_thresh) and bconf >= hconf * 0.85:
                suppressed = True
                break
        if not suppressed:
            kept.append((hx1, hy1, hx2, hy2, hconf))
    return kept


def process_ai_detections(detected_heads, seats_config, img=None):
    """
    Ánh xạ tọa độ đầu người (từ YOLO 2 lớp, đã lọc class 1 'bag' ở tầng mô hình) vào mã ghế cụ thể.
    - Hỗ trợ đầu vào (cx, cy, conf, box_w, box_h) hoặc (cx, cy) tương thích ngược.
    - Lọc khử trùng khoảng cách phối cảnh (Perspective Distance Suppression) theo độ tự tin giảm dần.
    - Không sử dụng luật cắt cứng theo chiều cao đệm ghế hay in_std để bảo toàn 100% Recall cho
      trẻ em ngồi thấp, người đầu hói/tóc bạc và khách cúi đầu.
    - Lọc vùng ghế (ROI Filter) với dung sai viền <= 8px (chỉ yêu cầu conf >= 0.30 để không làm rơi
      khách ngả đầu sát mép ghế, đồng thời vẫn chặn người đi trên cầu thang/lối đi).
    - Phục hồi ranh giới cặp đôi ngồi sát cùng hàng: nếu 2 đầu tách biệt theo phương ngang
      (>= 0.45 * max_w) rơi vào cùng 1 đa giác ghế, tự động khôi phục ghế trống kề sát đúng hướng
      trong cùng hàng (bán kính <= 16px) mà không đẩy tràn đối với box trùng của cùng 1 người.
    """
    if not detected_heads or not seats_config:
        return set()

    # Chuẩn hóa đầu vào: (cx, cy, conf, box_w, box_h)
    normalized_heads = []
    for item in detected_heads:
        if len(item) >= 5:
            cx, cy, conf, bw, bh = (
                float(item[0]),
                float(item[1]),
                float(item[2]),
                float(item[3]),
                float(item[4]),
            )
        elif len(item) == 3:
            cx, cy, conf = float(item[0]), float(item[1]), float(item[2])
            bw, bh = 0.0, 0.0
        else:
            cx, cy = float(item[0]), float(item[1])
            conf, bw, bh = 1.0, 0.0, 0.0
        normalized_heads.append((cx, cy, conf, bw, bh))

    # Sắp xếp giảm dần theo độ tự tin (conf) để ưu tiên giữ khung nhận diện chuẩn nhất
    normalized_heads.sort(key=lambda p: (-p[2], p[1], p[0]))

    # Bộ lọc khử trùng khoảng cách phối cảnh (Perspective Distance Suppression)
    filtered_heads = []
    for cand in normalized_heads:
        cx1, cy1, conf1, bw1, bh1 = cand
        is_duplicate = False
        for kept in filtered_heads:
            cx2, cy2, conf2, bw2, bh2 = kept
            max_w = max(bw1, bw2)
            max_h = max(bh1, bh2)
            if max_w > 0.0 and max_h > 0.0:
                if abs(cx1 - cx2) < 0.48 * max_w and abs(cy1 - cy2) < 0.60 * max_h:
                    is_duplicate = True
                    break
            else:
                if abs(cx1 - cx2) < 12.0 and abs(cy1 - cy2) < 12.0:
                    is_duplicate = True
                    break
        if not is_duplicate:
            filtered_heads.append(cand)

    # Tiền tính tọa độ đa giác & tâm ngang từng ghế để tăng tốc và hỗ trợ phục hồi ranh giới cùng hàng
    poly_cache = {}
    center_x_cache = {}
    for sname, polygon in seats_config.items():
        pnp = np.array(polygon, np.int32)
        poly_cache[sname] = pnp
        center_x_cache[sname] = float(pnp[:, 0].mean())

    set_B = set()
    seat_winners = {}  # seat_name -> (hx, hy, bw, bh)

    for hx, hy, conf, bw, bh in filtered_heads:
        matched_seat = None

        # Bước 1: Kiểm tra điểm neo nằm lọt bên trong đa giác ghế (hoặc dời xuống phần đệm ghế)
        for check_y in (hy + 10.0, hy + 18.0, hy, hy + 5.0):
            for seat_name, poly_np in poly_cache.items():
                is_inside = cv2.pointPolygonTest(poly_np, (hx, check_y), False)
                if is_inside >= 0:
                    matched_seat = seat_name
                    break
            if matched_seat:
                break

        # Bước 2: Bù dung sai nhỏ (<= 8px) nếu khách nghiêng đầu sát tay vịn/viền đa giác ghế
        if not matched_seat and conf >= 0.30:
            best_dist = -9999.0
            best_seat = None
            probe_x_offsets = (0.0, 0.05 * bw, -0.05 * bw) if bw > 0.0 else (0.0,)
            for seat_name, poly_np in poly_cache.items():
                if seat_name in set_B:
                    continue
                for dx in probe_x_offsets:
                    d = cv2.pointPolygonTest(poly_np, (hx + dx, hy + 10.0), True)
                    if d >= -8.0 and d > best_dist:
                        best_dist = d
                        best_seat = seat_name
            if best_seat:
                matched_seat = best_seat

        # Bước 3: Mỗi đa giác ghế chứa tối đa 1 người; nếu 2 đầu tách biệt rõ theo phương ngang
        # (cặp đôi ngồi sát đầu ở biên ghế như G01/G02), khôi phục ghế trống kề sát đúng hướng trong cùng hàng.
        if matched_seat:
            if matched_seat not in set_B:
                set_B.add(matched_seat)
                seat_winners[matched_seat] = (hx, hy, bw, bh)
            elif bw > 0.0 and conf >= 0.32 and matched_seat in seat_winners:
                w_hx, w_hy, w_bw, w_bh = seat_winners[matched_seat]
                sep_x = hx - w_hx
                if abs(sep_x) >= 0.45 * max(bw, w_bw):
                    row_prefix = re.match(r"([A-Z]+)", matched_seat).group(1)
                    best_adj_dist = -9999.0
                    best_adj_seat = None
                    for seat_name, poly_np in poly_cache.items():
                        if seat_name in set_B or not seat_name.startswith(row_prefix):
                            continue
                        # Chỉ xét ghế trống nằm đúng phía nghiêng của đầu thứ 2
                        if sep_x < 0 and center_x_cache[seat_name] >= w_hx:
                            continue
                        if sep_x > 0 and center_x_cache[seat_name] <= w_hx:
                            continue
                        d = cv2.pointPolygonTest(poly_np, (hx, hy + 10.0), True)
                        if d >= -16.0 and d > best_adj_dist:
                            best_adj_dist = d
                            best_adj_seat = seat_name
                    if best_adj_seat:
                        set_B.add(best_adj_seat)
                        seat_winners[best_adj_seat] = (hx, hy, bw, bh)

    return set_B

def generate_alerts(set_A: set, set_B: set, room_id: str, total_seats: int, total_detected_people: int = None, capacity_threshold: int = 0):
    """Sinh cảnh báo chênh lệch cho 1 phòng chiếu cụ thể, kèm suy luận tự ý nâng hạng ghế VIP (VIP Seat Hopping)."""
    print(f"\n--- BÁO CÁO KIỂM ĐẾM PHÒNG [{room_id.upper()}] ---")
    print(f"Tập A (App soát vé) : {set_A}")
    print(f"Tập B (AI Camera)   : {set_B}")

    khach_lau = sorted(set_B - set_A)
    khach_vang = sorted(set_A - set_B)
    detected_count = total_detected_people if total_detected_people is not None else len(set_B)
    over_capacity = (detected_count > total_seats) or (capacity_threshold > 0 and len(khach_lau) >= capacity_threshold)

    # Luật suy luận VIP Seat Hopping:
    # Khi có ghế thuộc B \ A nằm ở hàng VIP đồng thời có ghế thuộc A \ B nằm ở hàng STANDARD
    illegal_vip = [s for s in khach_lau if get_seat_tier(s, room_id) == "VIP"]
    missing_standard = [s for s in khach_vang if get_seat_tier(s, room_id) == "STANDARD"]
    vip_seat_hopping = []
    for std_seat, vip_seat in zip(missing_standard, illegal_vip):
        vip_seat_hopping.append({
            "from_seat": std_seat,
            "to_seat": vip_seat,
            "from_tier": "STANDARD",
            "to_tier": "VIP",
            "same_headcount": len(set_B) == len(set_A),
            "message": f"Nghi vấn khách tự ý chuyển từ ghế Thường {std_seat} lên ghế VIP {vip_seat}",
        })

    if khach_lau:
        print(f"[ĐỎ] Ngồi không có vé tại: {khach_lau}")
    if khach_vang:
        print(f"[VÀNG] Có vé nhưng ghế trống tại: {khach_vang}")
    if vip_seat_hopping:
        print(f"[TÍM] Nghi vấn tự ý nâng hạng ghế VIP: {vip_seat_hopping}")
    if over_capacity:
        print(f"[ĐỎ] VƯỢT SỨC CHỨA! Phát hiện {detected_count} người / {total_seats} ghế.")
    if not khach_lau and not khach_vang and not over_capacity:
        print("[XANH] Tất cả khớp! An toàn chiếu phim.")

    seat_tiers = {s: get_seat_tier(s, room_id) for s in (set(set_A) | set(set_B))}

    return {
        "room_id": room_id,
        "illegal_occupants": list(khach_lau),
        "missing_guests": list(khach_vang),
        "over_capacity": over_capacity,
        "vip_seat_hopping": vip_seat_hopping,
        "seat_tiers": seat_tiers,
    }
