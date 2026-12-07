import json
import logging
from hashlib import sha256
from uuid import UUID, NAMESPACE_URL, uuid4, uuid5
import sys
import os
import re
sys.path.append(os.path.dirname(__file__))

from typing import Annotated, List, Optional
from fastapi import FastAPI, UploadFile, File, Form, Body, Request
from fastapi.responses import JSONResponse, FileResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from ultralytics import YOLO
import cv2
import numpy as np
from database import (
    get_seats,
    init_db,
    save_alerts,
    get_recorded_scan,
    save_inference_log,
    get_active_alerts,
    get_grouped_active_alerts,
    resolve_room_alerts,
    get_all_alerts,
    resolve_alert,
    get_tickets_list,
    get_configs,
    update_config,
    get_employees,
    add_employee,
    update_employee,
    delete_employee,
    create_incident,
    list_incidents,
    get_incident,
    resolve_incident,
    update_incident_photo,
    get_employee,
    showtime_exists,
    touch_employee_last_seen,
    is_inactive_account_with_valid_password,
    get_all_rooms_with_stats,
    get_room_by_id,
    create_room_record,
    update_room_record,
    delete_or_close_room_record,
    get_room_seats_full,
    manage_room_seats,
)
from security import create_token, get_ticket_qr_public_key, verify_token
from seat_mapper import load_seats_config, process_ai_detections, generate_alerts, suppress_bag_overlapping_heads
from scan_snapshot import (
    save_scan_snapshot,
    build_snapshot_context,
    render_annotated_snapshot_bytes,
    load_raw_snapshot_bytes,
    load_empty_snapshot_bytes,
)
from bag_verifier import HeadVsBagVerifier
from ir_pipeline import preprocess_ir_frame, predict_heads_ir
from phone_usage import find_suspected_phone_seats
from room_image_check import match_camera_rooms
from movies_repo import (
    ConflictError,
    init_movies_tables,
    get_all_movies,
    get_movie_by_id,
    create_movie,
    update_movie,
    set_movie_active,
    backfill_movies_metadata_from_snapshots,
    get_catalog_showtimes,
    create_showtime,
    update_showtime,
    delete_showtime,
    get_free_slots_for_room,
    copy_day_showtimes,
    get_connection as get_movies_connection,
)
from scheduler import (
    AUTO_SCHEDULE_RULES_CATALOG,
    DEFAULT_CONFIG as DEFAULT_SCHEDULER_CONFIG,
    SchedulerConfig,
    TZ_VN,
    auto_schedule_days,
)

MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB giới hạn ảnh upload (Điểm 9)


def _extract_bearer_user(request: Request) -> Optional[dict]:
    """Trích xuất và xác thực Bearer Token từ Header Authorization (Điểm 1A)."""
    if request is None:
        return None
    auth_header = request.headers.get("Authorization") or request.headers.get("authorization") or ""
    if not auth_header.lower().startswith("bearer "):
        return None
    raw_token = auth_header[7:].strip()
    user_id = verify_token(raw_token)
    if user_id is None:
        return None
    emp = get_employee(user_id)
    if not emp:
        return None
    # Vấn đề 6: từ chối token của tài khoản đã ngưng hoạt động
    if emp.get("is_active", 1) == 0:
        return None
    touch_employee_last_seen(user_id)
    return emp


def _require_auth_error(request: Request, require_manager: bool = False) -> Optional[JSONResponse]:
    """Kiểm tra xác thực và phân quyền (Điểm 1A):
    - Nếu không có token hợp lệ -> trả về 401.
    - Nếu require_manager=True nhưng user.role != 'Quản lý' -> trả về 403.
    """
    user = _extract_bearer_user(request)
    if not user:
        return JSONResponse(
            status_code=401,
            content={"error": "Yêu cầu đăng nhập (thiếu hoặc hết hạn Bearer Token)."},
            headers={"WWW-Authenticate": "Bearer"},
        )
    if require_manager and str(user.get("role", "")).strip() != "Quản lý":
        return JSONResponse(
            status_code=403,
            content={"error": "Chỉ tài khoản Quản lý mới có quyền thực hiện thao tác này."},
        )
    request.state.cinesight_user = user
    return None


CAMERA_KEY_HEADER = "x-camera-key"


def _camera_key_ok(request: Request) -> bool:
    if request is None:
        return False
    import hmac
    expected = os.environ.get("CINESIGHT_CAMERA_KEY", "CINESIGHT_CAM_SECURE_2026")
    given = request.headers.get(CAMERA_KEY_HEADER) or ""
    return bool(given) and hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


def _is_internal_request(request: Request) -> bool:
    """Gọi trực tiếp từ nội bộ máy chủ (không đi qua tunnel/proxy Internet)."""
    if request is None:
        return True
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "testclient"):
        return False
    return not (request.headers.get("x-forwarded-for") or request.headers.get("X-Forwarded-For"))


def _analyze_auth_error(request: Request) -> Optional[JSONResponse]:
    """Dual auth cho /analyze: Bearer hợp lệ HOẶC X-Camera-Key khớp HOẶC gọi nội bộ."""
    if _extract_bearer_user(request) or _camera_key_ok(request) or _is_internal_request(request):
        return None
    return JSONResponse(
        status_code=401,
        content={"error": "Yêu cầu Bearer Token hoặc X-Camera-Key hợp lệ."},
    )


def _sync_auth_error(request: Request) -> Optional[JSONResponse]:
    """/sync_tickets: Bearer Token (app soát vé) hoặc X-Camera-Key (khóa đồng bộ nội bộ)."""
    if request is None or _extract_bearer_user(request) or _camera_key_ok(request):
        return None
    return JSONResponse(
        status_code=401,
        content={"error": "Yêu cầu đăng nhập (Bearer Token) hoặc X-Camera-Key hợp lệ."},
    )


app = FastAPI(
    title="CineSight AI Camera API",
    version="2.0.0"
)

SHIFTS = [
    {"code": "ca_sang", "label": "Ca sáng", "staff_hours": "07:30 - 13:00", "manager_hours": "07:30 - 16:00"},
    {"code": "ca_chieu", "label": "Ca chiều", "staff_hours": "13:00 - 16:00", "manager_hours": "-"},
    {"code": "ca_toi", "label": "Ca tối", "staff_hours": "16:00 - 23:00", "manager_hours": "16:00 - 24:00"},
    {"code": "ca_dem", "label": "Ca đêm", "staff_hours": "23:00 - 07:30", "manager_hours": "00:00 - 07:30"}
]

INCIDENT_CATEGORIES = [
    {"code": "seat_damage", "label": "Ghế hỏng"},
    {"code": "equipment", "label": "Lỗi thiết bị (máy chiếu, âm thanh...)"},
    {"code": "facility", "label": "Vệ sinh/Cơ sở vật chất"},
    {"code": "other", "label": "Khác"}
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=['*'],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

init_db()
init_movies_tables()

WEB_ADMIN_DIST = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "web_admin", "dist"))
NO_CACHE_HTML_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


@app.get("/")
def health_check(request: Request = None):
    accept = request.headers.get("accept", "") if request else ""
    index_path = os.path.join(WEB_ADMIN_DIST, "index.html")
    if "text/html" in accept and os.path.isfile(index_path):
        return FileResponse(index_path, headers=NO_CACHE_HTML_HEADERS)
    return {"status": "CineSight AI Service đang chạy", "version": "2.0.0"}

@app.post("/api/v1/sync_tickets")
def sync_tickets_from_app(
    room_id: str = Form(..., description="Mã phòng chiếu. VD: room1"),
    show_id: str = Form(..., description="Mã suất chiếu. VD: 2026-09-25T19:30"),
    scanned_tickets: str = Form(..., description="Mảng JSON chứa các Object vé hợp lệ (Tập A)"),
    device_id: Optional[str] = Form(None, description="Định danh thiết bị soát vé để phát hiện xung đột đa máy"),
    request: Request = None,
):
    import json
    auth_err = _sync_auth_error(request)
    if auth_err:
        return auth_err
    try:
        tickets_list = json.loads(scanned_tickets)
        if not isinstance(tickets_list, list):
            return JSONResponse(status_code=400, content={"error": "scanned_tickets phải là mảng JSON."})
        from database import save_tickets
        from seat_mapper import normalize_seat, get_seat_tier

        authed_user = _extract_bearer_user(request)
        scanned_by_id = authed_user["id"] if authed_user else None

        # Chuẩn hóa seat_id và hạng ghế trước khi lưu
        for t in tickets_list:
            t["seat"] = normalize_seat(t["seat"])
            t["tier"] = t.get("tier") or get_seat_tier(t["seat"], room_id)

        sync_res = save_tickets(
            room_id,
            show_id,
            tickets_list,
            scanned_by_id=scanned_by_id,
            device_id=device_id,
            require_signature=True,
        )
        conflicts = sync_res.get("conflicts", [])
        forged = sync_res.get("forged_tickets", [])
        saved_count = sync_res.get("saved_count", len(tickets_list))
        return {
            "status": "success",
            "saved_count": saved_count,
            "conflicts": conflicts,
            "forged_tickets": forged,
            "has_conflicts": len(conflicts) > 0,
            "has_forged": len(forged) > 0,
            "message": f"Đã lưu {saved_count}/{len(tickets_list)} vé cho phòng {room_id}, suất {show_id}"
            + (f" (Phát hiện {len(conflicts)} xung đột quét trùng!)" if conflicts else "")
            + (f" (Chặn {len(forged)} vé giả mạo!)" if forged else ""),
        }
    except ValueError as ve:
        return JSONResponse(status_code=404, content={"error": str(ve)})
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


class SignTicketsPayload(BaseModel):
    room_id: str
    show_id: str
    tickets: List[dict]


@app.post("/api/v1/tickets/sign")
def sign_tickets_endpoint(payload: SignTicketsPayload, request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    from security import sign_ticket_qr
    from seat_mapper import normalize_seat

    room_id = payload.room_id.strip().lower()
    show_id = payload.show_id.strip()
    if not showtime_exists(room_id, show_id):
        return JSONResponse(status_code=404, content={"error": "Không tìm thấy suất chiếu hợp lệ của phòng."})
    seats = {
        seat["seat_id"]: seat for seat in get_room_seats_full(room_id)["seat_details"]
        if seat["status"] != "disabled"
    }
    seen_tickets = set()
    seen_seats = set()
    signed_list = []
    if not payload.tickets or len(payload.tickets) > len(seats):
        return JSONResponse(status_code=400, content={"error": "Số lượng vé phát hành không hợp lệ."})
    for item in payload.tickets:
        t_id = str(item.get("ticket") or "").strip()
        s_id = normalize_seat(str(item.get("seat") or ""))
        if not t_id or "|" in t_id or len(t_id) > 128 or s_id not in seats:
            return JSONResponse(status_code=400, content={"error": "Vé thiếu mã hoặc ghế không hoạt động trong phòng."})
        if t_id in seen_tickets or s_id in seen_seats:
            return JSONResponse(status_code=409, content={"error": "Danh sách phát hành có mã vé hoặc ghế bị trùng."})
        seen_tickets.add(t_id)
        seen_seats.add(s_id)
        signed_list.append({
            **item,
            "v": 2,
            "ticket": t_id,
            "seat": s_id,
            "room": room_id,
            "show": show_id,
            "tier": seats[s_id]["seat_tier"],
            "sig": sign_ticket_qr(room_id, show_id, t_id, s_id),
        })
    logging.getLogger("uvicorn.error").info(
        "Employee %s issued %s tickets for %s %s",
        request.state.cinesight_user["id"], len(signed_list), room_id, show_id,
    )
    return {"status": "success", "tickets": signed_list}

@app.post("/api/v1/analyze")
async def analyze_cinema_room(
    image: UploadFile = File(..., description="Ảnh chụp từ camera CCTV phòng chiếu"),
    room_id: str = Form(..., description="Mã phòng chiếu. VD: room1"),
    show_id: str = Form(..., description="Mã suất chiếu. VD: 2026-09-25T19:30"),
    trigger_source: str = Form("MANUAL", description="Nguồn kích hoạt: MANUAL, AUTO_T_MINUS_3, AUTO_T_PLUS_25"),
    request: Request = None,
    detect_phone_usage: Annotated[bool, Form()] = False,
    scan_id: Annotated[Optional[UUID], Form()] = None,
):
    auth_err = _analyze_auth_error(request)
    if auth_err:
        return auth_err

    # Điểm 8: Không cho phép chạy âm thầm khi mô hình YOLO chưa tải được
    if model is None:
        return JSONResponse(
            status_code=503,
            content={"error": "Mô hình AI (YOLO) chưa sẵn sàng. Không thể phân tích ảnh lúc này."}
        )

    room_id = room_id.removeprefix("seats_config_").strip().lower()
    show_id = show_id.strip()

    # Điểm 4A: Từ chối phân tích nếu suất chiếu không tồn tại trong lịch chiếu
    if not showtime_exists(room_id, show_id):
        return JSONResponse(
            status_code=404,
            content={"error": f"Suất chiếu '{show_id}' tại phòng '{room_id}' không tồn tại trong lịch chiếu."}
        )

    seats_config = load_seats_config(room_id)
    if not seats_config:
        return JSONResponse(
            status_code=404,
            content={"error": f"Chưa có bản đồ ghế cho phòng '{room_id}'."}
        )

    # Điểm 9: Kiểm tra kích thước và tính hợp lệ của file ảnh trước khi decode
    contents = await image.read()
    if not contents:
        return JSONResponse(status_code=400, content={"error": "File ảnh tải lên bị rỗng."})
    if len(contents) > MAX_IMAGE_BYTES:
        return JSONResponse(
            status_code=413,
            content={"error": f"Kích thước ảnh vượt quá giới hạn cho phép ({MAX_IMAGE_BYTES // (1024 * 1024)}MB)."}
        )

    clean_trigger_source = str(trigger_source or "MANUAL").strip().upper() or "MANUAL"
    caller_user = _extract_bearer_user(request) or {}
    actor = _CURRENT_SCAN_ACTOR.get() or caller_user
    actor_id = actor.get("id")
    actor_name = actor.get("name") or actor.get("username")
    scan_key = str(scan_id or uuid4())
    request_digest = _scan_request_digest(
        clean_trigger_source, detect_phone_usage, actor_id, contents if request is not None else b"",
    )
    if scan_id is not None:
        try:
            prior = get_recorded_scan(room_id, show_id, scan_key, request_digest)
        except ValueError as error:
            return JSONResponse(status_code=409, content={"error": str(error)})
        if prior is not None:
            return prior

    nparr = np.frombuffer(contents, np.uint8)
    img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
    if img is None or img.size == 0:
        return JSONResponse(
            status_code=400,
            content={"error": "Dữ liệu tải lên không phải là định dạng ảnh hợp lệ (JPEG/PNG)."}
        )

    matched_rooms = await asyncio.to_thread(match_camera_rooms, img)
    unverified_upload = not matched_rooms and request is not None and not _camera_key_ok(request)
    if room_id not in matched_rooms and (matched_rooms or unverified_upload):
        room = get_room_by_id(room_id) or {}
        room_name = room.get("name") or room_id
        if matched_rooms:
            camera_names = [(get_room_by_id(r) or {}).get("name") or r for r in matched_rooms]
            cameras = ", ".join(camera_names)
            return JSONResponse(
                status_code=409,
                content={
                    "code": "ROOM_IMAGE_MISMATCH",
                    "error": f"Ảnh không đúng phòng chiếu. Đang đối soát {room_name}, "
                             f"nhưng góc camera trong ảnh khớp với {cameras}. "
                             "Hãy kiểm tra và chọn ảnh đúng phòng.",
                },
            )
        return JSONResponse(
            status_code=422,
            content={
                "code": "ROOM_IMAGE_UNVERIFIED",
                "error": f"Không xác minh được ảnh của {room_name}. "
                         "Hãy chọn ảnh toàn cảnh từ camera của phòng và kiểm tra ảnh hiệu chuẩn.",
            },
        )

    # Giữ bản sao khung hình camera gốc trước khi cân bằng sáng CLAHE (dùng cho ảnh "Lúc chưa quét")
    raw_frame_for_snapshot = img.copy()

    # Tiền xử lý đồng nhất hồng ngoại đơn sắc (B=G=R) + cân bằng sáng cục bộ CLAHE khi thiếu sáng
    img, brightness, sharpness, clahe_applied = preprocess_ir_frame(raw_frame_for_snapshot)
    quality_warnings = []
    if brightness < 45.0:
        quality_warnings.append("LOW_LIGHT")
    if sharpness < 35.0:
        quality_warnings.append("LOW_SHARPNESS")

    tap_A = get_seats(room_id, show_id)

    h_img, w_img = img.shape[:2]
    scale_x = 1920.0 / w_img if w_img > 0 else 1.0
    scale_y = 1080.0 / h_img if h_img > 0 else 1.0

    import time

    t_start = time.perf_counter()

    def _run_yolo_and_bag_inference(frame_bgr):
        with _AI_INFERENCE_LOCK:
            model_names = getattr(model, "names", None) or {}
            is_two_class = len(model_names) >= 2
            if is_two_class:
                pred_conf = min(MODEL_CONF, 0.22)
                results = model.predict(
                    frame_bgr,
                    conf=pred_conf,
                    iou=0.45,
                    imgsz=MODEL_IMGSZ,
                    classes=[0, 1],
                    augment=False,
                    verbose=False,
                )
                raw_head_boxes = []
                raw_bag_boxes = []
                for r in results:
                    for box in r.boxes:
                        x1, y1, x2, y2 = box.xyxy[0].tolist()
                        conf = float(box.conf[0].item()) if box.conf is not None and len(box.conf) > 0 else 1.0
                        cls_id = int(box.cls[0].item()) if box.cls is not None and len(box.cls) > 0 else 0
                        if cls_id == 1:
                            raw_bag_boxes.append((x1, y1, x2, y2, conf))
                        elif conf >= MODEL_CONF:
                            raw_head_boxes.append((x1, y1, x2, y2, conf))
                clean_boxes = suppress_bag_overlapping_heads(raw_head_boxes, raw_bag_boxes)
                if bag_verifier is not None and clean_boxes:
                    clean_boxes = bag_verifier.filter_head_boxes(frame_bgr, clean_boxes)
            else:
                # Phương án 2 + Tối ưu đám đông Rạp 1, 2, 4:
                # Batch-2 Symmetric Flip WBF + Cửa sổ phóng đại hàng xa 1:1 (J, K, L) + Xác thực 4 kênh V3
                clean_boxes = predict_heads_ir(
                    model,
                    frame_bgr,
                    conf=MODEL_CONF,
                    iou=0.45,
                    imgsz=MODEL_IMGSZ,
                    use_flip_wbf=MODEL_FLIP_WBF,
                    already_preprocessed=True,
                    verifier=bag_verifier,
                    use_far_zoom=True,
                    seats_config=seats_config,
                )
            return clean_boxes

    clean_head_boxes = await asyncio.to_thread(_run_yolo_and_bag_inference, img)
    detected_heads = []
    for x1, y1, x2, y2, conf in clean_head_boxes:
        cx = ((x1 + x2) / 2.0) * scale_x
        cy = (y1 + 0.78 * (y2 - y1)) * scale_y
        bw = (x2 - x1) * scale_x
        bh = (y2 - y1) * scale_y
        detected_heads.append((cx, cy, conf, bw, bh))
    t_after_yolo = time.perf_counter()

    tap_B, seat_boxes_1920 = process_ai_detections(detected_heads, seats_config, img=img, return_details=True)
    valid_people_count = len(tap_B)
    t_after_map = time.perf_counter()

    yolo_time_ms = round((t_after_yolo - t_start) * 1000.0, 2)
    mapping_time_ms = round((t_after_map - t_after_yolo) * 1000.0, 2)
    inference_time_ms = round((t_after_map - t_start) * 1000.0, 2)

    configs = get_configs()
    try:
        threshold = int(configs.get("capacity_threshold", 0))
    except (ValueError, TypeError):
        threshold = 0

    alert_result = generate_alerts(
        tap_A, 
        tap_B, 
        room_id, 
        len(seats_config),
        total_detected_people=valid_people_count,
        capacity_threshold=threshold
    )
    if detect_phone_usage and not clean_trigger_source.startswith("AUTO_T_"):
        alert_result["phone_usage_seats"] = find_suspected_phone_seats(raw_frame_for_snapshot, seat_boxes_1920)

    no_tickets_warning = len(tap_A) == 0
    verification_note = (
        "Suất chiếu này chưa có vé được quét (Tập A = 0). Không thể đối soát khách vắng mặt (missing_guest); mọi ghế có người đang được tính là chưa có vé."
        if no_tickets_warning
        else ""
    )

    response = {
        "status": "success",
        "room_id": room_id,
        "show_id": show_id,
        "trigger_source": clean_trigger_source,
        "scan_id": scan_key,
        "summary": {
            "total_seats": len(seats_config),
            "total_detected_people": valid_people_count,
            "empty_seats_count": max(0, len(seats_config) - len(tap_B)),
            "no_tickets_warning": no_tickets_warning,
            "verification_note": verification_note,
            "tap_A_from_app": sorted(list(tap_A)),
            "tap_B_from_camera": sorted(list(tap_B)),
            "inference_time_ms": inference_time_ms,
            "yolo_time_ms": yolo_time_ms,
            "mapping_time_ms": mapping_time_ms,
            "trigger_source": clean_trigger_source,
            "image_quality": {
                "brightness": brightness,
                "sharpness": sharpness,
                "clahe_applied": clahe_applied,
                "warnings": quality_warnings,
            },
        },
        "alerts": alert_result
    }
    try:
        response, recorded = save_inference_log(
            room_id, show_id, w_img, h_img, response, scan_key, request_digest, actor_id, actor_name,
        )
    except ValueError as error:
        return JSONResponse(status_code=409, content={"error": str(error)})
    if recorded:
        try:
            save_scan_snapshot(
                room_id=room_id,
                show_id=show_id,
                raw_bgr=raw_frame_for_snapshot,
                tap_A=tap_A,
                tap_B=tap_B,
                alert_result=alert_result,
                seat_boxes_1920=seat_boxes_1920,
                trigger_source=clean_trigger_source,
            )
        except Exception as snap_err:
            print(f"[CẢNH BÁO] Không lưu được ảnh đối soát camera: {snap_err}")
    return response


def _scan_request_digest(trigger_source, detect_phone_usage, actor_id, contents=b""):
    digest = sha256(json.dumps([trigger_source, detect_phone_usage, actor_id]).encode("utf-8"))
    digest.update(contents)
    return digest.hexdigest()


@app.get("/api/v1/inference_logs")
def fetch_inference_logs(room_id: str = None, show_id: str = None, limit: int = 50):
    from database import get_inference_logs
    logs = get_inference_logs(room_id=room_id, show_id=show_id, limit=limit)
    return {"status": "success", "logs": logs}


class ResolveRoomAlertsPayload(BaseModel):
    room_id: str
    show_id: str
    resolution: Optional[str] = "violation_handled"

@app.get("/api/v1/alerts")
def fetch_alerts(room_id: str = None):
    alerts = get_active_alerts(room_id)
    grouped = get_grouped_active_alerts(room_id)
    return {
        "status": "success",
        "alerts": alerts,
        "grouped_alerts": grouped,
        "total_active_alerts": len(alerts),
        "total_active_rooms": len(grouped),
    }


@app.get("/api/v1/alerts/snapshot/{room_id}/info")
def fetch_alert_snapshot_info(room_id: str, show_id: str = None):
    """Trả về thông tin khung hình trước/sau quét AI và tọa độ % các ô ghế vi phạm để bấm trực tiếp trên ảnh."""
    try:
        ctx = build_snapshot_context(room_id, show_id=show_id)
        return {
            "status": "success",
            "room_id": ctx["room_id"],
            "show_id": ctx["show_id"],
            "has_live_snapshot": ctx["has_live_snapshot"],
            "snapshot_source": ctx["snapshot_source"],
            "captured_at": ctx["captured_at"],
            "trigger_source": ctx["trigger_source"],
            "image_width": ctx["image_width"],
            "image_height": ctx["image_height"],
            "violation_seats": ctx["violation_seats"],
            "missing_seats": ctx["missing_seats"],
            "valid_seated_seats": ctx["valid_seated_seats"],
            "seat_regions": [
                {
                    "seat_id": r["seat_id"],
                    "status": r["status"],
                    "x_pct": r["x_pct"],
                    "y_pct": r["y_pct"],
                    "w_pct": r["w_pct"],
                    "h_pct": r["h_pct"],
                }
                for r in ctx["seat_regions"]
            ],
        }
    except LookupError as le:
        return JSONResponse(status_code=404, content={"error": str(le)})
    except ValueError as ve:
        return JSONResponse(status_code=400, content={"error": str(ve)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": f"Lỗi tải thông tin ảnh cảnh báo: {e}"})


@app.get("/api/v1/alerts/snapshot/{room_id}")
def fetch_alert_snapshot_image(room_id: str, show_id: str = None, mode: str = "annotated"):
    """Trả về ảnh JPEG phòng ghế trống (mode=empty), ảnh gốc lúc quét (mode=raw) hoặc ảnh đã quét khoanh đỏ vi phạm kèm mã ghế (mode=annotated)."""
    clean_mode = str(mode or "annotated").strip().lower()
    if clean_mode not in ("empty", "raw", "annotated"):
        return JSONResponse(
            status_code=400,
            content={"error": "Tham số mode chỉ chấp nhận 'empty' (ghế trống), 'raw' (ảnh gốc lúc quét) hoặc 'annotated' (ảnh vi phạm đã quét)."},
        )
    try:
        ctx = build_snapshot_context(room_id, show_id=show_id)
        if clean_mode == "empty":
            jpg_bytes = load_empty_snapshot_bytes(ctx)
        elif clean_mode == "raw":
            jpg_bytes = load_raw_snapshot_bytes(ctx)
        else:
            jpg_bytes = render_annotated_snapshot_bytes(ctx)
        return Response(
            content=jpg_bytes,
            media_type="image/jpeg",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "X-Snapshot-Source": ctx["snapshot_source"],
            },
        )
    except LookupError as le:
        return JSONResponse(status_code=404, content={"error": str(le)})
    except ValueError as ve:
        return JSONResponse(status_code=400, content={"error": str(ve)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": f"Lỗi dựng ảnh cảnh báo camera: {e}"})

@app.post("/api/v1/resolve_room_alerts")
@app.post("/api/v1/alerts/resolve_room")
def mark_room_alerts_resolved(payload: ResolveRoomAlertsPayload, request: Request):
    auth_err = _require_auth_error(request, require_manager=False)
    if auth_err:
        return auth_err
    authed_user = _extract_bearer_user(request)
    resolver_id = authed_user["id"] if authed_user else None
    clean_res = "ticket_verified" if str(payload.resolution or "").strip().lower() == "ticket_verified" else "violation_handled"
    count = resolve_room_alerts(
        payload.room_id,
        payload.show_id,
        resolution=clean_res,
        resolver_id=resolver_id,
    )
    return {
        "status": "success",
        "resolved_count": count,
        "room_id": payload.room_id,
        "show_id": payload.show_id,
        "resolution": clean_res,
        "message": (
            f"Đã xác nhận vé hợp lệ bị sót quét và bổ sung vào Tập A ({count} cảnh báo)."
            if clean_res == "ticket_verified"
            else f"Đã đánh dấu xử lý vi phạm {count} cảnh báo của phòng {payload.room_id}."
        ),
    }

@app.get("/api/v1/alerts/history")
def fetch_alerts_history(room_id: str = None, alert_type: str = None, status: str = None):
    alerts = get_all_alerts(room_id, alert_type, status)
    return {"status": "success", "alerts": alerts}

@app.delete("/api/v1/alerts")
def delete_alerts_endpoint(request: Request, room_id: str = None, show_id: str = None):
    auth_err = _require_auth_error(request, require_manager=False)
    if auth_err:
        return auth_err
    from database import clear_alerts
    clear_alerts(room_id, show_id)
    return {"status": "success", "message": "Đã xóa toàn bộ cảnh báo"}

@app.get("/api/v1/rooms")
def fetch_rooms():
    rooms = get_all_rooms_with_stats()
    return {"status": "success", "rooms": rooms}


@app.post("/api/v1/rooms")
async def create_room_endpoint(request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        payload = await request.json()
        room = create_room_record(
            room_id=payload.get("room_id") or payload.get("id"),
            name=payload.get("name"),
            screen_type=payload.get("screen_type", "2D Standard"),
            sound_system=payload.get("sound_system", "Dolby Digital 7.1"),
            description=payload.get("description", ""),
            status=payload.get("status", "active"),
            row_spec=payload.get("row_spec"),
        )
        return {"status": "success", "room": room, "message": f"Đã tạo phòng '{room['name']}' ({room['total_seats']} ghế)."}
    except ValueError as ve:
        return JSONResponse(status_code=400, content={"error": str(ve)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.put("/api/v1/rooms/{room_id}")
async def update_room_endpoint(room_id: str, request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        payload = await request.json()
        room = update_room_record(room_id, payload)
        return {"status": "success", "room": room, "message": f"Đã cập nhật thông tin {room['name']}."}
    except LookupError as le:
        return JSONResponse(status_code=404, content={"error": str(le)})
    except ValueError as ve:
        return JSONResponse(status_code=400, content={"error": str(ve)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.delete("/api/v1/rooms/{room_id}")
def delete_room_endpoint(room_id: str, request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        res = delete_or_close_room_record(room_id)
        return {"status": "success", **res}
    except LookupError as le:
        return JSONResponse(status_code=404, content={"error": str(le)})
    except ValueError as ve:
        return JSONResponse(status_code=400, content={"error": str(ve)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.get("/api/v1/calibration_image/{room_id}")
def get_calibration_image(room_id: str, raw: bool = False):
    clean_room_id = room_id.replace("seats_config_", "")
    calib_dir = os.path.join(os.path.dirname(__file__), "calibration_images")
    annotated_path = os.path.join(calib_dir, f"{clean_room_id}_annotated.jpg")
    raw_path = os.path.join(calib_dir, f"{clean_room_id}.jpg")
    if raw:
        if os.path.exists(raw_path):
            return FileResponse(raw_path, media_type="image/jpeg")
        if os.path.exists(annotated_path):
            return FileResponse(annotated_path, media_type="image/jpeg")
    else:
        if os.path.exists(annotated_path):
            return FileResponse(annotated_path, media_type="image/jpeg")
        if os.path.exists(raw_path):
            return FileResponse(raw_path, media_type="image/jpeg")
    return JSONResponse(status_code=404, content={"error": "Calibration image not found"})


def _resolve_calibration_targets(room_id: str) -> list[str]:
    """Chuẩn hóa room_id thành danh sách phòng hợp lệ, tránh ghi đè nhầm phòng 3 (132 ghế)."""
    clean_room_id = re.sub(r"[^a-z0-9_]", "", room_id.replace("seats_config_", "").strip().lower())
    if clean_room_id == "all":
        return ["room1", "room2", "room3", "room4"]
    if clean_room_id in ("rooms_124", "room_124", "room124", "124"):
        return ["room1", "room2", "room4"]
    if clean_room_id in ("room1", "room2", "room3", "room4"):
        return [clean_room_id]
    if get_room_by_id(clean_room_id) is not None:
        return [clean_room_id]
    raise ValueError(f"Mã phòng không hợp lệ: {room_id}")


@app.post("/api/v1/calibration_image/{room_id}")
async def save_calibration_image_endpoint(room_id: str, request: Request, file: UploadFile = File(...)):
    """Lưu ảnh sơ đồ ghế đã gán nhãn (.jpg) vào ai_service/calibration_images/{room}_annotated.jpg."""
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        targets = _resolve_calibration_targets(room_id)
        raw_bytes = await file.read()
        if not raw_bytes:
            return JSONResponse(status_code=400, content={"error": "Tệp ảnh rỗng."})
        if len(raw_bytes) > MAX_IMAGE_BYTES:
            return JSONResponse(status_code=413, content={"error": "Ảnh vượt quá giới hạn 10 MB."})

        np_arr = np.frombuffer(raw_bytes, np.uint8)
        img = cv2.imdecode(np_arr, cv2.IMREAD_COLOR)
        if img is None:
            return JSONResponse(status_code=400, content={"error": "Tệp tải lên không phải ảnh hợp lệ."})
        ok, encoded = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
        if not ok:
            return JSONResponse(status_code=500, content={"error": "Không thể nén ảnh JPEG."})
        jpg_bytes = encoded.tobytes()

        calib_dir = os.path.join(os.path.dirname(__file__), "calibration_images")
        os.makedirs(calib_dir, exist_ok=True)
        saved_files = []
        for r in targets:
            out_path = os.path.join(calib_dir, f"{r}_annotated.jpg")
            with open(out_path, "wb") as f:
                f.write(jpg_bytes)
            saved_files.append(f"{r}_annotated.jpg")

        return {
            "status": "success",
            "targets": targets,
            "files": saved_files,
            "message": f"Đã lưu ảnh sơ đồ cho {', '.join(targets)} ({', '.join(saved_files)})",
        }
    except ValueError as ve:
        return JSONResponse(status_code=400, content={"error": str(ve)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.get("/api/v1/rooms/{room_id}/seats")
def fetch_room_seats(room_id: str, show_id: str = None):
    clean_room_id = room_id.replace("seats_config_", "").strip()
    if clean_room_id.lower() == "all":
        best_cfg = {}
        for r in ["room1", "room4", "room2", "room3"]:
            cfg = load_seats_config(r)
            if cfg and len(cfg) > len(best_cfg):
                best_cfg = cfg
        if not best_cfg:
            return JSONResponse(status_code=404, content={"error": "Không tìm thấy sơ đồ ghế."})
        rows_dict = {}
        for sname in sorted(best_cfg.keys()):
            m = re.match(r"([A-Za-z]+)", sname)
            if m:
                r_code = m.group(1).upper()
                rows_dict[r_code] = rows_dict.get(r_code, 0) + 1
        return {
            "status": "success",
            "room_id": "all",
            "name": "Tất cả phòng chiếu (Đồng bộ)",
            "rows": sorted(rows_dict.keys()),
            "row_counts": rows_dict,
            "total_seats": len(best_cfg),
            "seats": list(best_cfg.keys()),
            "polygons": best_cfg,
        }

    try:
        full = get_room_seats_full(clean_room_id, show_id=show_id)
        return {"status": "success", **full}
    except LookupError as le:
        return JSONResponse(status_code=404, content={"error": str(le)})
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@app.post("/api/v1/rooms/{room_id}/seats")
async def save_room_seats_endpoint(room_id: str, request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        data = await request.json()
        targets = _resolve_calibration_targets(room_id)

        cfg_dir = os.path.join(os.path.dirname(__file__), "seats_configs")
        os.makedirs(cfg_dir, exist_ok=True)
        for r in targets:
            config_path = os.path.join(cfg_dir, f"seats_config_{r}.json")
            with open(config_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4, ensure_ascii=False)

        target_label = "TẤT CẢ các phòng (room1 -> room4)" if len(targets) == 4 else ", ".join(targets)
        msg = f"Đã lưu thành công {len(data)} ghế cho {target_label}"
        return {"status": "success", "targets": targets, "message": msg}
    except ValueError as ve:
        return JSONResponse(status_code=400, content={"error": str(ve)})
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@app.post("/api/v1/rooms/{room_id}/seats/manage")
async def manage_room_seats_endpoint(room_id: str, request: Request):
    """Nghiệp vụ quản trị sơ đồ ghế (thêm ghế, thêm hàng, đổi hạng STANDARD/VIP/COUPLE, bảo trì/ẩn, xóa ghế)."""
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        payload = await request.json()
        action = payload.get("action")
        res = manage_room_seats(room_id, action, payload)
        full = get_room_seats_full(room_id)
        return {**res, "room_seats": full}
    except LookupError as le:
        return JSONResponse(status_code=404, content={"error": str(le)})
    except ValueError as ve:
        return JSONResponse(status_code=400, content={"error": str(ve)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.get("/api/v1/showtimes")
def fetch_showtimes_endpoint(room_id: str = None, date: str = None, movie_id: int = None):
    clean_room = room_id.replace("seats_config_", "") if room_id else None
    catalog_items = get_catalog_showtimes(date_str=date, room_id=clean_room, movie_id=movie_id)
    active_rooms = [r["room_id"] for r in get_all_rooms_with_stats() if r["status"] == "active"]
    return {
        "status": "success",
        "count": len(catalog_items),
        "rules": {
            "first_show_start": "08:30",
            "last_show_start": "22:30",
            "gap_minutes": 15,
            "rooms": active_rooms or ["room1", "room2", "room3", "room4"],
            "auto_rules": AUTO_SCHEDULE_RULES_CATALOG,
        },
        "showtimes": catalog_items,
    }


@app.get("/api/v1/showtimes/free-slots")
def fetch_free_slots_endpoint(
    room_id: str,
    date: str,
    duration_minutes: int = 110,
    gap_minutes: int = 15,
    exclude_id: int = None,
):
    try:
        clean_room = room_id.replace("seats_config_", "").strip()
        slots = get_free_slots_for_room(
            room_id=clean_room,
            date_str=date,
            duration_min=int(duration_minutes),
            gap_min=int(gap_minutes),
            exclude_db_id=exclude_id,
        )
        return {"status": "success", "room_id": clean_room, "date": date, "slots": slots}
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@app.post("/api/v1/showtimes")
async def create_showtime_endpoint(request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        payload = await request.json()
        created = create_showtime(payload)
        return {
            "status": "success",
            "showtime": created,
            "message": f"Đã tạo suất chiếu '{created['movie_name']}' lúc {created['start_time']} tại {created['room_name']}.",
        }
    except ConflictError as ce:
        return JSONResponse(status_code=409, content={"error": str(ce), "conflict": ce.details})
    except LookupError as le:
        return JSONResponse(status_code=404, content={"error": str(le)})
    except ValueError as ve:
        return JSONResponse(status_code=400, content={"error": str(ve)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.put("/api/v1/showtimes/{showtime_db_id}")
async def update_showtime_endpoint(showtime_db_id: int, request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        payload = await request.json()
        res = update_showtime(showtime_db_id, payload)
        msg = f"Đã cập nhật suất chiếu '{res['showtime']['movie_name']}' ({res['showtime']['start_time']} - {res['showtime']['end_time']})."
        if res["cascaded_count"] > 0:
            msg += f" Đã tự động đẩy lùi {res['cascaded_count']} suất phía sau để giữ khoảng nghỉ."
        return {"status": "success", **res, "message": msg}
    except ConflictError as ce:
        return JSONResponse(status_code=409, content={"error": str(ce), "conflict": ce.details})
    except LookupError as le:
        return JSONResponse(status_code=404, content={"error": str(le)})
    except ValueError as ve:
        return JSONResponse(status_code=400, content={"error": str(ve)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.delete("/api/v1/showtimes/{showtime_db_id}")
def delete_showtime_endpoint(showtime_db_id: int, request: Request, force: bool = False):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        res = delete_showtime(showtime_db_id, force=force)
        return {**res, "message": f"Đã hủy suất chiếu {res['show_id']} tại {res['room_id']}."}
    except ConflictError as ce:
        return JSONResponse(status_code=409, content={"error": str(ce), "conflict": ce.details})
    except LookupError as le:
        return JSONResponse(status_code=404, content={"error": str(le)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.post("/api/v1/showtimes/copy-day")
async def copy_day_showtimes_endpoint(request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        payload = await request.json()
        res = copy_day_showtimes(
            source_date=payload.get("source_date"),
            target_date=payload.get("target_date"),
            room_ids=payload.get("room_ids"),
            gap_min=int(payload.get("gap_minutes") or 15),
        )
        res["message"] = f"Đã sao chép {res['copied_count']} suất từ {res['source_date']} sang {res['target_date']}" + (
            f" (bỏ qua {res['skipped_count']} suất trùng khung giờ)." if res["skipped_count"] else "."
        )
        return res
    except ValueError as ve:
        return JSONResponse(status_code=400, content={"error": str(ve)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.post("/api/v1/showtimes/auto-schedule")
async def auto_schedule_endpoint(request: Request):
    """Hệ thống Tự động Xếp lịch v2 theo 7 quy tắc nghiệp vụ rạp (hỗ trợ dry_run xem trước & write lưu thật)."""
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        import datetime as _dt
        payload = await request.json()
        raw_date = str(payload.get("date") or _dt.date.today().isoformat()).strip()[:10]
        start_d = _dt.date.fromisoformat(raw_date)
        days = int(payload.get("days") or 1)
        mode = str(payload.get("mode") or "fill_empty").strip().lower()
        dry_run = bool(payload.get("dry_run", True))
        prime_time_boost = bool(payload.get("prime_time_boost", True))
        cross_stagger = int(payload.get("cross_room_stagger_minutes") or 30)
        gap_min = max(5, min(60, int(payload.get("gap_minutes") if payload.get("gap_minutes") is not None else 15)))
        allow_past_midnight = bool(payload.get("allow_past_midnight", True))

        def _hhmm_to_m(v, fallback):
            if not v or ":" not in str(v):
                return fallback
            h, m = str(v).split(":")[:2]
            return int(h) * 60 + int(m)

        open_min = _hhmm_to_m(payload.get("open_time"), DEFAULT_SCHEDULER_CONFIG.OPEN_MIN)
        last_start_min = _hhmm_to_m(payload.get("last_start_time"), DEFAULT_SCHEDULER_CONFIG.LAST_START_MIN)
        if last_start_min <= open_min:
            raise ValueError("Giờ bắt đầu suất cuối phải lớn hơn giờ mở cửa.")

        cfg = SchedulerConfig(
            OPEN_MIN=open_min,
            LAST_START_MIN=last_start_min,
            GAP_MIN=gap_min,
            ALLOW_PAST_MIDNIGHT=allow_past_midnight,
        )
        conn = get_movies_connection()
        try:
            report = auto_schedule_days(
                conn=conn,
                start_date=start_d,
                days=days,
                cfg=cfg,
                mode=mode,
                selected_movie_ids=payload.get("selected_movie_ids"),
                room_ids=payload.get("room_ids"),
                prime_time_boost=prime_time_boost,
                cross_room_stagger_min=cross_stagger,
                write=not dry_run,
            )
        finally:
            conn.close()

        return {"status": "success", "report": report}
    except ValueError as ve:
        return JSONResponse(status_code=400, content={"error": str(ve)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.get("/api/v1/catalog/showtimes")
def fetch_catalog_showtimes_endpoint(date: str = None, room_id: str = None, movie_id: int = None):
    clean_room = room_id.replace("seats_config_", "") if room_id else None
    items = get_catalog_showtimes(date_str=date, room_id=clean_room, movie_id=movie_id)
    return {
        "status": "success",
        "count": len(items),
        "showtimes": items,
    }


@app.get("/api/v1/movies")
def fetch_movies_endpoint(active_only: bool = True, date: str = None):
    movies = get_all_movies(active_only=active_only, date_str=date)
    return {
        "status": "success",
        "count": len(movies),
        "movies": movies,
    }


@app.post("/api/v1/movies")
async def create_movie_endpoint(request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        payload = await request.json()
        movie = create_movie(payload)
        return {"status": "success", "movie": movie, "message": f"Đã thêm phim '{movie['effective_title']}' vào kho phim."}
    except ValueError as ve:
        return JSONResponse(status_code=400, content={"error": str(ve)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.put("/api/v1/movies/{movie_id}")
async def update_movie_endpoint(movie_id: int, request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        payload = await request.json()
        movie = update_movie(movie_id, payload)
        return {"status": "success", "movie": movie, "message": f"Đã cập nhật thông tin phim '{movie['effective_title']}'."}
    except LookupError as le:
        return JSONResponse(status_code=404, content={"error": str(le)})
    except ValueError as ve:
        return JSONResponse(status_code=400, content={"error": str(ve)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.patch("/api/v1/movies/{movie_id}/status")
async def toggle_movie_status_endpoint(movie_id: int, request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        payload = await request.json()
        is_active = bool(payload.get("is_active", True))
        movie = set_movie_active(movie_id, is_active)
        st_label = "Đang chiếu (Active)" if movie["is_active"] else "Tạm ngừng chiếu"
        return {"status": "success", "movie": movie, "message": f"Đã chuyển '{movie['effective_title']}' sang {st_label}."}
    except LookupError as le:
        return JSONResponse(status_code=404, content={"error": str(le)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.post("/api/v1/movies/sync")
def sync_movies_endpoint(request: Request):
    """Đồng bộ danh mục phim: ưu tiên gọi TMDB API trực tiếp; nếu mạng chặn tự fallback về snapshot cục bộ mới nhất."""
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        import glob as _glob
        import datetime as _dt
        tools_dir = os.path.join(os.path.dirname(__file__), "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        from env_loader import load_env
        from sync_movies import fetch_from_tmdb_live, load_from_snapshot, process_sync

        load_env()
        snapshot_data = None
        sync_source = "tmdb_live"
        source_detail = "TMDB API trực tiếp"
        fallback_reason = None

        try:
            from tmdb_client import TmdbClient
            client = TmdbClient(max_per_sec=4, timeout=6)
            snapshot_data = fetch_from_tmdb_live(client, max_now=12, max_upcoming=6)
            raw_dir = os.path.join(os.path.dirname(__file__), "data_raw")
            os.makedirs(raw_dir, exist_ok=True)
            out_file = os.path.join(raw_dir, f"tmdb_sync_{_dt.date.today().strftime('%Y%m%d')}.json")
            with open(out_file, "w", encoding="utf-8") as f:
                json.dump(snapshot_data, f, ensure_ascii=False, indent=2)
            source_detail = f"TMDB API trực tiếp (đã lưu {os.path.basename(out_file)})"
        except Exception as live_err:
            fallback_reason = str(live_err)
            sync_source = "snapshot_fallback"
            raw_dir = os.path.join(os.path.dirname(__file__), "data_raw")
            snaps = sorted(_glob.glob(os.path.join(raw_dir, "tmdb_sync_*.json")))
            if not snaps:
                return JSONResponse(
                    status_code=502,
                    content={"error": f"Không thể kết nối TMDB ({live_err}) và không có snapshot dự phòng."},
                )
            latest_snap = snaps[-1]
            snapshot_data = load_from_snapshot(latest_snap)
            source_detail = f"Snapshot cục bộ ({os.path.basename(latest_snap)})"

        rows = process_sync(snapshot_data, max_now=12, max_upcoming=6, dry_run=False)
        backfill_movies_metadata_from_snapshots()
        added = sum(1 for r in rows if r.get("status") == "Thêm mới")
        updated = sum(1 for r in rows if r.get("status") == "Cập nhật")
        return {
            "status": "success",
            "source": sync_source,
            "source_detail": source_detail,
            "fallback_reason": fallback_reason,
            "processed": len(rows),
            "added": added,
            "updated": updated,
            "message": f"Đồng bộ hoàn tất từ {source_detail}: xử lý {len(rows)} phim ({added} thêm mới, {updated} cập nhật).",
        }
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": f"Lỗi đồng bộ phim: {e}"})

@app.get("/api/v1/about")
def about_endpoint():
    return {
        "status": "success",
        "app_name": "CineSight AI Cinema Monitoring System",
        "version": "2.1.0",
        "tmdb_attribution": {
            "notice": "This product uses the TMDB API but is not endorsed or certified by TMDB.",
            "terms_url": "https://www.themoviedb.org/api-terms-of-use",
            "website": "https://www.themoviedb.org",
            "logos_url": "https://www.themoviedb.org/about/logos-attribution"
        },
        "data_sources": [
            {
                "type": "movies_catalog",
                "sources": ["tmdb", "manual"],
                "description": "Metadata phim (tiêu đề, thời lượng, poster, ngày phát hành) từ TMDB API v3 và danh mục dự phòng."
            },
            {
                "type": "showtimes",
                "source": "simulation",
                "description": "Lịch suất chiếu được sinh mô phỏng tự động theo quy tắc rạp chiếu phim (lưới 5 phút, nghỉ 15 phút, 4 phòng)."
            },
            {
                "type": "seat_occupancy",
                "source": "ai_computer_vision",
                "description": "Phát hiện vị trí khán giả qua camera giám sát góc cao bằng mô hình YOLOv8n fine-tuned (head detection)."
            }
        ]
    }

@app.delete("/api/v1/tickets")
def delete_tickets_endpoint(request: Request, room_id: str = None, show_id: str = None):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    if not room_id or not show_id or not showtime_exists(room_id, show_id):
        return JSONResponse(status_code=400, content={"error": "Hãy chọn phòng và suất chiếu hợp lệ để xóa vé."})
    from database import clear_tickets
    clear_tickets(room_id, show_id)
    logging.getLogger("uvicorn.error").info(
        "Employee %s cleared ticket scan records for %s %s",
        request.state.cinesight_user["id"], room_id, show_id,
    )
    return {"status": "success", "message": "Đã xóa vé của suất chiếu đã chọn."}

@app.get("/api/v1/tickets")
def fetch_tickets(request: Request, room_id: str, show_id: str = None):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    tickets = [
        {key: value for key, value in ticket.items() if key not in {"signature", "device_id"}}
        for ticket in get_tickets_list(room_id, show_id)
    ]
    return {"status": "success", "tickets": tickets}


@app.get("/api/v1/tickets/seats")
def fetch_scanned_seats(request: Request, room_id: str, show_id: str):
    auth_err = _require_auth_error(request)
    if auth_err:
        return auth_err
    if not showtime_exists(room_id, show_id):
        return JSONResponse(status_code=404, content={"error": "Không tìm thấy suất chiếu hợp lệ của phòng."})
    return {"status": "success", "seat_ids": sorted(get_seats(room_id, show_id.strip()))}


class ResolveAlertPayload(BaseModel):
    resolution: Optional[str] = "violation_handled"
    single_only: Optional[bool] = False


@app.post("/api/v1/resolve_alert/{alert_id}")
def mark_alert_resolved(
    alert_id: int,
    request: Request,
    payload: ResolveAlertPayload = Body(default=ResolveAlertPayload()),
):
    auth_err = _require_auth_error(request, require_manager=False)
    if auth_err:
        return auth_err
    authed_user = _extract_bearer_user(request)
    resolver_id = authed_user["id"] if authed_user else None
    clean_res = (
        "ticket_verified"
        if payload and str(payload.resolution or "").strip().lower() == "ticket_verified"
        else "violation_handled"
    )
    single_only = bool(payload.single_only) if payload else False
    resolve_alert(alert_id, resolution=clean_res, resolver_id=resolver_id, single_only=single_only)
    return {
        "status": "success",
        "resolution": clean_res,
        "message": (
            f"Đã xác nhận vé hợp lệ và bổ sung ghế vào Tập A (cảnh báo #{alert_id})."
            if clean_res == "ticket_verified"
            else f"Đã đánh dấu cảnh báo #{alert_id} là đã xử lý vi phạm."
        ),
    }

class ConfigPayload(BaseModel):
    key: str
    value: str

@app.get("/api/v1/configs")
def fetch_configs():
    return {"status": "success", "configs": get_configs()}

@app.post("/api/v1/configs")
def save_config(payload: ConfigPayload, request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    update_config(payload.key, payload.value)
    return {"status": "success"}

class EmployeePayload(BaseModel):
    username: str
    password: str
    name: str
    role: str
    shift: Optional[str] = None
    is_active: Optional[int] = None

@app.get("/api/v1/employees")
def fetch_employees(request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    return {"status": "success", "employees": get_employees(viewer_id=request.state.cinesight_user["id"])}

@app.post("/api/v1/employees")
def create_employee(payload: EmployeePayload, request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    if str(payload.role).strip() == "Quản lý":
        return JSONResponse(
            status_code=403,
            content={"error": "Không được phép tạo tài khoản Quản lý mới qua API. Chỉ được tạo nhân viên Soát vé."},
        )
    try:
        if payload.shift:
            if payload.shift not in [s["code"] for s in SHIFTS]:
                return JSONResponse(status_code=400, content={"error": "Mã ca không hợp lệ"})
        emp_id = add_employee(payload.username, payload.password, payload.name, payload.role, payload.shift)
        return {"status": "success", "id": emp_id}
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})

@app.put("/api/v1/employees/{emp_id}")
def edit_employee(emp_id: int, payload: EmployeePayload, request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    authed_user = _extract_bearer_user(request)
    target_emp = get_employee(emp_id)
    if not target_emp:
        return JSONResponse(status_code=404, content={"error": "Không tìm thấy nhân viên."})
    is_self = target_emp["id"] == authed_user["id"]
    if target_emp["role"] == "Quản lý" and not is_self:
        return JSONResponse(status_code=403, content={"error": "Không có quyền chỉnh sửa tài khoản Quản lý khác."})
    if not is_self and str(payload.role).strip() == "Quản lý":
        return JSONResponse(status_code=403, content={"error": "Không được phép nâng quyền nhân viên lên Quản lý."})
    if is_self and str(payload.role).strip() != target_emp["role"]:
        return JSONResponse(status_code=403, content={"error": "Không thể tự thay đổi vai trò của chính mình."})
    if is_self and payload.is_active == 0:
        return JSONResponse(status_code=403, content={"error": "Không thể tự ngưng hoạt động tài khoản của chính mình."})
    try:
        if payload.shift:
            if payload.shift not in [s["code"] for s in SHIFTS]:
                return JSONResponse(status_code=400, content={"error": "Mã ca không hợp lệ"})
        update_employee(emp_id, payload.username, payload.password, payload.name, payload.role,
                        payload.shift, payload.is_active)
        return {"status": "success", "message": f"Đã cập nhật nhân viên {emp_id}"}
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})

@app.delete("/api/v1/employees/{emp_id}")
def remove_employee(emp_id: int, request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    authed_user = _extract_bearer_user(request)
    target_emp = get_employee(emp_id)
    if not target_emp:
        return JSONResponse(status_code=404, content={"error": "Không tìm thấy nhân viên."})
    if emp_id == authed_user["id"]:
        return JSONResponse(status_code=403, content={"error": "Không thể tự xóa tài khoản của chính mình."})
    if target_emp["role"] == "Quản lý":
        return JSONResponse(status_code=403, content={"error": "Không có quyền xóa tài khoản Quản lý khác."})
    result = delete_employee(emp_id)
    msg = ("Nhân viên đã có biên bản sự cố nên được chuyển sang Ngưng hoạt động."
           if result["action"] == "deactivated" else "Đã xóa nhân viên.")
    return {"status": "success", "action": result["action"], "id": emp_id, "message": msg}

class LoginPayload(BaseModel):
    username: str
    password: str
    client: Optional[str] = None

@app.post("/api/v1/login")
def login_user(payload: LoginPayload):
    from database import authenticate_employee
    user = authenticate_employee(payload.username, payload.password)
    if user:
        if (payload.client or "").strip().lower() == "web_admin" and user.get("role") != "Quản lý":
            return JSONResponse(
                status_code=403,
                content={
                    "error": "Tài khoản Nhân viên (Soát vé) chỉ được đăng nhập trên Mobile App. Vui lòng dùng tài khoản Quản lý cho Web Admin!"
                },
            )
        token = create_token(user["id"])
        return {
            "status": "success", "token": token, "user": user,
            "ticket_qr_public_key": get_ticket_qr_public_key(),
        }
    if is_inactive_account_with_valid_password(payload.username, payload.password):
        return JSONResponse(status_code=401, content={"error": "Tài khoản đã ngưng hoạt động"})
    return JSONResponse(status_code=401, content={"error": "Tài khoản hoặc mật khẩu không chính xác"})


@app.get("/api/v1/shifts")
def get_shifts():
    return {"status": "success", "shifts": SHIFTS}

@app.get("/api/v1/incident_categories")
def get_incident_categories():
    return {"status": "success", "categories": INCIDENT_CATEGORIES}

class IncidentPayload(BaseModel):
    category: str
    severity: str
    title: str
    description: Optional[str] = ""
    room_id: Optional[str] = None
    show_id: Optional[str] = None
    seat_ids: Optional[list] = []
    reporter_id: Optional[int] = None
    reporter_name: Optional[str] = None
    reporter_role: Optional[str] = None

import datetime

@app.post("/api/v1/incidents")
def add_incident(payload: IncidentPayload, request: Request):
    try:
        # Ưu tiên lấy người báo cáo từ Bearer Token nếu có (Điểm 1A & Điểm 5)
        authed_user = _extract_bearer_user(request)
        effective_reporter_id = authed_user["id"] if authed_user else payload.reporter_id
        if effective_reporter_id is None:
            return JSONResponse(status_code=401, content={"error": "Yêu cầu đăng nhập hoặc cung cấp reporter_id hợp lệ."})

        # Validate category
        if payload.category not in [c["code"] for c in INCIDENT_CATEGORIES]:
            return JSONResponse(status_code=400, content={"error": "Loại sự cố không hợp lệ"})
            
        import re
        if payload.show_id and payload.show_id.strip() not in ("", "auto", "all", "null", "None") and not re.match(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$', payload.show_id.strip()):
            return JSONResponse(status_code=422, content={"error": "Định dạng show_id không hợp lệ (cần ISO yyyy-MM-ddTHH:mm)"})
            
        from seat_mapper import normalize_seat
        normalized_seats = []
        if payload.seat_ids:
            for s in payload.seat_ids:
                if not re.match(r'^[a-zA-Z]+\s*\d+$', str(s).strip()):
                    return JSONResponse(status_code=422, content={"error": f"Mã ghế '{s}' không hợp lệ"})
                normalized_seats.append(normalize_seat(s))
        import json
        seat_ids_json = json.dumps(normalized_seats) if normalized_seats else ""
        
        emp = get_employee(effective_reporter_id)
        if not emp:
            return JSONResponse(
                status_code=400,
                content={"error": f"Nhân viên báo cáo (id={effective_reporter_id}) không tồn tại."},
            )

        shift_label = "Chưa phân ca"
        shift_code = emp.get("shift")
        if shift_code:
            for s in SHIFTS:
                if s["code"] == shift_code:
                    shift_label = s["label"]
                    break
        else:
            from database import get_dynamic_shift
            shift_code, shift_label = get_dynamic_shift(emp.get("role"))

        created_at = datetime.datetime.now().astimezone().isoformat()
        
        inc_id = create_incident(
            category=payload.category,
            severity=payload.severity,
            title=payload.title,
            description=payload.description or "",
            room_id=payload.room_id,
            show_id=payload.show_id,
            seat_ids=seat_ids_json,
            reporter_id=effective_reporter_id,
            created_at=created_at,
            status="open",
            reporter_shift=shift_code,
        )
        return {"status": "success", "id": inc_id, "created_at": created_at, "shift_label": shift_label}
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})

@app.get("/api/v1/incidents")
def fetch_incidents(room_id: str = None, status: str = None, category: str = None, from_time: str = None, to_time: str = None, limit: int = None):
    try:
        incidents = list_incidents(room_id, status, category, from_time, to_time, limit)
        for inc in incidents:
            if isinstance(inc.get("seat_ids"), str):
                try:
                    inc["seat_ids"] = json.loads(inc["seat_ids"]) if inc["seat_ids"] else []
                except Exception:
                    pass
        return {"status": "success", "incidents": incidents}
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})

@app.get("/api/v1/incidents/{incident_id}")
def fetch_incident(incident_id: int):
    try:
        incident = get_incident(incident_id)
        if not incident:
            return JSONResponse(status_code=404, content={"error": "Không tìm thấy sự cố"})
        return {"status": "success", "incident": incident}
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})

class ResolveIncidentPayload(BaseModel):
    resolver_id: Optional[int] = None
    resolver_name: Optional[str] = None
    resolver: Optional[str] = None

@app.post("/api/v1/incidents/{incident_id}/resolve")
def resolve_incident_endpoint(incident_id: int, request: Request, payload: ResolveIncidentPayload = Body(default=ResolveIncidentPayload())):
    try:
        # Ưu tiên lấy người xử lý từ Bearer Token (Điểm 1A, 2, 5)
        authed_user = _extract_bearer_user(request)
        effective_resolver_id = authed_user["id"] if authed_user else (payload.resolver_id if payload else None)
        if effective_resolver_id is None:
            return JSONResponse(
                status_code=401,
                content={"error": "Yêu cầu đăng nhập hoặc cung cấp resolver_id hợp lệ để xác nhận xử lý sự cố."},
            )

        resolved_at = datetime.datetime.now().astimezone().isoformat()
        resolve_incident(incident_id, effective_resolver_id, None, resolved_at)
        return {
            "status": "success",
            "message": f"Đã đánh dấu sự cố {incident_id} là đã xử lý.",
            "resolved_at": resolved_at,
            "resolved_by_id": effective_resolver_id,
        }
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


INCIDENTS_UPLOAD_DIR = os.path.join(os.path.dirname(__file__), "uploads", "incidents")
os.makedirs(INCIDENTS_UPLOAD_DIR, exist_ok=True)

@app.post("/api/v1/incidents/{incident_id}/photo")
def upload_incident_photo_endpoint(incident_id: int, image: UploadFile = File(...)):
    try:
        import shutil
        inc = get_incident(incident_id)
        if not inc:
            return JSONResponse(status_code=404, content={"error": f"Không tìm thấy sự cố {incident_id}"})
        
        ext = os.path.splitext(image.filename or "image.jpg")[1] or ".jpg"
        clean_ext = ext if ext.lower() in [".jpg", ".jpeg", ".png", ".webp"] else ".jpg"
        saved_filename = f"incident_{incident_id}_{int(datetime.datetime.now().timestamp())}{clean_ext}"
        saved_path = os.path.join(INCIDENTS_UPLOAD_DIR, saved_filename)
        
        with open(saved_path, "wb") as buffer:
            shutil.copyfileobj(image.file, buffer)
            
        relative_url = f"/api/v1/incidents/photo/{saved_filename}"
        update_incident_photo(incident_id, relative_url)
        return {"status": "success", "image_url": relative_url, "message": "Đã lưu ảnh sự cố thành công."}
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})

@app.get("/api/v1/incidents/photo/{filename}")
def get_incident_photo_endpoint(filename: str):
    file_path = os.path.join(INCIDENTS_UPLOAD_DIR, filename)
    if os.path.exists(file_path):
        return FileResponse(file_path)
    return JSONResponse(status_code=404, content={"error": "Ảnh sự cố không tồn tại"})


@app.delete("/api/v1/incidents/resolved/clear")
def clear_resolved_incidents_endpoint(request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        from database import clear_resolved_incidents
        count = clear_resolved_incidents()
        logging.getLogger("uvicorn.error").info(
            "Employee %s cleared %s resolved incidents", request.state.cinesight_user["id"], count,
        )
        return {"status": "success", "message": f"Đã xóa toàn bộ {count} sự cố đã khắc phục.", "count": count}
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@app.delete("/api/v1/incidents/{incident_id}")
def remove_incident_endpoint(incident_id: int, request: Request):
    auth_err = _require_auth_error(request, require_manager=True)
    if auth_err:
        return auth_err
    try:
        from database import delete_incident
        success = delete_incident(incident_id)
        if not success:
            return JSONResponse(status_code=404, content={"error": f"Không tìm thấy sự cố {incident_id}"})
        logging.getLogger("uvicorn.error").info(
            "Employee %s deleted incident %s", request.state.cinesight_user["id"], incident_id,
        )
        return {"status": "success", "message": f"Đã xóa sự cố {incident_id} thành công."}
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})



# ---------------------------------------------------------------------------
# Bộ lập lịch quét AI T-3 và T+25, kèm chế độ mô phỏng
# + Virtual CCTV Video Feed (Phương án A — Xử lý hoàn toàn trên Server, bảo mật 100%)
# ---------------------------------------------------------------------------
import asyncio
import contextvars
import glob
import math
import threading
import time
from io import BytesIO

SCHEDULED_SCAN_MILESTONES = {-3: "AUTO_T_MINUS_3", 25: "AUTO_T_PLUS_25"}
SCHEDULED_SCAN_TOLERANCE = datetime.timedelta(seconds=30)

SCHEDULER_STATE = {
    "enabled": True,
    "interval_seconds": 30,
    "milestones_minutes": list(SCHEDULED_SCAN_MILESTONES),
    "last_check_at": None,
    "last_simulated_clock": None,
    "last_triggered": None,
}

MANUAL_SCAN_COOLDOWN_SECONDS = max(1, int(os.environ.get("CINESIGHT_SCAN_COOLDOWN", "10")))
USER_GLOBAL_SCAN_COOLDOWN_SECONDS = max(1, int(os.environ.get("CINESIGHT_USER_SCAN_COOLDOWN", "5")))
_ROOM_MANUAL_SCAN_LAST_AT: dict[str, float] = {}
_USER_MANUAL_SCAN_LAST_AT: dict[int, float] = {}
_ROOM_SCAN_LOCK = threading.Lock()
_AI_INFERENCE_LOCK = threading.Lock()
_CURRENT_SCAN_ACTOR: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "cinesight_current_scan_actor",
    default=None,
)
_VIDEO_EXTENSIONS = (".mp4", ".avi", ".mkv", ".mov")

# Các khoảng thời gian (giây) ĐANG CHIẾU PHIM TỐI ĐÈN & KHÁN GIẢ NGỒI ỔN ĐỊNH cho video Virtual CCTV.
# Loại bỏ hoàn toàn các đoạn bật đèn sáng, khách đứng dậy ra về, dọn rạp và lúc khách suất mới đang đi vào.
# - cam.mp4 (Rạp 1, 01:07:24):
#     * 00:00:00 -> 00:15:00 (0s..900s): Suất 1 đang chiếu phim tối đèn, khán giả ngồi ổn định
#     * 00:15:00 -> 00:48:40 (BỎ): cuối phim tăng sáng, bật đèn, khách đi ra, phòng trống và lúc vào suất mới
#     * 00:48:40 -> 01:07:20 (2920s..4040s): Suất 2 đang chiếu phim tối đèn, khán giả ngồi ổn định
# - room3_cctv_30min.mp4 (Rạp 3, 30:52): toàn bộ 00:00:15 -> 00:30:40 đều tối đèn, ổn định 53-58 khách.
VIRTUAL_CCTV_ACTIVE_SEGMENTS: dict[str, list[tuple[float, float]]] = {
    "cam.mp4": [(0.0, 900.0), (2920.0, 4040.0)],
    "room1_cctv.mp4": [(0.0, 900.0), (2920.0, 4040.0)],
    "room3_cctv_30min.mp4": [(15.0, 1840.0)],
}


def _select_active_video_timestamp(video_path: str, duration_sec: float, now_epoch: Optional[float] = None) -> float:
    """Chọn mốc thời gian theo Cách 1 (đồng hồ thời gian thực) nhưng CHỈ nằm trong các đoạn đang chiếu phim tối đèn."""
    if duration_sec <= 2.0:
        return 0.0
    now_t = time.time() if now_epoch is None else float(now_epoch)
    fname = os.path.basename(video_path).lower()
    raw_segments = VIRTUAL_CCTV_ACTIVE_SEGMENTS.get(fname)

    valid_segments: list[tuple[float, float]] = []
    if raw_segments:
        max_safe = max(0.0, duration_sec - 1.5)
        for s_start, s_end in raw_segments:
            a = max(0.0, min(float(s_start), max_safe))
            b = max(0.0, min(float(s_end), max_safe))
            if b - a >= 1.0:
                valid_segments.append((a, b))

    if not valid_segments:
        safe_span = max(1.0, duration_sec - 1.5)
        return now_t % safe_span

    total_active = sum(b - a for a, b in valid_segments)
    pos = now_t % total_active
    acc = 0.0
    for a, b in valid_segments:
        span = b - a
        if pos < acc + span:
            return a + (pos - acc)
        acc += span
    return valid_segments[0][0]


def _format_video_timestamp(seconds: Optional[float]) -> Optional[str]:
    if seconds is None:
        return None
    total = max(0, int(round(seconds)))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _is_stream_url(val: str) -> bool:
    low = (val or "").strip().lower()
    return low.startswith(("rtsp://", "rtsps://", "http://", "https://"))


def _is_video_path(val: str) -> bool:
    return (val or "").strip().lower().endswith(_VIDEO_EXTENSIONS)


def _find_virtual_cctv_video(clean_room: str, base_dir: str) -> Optional[str]:
    """Ánh xạ phòng chiếu tới video CCTV mẫu trên server:
    - room3 (132 ghế): ưu tiên room3_cctv_30min.mp4 / room3*.mp4
    - room1, room2, room4 (136 ghế): ưu tiên room1_cctv.mp4 / room1*.mp4 / video khác (không phải room3)
    """
    videos_dir = os.path.join(base_dir, "test_videos")
    if not os.path.isdir(videos_dir):
        return None

    all_videos = sorted(
        os.path.join(videos_dir, fname)
        for fname in os.listdir(videos_dir)
        if os.path.isfile(os.path.join(videos_dir, fname)) and _is_video_path(fname)
    )
    if not all_videos:
        return None

    if clean_room == "room3":
        preferred = [
            os.path.join(videos_dir, "room3_cctv_30min.mp4"),
            os.path.join(videos_dir, "room3_cctv.mp4"),
        ]
        for p in preferred:
            if os.path.isfile(p):
                return p
        for p in all_videos:
            if os.path.basename(p).lower().startswith("room3"):
                return p
        return None

    # room1, room2, room4 (và các phòng 136 ghế khác) dùng chung nguồn camera Rạp 1
    preferred_r1 = [
        os.path.join(videos_dir, "room1_cctv.mp4"),
        os.path.join(videos_dir, "cam.mp4"),
        os.path.join(videos_dir, f"{clean_room}_cctv.mp4"),
    ]
    for p in preferred_r1:
        if os.path.isfile(p):
            return p
    for p in all_videos:
        if os.path.basename(p).lower().startswith(("room1", clean_room)):
            return p
    for p in all_videos:
        if not os.path.basename(p).lower().startswith("room3"):
            return p
    return None


def _collect_room1_active_movie_frames(base_dir: str) -> list[tuple[float, str]]:
    """Dự phòng khi chưa chép room1_cctv.mp4: đọc chuỗi 163 frame gốc của cam_edited
    theo đúng trục thời gian (chỉ lấy 2 đoạn đang chiếu phim: <=265s hoặc >=425s)."""
    pattern = os.path.join(base_dir, "datasets", "head_v2", "images", "*", "room1_cam_edited_*s.jpg")
    parsed: list[tuple[float, str]] = []
    for path in glob.glob(pattern):
        m = re.search(r"_(\d+)s\.jpg$", os.path.basename(path), re.IGNORECASE)
        if not m:
            continue
        sec = float(int(m.group(1)))
        # Loại trừ đoạn bật đèn ra/vào giữa 2 suất (270s..420s)
        if sec <= 265.0 or sec >= 425.0:
            parsed.append((sec, path))
    parsed.sort(key=lambda item: item[0])
    return parsed


def _resolve_room_camera_source(room_id: str) -> dict:
    """Xác định nguồn camera cấp server cho phòng chiếu theo thứ tự ưu tiên:
    1. Biến môi trường CINESIGHT_CAMERA_<ROOM> (RTSP thật hoặc đường dẫn video/ảnh)
    2. Cột rooms.camera_source trong CSDL (RTSP thật hoặc đường dẫn video/ảnh)
    3. Biến môi trường CINESIGHT_SNAPSHOT_<ROOM> (ghi đè snapshot kiểm thử)
    4. Video Virtual CCTV trong ai_service/test_videos/ (room1/2/4 -> video Rạp 1; room3 -> video Rạp 3)
    5. Chuỗi khung hình theo trục thời gian của Rạp 1 (dự phòng khi chưa chép room1_cctv.mp4)
    6. Ảnh hiệu chuẩn phòng chiếu (fallback cuối cùng)
    """
    clean_room = str(room_id).replace("seats_config_", "").strip().lower()
    base_dir = os.path.dirname(__file__)

    def _classify_configured_source(raw_val: str) -> Optional[dict]:
        val = (raw_val or "").strip()
        if not val:
            return None
        if _is_stream_url(val):
            return {"kind": "live_stream", "source": val}
        candidates_abs = [
            val,
            os.path.join(base_dir, val),
            os.path.join(base_dir, "test_videos", val),
        ]
        for path in candidates_abs:
            if os.path.isfile(path):
                if _is_video_path(path):
                    return {"kind": "video_file", "source": path}
                return {"kind": "static_image", "source": path}
        return None

    # 1. Env CINESIGHT_CAMERA_<ROOM>
    env_cam = _classify_configured_source(os.environ.get(f"CINESIGHT_CAMERA_{clean_room.upper()}", ""))
    if env_cam:
        return env_cam

    # 2. Database rooms.camera_source
    try:
        room_rec = get_room_by_id(clean_room)
        if room_rec and room_rec.get("camera_source"):
            db_cam = _classify_configured_source(str(room_rec["camera_source"]))
            if db_cam:
                return db_cam
    except Exception:
        pass

    # 3. Env override CINESIGHT_SNAPSHOT_<ROOM>
    env_snap = _classify_configured_source(os.environ.get(f"CINESIGHT_SNAPSHOT_{clean_room.upper()}", ""))
    if env_snap:
        return env_snap

    # 4. Virtual CCTV video trong test_videos/
    video_path = _find_virtual_cctv_video(clean_room, base_dir)
    if video_path:
        return {"kind": "video_file", "source": video_path}

    # 5. Chuỗi frame gốc theo thời gian cho room1 / room2 / room4
    if clean_room != "room3":
        seq = _collect_room1_active_movie_frames(base_dir)
        if seq:
            return {"kind": "frame_sequence", "frames": seq, "step_sec": 3.5}

    # 6. Ảnh tĩnh dự phòng của đúng phòng
    fallback = os.path.join(base_dir, "calibration_images", f"{clean_room}.jpg")
    if os.path.isfile(fallback):
        return {"kind": "static_image", "source": fallback}

    return {"kind": "none", "source": None}


def _resolve_room_camera_snapshot(room_id: str) -> Optional[str]:
    """Hàm tương thích ngược trả về đường dẫn tệp đại diện nguồn camera của phòng chiếu."""
    src = _resolve_room_camera_source(room_id)
    if src["kind"] in ("video_file", "static_image", "live_stream"):
        return src["source"]
    if src["kind"] == "frame_sequence" and src.get("frames"):
        return src["frames"][0][1]
    return None


def _capture_room_frame(room_id: str) -> tuple[Optional[bytes], dict]:
    """Trích xuất đúng 1 khung hình trực tiếp trên RAM server theo Cách 1 (đồng hồ thời gian thực).
    Tuyệt đối không gửi hoặc lưu ảnh CCTV lên thiết bị nhân viên.
    """
    src = _resolve_room_camera_source(room_id)
    kind = src.get("kind")

    if kind == "live_stream":
        url = src["source"]
        cap = cv2.VideoCapture(url)
        try:
            if not cap.isOpened():
                return None, {"error": f"Không thể kết nối luồng camera trực tiếp cho phòng {room_id}."}
            ret, frame = cap.read()
            if not ret or frame is None:
                return None, {"error": f"Không đọc được khung hình từ luồng camera phòng {room_id}."}
            ok, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            if not ok:
                return None, {"error": "Không thể nén khung hình camera JPEG."}
            return encoded.tobytes(), {
                "camera_mode": "LIVE_RTSP",
                "source_file": "live_stream",
                "video_timestamp_sec": None,
                "video_timestamp_label": "LIVE",
                "video_duration_sec": None,
            }
        finally:
            cap.release()

    if kind == "video_file":
        video_path = src["source"]
        cap = cv2.VideoCapture(video_path)
        try:
            if not cap.isOpened():
                return None, {"error": f"Không thể mở video Virtual CCTV: {os.path.basename(video_path)}"}
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
            if fps <= 0.0:
                fps = 25.0
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            duration_sec = (total_frames / fps) if total_frames > 0 else 0.0

            # Cách 1: Giả lập luồng camera phát liên tục theo đồng hồ thời gian thực
            # và CHỈ trích xuất trong các khoảng tối đèn đang chiếu phim (loại đoạn bật đèn / khách ra về)
            target_sec = _select_active_video_timestamp(video_path, duration_sec)

            cap.set(cv2.CAP_PROP_POS_MSEC, target_sec * 1000.0)
            ret, frame = cap.read()
            if not ret or frame is None:
                # Fallback seek theo số thứ tự frame nếu codec kén POS_MSEC
                target_frame = min(max(0, int(target_sec * fps)), max(0, total_frames - 2))
                cap.set(cv2.CAP_PROP_POS_FRAMES, target_frame)
                ret, frame = cap.read()
            if not ret or frame is None:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ret, frame = cap.read()
                target_sec = 0.0
            if not ret or frame is None:
                return None, {"error": f"Không thể đọc khung hình từ video {os.path.basename(video_path)}."}

            ok, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            if not ok:
                return None, {"error": "Không thể nén khung hình JPEG từ video camera."}
            return encoded.tobytes(), {
                "camera_mode": "VIRTUAL_CCTV_VIDEO",
                "source_file": os.path.basename(video_path),
                "video_timestamp_sec": round(target_sec, 1),
                "video_timestamp_label": _format_video_timestamp(target_sec),
                "video_duration_sec": round(duration_sec, 1),
            }
        finally:
            cap.release()

    if kind == "frame_sequence":
        frames = src["frames"]
        step_sec = float(src.get("step_sec", 3.5))
        idx = int(time.time() / step_sec) % len(frames)
        frame_sec, frame_path = frames[idx]
        with open(frame_path, "rb") as f:
            img_bytes = f.read()
        return img_bytes, {
            "camera_mode": "VIRTUAL_CCTV_SEQUENCE",
            "source_file": os.path.basename(frame_path),
            "video_timestamp_sec": round(frame_sec, 1),
            "video_timestamp_label": _format_video_timestamp(frame_sec),
            "video_duration_sec": round(len(frames) * step_sec, 1),
        }

    if kind == "static_image":
        img_path = src["source"]
        with open(img_path, "rb") as f:
            img_bytes = f.read()
        return img_bytes, {
            "camera_mode": "STATIC_FALLBACK",
            "source_file": os.path.basename(img_path),
            "video_timestamp_sec": None,
            "video_timestamp_label": None,
            "video_duration_sec": None,
        }

    return None, {"error": f"Không tìm thấy nguồn camera hoặc video mẫu cho phòng {room_id}."}


def _get_room_scan_cooldown_remaining(clean_room: str) -> int:
    with _ROOM_SCAN_LOCK:
        last_at = _ROOM_MANUAL_SCAN_LAST_AT.get(clean_room)
        if last_at is None:
            return 0
        rem = MANUAL_SCAN_COOLDOWN_SECONDS - (time.monotonic() - last_at)
        return max(0, math.ceil(rem)) if rem > 0 else 0


def _get_user_scan_cooldown_remaining(user_id: Optional[int]) -> int:
    if user_id is None:
        return 0
    with _ROOM_SCAN_LOCK:
        last_at = _USER_MANUAL_SCAN_LAST_AT.get(int(user_id))
        if last_at is None:
            return 0
        rem = USER_GLOBAL_SCAN_COOLDOWN_SECONDS - (time.monotonic() - last_at)
        return max(0, math.ceil(rem)) if rem > 0 else 0


def _has_milestone_already_run(room_id: str, show_id: str, scan_id: UUID) -> bool:
    from database import _connect, _normalize_room_id
    clean_room = _normalize_room_id(room_id)
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT 1 FROM ai_inference_logs WHERE room_id=? AND show_id=? AND scan_id=? LIMIT 1",
            (clean_room, str(show_id).strip(), str(scan_id)),
        ).fetchone()
        return bool(row)
    finally:
        conn.close()


async def _run_auto_snapshot_for_showtime(
    room_id: str, show_id: str, trigger_source: str, simulated_clock_iso: str = None, scan_id: UUID = None,
) -> dict:
    img_bytes, cam_meta = await asyncio.to_thread(_capture_room_frame, room_id)
    if not img_bytes:
        return {"status": "error", "error": cam_meta.get("error") or f"Không thể trích xuất khung hình camera cho phòng {room_id}."}
    upload_name = str(cam_meta.get("source_file") or f"{room_id}_frame.jpg")
    if not upload_name.lower().endswith((".jpg", ".jpeg", ".png")):
        upload_name = f"{room_id}_cctv_frame.jpg"
    upload = UploadFile(filename=upload_name, file=BytesIO(img_bytes))
    res = await analyze_cinema_room(
        image=upload,
        room_id=room_id,
        show_id=show_id,
        trigger_source=trigger_source,
        request=None,
        scan_id=scan_id,
    )
    if isinstance(res, JSONResponse):
        return {"status": "error", "http_status": res.status_code, **json.loads(res.body.decode("utf-8"))}
    res["camera_capture"] = cam_meta
    res["scheduler_simulation"] = {
        "trigger_source": trigger_source,
        "simulated_clock": simulated_clock_iso,
        "snapshot_file": cam_meta.get("source_file"),
        "camera_mode": cam_meta.get("camera_mode"),
        "video_timestamp_label": cam_meta.get("video_timestamp_label"),
    }
    SCHEDULER_STATE["last_triggered"] = {
        "room_id": room_id,
        "show_id": show_id,
        "trigger_source": trigger_source,
        "simulated_clock": simulated_clock_iso,
        "triggered_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    return res


async def check_and_run_scheduled_scans(now_dt: Optional[datetime.datetime] = None) -> list:
    """Quét theo giờ bắt đầu của từng suất, kể cả khi mốc quét qua ngày."""
    from database import _connect
    ref_now = now_dt or datetime.datetime.now(TZ_VN)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=TZ_VN)
    else:
        ref_now = ref_now.astimezone(TZ_VN)
    SCHEDULER_STATE["last_check_at"] = ref_now.isoformat(timespec="seconds")

    earliest_start = ref_now - datetime.timedelta(minutes=max(SCHEDULED_SCAN_MILESTONES)) - SCHEDULED_SCAN_TOLERANCE
    latest_start = ref_now - datetime.timedelta(minutes=min(SCHEDULED_SCAN_MILESTONES)) + SCHEDULED_SCAN_TOLERANCE
    next_date = latest_start.date() + datetime.timedelta(days=1)
    conn = _connect()
    try:
        shows = conn.execute(
            """
            SELECT room_id, show_id, start_at, end_at FROM showtimes
            WHERE status='scheduled' AND show_id >= ? AND show_id < ?
            """,
            (earliest_start.date().isoformat(), next_date.isoformat()),
        ).fetchall()
    finally:
        conn.close()

    triggered_results = []
    for room_id, show_id, start_at, end_at in shows:
        try:
            start_dt = datetime.datetime.fromisoformat(start_at or show_id)
            end_dt = datetime.datetime.fromisoformat(end_at)
            if start_dt.tzinfo is None:
                start_dt = start_dt.replace(tzinfo=TZ_VN)
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=TZ_VN)
        except (TypeError, ValueError):
            continue

        for offset, source_label in SCHEDULED_SCAN_MILESTONES.items():
            scan_at = start_dt + datetime.timedelta(minutes=offset)
            if max(scan_at, ref_now) >= end_dt or abs(ref_now - scan_at) > SCHEDULED_SCAN_TOLERANCE:
                continue
            scan_id = uuid5(NAMESPACE_URL, f"cinesight:{room_id}:{show_id}:{source_label}")
            if _has_milestone_already_run(room_id, show_id, scan_id):
                continue
            out = await _run_auto_snapshot_for_showtime(
                room_id=room_id,
                show_id=show_id,
                trigger_source=source_label,
                simulated_clock_iso=ref_now.isoformat(timespec="seconds"),
                scan_id=scan_id,
            )
            triggered_results.append(out)
    return triggered_results


async def _scheduler_daemon_loop():
    while True:
        try:
            if SCHEDULER_STATE.get("enabled", True) and model is not None:
                await check_and_run_scheduled_scans()
            from database import cleanup_resolved_incidents
            cleanup_resolved_incidents(hours=1.0)
        except Exception as e:
            print(f"[SCHEDULER] Lỗi kiểm tra lịch tự động: {e}")
        await asyncio.sleep(SCHEDULER_STATE.get("interval_seconds", 30))


@app.on_event("startup")
async def _start_camera_scheduler():
    try:
        from scheduler import DEFAULT_CONFIG, TZ_VN, run_for_day
        from movies_repo import get_connection
        today_vn = datetime.datetime.now(TZ_VN).date()
        conn_sched = get_connection()
        try:
            for offset_d in range(0, 7):
                run_for_day(conn_sched, today_vn + datetime.timedelta(days=offset_d), DEFAULT_CONFIG, write=True)
        finally:
            conn_sched.close()
    except Exception as e:
        print(f"[SCHEDULER] Khởi tạo lịch chiếu tự động: {e}")
    asyncio.create_task(_scheduler_daemon_loop())


class ScheduledScanPayload(BaseModel):
    room_id: str
    show_id: str
    offset_minutes: int = -3


@app.post("/api/v1/scheduler/trigger_pre_show")
async def trigger_scheduled_scan_endpoint(payload: ScheduledScanPayload, request: Request = None):
    """Mô phỏng mốc quét T-3 hoặc T+25 cho suất chiếu được chọn."""
    auth_err = _analyze_auth_error(request)
    if auth_err:
        return auth_err
    trigger_source = SCHEDULED_SCAN_MILESTONES.get(payload.offset_minutes)
    if trigger_source is None:
        return JSONResponse(status_code=400, content={"error": "Chỉ hỗ trợ mốc quét T−3 và T+25 phút."})

    if model is None:
        return JSONResponse(status_code=503, content={"error": "Mô hình AI (YOLO) chưa sẵn sàng."})

    clean_room = str(payload.room_id).replace("seats_config_", "").strip()
    clean_show = str(payload.show_id).strip()
    if not showtime_exists(clean_room, clean_show):
        return JSONResponse(
            status_code=404,
            content={"error": f"Suất chiếu '{clean_show}' tại phòng '{clean_room}' không tồn tại trong lịch chiếu."},
        )

    try:
        show_start_dt = datetime.datetime.fromisoformat(clean_show)
        if show_start_dt.tzinfo is None:
            show_start_dt = show_start_dt.replace(tzinfo=TZ_VN)
        sim_dt = show_start_dt.astimezone(TZ_VN) + datetime.timedelta(minutes=payload.offset_minutes)
        sim_iso = sim_dt.isoformat(timespec="seconds")
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "Mã suất chiếu không có giờ bắt đầu hợp lệ."})

    SCHEDULER_STATE["last_simulated_clock"] = sim_iso
    result = await _run_auto_snapshot_for_showtime(
        room_id=clean_room,
        show_id=clean_show,
        trigger_source=trigger_source,
        simulated_clock_iso=sim_iso,
    )
    if result.get("status") == "error":
        return JSONResponse(status_code=result.pop("http_status", 404), content=result)
    return result


class RoomScanNowPayload(BaseModel):
    show_id: str
    detect_phone_usage: bool = False
    scan_id: Optional[UUID] = None


@app.get("/api/v1/rooms/{room_id}/scan_status")
def get_room_scan_status_endpoint(room_id: str, request: Request = None):
    """Kiểm tra trạng thái nguồn camera ảo và thời gian chờ cooldown còn lại của phòng chiếu & nhân viên."""
    user = _extract_bearer_user(request)
    if not user:
        return JSONResponse(
            status_code=401,
            content={"error": "Yêu cầu đăng nhập (thiếu hoặc hết hạn Bearer Token)."},
        )
    clean_room = str(room_id).replace("seats_config_", "").strip().lower()
    src = _resolve_room_camera_source(clean_room)
    source_name = None
    if src.get("kind") == "live_stream":
        source_name = "live_stream"
    elif src.get("kind") in ("video_file", "static_image") and src.get("source"):
        source_name = os.path.basename(str(src["source"]))
    elif src.get("kind") == "frame_sequence":
        source_name = f"room1_cam_edited ({len(src.get('frames') or [])} frames)"

    room_rem = _get_room_scan_cooldown_remaining(clean_room)
    user_rem = _get_user_scan_cooldown_remaining(user.get("id"))
    return {
        "status": "success",
        "room_id": clean_room,
        "camera_kind": src.get("kind"),
        "source_file": source_name,
        "cooldown_seconds": MANUAL_SCAN_COOLDOWN_SECONDS,
        "global_cooldown_seconds": USER_GLOBAL_SCAN_COOLDOWN_SECONDS,
        "cooldown_remaining_seconds": room_rem,
        "user_cooldown_remaining_seconds": user_rem,
        "effective_cooldown_remaining_seconds": max(room_rem, user_rem),
    }


@app.post("/api/v1/rooms/{room_id}/scan_now")
async def trigger_room_scan_now_endpoint(room_id: str, payload: RoomScanNowPayload, request: Request = None):
    """Kích hoạt quét AI trực tiếp từ ứng dụng nhân viên (Phương án A — Server-side Virtual CCTV).
    - Yêu cầu Bearer Token hợp lệ (nhân viên soát vé hoặc quản lý).
    - Server tự cắt 1 khung hình từ luồng camera / video CCTV của phòng ngay trên RAM (KHÔNG truyền ảnh về điện thoại).
    - Áp dụng cooldown 2 lớp chống spam: 10s/phòng + 5s toàn cục/nhân viên (trả HTTP 429 kèm retry_after_seconds).
    - Lưu nguồn kích hoạt STAFF_MOBILE_MANUAL + thông tin nhân viên để hiển thị 'Kết quả của bạn' trên mục Cảnh báo.
    """
    user = _extract_bearer_user(request)
    if not user:
        return JSONResponse(
            status_code=401,
            content={"error": "Yêu cầu đăng nhập (thiếu hoặc hết hạn Bearer Token)."},
        )

    if model is None:
        return JSONResponse(
            status_code=503,
            content={"error": "Mô hình AI (YOLO) chưa sẵn sàng. Không thể quét lúc này."},
        )

    clean_room = str(room_id).replace("seats_config_", "").strip().lower()
    clean_show = str(payload.show_id or "").strip()
    if not clean_show or not showtime_exists(clean_room, clean_show):
        return JSONResponse(
            status_code=404,
            content={"error": f"Suất chiếu '{clean_show}' tại phòng '{clean_room}' không tồn tại trong lịch chiếu."},
        )

    user_id = int(user["id"]) if user.get("id") is not None else None
    user_display = user.get("name") or user.get("username")
    if payload.scan_id is not None:
        digest = _scan_request_digest("STAFF_MOBILE_MANUAL", payload.detect_phone_usage, user_id)
        try:
            prior = get_recorded_scan(clean_room, clean_show, str(payload.scan_id), digest)
        except ValueError as error:
            return JSONResponse(status_code=409, content={"error": str(error)})
        if prior is not None:
            return prior

    # Kiểm tra & đặt chỗ cooldown 2 lớp nguyên tử (thread-safe): 10s theo phòng & 5s toàn cục theo nhân viên
    now_mono = time.monotonic()
    with _ROOM_SCAN_LOCK:
        prev_room_at = _ROOM_MANUAL_SCAN_LAST_AT.get(clean_room)
        if prev_room_at is not None:
            elapsed_room = now_mono - prev_room_at
            if elapsed_room < MANUAL_SCAN_COOLDOWN_SECONDS:
                retry_after = max(1, math.ceil(MANUAL_SCAN_COOLDOWN_SECONDS - elapsed_room))
                return JSONResponse(
                    status_code=429,
                    content={
                        "status": "cooldown",
                        "cooldown_scope": "room",
                        "error": f"Phòng này vừa được quét AI. Vui lòng chờ {retry_after} giây nữa.",
                        "retry_after_seconds": retry_after,
                        "cooldown_seconds": MANUAL_SCAN_COOLDOWN_SECONDS,
                        "global_cooldown_seconds": USER_GLOBAL_SCAN_COOLDOWN_SECONDS,
                    },
                )
        if user_id is not None:
            prev_user_at = _USER_MANUAL_SCAN_LAST_AT.get(user_id)
            if prev_user_at is not None:
                elapsed_user = now_mono - prev_user_at
                if elapsed_user < USER_GLOBAL_SCAN_COOLDOWN_SECONDS:
                    retry_after = max(1, math.ceil(USER_GLOBAL_SCAN_COOLDOWN_SECONDS - elapsed_user))
                    return JSONResponse(
                        status_code=429,
                        content={
                            "status": "cooldown",
                            "cooldown_scope": "user",
                            "error": f"Bạn vừa quét AI ở phòng khác. Vui lòng chờ {retry_after} giây nữa để tránh quá tải máy chủ.",
                            "retry_after_seconds": retry_after,
                            "cooldown_seconds": MANUAL_SCAN_COOLDOWN_SECONDS,
                            "global_cooldown_seconds": USER_GLOBAL_SCAN_COOLDOWN_SECONDS,
                        },
                    )
        _ROOM_MANUAL_SCAN_LAST_AT[clean_room] = now_mono
        if user_id is not None:
            _USER_MANUAL_SCAN_LAST_AT[user_id] = now_mono

    def _rollback_reservation():
        with _ROOM_SCAN_LOCK:
            if _ROOM_MANUAL_SCAN_LAST_AT.get(clean_room) == now_mono:
                _ROOM_MANUAL_SCAN_LAST_AT.pop(clean_room, None)
            if user_id is not None and _USER_MANUAL_SCAN_LAST_AT.get(user_id) == now_mono:
                _USER_MANUAL_SCAN_LAST_AT.pop(user_id, None)

    try:
        img_bytes, cam_meta = await asyncio.to_thread(_capture_room_frame, clean_room)
        if not img_bytes:
            _rollback_reservation()
            return JSONResponse(
                status_code=503,
                content={"error": cam_meta.get("error") or f"Không lấy được khung hình camera cho phòng '{clean_room}'."},
            )

        upload_name = str(cam_meta.get("source_file") or f"{clean_room}_cctv.jpg")
        if not upload_name.lower().endswith((".jpg", ".jpeg", ".png")):
            upload_name = f"{clean_room}_cctv_frame.jpg"
        upload = UploadFile(filename=upload_name, file=BytesIO(img_bytes))

        actor_token = _CURRENT_SCAN_ACTOR.set({"id": user_id, "name": user_display})
        try:
            res = await analyze_cinema_room(
                image=upload,
                room_id=clean_room,
                show_id=clean_show,
                trigger_source="STAFF_MOBILE_MANUAL",
                request=None,
                detect_phone_usage=payload.detect_phone_usage,
                scan_id=payload.scan_id,
            )
        finally:
            _CURRENT_SCAN_ACTOR.reset(actor_token)

        if isinstance(res, JSONResponse):
            if res.status_code >= 400:
                _rollback_reservation()
            return res

        # Cập nhật mốc hoàn tất để đếm ngược trọn vẹn sau khi phiên AI vừa chạy xong
        done_mono = time.monotonic()
        with _ROOM_SCAN_LOCK:
            _ROOM_MANUAL_SCAN_LAST_AT[clean_room] = done_mono
            if user_id is not None:
                _USER_MANUAL_SCAN_LAST_AT[user_id] = done_mono

        res["camera_capture"] = cam_meta
        res["cooldown_seconds"] = MANUAL_SCAN_COOLDOWN_SECONDS
        res["global_cooldown_seconds"] = USER_GLOBAL_SCAN_COOLDOWN_SECONDS
        res["next_scan_available_in"] = MANUAL_SCAN_COOLDOWN_SECONDS
        res["scanned_by"] = user_display
        res["scanned_by_id"] = user_id
        return res
    except Exception as e:
        _rollback_reservation()
        return JSONResponse(status_code=500, content={"error": f"Lỗi khi quét AI phòng chiếu: {e}"})


@app.get("/api/v1/scheduler/status")
def get_scheduler_status_endpoint():
    from database import get_inference_logs
    return {
        "status": "success",
        "scheduler": SCHEDULER_STATE,
        "recent_logs": get_inference_logs(limit=10),
    }

print("[INFO] Đang tải mô hình YOLO...")
try:
    default_model_path = os.path.join(os.path.dirname(__file__), "models", "best_head_v2.pt")
    model_path = os.environ.get("CINESIGHT_MODEL", default_model_path)
    MODEL_CONF = float(os.environ.get("CINESIGHT_CONF", "0.20"))
    MODEL_IMGSZ = int(os.environ.get("CINESIGHT_IMGSZ", "800"))
    MODEL_FLIP_WBF = os.environ.get("CINESIGHT_FLIP_WBF", "1").strip() not in ("0", "false", "False")
    model = YOLO(model_path)
    print(f"[OK] Tải mô hình thành công: {model_path} (conf={MODEL_CONF}, imgsz={MODEL_IMGSZ}, flip_wbf={MODEL_FLIP_WBF})")
except Exception as e:
    print(f"[LỖI] Không thể tải mô hình YOLO: {e}")
    model = None
    MODEL_CONF = 0.20
    MODEL_IMGSZ = 800
    MODEL_FLIP_WBF = True

try:
    default_verifier_path = os.path.join(os.path.dirname(__file__), "models", "head_vs_bag_verifier_v3.pt")
    if not os.path.isfile(default_verifier_path):
        default_verifier_path = os.path.join(os.path.dirname(__file__), "models", "head_vs_bag_verifier.pt")
    verifier_path = os.environ.get("CINESIGHT_VERIFIER_MODEL", default_verifier_path)
    verifier_prob_thr = float(os.environ.get("CINESIGHT_VERIFIER_THRESH", "0.215"))
    verifier_bypass = float(os.environ.get("CINESIGHT_VERIFIER_BYPASS", "0.71"))
    bag_verifier = HeadVsBagVerifier(
        weights_path=verifier_path,
        prob_thresh=verifier_prob_thr,
        high_conf_bypass=verifier_bypass,
    )
except Exception as e:
    print(f"[CẢNH BÁO] Không khởi tạo được HeadVsBagVerifier: {e}")
    bag_verifier = None


# ---------------------------------------------------------------------------
# Phục vụ tải trực tiếp file cài đặt Android (.apk) mới nhất
# ---------------------------------------------------------------------------
MOBILE_APK_PATH = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        "..",
        "mobile_app",
        "build",
        "app",
        "outputs",
        "flutter-apk",
        "app-release.apk",
    )
)


@app.get("/CineSight.apk", include_in_schema=False)
@app.get("/download-apk", include_in_schema=False)
def download_latest_apk():
    root_apk_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "CineSight.apk"))
    apk_target = MOBILE_APK_PATH if os.path.isfile(MOBILE_APK_PATH) else (
        root_apk_path if os.path.isfile(root_apk_path) else None
    )
    if apk_target:
        return FileResponse(
            apk_target,
            media_type="application/vnd.android.package-archive",
            filename="CineSight-v2.5.1.apk",
            headers=NO_CACHE_HTML_HEADERS,
        )
    return JSONResponse(
        status_code=404,
        content={"error": "Chưa tìm thấy bản build app-release.apk trên máy chủ."},
    )


# ---------------------------------------------------------------------------
# Phục vụ Flutter Mobile Web App (dành cho iOS / Safari / PWA)
# ---------------------------------------------------------------------------
MOBILE_WEB_BUILD_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', 'mobile_app', 'build', 'web')
)
if os.path.exists(MOBILE_WEB_BUILD_DIR):
    from fastapi.responses import RedirectResponse

    from starlette.exceptions import HTTPException

    class SinglePageApplication(StaticFiles):
        async def get_response(self, path: str, scope):
            try:
                return await super().get_response(path, scope)
            except HTTPException as e:
                if e.status_code == 404:
                    return await super().get_response('index.html', scope)
                raise e

    @app.get('/app', include_in_schema=False)
    def redirect_mobile_web():
        return RedirectResponse(url='/app/')

    app.mount(
        '/app',
        SinglePageApplication(directory=MOBILE_WEB_BUILD_DIR, html=True),
        name='cinesight_mobile_web',
    )


@app.get('/calibrator-124', include_in_schema=False)
def serve_seat_calibrator_124():
    tool_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), '..', 'tools', 'seat_calibrator_rooms_124.html')
    )
    if os.path.isfile(tool_path):
        return FileResponse(tool_path, media_type='text/html', headers=NO_CACHE_HTML_HEADERS)
    return JSONResponse(status_code=404, content={'error': 'Seat calibrator tool not found'})


@app.get('/qr-generator', include_in_schema=False)
def serve_qr_generator():
    tool_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), '..', 'tools', 'qr_generator.html')
    )
    if os.path.isfile(tool_path):
        return FileResponse(tool_path, media_type='text/html', headers=NO_CACHE_HTML_HEADERS)
    return JSONResponse(status_code=404, content={'error': 'QR generator tool not found'})


# ---------------------------------------------------------------------------
# Vấn đề 5: FastAPI phục vụ luôn bản build Web Admin (1 cổng duy nhất).
# Đặt SAU toàn bộ route /api/v1/... và /app để route API và Mobile luôn được ưu tiên.
# ---------------------------------------------------------------------------
if os.path.isdir(os.path.join(WEB_ADMIN_DIST, 'assets')):
    app.mount('/assets', StaticFiles(directory=os.path.join(WEB_ADMIN_DIST, 'assets')), name='admin-assets')

    @app.get('/{full_path:path}', include_in_schema=False)
    def serve_web_admin(full_path: str):
        if full_path.startswith('api/') or full_path in ('docs', 'openapi.json', 'redoc'):
            return JSONResponse(status_code=404, content={'error': 'Not found'})
        if full_path == 'app' or full_path.startswith('app/'):
            if os.path.exists(MOBILE_WEB_BUILD_DIR):
                sub_path = full_path[4:] if full_path.startswith('app/') else ''
                candidate_mobile = os.path.abspath(os.path.join(MOBILE_WEB_BUILD_DIR, sub_path))
                if sub_path and candidate_mobile.startswith(MOBILE_WEB_BUILD_DIR + os.sep) and os.path.isfile(candidate_mobile):
                    return FileResponse(candidate_mobile)
                return FileResponse(os.path.join(MOBILE_WEB_BUILD_DIR, 'index.html'), headers=NO_CACHE_HTML_HEADERS)
            return JSONResponse(status_code=404, content={'error': 'Mobile web build not found'})
        candidate = os.path.abspath(os.path.join(WEB_ADMIN_DIST, full_path))
        if full_path and candidate.startswith(WEB_ADMIN_DIST + os.sep) and os.path.isfile(candidate):
            if candidate.lower().endswith('.html'):
                return FileResponse(candidate, headers=NO_CACHE_HTML_HEADERS)
            return FileResponse(candidate)
        return FileResponse(os.path.join(WEB_ADMIN_DIST, 'index.html'), headers=NO_CACHE_HTML_HEADERS)
