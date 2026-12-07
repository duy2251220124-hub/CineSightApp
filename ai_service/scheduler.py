"""Bộ sinh lịch suất chiếu mô phỏng (Scheduler) cho CineSight.
Chỉ dùng thư viện chuẩn: datetime, hashlib, random.
Hàm thuần túy, không phụ thuộc CSDL bên ngoài, không gọi mạng.
"""
import datetime
from datetime import date, datetime as dt_cls, timedelta, timezone
import hashlib
import random
import sys

# Múi giờ chuẩn Việt Nam UTC+7
TZ_VN = timezone(timedelta(hours=7))


class SchedulerConfig:
    """Cấu hình tham số sinh lịch tập trung, không dùng số cứng rải rác."""
    def __init__(
        self,
        ROOMS=None,
        OPEN_MIN=510,             # 08:30
        ROOM_OFFSET_MIN=None,
        LAST_START_MIN=1350,      # 22:30
        GAP_MIN=15,               # Nghỉ giữa 2 suất 15 phút
        ALLOW_PAST_MIDNIGHT=True,
        MIN_RUNTIME=60,
        MAX_RUNTIME=240,
        WINDOW_DAYS=90,
        NEW_MOVIE_DAYS=14,
        NEW_WEIGHT=3.0,
        OLD_WEIGHT=1.0,
        TZ=None,
        DEFAULT_DAYS=7,
    ):
        self.ROOMS = list(ROOMS) if ROOMS is not None else ["room1", "room2", "room3", "room4"]
        self.OPEN_MIN = OPEN_MIN
        self.ROOM_OFFSET_MIN = dict(ROOM_OFFSET_MIN) if ROOM_OFFSET_MIN is not None else {
            "room1": 0,
            "room2": 10,
            "room3": 25,
            "room4": 45,
        }
        self.LAST_START_MIN = LAST_START_MIN
        self.GAP_MIN = GAP_MIN
        self.ALLOW_PAST_MIDNIGHT = ALLOW_PAST_MIDNIGHT
        self.MIN_RUNTIME = MIN_RUNTIME
        self.MAX_RUNTIME = MAX_RUNTIME
        self.WINDOW_DAYS = WINDOW_DAYS
        self.NEW_MOVIE_DAYS = NEW_MOVIE_DAYS
        self.NEW_WEIGHT = NEW_WEIGHT
        self.OLD_WEIGHT = OLD_WEIGHT
        self.TZ = TZ or TZ_VN
        self.DEFAULT_DAYS = DEFAULT_DAYS


# Cấu hình mặc định toàn hệ thống
DEFAULT_CONFIG = SchedulerConfig()


def ceil5(m: int) -> int:
    """Làm tròn lên bội số gần nhất của 5 phút."""
    return ((m + 4) // 5) * 5


def seed_for(date_str: str, room_id: str) -> int:
    """Sinh seed số nguyên xác định (deterministic) 64-bit từ SHA256.
    Tuyệt đối không dùng hash() của Python vì hash() đổi giá trị ngẫu nhiên mỗi lần chạy."""
    h = hashlib.sha256(f"{date_str}|{room_id}".encode("utf-8")).hexdigest()
    return int(h[:16], 16)


def minutes_to_hhmm(m: int) -> str:
    """Chuyển số phút từ 00:00 sang chuỗi HH:mm (chỉ dùng cho giờ bắt đầu < 1440)."""
    return f"{m // 60:02d}:{m % 60:02d}"


def normalize_movie(row_or_dict) -> dict:
    """Chuẩn hóa dữ liệu phim từ sqlite3.Row hoặc dict thành dict thống nhất:
    {"id", "title", "runtime", "release_date", "is_active"}.
    """
    d = dict(row_or_dict)
    m_id = d.get("id")

    # Ưu tiên: title_override > title_vi > title_original > Phim #id
    title_override = d.get("title_override")
    title_vi = d.get("title_vi")
    title_orig = d.get("title_original")
    if title_override:
        title = title_override
    elif title_vi:
        title = title_vi
    elif title_orig:
        title = title_orig
    else:
        title = f"Phim #{m_id}"

    # Thời lượng: runtime_override > runtime_min
    runtime_override = d.get("runtime_override")
    runtime_min = d.get("runtime_min")
    if runtime_override is not None and runtime_override > 0:
        runtime = int(runtime_override)
    elif runtime_min is not None:
        try:
            runtime = int(runtime_min)
        except (ValueError, TypeError):
            runtime = 0
    else:
        runtime = 0

    # Ngày khởi chiếu: parse sang datetime.date
    raw_rel = d.get("release_date")
    rel_date = None
    if raw_rel:
        try:
            rel_date = date.fromisoformat(str(raw_rel)[:10])
        except (ValueError, TypeError):
            rel_date = None

    is_active = bool(d.get("is_active", 1))

    return {
        "id": m_id,
        "title": title,
        "runtime": runtime,
        "release_date": rel_date,
        "is_active": is_active,
    }


def is_eligible(movie: dict, day: date, is_active: bool, cfg: SchedulerConfig) -> bool:
    """Kiểm tra phim có đủ điều kiện xếp lịch cho ngày `day` không:
    - is_active là True
    - runtime là số nguyên và MIN_RUNTIME <= runtime <= MAX_RUNTIME
    - release_date khác None
    - release_date <= day <= release_date + WINDOW_DAYS
    """
    if not is_active:
        return False
    runtime = movie.get("runtime")
    if not isinstance(runtime, int) or not (cfg.MIN_RUNTIME <= runtime <= cfg.MAX_RUNTIME):
        return False
    rel_date = movie.get("release_date")
    if rel_date is None or not isinstance(rel_date, date):
        return False
    # Phim đã khởi chiếu và chưa quá WINDOW_DAYS
    if not (rel_date <= day <= rel_date + timedelta(days=cfg.WINDOW_DAYS)):
        return False
    return True


def filter_eligible(movies: list, day: date, cfg: SchedulerConfig) -> list:
    """Lọc danh sách phim đủ điều kiện xếp lịch cho ngày `day` và sắp xếp theo ID tăng dần."""
    eligible = []
    for m in movies:
        norm = normalize_movie(m)
        if is_eligible(norm, day, norm["is_active"], cfg):
            eligible.append(norm)
    eligible.sort(key=lambda x: x["id"])
    return eligible


def build_room_schedule(day: date, room_id: str, eligible: list, cfg: SchedulerConfig) -> list:
    """Xây dựng lịch chiếu chi tiết cho 1 phòng trong ngày `day` bằng thuật toán gieo hạt xác định."""
    if not eligible:
        return []

    # Khởi tạo RNG với seed cố định
    rng = random.Random(seed_for(day.isoformat(), room_id))
    used = {m["id"]: 0 for m in eligible}
    prev_id = None
    result = []

    # Giờ bắt đầu suất đầu tiên của phòng
    offset = cfg.ROOM_OFFSET_MIN.get(room_id, 0)
    start = ceil5(cfg.OPEN_MIN + offset)

    while start <= cfg.LAST_START_MIN:
        # Không lặp lại cùng một phim ở 2 suất liên tiếp (nếu có từ 2 phim trở lên)
        candidates = [m for m in eligible if not (len(eligible) > 1 and m["id"] == prev_id)]
        if not candidates:
            candidates = eligible

        weights = []
        for m in candidates:
            age = (day - m["release_date"]).days
            base = cfg.NEW_WEIGHT if age <= cfg.NEW_MOVIE_DAYS else cfg.OLD_WEIGHT
            weights.append(base / (1 + used[m["id"]]))

        movie = rng.choices(candidates, weights=weights, k=1)[0]
        end_min = start + movie["runtime"]

        # Nếu không cho phép kết thúc sau 00:00 (1440 phút) thì dừng
        if (not cfg.ALLOW_PAST_MIDNIGHT) and end_min > 1440:
            break

        result.append({
            "room_id": room_id,
            "movie_id": movie["id"],
            "title": movie["title"],
            "runtime": movie["runtime"],
            "start_min": start,
            "end_min": end_min,
            "show_id": f"{day.isoformat()}T{minutes_to_hhmm(start)}",
        })

        used[movie["id"]] += 1
        prev_id = movie["id"]
        start = ceil5(end_min + cfg.GAP_MIN)

    return result


def build_day_schedule(day: date, rooms: list, movies_rows: list, cfg: SchedulerConfig) -> dict:
    """Xây dựng lịch chiếu toàn cụm rạp cho ngày `day`."""
    eligible = filter_eligible(movies_rows, day, cfg)
    day_schedule = {}
    for room_id in rooms:
        day_schedule[room_id] = build_room_schedule(day, room_id, eligible, cfg)
    return day_schedule


def to_datetimes(day: date, start_min: int, end_min: int, cfg: SchedulerConfig = None) -> tuple:
    """Chuyển đổi (start_min, end_min) thành chuỗi ISO có múi giờ cố định +07:00."""
    tz = cfg.TZ if cfg else TZ_VN
    base_dt = dt_cls(day.year, day.month, day.day, tzinfo=tz)
    start_dt = base_dt + timedelta(minutes=start_min)
    end_dt = base_dt + timedelta(minutes=end_min)
    return (
        start_dt.isoformat(timespec="seconds"),
        end_dt.isoformat(timespec="seconds"),
    )


# ==============================================================================
# LỚP LƯU DỮ LIỆU CSDL (Nhận conn từ ngoài, hỗ trợ kiểm thử DB in-memory)
# ==============================================================================

def load_movie_rows(conn) -> list:
    """Đọc toàn bộ danh sách phim từ bảng movies trong SQLite."""
    cursor = conn.cursor()
    cursor.execute("""
        SELECT id, source, tmdb_id, title_vi, title_original, release_date,
               release_date_source, runtime_min, poster_path, backdrop_path,
               popularity, title_override, runtime_override, is_active,
               fetched_at, created_at, updated_at
        FROM movies
    """)
    cols = [col[0] for col in cursor.description]
    rows = cursor.fetchall()
    return [dict(zip(cols, r)) for r in rows]


ALLOWED_TABLES = frozenset({"showtimes"})


def validate_table_name(table_name: str) -> str:
    """Xác thực tên bảng đích phải nằm trong whitelist cho phép để ngăn ngừa SQL Injection."""
    if table_name not in ALLOWED_TABLES:
        allowed = ", ".join(sorted(list(ALLOWED_TABLES)))
        raise ValueError(
            f"Tên bảng '{table_name}' không được phép. Chỉ chấp nhận một trong các bảng sau: [{allowed}]"
        )
    return table_name


def day_has_showtimes(conn, day: date, table_name: str = "showtimes") -> bool:
    """Kiểm tra ngày `day` đã có bất kỳ suất chiếu nào chưa (kể cả đã hủy).
    True nếu > 0 (kích hoạt luật đóng băng không ghi đè)."""
    validate_table_name(table_name)
    cursor = conn.cursor()
    pattern = f"{day.isoformat()}T%"
    cursor.execute(f"SELECT COUNT(*) FROM {table_name} WHERE show_id LIKE ?", (pattern,))
    count = cursor.fetchone()[0]
    return count > 0


def persist_day(conn, day: date, day_schedule: dict, created_at_iso: str, cfg: SchedulerConfig = None, table_name: str = "showtimes") -> int:
    """Ghi toàn bộ lịch chiếu của 1 ngày vào SQLite trong đúng 1 transaction duy nhất.
    Nếu có bất kỳ lỗi nào xảy ra (kể cả vi phạm UNIQUE), rollback 100% không để lại dữ liệu dở dang.
    """
    validate_table_name(table_name)
    cfg = cfg or DEFAULT_CONFIG
    cursor = conn.cursor()
    rows_to_insert = []

    for room_id, shows in day_schedule.items():
        for s in shows:
            start_at, end_at = to_datetimes(day, s["start_min"], s["end_min"], cfg)
            rows_to_insert.append((
                s["room_id"],
                s["movie_id"],
                s["show_id"],
                start_at,
                end_at,
                "scheduled",
                created_at_iso,
            ))

    try:
        cursor.execute("BEGIN TRANSACTION")
        cursor.executemany(f"""
            INSERT INTO {table_name}
            (room_id, movie_id, show_id, start_at, end_at, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, rows_to_insert)
        conn.commit()
        return len(rows_to_insert)
    except Exception as exc:
        conn.rollback()
        raise exc


def run_for_day(conn, day: date, rooms: list, cfg: SchedulerConfig = None, write: bool = False, table_name: str = "showtimes") -> dict:
    """Điều phối sinh lịch cho 1 ngày theo 4 trạng thái:
    - 'skipped': Ngày đã có suất chiếu trong CSDL (bảo vệ đóng băng)
    - 'empty': Không có phim nào đủ điều kiện khởi chiếu
    - 'dry': Lập lịch mô phỏng thành công, không ghi DB
    - 'written': Đã ghi thành công vào CSDL
    """
    validate_table_name(table_name)
    cfg = cfg or DEFAULT_CONFIG

    # 1. Kiểm tra đóng băng ngày đã có lịch
    if day_has_showtimes(conn, day, table_name=table_name):
        return {"status": "skipped", "count": 0, "schedule": {}}

    # 2. Đọc phim và lọc phim đủ điều kiện
    movies = load_movie_rows(conn)
    eligible = filter_eligible(movies, day, cfg)
    if not eligible:
        return {"status": "empty", "count": 0, "schedule": {}}

    # 3. Xây dựng lịch chiếu cho từng phòng
    day_schedule = {}
    total_shows = 0
    for room_id in rooms:
        shows = build_room_schedule(day, room_id, eligible, cfg)
        day_schedule[room_id] = shows
        total_shows += len(shows)

    # 4. Chế độ xem thử (dry-run)
    if not write:
        return {"status": "dry", "count": total_shows, "schedule": day_schedule}

    # 5. Chế độ ghi thật (persist)
    created_at_iso = dt_cls.now(cfg.TZ).isoformat(timespec="seconds")
    persist_day(conn, day, day_schedule, created_at_iso, cfg=cfg, table_name=table_name)
    return {"status": "written", "count": total_shows, "schedule": day_schedule}


# ==============================================================================
# AUTO-SCHEDULER V2: HỆ THỐNG TỰ ĐỘNG XẾP LỊCH THEO 7 QUY TẮC NGHIỆP VỤ RẠP
# ==============================================================================

AUTO_SCHEDULE_RULES_CATALOG = [
    {
        "code": "R1",
        "title": "Lọc Phim & Phòng khả dụng",
        "summary": "Chỉ xếp phim đang bật hoạt động (is_active=1), thời lượng 60–240p, trong hạn chiếu [release_date..end_date]; chỉ xếp vào phòng trạng thái Hoạt động (bỏ qua phòng Bảo trì/Tạm đóng).",
    },
    {
        "code": "R2",
        "title": "Khung giờ vận hành & Lưới 5 phút",
        "summary": "Mở cửa từ 08:30, suất cuối bắt đầu không quá 22:30 (có thể tùy chỉnh). Mọi mốc giờ bắt đầu tự động làm tròn bội số 5 phút.",
    },
    {
        "code": "R3",
        "title": "Khoảng nghỉ dọn phòng bắt buộc (Turnover Gap)",
        "summary": "Giữa 2 suất liên tiếp trong cùng phòng cách nhau tối thiểu 15 phút (tùy chỉnh 10–30p) để dọn vệ sinh và chuẩn bị trước lượt quét AI T−3 của suất kế tiếp.",
    },
    {
        "code": "R4",
        "title": "Giãn cách đa phòng chống ùn tắc (Cross-Room Stagger)",
        "summary": "Mỗi phòng lệch giờ khởi điểm (+0p, +10p, +25p, +45p...) tránh dồn khách cửa soát vé QR; cùng 1 phim ở 2 phòng khác nhau phải cách giờ khởi chiếu ít nhất 30 phút.",
    },
    {
        "code": "R5",
        "title": "Phân bổ theo Trọng số Ưu tiên & Độ hot",
        "summary": "Điểm ưu tiên = (W_hạng × W_mới × W_độ_hot × W_khung_giờ × W_phòng) / (1 + 0.85 × số_suất_đã_xếp). Phim Bom tấn & phim mới ≤14 ngày có nhiều suất hơn nhưng vẫn giảm dần để đa dạng lịch.",
    },
    {
        "code": "R6",
        "title": "Khớp Khung Giờ vàng, Độ tuổi & Sức chứa phòng",
        "summary": "Giờ vàng (18:00–22:00) ưu tiên ×2.0 cho phim Bom tấn/độ hot cao vào phòng lớn nhất; sáng–chiều ưu tiên Hoạt hình/Gia đình (P/K); hạn chế Kinh dị/T18 suất sáng sớm và hạn chế phim thiếu nhi sau 20:30.",
    },
    {
        "code": "R7",
        "title": "Chống lặp liên tiếp & Bảo vệ tuyệt đối suất đã bán vé",
        "summary": "Không xếp 2 suất trùng 1 phim liền nhau trong cùng phòng. Mọi suất đã phát sinh vé soát, cảnh báo AI hoặc sự cố đều bị ĐÓNG BĂNG bảo vệ 100%.",
    },
]


def _load_rich_movies(conn) -> list:
    cursor = conn.cursor()
    cols_info = [r[1] for r in cursor.execute("PRAGMA table_info(movies)").fetchall()]
    want_cols = [
        "id", "source", "tmdb_id", "title_vi", "title_original", "release_date",
        "runtime_min", "popularity", "title_override", "runtime_override", "is_active",
        "genres", "age_rating", "format_type", "vote_average", "end_date", "priority_tier",
    ]
    sel = [c for c in want_cols if c in cols_info]
    rows = cursor.execute(f"SELECT {', '.join(sel)} FROM movies").fetchall()
    return [dict(zip(sel, r)) for r in rows]


def _normalize_rich_movie(raw: dict) -> dict:
    base = normalize_movie(raw)
    end_d = None
    raw_end = raw.get("end_date")
    if raw_end:
        try:
            end_d = date.fromisoformat(str(raw_end)[:10])
        except (ValueError, TypeError):
            end_d = None
    base["end_date"] = end_d
    base["popularity"] = float(raw.get("popularity") or 0.0)
    base["vote_average"] = float(raw.get("vote_average") or 0.0)
    base["genres"] = str(raw.get("genres") or "").strip()
    base["age_rating"] = str(raw.get("age_rating") or "P").strip().upper()
    base["format_type"] = str(raw.get("format_type") or "2D Phụ đề").strip() or "2D Phụ đề"
    base["priority_tier"] = str(raw.get("priority_tier") or "standard").strip().lower()
    if base["priority_tier"] not in ("blockbuster", "standard", "limited"):
        base["priority_tier"] = "standard"
    return base


def _is_rich_movie_eligible(m: dict, day: date, cfg: SchedulerConfig) -> bool:
    if not m["is_active"]:
        return False
    rt = m.get("runtime")
    if not isinstance(rt, int) or not (cfg.MIN_RUNTIME <= rt <= cfg.MAX_RUNTIME):
        return False
    rel = m.get("release_date")
    if rel is None:
        return False
    if day < rel:
        return False
    end_d = m.get("end_date")
    if end_d is not None:
        return day <= end_d
    return day <= rel + timedelta(days=cfg.WINDOW_DAYS)


def _compute_movie_slot_score(
    m: dict,
    day: date,
    start_min: int,
    room_seats: int,
    max_room_seats: int,
    used_today: int,
    max_pop: float,
    cfg: SchedulerConfig,
    prime_time_boost: bool,
    near_same_movie_in_other_room: bool,
) -> tuple[float, list[str]]:
    """Tính điểm ưu tiên minh bạch cho phim m tại mốc start_min ở phòng có room_seats ghế."""
    reasons = []
    tier = m.get("priority_tier", "standard")
    w_tier = {"blockbuster": 2.5, "standard": 1.2, "limited": 0.6}.get(tier, 1.2)
    if tier == "blockbuster":
        reasons.append("Bom tấn (×2.5)")

    age_days = max(0, (day - m["release_date"]).days) if m.get("release_date") else 999
    w_fresh = 1.8 if age_days <= cfg.NEW_MOVIE_DAYS else 1.0
    if age_days <= cfg.NEW_MOVIE_DAYS:
        reasons.append("Phim mới ≤14 ngày (×1.8)")

    norm_pop = (m.get("popularity", 0.0) / max_pop) if max_pop > 0 else 0.0
    w_pop = 1.0 + norm_pop

    genres_l = (m.get("genres") or "").lower()
    age_r = (m.get("age_rating") or "P").upper()
    is_family = (age_r in ("P", "K")) or ("hoạt hình" in genres_l) or ("gia đình" in genres_l)
    is_horror_18 = (age_r == "T18") or ("kinh dị" in genres_l)

    w_slot = 1.0
    w_room = 1.0
    if prime_time_boost:
        if 1080 <= start_min <= 1320:  # 18:00 - 22:00 Giờ vàng
            if tier == "blockbuster" or norm_pop >= 0.55:
                w_slot = 2.0
                reasons.append("Giờ vàng (×2.0)")
                if room_seats >= max_room_seats and max_room_seats > 0:
                    w_room = 1.35
                    reasons.append("Phòng lớn")
            elif is_family and start_min >= 1230:  # Sau 20:30 hạn chế phim thiếu nhi
                w_slot = 0.35
            elif is_horror_18 and start_min >= 1140:
                w_slot = 1.45
                reasons.append("Khung tối hợp T18/Kinh dị")
        elif start_min < 1050:  # 08:30 - 17:30 Sáng - Chiều
            if is_family:
                w_slot = 1.55
                reasons.append("Khung sáng/chiều hợp Gia đình")
            if is_horror_18 and start_min < 660:  # Trước 11:00 sáng
                w_slot = 0.25

    stagger_penalty = 0.08 if near_same_movie_in_other_room else 1.0
    score = (w_tier * w_fresh * w_pop * w_slot * w_room * stagger_penalty) / (1.0 + 0.85 * used_today)
    return max(0.001, score), reasons


def build_smart_day_schedule(
    day: date,
    rooms_info: list[dict],
    movies_rows: list[dict],
    cfg: SchedulerConfig = None,
    locked_by_room: dict = None,
    prime_time_boost: bool = True,
    cross_room_stagger_min: int = 30,
    selected_movie_ids: list = None,
) -> dict:
    """Bộ xếp lịch thông minh v2 tuân thủ 7 quy tắc (R1..R7) và đóng gói mượt quanh các suất bị khóa."""
    cfg = cfg or DEFAULT_CONFIG
    locked_by_room = locked_by_room or {}
    sel_ids = {int(x) for x in selected_movie_ids} if selected_movie_ids else None

    eligible = []
    for raw in movies_rows:
        m = _normalize_rich_movie(raw)
        if sel_ids is not None and int(m["id"]) not in sel_ids:
            continue
        if _is_rich_movie_eligible(m, day, cfg):
            eligible.append(m)
    eligible.sort(key=lambda x: (-x["popularity"], x["id"]))

    if not eligible or not rooms_info:
        return {"new_by_room": {r["id"]: [] for r in rooms_info}, "eligible_count": len(eligible)}

    max_pop = max((m["popularity"] for m in eligible), default=1.0) or 1.0
    max_room_seats = max((int(r.get("total_seats") or 136) for r in rooms_info), default=136)

    # Sắp xếp phòng ưu tiên phòng lớn trước để phân bổ Giờ vàng tối ưu
    ordered_rooms = sorted(rooms_info, key=lambda r: (-int(r.get("total_seats") or 0), r["id"]))

    # Theo dõi tần suất sử dụng toàn cụm rạp trong ngày và mốc giờ mỗi phim đã xếp ở các phòng khác
    global_used = {int(m["id"]): 0 for m in eligible}
    movie_starts_global: dict[int, list[int]] = {}
    for rid, l_shows in locked_by_room.items():
        for ls in l_shows:
            mid = int(ls["movie_id"])
            global_used[mid] = global_used.get(mid, 0) + 1
            movie_starts_global.setdefault(mid, []).append(int(ls["start_min"]))

    new_by_room = {r["id"]: [] for r in rooms_info}

    for r_idx, room in enumerate(ordered_rooms):
        rid = room["id"]
        room_seats = int(room.get("total_seats") or 136)
        rng = random.Random(seed_for(f"v2|{day.isoformat()}", rid))

        # Tính độ lệch khởi điểm theo phòng (hỗ trợ cả room5+)
        default_offsets = {
            "room1": 0, "room2": 10, "room3": 25, "room4": 45,
        }
        offset = cfg.ROOM_OFFSET_MIN.get(rid, default_offsets.get(rid, (r_idx * 15) % 50))
        room_open = ceil5(cfg.OPEN_MIN + offset)

        locked = sorted(locked_by_room.get(rid, []), key=lambda x: x["start_min"])

        # Dựng các khoảng thời gian trống (free windows) giữa các suất bị khóa
        windows = []
        cursor_min = room_open
        prev_locked_mid = None
        for ls in locked:
            win_end = ls["start_min"] - cfg.GAP_MIN
            if cursor_min <= min(win_end, cfg.LAST_START_MIN):
                windows.append((cursor_min, win_end, prev_locked_mid, int(ls["movie_id"])))
            cursor_min = max(cursor_min, ceil5(ls["end_min"] + cfg.GAP_MIN))
            prev_locked_mid = int(ls["movie_id"])
        if cursor_min <= cfg.LAST_START_MIN:
            windows.append((cursor_min, None, prev_locked_mid, None))

        room_new_shows = []
        for win_start, win_hard_end, before_mid, after_mid in windows:
            cur_t = ceil5(win_start)
            prev_mid = before_mid

            while cur_t <= cfg.LAST_START_MIN:
                # Lọc các phim nhét vừa khung trống hiện tại
                fitting = []
                for m in eligible:
                    end_t = cur_t + m["runtime"]
                    if win_hard_end is not None and end_t > win_hard_end:
                        continue
                    if (not cfg.ALLOW_PAST_MIDNIGHT) and end_t > 1440:
                        continue
                    fitting.append(m)
                if not fitting:
                    break

                # R7: Tránh lặp cùng phim với suất liền trước (và liền sau nếu là suất cuối khít khung)
                non_repeat = [m for m in fitting if not (len(fitting) > 1 and int(m["id"]) == prev_mid)]
                candidates = non_repeat or fitting
                if after_mid is not None and len(candidates) > 1:
                    # Nếu sau suất này không nhét thêm được suất nào nữa thì tránh trùng after_mid
                    min_rt = min(m["runtime"] for m in eligible)
                    avoid_after = [
                        m for m in candidates
                        if not (
                            ceil5(cur_t + m["runtime"] + cfg.GAP_MIN) + min_rt > win_hard_end
                            and int(m["id"]) == after_mid
                        )
                    ]
                    if avoid_after:
                        candidates = avoid_after

                # Chấm điểm từng ứng viên theo R4 + R5 + R6
                scored = []
                for m in candidates:
                    mid = int(m["id"])
                    other_starts = movie_starts_global.get(mid, [])
                    near_other = any(abs(cur_t - st) < cross_room_stagger_min for st in other_starts)
                    sc, reasons = _compute_movie_slot_score(
                        m=m,
                        day=day,
                        start_min=cur_t,
                        room_seats=room_seats,
                        max_room_seats=max_room_seats,
                        used_today=global_used.get(mid, 0),
                        max_pop=max_pop,
                        cfg=cfg,
                        prime_time_boost=prime_time_boost,
                        near_same_movie_in_other_room=near_other,
                    )
                    scored.append((m, sc, reasons, near_other))

                # Chọn xác suất có trọng số trên top ứng viên (vẫn giữ determinism theo seed)
                scored.sort(key=lambda x: -x[1])
                top_pool = scored[: min(4, len(scored))]
                chosen_m, chosen_sc, chosen_reasons, _ = rng.choices(
                    top_pool, weights=[x[1] for x in top_pool], k=1
                )[0]

                end_min = cur_t + chosen_m["runtime"]
                cid = int(chosen_m["id"])
                room_new_shows.append({
                    "room_id": rid,
                    "room_name": room.get("name", rid),
                    "movie_id": cid,
                    "title": chosen_m["title"],
                    "runtime": chosen_m["runtime"],
                    "format_type": chosen_m["format_type"],
                    "age_rating": chosen_m["age_rating"],
                    "priority_tier": chosen_m["priority_tier"],
                    "start_min": cur_t,
                    "end_min": end_min,
                    "start_time": minutes_to_hhmm(cur_t),
                    "end_time": f"{(end_min % 1440) // 60:02d}:{end_min % 60:02d}",
                    "show_id": f"{day.isoformat()}T{minutes_to_hhmm(cur_t)}",
                    "score": round(chosen_sc, 2),
                    "rule_tags": chosen_reasons[:2],
                })

                global_used[cid] = global_used.get(cid, 0) + 1
                movie_starts_global.setdefault(cid, []).append(cur_t)
                prev_mid = cid
                cur_t = ceil5(end_min + cfg.GAP_MIN)

        new_by_room[rid] = room_new_shows

    return {"new_by_room": new_by_room, "eligible_count": len(eligible)}


def auto_schedule_days(
    conn,
    start_date: date,
    days: int = 1,
    cfg: SchedulerConfig = None,
    mode: str = "fill_empty",
    selected_movie_ids: list = None,
    room_ids: list = None,
    prime_time_boost: bool = True,
    cross_room_stagger_min: int = 30,
    write: bool = False,
) -> dict:
    """Điều phối Tự động Xếp lịch v2 (Dry-Run Preview hoặc Ghi thật vào SQLite).
    - mode='fill_empty': giữ nguyên 100% suất đang có, chỉ lấp kín các khoảng trống hợp lệ.
    - mode='rebuild_unlocked': giữ nguyên (đóng băng) các suất đã có vé/cảnh báo/sự cố; xếp mới toàn bộ các suất còn lại.
    """
    from movies_repo import _row_minutes_range, check_showtime_has_records

    cfg = cfg or DEFAULT_CONFIG
    days = max(1, min(14, int(days or 1)))
    clean_mode = "rebuild_unlocked" if str(mode or "").strip().lower() == "rebuild_unlocked" else "fill_empty"

    cursor = conn.cursor()
    room_rows = cursor.execute(
        "SELECT id, name, total_seats, status, screen_type FROM rooms WHERE status = 'active' ORDER BY id ASC"
    ).fetchall()
    active_rooms = [
        {"id": r[0], "name": r[1], "total_seats": int(r[2] or 136), "status": r[3], "screen_type": r[4]}
        for r in room_rows
    ]
    if room_ids:
        allow_r = set(room_ids)
        active_rooms = [r for r in active_rooms if r["id"] in allow_r]

    movies_rows = _load_rich_movies(conn)
    now_iso = dt_cls.now(cfg.TZ).isoformat(timespec="seconds")

    days_report = []
    total_inserted = 0
    total_frozen = 0
    total_replaced = 0
    movie_totals = {}
    room_totals = {r["id"]: {"room_id": r["id"], "room_name": r["name"], "new_shows": 0, "kept_shows": 0} for r in active_rooms}

    for offset_day in range(days):
        cur_day = start_date + timedelta(days=offset_day)
        day_iso = cur_day.isoformat()

        # Đọc toàn bộ suất hiện có trong ngày
        ex_rows = cursor.execute(
            """
            SELECT s.id, s.room_id, s.movie_id, s.show_id, s.start_at, s.end_at,
                   m.title_override, m.title_vi, m.title_original
            FROM showtimes s
            JOIN movies m ON s.movie_id = m.id
            WHERE s.status = 'scheduled' AND substr(s.start_at, 1, 10) = ?
            ORDER BY s.start_at ASC
            """,
            (day_iso,),
        ).fetchall()

        locked_by_room = {r["id"]: [] for r in active_rooms}
        replaceable_ids = []
        active_room_set = {r["id"] for r in active_rooms}

        for er in ex_rows:
            s_db_id, rid, mid, sid, sat, eat, t_ov, t_vi, t_or = er
            if rid not in active_room_set:
                continue
            s_min, e_min = _row_minutes_range(sat, eat, day_iso)
            item = {
                "id": int(s_db_id),
                "room_id": rid,
                "movie_id": int(mid),
                "show_id": sid,
                "title": t_ov or t_vi or t_or,
                "start_min": s_min,
                "end_min": e_min,
                "start_time": minutes_to_hhmm(s_min),
                "end_time": f"{(e_min % 1440) // 60:02d}:{e_min % 60:02d}",
            }
            if clean_mode == "fill_empty":
                locked_by_room[rid].append(item)
            else:
                # Kiểm tra dữ liệu liên kết tickets/alerts/incidents trên chính conn hiện tại
                t_c = cursor.execute("SELECT COUNT(*) FROM tickets WHERE room_id = ? AND show_id = ?", (rid, sid)).fetchone()[0]
                a_c = cursor.execute("SELECT COUNT(*) FROM alerts WHERE room_id = ? AND show_id = ?", (rid, sid)).fetchone()[0]
                i_c = cursor.execute("SELECT COUNT(*) FROM incidents WHERE room_id = ? AND show_id = ?", (rid, sid)).fetchone()[0]
                if t_c > 0 or a_c > 0 or i_c > 0:
                    item["locked_reason"] = f"{t_c} vé / {a_c} cảnh báo"
                    locked_by_room[rid].append(item)
                else:
                    replaceable_ids.append(int(s_db_id))

        plan = build_smart_day_schedule(
            day=cur_day,
            rooms_info=active_rooms,
            movies_rows=movies_rows,
            cfg=cfg,
            locked_by_room=locked_by_room,
            prime_time_boost=prime_time_boost,
            cross_room_stagger_min=cross_room_stagger_min,
            selected_movie_ids=selected_movie_ids,
        )
        new_by_room = plan["new_by_room"]
        day_new_count = sum(len(v) for v in new_by_room.values())
        day_frozen_count = sum(len(v) for v in locked_by_room.values())

        if write:
            try:
                cursor.execute("BEGIN TRANSACTION")
                if replaceable_ids:
                    placeholders = ",".join("?" for _ in replaceable_ids)
                    cursor.execute(f"DELETE FROM showtimes WHERE id IN ({placeholders})", tuple(replaceable_ids))

                inserts = []
                for rid, shows in new_by_room.items():
                    for s in shows:
                        sat, eat = to_datetimes(cur_day, s["start_min"], s["end_min"], cfg)
                        # Dọn bản ghi cancelled cũ trùng khóa (nếu không có tickets/alerts)
                        old_c = cursor.execute(
                            "SELECT id FROM showtimes WHERE room_id = ? AND show_id = ? AND status = 'cancelled'",
                            (rid, s["show_id"]),
                        ).fetchone()
                        if old_c:
                            t_c = cursor.execute("SELECT COUNT(*) FROM tickets WHERE room_id = ? AND show_id = ?", (rid, s["show_id"])).fetchone()[0]
                            if t_c == 0:
                                cursor.execute("DELETE FROM showtimes WHERE id = ?", (old_c[0],))
                        inserts.append((
                            rid,
                            s["movie_id"],
                            s["show_id"],
                            sat,
                            eat,
                            "scheduled",
                            s.get("format_type", "2D Phụ đề"),
                            "auto",
                            None,
                            now_iso,
                            now_iso,
                        ))
                if inserts:
                    cursor.executemany(
                        """
                        INSERT OR IGNORE INTO showtimes
                        (room_id, movie_id, show_id, start_at, end_at, status, format_type, scheduling_source, edit_reason, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        inserts,
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

        total_inserted += day_new_count
        total_frozen += day_frozen_count
        total_replaced += len(replaceable_ids)

        for rid, shows in new_by_room.items():
            room_totals[rid]["new_shows"] += len(shows)
            room_totals[rid]["kept_shows"] += len(locked_by_room.get(rid, []))
            for s in shows:
                key = s["title"]
                if key not in movie_totals:
                    movie_totals[key] = {
                        "movie_id": s["movie_id"],
                        "title": key,
                        "priority_tier": s.get("priority_tier", "standard"),
                        "new_shows": 0,
                        "prime_time_shows": 0,
                    }
                movie_totals[key]["new_shows"] += 1
                if 1080 <= s["start_min"] <= 1320:
                    movie_totals[key]["prime_time_shows"] += 1

        days_report.append({
            "date": day_iso,
            "eligible_movies_count": plan["eligible_count"],
            "new_shows_count": day_new_count,
            "frozen_shows_count": day_frozen_count,
            "replaced_shows_count": len(replaceable_ids),
            "rooms": {
                r["id"]: {
                    "room_name": r["name"],
                    "kept": locked_by_room.get(r["id"], []),
                    "planned": new_by_room.get(r["id"], []),
                }
                for r in active_rooms
            },
        })

    return {
        "status": "written" if write else "preview",
        "mode": clean_mode,
        "start_date": start_date.isoformat(),
        "days": days,
        "total_new_shows": total_inserted,
        "total_frozen_shows": total_frozen,
        "total_replaced_shows": total_replaced,
        "active_rooms_count": len(active_rooms),
        "movie_summary": sorted(movie_totals.values(), key=lambda x: (-x["new_shows"], x["title"])),
        "room_summary": list(room_totals.values()),
        "days_report": days_report,
        "rules_catalog": AUTO_SCHEDULE_RULES_CATALOG,
    }

