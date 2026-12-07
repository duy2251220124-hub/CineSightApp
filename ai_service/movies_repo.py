"""Repository thao tác dữ liệu movies và showtimes trong SQLite.
Chỉ sử dụng thư viện chuẩn: sqlite3, os, datetime, json.

Tuân thủ:
- Tên hiệu lực: override > title_vi > title_original
- Thời lượng hiệu lực: override > runtime_min
- Đồng bộ KHÔNG BAO GIỜ ghi đè: title_override, runtime_override, is_active
- Bảo vệ dữ liệu: kiểm tra liên kết với tickets và incidents trước khi hủy suất.
"""
import glob
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

TZ_VN = timezone(timedelta(hours=7))
DEFAULT_DB_PATH = os.environ.get("CINESIGHT_DB_PATH") or os.path.join(os.path.dirname(__file__), "cinesight.db")
VALID_AGE_RATINGS = ("P", "K", "T13", "T16", "T18")
VALID_PRIORITY_TIERS = ("blockbuster", "standard", "limited")
VALID_FORMAT_TYPES = ("2D Phụ đề", "2D Lồng tiếng", "3D Phụ đề", "3D Lồng tiếng", "IMAX 2D", "IMAX 3D")


class ConflictError(Exception):
    """Lỗi xung đột nghiệp vụ (trùng khung giờ, thiếu nghỉ dọn phòng, suất đã bán vé)."""
    def __init__(self, message, details=None):
        super().__init__(message)
        self.details = details or {}


def get_connection(db_path=None):
    path = db_path or DEFAULT_DB_PATH
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _table_columns(cursor, table):
    return [r[1] for r in cursor.execute(f"PRAGMA table_info({table})")]


def init_movies_tables(db_path=None):
    """Khởi tạo bảng movies và showtimes (idempotent, CREATE TABLE IF NOT EXISTS).

    Nếu phát hiện CSDL cũ (bảng showtimes kiểu cũ có cột movie_name, hoặc còn showtimes_v2)
    thì dừng và yêu cầu chạy công cụ di trú: ai_service/tools/migrate_unify_showtimes.py
    """
    conn = get_connection(db_path)
    try:
        cursor = conn.cursor()
        legacy_cols = _table_columns(cursor, "showtimes")
        has_v2 = bool(_table_columns(cursor, "showtimes_v2"))
        if "movie_name" in legacy_cols or has_v2:
            raise RuntimeError(
                "CSDL còn cấu trúc cũ (showtimes kiểu cũ / showtimes_v2). "
                "Hãy chạy: python tools/migrate_unify_showtimes.py"
            )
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

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_movies_active ON movies(is_active)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_movies_tmdb_id ON movies(tmdb_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_showtimes_room_date ON showtimes(room_id, start_at)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_showtimes_show_id ON showtimes(show_id)")

        # Di trú bổ sung cột mới an toàn (idempotent)
        m_cols = _table_columns(cursor, "movies")
        for col_def in (
            ("genres", "TEXT DEFAULT ''"),
            ("age_rating", "TEXT DEFAULT 'P'"),
            ("format_type", "TEXT DEFAULT '2D Phụ đề'"),
            ("overview", "TEXT DEFAULT ''"),
            ("vote_average", "REAL DEFAULT 0.0"),
            ("original_language", "TEXT DEFAULT ''"),
            ("end_date", "TEXT NULL"),
            ("priority_tier", "TEXT DEFAULT 'standard'"),
            ("notes", "TEXT DEFAULT ''"),
        ):
            if col_def[0] not in m_cols:
                cursor.execute(f"ALTER TABLE movies ADD COLUMN {col_def[0]} {col_def[1]}")

        s_cols = _table_columns(cursor, "showtimes")
        for col_def in (
            ("format_type", "TEXT NULL"),
            ("scheduling_source", "TEXT DEFAULT 'auto'"),
            ("edit_reason", "TEXT NULL"),
            ("updated_at", "TEXT NULL"),
        ):
            if col_def[0] not in s_cols:
                cursor.execute(f"ALTER TABLE showtimes ADD COLUMN {col_def[0]} {col_def[1]}")

        conn.commit()
    finally:
        conn.close()
    # Bồi đắp metadata (thể loại, mô tả, điểm TMDB) từ snapshot cục bộ nếu còn trống
    try:
        backfill_movies_metadata_from_snapshots(db_path=db_path)
    except Exception:
        pass


def backfill_movies_metadata_from_snapshots(db_path=None):
    """Bồi đắp genres, overview, vote_average, original_language, age_rating và priority_tier
    từ các file snapshot TMDB có sẵn (chỉ điền ô còn trống, không ghi đè chỉnh sửa của quản lý)."""
    raw_dir = os.path.join(os.path.dirname(__file__), "data_raw")
    snapshots = sorted(glob.glob(os.path.join(raw_dir, "tmdb_sync_*.json")))
    if not snapshots:
        return 0
    details_by_tmdb = {}
    for snap in snapshots:
        try:
            with open(snap, "r", encoding="utf-8") as f:
                data = json.load(f)
            for k, v in (data.get("movie_details") or {}).items():
                details_by_tmdb[int(k)] = v
        except Exception:
            continue

    conn = get_connection(db_path)
    updated = 0
    try:
        cursor = conn.cursor()
        rows = cursor.execute(
            "SELECT id, tmdb_id, popularity, genres, overview, vote_average, original_language, age_rating, priority_tier FROM movies"
        ).fetchall()
        for r in rows:
            mid = r["id"]
            tid = r["tmdb_id"]
            det = details_by_tmdb.get(int(tid)) if tid else None

            genres = r["genres"] or ""
            overview = r["overview"] or ""
            vote_avg = float(r["vote_average"] or 0.0)
            orig_lang = r["original_language"] or ""
            age_rating = r["age_rating"] or "P"
            priority_tier = r["priority_tier"] or "standard"
            changed = False

            if det:
                if not genres and det.get("genres"):
                    g_names = [
                        str(g.get("name") or "").replace("Phim ", "").strip()
                        for g in det.get("genres", [])
                        if g.get("name")
                    ]
                    genres = ", ".join(g_names)
                    changed = True
                if not overview and det.get("overview"):
                    overview = str(det.get("overview") or "").strip()
                    changed = True
                if vote_avg <= 0.0 and det.get("vote_average"):
                    vote_avg = round(float(det.get("vote_average")), 1)
                    changed = True
                if not orig_lang and det.get("original_language"):
                    orig_lang = str(det.get("original_language") or "").strip()
                    changed = True

            # Gán gợi ý mức ưu tiên hợp lý lần đầu dựa trên độ hot popularity
            pop = float(r["popularity"] or 0.0)
            if priority_tier == "standard" and pop >= 100.0:
                priority_tier = "blockbuster"
                changed = True
            elif priority_tier == "standard" and 0 < pop < 10.0:
                priority_tier = "limited"
                changed = True

            # Gán gợi ý nhãn độ tuổi nếu vẫn mặc định 'P' và có thể loại Kinh dị / Hành động
            if age_rating == "P" and genres:
                gl = genres.lower()
                if "kinh dị" in gl or "horror" in gl:
                    age_rating = "T18"
                    changed = True
                elif "hình sự" in gl or "gây cấn" in gl or "thriller" in gl:
                    age_rating = "T16"
                    changed = True
                elif "hành động" in gl or "khoa học" in gl or "chiến tranh" in gl:
                    age_rating = "T13"
                    changed = True

            if changed:
                cursor.execute(
                    """
                    UPDATE movies
                    SET genres = ?, overview = ?, vote_average = ?, original_language = ?,
                        age_rating = ?, priority_tier = ?
                    WHERE id = ?
                    """,
                    (genres, overview, vote_avg, orig_lang, age_rating, priority_tier, mid),
                )
                updated += 1
        if updated > 0:
            conn.commit()
        return updated
    finally:
        conn.close()


def row_to_movie_dict(row):
    """Quy đổi Row thành dict kèm theo các giá trị hiệu lực (effective values)."""
    if row is None:
        return None
    d = dict(row)
    title_override = d.get("title_override")
    title_vi = d.get("title_vi") or ""
    title_orig = d.get("title_original") or ""
    effective_title = title_override if title_override else (title_vi if title_vi else title_orig)

    runtime_override = d.get("runtime_override")
    runtime_min = d.get("runtime_min") or 0
    effective_runtime = runtime_override if (runtime_override is not None and runtime_override > 0) else runtime_min

    d["title"] = effective_title
    d["effective_title"] = effective_title
    d["effective_runtime"] = effective_runtime
    d["is_active"] = bool(d.get("is_active", 1))
    d["genres"] = d.get("genres") or ""
    d["age_rating"] = d.get("age_rating") or "P"
    d["format_type"] = d.get("format_type") or "2D Phụ đề"
    d["overview"] = d.get("overview") or ""
    d["vote_average"] = round(float(d.get("vote_average") or 0.0), 1)
    d["original_language"] = d.get("original_language") or ""
    d["end_date"] = d.get("end_date") or ""
    d["priority_tier"] = d.get("priority_tier") or "standard"
    d["notes"] = d.get("notes") or ""
    return d


def get_all_movies(active_only=True, date_str=None, db_path=None):
    """Lấy danh sách phim trong bảng movies kèm số suất đang xếp cho ngày date_str (nếu có)."""
    conn = get_connection(db_path)
    try:
        cursor = conn.cursor()
        if active_only:
            cursor.execute("SELECT * FROM movies WHERE is_active = 1 ORDER BY popularity DESC, release_date DESC")
        else:
            cursor.execute("SELECT * FROM movies ORDER BY is_active DESC, popularity DESC, release_date DESC")
        items = [row_to_movie_dict(r) for r in cursor.fetchall()]

        # Đếm số suất đã xếp cho từng phim trong ngày chọn (nếu truyền date_str)
        day_counts = {}
        if date_str:
            for mid, cnt in cursor.execute(
                "SELECT movie_id, COUNT(*) FROM showtimes WHERE status = 'scheduled' AND substr(start_at, 1, 10) = ? GROUP BY movie_id",
                (date_str,),
            ).fetchall():
                day_counts[int(mid)] = int(cnt)
        total_counts = {}
        for mid, cnt in cursor.execute(
            "SELECT movie_id, COUNT(*) FROM showtimes WHERE status = 'scheduled' GROUP BY movie_id"
        ).fetchall():
            total_counts[int(mid)] = int(cnt)

        for m in items:
            m["scheduled_count_day"] = day_counts.get(int(m["id"]), 0)
            m["total_scheduled_count"] = total_counts.get(int(m["id"]), 0)
        return items
    finally:
        conn.close()


def create_movie(data: dict, db_path=None) -> dict:
    """Thêm bộ phim mới thủ công từ Web Admin."""
    title_vi = str(data.get("title_vi") or data.get("title") or "").strip()
    title_orig = str(data.get("title_original") or title_vi).strip()
    if not title_vi and not title_orig:
        raise ValueError("Vui lòng nhập tên phim.")
    title_vi = title_vi or title_orig
    runtime_min = int(data.get("runtime_min") or 0)
    if runtime_min < 30 or runtime_min > 360:
        raise ValueError("Thời lượng phim phải từ 30 đến 360 phút.")
    release_date = str(data.get("release_date") or datetime.now(TZ_VN).date().isoformat()).strip()[:10]
    end_date = str(data.get("end_date") or "").strip()[:10] or None
    if end_date and end_date < release_date:
        raise ValueError("Ngày ngừng chiếu không được nhỏ hơn ngày khởi chiếu.")

    age_rating = str(data.get("age_rating") or "P").strip().upper()
    if age_rating not in VALID_AGE_RATINGS:
        age_rating = "P"
    priority_tier = str(data.get("priority_tier") or "standard").strip().lower()
    if priority_tier not in VALID_PRIORITY_TIERS:
        priority_tier = "standard"
    format_type = str(data.get("format_type") or "2D Phụ đề").strip() or "2D Phụ đề"

    now_iso = datetime.now(TZ_VN).isoformat(timespec="seconds")
    conn = get_connection(db_path)
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO movies (
                source, tmdb_id, title_vi, title_original, release_date,
                release_date_source, runtime_min, poster_path, backdrop_path,
                popularity, title_override, runtime_override, is_active,
                genres, age_rating, format_type, overview, vote_average,
                original_language, end_date, priority_tier, notes,
                fetched_at, created_at, updated_at
            ) VALUES ('manual', NULL, ?, ?, ?, 'manual', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                title_vi,
                title_orig,
                release_date,
                runtime_min,
                (str(data.get("poster_path") or "").strip() or None),
                (str(data.get("backdrop_path") or "").strip() or None),
                float(data.get("popularity") or 50.0),
                (str(data.get("title_override") or "").strip() or None),
                (int(data["runtime_override"]) if data.get("runtime_override") else None),
                1 if data.get("is_active", True) else 0,
                str(data.get("genres") or "").strip(),
                age_rating,
                format_type,
                str(data.get("overview") or "").strip(),
                round(float(data.get("vote_average") or 0.0), 1),
                str(data.get("original_language") or "vi").strip(),
                end_date,
                priority_tier,
                str(data.get("notes") or "").strip(),
                now_iso,
                now_iso,
                now_iso,
            ),
        )
        new_id = cursor.lastrowid
        conn.commit()
        return get_movie_by_id(new_id, db_path=db_path)
    finally:
        conn.close()


def update_movie(movie_id: int, data: dict, db_path=None) -> dict:
    """Chỉnh sửa đầy đủ thông tin bộ phim (bảo toàn chuẩn override cho phim TMDB)."""
    existing = get_movie_by_id(movie_id, db_path=db_path)
    if not existing:
        raise LookupError(f"Không tìm thấy phim ID={movie_id}.")

    now_iso = datetime.now(TZ_VN).isoformat(timespec="seconds")

    title_vi = str(data["title_vi"]).strip() if "title_vi" in data and data["title_vi"] is not None else existing["title_vi"]
    title_original = str(data["title_original"]).strip() if "title_original" in data and data["title_original"] is not None else existing["title_original"]
    title_override = (
        (str(data["title_override"]).strip() or None)
        if "title_override" in data
        else existing.get("title_override")
    )

    runtime_min = int(data["runtime_min"]) if data.get("runtime_min") else int(existing["runtime_min"])
    if runtime_min < 30 or runtime_min > 360:
        raise ValueError("Thời lượng phim phải từ 30 đến 360 phút.")

    if "runtime_override" in data:
        raw_ro = data["runtime_override"]
        if raw_ro is None or str(raw_ro).strip() == "" or int(raw_ro) == 0:
            runtime_override = None
        else:
            runtime_override = int(raw_ro)
            if runtime_override < 30 or runtime_override > 360:
                raise ValueError("Thời lượng hiệu chỉnh phải từ 30 đến 360 phút.")
    else:
        runtime_override = existing.get("runtime_override")

    release_date = str(data.get("release_date") or existing["release_date"]).strip()[:10]
    if "end_date" in data:
        end_date = str(data["end_date"] or "").strip()[:10] or None
    else:
        end_date = existing.get("end_date") or None
    if end_date and end_date < release_date:
        raise ValueError("Ngày ngừng chiếu không được nhỏ hơn ngày khởi chiếu.")

    age_rating = str(data.get("age_rating") or existing.get("age_rating") or "P").strip().upper()
    if age_rating not in VALID_AGE_RATINGS:
        age_rating = "P"
    priority_tier = str(data.get("priority_tier") or existing.get("priority_tier") or "standard").strip().lower()
    if priority_tier not in VALID_PRIORITY_TIERS:
        priority_tier = "standard"
    format_type = str(data.get("format_type") or existing.get("format_type") or "2D Phụ đề").strip() or "2D Phụ đề"
    genres = str(data["genres"]).strip() if "genres" in data and data["genres"] is not None else (existing.get("genres") or "")
    overview = str(data["overview"]).strip() if "overview" in data and data["overview"] is not None else (existing.get("overview") or "")
    notes = str(data["notes"]).strip() if "notes" in data and data["notes"] is not None else (existing.get("notes") or "")
    original_language = str(data["original_language"]).strip() if "original_language" in data and data["original_language"] is not None else (existing.get("original_language") or "")
    popularity = float(data["popularity"]) if "popularity" in data and data["popularity"] is not None and str(data["popularity"]).strip() != "" else float(existing.get("popularity") or 0.0)
    vote_average = round(float(data["vote_average"]), 1) if "vote_average" in data and data["vote_average"] is not None and str(data["vote_average"]).strip() != "" else float(existing.get("vote_average") or 0.0)
    poster_path = (str(data["poster_path"]).strip() or None) if "poster_path" in data else existing.get("poster_path")
    backdrop_path = (str(data["backdrop_path"]).strip() or None) if "backdrop_path" in data else existing.get("backdrop_path")
    is_active = (1 if data["is_active"] else 0) if "is_active" in data else (1 if existing.get("is_active") else 0)

    conn = get_connection(db_path)
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE movies
            SET title_vi = ?, title_original = ?, title_override = ?,
                runtime_min = ?, runtime_override = ?,
                release_date = ?, end_date = ?,
                genres = ?, age_rating = ?, format_type = ?,
                overview = ?, vote_average = ?, original_language = ?,
                popularity = ?, priority_tier = ?, notes = ?,
                poster_path = ?, backdrop_path = ?, is_active = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                title_vi, title_original, title_override,
                runtime_min, runtime_override,
                release_date, end_date,
                genres, age_rating, format_type,
                overview, vote_average, original_language,
                popularity, priority_tier, notes,
                poster_path, backdrop_path, is_active,
                now_iso, int(movie_id),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return get_movie_by_id(movie_id, db_path=db_path)


def set_movie_active(movie_id: int, is_active: bool, db_path=None) -> dict:
    return update_movie(movie_id, {"is_active": bool(is_active)}, db_path=db_path)


def get_movie_by_id(movie_id, db_path=None):
    conn = get_connection(db_path)
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM movies WHERE id = ?", (movie_id,))
        row = cursor.fetchone()
        return row_to_movie_dict(row) if row else None
    finally:
        conn.close()


def upsert_manual_movie(movie_data, db_path=None):
    """Thêm mới hoặc cập nhật phim nguồn thủ công (manual).
    Không bao giờ ghi đè title_override, runtime_override, is_active nếu đã tồn tại."""
    conn = get_connection(db_path)
    now_iso = datetime.now().isoformat(timespec="seconds")
    try:
        cursor = conn.cursor()
        title_orig = movie_data.get("title_original", "").strip()
        cursor.execute("SELECT id, title_override, runtime_override, is_active FROM movies WHERE source = 'manual' AND title_original = ?", (title_orig,))
        existing = cursor.fetchone()

        if existing:
            movie_id = existing["id"]
            cursor.execute("""
                UPDATE movies
                SET title_vi = ?,
                    release_date = ?,
                    release_date_source = ?,
                    runtime_min = ?,
                    poster_path = ?,
                    backdrop_path = ?,
                    popularity = ?,
                    fetched_at = ?,
                    updated_at = ?
                WHERE id = ?
            """, (
                movie_data.get("title_vi", title_orig),
                movie_data.get("release_date", ""),
                movie_data.get("release_date_source", "manual"),
                int(movie_data.get("runtime_min", 120)),
                movie_data.get("poster_path"),
                movie_data.get("backdrop_path"),
                float(movie_data.get("popularity", 0.0)),
                now_iso,
                now_iso,
                movie_id
            ))
            conn.commit()
            return movie_id, "updated"
        else:
            cursor.execute("""
                INSERT INTO movies (
                    source, tmdb_id, title_vi, title_original, release_date,
                    release_date_source, runtime_min, poster_path, backdrop_path,
                    popularity, title_override, runtime_override, is_active,
                    fetched_at, created_at, updated_at
                ) VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, 1, ?, ?, ?)
            """, (
                "manual",
                movie_data.get("title_vi", title_orig),
                title_orig,
                movie_data.get("release_date", ""),
                movie_data.get("release_date_source", "manual"),
                int(movie_data.get("runtime_min", 120)),
                movie_data.get("poster_path"),
                movie_data.get("backdrop_path"),
                float(movie_data.get("popularity", 0.0)),
                now_iso,
                now_iso,
                now_iso
            ))
            conn.commit()
            return cursor.lastrowid, "inserted"
    finally:
        conn.close()


def upsert_tmdb_movie(movie_data, db_path=None):
    """Thêm mới hoặc cập nhật phim từ TMDB theo tmdb_id.
    Không ghi đè title_override, runtime_override, is_active."""
    conn = get_connection(db_path)
    now_iso = datetime.now().isoformat(timespec="seconds")
    try:
        cursor = conn.cursor()
        tmdb_id = int(movie_data["tmdb_id"])
        cursor.execute("SELECT id FROM movies WHERE tmdb_id = ?", (tmdb_id,))
        existing = cursor.fetchone()

        if existing:
            movie_id = existing["id"]
            cursor.execute("""
                UPDATE movies
                SET title_vi = ?,
                    title_original = ?,
                    release_date = ?,
                    release_date_source = ?,
                    runtime_min = ?,
                    poster_path = ?,
                    backdrop_path = ?,
                    popularity = ?,
                    fetched_at = ?,
                    updated_at = ?
                WHERE id = ?
            """, (
                movie_data.get("title_vi", ""),
                movie_data.get("title_original", ""),
                movie_data.get("release_date", ""),
                movie_data.get("release_date_source", "vn_release_dates"),
                int(movie_data.get("runtime_min", 120)),
                movie_data.get("poster_path"),
                movie_data.get("backdrop_path"),
                float(movie_data.get("popularity", 0.0)),
                now_iso,
                now_iso,
                movie_id
            ))
            conn.commit()
            return movie_id, "updated"
        else:
            cursor.execute("""
                INSERT INTO movies (
                    source, tmdb_id, title_vi, title_original, release_date,
                    release_date_source, runtime_min, poster_path, backdrop_path,
                    popularity, title_override, runtime_override, is_active,
                    fetched_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, 1, ?, ?, ?)
            """, (
                "tmdb",
                tmdb_id,
                movie_data.get("title_vi", ""),
                movie_data.get("title_original", ""),
                movie_data.get("release_date", ""),
                movie_data.get("release_date_source", "vn_release_dates"),
                int(movie_data.get("runtime_min", 120)),
                movie_data.get("poster_path"),
                movie_data.get("backdrop_path"),
                float(movie_data.get("popularity", 0.0)),
                now_iso,
                now_iso,
                now_iso
            ))
            conn.commit()
            return cursor.lastrowid, "inserted"
    finally:
        conn.close()


def purge_old_tmdb_movies(days=180, dry_run=False, db_path=None):
    """Đánh dấu is_active = 0 (soft-delete) cho các phim TMDB có fetched_at cũ hơn N ngày.
    TUYỆT ĐỐI KHÔNG dùng DELETE.
    Nếu dry_run=True: chỉ đếm số bản ghi bị ảnh hưởng mà không cập nhật DB."""
    conn = get_connection(db_path)
    now_dt = datetime.now()
    threshold = (now_dt - timedelta(days=days)).isoformat(timespec="seconds")
    now_iso = now_dt.isoformat(timespec="seconds")
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, title_vi, title_original, fetched_at
            FROM movies
            WHERE source = 'tmdb' AND is_active = 1 AND fetched_at < ?
        """, (threshold,))
        candidates = cursor.fetchall()
        count = len(candidates)
        if not dry_run and count > 0:
            cursor.execute("""
                UPDATE movies
                SET is_active = 0, updated_at = ?
                WHERE source = 'tmdb' AND is_active = 1 AND fetched_at < ?
            """, (now_iso, threshold))
            conn.commit()
        return {
            "count": count,
            "threshold": threshold,
            "candidates": [dict(c) for c in candidates]
        }
    finally:
        conn.close()


def check_showtime_has_records(room_id, show_id, db_path=None):
    """Kiểm tra xem suất chiếu có vé bán hoặc sự cố gắn liền hay không.
    Hỗ trợ cả định dạng room1 lẫn seats_config_room1."""
    conn = get_connection(db_path)
    try:
        cursor = conn.cursor()
        room_variants = (room_id, f"seats_config_{room_id}")

        placeholders = ",".join("?" for _ in room_variants)
        cursor.execute(f"SELECT COUNT(*) FROM tickets WHERE room_id IN ({placeholders}) AND show_id = ?", (*room_variants, show_id))
        ticket_count = cursor.fetchone()[0]

        cursor.execute(f"SELECT COUNT(*) FROM incidents WHERE room_id IN ({placeholders}) AND show_id = ?", (*room_variants, show_id))
        incident_count = cursor.fetchone()[0]

        cursor.execute(f"SELECT COUNT(*) FROM alerts WHERE room_id IN ({placeholders}) AND show_id = ?", (*room_variants, show_id))
        alert_count = cursor.fetchone()[0]

        has_data = (ticket_count > 0 or incident_count > 0 or alert_count > 0)
        return {
            "has_records": has_data,
            "tickets": ticket_count,
            "incidents": incident_count,
            "alerts": alert_count
        }
    finally:
        conn.close()


def _parse_hhmm(time_str: str) -> int:
    raw = str(time_str or "").strip()
    if ":" not in raw:
        raise ValueError(f"Định dạng giờ không hợp lệ: '{time_str}' (cần HH:mm).")
    parts = raw.split(":")
    h, m = int(parts[0]), int(parts[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"Giờ không hợp lệ: '{time_str}'.")
    return h * 60 + m


def _fmt_hhmm(total_min: int) -> str:
    norm = total_min % 1440
    return f"{norm // 60:02d}:{norm % 60:02d}"


def _ceil5(m: int) -> int:
    return ((int(m) + 4) // 5) * 5


def _build_start_end_iso(date_str: str, start_min: int, duration_min: int) -> tuple[str, str, str]:
    base = datetime.strptime(date_str[:10], "%Y-%m-%d").replace(tzinfo=TZ_VN)
    start_dt = base + timedelta(minutes=int(start_min))
    end_dt = start_dt + timedelta(minutes=int(duration_min))
    show_id = f"{date_str[:10]}T{_fmt_hhmm(start_min)}"
    return show_id, start_dt.isoformat(timespec="seconds"), end_dt.isoformat(timespec="seconds")


def _row_minutes_range(start_at: str, end_at: str, date_str: str) -> tuple[int, int]:
    """Quy đổi start_at & end_at ISO sang số phút tương đối so với 00:00 của date_str (hỗ trợ qua 00:00)."""
    base = datetime.strptime(date_str[:10], "%Y-%m-%d").replace(tzinfo=TZ_VN)
    try:
        sdt = datetime.fromisoformat(start_at)
        edt = datetime.fromisoformat(end_at)
        if sdt.tzinfo is None:
            sdt = sdt.replace(tzinfo=TZ_VN)
        if edt.tzinfo is None:
            edt = edt.replace(tzinfo=TZ_VN)
        s_min = int(round((sdt - base).total_seconds() / 60.0))
        e_min = int(round((edt - base).total_seconds() / 60.0))
        if e_min <= s_min:
            e_min = s_min + 100
        return s_min, e_min
    except Exception:
        s_min = _parse_hhmm(start_at[11:16])
        e_min = _parse_hhmm(end_at[11:16])
        if e_min <= s_min:
            e_min += 1440
        return s_min, e_min


def get_catalog_showtimes(date_str=None, room_id=None, movie_id=None, status="scheduled", db_path=None):
    """Truy vấn danh sách suất chiếu chuẩn hóa từ showtimes kèm thông tin phim, phòng và số vé thực tế."""
    conn = get_connection(db_path)
    try:
        cursor = conn.cursor()
        query = """
            SELECT s.id, s.room_id, s.movie_id, s.show_id, s.start_at, s.end_at, s.status, s.created_at,
                   s.format_type AS show_format_type, s.scheduling_source, s.edit_reason, s.updated_at,
                   m.title_vi, m.title_original, m.title_override, m.runtime_min, m.runtime_override,
                   m.poster_path, m.backdrop_path, m.source, m.genres, m.age_rating, m.format_type AS movie_format_type,
                   m.priority_tier, m.vote_average, m.popularity,
                   r.name AS db_room_name, r.total_seats AS room_total_seats, r.screen_type AS room_screen_type, r.status AS room_status
            FROM showtimes s
            JOIN movies m ON s.movie_id = m.id
            LEFT JOIN rooms r ON s.room_id = r.id
            WHERE 1=1
        """
        params = []
        if status:
            query += " AND s.status = ?"
            params.append(status)
        if room_id:
            query += " AND s.room_id = ?"
            params.append(room_id)
        if movie_id:
            query += " AND s.movie_id = ?"
            params.append(int(movie_id))
        if date_str:
            query += " AND substr(s.start_at, 1, 10) = ?"
            params.append(date_str)

        query += " ORDER BY s.start_at ASC, s.room_id ASC"
        cursor.execute(query, params)
        rows = cursor.fetchall()

        # Gom số lượng vé bán & cảnh báo hoạt động thật từ DB trong 1 lượt
        ticket_counts = {}
        try:
            for tr in cursor.execute("SELECT room_id, show_id, COUNT(*) FROM tickets GROUP BY room_id, show_id").fetchall():
                ticket_counts[(tr[0], tr[1])] = int(tr[2])
        except Exception:
            pass
        alert_counts = {}
        try:
            for ar in cursor.execute("SELECT room_id, show_id, COUNT(*) FROM alerts WHERE resolved = 0 GROUP BY room_id, show_id").fetchall():
                alert_counts[(ar[0], ar[1])] = int(ar[2])
        except Exception:
            pass

        results = []
        for r in rows:
            d = dict(r)
            title_override = d.get("title_override")
            title_vi = d.get("title_vi") or ""
            title_orig = d.get("title_original") or ""
            m_title = title_override if title_override else (title_vi if title_vi else title_orig)
            d["movie_title"] = m_title
            d["movie_name"] = m_title

            rid = d.get("room_id", "")
            room_num = rid.replace("room", "")
            d["room_name"] = d.get("db_room_name") or (f"Phòng chiếu số {room_num}" if room_num.isdigit() else rid)
            d["room_total_seats"] = int(d.get("room_total_seats") or (132 if rid == "room3" else 136))
            d["break_minutes"] = 15

            runtime_override = d.get("runtime_override")
            runtime_min = d.get("runtime_min") or 0
            movie_default_rt = runtime_override if (runtime_override is not None and runtime_override > 0) else runtime_min
            d["movie_default_runtime"] = movie_default_rt

            # Ưu tiên tính duration thực tế từ start_at -> end_at để giữ nguyên chỉnh sửa rút ngắn outro
            d_date = d["show_id"][:10] if len(d["show_id"]) >= 10 else d["start_at"][:10]
            try:
                s_min, e_min = _row_minutes_range(d["start_at"], d["end_at"], d_date)
                actual_dur = max(30, e_min - s_min)
            except Exception:
                actual_dur = movie_default_rt or 100
            d["duration_minutes"] = actual_dur
            d["start_time"] = d["show_id"][11:16] if len(d["show_id"]) >= 16 else d["start_at"][11:16]
            d["end_time"] = d["end_at"][11:16] if len(d["end_at"]) >= 16 else ""
            d["date"] = d_date
            d["format_type"] = d.get("show_format_type") or d.get("movie_format_type") or "2D Phụ đề"
            d["scheduling_source"] = d.get("scheduling_source") or "auto"
            d["is_manually_edited"] = d["scheduling_source"] == "manual" or bool(d.get("edit_reason"))
            d["edited_reason"] = d.get("edit_reason") or ""
            d["sold_tickets_count"] = ticket_counts.get((rid, d["show_id"]), 0)
            d["active_alerts_count"] = alert_counts.get((rid, d["show_id"]), 0)
            d["occupancy_pct"] = round(min(100.0, (d["sold_tickets_count"] / max(1, d["room_total_seats"])) * 100.0), 1)
            results.append(d)
        return results
    finally:
        conn.close()


def validate_showtime_slot(
    conn,
    room_id: str,
    date_str: str,
    start_min: int,
    end_min: int,
    exclude_db_id: int = None,
    gap_min: int = 15,
) -> dict:
    """Kiểm tra xung đột trùng giờ và thiếu khoảng nghỉ dọn phòng trong cùng 1 phòng chiếu."""
    cursor = conn.cursor()
    rows = cursor.execute(
        """
        SELECT s.id, s.show_id, s.start_at, s.end_at, m.title_override, m.title_vi, m.title_original
        FROM showtimes s
        JOIN movies m ON s.movie_id = m.id
        WHERE s.room_id = ? AND s.status = 'scheduled' AND substr(s.start_at, 1, 10) = ?
        ORDER BY s.start_at ASC
        """,
        (room_id, date_str[:10]),
    ).fetchall()

    overlaps = []
    gap_warnings = []
    for r in rows:
        if exclude_db_id is not None and int(r["id"]) == int(exclude_db_id):
            continue
        os_min, oe_min = _row_minutes_range(r["start_at"], r["end_at"], date_str)
        title = r["title_override"] or r["title_vi"] or r["title_original"]
        info = {
            "id": int(r["id"]),
            "show_id": r["show_id"],
            "movie_name": title,
            "start_time": _fmt_hhmm(os_min),
            "end_time": _fmt_hhmm(oe_min),
            "start_min": os_min,
            "end_min": oe_min,
        }
        # Trùng đè khung giờ
        if start_min < oe_min and end_min > os_min:
            overlaps.append(info)
        else:
            # Kiểm tra khoảng nghỉ trước/sau
            if start_min >= oe_min and (start_min - oe_min) < gap_min:
                info["gap_actual"] = start_min - oe_min
                info["position"] = "before"
                info["suggested_start"] = _fmt_hhmm(_ceil5(oe_min + gap_min))
                gap_warnings.append(info)
            elif os_min >= end_min and (os_min - end_min) < gap_min:
                info["gap_actual"] = os_min - end_min
                info["position"] = "after"
                info["suggested_start"] = _fmt_hhmm(max(0, os_min - gap_min - (end_min - start_min)))
                gap_warnings.append(info)

    return {
        "ok": len(overlaps) == 0,
        "overlap_conflicts": overlaps,
        "gap_warnings": gap_warnings,
    }


def create_showtime(data: dict, db_path=None) -> dict:
    """Tạo mới một suất chiếu thủ công vào SQLite kèm kiểm tra trùng giờ & khoảng nghỉ dọn phòng."""
    room_id = str(data.get("room_id") or "").replace("seats_config_", "").strip()
    movie_id = int(data.get("movie_id") or 0)
    date_str = str(data.get("date") or "").strip()[:10]
    start_time = str(data.get("start_time") or "").strip()
    gap_min = int(data.get("gap_minutes") if data.get("gap_minutes") is not None else 15)
    allow_short_gap = bool(data.get("allow_short_gap", False))

    if not room_id or not movie_id or not date_str or not start_time:
        raise ValueError("Thiếu thông tin bắt buộc: room_id, movie_id, date, start_time.")

    start_min = _parse_hhmm(start_time)
    conn = get_connection(db_path)
    try:
        cursor = conn.cursor()
        room = cursor.execute("SELECT id, name, status FROM rooms WHERE id = ?", (room_id,)).fetchone()
        if not room:
            raise LookupError(f"Không tìm thấy phòng '{room_id}'.")
        if room["status"] == "closed":
            raise ValueError(f"Phòng '{room['name']}' đang ở trạng thái Tạm đóng, không thể xếp lịch.")

        movie = cursor.execute("SELECT * FROM movies WHERE id = ?", (movie_id,)).fetchone()
        if not movie:
            raise LookupError(f"Không tìm thấy phim ID={movie_id}.")
        m_dict = row_to_movie_dict(movie)

        duration_min = int(data.get("duration_minutes") or m_dict["effective_runtime"] or 100)
        if duration_min < 30 or duration_min > 360:
            raise ValueError("Thời lượng suất chiếu phải từ 30 đến 360 phút.")
        end_min = start_min + duration_min

        check = validate_showtime_slot(conn, room_id, date_str, start_min, end_min, gap_min=gap_min)
        if check["overlap_conflicts"]:
            c0 = check["overlap_conflicts"][0]
            raise ConflictError(
                f"Trùng khung giờ với suất '{c0['movie_name']}' ({c0['start_time']} - {c0['end_time']}) tại {room['name']}.",
                details=check,
            )
        if check["gap_warnings"] and not allow_short_gap:
            w0 = check["gap_warnings"][0]
            raise ConflictError(
                f"Chưa đủ {gap_min} phút dọn phòng so với suất '{w0['movie_name']}' ({w0['start_time']} - {w0['end_time']}, hiện cách {w0['gap_actual']}p). Gợi ý giờ bắt đầu: {w0['suggested_start']}.",
                details=check,
            )

        show_id, start_at, end_at = _build_start_end_iso(date_str, start_min, duration_min)
        # Nếu đã có bản ghi 'cancelled' đúng (room_id, show_id) thì dọn sạch trước khi insert mới
        existing_row = cursor.execute(
            "SELECT id, status FROM showtimes WHERE room_id = ? AND show_id = ?",
            (room_id, show_id),
        ).fetchone()
        if existing_row:
            if existing_row["status"] == "scheduled":
                raise ConflictError(f"Đã tồn tại suất chiếu lúc {start_time} tại {room['name']}.")
            rec = check_showtime_has_records(room_id, show_id, db_path=db_path)
            if not rec["has_records"]:
                cursor.execute("DELETE FROM showtimes WHERE id = ?", (existing_row["id"],))
            else:
                raise ConflictError(f"Mốc {show_id} tại {room_id} từng có dữ liệu cũ, vui lòng chọn lệch đi 5 phút.")

        now_iso = datetime.now(TZ_VN).isoformat(timespec="seconds")
        fmt_type = str(data.get("format_type") or m_dict["format_type"] or "2D Phụ đề").strip()
        reason = str(data.get("reason") or "").strip() or None

        cursor.execute(
            """
            INSERT INTO showtimes (room_id, movie_id, show_id, start_at, end_at, status, format_type, scheduling_source, edit_reason, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'scheduled', ?, 'manual', ?, ?, ?)
            """,
            (room_id, movie_id, show_id, start_at, end_at, fmt_type, reason, now_iso, now_iso),
        )
        new_id = cursor.lastrowid
        conn.commit()
    finally:
        conn.close()

    items = get_catalog_showtimes(date_str=date_str, room_id=room_id, db_path=db_path)
    created = next((s for s in items if int(s["id"]) == int(new_id)), None)
    return created


def update_showtime(showtime_db_id: int, data: dict, db_path=None) -> dict:
    """Cập nhật suất chiếu (đổi phim, phòng, giờ, thời lượng, định dạng) lưu thật vào SQLite.
    Hỗ trợ cascade_shift=True để tự động đẩy lùi các suất sau chưa bán vé nhằm bảo toàn khoảng nghỉ 15p."""
    gap_min = int(data.get("gap_minutes") if data.get("gap_minutes") is not None else 15)
    allow_short_gap = bool(data.get("allow_short_gap", False))
    cascade_shift = bool(data.get("cascade_shift", False))

    conn = get_connection(db_path)
    try:
        cursor = conn.cursor()
        cur = cursor.execute("SELECT * FROM showtimes WHERE id = ?", (int(showtime_db_id),)).fetchone()
        if not cur:
            raise LookupError(f"Không tìm thấy suất chiếu ID={showtime_db_id}.")

        old_room_id = cur["room_id"]
        old_show_id = cur["show_id"]
        old_date = old_show_id[:10]
        old_s_min, old_e_min = _row_minutes_range(cur["start_at"], cur["end_at"], old_date)
        old_dur = max(30, old_e_min - old_s_min)

        new_room_id = str(data.get("room_id") or old_room_id).replace("seats_config_", "").strip()
        new_movie_id = int(data.get("movie_id") or cur["movie_id"])
        new_date = str(data.get("date") or old_date).strip()[:10]
        new_start_time = str(data.get("start_time") or _fmt_hhmm(old_s_min)).strip()
        new_start_min = _parse_hhmm(new_start_time)
        new_dur = int(data.get("duration_minutes") or old_dur)
        if new_dur < 30 or new_dur > 360:
            raise ValueError("Thời lượng suất chiếu phải từ 30 đến 360 phút.")
        new_end_min = new_start_min + new_dur

        new_show_id, new_start_at, new_end_at = _build_start_end_iso(new_date, new_start_min, new_dur)
        key_changed = (new_room_id != old_room_id) or (new_show_id != old_show_id)

        # Kiểm tra khóa bảo vệ dữ liệu vé/cảnh báo nếu thay đổi khóa (room_id, show_id)
        if key_changed:
            rec = check_showtime_has_records(old_room_id, old_show_id, db_path=db_path)
            if rec["has_records"]:
                raise ConflictError(
                    f"Suất chiếu {old_show_id} tại {old_room_id} đã phát sinh dữ liệu ({rec['tickets']} vé, {rec['alerts']} cảnh báo, {rec['incidents']} sự cố). Không thể dời giờ hoặc đổi phòng; chỉ được điều chỉnh thời lượng/định dạng.",
                    details={"locked_records": rec},
                )

        # Kiểm tra xung đột
        cascaded_updates = []
        if cascade_shift:
            # Tìm tất cả suất phía sau cùng phòng trong cùng ngày và đẩy lùi giữ >= gap_min
            downstream = cursor.execute(
                """
                SELECT id, room_id, show_id, start_at, end_at
                FROM showtimes
                WHERE room_id = ? AND status = 'scheduled' AND substr(start_at, 1, 10) = ? AND id != ?
                ORDER BY start_at ASC
                """,
                (new_room_id, new_date, int(showtime_db_id)),
            ).fetchall()
            # Kiểm tra xem có chạm suất TRƯỚC không
            prev_end_limit = new_end_min
            for dr in downstream:
                ds_min, de_min = _row_minutes_range(dr["start_at"], dr["end_at"], new_date)
                d_dur = max(30, de_min - ds_min)
                # Suất nằm trước new_start_min: kiểm tra va chạm
                if ds_min < new_start_min:
                    if new_start_min < de_min:
                        raise ConflictError(f"Đè lên suất trước ({dr['show_id']}) không thể tự đẩy lùi.")
                    continue
                # Suất phía sau bị đè hoặc thiếu khoảng nghỉ -> đẩy lùi
                if ds_min < prev_end_limit + gap_min:
                    rec_d = check_showtime_has_records(dr["room_id"], dr["show_id"], db_path=db_path)
                    if rec_d["has_records"]:
                        raise ConflictError(
                            f"Không thể đẩy lùi dây chuyền vì suất kế tiếp {dr['show_id']} đã có {rec_d['tickets']} vé bán ra.",
                            details={"locked_show_id": dr["show_id"]},
                        )
                    shifted_start = _ceil5(prev_end_limit + gap_min)
                    if shifted_start > 1435:
                        raise ConflictError("Đẩy lùi dây chuyền vượt quá 23:55 trong ngày.")
                    s_sid, s_sat, s_eat = _build_start_end_iso(new_date, shifted_start, d_dur)
                    cascaded_updates.append((int(dr["id"]), s_sid, s_sat, s_eat, dr["show_id"]))
                    prev_end_limit = shifted_start + d_dur
                else:
                    prev_end_limit = de_min
        else:
            check = validate_showtime_slot(
                conn,
                new_room_id,
                new_date,
                new_start_min,
                new_end_min,
                exclude_db_id=int(showtime_db_id),
                gap_min=gap_min,
            )
            if check["overlap_conflicts"]:
                c0 = check["overlap_conflicts"][0]
                raise ConflictError(
                    f"Trùng khung giờ với suất '{c0['movie_name']}' ({c0['start_time']} - {c0['end_time']}). Hãy chọn giờ khác hoặc bật 'Tự động đẩy lùi suất sau'.",
                    details=check,
                )
            if check["gap_warnings"] and not allow_short_gap:
                w0 = check["gap_warnings"][0]
                raise ConflictError(
                    f"Chưa đủ {gap_min} phút dọn phòng với '{w0['movie_name']}' ({w0['start_time']} - {w0['end_time']}, còn {w0['gap_actual']}p). Gợi ý: {w0['suggested_start']}.",
                    details=check,
                )

        now_iso = datetime.now(TZ_VN).isoformat(timespec="seconds")
        new_format = str(data.get("format_type") if data.get("format_type") is not None else (cur["format_type"] or "")).strip() or None
        new_reason = str(data.get("reason") if data.get("reason") is not None else (cur["edit_reason"] or "")).strip() or None

        cursor.execute("BEGIN TRANSACTION")
        try:
            # Cập nhật các suất đẩy lùi theo thứ tự ngược (từ muộn về sớm) để tránh đụng UNIQUE (room_id, show_id)
            for c_id, c_sid, c_sat, c_eat, _ in reversed(cascaded_updates):
                cursor.execute(
                    """
                    UPDATE showtimes
                    SET show_id = ?, start_at = ?, end_at = ?, scheduling_source = 'manual',
                        edit_reason = COALESCE(edit_reason, 'Tự động đẩy lùi theo suất trước'), updated_at = ?
                    WHERE id = ?
                    """,
                    (c_sid, c_sat, c_eat, now_iso, c_id),
                )

            cursor.execute(
                """
                UPDATE showtimes
                SET room_id = ?, movie_id = ?, show_id = ?, start_at = ?, end_at = ?,
                    format_type = ?, scheduling_source = 'manual', edit_reason = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_room_id, new_movie_id, new_show_id, new_start_at, new_end_at, new_format, new_reason, now_iso, int(showtime_db_id)),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()

    items = get_catalog_showtimes(date_str=new_date, room_id=new_room_id, db_path=db_path)
    updated_item = next((s for s in items if int(s["id"]) == int(showtime_db_id)), None)
    return {
        "showtime": updated_item,
        "cascaded_count": len(cascaded_updates),
        "cascaded_show_ids": [c[1] for c in cascaded_updates],
    }


def delete_showtime(showtime_db_id: int, force: bool = False, db_path=None) -> dict:
    """Hủy/xóa suất chiếu có kiểm tra an toàn liên kết tickets/alerts/incidents."""
    conn = get_connection(db_path)
    try:
        cursor = conn.cursor()
        cur = cursor.execute("SELECT id, room_id, show_id FROM showtimes WHERE id = ?", (int(showtime_db_id),)).fetchone()
        if not cur:
            raise LookupError(f"Không tìm thấy suất chiếu ID={showtime_db_id}.")
        rec = check_showtime_has_records(cur["room_id"], cur["show_id"], db_path=db_path)
        if rec["has_records"] and not force:
            raise ConflictError(
                f"Không thể hủy suất {cur['show_id']} tại {cur['room_id']} vì đã có {rec['tickets']} vé, {rec['alerts']} cảnh báo và {rec['incidents']} sự cố gắn liền.",
                details={"locked_records": rec},
            )
        if rec["has_records"]:
            now_iso = datetime.now(TZ_VN).isoformat(timespec="seconds")
            cursor.execute(
                "UPDATE showtimes SET status = 'cancelled', edit_reason = 'Quản lý hủy suất (có dữ liệu liên kết)', updated_at = ? WHERE id = ?",
                (now_iso, int(showtime_db_id)),
            )
            mode = "cancelled"
        else:
            cursor.execute("DELETE FROM showtimes WHERE id = ?", (int(showtime_db_id),))
            mode = "deleted"
        conn.commit()
        return {"status": "success", "mode": mode, "id": int(showtime_db_id), "show_id": cur["show_id"], "room_id": cur["room_id"]}
    finally:
        conn.close()


def get_free_slots_for_room(
    room_id: str,
    date_str: str,
    duration_min: int = 110,
    gap_min: int = 15,
    open_min: int = 510,
    last_start_min: int = 1350,
    exclude_db_id: int = None,
    db_path=None,
) -> list[dict]:
    """Tính toàn bộ các khung giờ trống hợp lệ của 1 phòng trong ngày để gợi ý nhanh cho quản lý."""
    conn = get_connection(db_path)
    try:
        cursor = conn.cursor()
        rows = cursor.execute(
            """
            SELECT id, start_at, end_at
            FROM showtimes
            WHERE room_id = ? AND status = 'scheduled' AND substr(start_at, 1, 10) = ?
            ORDER BY start_at ASC
            """,
            (room_id, date_str[:10]),
        ).fetchall()
        intervals = []
        for r in rows:
            if exclude_db_id is not None and int(r["id"]) == int(exclude_db_id):
                continue
            intervals.append(_row_minutes_range(r["start_at"], r["end_at"], date_str))
        intervals.sort()

        slots = []
        cursor_min = _ceil5(open_min)
        for s_min, e_min in intervals:
            latest_start = s_min - gap_min - duration_min
            if cursor_min <= min(latest_start, last_start_min):
                slots.append({
                    "start_time": _fmt_hhmm(cursor_min),
                    "latest_start_time": _fmt_hhmm(min(latest_start, last_start_min)),
                    "end_time_if_earliest": _fmt_hhmm(cursor_min + duration_min),
                    "window_minutes": max(0, s_min - gap_min - cursor_min),
                })
            cursor_min = max(cursor_min, _ceil5(e_min + gap_min))

        if cursor_min <= last_start_min:
            slots.append({
                "start_time": _fmt_hhmm(cursor_min),
                "latest_start_time": _fmt_hhmm(last_start_min),
                "end_time_if_earliest": _fmt_hhmm(cursor_min + duration_min),
                "window_minutes": max(0, last_start_min + duration_min - cursor_min),
            })
        return slots
    finally:
        conn.close()


def copy_day_showtimes(source_date: str, target_date: str, room_ids: list = None, gap_min: int = 15, db_path=None) -> dict:
    """Sao chép lịch chiếu từ ngày nguồn sang ngày đích, tự bỏ qua các khung đã có suất/trùng giờ."""
    src_date = str(source_date or "").strip()[:10]
    dst_date = str(target_date or "").strip()[:10]
    if not src_date or not dst_date or src_date == dst_date:
        raise ValueError("Ngày nguồn và ngày đích phải hợp lệ và khác nhau.")

    src_shows = get_catalog_showtimes(date_str=src_date, db_path=db_path)
    if room_ids:
        allowed = set(room_ids)
        src_shows = [s for s in src_shows if s["room_id"] in allowed]
    if not src_shows:
        raise ValueError(f"Ngày nguồn {src_date} không có suất chiếu nào để sao chép.")

    copied = 0
    skipped = []
    for s in src_shows:
        try:
            create_showtime(
                {
                    "room_id": s["room_id"],
                    "movie_id": s["movie_id"],
                    "date": dst_date,
                    "start_time": s["start_time"],
                    "duration_minutes": s["duration_minutes"],
                    "format_type": s.get("format_type"),
                    "gap_minutes": gap_min,
                    "allow_short_gap": False,
                    "reason": f"Sao chép từ ngày {src_date}",
                },
                db_path=db_path,
            )
            copied += 1
        except Exception as exc:
            skipped.append({"room_id": s["room_id"], "start_time": s["start_time"], "movie_name": s["movie_name"], "reason": str(exc)})

    return {
        "status": "success",
        "source_date": src_date,
        "target_date": dst_date,
        "copied_count": copied,
        "skipped_count": len(skipped),
        "skipped": skipped,
    }
