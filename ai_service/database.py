import sqlite3
import os
import json
import datetime
from contextlib import closing
from security import hash_password, verify_password, verify_ticket_qr_signature
from seat_mapper import get_seat_tier, normalize_seat, suggest_seat_change, vip_seat_change_compat

DB_PATH = os.environ.get("CINESIGHT_DB_PATH") or os.path.join(os.path.dirname(__file__), "cinesight.db")

_TZ_VN = datetime.timezone(datetime.timedelta(hours=7))

# Phải khớp với SHIFTS trong main.py (code: ca_sang, ca_chieu, ca_toi, ca_dem)
SHIFT_LABELS = {
    "ca_sang": "Ca sáng",
    "ca_chieu": "Ca chiều",
    "ca_toi": "Ca tối",
    "ca_dem": "Ca đêm",
}


def get_dynamic_shift(
    role: str = None,
    now: datetime.datetime = None,
    assigned_shift: str = None,
) -> tuple[str, str]:
    """Tính toán ca làm việc động dựa trên thời điểm đăng nhập/thao tác (Giờ Việt Nam UTC+7),
    kèm biên độ đệm ±30 phút (chuẩn bị đầu ca 07:00-07:30 và bàn giao cuối ca 23:00-23:30)
    và nối liền 100% khung giờ Quản lý (xóa khoảng trống 16:00-16:30):
    - Nhân viên (Soát vé / Staff):
        + 07:30 - 13:00 (đệm vào ca từ 07:00): Ca sáng (07:30 - 13:00) [ca_sang]
        + 13:00 - 16:00: Ca chiều (13:00 - 16:00) [ca_chieu]
        + 16:00 - 23:00 (đệm bàn giao đến 23:30): Ca tối (16:00 - 23:00) [ca_toi]
        + 23:30 - 07:00: Ca đêm (23:00 - 07:30) [ca_dem]
    - Quản lý (Manager / Admin):
        + 07:30 - 16:00 (đệm vào ca từ 07:00): Ca sáng (07:30 - 16:00) [ca_sang]
        + 16:00 - 24:00: Ca tối (16:00 - 24:00) [ca_toi]
        + 00:00 - 07:00: Ca đêm (00:00 - 07:30) [ca_dem]
    Nếu nhân viên có ca phân công (`assigned_shift`) và giờ hiện tại nằm trong khung giờ
    ca đó ±30 phút thì ưu tiên giữ nguyên ca được phân công.
    """
    if now is None:
        now = datetime.datetime.now(_TZ_VN)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=_TZ_VN)
    else:
        now = now.astimezone(_TZ_VN)

    minute_of_day = now.hour * 60 + now.minute
    is_manager = str(role or "").strip().lower() in ("quản lý", "quan ly", "manager", "admin")
    assigned = str(assigned_shift or "").strip().lower()

    if is_manager:
        if assigned == "ca_sang" and 420 <= minute_of_day <= 990:
            return "ca_sang", "Ca sáng (07:30 - 16:00)"
        if assigned == "ca_toi" and (930 <= minute_of_day < 1440 or minute_of_day <= 30):
            return "ca_toi", "Ca tối (16:00 - 24:00)"
        if 420 <= minute_of_day < 960:
            return "ca_sang", "Ca sáng (07:30 - 16:00)"
        elif 960 <= minute_of_day < 1440:
            return "ca_toi", "Ca tối (16:00 - 24:00)"
        else:
            return "ca_dem", "Ca đêm (00:00 - 07:30)"
    else:
        if assigned == "ca_sang" and 420 <= minute_of_day <= 810:
            return "ca_sang", "Ca sáng (07:30 - 13:00)"
        if assigned == "ca_chieu" and 750 <= minute_of_day <= 990:
            return "ca_chieu", "Ca chiều (13:00 - 16:00)"
        if assigned == "ca_toi" and 930 <= minute_of_day <= 1410:
            return "ca_toi", "Ca tối (16:00 - 23:00)"
        if 420 <= minute_of_day < 780:
            return "ca_sang", "Ca sáng (07:30 - 13:00)"
        elif 780 <= minute_of_day < 960:
            return "ca_chieu", "Ca chiều (13:00 - 16:00)"
        elif 960 <= minute_of_day <= 1410:
            return "ca_toi", "Ca tối (16:00 - 23:00)"
        else:
            return "ca_dem", "Ca đêm (23:00 - 07:30)"



def _connect():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _normalize_room_id(room_id: str) -> str:
    if not room_id:
        return None
    cleaned = str(room_id).replace("seats_config_", "").strip()
    return cleaned if cleaned else None


def showtime_exists(room_id: str, show_id: str) -> bool:
    """Kiểm tra (room_id, show_id) có thực sự tồn tại trong bảng showtimes (status='scheduled') hay không."""
    clean_room = _normalize_room_id(room_id)
    if not clean_room or not show_id:
        return False
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT 1 FROM showtimes WHERE room_id = ? AND show_id = ? AND status = 'scheduled'",
            (clean_room, str(show_id).strip()),
        ).fetchone()
        return bool(row)
    finally:
        conn.close()


def _require_showtime_exists(cursor, room_id: str, show_id: str) -> str:
    """Điểm 4A: Từ chối mọi thao tác tạo vé / cảnh báo / log AI cho suất chiếu không có trong lịch."""
    clean_room = _normalize_room_id(room_id)
    if not clean_room or not show_id:
        raise ValueError("Thiếu mã phòng chiếu (room_id) hoặc mã suất chiếu (show_id).")
    row = cursor.execute(
        "SELECT 1 FROM showtimes WHERE room_id = ? AND show_id = ? AND status = 'scheduled'",
        (clean_room, str(show_id).strip()),
    ).fetchone()
    if not row:
        raise ValueError(
            f"Suất chiếu '{show_id}' tại phòng '{clean_room}' không tồn tại trong lịch chiếu."
        )
    return clean_room


def init_db():
    conn = _connect()
    try:
        _run_init_db(conn)
    finally:
        conn.close()


def _run_init_db(conn):
    cursor = conn.cursor()
    cursor.execute("BEGIN IMMEDIATE")
    now_iso = datetime.datetime.now(_TZ_VN).isoformat(timespec="seconds")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS rooms (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            total_seats INTEGER NOT NULL DEFAULT 136,
            screen_type TEXT NOT NULL DEFAULT '2D Standard',
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        )
    """)
    room_cols = [row[1] for row in cursor.execute("PRAGMA table_info(rooms)").fetchall()]
    if "status" not in room_cols:
        cursor.execute("ALTER TABLE rooms ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
    if "sound_system" not in room_cols:
        cursor.execute("ALTER TABLE rooms ADD COLUMN sound_system TEXT NOT NULL DEFAULT 'Dolby Digital 7.1'")
    if "description" not in room_cols:
        cursor.execute("ALTER TABLE rooms ADD COLUMN description TEXT DEFAULT ''")
    if "camera_source" not in room_cols:
        cursor.execute("ALTER TABLE rooms ADD COLUMN camera_source TEXT DEFAULT ''")
    if "updated_at" not in room_cols:
        cursor.execute("ALTER TABLE rooms ADD COLUMN updated_at TEXT NULL")

    for idx in range(1, 5):
        seats_cnt = 132 if idx == 3 else 136
        cursor.execute(
            "INSERT OR IGNORE INTO rooms (id, name, total_seats, screen_type, is_active, status, sound_system, created_at) VALUES (?, ?, ?, '2D Standard', 1, 'active', 'Dolby Digital 7.1', ?)",
            (f"room{idx}", f"Phòng chiếu số {idx}", seats_cnt, now_iso),
        )
    cursor.execute("UPDATE rooms SET status = 'active' WHERE status IS NULL OR status = ''")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS room_seats (
            room_id TEXT NOT NULL,
            seat_id TEXT NOT NULL,
            row_label TEXT NOT NULL,
            seat_number INTEGER NOT NULL,
            col_index INTEGER NOT NULL DEFAULT 0,
            seat_tier TEXT NOT NULL DEFAULT 'STANDARD',
            status TEXT NOT NULL DEFAULT 'active',
            note TEXT DEFAULT '',
            updated_at TEXT NULL,
            PRIMARY KEY (room_id, seat_id),
            FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_room_seats_room ON room_seats(room_id)")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS movies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL CHECK(source IN ('manual', 'tmdb')),
            tmdb_id INTEGER UNIQUE NULL,
            title_vi TEXT NOT NULL,
            title_original TEXT NOT NULL,
            release_date TEXT NOT NULL,
            release_date_source TEXT NOT NULL CHECK(release_date_source IN ('vn_release_dates', 'list_field', 'manual')),
            runtime_min INTEGER NOT NULL,
            poster_path TEXT NULL,
            backdrop_path TEXT NULL,
            popularity REAL DEFAULT 0.0,
            title_override TEXT NULL,
            runtime_override INTEGER NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            fetched_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    movie_cols = [row[1] for row in cursor.execute("PRAGMA table_info(movies)").fetchall()]
    if "genres" not in movie_cols:
        cursor.execute("ALTER TABLE movies ADD COLUMN genres TEXT DEFAULT ''")
    if "age_rating" not in movie_cols:
        cursor.execute("ALTER TABLE movies ADD COLUMN age_rating TEXT DEFAULT 'P'")
    if "format_type" not in movie_cols:
        cursor.execute("ALTER TABLE movies ADD COLUMN format_type TEXT DEFAULT '2D Phụ đề'")
    if "overview" not in movie_cols:
        cursor.execute("ALTER TABLE movies ADD COLUMN overview TEXT DEFAULT ''")
    if "vote_average" not in movie_cols:
        cursor.execute("ALTER TABLE movies ADD COLUMN vote_average REAL DEFAULT 0.0")
    if "original_language" not in movie_cols:
        cursor.execute("ALTER TABLE movies ADD COLUMN original_language TEXT DEFAULT ''")
    if "end_date" not in movie_cols:
        cursor.execute("ALTER TABLE movies ADD COLUMN end_date TEXT NULL")
    if "priority_tier" not in movie_cols:
        cursor.execute("ALTER TABLE movies ADD COLUMN priority_tier TEXT DEFAULT 'standard'")
    if "notes" not in movie_cols:
        cursor.execute("ALTER TABLE movies ADD COLUMN notes TEXT DEFAULT ''")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS showtimes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_id TEXT NOT NULL,
            movie_id INTEGER NOT NULL,
            show_id TEXT NOT NULL,
            start_at TEXT NOT NULL,
            end_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'scheduled' CHECK(status IN ('scheduled', 'cancelled')),
            created_at TEXT NOT NULL,
            FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE,
            FOREIGN KEY (movie_id) REFERENCES movies(id) ON DELETE RESTRICT,
            UNIQUE (room_id, show_id)
        )
    """)
    show_cols = [row[1] for row in cursor.execute("PRAGMA table_info(showtimes)").fetchall()]
    if "format_type" not in show_cols:
        cursor.execute("ALTER TABLE showtimes ADD COLUMN format_type TEXT NULL")
    if "scheduling_source" not in show_cols:
        cursor.execute("ALTER TABLE showtimes ADD COLUMN scheduling_source TEXT DEFAULT 'auto'")
    if "edit_reason" not in show_cols:
        cursor.execute("ALTER TABLE showtimes ADD COLUMN edit_reason TEXT NULL")
    if "updated_at" not in show_cols:
        cursor.execute("ALTER TABLE showtimes ADD COLUMN updated_at TEXT NULL")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS tickets (
            room_id TEXT NOT NULL,
            show_id TEXT NOT NULL,
            ticket_id TEXT NOT NULL,
            seat_id TEXT NOT NULL,
            seat_tier TEXT DEFAULT 'STANDARD',
            signature TEXT NULL,
            device_id TEXT NULL,
            scanned_by_id INTEGER NULL,
            scanned_at TEXT NULL,
            source TEXT DEFAULT 'QR_SCAN',
            PRIMARY KEY (room_id, show_id, ticket_id),
            FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE,
            FOREIGN KEY (room_id, show_id) REFERENCES showtimes(room_id, show_id) ON DELETE CASCADE
        )
    """)
    ticket_cols = [row[1] for row in cursor.execute("PRAGMA table_info(tickets)").fetchall()]
    if "seat_tier" not in ticket_cols:
        cursor.execute("ALTER TABLE tickets ADD COLUMN seat_tier TEXT DEFAULT 'STANDARD'")
    if "signature" not in ticket_cols:
        cursor.execute("ALTER TABLE tickets ADD COLUMN signature TEXT NULL")
    if "device_id" not in ticket_cols:
        cursor.execute("ALTER TABLE tickets ADD COLUMN device_id TEXT NULL")
    if "scanned_by_id" not in ticket_cols:
        cursor.execute("ALTER TABLE tickets ADD COLUMN scanned_by_id INTEGER NULL")
    if "scanned_at" not in ticket_cols:
        cursor.execute("ALTER TABLE tickets ADD COLUMN scanned_at TEXT NULL")
    if "source" not in ticket_cols:
        cursor.execute("ALTER TABLE tickets ADD COLUMN source TEXT DEFAULT 'QR_SCAN'")
    if not cursor.execute("SELECT 1 FROM sqlite_master WHERE name='uq_ticket_show_seat'").fetchone():
        seats_seen = set()
        corrections = []
        for room, show, ticket, raw_seat in cursor.execute(
            "SELECT room_id, show_id, ticket_id, seat_id FROM tickets"
        ).fetchall():
            seat = normalize_seat(raw_seat)
            identity = (room, show, seat)
            if identity in seats_seen:
                raise ValueError("Tồn tại nhiều vé cho một ghế trong cùng suất. Cần đối chiếu dữ liệu trước khi thêm ràng buộc.")
            seats_seen.add(identity)
            if seat != raw_seat:
                corrections.append((seat, room, show, ticket))
        cursor.executemany(
            "UPDATE tickets SET seat_id=? WHERE room_id=? AND show_id=? AND ticket_id=?",
            corrections,
        )
        cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_ticket_show_seat ON tickets(room_id, show_id, seat_id)"
        )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_id TEXT NOT NULL,
            show_id TEXT NOT NULL,
            alert_type TEXT NOT NULL,
            seat_id TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            resolved BOOLEAN DEFAULT 0,
            resolution TEXT NULL,
            resolved_by_id INTEGER NULL,
            resolved_at TEXT NULL,
            detail TEXT NULL,
            FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE,
            FOREIGN KEY (room_id, show_id) REFERENCES showtimes(room_id, show_id) ON DELETE CASCADE
        )
    """)
    alert_cols = [row[1] for row in cursor.execute("PRAGMA table_info(alerts)").fetchall()]
    if "resolution" not in alert_cols:
        cursor.execute("ALTER TABLE alerts ADD COLUMN resolution TEXT NULL")
    if "resolved_by_id" not in alert_cols:
        cursor.execute("ALTER TABLE alerts ADD COLUMN resolved_by_id INTEGER NULL")
    if "resolved_at" not in alert_cols:
        cursor.execute("ALTER TABLE alerts ADD COLUMN resolved_at TEXT NULL")
    if "detail" not in alert_cols:
        cursor.execute("ALTER TABLE alerts ADD COLUMN detail TEXT NULL")
    if "trigger_source" not in alert_cols:
        cursor.execute("ALTER TABLE alerts ADD COLUMN trigger_source TEXT NULL")
    if "triggered_by_id" not in alert_cols:
        cursor.execute("ALTER TABLE alerts ADD COLUMN triggered_by_id INTEGER NULL")
    if "triggered_by_name" not in alert_cols:
        cursor.execute("ALTER TABLE alerts ADD COLUMN triggered_by_name TEXT NULL")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS configs (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS employees (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE,
            password TEXT,
            name TEXT,
            role TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            shift TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            last_seen_at TEXT
        )
    """)

    cursor.execute("PRAGMA table_info(employees)")
    columns = [row[1] for row in cursor.fetchall()]
    if 'shift' not in columns:
        cursor.execute("ALTER TABLE employees ADD COLUMN shift TEXT NULL")
    # Vấn đề 6: Ngưng hoạt động mềm (soft-deactivate) và dấu vết hoạt động gần nhất
    if 'is_active' not in columns:
        cursor.execute("ALTER TABLE employees ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1")
    if 'last_seen_at' not in columns:
        cursor.execute("ALTER TABLE employees ADD COLUMN last_seen_at TEXT NULL")

    # Làm sạch mã ca cũ không hợp lệ (ví dụ 'morning' -> NULL)
    cursor.execute(
        "UPDATE employees SET shift = NULL WHERE shift IS NOT NULL AND shift NOT IN ('ca_sang', 'ca_chieu', 'ca_toi', 'ca_dem')"
    )

    # Điểm 3: Không đặt mật khẩu chữ thường cứng trong mã nguồn.
    # Chỉ khởi tạo admin từ biến môi trường CINESIGHT_ADMIN_PASSWORD nếu CSDL hoàn toàn trống.
    init_admin_pw = os.environ.get("CINESIGHT_ADMIN_PASSWORD", "").strip()
    if init_admin_pw:
        cursor.execute(
            """
            INSERT OR IGNORE INTO employees (id, username, password, name, role, created_at, shift)
            VALUES (1, 'admin', ?, 'Quản trị viên', 'Quản lý', ?, NULL)
            """,
            (hash_password(init_admin_pw), now_iso),
        )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS incidents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT NOT NULL,
            severity TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT,
            room_id TEXT NULL,
            show_id TEXT NULL,
            seat_ids TEXT,
            reporter_id INTEGER NULL,
            reporter_shift TEXT NULL,
            created_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open', 'resolved')),
            resolved_by_id INTEGER NULL,
            resolved_at TEXT NULL,
            FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE SET NULL,
            FOREIGN KEY (reporter_id) REFERENCES employees(id) ON DELETE SET NULL,
            FOREIGN KEY (resolved_by_id) REFERENCES employees(id) ON DELETE SET NULL
        )
    """)
    inc_cols = [row[1] for row in cursor.execute("PRAGMA table_info(incidents)").fetchall()]
    if "reporter_shift" not in inc_cols:
        cursor.execute("ALTER TABLE incidents ADD COLUMN reporter_shift TEXT NULL")
    if "image_path" not in inc_cols:
        cursor.execute("ALTER TABLE incidents ADD COLUMN image_path TEXT NULL")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ai_inference_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_id TEXT NOT NULL,
            show_id TEXT NOT NULL,
            captured_at TEXT NOT NULL,
            image_width INTEGER NOT NULL,
            image_height INTEGER NOT NULL,
            total_seats INTEGER NOT NULL,
            booked_tickets_count INTEGER NOT NULL,
            detected_heads_count INTEGER NOT NULL,
            mapped_seats_count INTEGER NOT NULL,
            illegal_count INTEGER NOT NULL,
            missing_count INTEGER NOT NULL,
            over_capacity BOOLEAN NOT NULL DEFAULT 0,
            inference_time_ms REAL NOT NULL,
            yolo_time_ms REAL NULL,
            mapping_time_ms REAL NULL,
            trigger_source TEXT NOT NULL DEFAULT 'MANUAL',
            FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE,
            FOREIGN KEY (room_id, show_id) REFERENCES showtimes(room_id, show_id) ON DELETE CASCADE
        )
    """)
    log_cols = [row[1] for row in cursor.execute("PRAGMA table_info(ai_inference_logs)").fetchall()]
    if "yolo_time_ms" not in log_cols:
        cursor.execute("ALTER TABLE ai_inference_logs ADD COLUMN yolo_time_ms REAL NULL")
    if "mapping_time_ms" not in log_cols:
        cursor.execute("ALTER TABLE ai_inference_logs ADD COLUMN mapping_time_ms REAL NULL")
    if "trigger_source" not in log_cols:
        cursor.execute("ALTER TABLE ai_inference_logs ADD COLUMN trigger_source TEXT NOT NULL DEFAULT 'MANUAL'")
    if "scan_id" not in log_cols:
        cursor.execute("ALTER TABLE ai_inference_logs ADD COLUMN scan_id TEXT")
    if "request_digest" not in log_cols:
        cursor.execute("ALTER TABLE ai_inference_logs ADD COLUMN request_digest TEXT")
    if "response_json" not in log_cols:
        cursor.execute("ALTER TABLE ai_inference_logs ADD COLUMN response_json TEXT")
    cursor.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_inference_scan ON ai_inference_logs(room_id, show_id, scan_id)"
    )
    if not cursor.execute("SELECT 1 FROM sqlite_master WHERE name='uq_open_alert_seat'").fetchone():
        cursor.execute(
            """
            WITH ranked AS (
                SELECT id, ROW_NUMBER() OVER (
                    PARTITION BY room_id, show_id, alert_type, COALESCE(seat_id, '')
                    ORDER BY timestamp DESC, id DESC
                ) AS position
                FROM alerts WHERE resolved=0
            )
            UPDATE alerts
            SET resolved=1, resolution='duplicate_consolidated', resolved_at=?
            WHERE id IN (SELECT id FROM ranked WHERE position > 1)
            """,
            (now_iso,),
        )
        cursor.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS uq_open_alert_seat
            ON alerts(room_id, show_id, alert_type, COALESCE(seat_id, '')) WHERE resolved=0
            """
        )

    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_ai_logs_room_show ON ai_inference_logs(room_id, show_id)"
    )

    # Insert default config if not exists
    cursor.execute("INSERT OR IGNORE INTO configs (key, value) VALUES ('capacity_threshold', '0')")
    _seed_room_seats_if_empty(cursor, now_iso)
    conn.commit()

def save_tickets(
    room_id: str,
    show_id: str,
    tickets: list,
    scanned_by_id: int = None,
    device_id: str = None,
    require_signature: bool = True,
) -> dict:
    """Lưu danh sách vé đã soát (Tập A) kèm kiểm tra:
    - Chữ ký số Ed25519 (`sig`) chống vé giả mạo.
    - Xung đột quét trùng ghế/vé từ nhiều thiết bị khi Offline đồng bộ lên (Lỗi 1.2).
    """
    now_iso = datetime.datetime.now(_TZ_VN).isoformat(timespec="seconds")
    conn = _connect()
    conn.row_factory = sqlite3.Row
    saved_count = 0
    conflicts = []
    forged_tickets = []
    try:
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        clean_room = _require_showtime_exists(cursor, room_id, show_id)
        clean_show = str(show_id).strip()
        for t in (tickets or []):
            t_id = str(t.get("ticket") or "").strip()
            s_id = normalize_seat(t.get("seat") or "")
            if not t_id or not s_id:
                continue
            s_tier = get_seat_tier(s_id, clean_room)
            sig = str(t.get("sig") or "").strip()
            t_dev = str(t.get("device_id") or device_id or "").strip() or None
            t_time = str(t.get("scanned_at") or now_iso).strip()

            # Xác thực chữ ký nếu có cung cấp sig hoặc bắt buộc require_signature.
            if sig or require_signature:
                if not verify_ticket_qr_signature(clean_room, clean_show, t_id, s_id, sig):
                    forged_info = {
                        "ticket": t_id,
                        "seat": s_id,
                        "device_id": t_dev,
                        "reason": "invalid_qr_signature",
                    }
                    forged_tickets.append(forged_info)
                    # Tạo cảnh báo vé giả mạo trên Dashboard SOC
                    cursor.execute(
                        "SELECT id FROM alerts WHERE room_id=? AND show_id=? AND seat_id=? AND alert_type='forged_ticket' AND resolved=0",
                        (clean_room, clean_show, s_id),
                    )
                    if not cursor.fetchone():
                        cursor.execute(
                            "INSERT INTO alerts (room_id, show_id, alert_type, seat_id, timestamp, detail) VALUES (?, ?, 'forged_ticket', ?, ?, ?)",
                            (clean_room, clean_show, s_id, now_iso, json.dumps(forged_info, ensure_ascii=False)),
                        )
                    continue

            # 2. Kiểm tra xung đột quét trùng (cùng ghế nhưng khác mã vé, hoặc cùng vé/ghế nhưng quét từ thiết bị khác)
            existing_rows = cursor.execute(
                "SELECT ticket_id, seat_id, device_id, scanned_by_id, source FROM tickets WHERE room_id=? AND show_id=? AND (seat_id=? OR ticket_id=?)",
                (clean_room, clean_show, s_id, t_id),
            ).fetchall()

            if not existing_rows:
                cursor.execute(
                    """
                    INSERT INTO tickets (room_id, show_id, ticket_id, seat_id, seat_tier, signature, device_id, scanned_by_id, scanned_at, source)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'QR_SCAN')
                    """,
                    (clean_room, clean_show, t_id, s_id, s_tier, sig or None, t_dev, scanned_by_id, t_time),
                )
                cursor.execute(
                    """
                    UPDATE alerts
                    SET resolved = 1, resolution = 'ticket_verified', resolved_by_id = ?, resolved_at = ?
                    WHERE room_id = ? AND show_id = ? AND seat_id = ? AND LOWER(alert_type) = 'illegal_occupant' AND resolved = 0
                    """,
                    (scanned_by_id, now_iso, clean_room, clean_show, s_id),
                )
                saved_count += 1
            else:
                ex = next((row for row in existing_rows if row["ticket_id"] == t_id), existing_rows[0])
                ex_ticket = ex["ticket_id"]
                ex_seat = ex["seat_id"]
                ex_dev = ex["device_id"]
                ex_source = ex["source"] or "QR_SCAN"

                # Nếu ghế được tạo tự động từ 'ticket_verified' trước đó và nay vé thật đồng bộ lên -> nâng cấp sang QR_SCAN
                if ex_source == "MANUAL_VERIFIED" and ex_seat == s_id:
                    cursor.execute(
                        """
                        UPDATE tickets
                        SET ticket_id=?, seat_tier=?, signature=?, device_id=?,
                            scanned_by_id=?, scanned_at=?, source='QR_SCAN'
                        WHERE room_id=? AND show_id=? AND ticket_id=?
                        """,
                        (t_id, s_tier, sig or None, t_dev, scanned_by_id, t_time, clean_room, clean_show, ex_ticket),
                    )
                    cursor.execute(
                        """
                        UPDATE alerts
                        SET resolved = 1, resolution = 'ticket_verified', resolved_by_id = ?, resolved_at = ?
                        WHERE room_id = ? AND show_id = ? AND seat_id = ? AND LOWER(alert_type) = 'illegal_occupant' AND resolved = 0
                        """,
                        (scanned_by_id, now_iso, clean_room, clean_show, s_id),
                    )
                    saved_count += 1
                    continue

                is_different_ticket_same_seat = (ex_seat == s_id and ex_ticket != t_id)
                is_different_seat_same_ticket = (ex_ticket == t_id and ex_seat != s_id)
                is_different_device_same_ticket = (
                    ex_ticket == t_id and ex_dev and t_dev and ex_dev != t_dev
                )

                if is_different_ticket_same_seat or is_different_seat_same_ticket or is_different_device_same_ticket:
                    conflict_info = {
                        "seat": s_id,
                        "ticket": t_id,
                        "existing_ticket": ex_ticket,
                        "device_id": t_dev,
                        "existing_device_id": ex_dev,
                        "reason": "different_ticket_same_seat"
                        if is_different_ticket_same_seat
                        else ("different_seat_same_ticket" if is_different_seat_same_ticket else "duplicate_scan_multi_device"),
                    }
                    conflicts.append(conflict_info)
                    cursor.execute(
                        "SELECT id FROM alerts WHERE room_id=? AND show_id=? AND seat_id=? AND alert_type='duplicate_scan' AND resolved=0",
                        (clean_room, clean_show, s_id),
                    )
                    if not cursor.fetchone():
                        cursor.execute(
                            "INSERT INTO alerts (room_id, show_id, alert_type, seat_id, timestamp, detail) VALUES (?, ?, 'duplicate_scan', ?, ?, ?)",
                            (clean_room, clean_show, s_id, now_iso, json.dumps(conflict_info, ensure_ascii=False)),
                        )
                # Ngược lại: cùng mã vé + cùng ghế + cùng thiết bị (idempotent retry) -> bỏ qua an toàn

        conn.commit()
        return {
            "saved_count": saved_count,
            "conflicts": conflicts,
            "forged_tickets": forged_tickets,
        }
    finally:
        conn.close()

def get_seats(room_id: str, show_id: str) -> set:
    clean_room = _normalize_room_id(room_id) or room_id
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT seat_id FROM tickets WHERE room_id = ? AND show_id = ?", (clean_room, show_id))
        rows = cursor.fetchall()
        return {row[0] for row in rows}
    finally:
        conn.close()


def get_tickets_list(room_id: str, show_id: str = None):
    clean_room = _normalize_room_id(room_id) or room_id
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        if show_id and show_id not in ("undefined", "null", ""):
            cursor.execute("SELECT * FROM tickets WHERE room_id = ? AND show_id = ?", (clean_room, show_id))
        else:
            cursor.execute("SELECT * FROM tickets WHERE room_id = ?", (clean_room,))
        rows = cursor.fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def clear_tickets(room_id: str = None, show_id: str = None):
    clean_room = _normalize_room_id(room_id)
    conn = _connect()
    try:
        cursor = conn.cursor()
        if clean_room and show_id and str(show_id) not in ('undefined', 'null', ''):
            cursor.execute('DELETE FROM tickets WHERE room_id = ? AND show_id = ?', (clean_room, show_id))
        elif clean_room and str(clean_room) not in ('undefined', 'null', ''):
            cursor.execute('DELETE FROM tickets WHERE room_id = ?', (clean_room,))
        else:
            cursor.execute('DELETE FROM tickets')
        conn.commit()
    finally:
        conn.close()


def clear_alerts(room_id: str = None, show_id: str = None):
    clean_room = _normalize_room_id(room_id)
    conn = _connect()
    try:
        cursor = conn.cursor()
        if clean_room and show_id and str(show_id) not in ('undefined', 'null', ''):
            cursor.execute('DELETE FROM alerts WHERE room_id = ? AND show_id = ?', (clean_room, show_id))
        elif clean_room and str(clean_room) not in ('undefined', 'null', ''):
            cursor.execute('DELETE FROM alerts WHERE room_id = ?', (clean_room,))
        else:
            cursor.execute('DELETE FROM alerts')
        conn.commit()
    finally:
        conn.close()

def _upsert_open_alerts(
    cursor, room_id, show_id, alert_type, seats, details_by_seat,
    trigger_source, triggered_by_id, triggered_by_name,
):
    now_iso = datetime.datetime.now(_TZ_VN).isoformat()
    for raw_seat in seats:
        seat = normalize_seat(raw_seat) if raw_seat is not None else None
        detail = (details_by_seat or {}).get(raw_seat)
        if detail is None and seat is not None:
            detail = {"seat_tier": get_seat_tier(seat, room_id)}
        if isinstance(detail, (dict, list)):
            detail = json.dumps(detail, ensure_ascii=False)
        elif detail is not None:
            detail = str(detail)
        cursor.execute(
            """
            INSERT INTO alerts (room_id, show_id, alert_type, seat_id, timestamp, detail,
                                trigger_source, triggered_by_id, triggered_by_name)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT DO UPDATE SET
                detail=COALESCE(excluded.detail, alerts.detail),
                timestamp=CASE WHEN excluded.trigger_source IS NOT NULL
                               THEN excluded.timestamp ELSE alerts.timestamp END,
                triggered_by_id=CASE WHEN excluded.trigger_source IS NOT NULL
                                     THEN excluded.triggered_by_id ELSE alerts.triggered_by_id END,
                triggered_by_name=CASE WHEN excluded.trigger_source IS NOT NULL
                                       THEN excluded.triggered_by_name ELSE alerts.triggered_by_name END,
                trigger_source=COALESCE(excluded.trigger_source, alerts.trigger_source)
            """,
            (room_id, show_id, alert_type, seat, now_iso, detail, trigger_source,
             triggered_by_id, triggered_by_name),
        )


def save_alerts(
    room_id: str,
    show_id: str,
    alert_type: str,
    seats: list,
    details_by_seat: dict = None,
    trigger_source: str = None,
    triggered_by_id: int = None,
    triggered_by_name: str = None,
):
    with closing(_connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.cursor()
        clean_room = _require_showtime_exists(cursor, room_id, show_id)
        _upsert_open_alerts(
            cursor, clean_room, str(show_id).strip(), alert_type, seats, details_by_seat,
            str(trigger_source).strip().upper() if trigger_source else None,
            triggered_by_id, str(triggered_by_name).strip() if triggered_by_name else None,
        )


def _refresh_showtime_alerts(
    cursor, room_id, show_id, alert_result, trigger_source, triggered_by_id, triggered_by_name,
):
    expected = {
        "illegal_occupant": set(alert_result.get("illegal_occupants") or []),
        "missing_guest": set(alert_result.get("missing_guests") or []),
        "over_capacity": {None} if alert_result.get("over_capacity") else set(),
    }
    if "phone_usage_seats" in alert_result:
        expected["suspected_phone_usage"] = set(alert_result.get("phone_usage_seats") or [])

    rows = cursor.execute(
        "SELECT id, alert_type, seat_id FROM alerts WHERE room_id=? AND show_id=? AND resolved=0",
        (room_id, show_id),
    ).fetchall()
    now_iso = datetime.datetime.now(_TZ_VN).isoformat(timespec="seconds")
    closing_rows = [
        (now_iso, alert_id) for alert_id, alert_type, seat_id in rows
        if alert_type in expected and seat_id not in expected[alert_type]
    ]
    cursor.executemany(
        """
        UPDATE alerts SET resolved=1, resolution='auto_resolved', resolved_at=?
        WHERE id=? AND resolved=0
        """,
        closing_rows,
    )
    for alert_type, seats in expected.items():
        _upsert_open_alerts(
            cursor, room_id, show_id, alert_type, sorted(seats, key=lambda seat: seat or ""),
            None, trigger_source, triggered_by_id, triggered_by_name,
        )
    return len(closing_rows)


def refresh_showtime_alerts(
    room_id: str,
    show_id: str,
    alert_result: dict,
    trigger_source: str = None,
    triggered_by_id: int = None,
    triggered_by_name: str = None,
) -> dict:
    with closing(_connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.cursor()
        clean_room = _require_showtime_exists(cursor, room_id, show_id)
        count = _refresh_showtime_alerts(
            cursor, clean_room, str(show_id).strip(), alert_result,
            str(trigger_source).strip().upper() if trigger_source else None,
            triggered_by_id, triggered_by_name,
        )
    return {"auto_resolved_count": count, "vip_seat_hopping": alert_result.get("vip_seat_hopping") or []}


def cleanup_finished_showtimes_alerts(cursor):
    """Đóng cảnh báo của suất đã kết thúc, giữ lượt quét thủ công từ Mobile hoặc Web trong 4 giờ."""
    now_dt = datetime.datetime.now(_TZ_VN)
    now_iso = now_dt.isoformat()
    manual_keep_cutoff = (now_dt - datetime.timedelta(hours=4)).isoformat()
    cursor.execute("""
        UPDATE alerts
        SET resolved = 1, resolution = 'showtime_finished', resolved_at = ?
        WHERE resolved = 0
          AND NOT (
              COALESCE(trigger_source, '') IN (?, ?)
              AND COALESCE(julianday(timestamp) >= julianday(?), 0)
          )
          AND EXISTS (
              SELECT 1 FROM showtimes s
              WHERE s.room_id = alerts.room_id
                AND s.show_id = alerts.show_id
                AND julianday(s.end_at) <= julianday(?)
          )
    """, (now_iso, "STAFF_MOBILE_MANUAL", "MANUAL_OVERRIDE", manual_keep_cutoff, now_iso))

def get_active_alerts(room_id: str = None):
    clean_room = _normalize_room_id(room_id)
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        cleanup_finished_showtimes_alerts(cursor)
        conn.commit()
        if clean_room:
            cursor.execute("SELECT * FROM alerts WHERE room_id=? AND resolved=0 ORDER BY timestamp DESC", (clean_room,))
        else:
            cursor.execute("SELECT * FROM alerts WHERE resolved=0 ORDER BY timestamp DESC")
        rows = cursor.fetchall()
    finally:
        conn.close()
    
    alerts_list = [dict(r) for r in rows]
    # Gắn thêm số liệu và gợi ý từ lượt quét cho từng cảnh báo.
    if alerts_list:
        try:
            grouped = get_grouped_active_alerts(room_id)
            meta_map = {(g["room_id"], g["show_id"]): g for g in grouped}
            for a in alerts_list:
                sid = a.get("seat_id")
                a["seat_tier"] = get_seat_tier(sid, a.get("room_id")) if sid else None
                parsed_detail = {}
                if a.get("detail"):
                    try:
                        parsed_detail = json.loads(a["detail"]) if isinstance(a["detail"], str) else dict(a["detail"])
                    except Exception:
                        parsed_detail = {}
                if not isinstance(parsed_detail, dict):
                    parsed_detail = {}
                a["detail_parsed"] = parsed_detail
                a["suspected_type"] = parsed_detail.get("suspected_type")
                a["hopping_from"] = parsed_detail.get("hopping_from")
                a["hopping_to"] = parsed_detail.get("hopping_to")
                a["hopping_message"] = parsed_detail.get("message")
                a["possible_new_seat"] = None

                g = meta_map.get((a.get("room_id"), a.get("show_id")))
                if g:
                    suggestion = g["seat_change_suggestion"]
                    if a["alert_type"] == "missing_guest" and suggestion and sid == suggestion["from_seat"]:
                        a["possible_new_seat"] = suggestion["to_seat"]
                    a["scanned_tickets_count"] = g["scanned_tickets_count"]
                    a["detected_people_count"] = g["detected_people_count"]
                    a["seat_alerts_count"] = g["seat_alerts_count"]
                    a["room_alert_count"] = g["seat_alerts_count"] if g["seat_alerts_count"] > 0 else g["total_alerts"]
                    a["over_capacity"] = g["over_capacity"]
                    a["room_illegal_seats"] = g["illegal_seats"]
                    a["room_missing_seats"] = g["missing_seats"]
                    a["all_alerted_seats"] = g["all_alerted_seats"]
                    a["vip_seat_hopping"] = g.get("vip_seat_hopping", [])
                    a["duplicate_scan_seats"] = g.get("duplicate_scan_seats", [])
                    a["forged_ticket_seats"] = g.get("forged_ticket_seats", [])
                    a["trigger_source"] = a.get("trigger_source") or g.get("trigger_source")
                    a["triggered_by_id"] = a.get("triggered_by_id") if a.get("triggered_by_id") is not None else g.get("triggered_by_id")
                    a["triggered_by_name"] = a.get("triggered_by_name") or g.get("triggered_by_name")
                else:
                    a["scanned_tickets_count"] = 0
                    a["detected_people_count"] = 0
                    a["seat_alerts_count"] = 1 if a.get("seat_id") else 0
                    a["room_alert_count"] = 1 if a.get("seat_id") else 0
                    a["over_capacity"] = a.get("alert_type") == "over_capacity"
                    a["room_illegal_seats"] = [a["seat_id"]] if a.get("seat_id") else []
                    a["room_missing_seats"] = []
                    a["all_alerted_seats"] = [a["seat_id"]] if a.get("seat_id") else []
                    a["vip_seat_hopping"] = []
                    a["duplicate_scan_seats"] = []
                    a["forged_ticket_seats"] = []
        except Exception:
            pass
    return alerts_list

def get_grouped_active_alerts(room_id: str = None) -> list:
    """Gom nhóm các cảnh báo đang mở (resolved = 0) theo từng Phòng & Suất chiếu.
    Mỗi nhóm cung cấp đầy đủ:
    1. scanned_tickets_count: Số vé đã quét của rạp này (Tập A)
    2. detected_people_count: Số người hiện có trong rạp (Camera AI đếm)
    3. all_alerted_seats: Danh sách các ghế được cảnh báo
    4. seat_change_suggestion: Gợi ý đổi ghế nếu lượt quét có đúng một cặp chênh lệch
    5. duplicate_scan_seats & forged_ticket_seats: Các ghế bị quét trùng đa thiết bị hoặc vé giả (Lỗi 1.1 & 1.2)
    """
    clean_room = _normalize_room_id(room_id)
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        cleanup_finished_showtimes_alerts(cursor)
        conn.commit()
        if clean_room:
            cursor.execute(
                "SELECT * FROM alerts WHERE room_id = ? AND resolved = 0 ORDER BY timestamp DESC",
                (clean_room,),
            )
        else:
            cursor.execute(
                "SELECT * FROM alerts WHERE resolved = 0 ORDER BY timestamp DESC"
            )
        rows = [dict(r) for r in cursor.fetchall()]

        groups = {}
        for r in rows:
            key = (r["room_id"], r["show_id"])
            if key not in groups:
                groups[key] = {
                    "room_id": r["room_id"],
                    "show_id": r["show_id"],
                    "latest_timestamp": r["timestamp"],
                    "trigger_source": r.get("trigger_source"),
                    "triggered_by_id": r.get("triggered_by_id"),
                    "triggered_by_name": r.get("triggered_by_name"),
                    "alert_ids": [],
                    "illegal_seats": [],
                    "missing_seats": [],
                    "duplicate_scan_seats": [],
                    "forged_ticket_seats": [],
                    "phone_usage_seats": [],
                    "over_capacity": False,
                    "raw_alerts": [],
                }
            g = groups[key]
            if not g.get("trigger_source") and r.get("trigger_source"):
                g["trigger_source"] = r.get("trigger_source")
            if g.get("triggered_by_id") is None and r.get("triggered_by_id") is not None:
                g["triggered_by_id"] = r.get("triggered_by_id")
            if not g.get("triggered_by_name") and r.get("triggered_by_name"):
                g["triggered_by_name"] = r.get("triggered_by_name")
            g["alert_ids"].append(r["id"])
            g["raw_alerts"].append(r)
            atype = r.get("alert_type")
            sid = r.get("seat_id")
            if atype == "illegal_occupant" and sid:
                if sid not in g["illegal_seats"]:
                    g["illegal_seats"].append(sid)
            elif atype == "missing_guest" and sid:
                if sid not in g["missing_seats"]:
                    g["missing_seats"].append(sid)
            elif atype == "duplicate_scan" and sid:
                if sid not in g["duplicate_scan_seats"]:
                    g["duplicate_scan_seats"].append(sid)
            elif atype == "forged_ticket" and sid:
                if sid not in g["forged_ticket_seats"]:
                    g["forged_ticket_seats"].append(sid)
            elif atype == "over_capacity":
                g["over_capacity"] = True
            elif atype == "suspected_phone_usage" and sid and sid not in g["phone_usage_seats"]:
                g["phone_usage_seats"].append(sid)

        result = []
        for (r_id, s_id), g in groups.items():
            # 1. Số vé đã quét của rạp này
            cursor.execute(
                "SELECT COUNT(*) FROM tickets WHERE room_id = ? AND show_id = ?",
                (r_id, s_id),
            )
            scanned_count = cursor.fetchone()[0]

            # 2. Số người hiện có trong rạp & nguồn kích hoạt mới nhất (từ log AI mới nhất của suất này)
            cursor.execute(
                """
                SELECT detected_heads_count, mapped_seats_count, trigger_source, missing_count, illegal_count
                FROM ai_inference_logs
                WHERE room_id = ? AND show_id = ?
                ORDER BY id DESC LIMIT 1
                """,
                (r_id, s_id),
            )
            log_row = cursor.fetchone()
            if log_row:
                detected_count = log_row[0] if log_row[0] is not None else log_row[1]
                if not g.get("trigger_source") and log_row[2]:
                    g["trigger_source"] = log_row[2]
            else:
                detected_count = max(0, scanned_count + len(g["illegal_seats"]) - len(g["missing_seats"]))

            g["illegal_seats"].sort()
            g["missing_seats"].sort()
            g["duplicate_scan_seats"].sort()
            g["forged_ticket_seats"].sort()
            g["phone_usage_seats"].sort()
            all_seats = list(dict.fromkeys(
                g["illegal_seats"] + g["missing_seats"] + g["duplicate_scan_seats"] + g["forged_ticket_seats"] + g["phone_usage_seats"]
            ))

            # Đóng cảnh báo lẻ không tạo ra một dự đoán mới từ lượt quét nhiều chênh lệch.
            suggestion = None
            if log_row and log_row[3] == log_row[4] == 1:
                suggestion = suggest_seat_change(g["missing_seats"], g["illegal_seats"])

            seat_alerts_count = len(all_seats)
            result.append({
                "room_id": r_id,
                "show_id": s_id,
                "latest_timestamp": g["latest_timestamp"],
                "trigger_source": g.get("trigger_source") or "AUTO",
                "triggered_by_id": g.get("triggered_by_id"),
                "triggered_by_name": g.get("triggered_by_name"),
                "scanned_tickets_count": scanned_count,
                "detected_people_count": detected_count,
                # Tách cờ tổng hợp over_capacity (seat_id=NULL) khỏi bộ đếm số ghế vi phạm thực tế
                "seat_alerts_count": seat_alerts_count,
                "total_alerts": seat_alerts_count if seat_alerts_count > 0 else len(g["alert_ids"]),
                "raw_alert_count": len(g["alert_ids"]),
                "alert_ids": g["alert_ids"],
                "illegal_seats": g["illegal_seats"],
                "missing_seats": g["missing_seats"],
                "duplicate_scan_seats": g["duplicate_scan_seats"],
                "forged_ticket_seats": g["forged_ticket_seats"],
                "phone_usage_seats": g["phone_usage_seats"],
                "seat_change_suggestion": suggestion,
                "vip_seat_hopping": vip_seat_change_compat(suggestion, r_id),
                "all_alerted_seats": all_seats,
                "over_capacity": g["over_capacity"],
            })

        return result
    finally:
        conn.close()

def resolve_room_alerts(
    room_id: str,
    show_id: str,
    resolution: str = "violation_handled",
    resolver_id: int = None,
) -> int:
    """Xử lý hàng loạt cảnh báo đang mở của một phòng & suất chiếu (UC06).
    Hỗ trợ 2 kết quả nghiệp vụ (Lỗi 3):
    - 'violation_handled': Đã nhắc nhở khách về đúng ghế / mời ra ngoài (chỉ đóng cảnh báo hiện tại).
    - 'ticket_verified': Xác nhận khách có vé hợp lệ bị sót quét -> bổ sung các ghế thuộc B \\ A
      vào Tập A (`tickets` với source='MANUAL_VERIFIED') để Mốc 2 và Mốc 3 không báo động giả lại.
    """
    clean_room = _normalize_room_id(room_id)
    clean_show = str(show_id).strip()
    clean_res = "ticket_verified" if str(resolution or "").strip().lower() == "ticket_verified" else "violation_handled"
    now_iso = datetime.datetime.now(_TZ_VN).isoformat(timespec="seconds")
    conn = _connect()
    try:
        cursor = conn.cursor()
        if clean_res == "ticket_verified":
            open_illegal = cursor.execute(
                "SELECT DISTINCT seat_id FROM alerts WHERE room_id = ? AND show_id = ? AND resolved = 0 AND alert_type = 'illegal_occupant' AND seat_id IS NOT NULL",
                (clean_room, clean_show),
            ).fetchall()
            for row in open_illegal:
                sid = normalize_seat(row[0])
                if sid:
                    cursor.execute(
                        """
                        INSERT OR IGNORE INTO tickets (room_id, show_id, ticket_id, seat_id, seat_tier, scanned_by_id, scanned_at, source)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 'MANUAL_VERIFIED')
                        """,
                        (clean_room, clean_show, f"VERIFIED-{sid}", sid, get_seat_tier(sid, clean_room), resolver_id, now_iso),
                    )
        cursor.execute(
            """
            UPDATE alerts
            SET resolved = 1, resolution = ?, resolved_by_id = ?, resolved_at = ?
            WHERE room_id = ? AND show_id = ? AND resolved = 0
              AND (? != 'ticket_verified' OR alert_type != 'suspected_phone_usage')
            """,
            (clean_res, resolver_id, now_iso, clean_room, clean_show, clean_res),
        )
        count = cursor.rowcount
        conn.commit()
        return count
    finally:
        conn.close()

def get_all_alerts(room_id: str = None, alert_type: str = None, status: str = None):
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        query = "SELECT * FROM alerts WHERE 1=1"
        params = []
        if room_id and str(room_id).lower() != "all":
            query += " AND room_id=?"
            params.append(_normalize_room_id(room_id))
        if alert_type and str(alert_type).lower() != "all":
            query += " AND alert_type=?"
            params.append(alert_type)
        if status:
            st_lower = str(status).lower()
            if st_lower == "active":
                query += " AND resolved=0"
            elif st_lower == "resolved":
                query += " AND resolved=1"
        query += " ORDER BY timestamp DESC"
        cursor.execute(query, tuple(params))
        rows = cursor.fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def resolve_alert(
    alert_id: int,
    resolution: str = "violation_handled",
    resolver_id: int = None,
    single_only: bool = False,
):
    """Xử lý cảnh báo đơn lẻ hoặc theo phòng (UC06) kèm 2 lựa chọn kết quả (Lỗi 3):
    - 'violation_handled': Đã xử lý vi phạm (mời khách về đúng ghế / ra ngoài).
    - 'ticket_verified': Xác nhận khách có vé hợp lệ bị sót quét -> bổ sung ghế vào Tập A (`tickets`).
    """
    clean_res = "ticket_verified" if str(resolution or "").strip().lower() == "ticket_verified" else "violation_handled"
    now_iso = datetime.datetime.now(_TZ_VN).isoformat(timespec="seconds")
    conn = _connect()
    try:
        cursor = conn.cursor()
        row = cursor.execute(
            "SELECT room_id, show_id, seat_id, alert_type FROM alerts WHERE id=?",
            (alert_id,),
        ).fetchone()
        if not row:
            return
        r_id, s_id, seat_id, a_type = row[0], row[1], row[2], row[3]

        if clean_res == "ticket_verified":
            if single_only or not (r_id and s_id):
                if seat_id and a_type == "illegal_occupant":
                    norm_s = normalize_seat(seat_id)
                    cursor.execute(
                        """
                        INSERT OR IGNORE INTO tickets (room_id, show_id, ticket_id, seat_id, seat_tier, scanned_by_id, scanned_at, source)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 'MANUAL_VERIFIED')
                        """,
                        (r_id, s_id, f"VERIFIED-{norm_s}", norm_s, get_seat_tier(norm_s, r_id), resolver_id, now_iso),
                    )
            else:
                open_illegal = cursor.execute(
                    "SELECT DISTINCT seat_id FROM alerts WHERE room_id=? AND show_id=? AND resolved=0 AND alert_type='illegal_occupant' AND seat_id IS NOT NULL",
                    (r_id, s_id),
                ).fetchall()
                for ir in open_illegal:
                    norm_s = normalize_seat(ir[0])
                    if norm_s:
                        cursor.execute(
                            """
                            INSERT OR IGNORE INTO tickets (room_id, show_id, ticket_id, seat_id, seat_tier, scanned_by_id, scanned_at, source)
                            VALUES (?, ?, ?, ?, ?, ?, ?, 'MANUAL_VERIFIED')
                            """,
                            (r_id, s_id, f"VERIFIED-{norm_s}", norm_s, get_seat_tier(norm_s, r_id), resolver_id, now_iso),
                        )

        if not single_only and r_id and s_id:
            cursor.execute(
                """UPDATE alerts SET resolved=1, resolution=?, resolved_by_id=?, resolved_at=?
                   WHERE room_id=? AND show_id=? AND resolved=0
                     AND (? != 'ticket_verified' OR alert_type != 'suspected_phone_usage')""",
                (clean_res, resolver_id, now_iso, r_id, s_id, clean_res),
            )
        else:
            cursor.execute(
                """UPDATE alerts SET resolved=1, resolution=?, resolved_by_id=?, resolved_at=?
                   WHERE id=? AND (? != 'ticket_verified' OR alert_type != 'suspected_phone_usage')""",
                (clean_res, resolver_id, now_iso, alert_id, clean_res),
            )
        conn.commit()
    finally:
        conn.close()

def get_configs():
    conn = _connect()
    cursor = conn.cursor()
    cursor.execute("SELECT key, value FROM configs")
    rows = cursor.fetchall()
    conn.close()
    return {row[0]: row[1] for row in rows}

def update_config(key: str, value: str):
    conn = _connect()
    cursor = conn.cursor()
    cursor.execute("INSERT OR REPLACE INTO configs (key, value) VALUES (?, ?)", (key, value))
    conn.commit()
    conn.close()

_TZ_VN = datetime.timezone(datetime.timedelta(hours=7))
ONLINE_WINDOW_SECONDS = 300  # Dưới 5 phút kể từ lần hoạt động cuối = "đang trực tuyến"


def _now_vn_iso() -> str:
    return datetime.datetime.now(_TZ_VN).isoformat(timespec="seconds")


def touch_employee_last_seen(emp_id: int, iso_now: str = None):
    """Cập nhật last_seen_at (ISO 8601, múi giờ +07:00) cho nhân viên."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE employees SET last_seen_at=? WHERE id=?",
            (iso_now or _now_vn_iso(), emp_id),
        )
        conn.commit()
    finally:
        conn.close()


def is_employee_online(last_seen_at_str: str, window_seconds: int = ONLINE_WINDOW_SECONDS) -> bool:
    """True nếu last_seen_at cách hiện tại dưới window_seconds giây."""
    if not last_seen_at_str:
        return False
    try:
        dt = datetime.datetime.fromisoformat(str(last_seen_at_str))
    except ValueError:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_TZ_VN)
    delta = (datetime.datetime.now(_TZ_VN) - dt).total_seconds()
    return 0 <= delta < window_seconds or (-5 < delta < 0)


def _decorate_employee(d: dict) -> dict:
    d.pop("password", None)
    d["is_active"] = int(d.get("is_active", 1) if d.get("is_active") is not None else 1)
    d["is_online"] = bool(d["is_active"]) and is_employee_online(d.get("last_seen_at"))

    # Chỉ hiển thị ca làm việc khi nhân viên đã đăng nhập vào hệ thống
    last_seen = d.get("last_seen_at")
    logged_in = False
    if last_seen:
        try:
            dt = datetime.datetime.fromisoformat(str(last_seen))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_TZ_VN)
            # Chỉ tính là đã đăng nhập nếu có hoạt động trong ngày hôm nay
            logged_in = dt.astimezone(_TZ_VN).date() == datetime.datetime.now(_TZ_VN).date()
        except Exception:
            logged_in = False

    shift_code = d.get("shift")
    if logged_in and shift_code and shift_code in SHIFT_LABELS:
        d["shift_label"] = SHIFT_LABELS[shift_code]
    else:
        d["shift"] = None
        d["shift_label"] = "Chưa có"
    return d


_EMP_COLS = "id, username, name, role, created_at, shift, is_active, last_seen_at"


def get_employees(viewer_id: int = None, viewer_role: str = None):
    """Danh sách nhân viên (KHÔNG có password).

    Nếu truyền viewer_id: chỉ trả các dòng (role != 'Quản lý' OR id = viewer_id).
    """
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        if viewer_id is not None:
            cursor.execute(
                f"SELECT {_EMP_COLS} FROM employees WHERE (role != 'Quản lý' OR id = ?) ORDER BY created_at DESC",
                (viewer_id,),
            )
        else:
            cursor.execute(f"SELECT {_EMP_COLS} FROM employees ORDER BY created_at DESC")
        rows = cursor.fetchall()
    finally:
        conn.close()
    return [_decorate_employee(dict(r)) for r in rows]


def get_employee(emp_id: int):
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        cursor.execute(f"SELECT {_EMP_COLS} FROM employees WHERE id=?", (emp_id,))
        row = cursor.fetchone()
    finally:
        conn.close()
    return _decorate_employee(dict(row)) if row else None


def add_employee(username: str, password: str, name: str, role: str, shift: str = None):
    conn = _connect()
    cursor = conn.cursor()
    try:
        hashed_pw = hash_password(password)
        cursor.execute(
            "INSERT INTO employees (username, password, name, role, shift) VALUES (?, ?, ?, ?, ?)",
            (username.strip(), hashed_pw, name, role, shift),
        )
        emp_id = cursor.lastrowid
        conn.commit()
    finally:
        conn.close()
    return emp_id


def update_employee(emp_id: int, username: str, password: str, name: str, role: str,
                    shift: str = None, is_active: int = None):
    conn = _connect()
    cursor = conn.cursor()
    try:
        if password and str(password).strip():
            hashed_pw = hash_password(password)
            cursor.execute(
                "UPDATE employees SET username=?, password=?, name=?, role=?, shift=? WHERE id=?",
                (username.strip(), hashed_pw, name, role, shift, emp_id),
            )
        else:
            cursor.execute(
                "UPDATE employees SET username=?, name=?, role=?, shift=? WHERE id=?",
                (username.strip(), name, role, shift, emp_id),
            )
        if is_active is not None:
            cursor.execute(
                "UPDATE employees SET is_active=? WHERE id=?",
                (1 if int(is_active) else 0, emp_id),
            )
        conn.commit()
    finally:
        conn.close()


def set_employee_active(emp_id: int, is_active: int):
    """Kích hoạt lại / ngưng hoạt động một tài khoản."""
    conn = _connect()
    try:
        conn.execute("UPDATE employees SET is_active=? WHERE id=?", (1 if int(is_active) else 0, emp_id))
        conn.commit()
    finally:
        conn.close()


def authenticate_employee(username: str, password: str):
    """Xác thực nhân viên bằng PBKDF2-HMAC-SHA256 (`verify_password`).

    Trả None nếu sai thông tin HOẶC tài khoản đã ngưng hoạt động (is_active = 0).
    Đăng nhập thành công sẽ cập nhật last_seen_at.
    """
    if not username or password is None:
        return None
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, username, password, name, role, shift, is_active FROM employees WHERE LOWER(username)=LOWER(?)",
            (username.strip(),),
        )
        row = cursor.fetchone()
        if not row:
            return None
        if not verify_password(password, row["password"]):
            return None
        if row["is_active"] == 0:
            return None
        # Tự động tính ca làm việc theo giờ đăng nhập thực tế (kết hợp ca phân công nếu trong đệm ±30 phút)
        dyn_shift_code, dyn_shift_label = get_dynamic_shift(row["role"], assigned_shift=row["shift"])
        conn.execute(
            "UPDATE employees SET last_seen_at=?, shift=? WHERE id=?",
            (_now_vn_iso(), dyn_shift_code, row["id"])
        )
        conn.commit()
        return {
            "id": row["id"],
            "name": row["name"],
            "role": row["role"],
            "shift": dyn_shift_code,
            "shift_label": dyn_shift_label,
        }
    finally:
        conn.close()


def is_inactive_account_with_valid_password(username: str, password: str) -> bool:
    """True nếu đúng mật khẩu nhưng tài khoản đã ngưng hoạt động (để API báo lỗi rõ ràng)."""
    if not username or password is None:
        return False
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT password, is_active FROM employees WHERE LOWER(username)=LOWER(?)",
            (username.strip(),),
        ).fetchone()
        return bool(row) and row["is_active"] == 0 and verify_password(password, row["password"])
    finally:
        conn.close()


def delete_employee(emp_id: int) -> dict:
    """Xóa nhân viên. Nếu đã có biên bản sự cố liên quan -> chỉ ngưng hoạt động (giữ toàn vẹn dữ liệu)."""
    conn = _connect()
    try:
        cursor = conn.cursor()
        used = cursor.execute(
            "SELECT 1 FROM incidents WHERE reporter_id = ? OR resolved_by_id = ? LIMIT 1",
            (emp_id, emp_id),
        ).fetchone()
        if used:
            cursor.execute("UPDATE employees SET is_active = 0 WHERE id = ?", (emp_id,))
            conn.commit()
            return {"action": "deactivated", "id": emp_id}
        cursor.execute("DELETE FROM employees WHERE id=?", (emp_id,))
        conn.commit()
        return {"action": "deleted", "id": emp_id}
    finally:
        conn.close()


def _format_incident_row(row_dict: dict) -> dict:
    """Chuẩn hóa kết quả LEFT JOIN giữa incidents và employees (Chuẩn 3NF)."""
    shift_code = row_dict.pop("reporter_shift", None)
    row_dict["shift_label"] = SHIFT_LABELS.get(shift_code, "Chưa phân ca")
    if not row_dict.get("reporter_name"):
        row_dict["reporter_name"] = "Nhân viên"
    if not row_dict.get("reporter_role"):
        row_dict["reporter_role"] = "Soát vé"
    return row_dict


def create_incident(
    category,
    severity,
    title,
    description,
    room_id,
    show_id,
    seat_ids,
    reporter_id,
    reporter_name=None,
    reporter_role=None,
    shift_label=None,
    created_at=None,
    status="open",
    reporter_shift=None,
    image_path=None,
):
    """Lưu sự cố theo chuẩn 3NF + Snapshot Ca trực (Điểm 5):
    - Chỉ lưu khóa ngoại room_id và reporter_id (không lưu thừa tên/chức vụ).
    - Lưu snapshot reporter_shift ngay tại thời điểm báo sự cố.
    - Kiểm tra nghiêm ngặt reporter_id tồn tại trong employees (không tự ý quy về admin id=1).
    """
    conn = _connect()
    try:
        cursor = conn.cursor()
        clean_room = _normalize_room_id(room_id)
        if clean_room:
            room_exists = cursor.execute("SELECT 1 FROM rooms WHERE id=?", (clean_room,)).fetchone()
            if not room_exists:
                clean_room = None

        if reporter_id is None:
            raise ValueError("Thiếu mã nhân viên báo cáo sự cố (reporter_id).")

        emp_row = cursor.execute(
            "SELECT id, shift, role FROM employees WHERE id=?",
            (int(reporter_id),),
        ).fetchone()
        if not emp_row:
            raise ValueError(f"Nhân viên báo cáo (id={reporter_id}) không tồn tại trong hệ thống.")

        clean_rep_id = int(emp_row[0])
        if reporter_shift and reporter_shift in SHIFT_LABELS:
            snapshot_shift = reporter_shift
        elif emp_row[1] and emp_row[1] in SHIFT_LABELS:
            snapshot_shift = emp_row[1]
        else:
            snapshot_shift, _ = get_dynamic_shift(emp_row[2] if len(emp_row) > 2 else None)

        now_iso = created_at or datetime.datetime.now().astimezone().isoformat()
        clean_status = status if status in ("open", "resolved") else "open"

        cursor.execute(
            """
            INSERT INTO incidents 
            (category, severity, title, description, room_id, show_id, seat_ids, reporter_id, reporter_shift, created_at, status, image_path)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                category,
                severity,
                title,
                description,
                clean_room,
                show_id,
                seat_ids,
                clean_rep_id,
                snapshot_shift,
                now_iso,
                clean_status,
                image_path,
            ),
        )
        incident_id = cursor.lastrowid
        conn.commit()
        return incident_id
    finally:
        conn.close()


INCIDENT_JOIN_SELECT = """
    SELECT 
        i.id,
        i.category,
        i.severity,
        i.title,
        i.description,
        i.room_id,
        i.show_id,
        i.seat_ids,
        i.reporter_id,
        e_rep.name AS reporter_name,
        e_rep.role AS reporter_role,
        COALESCE(i.reporter_shift, e_rep.shift) AS reporter_shift,
        i.created_at,
        i.status,
        i.resolved_by_id,
        e_res.name AS resolved_by_name,
        i.resolved_at,
        i.image_path
    FROM incidents i
    LEFT JOIN employees e_rep ON i.reporter_id = e_rep.id
    LEFT JOIN employees e_res ON i.resolved_by_id = e_res.id
"""


def list_incidents(room_id=None, status=None, category=None, from_time=None, to_time=None, limit=None):
    try:
        cleanup_resolved_incidents(hours=1.0)
    except Exception:
        pass
    conn = _connect()
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    query = INCIDENT_JOIN_SELECT + " WHERE 1=1"
    params = []

    if room_id:
        query += " AND i.room_id=?"
        params.append(_normalize_room_id(room_id))
    if status:
        query += " AND i.status=?"
        params.append(status)
    if category:
        query += " AND i.category=?"
        params.append(category)
    if from_time:
        query += " AND i.created_at >= ?"
        params.append(from_time)
    if to_time:
        query += " AND i.created_at <= ?"
        params.append(to_time)

    query += " ORDER BY i.created_at DESC"
    if limit:
        query += f" LIMIT {int(limit)}"

    cursor.execute(query, tuple(params))
    rows = cursor.fetchall()
    conn.close()
    return [_format_incident_row(dict(r)) for r in rows]


def get_incident(incident_id: int):
    conn = _connect()
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute(INCIDENT_JOIN_SELECT + " WHERE i.id=?", (incident_id,))
    row = cursor.fetchone()
    conn.close()
    return _format_incident_row(dict(row)) if row else None


def resolve_incident(incident_id: int, resolver_id: int, resolver_name: str = None, resolved_at: str = None):
    """Cập nhật trạng thái xử lý theo chuẩn 3NF: chỉ lưu khóa ngoại resolved_by_id.
    Kiểm tra nghiêm ngặt resolver_id tồn tại trong employees (không tự ý quy về admin id=1).
    """
    conn = _connect()
    try:
        cursor = conn.cursor()
        if resolver_id is None:
            raise ValueError("Thiếu mã nhân viên xử lý sự cố (resolver_id).")

        emp_exists = cursor.execute(
            "SELECT id FROM employees WHERE id=?",
            (int(resolver_id),),
        ).fetchone()
        if not emp_exists:
            raise ValueError(f"Nhân viên xử lý (id={resolver_id}) không tồn tại trong hệ thống.")

        clean_res_id = int(emp_exists[0])

        now_iso = resolved_at or datetime.datetime.now().astimezone().isoformat()
        cursor.execute(
            """
            UPDATE incidents 
            SET status='resolved', resolved_by_id=?, resolved_at=? 
            WHERE id=?
            """,
            (clean_res_id, now_iso, incident_id),
        )
        conn.commit()
    finally:
        conn.close()

def cleanup_resolved_incidents(hours: float = 1.0) -> int:
    """Tự động loại bỏ các sự cố đã xử lý (status='resolved') quá 1 tiếng (3600s) kể từ lúc giải quyết."""
    conn = _connect()
    try:
        cursor = conn.cursor()
        now = datetime.datetime.now().astimezone()
        cutoff = now - datetime.timedelta(hours=hours)

        cursor.execute("SELECT id, resolved_at, image_path FROM incidents WHERE status='resolved'")
        rows = cursor.fetchall()

        to_delete = []
        photos_to_remove = []

        for row in rows:
            inc_id = row[0]
            res_at_str = row[1]
            img_path = row[2]

            should_delete = False
            if res_at_str:
                try:
                    dt = datetime.datetime.fromisoformat(str(res_at_str).strip())
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=now.tzinfo)
                    if dt <= cutoff:
                        should_delete = True
                except Exception:
                    should_delete = True
            else:
                should_delete = True

            if should_delete:
                to_delete.append(inc_id)
                if img_path:
                    photos_to_remove.append(img_path)

        if to_delete:
            cursor.execute(
                f"DELETE FROM incidents WHERE id IN ({','.join(['?'] * len(to_delete))})",
                to_delete,
            )
            conn.commit()

            upload_dir = os.path.join(os.path.dirname(__file__), "uploads", "incidents")
            for p in photos_to_remove:
                try:
                    fn = os.path.basename(p)
                    full_p = os.path.join(upload_dir, fn)
                    if os.path.exists(full_p):
                        os.remove(full_p)
                except Exception:
                    pass

        return len(to_delete)
    finally:
        conn.close()


def delete_incident(incident_id: int) -> bool:
    """Xóa một sự cố ngay lập tức theo yêu cầu người dùng."""
    conn = _connect()
    try:
        cursor = conn.cursor()
        row = cursor.execute("SELECT image_path FROM incidents WHERE id=?", (incident_id,)).fetchone()
        if not row:
            return False
        img_path = row[0]
        cursor.execute("DELETE FROM incidents WHERE id=?", (incident_id,))
        conn.commit()

        if img_path:
            try:
                upload_dir = os.path.join(os.path.dirname(__file__), "uploads", "incidents")
                fn = os.path.basename(img_path)
                full_p = os.path.join(upload_dir, fn)
                if os.path.exists(full_p):
                    os.remove(full_p)
            except Exception:
                pass
        return True
    finally:
        conn.close()


def clear_resolved_incidents() -> int:
    """Xóa tất cả các sự cố đã khắc phục theo yêu cầu người dùng."""
    conn = _connect()
    try:
        cursor = conn.cursor()
        rows = cursor.execute("SELECT id, image_path FROM incidents WHERE status='resolved'").fetchall()
        if not rows:
            return 0
        ids = [r[0] for r in rows]
        photos = [r[1] for r in rows if r[1]]
        cursor.execute(f"DELETE FROM incidents WHERE id IN ({','.join(['?'] * len(ids))})", ids)
        conn.commit()

        upload_dir = os.path.join(os.path.dirname(__file__), "uploads", "incidents")
        for p in photos:
            try:
                fn = os.path.basename(p)
                full_p = os.path.join(upload_dir, fn)
                if os.path.exists(full_p):
                    os.remove(full_p)
            except Exception:
                pass
        return len(ids)
    finally:
        conn.close()



def _scan_response(row, request_digest):
    if row is None:
        return None
    if row[0] != request_digest:
        raise ValueError("M? l??t qu?t ?? ???c d?ng cho d? li?u kh?c.")
    return json.loads(row[1])


def get_recorded_scan(room_id, show_id, scan_id, request_digest):
    with closing(_connect()) as conn:
        row = conn.execute(
            """
            SELECT request_digest, response_json FROM ai_inference_logs
            WHERE room_id=? AND show_id=? AND scan_id=?
            """,
            (room_id, show_id, scan_id),
        ).fetchone()
    return _scan_response(row, request_digest)


def save_inference_log(
    room_id: str,
    show_id: str,
    image_width: int,
    image_height: int,
    response: dict,
    scan_id: str,
    request_digest: str,
    triggered_by_id: int = None,
    triggered_by_name: str = None,
) -> tuple[dict, bool]:
    """L?u k?t qu?, l?m m?i c?nh b?o v? ??nh d?u l??t qu?t trong c?ng m?t giao d?ch."""
    with closing(_connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.cursor()
        clean_room = _require_showtime_exists(cursor, room_id, show_id)
        clean_show = str(show_id).strip()
        prior = cursor.execute(
            """
            SELECT request_digest, response_json FROM ai_inference_logs
            WHERE room_id=? AND show_id=? AND scan_id=?
            """,
            (clean_room, clean_show, scan_id),
        ).fetchone()
        if prior is not None:
            return _scan_response(prior, request_digest), False

        source = response["trigger_source"]
        alerts = response["alerts"]
        summary = response["summary"]
        summary["auto_resolved_alerts"] = _refresh_showtime_alerts(
            cursor, clean_room, clean_show, alerts, source, triggered_by_id, triggered_by_name,
        )
        cursor.execute(
            """
            INSERT INTO ai_inference_logs (
                room_id, show_id, captured_at, image_width, image_height,
                total_seats, booked_tickets_count, detected_heads_count, mapped_seats_count,
                illegal_count, missing_count, over_capacity, inference_time_ms,
                yolo_time_ms, mapping_time_ms, trigger_source, scan_id, request_digest, response_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clean_room, clean_show, datetime.datetime.now(_TZ_VN).isoformat(timespec="seconds"),
                image_width, image_height, summary["total_seats"], len(summary["tap_A_from_app"]),
                summary["total_detected_people"], len(summary["tap_B_from_camera"]),
                len(alerts["illegal_occupants"]), len(alerts["missing_guests"]), bool(alerts["over_capacity"]),
                summary["inference_time_ms"], summary["yolo_time_ms"], summary["mapping_time_ms"], source,
                scan_id, request_digest, json.dumps(response, ensure_ascii=False),
            ),
        )
    return response, True


def get_inference_logs(room_id: str = None, show_id: str = None, limit: int = 50):
    """Truy vấn lịch sử phân tích AI phục vụ thống kê & đánh giá hiệu năng đồ án."""
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        query = """
            SELECT id, room_id, show_id, captured_at, image_width, image_height, total_seats,
                   booked_tickets_count, detected_heads_count, mapped_seats_count,
                   illegal_count, missing_count, over_capacity, inference_time_ms,
                   yolo_time_ms, mapping_time_ms, trigger_source, scan_id
            FROM ai_inference_logs WHERE 1=1
        """
        params = []
        if room_id and str(room_id).lower() != "all":
            query += " AND room_id=?"
            params.append(_normalize_room_id(room_id))
        if show_id:
            query += " AND show_id=?"
            params.append(show_id)
        query += " ORDER BY captured_at DESC"
        if limit:
            query += f" LIMIT {int(limit)}"
        cursor.execute(query, tuple(params))
        return [dict(r) for r in cursor.fetchall()]
    finally:
        conn.close()

def update_incident_photo(incident_id: int, image_path: str):
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute("UPDATE incidents SET image_path = ? WHERE id = ?", (image_path, incident_id))
        conn.commit()
    finally:
        conn.close()


# ==============================================================================
# QUẢN LÝ PHÒNG CHIẾU & SƠ ĐỒ GHẾ (ROOMS & ROOM_SEATS CRUD)
# ==============================================================================

import re as _re

VALID_ROOM_STATUSES = ("active", "maintenance", "closed")
VALID_SEAT_TIERS = ("STANDARD", "VIP", "COUPLE")
VALID_SEAT_STATUSES = ("active", "maintenance", "disabled")
_SEATS_CONFIGS_DIR = os.path.join(os.path.dirname(__file__), "seats_configs")
_CALIBRATION_DIR = os.path.join(os.path.dirname(__file__), "calibration_images")


def _parse_seat_code(seat_id: str) -> tuple[str, int, str]:
    """Tách mã ghế (VD: 'a5' / 'A05') thành (row_label='A', seat_number=5, normalized='A05')."""
    raw = str(seat_id or "").strip().upper()
    m = _re.match(r"^([A-Z]+)\s*0*(\d+)$", raw)
    if not m:
        raise ValueError(f"Mã ghế không hợp lệ: '{seat_id}'. Ví dụ hợp lệ: A01, B12, L16.")
    row_lbl = m.group(1)
    num = int(m.group(2))
    if num <= 0 or num > 99:
        raise ValueError(f"Số thứ tự ghế phải nằm trong khoảng 1..99 (nhận: {num}).")
    return row_lbl, num, f"{row_lbl}{num:02d}"


def _compute_default_col_index(room_id: str, row_label: str, seat_number: int, row_max_num: int, room_max_cols: int) -> int:
    """Tính cột hiển thị 2D chuẩn (Góc nhìn khán giả, đánh số từ trái sang phải giảm dần số ghế)."""
    rid = str(room_id or "").lower()
    r = str(row_label or "").upper()
    if rid == "room3":
        if r == "A":
            return 4 + (10 - seat_number)
        if r in ("B", "C", "D", "E", "F", "G", "H", "I"):
            return 2 + (13 - seat_number)
        if r == "J":
            return 18 - seat_number
    elif rid in ("room1", "room2", "room4"):
        if r == "A":
            return 2 + (8 - seat_number)
        if r in ("B", "C", "D", "E", "F", "G", "H", "I", "J"):
            return 1 + (11 - seat_number)
        if r == "K":
            if seat_number >= 3:
                return 1 + (13 - seat_number)
            # K02 -> col 14, K01 -> col 15 (chừa 2 ô lối đi ở col 12, 13)
            return 16 - seat_number
        if r == "L":
            return 16 - seat_number
    # Mặc định căn giữa cho các phòng tạo mới hoặc hàng mới
    left_pad = max(0, (room_max_cols - row_max_num) // 2)
    return left_pad + (row_max_num - seat_number)


def _load_room_polygons(room_id: str) -> dict:
    clean = _normalize_room_id(room_id)
    if not clean:
        return {}
    path = os.path.join(_SEATS_CONFIGS_DIR, f"seats_config_{clean}.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return {normalize_seat(k): v for k, v in raw.items()}
    except Exception:
        return {}


def _save_room_polygons(room_id: str, polygons: dict):
    clean = _normalize_room_id(room_id)
    if not clean:
        return
    os.makedirs(_SEATS_CONFIGS_DIR, exist_ok=True)
    path = os.path.join(_SEATS_CONFIGS_DIR, f"seats_config_{clean}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(polygons, f, indent=4, ensure_ascii=False)


def _seed_room_seats_if_empty(cursor, now_iso: str):
    """Tự động nạp dữ liệu room_seats từ seats_configs/*.json nếu phòng chưa có bản ghi ghế trong SQLite."""
    rooms = cursor.execute("SELECT id FROM rooms").fetchall()
    for (rid,) in rooms:
        cnt = cursor.execute("SELECT COUNT(*) FROM room_seats WHERE room_id = ?", (rid,)).fetchone()[0]
        if cnt > 0:
            continue
        polygons = _load_room_polygons(rid)
        if not polygons:
            continue
        by_row = {}
        for s_code in polygons.keys():
            try:
                rl, num, norm = _parse_seat_code(s_code)
            except ValueError:
                continue
            by_row.setdefault(rl, []).append((num, norm))
        max_cols = max((len(v) for v in by_row.values()), default=16)
        if rid == "room3":
            max_cols = max(max_cols, 18)
        elif rid in ("room1", "room2", "room4"):
            max_cols = max(max_cols, 16)

        rows_to_insert = []
        for rl, items in sorted(by_row.items()):
            row_max = max(num for num, _ in items)
            default_tier = "VIP" if rl in ("F", "G", "H", "I", "J") else "STANDARD"
            for num, norm in sorted(items):
                col_idx = _compute_default_col_index(rid, rl, num, row_max, max_cols)
                rows_to_insert.append((rid, norm, rl, num, col_idx, default_tier, "active", "", now_iso))

        if rows_to_insert:
            cursor.executemany(
                """
                INSERT OR IGNORE INTO room_seats
                (room_id, seat_id, row_label, seat_number, col_index, seat_tier, status, note, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows_to_insert,
            )
            cursor.execute("UPDATE rooms SET total_seats = ? WHERE id = ?", (len(rows_to_insert), rid))


def get_seat_tier_map(room_id: str) -> dict:
    """Trả về dict {seat_id: seat_tier} đọc từ bảng room_seats của phòng."""
    clean = _normalize_room_id(room_id)
    if not clean:
        return {}
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT seat_id, seat_tier FROM room_seats WHERE room_id = ?",
            (clean,),
        ).fetchall()
        return {normalize_seat(r[0]): str(r[1] or "STANDARD").upper() for r in rows}
    except Exception:
        return {}
    finally:
        conn.close()


def _refresh_room_total_seats(cursor, room_id: str, now_iso: str):
    """Cập nhật tổng số ghế (không tính ghế disabled) của phòng trong bảng rooms."""
    cnt = cursor.execute(
        "SELECT COUNT(*) FROM room_seats WHERE room_id = ? AND status != 'disabled'",
        (room_id,),
    ).fetchone()[0]
    cursor.execute(
        "UPDATE rooms SET total_seats = ?, updated_at = ? WHERE id = ?",
        (int(cnt), now_iso, room_id),
    )
    return int(cnt)


def get_all_rooms_with_stats() -> list[dict]:
    """Đọc toàn bộ phòng chiếu từ bảng rooms kèm thống kê ghế thật & trạng thái hiệu chuẩn AI."""
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        rooms_rows = cursor.execute("SELECT * FROM rooms ORDER BY id ASC").fetchall()
        result = []
        for r in rooms_rows:
            rd = dict(r)
            rid = rd["id"]
            seat_rows = cursor.execute(
                "SELECT seat_id, row_label, seat_tier, status FROM room_seats WHERE room_id = ? ORDER BY row_label ASC, seat_number ASC",
                (rid,),
            ).fetchall()
            polygons = _load_room_polygons(rid)
            poly_keys = set(polygons.keys())

            rows_dict = {}
            active_seats = 0
            maintenance_seats = 0
            disabled_seats = 0
            vip_seats = 0
            couple_seats = 0
            standard_seats = 0
            calibrated_seats = 0

            for sr in seat_rows:
                sid = sr["seat_id"]
                rl = sr["row_label"]
                st = sr["status"] or "active"
                tier = (sr["seat_tier"] or "STANDARD").upper()
                if st != "disabled":
                    rows_dict[rl] = rows_dict.get(rl, 0) + 1
                if st == "active":
                    active_seats += 1
                elif st == "maintenance":
                    maintenance_seats += 1
                else:
                    disabled_seats += 1

                if st != "disabled":
                    if tier == "VIP":
                        vip_seats += 1
                    elif tier == "COUPLE":
                        couple_seats += 1
                    else:
                        standard_seats += 1
                    if sid in poly_keys:
                        calibrated_seats += 1

            total_usable = active_seats + maintenance_seats
            if total_usable == 0 and polygons:
                total_usable = len(polygons)
            has_calib_img = (
                os.path.exists(os.path.join(_CALIBRATION_DIR, f"{rid}_annotated.jpg"))
                or os.path.exists(os.path.join(_CALIBRATION_DIR, f"{rid}.jpg"))
            )
            status_val = rd.get("status") or ("active" if rd.get("is_active", 1) else "closed")
            result.append({
                "room_id": rid,
                "id": rid,
                "name": rd["name"],
                "total_seats": total_usable,
                "active_seats": active_seats,
                "maintenance_seats": maintenance_seats,
                "disabled_seats": disabled_seats,
                "vip_seats": vip_seats,
                "couple_seats": couple_seats,
                "standard_seats": standard_seats,
                "calibrated_seats": calibrated_seats,
                "uncalibrated_seats": max(0, total_usable - calibrated_seats),
                "screen_type": rd.get("screen_type") or "2D Standard",
                "sound_system": rd.get("sound_system") or "Dolby Digital 7.1",
                "description": rd.get("description") or "",
                "camera_source": rd.get("camera_source") or "",
                "status": status_val,
                "is_active": status_val == "active",
                "rows": sorted(rows_dict.keys()),
                "row_counts": rows_dict,
                "is_calibrated": has_calib_img and calibrated_seats > 0,
                "has_calibration_image": has_calib_img,
                "config_file": f"seats_configs/seats_config_{rid}.json",
                "created_at": rd.get("created_at"),
                "updated_at": rd.get("updated_at"),
            })
        return result
    finally:
        conn.close()


def get_room_by_id(room_id: str) -> dict:
    clean = _normalize_room_id(room_id)
    if not clean:
        return None
    for item in get_all_rooms_with_stats():
        if item["room_id"] == clean:
            return item
    return None


def create_room_record(
    room_id: str,
    name: str,
    screen_type: str = "2D Standard",
    sound_system: str = "Dolby Digital 7.1",
    description: str = "",
    status: str = "active",
    row_spec: list = None,
) -> dict:
    """Tạo phòng chiếu mới kèm sơ đồ ghế khởi tạo (row_spec: [{'row': 'A', 'count': 10, 'tier': 'STANDARD'}, ...])."""
    clean_id = _re.sub(r"[^a-z0-9_]", "", str(room_id or "").strip().lower())
    if not clean_id:
        raise ValueError("Mã phòng không hợp lệ (chỉ gồm chữ thường, số, dấu gạch dưới. VD: room5).")
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("Tên phòng chiếu không được để trống.")
    clean_status = str(status or "active").strip().lower()
    if clean_status not in VALID_ROOM_STATUSES:
        raise ValueError(f"Trạng thái phòng không hợp lệ: {status}")

    # Mặc định nếu không truyền row_spec: 8 hàng A..H x 10 ghế = 80 ghế (F..H là VIP)
    if not row_spec:
        row_spec = [
            {"row": chr(65 + i), "count": 10, "tier": "VIP" if i >= 5 else "STANDARD"}
            for i in range(8)
        ]

    now_iso = datetime.datetime.now(_TZ_VN).isoformat(timespec="seconds")
    conn = _connect()
    try:
        cursor = conn.cursor()
        exists = cursor.execute("SELECT 1 FROM rooms WHERE id = ?", (clean_id,)).fetchone()
        if exists:
            raise ValueError(f"Mã phòng '{clean_id}' đã tồn tại.")

        # Validate & chuẩn bị danh sách ghế
        validated_rows = []
        max_cols = 1
        seen_rows = set()
        for spec in row_spec:
            rl = _re.sub(r"[^A-Za-z]", "", str(spec.get("row") or "")).upper()
            cnt = int(spec.get("count") or 0)
            tier = str(spec.get("tier") or "STANDARD").upper()
            if not rl or cnt <= 0 or cnt > 26:
                raise ValueError(f"Cấu hình hàng ghế không hợp lệ: {spec}")
            if rl in seen_rows:
                raise ValueError(f"Trùng tên hàng ghế '{rl}'.")
            if tier not in VALID_SEAT_TIERS:
                tier = "STANDARD"
            seen_rows.add(rl)
            max_cols = max(max_cols, cnt)
            validated_rows.append((rl, cnt, tier))

        total_seats = sum(cnt for _, cnt, _ in validated_rows)
        cursor.execute(
            """
            INSERT INTO rooms (id, name, total_seats, screen_type, is_active, status, sound_system, description, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clean_id,
                clean_name,
                total_seats,
                str(screen_type or "2D Standard").strip(),
                1 if clean_status == "active" else 0,
                clean_status,
                str(sound_system or "Dolby Digital 7.1").strip(),
                str(description or "").strip(),
                now_iso,
                now_iso,
            ),
        )

        seat_inserts = []
        for rl, cnt, tier in validated_rows:
            for num in range(1, cnt + 1):
                sid = f"{rl}{num:02d}"
                col_idx = _compute_default_col_index(clean_id, rl, num, cnt, max_cols)
                seat_inserts.append((clean_id, sid, rl, num, col_idx, tier, "active", "", now_iso))

        cursor.executemany(
            """
            INSERT INTO room_seats
            (room_id, seat_id, row_label, seat_number, col_index, seat_tier, status, note, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            seat_inserts,
        )
        conn.commit()
    finally:
        conn.close()

    # Khởi tạo file JSON rỗng trong seats_configs để chờ hiệu chuẩn AI
    cfg_path = os.path.join(_SEATS_CONFIGS_DIR, f"seats_config_{clean_id}.json")
    if not os.path.exists(cfg_path):
        _save_room_polygons(clean_id, {})

    return get_room_by_id(clean_id)


def update_room_record(room_id: str, data: dict) -> dict:
    """Cập nhật thông tin phòng chiếu (tên, loại màn hình, âm thanh, trạng thái, mô tả)."""
    clean_id = _normalize_room_id(room_id)
    if not clean_id:
        raise ValueError("Thiếu mã phòng.")
    now_iso = datetime.datetime.now(_TZ_VN).isoformat(timespec="seconds")
    conn = _connect()
    try:
        cursor = conn.cursor()
        row = cursor.execute("SELECT id, name, screen_type, sound_system, description, camera_source, status FROM rooms WHERE id = ?", (clean_id,)).fetchone()
        if not row:
            raise LookupError(f"Không tìm thấy phòng '{clean_id}'.")

        new_name = str(data.get("name") if data.get("name") is not None else row[1]).strip()
        if not new_name:
            raise ValueError("Tên phòng không được để trống.")
        new_screen = str(data.get("screen_type") if data.get("screen_type") is not None else row[2]).strip() or "2D Standard"
        new_sound = str(data.get("sound_system") if data.get("sound_system") is not None else row[3]).strip() or "Dolby Digital 7.1"
        new_desc = str(data.get("description") if data.get("description") is not None else (row[4] or "")).strip()
        new_cam = str(data.get("camera_source") if data.get("camera_source") is not None else (row[5] or "")).strip()
        new_status = str(data.get("status") if data.get("status") is not None else (row[6] or "active")).strip().lower()
        if new_status not in VALID_ROOM_STATUSES:
            raise ValueError(f"Trạng thái phòng phải thuộc {VALID_ROOM_STATUSES}.")

        cursor.execute(
            """
            UPDATE rooms
            SET name = ?, screen_type = ?, sound_system = ?, description = ?, camera_source = ?,
                status = ?, is_active = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_name, new_screen, new_sound, new_desc, new_cam, new_status, 1 if new_status == "active" else 0, now_iso, clean_id),
        )
        conn.commit()
    finally:
        conn.close()
    return get_room_by_id(clean_id)


def delete_or_close_room_record(room_id: str) -> dict:
    """Xóa cứng phòng nếu chưa có dữ liệu lịch sử; nếu đã có suất chiếu/vé/sự cố thì đóng mềm (status='closed')."""
    clean_id = _normalize_room_id(room_id)
    if not clean_id:
        raise ValueError("Thiếu mã phòng.")
    now_iso = datetime.datetime.now(_TZ_VN).isoformat(timespec="seconds")
    conn = _connect()
    try:
        cursor = conn.cursor()
        exists = cursor.execute("SELECT name FROM rooms WHERE id = ?", (clean_id,)).fetchone()
        if not exists:
            raise LookupError(f"Không tìm thấy phòng '{clean_id}'.")

        show_cnt = cursor.execute("SELECT COUNT(*) FROM showtimes WHERE room_id = ?", (clean_id,)).fetchone()[0]
        ticket_cnt = cursor.execute("SELECT COUNT(*) FROM tickets WHERE room_id = ?", (clean_id,)).fetchone()[0]
        alert_cnt = cursor.execute("SELECT COUNT(*) FROM alerts WHERE room_id = ?", (clean_id,)).fetchone()[0]
        inc_cnt = cursor.execute("SELECT COUNT(*) FROM incidents WHERE room_id = ?", (clean_id,)).fetchone()[0]

        if show_cnt > 0 or ticket_cnt > 0 or alert_cnt > 0 or inc_cnt > 0:
            cursor.execute(
                "UPDATE rooms SET status = 'closed', is_active = 0, updated_at = ? WHERE id = ?",
                (now_iso, clean_id),
            )
            conn.commit()
            return {
                "action": "closed",
                "room_id": clean_id,
                "message": f"Phòng '{exists[0]}' đã phát sinh lịch sử ({show_cnt} suất chiếu, {ticket_cnt} vé) nên hệ thống đã chuyển sang trạng thái 'Tạm đóng' thay vì xóa vĩnh viễn.",
            }

        cursor.execute("DELETE FROM rooms WHERE id = ?", (clean_id,))
        conn.commit()
    finally:
        conn.close()

    # Dọn file seats_config rỗng (nếu là phòng mới tạo không có lịch sử)
    cfg_path = os.path.join(_SEATS_CONFIGS_DIR, f"seats_config_{clean_id}.json")
    if clean_id not in ("room1", "room2", "room3", "room4") and os.path.isfile(cfg_path):
        try:
            os.remove(cfg_path)
        except OSError:
            pass
    return {
        "action": "deleted",
        "room_id": clean_id,
        "message": f"Đã xóa phòng '{exists[0]}' ({clean_id}) thành công.",
    }


def get_room_seats_full(room_id: str, show_id: str = None) -> dict:
    """Trả về cấu trúc sơ đồ ghế đầy đủ (room_seats + polygons + trạng thái vé/cảnh báo/sự cố)."""
    clean_id = _normalize_room_id(room_id)
    if not clean_id:
        raise ValueError("Thiếu mã phòng.")
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        room_row = cursor.execute("SELECT * FROM rooms WHERE id = ?", (clean_id,)).fetchone()
        if not room_row:
            raise LookupError(f"Không tìm thấy phòng '{clean_id}'.")

        seat_rows = cursor.execute(
            "SELECT * FROM room_seats WHERE room_id = ? ORDER BY row_label ASC, seat_number ASC",
            (clean_id,),
        ).fetchall()
        polygons = _load_room_polygons(clean_id)
        poly_keys = set(polygons.keys())

        # Vé đã quét & cảnh báo AI (lọc theo show_id nếu có)
        ticket_map = {}
        occupied_set = set()
        warning_set = set()
        missing_set = set()
        if show_id:
            t_rows = cursor.execute(
                "SELECT seat_id, ticket_id, source, scanned_at FROM tickets WHERE room_id = ? AND show_id = ? ORDER BY scanned_at DESC",
                (clean_id, show_id),
            ).fetchall()
            for r in t_rows:
                if not r["seat_id"]:
                    continue
                ns = normalize_seat(r["seat_id"])
                if ns and ns not in ticket_map:
                    ticket_map[ns] = {
                        "ticket_id": r["ticket_id"],
                        "source": r["source"] or "QR_SCAN",
                        "scanned_at": r["scanned_at"],
                    }
            occupied_set = set(ticket_map.keys())
            a_rows = cursor.execute(
                "SELECT seat_id, alert_type FROM alerts WHERE room_id = ? AND show_id = ? AND resolved = 0",
                (clean_id, show_id),
            ).fetchall()
            for a_seat, a_type in a_rows:
                if not a_seat:
                    continue
                ns = normalize_seat(a_seat)
                norm_type = str(a_type or "").strip().lower()
                if norm_type == "missing_guest":
                    missing_set.add(ns)
                elif norm_type != "suspected_phone_usage":
                    warning_set.add(ns)

        # Sự cố hỏng ghế đang mở của phòng
        broken_incident_set = set()
        inc_rows = cursor.execute(
            "SELECT category, seat_ids FROM incidents WHERE room_id = ? AND status = 'open'",
            (clean_id,),
        ).fetchall()
        for cat, raw_sids in inc_rows:
            if not raw_sids:
                continue
            try:
                parsed = json.loads(raw_sids)
                if isinstance(parsed, list):
                    for s in parsed:
                        if cat == "seat_damage":
                            broken_incident_set.add(normalize_seat(s))
            except Exception:
                pass

        seat_details = []
        rows_dict = {}
        max_col = 0
        for sr in seat_rows:
            sid = sr["seat_id"]
            nsid = normalize_seat(sid)
            t_info = ticket_map.get(nsid)
            rl = sr["row_label"]
            st = sr["status"] or "active"
            col_i = int(sr["col_index"] or 0)
            max_col = max(max_col, col_i)
            if st != "disabled":
                rows_dict[rl] = rows_dict.get(rl, 0) + 1
            seat_details.append({
                "seat_id": sid,
                "row_label": rl,
                "seat_number": int(sr["seat_number"]),
                "col_index": col_i,
                "seat_tier": (sr["seat_tier"] or "STANDARD").upper(),
                "status": st,
                "note": sr["note"] or "",
                "has_polygon": nsid in poly_keys or sid in poly_keys,
                "is_occupied": nsid in occupied_set,
                "is_warning": nsid in warning_set,
                "is_missing": nsid in missing_set,
                "has_open_damage_incident": nsid in broken_incident_set,
                "ticket_id": t_info["ticket_id"] if t_info else None,
                "ticket_source": t_info["source"] if t_info else None,
                "scanned_at": t_info["scanned_at"] if t_info else None,
            })

        return {
            "room_id": clean_id,
            "name": room_row["name"],
            "screen_type": room_row["screen_type"],
            "sound_system": room_row["sound_system"],
            "status": room_row["status"],
            "rows": sorted(rows_dict.keys()),
            "row_counts": rows_dict,
            "max_cols": max_col + 1 if seat_details else 0,
            "total_seats": sum(rows_dict.values()),
            "seats": [s["seat_id"] for s in seat_details if s["status"] != "disabled"],
            "seat_details": seat_details,
            "polygons": polygons,
            "show_id": show_id,
            "scanned_tickets_count": len(occupied_set),
        }
    finally:
        conn.close()


def manage_room_seats(room_id: str, action: str, payload: dict) -> dict:
    """Thực thi nghiệp vụ quản trị sơ đồ ghế (lưu bền vững SQLite & đồng bộ seats_configs JSON)."""
    clean_id = _normalize_room_id(room_id)
    if not clean_id:
        raise ValueError("Thiếu mã phòng.")
    act = str(action or "").strip().lower()
    now_iso = datetime.datetime.now(_TZ_VN).isoformat(timespec="seconds")

    conn = _connect()
    try:
        cursor = conn.cursor()
        exists = cursor.execute("SELECT 1 FROM rooms WHERE id = ?", (clean_id,)).fetchone()
        if not exists:
            raise LookupError(f"Không tìm thấy phòng '{clean_id}'.")

        affected = []
        message = ""

        if act == "add_seat":
            raw_row = _re.sub(r"[^A-Za-z]", "", str(payload.get("row_label") or "")).upper()
            if not raw_row:
                raise ValueError("Vui lòng nhập tên hàng ghế (VD: A, B, M).")
            seat_num = payload.get("seat_number")
            if seat_num is None or str(seat_num).strip() == "":
                # Tự động tăng mã ghế tiếp theo trong hàng
                cur_max = cursor.execute(
                    "SELECT COALESCE(MAX(seat_number), 0) FROM room_seats WHERE room_id = ? AND row_label = ?",
                    (clean_id, raw_row),
                ).fetchone()[0]
                seat_num = int(cur_max) + 1
            else:
                seat_num = int(seat_num)
            rl, num, norm_id = _parse_seat_code(f"{raw_row}{seat_num}")

            dup = cursor.execute(
                "SELECT 1 FROM room_seats WHERE room_id = ? AND seat_id = ?",
                (clean_id, norm_id),
            ).fetchone()
            if dup:
                raise ValueError(f"Ghế '{norm_id}' đã tồn tại trong phòng {clean_id}.")

            tier = str(payload.get("seat_tier") or ("VIP" if rl in ("F", "G", "H", "I", "J") else "STANDARD")).upper()
            if tier not in VALID_SEAT_TIERS:
                raise ValueError(f"Hạng ghế không hợp lệ: {tier}")
            st = str(payload.get("status") or "active").lower()
            if st not in VALID_SEAT_STATUSES:
                st = "active"
            note = str(payload.get("note") or "").strip()

            col_idx = payload.get("col_index")
            if col_idx is None:
                # Đặt ở cột trống bên trái hoặc bên phải của hàng
                existing_cols = [
                    r[0]
                    for r in cursor.execute(
                        "SELECT col_index FROM room_seats WHERE room_id = ? AND row_label = ?",
                        (clean_id, rl),
                    ).fetchall()
                ]
                if existing_cols:
                    # Vì số ghế lớn nằm bên trái (col nhỏ) trong góc nhìn khán giả:
                    # nếu thêm số lớn hơn max hiện tại -> đặt bên trái (dịch các ghế khác +1 nếu col 0 đã chiếm), hoặc đặt max_col + 1
                    min_c, max_c = min(existing_cols), max(existing_cols)
                    if min_c > 0:
                        col_idx = min_c - 1
                    else:
                        col_idx = max_c + 1
                else:
                    col_idx = 0
            else:
                col_idx = max(0, int(col_idx))

            cursor.execute(
                """
                INSERT INTO room_seats (room_id, seat_id, row_label, seat_number, col_index, seat_tier, status, note, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (clean_id, norm_id, rl, num, col_idx, tier, st, note, now_iso),
            )
            affected.append(norm_id)
            message = f"Đã thêm ghế {norm_id} (Hạng {tier}) vào hàng {rl}."

        elif act == "add_row":
            raw_row = _re.sub(r"[^A-Za-z]", "", str(payload.get("row_label") or "")).upper()
            if not raw_row or len(raw_row) > 2:
                raise ValueError("Tên hàng ghế phải là 1–2 chữ cái (VD: M, N).")
            count = int(payload.get("count") or 0)
            if count <= 0 or count > 26:
                raise ValueError("Số ghế trong hàng phải từ 1 đến 26.")
            row_exists = cursor.execute(
                "SELECT COUNT(*) FROM room_seats WHERE room_id = ? AND row_label = ?",
                (clean_id, raw_row),
            ).fetchone()[0]
            if row_exists > 0:
                raise ValueError(f"Hàng ghế '{raw_row}' đã tồn tại trong phòng {clean_id}.")

            tier = str(payload.get("seat_tier") or "STANDARD").upper()
            if tier not in VALID_SEAT_TIERS:
                tier = "STANDARD"
            room_max_cols = cursor.execute(
                "SELECT COALESCE(MAX(col_index), 15) + 1 FROM room_seats WHERE room_id = ?",
                (clean_id,),
            ).fetchone()[0]
            max_cols = max(int(room_max_cols), count)

            inserts = []
            for num in range(1, count + 1):
                sid = f"{raw_row}{num:02d}"
                col_idx = _compute_default_col_index(clean_id, raw_row, num, count, max_cols)
                inserts.append((clean_id, sid, raw_row, num, col_idx, tier, "active", "", now_iso))
                affected.append(sid)

            cursor.executemany(
                """
                INSERT INTO room_seats (room_id, seat_id, row_label, seat_number, col_index, seat_tier, status, note, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                inserts,
            )
            message = f"Đã thêm hàng {raw_row} gồm {count} ghế (Hạng {tier})."

        elif act == "update_seats":
            raw_ids = payload.get("seat_ids") or []
            if not raw_ids:
                raise ValueError("Chưa chọn ghế nào để cập nhật.")
            seat_ids = [normalize_seat(s) for s in raw_ids]
            new_tier = payload.get("seat_tier")
            new_status = payload.get("status")
            new_note = payload.get("note")
            col_delta = payload.get("col_delta")

            if new_tier is not None:
                new_tier = str(new_tier).upper()
                if new_tier not in VALID_SEAT_TIERS:
                    raise ValueError(f"Hạng ghế không hợp lệ: {new_tier}")
            if new_status is not None:
                new_status = str(new_status).lower()
                if new_status not in VALID_SEAT_STATUSES:
                    raise ValueError(f"Trạng thái ghế không hợp lệ: {new_status}")

            for sid in seat_ids:
                sets = ["updated_at = ?"]
                params = [now_iso]
                if new_tier is not None:
                    sets.append("seat_tier = ?")
                    params.append(new_tier)
                if new_status is not None:
                    sets.append("status = ?")
                    params.append(new_status)
                if new_note is not None:
                    sets.append("note = ?")
                    params.append(str(new_note).strip())
                if col_delta is not None:
                    sets.append("col_index = MAX(0, col_index + ?)")
                    params.append(int(col_delta))
                params.extend([clean_id, sid])
                res = cursor.execute(
                    f"UPDATE room_seats SET {', '.join(sets)} WHERE room_id = ? AND seat_id = ?",
                    tuple(params),
                )
                if res.rowcount > 0:
                    affected.append(sid)
            message = f"Đã cập nhật {len(affected)} ghế."

        elif act == "delete_seats":
            raw_ids = payload.get("seat_ids") or []
            if not raw_ids:
                raise ValueError("Chưa chọn ghế nào để xóa.")
            seat_ids = [normalize_seat(s) for s in raw_ids]
            today_iso = datetime.datetime.now(_TZ_VN).date().isoformat()
            # Chặn xóa ghế nếu có vé ở các suất từ hôm nay trở đi
            blocked = []
            for sid in seat_ids:
                t_cnt = cursor.execute(
                    """
                    SELECT COUNT(*) FROM tickets t
                    JOIN showtimes s ON t.room_id = s.room_id AND t.show_id = s.show_id
                    WHERE t.room_id = ? AND t.seat_id = ? AND s.status = 'scheduled' AND substr(s.start_at, 1, 10) >= ?
                    """,
                    (clean_id, sid, today_iso),
                ).fetchone()[0]
                if t_cnt > 0:
                    blocked.append(sid)
            if blocked:
                raise ValueError(
                    f"Không thể xóa ghế {', '.join(blocked)} vì đang có vé đã quét cho suất chiếu từ hôm nay. Hãy chuyển sang trạng thái 'Bảo trì'."
                )

            polygons = _load_room_polygons(clean_id)
            poly_changed = False
            for sid in seat_ids:
                res = cursor.execute(
                    "DELETE FROM room_seats WHERE room_id = ? AND seat_id = ?",
                    (clean_id, sid),
                )
                if res.rowcount > 0:
                    affected.append(sid)
                    if sid in polygons:
                        polygons.pop(sid, None)
                        poly_changed = True
            if poly_changed:
                _save_room_polygons(clean_id, polygons)
            message = f"Đã xóa {len(affected)} ghế khỏi phòng {clean_id}."
        else:
            raise ValueError(f"Hành động quản lý ghế không hợp lệ: '{act}'.")

        total_now = _refresh_room_total_seats(cursor, clean_id, now_iso)
        conn.commit()
    finally:
        conn.close()

    # Làm mới cache hạng ghế trong seat_mapper
    try:
        from seat_mapper import invalidate_seat_tier_cache
        invalidate_seat_tier_cache(clean_id)
    except Exception:
        pass

    return {
        "status": "success",
        "room_id": clean_id,
        "action": act,
        "affected_seats": affected,
        "total_seats": total_now,
        "message": message,
    }


init_db()
