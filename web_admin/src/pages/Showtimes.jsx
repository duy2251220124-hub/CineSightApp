import { useState, useEffect, useMemo, useCallback } from 'react';
import {
  getShowtimesWithMeta,
  getMovies,
  getRoomsConfig,
  createShowtime,
  updateShowtime,
  copyDayShowtimes,
  toggleMovieStatus,
  syncMovies,
} from '../api/cineSightApi';
import MovieEditorModal from '../components/showtimes/MovieEditorModal';
import AutoScheduleModal from '../components/showtimes/AutoScheduleModal';
import ShowtimeEditorModal from '../components/showtimes/ShowtimeEditorModal';
import '../styles/dashboard.css';

const MOVIE_COLOR_PALETTES = [
  { bg: 'linear-gradient(135deg, #0284c7, #0369a1)', border: '#0284c7', badge: '#075985', text: '#ffffff' },
  { bg: 'linear-gradient(135deg, #ea580c, #c2410c)', border: '#ea580c', badge: '#9a3412', text: '#ffffff' },
  { bg: 'linear-gradient(135deg, #16a34a, #15803d)', border: '#16a34a', badge: '#166534', text: '#ffffff' },
  { bg: 'linear-gradient(135deg, #7c3aed, #6d28d9)', border: '#7c3aed', badge: '#5b21b6', text: '#ffffff' },
  { bg: 'linear-gradient(135deg, #e11d48, #be123c)', border: '#e11d48', badge: '#9f1239', text: '#ffffff' },
  { bg: 'linear-gradient(135deg, #0d9488, #0f766e)', border: '#0d9488', badge: '#115e59', text: '#ffffff' },
  { bg: 'linear-gradient(135deg, #d97706, #b45309)', border: '#d97706', badge: '#92400e', text: '#ffffff' },
  { bg: 'linear-gradient(135deg, #4f46e5, #4338ca)', border: '#4f46e5', badge: '#3730a3', text: '#ffffff' },
];

const AGE_COLORS = {
  P: { bg: '#DCFCE7', color: '#166534' },
  K: { bg: '#DBEAFE', color: '#1E40AF' },
  T13: { bg: '#FEF3C7', color: '#92400E' },
  T16: { bg: '#FFEDD5', color: '#9A3412' },
  T18: { bg: '#FEE2E2', color: '#991B1B' },
};

const TIMELINE_START_HOUR = 8;
const TIMELINE_END_HOUR = 24;
const TIMELINE_TOTAL_MINUTES = (TIMELINE_END_HOUR - TIMELINE_START_HOUR) * 60;
const HOURS_ARRAY = Array.from({ length: TIMELINE_END_HOUR - TIMELINE_START_HOUR + 1 }, (_, i) => TIMELINE_START_HOUR + i);
const GAP_MINUTES = 15;

function getMovieColor(movieName = '') {
  let hash = 0;
  for (let i = 0; i < movieName.length; i++) {
    hash = (hash << 5) - hash + movieName.charCodeAt(i);
    hash |= 0;
  }
  return MOVIE_COLOR_PALETTES[Math.abs(hash) % MOVIE_COLOR_PALETTES.length];
}

function timeToMinutes(timeStr = '') {
  if (!timeStr || !timeStr.includes(':')) return 0;
  const [h, m] = timeStr.split(':').map(Number);
  return h * 60 + m;
}

function minutesToTime(totalMinutes) {
  const norm = ((totalMinutes % 1440) + 1440) % 1440;
  return `${String(Math.floor(norm / 60)).padStart(2, '0')}:${String(norm % 60).padStart(2, '0')}`;
}

function getTodayIso(now = new Date()) {
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
}

function getShowStatus(show, selectedDate, now = new Date()) {
  const todayIso = getTodayIso(now);
  if (selectedDate < todayIso) return 'past';
  if (selectedDate > todayIso) return 'upcoming';
  const currentMin = now.getHours() * 60 + now.getMinutes();
  const startMin = timeToMinutes(show.start_time);
  const endMin = startMin + (Number(show.duration_minutes) || 100);
  if (currentMin > endMin) return 'past';
  if (currentMin >= startMin && currentMin <= endMin) return 'ongoing';
  return 'upcoming';
}

function resolvePoster(pathVal) {
  if (!pathVal) return null;
  if (pathVal.startsWith('http://') || pathVal.startsWith('https://')) return pathVal;
  if (pathVal.startsWith('/')) return `https://image.tmdb.org/t/p/w185${pathVal}`;
  return pathVal;
}

export default function Showtimes({ onNavigateToTickets }) {
  const [currentTime, setCurrentTime] = useState(() => new Date());
  const todayIso = useMemo(() => getTodayIso(currentTime), [currentTime]);
  const [selectedDate, setSelectedDate] = useState(getTodayIso);
  const isToday = selectedDate === todayIso;

  const [viewMode, setViewMode] = useState('timeline'); // 'timeline' | 'catalog'
  const [showMovieSidebar, setShowMovieSidebar] = useState(true);

  const [showtimes, setShowtimes] = useState([]);
  const [movies, setMovies] = useState([]);
  const [rooms, setRooms] = useState([]);
  const [rulesCatalog, setRulesCatalog] = useState([]);
  const [loading, setLoading] = useState(true);
  const [syncingMovies, setSyncingMovies] = useState(false);

  // Filters
  const [searchQuery, setSearchQuery] = useState('');
  const [movieFilterTab, setMovieFilterTab] = useState('active'); // 'active' | 'upcoming' | 'inactive' | 'all'
  const [catalogSearch, setCatalogSearch] = useState('');
  const [catalogSourceFilter, setCatalogSourceFilter] = useState('all'); // 'all' | 'tmdb' | 'manual'
  const [catalogPriorityFilter, setCatalogPriorityFilter] = useState('all');

  // Modals
  const [showRulesDialog, setShowRulesDialog] = useState(false);
  const [showAutoModal, setShowAutoModal] = useState(false);
  const [showCopyModal, setShowCopyModal] = useState(false);
  const [copySourceDate, setCopySourceDate] = useState('');
  const [copyingDay, setCopyingDay] = useState(false);

  const [showtimeModal, setShowtimeModal] = useState(null); // { mode: 'create'|'edit', initialShow?, initialMovieId?, initialRoomId?, initialStartTime? }
  const [movieEditorModal, setMovieEditorModal] = useState(null); // { movie: obj | null }

  // Drag & Drop + Ghost Preview + Live Conflict Check
  const [dragPayload, setDragPayload] = useState(null); // { kind: 'show', show } | { kind: 'movie', movie }
  const [dragPreview, setDragPreview] = useState(null); // { roomId, startMin, endMin, duration, title, status: 'valid'|'gap_warn'|'overlap', message, suggestedMin? }

  // Undo Stack (stores last manual moves/edits for 1-click revert in SQLite!)
  const [undoStack, setUndoStack] = useState([]);
  const [toast, setToast] = useState(null);

  useEffect(() => {
    const timer = setInterval(() => setCurrentTime(new Date()), 30000);
    return () => clearInterval(timer);
  }, []);

  const showToast = useCallback((msg, type = 'success') => {
    setToast({ msg, type });
    setTimeout(() => setToast(null), 4000);
  }, []);

  const fetchAllData = useCallback(async (dateOverride = null) => {
    const targetDate = dateOverride || selectedDate;
    setLoading(true);
    try {
      const [showsMeta, moviesData, roomsData] = await Promise.all([
        getShowtimesWithMeta(null, targetDate),
        getMovies(false, targetDate), // Lấy toàn bộ kho phim (cả active & tạm dừng)
        getRoomsConfig(),
      ]);
      setShowtimes(showsMeta?.showtimes || []);
      setRulesCatalog(showsMeta?.rules?.auto_rules || []);
      setMovies(moviesData || []);
      setRooms(roomsData || []);
    } catch (err) {
      console.error('Lỗi tải dữ liệu lịch chiếu:', err);
      showToast('Lỗi tải dữ liệu lịch chiếu từ máy chủ.', 'error');
    } finally {
      setLoading(false);
    }
  }, [selectedDate, showToast]);

  useEffect(() => {
    fetchAllData(selectedDate);
  }, [selectedDate, fetchAllData]);

  // 7 ngày chọn nhanh (-2 .. +4 quanh hôm nay)
  const quickDates = useMemo(() => {
    const list = [];
    const today = new Date(currentTime);
    for (let i = -2; i < 5; i++) {
      const dt = new Date(today);
      dt.setDate(today.getDate() + i);
      const iso = `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')}`;
      let prefix = ['CN', 'T2', 'T3', 'T4', 'T5', 'T6', 'T7'][dt.getDay()];
      if (i === 0) prefix = 'Hôm nay';
      else if (i === -1) prefix = 'Hôm qua';
      list.push({ date: iso, label: `${prefix} (${String(dt.getDate()).padStart(2, '0')}/${String(dt.getMonth() + 1).padStart(2, '0')})`, isToday: i === 0 });
    }
    return list;
  }, [currentTime]);

  // Phân nhóm suất chiếu theo danh sách phòng động từ DB
  const showsByRoom = useMemo(() => {
    const map = {};
    const orderedRooms = rooms.length
      ? rooms
      : [
          { room_id: 'room1', name: 'Phòng chiếu số 1', total_seats: 136, status: 'active', screen_type: '2D Standard' },
          { room_id: 'room2', name: 'Phòng chiếu số 2', total_seats: 136, status: 'active', screen_type: '2D Standard' },
          { room_id: 'room3', name: 'Phòng chiếu số 3', total_seats: 132, status: 'active', screen_type: '2D Standard' },
          { room_id: 'room4', name: 'Phòng chiếu số 4', total_seats: 136, status: 'active', screen_type: '2D Standard' },
        ];

    orderedRooms.forEach(r => {
      map[r.room_id] = {
        room: r,
        label: r.name || r.room_id,
        totalSeats: r.total_seats || 136,
        status: r.status || 'active',
        screenType: r.screen_type || '2D Standard',
        shows: [],
      };
    });

    showtimes.forEach(s => {
      const rid = s.room_id || 'room1';
      if (!map[rid]) {
        map[rid] = {
          room: { room_id: rid, name: s.room_name || rid, total_seats: s.room_total_seats || 136, status: 'active' },
          label: s.room_name || rid,
          totalSeats: s.room_total_seats || 136,
          status: 'active',
          screenType: '2D Standard',
          shows: [],
        };
      }
      if (searchQuery.trim()) {
        const q = searchQuery.toLowerCase();
        const mName = (s.movie_name || s.movie_title || '').toLowerCase();
        if (!mName.includes(q)) return;
      }
      map[rid].shows.push(s);
    });

    Object.keys(map).forEach(rid => {
      map[rid].shows.sort((a, b) => timeToMinutes(a.start_time) - timeToMinutes(b.start_time));
    });
    return map;
  }, [rooms, showtimes, searchQuery]);

  // Danh sách phim lọc cho Movie Pool Sidebar
  const filteredPoolMovies = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return movies.filter(m => {
      if (movieFilterTab === 'active' && (!m.is_active || (m.release_date && m.release_date > selectedDate))) return false;
      if (movieFilterTab === 'upcoming' && (!m.is_active || !m.release_date || m.release_date <= selectedDate)) return false;
      if (movieFilterTab === 'inactive' && m.is_active) return false;
      if (q) {
        const hay = `${m.effective_title || ''} ${m.title_original || ''} ${m.genres || ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [movies, movieFilterTab, selectedDate, searchQuery]);

  // Danh sách phim lọc cho Tab Kho phim toàn màn hình
  const filteredCatalogMovies = useMemo(() => {
    const q = catalogSearch.trim().toLowerCase();
    return movies.filter(m => {
      if (movieFilterTab === 'active' && !m.is_active) return false;
      if (movieFilterTab === 'upcoming' && (!m.is_active || !m.release_date || m.release_date <= todayIso)) return false;
      if (movieFilterTab === 'inactive' && m.is_active) return false;
      if (catalogSourceFilter !== 'all' && m.source !== catalogSourceFilter) return false;
      if (catalogPriorityFilter !== 'all' && (m.priority_tier || 'standard') !== catalogPriorityFilter) return false;
      if (q) {
        const hay = `${m.effective_title || ''} ${m.title_vi || ''} ${m.title_original || ''} ${m.genres || ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [movies, movieFilterTab, catalogSourceFilter, catalogPriorityFilter, catalogSearch, todayIso]);

  const stats = useMemo(() => {
    const totalShows = showtimes.length;
    const uniqueMovies = new Set(showtimes.map(s => s.movie_id)).size;
    const totalTickets = showtimes.reduce((acc, s) => acc + (Number(s.sold_tickets_count) || 0), 0);
    return { totalShows, uniqueMovies, totalTickets };
  }, [showtimes]);

  const nowMin = currentTime.getHours() * 60 + currentTime.getMinutes();
  const currentTimeStr = `${String(currentTime.getHours()).padStart(2, '0')}:${String(currentTime.getMinutes()).padStart(2, '0')}`;

  // ================= CONFLICT EVALUATION FOR LIVE GHOST PREVIEW =================
  const evaluateDropCandidate = useCallback(
    (roomId, startMin, duration, excludeDbId = null) => {
      const endMin = startMin + duration;
      const roomShows = showtimes.filter(
        s => s.room_id === roomId && (excludeDbId == null || Number(s.id) !== Number(excludeDbId))
      );

      for (const s of roomShows) {
        const sStart = timeToMinutes(s.start_time);
        const sEnd = sStart + (Number(s.duration_minutes) || 100);
        if (startMin < sEnd && endMin > sStart) {
          return {
            status: 'overlap',
            message: `Trùng giờ với "${s.movie_name}" (${s.start_time}–${s.end_time})`,
          };
        }
      }

      for (const s of roomShows) {
        const sStart = timeToMinutes(s.start_time);
        const sEnd = sStart + (Number(s.duration_minutes) || 100);
        if (startMin >= sEnd && startMin - sEnd < GAP_MINUTES) {
          const suggestedMin = Math.ceil((sEnd + GAP_MINUTES) / 5) * 5;
          return {
            status: 'gap_warn',
            message: `Chỉ cách suất trước ${startMin - sEnd}p (<${GAP_MINUTES}p). Sẽ tự căn về ${minutesToTime(suggestedMin)}`,
            suggestedMin,
          };
        }
        if (sStart >= endMin && sStart - endMin < GAP_MINUTES) {
          const suggestedMin = Math.floor((sStart - GAP_MINUTES - duration) / 5) * 5;
          return {
            status: 'gap_warn',
            message: `Chỉ cách suất sau ${sStart - endMin}p (<${GAP_MINUTES}p). Sẽ tự căn về ${minutesToTime(suggestedMin)}`,
            suggestedMin: suggestedMin >= TIMELINE_START_HOUR * 60 ? suggestedMin : null,
          };
        }
      }

      return { status: 'valid', message: 'Khung giờ hợp lệ (đủ ≥15p dọn phòng)' };
    },
    [showtimes]
  );

  // ================= DRAG & DROP HANDLERS (BOTH SHOWS & MOVIES!) =================
  const handleDragStartShow = (e, show) => {
    if ((show.sold_tickets_count || 0) > 0) {
      e.preventDefault();
      showToast(`Suất "${show.movie_name}" đã có ${show.sold_tickets_count} vé quét nên bị khóa kéo thả. Bấm vào suất để xem/điều chỉnh thời lượng.`, 'error');
      return;
    }
    setDragPayload({ kind: 'show', show });
    e.dataTransfer.setData('text/plain', `show:${show.id}`);
    e.dataTransfer.effectAllowed = 'move';
  };

  const handleDragStartMovie = (e, movie) => {
    setDragPayload({ kind: 'movie', movie });
    e.dataTransfer.setData('text/plain', `movie:${movie.id}`);
    e.dataTransfer.effectAllowed = 'copy';
  };

  const computeDragPreview = (e, roomId) => {
    if (!dragPayload) return null;
    const rect = e.currentTarget.getBoundingClientRect();
    const offsetX = Math.max(0, Math.min(rect.width, e.clientX - rect.left));
    const ratio = offsetX / rect.width;
    const rawMin = TIMELINE_START_HOUR * 60 + ratio * TIMELINE_TOTAL_MINUTES;
    const snappedMin = Math.max(
      TIMELINE_START_HOUR * 60,
      Math.min(TIMELINE_END_HOUR * 60 - 30, Math.round(rawMin / 5) * 5)
    );
    const duration =
      dragPayload.kind === 'show'
        ? Number(dragPayload.show.duration_minutes) || 100
        : Number(dragPayload.movie.effective_runtime) || 110;
    const title =
      dragPayload.kind === 'show'
        ? dragPayload.show.movie_name
        : dragPayload.movie.effective_title;
    const excludeId = dragPayload.kind === 'show' ? dragPayload.show.id : null;
    const evalRes = evaluateDropCandidate(roomId, snappedMin, duration, excludeId);

    return {
      roomId,
      startMin: snappedMin,
      endMin: snappedMin + duration,
      duration,
      title,
      ...evalRes,
    };
  };

  const handleDragOverTrack = (e, roomId) => {
    e.preventDefault();
    if (!dragPayload) return;
    e.dataTransfer.dropEffect = dragPayload.kind === 'movie' ? 'copy' : 'move';
    const preview = computeDragPreview(e, roomId);
    setDragPreview(preview);
  };

  const handleDropOnTrack = async (e, targetRoomId) => {
    e.preventDefault();
    const preview = computeDragPreview(e, targetRoomId);
    const currentDrag = dragPayload;
    setDragPayload(null);
    setDragPreview(null);
    if (!currentDrag || !preview) return;

    const targetRoomObj = showsByRoom[targetRoomId];
    if (targetRoomObj?.status === 'closed') {
      showToast(`Phòng "${targetRoomObj.label}" đang Tạm đóng, không thể xếp lịch.`, 'error');
      return;
    }

    if (preview.status === 'overlap') {
      showToast(`Không thể thả: ${preview.message}`, 'error');
      return;
    }

    // Nếu thiếu vài phút nghỉ dọn phòng -> tự căn snap sang suggestedMin nếu hợp lệ!
    let finalStartMin = preview.startMin;
    if (preview.status === 'gap_warn' && preview.suggestedMin != null) {
      const recheck = evaluateDropCandidate(
        targetRoomId,
        preview.suggestedMin,
        preview.duration,
        currentDrag.kind === 'show' ? currentDrag.show.id : null
      );
      if (recheck.status === 'valid') {
        finalStartMin = preview.suggestedMin;
      }
    }
    const startTimeStr = minutesToTime(finalStartMin);

    try {
      if (currentDrag.kind === 'movie') {
        const res = await createShowtime({
          room_id: targetRoomId,
          movie_id: currentDrag.movie.id,
          date: selectedDate,
          start_time: startTimeStr,
          duration_minutes: preview.duration,
          format_type: currentDrag.movie.format_type || '2D Phụ đề',
          gap_minutes: GAP_MINUTES,
          reason: 'Kéo thả từ danh sách phim',
        });
        showToast(res.message || `Đã xếp "${currentDrag.movie.effective_title}" lúc ${startTimeStr}`);
      } else {
        const oldShow = currentDrag.show;
        const res = await updateShowtime(oldShow.id, {
          room_id: targetRoomId,
          movie_id: oldShow.movie_id,
          date: selectedDate,
          start_time: startTimeStr,
          duration_minutes: oldShow.duration_minutes,
          format_type: oldShow.format_type,
          gap_minutes: GAP_MINUTES,
          reason: `Kéo thả thủ công từ ${oldShow.room_id} (${oldShow.start_time})`,
        });
        setUndoStack(prev => [
          {
            id: oldShow.id,
            prevRoomId: oldShow.room_id,
            prevMovieId: oldShow.movie_id,
            prevDate: oldShow.date,
            prevStartTime: oldShow.start_time,
            prevDuration: oldShow.duration_minutes,
            label: `${oldShow.movie_name} (${oldShow.start_time} → ${startTimeStr})`,
          },
          ...prev.slice(0, 9),
        ]);
        showToast(res.message || `Đã dời "${oldShow.movie_name}" sang ${startTimeStr} (đã lưu CSDL).`);
      }
      await fetchAllData(selectedDate);
    } catch (err) {
      showToast(err.response?.data?.error || err.message || 'Xung đột khi lưu lịch chiếu', 'error');
    }
  };

  // Click trực tiếp lên vùng trống trên thanh phòng -> mở Form tạo suất chiếu đúng giờ vừa bấm!
  const handleClickEmptyTrack = (e, roomId) => {
    if (e.target !== e.currentTarget) return;
    const roomMeta = showsByRoom[roomId];
    if (roomMeta?.status === 'closed') {
      showToast(`Phòng ${roomMeta.label} đang Tạm đóng.`, 'error');
      return;
    }
    const rect = e.currentTarget.getBoundingClientRect();
    const offsetX = Math.max(0, Math.min(rect.width, e.clientX - rect.left));
    const ratio = offsetX / rect.width;
    const rawMin = TIMELINE_START_HOUR * 60 + ratio * TIMELINE_TOTAL_MINUTES;
    const snappedMin = Math.max(TIMELINE_START_HOUR * 60, Math.min(22 * 60 + 30, Math.round(rawMin / 5) * 5));
    setShowtimeModal({
      mode: 'create',
      initialRoomId: roomId,
      initialStartTime: minutesToTime(snappedMin),
    });
  };

  // Hoàn tác thao tác dời/sửa gần nhất
  const handleUndo = async () => {
    if (undoStack.length === 0) return;
    const last = undoStack[0];
    try {
      await updateShowtime(last.id, {
        room_id: last.prevRoomId,
        movie_id: last.prevMovieId,
        date: last.prevDate,
        start_time: last.prevStartTime,
        duration_minutes: last.prevDuration,
        allow_short_gap: true,
        reason: 'Hoàn tác thao tác thủ công',
      });
      setUndoStack(prev => prev.slice(1));
      showToast(`↩ Đã hoàn tác: ${last.label}`);
      await fetchAllData(selectedDate);
    } catch (err) {
      showToast(err.response?.data?.error || 'Không thể hoàn tác thao tác này.', 'error');
    }
  };

  // Đồng bộ phim TMDB / Snapshot
  const handleSyncMovies = async () => {
    setSyncingMovies(true);
    try {
      const res = await syncMovies();
      showToast(res.message || 'Đồng bộ danh mục phim thành công.');
      await fetchAllData(selectedDate);
    } catch (err) {
      showToast(err.response?.data?.error || err.message || 'Lỗi đồng bộ phim', 'error');
    } finally {
      setSyncingMovies(false);
    }
  };

  // Sao chép lịch từ ngày khác sang selectedDate
  const handleCopyDaySubmit = async (e) => {
    e.preventDefault();
    if (!copySourceDate) return;
    setCopyingDay(true);
    try {
      const res = await copyDayShowtimes({
        source_date: copySourceDate,
        target_date: selectedDate,
        gap_minutes: GAP_MINUTES,
      });
      showToast(res.message || 'Đã sao chép lịch chiếu.');
      setShowCopyModal(false);
      await fetchAllData(selectedDate);
    } catch (err) {
      showToast(err.response?.data?.error || err.message || 'Lỗi sao chép lịch ngày', 'error');
    } finally {
      setCopyingDay(false);
    }
  };

  // Bật/tắt trạng thái chiếu của phim
  const handleQuickToggleMovie = async (movie) => {
    try {
      const res = await toggleMovieStatus(movie.id, !movie.is_active);
      showToast(res.message || 'Đã đổi trạng thái phim.');
      await fetchAllData(selectedDate);
    } catch (err) {
      showToast(err.response?.data?.error || 'Lỗi đổi trạng thái phim', 'error');
    }
  };

  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        height: '100vh',
        padding: '10px 14px',
        boxSizing: 'border-box',
        gap: 8,
        background: 'var(--bg-dark)',
        color: 'var(--text-main)',
        overflow: 'hidden',
      }}
    >
      {/* TOAST */}
      {toast && (
        <div
          style={{
            position: 'fixed',
            top: 18,
            right: 22,
            background: toast.type === 'error' ? '#991B1B' : '#0F172A',
            color: '#FFFFFF',
            padding: '10px 16px',
            borderRadius: 8,
            fontSize: 12.5,
            fontWeight: 600,
            boxShadow: '0 10px 25px rgba(0,0,0,0.22)',
            zIndex: 12000,
            border: toast.type === 'error' ? '1px solid #FCA5A5' : '1px solid #334155',
            maxWidth: 460,
          }}
        >
          {toast.msg}
        </div>
      )}

      {/* 1. HEADER & ACTION BAR */}
      <header
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 8,
          background: '#FFFFFF',
          padding: '8px 14px',
          borderRadius: 8,
          border: '1px solid #CBD5E1',
          flexShrink: 0,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <div style={{ fontSize: 16, fontWeight: 800, color: 'var(--brand-blue)', letterSpacing: '-0.3px' }}>
            QUẢN LÝ LỊCH CHIẾU &amp; KHO PHIM
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, background: '#F1F5F9', padding: '4px 10px', borderRadius: 6, fontSize: 11.5, fontWeight: 600, border: '1px solid #E2E8F0' }}>
            <span style={{ color: '#0369A1' }}><strong>{stats.totalShows}</strong> suất</span>
            <span style={{ color: '#CBD5E1' }}>|</span>
            <span style={{ color: '#15803D' }}><strong>{stats.uniqueMovies}</strong>/{movies.length} phim</span>
            <span style={{ color: '#CBD5E1' }}>|</span>
            <span style={{ color: '#7C3AED' }}><strong>{stats.totalTickets}</strong> vé đã soát</span>
          </div>
        </div>

        <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
          <button
            onClick={() => setShowtimeModal({ mode: 'create', initialRoomId: rooms[0]?.room_id || 'room1', initialStartTime: '09:00' })}
            style={{ background: 'var(--brand-blue)', border: 'none', color: '#FFFFFF', padding: '6px 12px', borderRadius: 6, fontSize: 12, fontWeight: 700, cursor: 'pointer' }}
          >
            + Thêm suất
          </button>
          <button
            onClick={() => setShowAutoModal(true)}
            style={{ background: '#7C3AED', border: 'none', color: '#FFFFFF', padding: '6px 12px', borderRadius: 6, fontSize: 12, fontWeight: 700, cursor: 'pointer' }}
          >
            ⚡ Tự động xếp lịch
          </button>
          <button
            onClick={() => {
              const dt = new Date(selectedDate + 'T00:00:00');
              dt.setDate(dt.getDate() - 1);
              setCopySourceDate(dt.toISOString().slice(0, 10));
              setShowCopyModal(true);
            }}
            style={{ background: '#FFFFFF', border: '1px solid #CBD5E1', color: '#0F172A', padding: '6px 10px', borderRadius: 6, fontSize: 11.5, fontWeight: 700, cursor: 'pointer' }}
          >
            📋 Chép ngày
          </button>
          <button
            onClick={handleUndo}
            disabled={undoStack.length === 0}
            title={undoStack.length ? `Hoàn tác: ${undoStack[0].label}` : 'Chưa có thao tác kéo/sửa gần đây'}
            style={{
              background: '#FFFFFF',
              border: '1px solid #CBD5E1',
              color: undoStack.length ? '#0F172A' : '#94A3B8',
              padding: '6px 10px',
              borderRadius: 6,
              fontSize: 11.5,
              fontWeight: 700,
              cursor: undoStack.length ? 'pointer' : 'not-allowed',
            }}
          >
            ↩ Hoàn tác {undoStack.length > 0 ? `(${undoStack.length})` : ''}
          </button>
          <button
            onClick={handleSyncMovies}
            disabled={syncingMovies}
            style={{ background: '#F0FDF4', border: '1px solid #86EFAC', color: '#166534', padding: '6px 10px', borderRadius: 6, fontSize: 11.5, fontWeight: 700, cursor: 'pointer' }}
          >
            {syncingMovies ? 'Đang đồng bộ...' : '🔄 Đồng bộ phim'}
          </button>
          <button
            onClick={() => setShowRulesDialog(true)}
            style={{ background: '#FFFFFF', border: '1px solid #CBD5E1', color: '#334155', padding: '6px 10px', borderRadius: 6, fontSize: 11.5, fontWeight: 700, cursor: 'pointer' }}
          >
            📖 7 Quy tắc
          </button>
        </div>
      </header>

      {/* 2. THANH CHUYỂN CHẾ ĐỘ & CHỌN NGÀY */}
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 8,
          background: '#FFFFFF',
          padding: '6px 12px',
          borderRadius: 8,
          border: '1px solid #E2E8F0',
          flexShrink: 0,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <div style={{ display: 'inline-flex', background: '#F1F5F9', padding: 3, borderRadius: 6, border: '1px solid #E2E8F0' }}>
            <button
              onClick={() => setViewMode('timeline')}
              style={{
                background: viewMode === 'timeline' ? '#FFFFFF' : 'transparent',
                color: viewMode === 'timeline' ? '#0F172A' : '#64748B',
                border: viewMode === 'timeline' ? '1px solid #CBD5E1' : '1px solid transparent',
                padding: '4px 12px',
                borderRadius: 4,
                cursor: 'pointer',
                fontWeight: 700,
                fontSize: 11.5,
              }}
            >
              Lịch chiếu &amp; Xếp lịch
            </button>
            <button
              onClick={() => setViewMode('catalog')}
              style={{
                background: viewMode === 'catalog' ? '#FFFFFF' : 'transparent',
                color: viewMode === 'catalog' ? '#0F172A' : '#64748B',
                border: viewMode === 'catalog' ? '1px solid #CBD5E1' : '1px solid transparent',
                padding: '4px 12px',
                borderRadius: 4,
                cursor: 'pointer',
                fontWeight: 700,
                fontSize: 11.5,
              }}
            >
              Kho phim ({movies.length})
            </button>
          </div>

          {viewMode === 'timeline' && (
            <button
              onClick={() => setShowMovieSidebar(v => !v)}
              style={{
                background: showMovieSidebar ? '#EFF6FF' : '#FFFFFF',
                border: '1px solid #CBD5E1',
                color: showMovieSidebar ? '#1D4ED8' : '#475569',
                padding: '4px 10px',
                borderRadius: 6,
                fontSize: 11.5,
                fontWeight: 700,
                cursor: 'pointer',
              }}
            >
              {showMovieSidebar ? '◀ Ẩn danh sách phim' : `▶ Hiện danh sách phim (${movies.length})`}
            </button>
          )}
        </div>

        {/* Thanh ngày */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap' }}>
          {quickDates.map(item => {
            const isSelected = selectedDate === item.date;
            return (
              <button
                key={item.date}
                onClick={() => setSelectedDate(item.date)}
                style={{
                  background: isSelected ? 'rgba(37, 99, 235, 0.12)' : item.isToday ? '#F0FDF4' : '#FFFFFF',
                  color: isSelected ? 'var(--brand-blue)' : item.isToday ? '#166534' : '#475569',
                  border: isSelected ? '1.5px solid var(--brand-blue)' : item.isToday ? '1px solid #86EFAC' : '1px solid #CBD5E1',
                  padding: '3px 7px',
                  borderRadius: 5,
                  fontSize: 11,
                  cursor: 'pointer',
                  fontWeight: isSelected || item.isToday ? 700 : 500,
                }}
              >
                {item.label}
              </button>
            );
          })}
          <input
            type="date"
            value={selectedDate}
            onChange={e => setSelectedDate(e.target.value)}
            className="soc-input"
            style={{ width: 118, padding: '3px 6px', fontSize: 11 }}
          />
          {!isToday && (
            <button
              onClick={() => setSelectedDate(todayIso)}
              style={{ background: '#EFF6FF', color: '#1D4ED8', border: '1px solid #BFDBFE', padding: '3px 8px', borderRadius: 5, fontSize: 11, fontWeight: 700, cursor: 'pointer' }}
            >
              Hôm nay
            </button>
          )}
        </div>

        <input
          type="text"
          placeholder="Tìm nhanh phim..."
          value={searchQuery}
          onChange={e => setSearchQuery(e.target.value)}
          className="soc-input"
          style={{ width: 170, fontSize: 11.5, padding: '4px 8px' }}
        />
      </div>

      {/* 3. VIEW 1: SPLIT-WORKSPACE (DANH SÁCH PHIM BÊN TRÁI + TIMELINE TƯƠNG TÁC BÊN PHẢI) */}
      {viewMode === 'timeline' && (
        <div style={{ flex: 1, minHeight: 0, display: 'flex', gap: 10, overflow: 'hidden' }}>
          {/* CỘT TRÁI: MOVIE POOL (DANH SÁCH PHIM LẤY VỀ - KÉO THẢ TRỰC TIẾP VÀO TIMELINE) */}
          {showMovieSidebar && (
            <aside
              style={{
                width: 295,
                flexShrink: 0,
                background: '#FFFFFF',
                borderRadius: 8,
                border: '1px solid #CBD5E1',
                display: 'flex',
                flexDirection: 'column',
                overflow: 'hidden',
              }}
            >
              <div style={{ padding: '8px 10px', background: '#F8FAFC', borderBottom: '1px solid #E2E8F0' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                  <strong style={{ fontSize: 12.5, color: '#0F172A' }}>
                    🎬 DANH SÁCH PHIM ({filteredPoolMovies.length}/{movies.length})
                  </strong>
                  <button
                    onClick={() => setMovieEditorModal({ movie: null })}
                    style={{ background: '#EFF6FF', border: '1px solid #93C5FD', color: '#1D4ED8', fontSize: 10.5, fontWeight: 700, padding: '2px 7px', borderRadius: 4, cursor: 'pointer' }}
                  >
                    + Thêm phim
                  </button>
                </div>

                {/* Bộ lọc nhỏ trạng thái phim */}
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 3 }}>
                  {[
                    { k: 'active', l: 'Đang chiếu' },
                    { k: 'upcoming', l: 'Sắp chiếu' },
                    { k: 'inactive', l: 'Tạm dừng' },
                    { k: 'all', l: 'Tất cả' },
                  ].map(tab => (
                    <button
                      key={tab.k}
                      onClick={() => setMovieFilterTab(tab.k)}
                      style={{
                        padding: '3px 2px',
                        fontSize: 10,
                        fontWeight: 700,
                        borderRadius: 4,
                        cursor: 'pointer',
                        border: movieFilterTab === tab.k ? '1px solid #2563EB' : '1px solid #E2E8F0',
                        background: movieFilterTab === tab.k ? '#2563EB' : '#FFFFFF',
                        color: movieFilterTab === tab.k ? '#FFFFFF' : '#475569',
                      }}
                    >
                      {tab.l}
                    </button>
                  ))}
                </div>
                <div style={{ fontSize: 10, color: '#64748B', marginTop: 5 }}>
                  💡 <strong>Kéo phim</strong> thả thẳng vào khung giờ trống của phòng bất kỳ bên phải để xếp lịch!
                </div>
              </div>

              <div style={{ flex: 1, overflowY: 'auto', padding: 8, display: 'flex', flexDirection: 'column', gap: 7 }}>
                {filteredPoolMovies.map(m => {
                  const poster = resolvePoster(m.poster_path);
                  const ageStyle = AGE_COLORS[m.age_rating] || AGE_COLORS.P;
                  return (
                    <div
                      key={m.id}
                      draggable={m.is_active}
                      onDragStart={e => handleDragStartMovie(e, m)}
                      onDragEnd={() => { setDragPayload(null); setDragPreview(null); }}
                      style={{
                        display: 'flex',
                        gap: 8,
                        padding: 7,
                        borderRadius: 7,
                        border: m.priority_tier === 'blockbuster' ? '1px solid #FDBA74' : '1px solid #E2E8F0',
                        background: m.is_active ? '#FFFFFF' : '#F8FAFC',
                        cursor: m.is_active ? 'grab' : 'default',
                        opacity: m.is_active ? 1 : 0.65,
                        boxShadow: '0 1px 2px rgba(15,23,42,0.04)',
                      }}
                      title={m.is_active ? `Kéo "${m.effective_title}" thả vào Timeline để tạo suất chiếu` : 'Phim đang tạm dừng'}
                    >
                      <div style={{ width: 42, height: 60, borderRadius: 4, overflow: 'hidden', background: '#E2E8F0', flexShrink: 0 }}>
                        {poster ? (
                          <img src={poster} alt={m.effective_title} style={{ width: '100%', height: '100%', objectFit: 'cover' }} />
                        ) : (
                          <div style={{ width: '100%', height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 9, color: '#94A3B8' }}>No Img</div>
                        )}
                      </div>

                      <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', justifyContent: 'space-between' }}>
                        <div>
                          <div style={{ fontSize: 11.5, fontWeight: 800, color: '#0F172A', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                            {m.effective_title}
                          </div>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 4, flexWrap: 'wrap', marginTop: 2 }}>
                            <span style={{ fontSize: 9.5, fontWeight: 800, padding: '0 4px', borderRadius: 3, background: ageStyle.bg, color: ageStyle.color }}>
                              {m.age_rating || 'P'}
                            </span>
                            <span style={{ fontSize: 10, fontFamily: 'JetBrains Mono, monospace', fontWeight: 700, color: '#334155' }}>
                              {m.effective_runtime}p
                            </span>
                            {m.priority_tier === 'blockbuster' && (
                              <span style={{ fontSize: 9.5, fontWeight: 800, color: '#EA580C', background: '#FFF7ED', padding: '0 4px', borderRadius: 3 }}>🔥 HOT</span>
                            )}
                            {m.vote_average > 0 && (
                              <span style={{ fontSize: 9.5, fontWeight: 700, color: '#B45309' }}>★{m.vote_average}</span>
                            )}
                          </div>
                        </div>

                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 4 }}>
                          <span style={{ fontSize: 10, fontWeight: 700, color: (m.scheduled_count_day || 0) > 0 ? '#15803D' : '#94A3B8' }}>
                            {m.scheduled_count_day || 0} suất hôm nay
                          </span>
                          <div style={{ display: 'flex', gap: 4 }}>
                            <button
                              type="button"
                              onClick={() => setMovieEditorModal({ movie: m })}
                              style={{ background: '#F1F5F9', border: '1px solid #CBD5E1', color: '#334155', fontSize: 10, fontWeight: 700, padding: '2px 6px', borderRadius: 4, cursor: 'pointer' }}
                            >
                              Sửa
                            </button>
                            {m.is_active && (
                              <button
                                type="button"
                                onClick={() => setShowtimeModal({ mode: 'create', initialMovieId: m.id, initialRoomId: rooms[0]?.room_id || 'room1', initialStartTime: '09:00' })}
                                style={{ background: '#EFF6FF', border: '1px solid #93C5FD', color: '#1D4ED8', fontSize: 10, fontWeight: 700, padding: '2px 6px', borderRadius: 4, cursor: 'pointer' }}
                              >
                                + Xếp
                              </button>
                            )}
                          </div>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            </aside>
          )}

          {/* CỘT PHẢI: BẢNG TIMELINE ĐA PHÒNG TƯƠNG TÁC */}
          <div
            style={{
              flex: 1,
              minWidth: 0,
              minHeight: 0,
              background: '#FFFFFF',
              borderRadius: 8,
              border: '1px solid #CBD5E1',
              display: 'flex',
              flexDirection: 'column',
              overflow: 'hidden',
            }}
          >
            {/* Banner hướng dẫn & trạng thái kéo thả trực tiếp */}
            <div
              style={{
                padding: '6px 12px',
                background: dragPreview
                  ? dragPreview.status === 'overlap'
                    ? '#FEF2F2'
                    : dragPreview.status === 'gap_warn'
                    ? '#FFFBEB'
                    : '#F0FDF4'
                  : '#F8FAFC',
                borderBottom: '1px solid #E2E8F0',
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                flexWrap: 'wrap',
                gap: 8,
                flexShrink: 0,
              }}
            >
              {dragPreview ? (
                <div
                  style={{
                    fontSize: 12,
                    fontWeight: 800,
                    color:
                      dragPreview.status === 'overlap'
                        ? '#DC2626'
                        : dragPreview.status === 'gap_warn'
                        ? '#B45309'
                        : '#15803D',
                  }}
                >
                  {dragPreview.status === 'overlap' ? '⛔ ' : dragPreview.status === 'gap_warn' ? '⚠️ ' : '✅ '}
                  [{showsByRoom[dragPreview.roomId]?.label}] {minutesToTime(dragPreview.startMin)} – {minutesToTime(dragPreview.endMin)} ({dragPreview.duration}p) • {dragPreview.title} — {dragPreview.message}
                </div>
              ) : (
                <>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
                    <span style={{ fontSize: 12.5, fontWeight: 800, color: '#0F172A' }}>
                      LỊCH NGÀY <span style={{ color: 'var(--brand-blue)' }}>{selectedDate}</span>
                    </span>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 10, fontSize: 10.5, color: '#475569' }}>
                      <span><span style={{ display: 'inline-block', width: 7, height: 7, borderRadius: '50%', background: '#DC2626', marginRight: 4 }} />Đang chiếu</span>
                      <span><span style={{ display: 'inline-block', width: 7, height: 7, borderRadius: '50%', background: '#2563EB', marginRight: 4 }} />Sắp chiếu</span>
                      <span><span style={{ display: 'inline-block', width: 7, height: 7, borderRadius: '50%', background: '#94A3B8', marginRight: 4 }} />Đã chiếu</span>
                    </div>
                  </div>
                  <div style={{ fontSize: 11, color: '#475569', display: 'flex', gap: 12 }}>
                    <span><strong>Bấm khoảng trống</strong> để thêm suất</span>
                    <span><strong>Kéo thả</strong> (kiểm tra trùng &amp; lưu DB)</span>
                    <span><strong>Bấm khối phim</strong> để sửa/đẩy lùi</span>
                  </div>
                </>
              )}
            </div>

            {loading ? (
              <div style={{ padding: 40, textAlign: 'center', color: '#64748B' }}>Đang tải lịch chiếu từ SQLite...</div>
            ) : (
              <div style={{ flex: 1, minHeight: 0, overflow: 'auto', padding: '6px 12px 10px' }}>
                <div style={{ minWidth: 960, display: 'flex', flexDirection: 'column', minHeight: '100%' }}>
                  {/* Thước giờ 08:00 - 24:00 */}
                  <div style={{ display: 'flex', borderBottom: '2px solid #E2E8F0', paddingBottom: 4, marginBottom: 6, height: 22, flexShrink: 0 }}>
                    <div style={{ width: 138, flexShrink: 0, fontSize: 11, fontWeight: 700, color: '#64748B' }}>PHÒNG CHIẾU</div>
                    <div style={{ flex: 1, position: 'relative' }}>
                      {HOURS_ARRAY.map(h => {
                        const leftPct = ((h - TIMELINE_START_HOUR) / (TIMELINE_END_HOUR - TIMELINE_START_HOUR)) * 100;
                        const isPrime = h >= 18 && h <= 22;
                        return (
                          <div
                            key={h}
                            style={{
                              position: 'absolute',
                              left: `${leftPct}%`,
                              transform: 'translateX(-50%)',
                              fontSize: 10.5,
                              fontWeight: 700,
                              fontFamily: 'JetBrains Mono, monospace',
                              color: isPrime ? '#D97706' : '#64748B',
                            }}
                          >
                            {String(h).padStart(2, '0')}:00
                          </div>
                        );
                      })}
                      {isToday && nowMin >= TIMELINE_START_HOUR * 60 && nowMin <= TIMELINE_END_HOUR * 60 && (
                        <div
                          style={{
                            position: 'absolute',
                            left: `${((nowMin - TIMELINE_START_HOUR * 60) / TIMELINE_TOTAL_MINUTES) * 100}%`,
                            transform: 'translateX(-50%)',
                            top: -3,
                            background: '#EF4444',
                            color: '#FFFFFF',
                            fontSize: 9,
                            fontWeight: 800,
                            padding: '1px 5px',
                            borderRadius: 4,
                            fontFamily: 'JetBrains Mono, monospace',
                            zIndex: 20,
                            pointerEvents: 'none',
                          }}
                        >
                          {currentTimeStr}
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Các hàng phòng chiếu động */}
                  <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: 6 }}>
                    {Object.entries(showsByRoom).map(([roomId, roomData]) => {
                      const isTarget = dragPreview?.roomId === roomId;
                      const primeLeftPct = ((18 - TIMELINE_START_HOUR) / (TIMELINE_END_HOUR - TIMELINE_START_HOUR)) * 100;
                      const primeWidthPct = ((22 - 18) / (TIMELINE_END_HOUR - TIMELINE_START_HOUR)) * 100;

                      return (
                        <div
                          key={roomId}
                          style={{
                            flex: 1,
                            minHeight: 74,
                            maxHeight: 112,
                            display: 'flex',
                            alignItems: 'center',
                            padding: '3px 0',
                            borderBottom: '1px dashed #E2E8F0',
                          }}
                        >
                          {/* Tên phòng bên trái */}
                          <div style={{ width: 138, flexShrink: 0, paddingRight: 8 }}>
                            <div style={{ fontWeight: 800, fontSize: 12.5, color: '#0F172A', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                              {roomData.label}
                            </div>
                            <div style={{ fontSize: 10.5, color: '#64748B', marginTop: 2 }}>
                              {roomData.shows.length} suất • {roomData.totalSeats} ghế
                            </div>
                            {roomData.status !== 'active' && (
                              <span style={{ display: 'inline-block', marginTop: 2, fontSize: 9.5, fontWeight: 800, background: '#FEF3C7', color: '#B45309', padding: '1px 5px', borderRadius: 3 }}>
                                {roomData.status === 'maintenance' ? 'BẢO TRÌ' : 'TẠM ĐÓNG'}
                              </span>
                            )}
                          </div>

                          {/* Đường ray Timeline */}
                          <div
                            onClick={e => handleClickEmptyTrack(e, roomId)}
                            onDragOver={e => handleDragOverTrack(e, roomId)}
                            onDragLeave={() => {
                              if (dragPreview?.roomId === roomId) setDragPreview(null);
                            }}
                            onDrop={e => handleDropOnTrack(e, roomId)}
                            style={{
                              flex: 1,
                              position: 'relative',
                              height: '100%',
                              minHeight: 68,
                              background: isTarget ? '#EFF6FF' : roomData.status !== 'active' ? '#FFFBEB' : '#F8FAFC',
                              borderRadius: 6,
                              border: isTarget
                                ? dragPreview.status === 'overlap'
                                  ? '2px dashed #DC2626'
                                  : dragPreview.status === 'gap_warn'
                                  ? '2px dashed #D97706'
                                  : '2px dashed #16A34A'
                                : '1px solid #E2E8F0',
                              cursor: 'crosshair',
                              overflow: 'hidden',
                            }}
                          >
                            {/* Dải tô nền nhẹ cho Khung Giờ vàng 18:00 - 22:00 */}
                            <div
                              style={{
                                position: 'absolute',
                                left: `${primeLeftPct}%`,
                                width: `${primeWidthPct}%`,
                                top: 0,
                                bottom: 0,
                                background: 'rgba(251, 191, 36, 0.08)',
                                pointerEvents: 'none',
                              }}
                              title="Khung giờ vàng (18:00 - 22:00)"
                            />

                            {/* Vạch lưới dọc từng giờ */}
                            {HOURS_ARRAY.map(h => {
                              const leftPct = ((h - TIMELINE_START_HOUR) / (TIMELINE_END_HOUR - TIMELINE_START_HOUR)) * 100;
                              return (
                                <div
                                  key={h}
                                  style={{
                                    position: 'absolute',
                                    left: `${leftPct}%`,
                                    top: 0,
                                    bottom: 0,
                                    width: 1,
                                    background: '#E2E8F0',
                                    pointerEvents: 'none',
                                  }}
                                />
                              );
                            })}

                            {/* Vạch đỏ giờ hiện tại */}
                            {isToday && nowMin >= TIMELINE_START_HOUR * 60 && nowMin <= TIMELINE_END_HOUR * 60 && (
                              <div
                                style={{
                                  position: 'absolute',
                                  left: `${((nowMin - TIMELINE_START_HOUR * 60) / TIMELINE_TOTAL_MINUTES) * 100}%`,
                                  top: 0,
                                  bottom: 0,
                                  width: 2,
                                  background: '#EF4444',
                                  zIndex: 12,
                                  pointerEvents: 'none',
                                }}
                              />
                            )}

                            {/* GHOST PREVIEW KHI ĐANG KÉO THẢ */}
                            {isTarget && dragPreview && (
                              <div
                                style={{
                                  position: 'absolute',
                                  left: `${Math.max(0, ((dragPreview.startMin - TIMELINE_START_HOUR * 60) / TIMELINE_TOTAL_MINUTES) * 100)}%`,
                                  width: `${Math.max(4, (dragPreview.duration / TIMELINE_TOTAL_MINUTES) * 100)}%`,
                                  top: 4,
                                  bottom: 4,
                                  borderRadius: 5,
                                  background:
                                    dragPreview.status === 'overlap'
                                      ? 'rgba(239, 68, 68, 0.30)'
                                      : dragPreview.status === 'gap_warn'
                                      ? 'rgba(245, 158, 11, 0.32)'
                                      : 'rgba(22, 163, 74, 0.28)',
                                  border:
                                    dragPreview.status === 'overlap'
                                      ? '2px solid #DC2626'
                                      : dragPreview.status === 'gap_warn'
                                      ? '2px solid #D97706'
                                      : '2px solid #16A34A',
                                  zIndex: 25,
                                  pointerEvents: 'none',
                                  display: 'flex',
                                  flexDirection: 'column',
                                  justifyContent: 'center',
                                  padding: '0 6px',
                                  boxSizing: 'border-box',
                                }}
                              >
                                <div style={{ fontSize: 10, fontWeight: 800, color: '#0F172A', fontFamily: 'JetBrains Mono, monospace' }}>
                                  {minutesToTime(dragPreview.startMin)}–{minutesToTime(dragPreview.endMin)}
                                </div>
                                <div style={{ fontSize: 10, fontWeight: 700, color: '#0F172A', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                                  {dragPreview.title}
                                </div>
                              </div>
                            )}

                            {/* CÁC KHỐI SUẤT CHIẾU */}
                            {roomData.shows.map((s) => {
                              const startMin = timeToMinutes(s.start_time);
                              const duration = Number(s.duration_minutes) || 100;
                              const leftPct = Math.max(0, ((startMin - TIMELINE_START_HOUR * 60) / TIMELINE_TOTAL_MINUTES) * 100);
                              const widthPct = Math.max(4.5, (duration / TIMELINE_TOTAL_MINUTES) * 100);
                              const palette = getMovieColor(s.movie_name || '');
                              const status = getShowStatus(s, selectedDate, currentTime);
                              const isPast = status === 'past';
                              const isOngoing = status === 'ongoing';
                              const hasTickets = (s.sold_tickets_count || 0) > 0;

                              return (
                                <div
                                  key={s.id || s.show_id}
                                  draggable={!hasTickets}
                                  onDragStart={e => handleDragStartShow(e, s)}
                                  onDragEnd={() => { setDragPayload(null); setDragPreview(null); }}
                                  onClick={e => {
                                    e.stopPropagation();
                                    setShowtimeModal({ mode: 'edit', initialShow: s });
                                  }}
                                  title={`${s.movie_name} (${s.age_rating || 'P'} • ${s.format_type || '2D'})\nGiờ: ${s.start_time} – ${s.end_time} (${duration}p)\nVé đã soát: ${s.sold_tickets_count || 0}/${roomData.totalSeats}\nNguồn xếp: ${s.scheduling_source === 'manual' ? 'Thủ công' : 'Tự động'}`}
                                  style={{
                                    position: 'absolute',
                                    left: `${leftPct}%`,
                                    width: `${widthPct}%`,
                                    top: 4,
                                    bottom: 4,
                                    background: palette.bg,
                                    border: isOngoing ? '2px solid #FFFFFF' : `1px solid ${palette.border}`,
                                    borderRadius: 5,
                                    padding: '3px 6px',
                                    boxSizing: 'border-box',
                                    cursor: hasTickets ? 'pointer' : 'grab',
                                    display: 'flex',
                                    flexDirection: 'column',
                                    justifyContent: 'space-between',
                                    overflow: 'hidden',
                                    opacity: isPast ? 0.56 : 1,
                                    boxShadow: isOngoing ? '0 0 0 2.5px #22C55E' : '0 2px 4px rgba(0,0,0,0.14)',
                                    zIndex: isOngoing ? 8 : 3,
                                    userSelect: 'none',
                                  }}
                                >
                                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 3 }}>
                                    <span style={{ fontSize: 10, fontWeight: 800, fontFamily: 'JetBrains Mono, monospace', color: '#FFFFFF' }}>
                                      {s.start_time}
                                    </span>
                                    <div style={{ display: 'flex', gap: 2, alignItems: 'center' }}>
                                      {hasTickets && <span style={{ fontSize: 9 }} title="Đã có vé quét (khóa kéo thả)">🔒</span>}
                                      {s.scheduling_source === 'manual' && (
                                        <span style={{ fontSize: 8, background: '#F59E0B', color: '#FFFFFF', padding: '0 3px', borderRadius: 2, fontWeight: 800 }}>TAY</span>
                                      )}
                                      {isOngoing && (
                                        <span style={{ fontSize: 8, background: '#DC2626', color: '#FFFFFF', padding: '0 4px', borderRadius: 2, fontWeight: 800 }}>LIVE</span>
                                      )}
                                    </div>
                                  </div>

                                  <div style={{ fontSize: 11, fontWeight: 700, color: '#FFFFFF', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', textShadow: '0 1px 2px rgba(0,0,0,0.35)' }}>
                                    {s.movie_name}
                                  </div>

                                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 9, color: 'rgba(255,255,255,0.92)', fontWeight: 600 }}>
                                    <span>{duration}p</span>
                                    <span>{s.sold_tickets_count || 0}/{roomData.totalSeats} vé</span>
                                  </div>
                                </div>
                              );
                            })}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* 4. VIEW 2: KHO PHIM ĐẦY ĐỦ (FULL MOVIE MANAGEMENT CATALOG) */}
      {viewMode === 'catalog' && (
        <div
          style={{
            flex: 1,
            minHeight: 0,
            background: '#FFFFFF',
            borderRadius: 8,
            border: '1px solid #CBD5E1',
            padding: 16,
            overflowY: 'auto',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginBottom: 14 }}>
            <div>
              <div style={{ fontSize: 15.5, fontWeight: 800, color: '#0F172A' }}>
                KHO PHIM &amp; QUẢN TRỊ SIÊU DỮ LIỆU PHIM ({filteredCatalogMovies.length}/{movies.length} phim)
              </div>
              <div style={{ fontSize: 12, color: '#64748B' }}>
                Điều chỉnh tên hiển thị, thời lượng chuẩn, thể loại, nhãn độ tuổi, độ ưu tiên Giờ vàng hoặc thêm phim thủ công mới.
              </div>
            </div>

            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
              <input
                type="text"
                placeholder="Tìm tên phim, thể loại..."
                value={catalogSearch}
                onChange={e => setCatalogSearch(e.target.value)}
                className="soc-input"
                style={{ width: 190, fontSize: 12, padding: '5px 8px' }}
              />
              <select value={movieFilterTab} onChange={e => setMovieFilterTab(e.target.value)} className="soc-input" style={{ fontSize: 12 }}>
                <option value="all">Mọi trạng thái</option>
                <option value="active">Đang kích hoạt</option>
                <option value="upcoming">Sắp khởi chiếu</option>
                <option value="inactive">Đã tạm ngừng</option>
              </select>
              <select value={catalogPriorityFilter} onChange={e => setCatalogPriorityFilter(e.target.value)} className="soc-input" style={{ fontSize: 12 }}>
                <option value="all">Mọi độ ưu tiên</option>
                <option value="blockbuster">🔥 Bom tấn</option>
                <option value="standard">Tiêu chuẩn</option>
                <option value="limited">Suất hạn chế</option>
              </select>
              <select value={catalogSourceFilter} onChange={e => setCatalogSourceFilter(e.target.value)} className="soc-input" style={{ fontSize: 12 }}>
                <option value="all">Mọi nguồn</option>
                <option value="tmdb">TMDB Official</option>
                <option value="manual">Manual</option>
              </select>
              <button
                onClick={() => setMovieEditorModal({ movie: null })}
                style={{ background: 'var(--brand-blue)', border: 'none', color: '#FFFFFF', padding: '6px 14px', borderRadius: 6, fontSize: 12, fontWeight: 700, cursor: 'pointer' }}
              >
                + Thêm phim mới
              </button>
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(265px, 1fr))', gap: 14 }}>
            {filteredCatalogMovies.map(m => {
              const posterUrl = resolvePoster(m.poster_path);
              const ageStyle = AGE_COLORS[m.age_rating] || AGE_COLORS.P;
              return (
                <div
                  key={m.id}
                  style={{
                    background: '#FFFFFF',
                    borderRadius: 10,
                    border: m.is_active ? '1px solid #CBD5E1' : '1px dashed #CBD5E1',
                    overflow: 'hidden',
                    display: 'flex',
                    flexDirection: 'column',
                    opacity: m.is_active ? 1 : 0.72,
                    boxShadow: '0 1px 3px rgba(0,0,0,0.05)',
                  }}
                >
                  <div style={{ height: 210, background: '#0F172A', position: 'relative', overflow: 'hidden' }}>
                    {posterUrl ? (
                      <img src={posterUrl} alt={m.effective_title} style={{ width: '100%', height: '100%', objectFit: 'cover' }} />
                    ) : (
                      <div style={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', color: '#94A3B8', fontSize: 12 }}>Không có poster</div>
                    )}
                    <div style={{ position: 'absolute', top: 8, left: 8, display: 'flex', gap: 4 }}>
                      <span style={{ background: ageStyle.bg, color: ageStyle.color, fontSize: 10, fontWeight: 800, padding: '2px 6px', borderRadius: 4 }}>
                        {m.age_rating || 'P'}
                      </span>
                      {m.priority_tier === 'blockbuster' && (
                        <span style={{ background: '#EA580C', color: '#FFFFFF', fontSize: 10, fontWeight: 800, padding: '2px 6px', borderRadius: 4 }}>🔥 BOM TẤN</span>
                      )}
                    </div>
                    <div style={{ position: 'absolute', top: 8, right: 8, background: m.source === 'tmdb' ? '#0284C7' : '#D97706', color: '#FFFFFF', fontSize: 10, fontWeight: 700, padding: '2px 6px', borderRadius: 4 }}>
                      {m.source === 'tmdb' ? 'TMDB' : 'Manual'}
                    </div>
                    <div style={{ position: 'absolute', bottom: 8, left: 8, right: 8, display: 'flex', justifyContent: 'space-between' }}>
                      <span style={{ background: 'rgba(15,23,42,0.85)', color: '#FFFFFF', fontSize: 10.5, fontWeight: 700, padding: '2px 6px', borderRadius: 4, fontFamily: 'JetBrains Mono, monospace' }}>
                        {m.effective_runtime} phút • {m.format_type || '2D Phụ đề'}
                      </span>
                      {m.vote_average > 0 && (
                        <span style={{ background: 'rgba(15,23,42,0.85)', color: '#FACC15', fontSize: 10.5, fontWeight: 800, padding: '2px 6px', borderRadius: 4 }}>
                          ★ {m.vote_average}
                        </span>
                      )}
                    </div>
                  </div>

                  <div style={{ padding: 11, flex: 1, display: 'flex', flexDirection: 'column', justifyContent: 'space-between', gap: 8 }}>
                    <div>
                      <div style={{ fontWeight: 800, fontSize: 13.5, color: '#0F172A' }}>{m.effective_title}</div>
                      {m.title_original && m.title_original !== m.effective_title && (
                        <div style={{ fontSize: 11, color: '#64748B', fontStyle: 'italic' }}>{m.title_original}</div>
                      )}
                      {m.genres && (
                        <div style={{ fontSize: 11, color: '#2563EB', fontWeight: 600, marginTop: 4 }}>{m.genres}</div>
                      )}
                      {m.overview && (
                        <div style={{ fontSize: 11, color: '#475569', marginTop: 4, display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden', lineHeight: 1.4 }}>
                          {m.overview}
                        </div>
                      )}
                    </div>

                    <div>
                      <div style={{ borderTop: '1px solid #F1F5F9', paddingTop: 6, marginBottom: 8, fontSize: 11, color: '#64748B', display: 'flex', justifyContent: 'space-between' }}>
                        <span>Chiếu: <strong>{m.release_date || 'N/A'}</strong>{m.end_date ? ` → ${m.end_date}` : ''}</span>
                        <span style={{ fontWeight: 700, color: '#0F766E' }}>{m.scheduled_count_day || 0} suất hôm nay</span>
                      </div>
                      <div style={{ display: 'flex', gap: 5 }}>
                        <button
                          onClick={() => setMovieEditorModal({ movie: m })}
                          style={{ flex: 1.2, background: '#EFF6FF', border: '1px solid #93C5FD', color: '#1D4ED8', padding: '5px 6px', borderRadius: 5, fontSize: 11, fontWeight: 700, cursor: 'pointer' }}
                        >
                          ✎ Sửa chi tiết
                        </button>
                        <button
                          onClick={() => {
                            setViewMode('timeline');
                            setShowtimeModal({ mode: 'create', initialMovieId: m.id, initialRoomId: rooms[0]?.room_id || 'room1', initialStartTime: '09:00' });
                          }}
                          disabled={!m.is_active}
                          style={{ flex: 1, background: '#F0FDF4', border: '1px solid #86EFAC', color: '#166534', padding: '5px 6px', borderRadius: 5, fontSize: 11, fontWeight: 700, cursor: m.is_active ? 'pointer' : 'not-allowed', opacity: m.is_active ? 1 : 0.45 }}
                        >
                          + Xếp lịch
                        </button>
                        <button
                          onClick={() => handleQuickToggleMovie(m)}
                          style={{ background: '#F8FAFC', border: '1px solid #CBD5E1', color: m.is_active ? '#DC2626' : '#15803D', padding: '5px 8px', borderRadius: 5, fontSize: 11, fontWeight: 700, cursor: 'pointer' }}
                          title={m.is_active ? 'Tạm ngừng chiếu phim này' : 'Kích hoạt chiếu lại phim này'}
                        >
                          {m.is_active ? 'Tắt' : 'Bật'}
                        </button>
                      </div>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* ================= MODALS ================= */}
      {showtimeModal && (
        <ShowtimeEditorModal
          mode={showtimeModal.mode}
          initialShow={showtimeModal.initialShow}
          initialMovieId={showtimeModal.initialMovieId}
          initialRoomId={showtimeModal.initialRoomId}
          initialDate={selectedDate}
          initialStartTime={showtimeModal.initialStartTime}
          movies={movies}
          rooms={rooms}
          onClose={() => setShowtimeModal(null)}
          onSaved={async (savedShow, msg, oldShow) => {
            if (oldShow) {
              setUndoStack(prev => [
                {
                  id: oldShow.id,
                  prevRoomId: oldShow.room_id,
                  prevMovieId: oldShow.movie_id,
                  prevDate: oldShow.date,
                  prevStartTime: oldShow.start_time,
                  prevDuration: oldShow.duration_minutes,
                  label: `${oldShow.movie_name} (${oldShow.start_time})`,
                },
                ...prev.slice(0, 9),
              ]);
            }
            setShowtimeModal(null);
            showToast(msg || 'Đã lưu suất chiếu vào CSDL.');
            await fetchAllData(selectedDate);
          }}
          onDeleted={async (_, msg) => {
            setShowtimeModal(null);
            showToast(msg || 'Đã hủy suất chiếu.');
            await fetchAllData(selectedDate);
          }}
          onOpenMovieEditor={(movieObj) => setMovieEditorModal({ movie: movieObj })}
          onNavigateToTickets={onNavigateToTickets}
          onError={(errMsg) => showToast(errMsg, 'error')}
        />
      )}

      {movieEditorModal && (
        <MovieEditorModal
          movie={movieEditorModal.movie}
          onClose={() => setMovieEditorModal(null)}
          onSaved={async (_, msg) => {
            setMovieEditorModal(null);
            showToast(msg || 'Đã lưu thông tin phim.');
            await fetchAllData(selectedDate);
          }}
          onError={(errMsg) => showToast(errMsg, 'error')}
        />
      )}

      {showAutoModal && (
        <AutoScheduleModal
          selectedDate={selectedDate}
          movies={movies}
          rooms={rooms}
          rulesCatalog={rulesCatalog}
          onClose={() => setShowAutoModal(false)}
          onApplied={async (report) => {
            setShowAutoModal(false);
            showToast(`⚡ Đã lưu thành công ${report.total_new_shows} suất chiếu tự động (đóng băng bảo vệ ${report.total_frozen_shows} suất cũ).`);
            await fetchAllData(selectedDate);
          }}
          onError={(errMsg) => showToast(errMsg, 'error')}
        />
      )}

      {/* Modal Sao chép lịch ngày */}
      {showCopyModal && (
        <div
          style={{ position: 'fixed', inset: 0, background: 'rgba(15,23,42,0.45)', backdropFilter: 'blur(2px)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 10100, padding: 16 }}
          onClick={() => setShowCopyModal(false)}
        >
          <div style={{ background: '#FFFFFF', borderRadius: 12, border: '1px solid #CBD5E1', width: 420, padding: 20 }} onClick={e => e.stopPropagation()}>
            <div style={{ fontWeight: 800, fontSize: 15, color: '#0F172A', marginBottom: 6 }}>📋 SAO CHÉP LỊCH CHIẾU SANG NGÀY {selectedDate}</div>
            <div style={{ fontSize: 12, color: '#64748B', marginBottom: 14 }}>
              Hệ thống sẽ sao chép toàn bộ suất hợp lệ từ ngày nguồn sang ngày đích và tự động bỏ qua các khung đã bị trùng giờ.
            </div>
            <form onSubmit={handleCopyDaySubmit} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div>
                <label style={{ display: 'block', fontSize: 12, fontWeight: 700, color: '#334155', marginBottom: 4 }}>Chọn ngày nguồn cần sao chép:</label>
                <input type="date" value={copySourceDate} onChange={e => setCopySourceDate(e.target.value)} className="soc-input" style={{ width: '100%', boxSizing: 'border-box' }} required />
              </div>
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                <button type="button" onClick={() => setShowCopyModal(false)} style={{ background: '#F1F5F9', border: '1px solid #CBD5E1', color: '#475569', padding: '7px 14px', borderRadius: 6, fontSize: 12, fontWeight: 700, cursor: 'pointer' }}>Hủy</button>
                <button type="submit" disabled={copyingDay} style={{ background: 'var(--brand-blue)', border: 'none', color: '#FFFFFF', padding: '7px 16px', borderRadius: 6, fontSize: 12, fontWeight: 700, cursor: 'pointer' }}>
                  {copyingDay ? 'Đang sao chép...' : 'Thực hiện sao chép'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Dialog xem nhanh 7 Quy tắc Tự động Xếp lịch */}
      {showRulesDialog && (
        <div
          style={{ position: 'fixed', inset: 0, background: 'rgba(15,23,42,0.45)', backdropFilter: 'blur(2px)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 10100, padding: 16 }}
          onClick={() => setShowRulesDialog(false)}
        >
          <div style={{ background: '#FFFFFF', borderRadius: 12, border: '1px solid #CBD5E1', width: 580, maxWidth: '96vw', maxHeight: '88vh', overflowY: 'auto', padding: 20 }} onClick={e => e.stopPropagation()}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
              <div style={{ fontWeight: 800, fontSize: 15, color: '#0F172A' }}>📖 7 QUY TẮC VẬN HÀNH &amp; TỰ ĐỘNG XẾP LỊCH CINESIGHT</div>
              <button onClick={() => setShowRulesDialog(false)} style={{ background: 'transparent', border: 'none', fontSize: 18, color: '#64748B', cursor: 'pointer' }}>✕</button>
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {rulesCatalog.map(r => (
                <div key={r.code} style={{ background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 8, padding: '9px 12px' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 2 }}>
                    <span style={{ background: '#2563EB', color: '#FFFFFF', fontSize: 10.5, fontWeight: 800, padding: '1px 7px', borderRadius: 4 }}>{r.code}</span>
                    <strong style={{ fontSize: 12.5, color: '#0F172A' }}>{r.title}</strong>
                  </div>
                  <div style={{ fontSize: 11.5, color: '#475569', lineHeight: 1.45 }}>{r.summary}</div>
                </div>
              ))}
            </div>
            <div style={{ marginTop: 14, display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button
                onClick={() => { setShowRulesDialog(false); setShowAutoModal(true); }}
                style={{ background: '#7C3AED', color: '#FFFFFF', border: 'none', padding: '7px 14px', borderRadius: 6, fontWeight: 700, fontSize: 12, cursor: 'pointer' }}
              >
                ⚡ Mở trình Tự động Xếp lịch
              </button>
              <button onClick={() => setShowRulesDialog(false)} style={{ background: 'var(--brand-blue)', color: '#FFFFFF', border: 'none', padding: '7px 16px', borderRadius: 6, fontWeight: 700, fontSize: 12, cursor: 'pointer' }}>
                Đã hiểu
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
