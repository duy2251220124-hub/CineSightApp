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

def edge_seat_head_directions(head_boxes, seats_config, image_shape):
    """Chọn khung có neo trong ghế biên và hướng có thể dịch về phía lối đi."""
    if not head_boxes or not seats_config:
        return {}

    height, width = image_shape[:2]
    scale = np.array([width / 1920.0, height / 1080.0], dtype=np.float32)
    rows = {}
    for code, polygon in seats_config.items():
        points = np.asarray(polygon, dtype=np.float32) * scale
        row = code.rstrip("0123456789")
        rows.setdefault(row, []).append(points)

    edges = []
    for row in rows.values():
        # Thứ tự mã ghế có thể đảo giữa các phòng, nên lấy biên theo hình học.
        ordered = sorted(row, key=lambda polygon: float(polygon[:, 0].mean()))
        for direction, polygon in ((-1, ordered[0]), (1, ordered[-1])):
            edges.append((polygon, 0.80 * float(np.ptp(polygon[:, 0])), direction))

    eligible = {}
    for box in head_boxes:
        x1, y1, x2, y2, _ = box
        anchor = ((x1 + x2) / 2, y1 + 0.78 * (y2 - y1))
        for polygon, max_head_width, direction in edges:
            if x2 - x1 > max_head_width or cv2.pointPolygonTest(polygon, anchor, False) < 0:
                continue
            shifted = (anchor[0] + direction * 0.45 * (x2 - x1), anchor[1])
            eligible[box] = direction if cv2.pointPolygonTest(polygon, shifted, False) >= 0 else 0
            break
    return eligible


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


def process_ai_detections(detected_heads, seats_config, img=None, return_details: bool = False):
    """
    Ánh xạ tọa độ đầu người (từ YOLO 2 lớp, đã lọc class 1 'bag' ở tầng mô hình) vào mã ghế cụ thể.
    - Hỗ trợ đầu vào (cx, cy, conf, box_w, box_h) hoặc (cx, cy) tương thích ngược.
    - Lọc khử trùng khoảng cách phối cảnh (Perspective Distance Suppression) theo độ tự tin giảm dần.
    - Không sử dụng luật cắt cứng theo chiều cao đệm ghế hay in_std để bảo toàn 100% Recall cho
      trẻ em ngồi thấp, người đầu hói/tóc bạc và khách cúi đầu.
    - Lọc vùng ghế (ROI Filter) với dung sai viền <= 10px để giữ khách ngả đầu sát
      mép ghế, đồng thời vẫn chặn người đi trên cầu thang/lối đi.
    - Phục hồi ghế kề khi hai đầu rơi vào cùng đa giác. Ghế đầu và cuối hàng
      dùng cùng dung sai viền như lần gán đầu tiên.
    - Khi return_details=True, trả về (set_B, seat_boxes_1920) phục vụ vẽ khung nổi bật vi phạm trên ảnh.
    """
    if not detected_heads or not seats_config:
        return (set(), {}) if return_details else set()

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

    # Bộ lọc khử trùng khoảng cách phối cảnh thích nghi theo vùng xa/gần (Adaptive Perspective Suppression):
    # - Hàng gần/trung tâm (cy >= 260): giữ ngưỡng chặt (0.48*w, 0.58*h) để khử khung kép trên vai/áo khoác.
    # - Hàng xa nén phối cảnh (cy < 260: các hàng I, J, K, L của Rạp 1, 2, 4 chỉ cách nhau 22-30px):
    #   thu gọn về (0.36*w, 0.36*h) để không xóa nhầm khách ngồi sát ngay hàng trước/sau.
    filtered_heads = []
    for cand in normalized_heads:
        cx1, cy1, conf1, bw1, bh1 = cand
        is_duplicate = False
        kx_ratio = 0.36 if cy1 < 260.0 else 0.48
        ky_ratio = 0.36 if cy1 < 260.0 else 0.58
        for kept in filtered_heads:
            cx2, cy2, conf2, bw2, bh2 = kept
            max_w = max(bw1, bw2)
            max_h = max(bh1, bh2)
            if max_w > 0.0 and max_h > 0.0:
                if abs(cx1 - cx2) < kx_ratio * max_w and abs(cy1 - cy2) < ky_ratio * max_h:
                    is_duplicate = True
                    break
            else:
                if abs(cx1 - cx2) < 12.0 and abs(cy1 - cy2) < 12.0:
                    is_duplicate = True
                    break
        if not is_duplicate:
            filtered_heads.append(cand)

    # Tiền tính tọa độ đa giác, tâm ghế, biên ngang và chỉ số hàng/cột để giải va chạm 2 chiều khi đông khách
    poly_cache = {}
    center_cache = {}
    bounds_cache = {}
    row_col_cache = {}
    row_max_col = {}
    for sname, polygon in seats_config.items():
        pnp = np.array(polygon, np.int32)
        poly_cache[sname] = pnp
        center_cache[sname] = (float(pnp[:, 0].mean()), float(pnp[:, 1].mean()))
        bounds_cache[sname] = (float(pnp[:, 0].min()), float(pnp[:, 0].max()), float(pnp[:, 1].min()), float(pnp[:, 1].max()))
        m = re.match(r"([A-Z]+)(\d+)", sname)
        r_let = m.group(1) if m else sname[:1]
        c_num = int(m.group(2)) if m else 1
        row_col_cache[sname] = (r_let, c_num)
        row_max_col[r_let] = max(row_max_col.get(r_let, 1), c_num)

    edge_tolerance = 10.0  # Pixel trên hệ tọa độ sơ đồ ghế 1920×1080.
    collision_tolerance = 25.0

    def _poly_score(sname: str, hx: float, hy: float, bw: float) -> float:
        xmin, xmax, _, _ = bounds_cache[sname]
        r_let, c_num = row_col_cache[sname]
        # Chặn người đi bộ trên cầu thang hai bên biên ngoài tay vịn ghế đầu/cuối hàng
        if c_num == 1 and hx < xmin - edge_tolerance:
            return -9999.0
        if c_num == row_max_col[r_let] and hx > xmax + edge_tolerance:
            return -9999.0
        pnp = poly_cache[sname]
        best_d = -9999.0
        for py in (hy, hy + 6.0, hy + 12.0, hy + 18.0, hy - 4.0):
            d = cv2.pointPolygonTest(pnp, (hx, py), True)
            if d > best_d:
                best_d = d
        if best_d < 0.0 and bw > 0.0:
            for dx in (0.08 * bw, -0.08 * bw):
                d = cv2.pointPolygonTest(pnp, (hx + dx, hy + 6.0), True)
                if d > best_d:
                    best_d = d
        return best_d

    set_B = set()
    seat_winners = {}  # seat_name -> (hx, hy, bw, bh, conf)

    for hx, hy, conf, bw, bh in filtered_heads:
        matched_seat = None

        # Bước 1: Ưu tiên kiểm tra đúng điểm neo cổ/vai (hx, hy) trước để tránh đẩy nhầm khách cúi đầu
        # (như ghế D11, D04) nhảy qua khe hàng xuống ghế hàng dưới, sau đó mới dời xuống đệm ghế cho người ngồi cao.
        for check_y in (hy, hy + 6.0, hy + 12.0, hy + 18.0, hy - 4.0):
            for seat_name, poly_np in poly_cache.items():
                is_inside = cv2.pointPolygonTest(poly_np, (hx, check_y), False)
                if is_inside >= 0:
                    matched_seat = seat_name
                    break
            if matched_seat:
                break

        # Bước 2: Bù dung sai viền (<= 10px) cho khách ngồi ghế biên (C01, G01, D11) nghiêng đầu sát tay vịn.
        if not matched_seat and conf >= 0.18:
            best_dist = -float("inf")
            occupied_dist = -float("inf")
            occupied_seat = None
            for seat_name in poly_cache:
                d = _poly_score(seat_name, hx, hy, bw)
                if d < -edge_tolerance:
                    continue
                if seat_name in set_B:
                    if d > occupied_dist:
                        occupied_dist = d
                        occupied_seat = seat_name
                elif d > best_dist:
                    best_dist = d
                    matched_seat = seat_name

            # Một khung sát ghế đã có người không được tạo thêm ghế ở hàng khác.
            if (matched_seat and occupied_seat and occupied_dist > best_dist
                    and row_col_cache[matched_seat][0] != row_col_cache[occupied_seat][0]):
                matched_seat = None

        # Bước 3: Giải va chạm đa giác 2 chiều (cùng hàng ngang HOẶC kề sát hàng trước/sau G<->H, I<->J, K<->L)
        # có xét hoán vị đổi chỗ (direct vs swap) để không làm rơi 1-2 người khi phòng đông khách.
        if matched_seat:
            if matched_seat not in set_B:
                set_B.add(matched_seat)
                seat_winners[matched_seat] = (hx, hy, bw, bh, conf)
            elif bw > 0.0 and conf >= 0.30 and matched_seat in seat_winners:
                w_hx, w_hy, w_bw, w_bh, w_conf = seat_winners[matched_seat]
                sep_x = hx - w_hx
                sep_y = hy - w_hy
                max_w = max(bw, w_bw, 16.0)
                max_h = max(bh, w_bh, 16.0)
                distinct_horiz = abs(sep_x) >= 0.44 * max_w
                distinct_vert = (conf >= 0.38 and w_conf >= 0.38 and abs(sep_y) >= 0.44 * max_h)

                if distinct_horiz or distinct_vert:
                    m_row, _ = row_col_cache[matched_seat]
                    m_ord = ord(m_row[0])
                    cx_m, cy_m = center_cache[matched_seat]
                    best_gain = -9999.0
                    best_plan = None

                    for cand_seat in poly_cache:
                        if cand_seat in set_B:
                            continue
                        c_row, _ = row_col_cache[cand_seat]
                        row_diff = abs(ord(c_row[0]) - m_ord)
                        if row_diff > 1:
                            continue
                        if row_diff == 0 and not distinct_horiz:
                            continue
                        if row_diff == 1 and not distinct_vert:
                            continue
                        cx_s, cy_s = center_cache[cand_seat]
                        if abs(cx_s - cx_m) > 95.0 or abs(cy_s - cy_m) > 85.0:
                            continue

                        xmin_c, xmax_c, ymin_c, ymax_c = bounds_cache[cand_seat]
                        w_cand = max(20.0, xmax_c - xmin_c)
                        dir_ok_new = (sep_x * (cx_s - cx_m) > 0) if row_diff == 0 else (sep_y * (cy_s - cy_m) > 0)
                        dir_ok_win = ((-sep_x) * (cx_s - cx_m) > 0) if row_diff == 0 else ((-sep_y) * (cy_s - cy_m) > 0)

                        def _can_spill_to_neighbor(px: float, py: float, pbw: float, pbh: float, d_cand: float) -> bool:
                            ov_x = min(px + 0.5 * pbw, xmax_c) - max(px - 0.5 * pbw, xmin_c)
                            if row_diff == 1:
                                # Cross-row recovery needs overlap in both axes.
                                ov_y = min(py + 0.22 * pbh, ymax_c) - max(py - 0.78 * pbh, ymin_c)
                                vertical_support = pbh <= 0.0 or ov_y >= 0.25 * min(pbh, ymax_c - ymin_c)
                                return (d_cand >= -collision_tolerance
                                        and ov_x >= 0.25 * min(max(pbw, 12.0), w_cand)
                                        and vertical_support)
                            if py < 115.0:
                                return d_cand >= -20.0
                            return ov_x >= 2.0 and d_cand >= -0.30 * w_cand

                        if dir_ok_new:
                            d_new = _poly_score(cand_seat, hx, hy, bw)
                            if _can_spill_to_neighbor(hx, hy, bw, bh, d_new):
                                sc = d_new + _poly_score(matched_seat, w_hx, w_hy, w_bw)
                                if sc > best_gain:
                                    best_gain, best_plan = sc, ("direct", cand_seat, d_new)

                        if dir_ok_win:
                            d_win = _poly_score(cand_seat, w_hx, w_hy, w_bw)
                            if _can_spill_to_neighbor(w_hx, w_hy, w_bw, w_bh, d_win):
                                sc = d_win + _poly_score(matched_seat, hx, hy, bw)
                                if sc > best_gain:
                                    best_gain, best_plan = sc, ("swap", cand_seat, d_win)

                    if best_plan is not None:
                        mode, adj_seat, distance = best_plan
                        row, col = row_col_cache[adj_seat]
                        is_edge_seat = col == 1 or col == row_max_col[row]
                        # Xếp hạng trước để việc loại ghế biên không đẩy khung sang ghế khác.
                        if is_edge_seat and distance < -edge_tolerance:
                            continue
                        set_B.add(adj_seat)
                        if mode == "direct":
                            seat_winners[adj_seat] = (hx, hy, bw, bh, conf)
                        else:
                            seat_winners[adj_seat] = (w_hx, w_hy, w_bw, w_bh, w_conf)
                            seat_winners[matched_seat] = (hx, hy, bw, bh, conf)

    if not return_details:
        return set_B

    seat_boxes = {}
    for sname, (hx, hy, bw, bh, conf) in seat_winners.items():
        if bw > 0.0 and bh > 0.0:
            x1 = max(0.0, hx - bw / 2.0)
            x2 = min(1920.0, hx + bw / 2.0)
            y1 = max(0.0, hy - 0.78 * bh)
            y2 = min(1080.0, hy + 0.22 * bh)
        else:
            pts = poly_cache[sname]
            x1, y1 = float(pts[:, 0].min()), float(pts[:, 1].min())
            x2, y2 = float(pts[:, 0].max()), float(pts[:, 1].max())
        seat_boxes[sname] = [round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1), round(conf, 3)]
    return set_B, seat_boxes

def suggest_seat_change(missing_seats, occupied_without_ticket):
    """Gợi ý đích kiểm tra khi lượt quét chỉ có một cặp ghế chênh lệch."""
    if len(missing_seats) != 1 or len(occupied_without_ticket) != 1:
        return None
    source = normalize_seat(next(iter(missing_seats)))
    target = normalize_seat(next(iter(occupied_without_ticket)))
    if not source or not target or source == target:
        return None
    return {"from_seat": source, "to_seat": target}


def vip_seat_change_compat(suggestion, room_id: str):
    """Giữ định dạng cũ cho ứng dụng còn đọc trường vip_seat_hopping."""
    if not suggestion:
        return []
    source, target = suggestion["from_seat"], suggestion["to_seat"]
    from_tier = get_seat_tier(source, room_id)
    to_tier = get_seat_tier(target, room_id)
    if from_tier != "STANDARD" or to_tier != "VIP":
        return []
    return [{
        **suggestion,
        "from_tier": from_tier,
        "to_tier": to_tier,
        "same_headcount": True,
        "message": f"{source} vắng, khách có thể đã đổi chỗ sang {target}.",
    }]


def generate_alerts(set_A: set, set_B: set, room_id: str, total_seats: int, total_detected_people: int = None, capacity_threshold: int = 0):
    """Sinh cảnh báo chênh lệch và gợi ý đổi chỗ nếu có một cặp phù hợp."""
    print(f"\n--- BÁO CÁO KIỂM ĐẾM PHÒNG [{room_id.upper()}] ---")
    print(f"Tập A (App soát vé) : {set_A}")
    print(f"Tập B (AI Camera)   : {set_B}")

    khach_lau = sorted(set_B - set_A)
    khach_vang = sorted(set_A - set_B)
    detected_count = total_detected_people if total_detected_people is not None else len(set_B)
    over_capacity = (detected_count > total_seats) or (capacity_threshold > 0 and len(khach_lau) >= capacity_threshold)

    suggestion = suggest_seat_change(khach_vang, khach_lau)

    if khach_lau:
        print(f"[ĐỎ] Ngồi không có vé tại: {khach_lau}")
    if khach_vang:
        print(f"[VÀNG] Có vé nhưng ghế trống tại: {khach_vang}")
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
        "seat_change_suggestion": suggestion,
        "vip_seat_hopping": vip_seat_change_compat(suggestion, room_id),
        "seat_tiers": seat_tiers,
    }
