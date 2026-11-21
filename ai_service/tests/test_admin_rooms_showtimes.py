import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
import main
from database import DB_PATH
from seat_mapper import get_seat_tier, invalidate_seat_tier_cache
from security import create_token


class TestAdminRoomsAndShowtimesUpgrade(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(main.app)
        # Tìm 1 tài khoản Quản lý & 1 tài khoản Nhân viên trong DB
        conn = sqlite3.connect(DB_PATH)
        try:
            mgr = conn.execute("SELECT id FROM employees WHERE role = 'Quản lý' AND is_active = 1 LIMIT 1").fetchone()
            stf = conn.execute("SELECT id FROM employees WHERE role != 'Quản lý' AND is_active = 1 LIMIT 1").fetchone()
            cls.mgr_headers = {"Authorization": f"Bearer {create_token(mgr[0])}"}
            cls.staff_headers = {"Authorization": f"Bearer {create_token(stf[0])}"} if stf else {}
        finally:
            conn.close()

    def tearDown(self):
        # Dọn sạch mọi dữ liệu thử nghiệm biệt lập để không làm bẩn DB thực tế
        conn = sqlite3.connect(DB_PATH)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("DELETE FROM tickets WHERE show_id LIKE '2099-%'")
            conn.execute("DELETE FROM alerts WHERE show_id LIKE '2099-%'")
            conn.execute("DELETE FROM showtimes WHERE show_id LIKE '2099-%'")
            conn.execute("DELETE FROM movies WHERE title_original = '__TEST_UPGRADE_MOVIE__'")
            conn.execute("DELETE FROM rooms WHERE id = 'room_test_99'")
            conn.commit()
        finally:
            conn.close()
        cfg_file = os.path.join(os.path.dirname(os.path.dirname(__file__)), "seats_configs", "seats_config_room_test_99.json")
        if os.path.isfile(cfg_file):
            try:
                os.remove(cfg_file)
            except OSError:
                pass
        invalidate_seat_tier_cache("room_test_99")

    def test_1_room_crud_and_seat_management_with_tier_sync(self):
        """Kiểm thử CRUD Phòng chiếu + Thêm/Sửa/Xóa ghế + Đồng bộ hạng ghế sang seat_mapper."""
        # 1. Tạo phòng mới room_test_99 (3 hàng A,B,C x 6 ghế = 18 ghế)
        r_create = self.client.post(
            "/api/v1/rooms",
            headers=self.mgr_headers,
            json={
                "room_id": "room_test_99",
                "name": "Phòng Thử Nghiệm 99",
                "screen_type": "IMAX 2D",
                "sound_system": "Dolby Atmos",
                "status": "active",
                "description": "Phòng test tự động",
                "row_spec": [
                    {"row": "A", "count": 6, "tier": "STANDARD"},
                    {"row": "B", "count": 6, "tier": "VIP"},
                    {"row": "C", "count": 6, "tier": "COUPLE"},
                ],
            },
        )
        self.assertEqual(r_create.status_code, 200, r_create.text)
        room_obj = r_create.json()["room"]
        self.assertEqual(room_obj["total_seats"], 18)
        self.assertEqual(room_obj["vip_seats"], 6)
        self.assertEqual(room_obj["couple_seats"], 6)

        # Kiểm tra seat_mapper.get_seat_tier đọc động từ DB
        self.assertEqual(get_seat_tier("A01", "room_test_99"), "STANDARD")
        self.assertEqual(get_seat_tier("B03", "room_test_99"), "VIP")
        self.assertEqual(get_seat_tier("C02", "room_test_99"), "COUPLE")

        # 2. Thêm 1 ghế mới A07 (VIP) & thêm 1 hàng mới D (4 ghế)
        r_add_seat = self.client.post(
            "/api/v1/rooms/room_test_99/seats/manage",
            headers=self.mgr_headers,
            json={"action": "add_seat", "row_label": "A", "seat_tier": "VIP"},
        )
        self.assertEqual(r_add_seat.status_code, 200, r_add_seat.text)
        self.assertIn("A07", r_add_seat.json()["affected_seats"])
        self.assertEqual(get_seat_tier("A07", "room_test_99"), "VIP")

        r_add_row = self.client.post(
            "/api/v1/rooms/room_test_99/seats/manage",
            headers=self.mgr_headers,
            json={"action": "add_row", "row_label": "D", "count": 4, "seat_tier": "COUPLE"},
        )
        self.assertEqual(r_add_row.status_code, 200, r_add_row.text)
        self.assertEqual(r_add_row.json()["total_seats"], 23)

        # 3. Đổi trạng thái bảo trì & ẩn lối đi + đổi hạng ghế hàng loạt
        r_upd_seats = self.client.post(
            "/api/v1/rooms/room_test_99/seats/manage",
            headers=self.mgr_headers,
            json={"action": "update_seats", "seat_ids": ["A01", "A02"], "seat_tier": "VIP", "status": "maintenance", "note": "Rách đệm"},
        )
        self.assertEqual(r_upd_seats.status_code, 200)
        self.assertEqual(get_seat_tier("A01", "room_test_99"), "VIP")

        r_hide = self.client.post(
            "/api/v1/rooms/room_test_99/seats/manage",
            headers=self.mgr_headers,
            json={"action": "update_seats", "seat_ids": ["A03"], "status": "disabled"},
        )
        self.assertEqual(r_hide.status_code, 200)
        self.assertEqual(r_hide.json()["total_seats"], 22)

        # 4. Xóa 2 ghế D03, D04
        r_del_seats = self.client.post(
            "/api/v1/rooms/room_test_99/seats/manage",
            headers=self.mgr_headers,
            json={"action": "delete_seats", "seat_ids": ["D03", "D04"]},
        )
        self.assertEqual(r_del_seats.status_code, 200)
        self.assertEqual(r_del_seats.json()["total_seats"], 20)

        # 5. Cập nhật trạng thái phòng sang bảo trì & xóa phòng sạch
        r_upd_room = self.client.put(
            "/api/v1/rooms/room_test_99",
            headers=self.mgr_headers,
            json={"name": "Phòng 99 Bảo Trì", "status": "maintenance", "screen_type": "4DX"},
        )
        self.assertEqual(r_upd_room.status_code, 200)
        self.assertEqual(r_upd_room.json()["room"]["status"], "maintenance")

        r_del_room = self.client.delete("/api/v1/rooms/room_test_99", headers=self.mgr_headers)
        self.assertEqual(r_del_room.status_code, 200)
        self.assertEqual(r_del_room.json()["action"], "deleted")

    def test_2_movie_crud_rich_metadata_and_backfill(self):
        """Kiểm thử thêm/sửa chi tiết phim đầy đủ siêu dữ liệu và kiểm chứng backfill TMDB."""
        # Kiểm tra các phim TMDB đã được backfill metadata (genres/overview/vote_average)
        r_list = self.client.get("/api/v1/movies?active_only=false")
        self.assertEqual(r_list.status_code, 200)
        movies = r_list.json()["movies"]
        self.assertGreater(len(movies), 10)
        has_enriched = any(m.get("genres") and m.get("overview") for m in movies if m.get("source") == "tmdb")
        self.assertTrue(has_enriched, "Các phim TMDB phải được tự động backfill thể loại & tóm tắt từ snapshot")

        # Tạo phim thủ công mới đầy đủ thông tin
        r_add = self.client.post(
            "/api/v1/movies",
            headers=self.mgr_headers,
            json={
                "title_vi": "Phim Kiểm Thử Nâng Cấp",
                "title_original": "__TEST_UPGRADE_MOVIE__",
                "runtime_min": 130,
                "release_date": "2099-12-01",
                "end_date": "2099-12-31",
                "genres": "Hành động, Khoa học Viễn tưởng",
                "age_rating": "T16",
                "format_type": "IMAX 2D",
                "priority_tier": "blockbuster",
                "popularity": 150.5,
                "vote_average": 8.4,
                "overview": "Mô tả chi tiết phục vụ kiểm thử.",
                "notes": "Có 1 cảnh after-credit",
            },
        )
        self.assertEqual(r_add.status_code, 200, r_add.text)
        m = r_add.json()["movie"]
        mid = m["id"]
        self.assertEqual(m["priority_tier"], "blockbuster")
        self.assertEqual(m["age_rating"], "T16")

        # Cập nhật title_override & runtime_override
        r_upd = self.client.put(
            f"/api/v1/movies/{mid}",
            headers=self.mgr_headers,
            json={"title_override": "Bản Đặc Biệt IMAX", "runtime_override": 122, "age_rating": "T13"},
        )
        self.assertEqual(r_upd.status_code, 200)
        m2 = r_upd.json()["movie"]
        self.assertEqual(m2["effective_title"], "Bản Đặc Biệt IMAX")
        self.assertEqual(m2["effective_runtime"], 122)
        self.assertEqual(m2["age_rating"], "T13")

        # Tắt/bật trạng thái
        r_off = self.client.patch(f"/api/v1/movies/{mid}/status", headers=self.mgr_headers, json={"is_active": False})
        self.assertEqual(r_off.status_code, 200)
        self.assertFalse(r_off.json()["movie"]["is_active"])

    def test_3_showtime_crud_conflict_cascade_free_slots_and_copy(self):
        """Kiểm thử Tạo/Sửa/Xóa suất lưu DB thật, chống trùng giờ, gợi ý khung trống, đẩy lùi Cascade và sao chép ngày."""
        movies = self.client.get("/api/v1/movies?active_only=true").json()["movies"]
        m1, m2 = movies[0]["id"], movies[1]["id"]
        test_date = "2099-12-20"
        copy_date = "2099-12-21"

        # 1. Tạo suất #1 lúc 09:00 (100p -> 10:40) tại room1
        s1_res = self.client.post(
            "/api/v1/showtimes",
            headers=self.mgr_headers,
            json={"room_id": "room1", "movie_id": m1, "date": test_date, "start_time": "09:00", "duration_minutes": 100},
        )
        self.assertEqual(s1_res.status_code, 200, s1_res.text)
        s1 = s1_res.json()["showtime"]

        # 2. Cố tạo suất trùng giờ 10:00 -> PHẢI bị chặn 409 Conflict
        s_overlap = self.client.post(
            "/api/v1/showtimes",
            headers=self.mgr_headers,
            json={"room_id": "room1", "movie_id": m2, "date": test_date, "start_time": "10:00", "duration_minutes": 100},
        )
        self.assertEqual(s_overlap.status_code, 409)

        # 3. Cố tạo suất cách chỉ 5 phút (10:45 < 10:55) -> PHẢI bị cảnh báo 409 thiếu nghỉ dọn phòng
        s_short_gap = self.client.post(
            "/api/v1/showtimes",
            headers=self.mgr_headers,
            json={"room_id": "room1", "movie_id": m2, "date": test_date, "start_time": "10:45", "duration_minutes": 100},
        )
        self.assertEqual(s_short_gap.status_code, 409)

        # 4. Lấy khung giờ trống gợi ý -> phải bắt đầu từ 10:55
        slots_res = self.client.get(f"/api/v1/showtimes/free-slots?room_id=room1&date={test_date}&duration_minutes=100")
        self.assertEqual(slots_res.status_code, 200)
        slots = slots_res.json()["slots"]
        self.assertTrue(any(sl["start_time"] == "10:55" for sl in slots))

        # 5. Tạo suất #2 lúc 10:55 (100p -> 12:35)
        s2_res = self.client.post(
            "/api/v1/showtimes",
            headers=self.mgr_headers,
            json={"room_id": "room1", "movie_id": m2, "date": test_date, "start_time": "10:55", "duration_minutes": 100},
        )
        self.assertEqual(s2_res.status_code, 200)
        s2 = s2_res.json()["showtime"]

        # 6. Kéo dài suất #1 thêm 20p (09:00 -> 11:00) với cascade_shift=True -> suất #2 phải tự đẩy lùi sang 11:15!
        upd_res = self.client.put(
            f"/api/v1/showtimes/{s1['id']}",
            headers=self.mgr_headers,
            json={"duration_minutes": 120, "cascade_shift": True, "reason": "Test cascade shift"},
        )
        self.assertEqual(upd_res.status_code, 200, upd_res.text)
        self.assertEqual(upd_res.json()["cascaded_count"], 1)
        self.assertIn(f"{test_date}T11:15", upd_res.json()["cascaded_show_ids"])

        # 7. Sao chép lịch ngày 2099-12-20 -> 2099-12-21
        cp_res = self.client.post(
            "/api/v1/showtimes/copy-day",
            headers=self.mgr_headers,
            json={"source_date": test_date, "target_date": copy_date},
        )
        self.assertEqual(cp_res.status_code, 200)
        self.assertEqual(cp_res.json()["copied_count"], 2)

        # 8. Xóa suất #2 sạch khỏi DB
        del_res = self.client.delete(f"/api/v1/showtimes/{s2['id']}", headers=self.mgr_headers)
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(del_res.json()["mode"], "deleted")

    def test_4_auto_scheduler_v2_dry_run_write_and_ticket_freeze(self):
        """Kiểm thử Auto-Scheduler v2 (7 quy tắc + Dry-Run + Lưu thật + Bảo vệ đóng băng suất đã có vé)."""
        # Tạo 2 phim có ngày khởi chiếu khớp năm 2099 để kiểm thử bộ lập lịch v2 biệt lập
        conn = sqlite3.connect(DB_PATH)
        try:
            # Dùng phim có sẵn bằng cách set test_date trong hạn chiếu hiện tại? Tốt hơn: tạo 2 phim test trong 2099!
            pass
        finally:
            conn.close()

        m_a = self.client.post(
            "/api/v1/movies",
            headers=self.mgr_headers,
            json={
                "title_vi": "Bom Tấn Test 2099",
                "title_original": "__TEST_UPGRADE_MOVIE__",
                "runtime_min": 120,
                "release_date": "2099-12-15",
                "end_date": "2099-12-30",
                "genres": "Hành động",
                "age_rating": "T13",
                "priority_tier": "blockbuster",
                "popularity": 200.0,
            },
        ).json()["movie"]
        m_b = self.client.post(
            "/api/v1/movies",
            headers=self.mgr_headers,
            json={
                "title_vi": "Hoạt Hình Gia Đình 2099",
                "title_original": "__TEST_UPGRADE_MOVIE__",
                "runtime_min": 95,
                "release_date": "2099-12-01",
                "end_date": "2099-12-30",
                "genres": "Hoạt hình, Gia đình",
                "age_rating": "P",
                "priority_tier": "standard",
                "popularity": 60.0,
            },
        ).json()["movie"]

        target_day = "2099-12-22"

        # 1. Chạy Dry-Run xem trước -> KHÔNG ghi DB
        dry_res = self.client.post(
            "/api/v1/showtimes/auto-schedule",
            headers=self.mgr_headers,
            json={
                "date": target_day,
                "days": 1,
                "mode": "fill_empty",
                "selected_movie_ids": [m_a["id"], m_b["id"]],
                "dry_run": True,
            },
        )
        self.assertEqual(dry_res.status_code, 200, dry_res.text)
        rep_dry = dry_res.json()["report"]
        self.assertEqual(rep_dry["status"], "preview")
        self.assertEqual(len(rep_dry["rules_catalog"]), 7)
        self.assertGreater(rep_dry["total_new_shows"], 12)
        # Xác nhận chưa ghi vào DB
        self.assertEqual(self.client.get(f"/api/v1/showtimes?date={target_day}").json()["count"], 0)

        # 2. Chạy Ghi thật (dry_run=False)
        write_res = self.client.post(
            "/api/v1/showtimes/auto-schedule",
            headers=self.mgr_headers,
            json={
                "date": target_day,
                "days": 1,
                "mode": "fill_empty",
                "selected_movie_ids": [m_a["id"], m_b["id"]],
                "dry_run": False,
            },
        )
        self.assertEqual(write_res.status_code, 200)
        created_shows = self.client.get(f"/api/v1/showtimes?date={target_day}").json()["showtimes"]
        self.assertEqual(len(created_shows), write_res.json()["report"]["total_new_shows"])

        # Kiểm chứng R7 (không lặp liên tiếp cùng 1 phim trong cùng 1 phòng)
        by_room = {}
        for s in created_shows:
            by_room.setdefault(s["room_id"], []).append(s)
        for rid, r_list in by_room.items():
            for i in range(len(r_list) - 1):
                self.assertNotEqual(r_list[i]["movie_id"], r_list[i + 1]["movie_id"], f"Phòng {rid} bị lặp liên tiếp!")

        # 3. Gắn 1 vé vào suất đầu tiên của room1 -> chạy rebuild_unlocked -> suất có vé PHẢI ĐÓNG BĂNG BẢO VỆ!
        locked_show = by_room["room1"][0]
        conn = sqlite3.connect(DB_PATH)
        try:
            conn.execute(
                "INSERT INTO tickets (room_id, show_id, ticket_id, seat_id, seat_tier) VALUES (?, ?, 'T_LOCK_99', 'A01', 'STANDARD')",
                (locked_show["room_id"], locked_show["show_id"]),
            )
            conn.commit()
        finally:
            conn.close()

        rebuild_res = self.client.post(
            "/api/v1/showtimes/auto-schedule",
            headers=self.mgr_headers,
            json={
                "date": target_day,
                "days": 1,
                "mode": "rebuild_unlocked",
                "selected_movie_ids": [m_a["id"], m_b["id"]],
                "dry_run": False,
            },
        )
        self.assertEqual(rebuild_res.status_code, 200)
        rep_reb = rebuild_res.json()["report"]
        self.assertEqual(rep_reb["total_frozen_shows"], 1)
        after_shows = self.client.get(f"/api/v1/showtimes?date={target_day}&room_id=room1").json()["showtimes"]
        self.assertTrue(any(s["show_id"] == locked_show["show_id"] for s in after_shows))

    def test_5_staff_blocked_from_admin_write_endpoints(self):
        """Nhân viên soát vé (non-manager) bị chặn 403 khi gọi các API quản trị phòng/ghế/phim/lịch chiếu."""
        if not self.staff_headers:
            self.skipTest("Không có tài khoản nhân viên để kiểm thử phân quyền.")
        for method, path, body in (
            ("POST", "/api/v1/rooms", {"room_id": "room_hack", "name": "Hack"}),
            ("POST", "/api/v1/rooms/room1/seats/manage", {"action": "add_seat", "row_label": "Z"}),
            ("POST", "/api/v1/movies", {"title_vi": "Hack", "runtime_min": 90}),
            ("POST", "/api/v1/showtimes", {"room_id": "room1", "movie_id": 1, "date": "2099-12-25", "start_time": "10:00"}),
            ("POST", "/api/v1/showtimes/auto-schedule", {"date": "2099-12-25", "dry_run": True}),
        ):
            r = self.client.request(method, path, headers=self.staff_headers, json=body)
            self.assertEqual(r.status_code, 403, f"Route {method} {path} phải chặn nhân viên 403!")


if __name__ == "__main__":
    unittest.main()
