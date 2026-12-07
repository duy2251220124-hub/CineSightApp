import { useState, useEffect, useMemo, useCallback } from 'react';
import {
  getRoomsConfig,
  createRoom,
  updateRoom,
  deleteRoom,
  getRoomSeats,
  manageRoomSeats,
  uploadCalibrationImage,
  getShowtimes,
  analyzeRoom,
  scanRoomNow,
  triggerScheduledScan,
  API_BASE,
} from '../api/cineSightApi';
import '../styles/dashboard.css';

const SCREEN_TYPES = ['2D Standard', '2D Laser', '3D', 'IMAX 2D', 'IMAX 3D', '4DX', 'VIP Gold Class'];
const SOUND_SYSTEMS = ['Dolby Digital 7.1', 'Dolby Atmos', 'DTS:X', 'IMAX 12-Channel'];
const POLL_INTERVAL_MS = 5000;

const cinemaDate = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Ho_Chi_Minh', year: 'numeric', month: '2-digit', day: '2-digit',
});

function getTodayIso(now = Date.now()) {
  return cinemaDate.format(now);
}

function findPlayingShow(shows, now) {
  return shows.find(show => show.status !== 'cancelled'
    && Date.parse(show.start_at) <= now && now < Date.parse(show.end_at));
}

function parseShowWindowMinutes(show) {
  if (!show?.start_time) return null;
  const [sh, sm] = String(show.start_time).split(':').map(Number);
  if (Number.isNaN(sh) || Number.isNaN(sm)) return null;
  const startM = sh * 60 + sm;
  let endM = startM + 120;
  if (show.end_time) {
    const [eh, em] = String(show.end_time).split(':').map(Number);
    if (!Number.isNaN(eh) && !Number.isNaN(em)) {
      endM = eh * 60 + em < startM ? eh * 60 + em + 1440 : eh * 60 + em;
    }
  }
  return { startM, endM };
}

function pickBestDefaultShowId(shows) {
  if (!Array.isArray(shows) || shows.length === 0) return '';
  const today = getTodayIso();
  const now = new Date();
  const nowM = now.getHours() * 60 + now.getMinutes();

  // 1. Ưu tiên suất đang trong khung đón khách / đang chiếu hôm nay VÀ đã có vé quét
  const activeWithTickets = shows.find((s) => {
    if ((Number(s.sold_tickets_count) || 0) <= 0) return false;
    if (s.date && s.date !== today) return false;
    const win = parseShowWindowMinutes(s);
    return win ? nowM >= win.startM - 30 && nowM <= win.endM + 15 : false;
  });
  if (activeWithTickets) return activeWithTickets.show_id;

  // 2. Ưu tiên suất có vé đã soát gần khung giờ hiện tại nhất
  const showsWithTickets = shows.filter((s) => (Number(s.sold_tickets_count) || 0) > 0);
  if (showsWithTickets.length > 0) {
    const sortedByCloseness = [...showsWithTickets].sort((a, b) => {
      const wa = parseShowWindowMinutes(a);
      const wb = parseShowWindowMinutes(b);
      const da = wa ? Math.abs(wa.startM - nowM) : 9999;
      const db = wb ? Math.abs(wb.startM - nowM) : 9999;
      return da - db;
    });
    return sortedByCloseness[0].show_id;
  }

  // 3. Nếu chưa có vé nào được quét: ưu tiên suất đang chiếu hoặc sắp chiếu tiếp theo hôm nay
  const currentOrUpcoming = shows.find((s) => {
    if (s.date && s.date !== today) return false;
    const win = parseShowWindowMinutes(s);
    return win ? nowM <= win.endM : false;
  });
  if (currentOrUpcoming) return currentOrUpcoming.show_id;

  return shows[0].show_id;
}

export default function Rooms() {
  const [rooms, setRooms] = useState([]);
  const [todayShows, setTodayShows] = useState([]);
  const [previousShows, setPreviousShows] = useState([]);
  const [loading, setLoading] = useState(false);
  const [toast, setToast] = useState(null);

  // Room CRUD Modal (Create / Edit)
  const [roomFormModal, setRoomFormModal] = useState(null); // { mode: 'create' | 'edit', room?: obj }
  const [roomForm, setRoomForm] = useState({
    room_id: '',
    name: '',
    screen_type: '2D Standard',
    sound_system: 'Dolby Digital 7.1',
    status: 'active',
    description: '',
    row_count: 8,
    seats_per_row: 10,
    vip_from_row: 6,
  });
  const [savingRoom, setSavingRoom] = useState(false);

  // Seat Management Studio Modal (Live View + Seat Editor)
  const [seatModalRoom, setSeatModalRoom] = useState(null);
  const [seatModalMode, setSeatModalMode] = useState('live'); // 'live' | 'editor'
  const [seatCameraView, setSeatCameraView] = useState(false);
  const [showDisabledSeats, setShowDisabledSeats] = useState(true);
  const [seatModalShows, setSeatModalShows] = useState([]);
  const [seatSelectedShowId, setSeatSelectedShowId] = useState('');
  const [seatData, setSeatData] = useState(null);
  const [loadingSeats, setLoadingSeats] = useState(false);
  const [savingSeats, setSavingSeats] = useState(false);

  // Editor state
  const [selectedSeats, setSelectedSeats] = useState(new Set());
  const [maintenanceNote, setMaintenanceNote] = useState('');
  const [addSeatForm, setAddSeatForm] = useState({ row_label: 'A', seat_number: '', seat_tier: 'STANDARD' });
  const [addRowForm, setAddRowForm] = useState({ row_label: 'M', count: 10, seat_tier: 'STANDARD' });

  // Camera Calibration Modal
  const [calibrationModal, setCalibrationModal] = useState(null);
  const [calibUploadFile, setCalibUploadFile] = useState(null);
  const [calibUploading, setCalibUploading] = useState(false);
  const [calibImgBust, setCalibImgBust] = useState(Date.now());

  // AI Camera Verification Modal
  const [aiRunModal, setAiRunModal] = useState(null);
  const [aiSelectedShowId, setAiSelectedShowId] = useState('');
  const [detectPhoneUsage, setDetectPhoneUsage] = useState(false);
  const [aiImageFile, setAiImageFile] = useState(null);
  const [aiImagePreview, setAiImagePreview] = useState(null);
  const [aiAnalyzing, setAiAnalyzing] = useState(false);
  const [aiAnalysisResult, setAiAnalysisResult] = useState(null);
  const [aiError, setAiError] = useState(null);

  const showToast = (msg, type = 'success') => {
    setToast({ msg, type });
    setTimeout(() => setToast(null), 3800);
  };

  const fetchRooms = useCallback(async ({ silent = false } = {}) => {
    if (!silent) setLoading(true);
    try {
      const now = Date.now();
      const today = getTodayIso(now);
      const yesterday = getTodayIso(now - 24 * 60 * 60 * 1000);
      const [roomsData, showsData, earlierShows] = await Promise.all([
        getRoomsConfig(),
        getShowtimes(null, today).catch(() => []),
        getShowtimes(null, yesterday).catch(() => []),
      ]);
      setRooms(roomsData || []);
      setTodayShows(showsData || []);
      setPreviousShows(earlierShows.filter(show => Date.parse(show.end_at) > now));
    } catch (e) {
      if (!silent) {
        if (e.message !== 'API_MISSING') {
          showToast('Lỗi khi tải danh sách phòng: ' + (e.response?.data?.error || e.message), 'error');
        }
        setRooms([]);
      }
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchRooms();
    const timer = setInterval(() => {
      fetchRooms({ silent: true });
    }, POLL_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [fetchRooms]);

  const totalClusterSeats = useMemo(
    () => rooms.reduce((acc, r) => acc + (Number(r.total_seats) || 0), 0),
    [rooms]
  );

  // ================= ROOM CRUD HANDLERS =================
  const openCreateRoomModal = () => {
    const existingNums = rooms
      .map(r => parseInt(String(r.room_id || '').replace(/\D+/g, ''), 10))
      .filter(n => !Number.isNaN(n));
    const nextNum = existingNums.length ? Math.max(...existingNums) + 1 : 5;
    setRoomForm({
      room_id: `room${nextNum}`,
      name: `Phòng chiếu số ${nextNum}`,
      screen_type: '2D Standard',
      sound_system: 'Dolby Digital 7.1',
      status: 'active',
      description: '',
      row_count: 8,
      seats_per_row: 10,
      vip_from_row: 6,
    });
    setRoomFormModal({ mode: 'create' });
  };

  const openEditRoomModal = (room) => {
    setRoomForm({
      room_id: room.room_id,
      name: room.name || room.room_id,
      screen_type: room.screen_type || '2D Standard',
      sound_system: room.sound_system || 'Dolby Digital 7.1',
      status: room.status || 'active',
      description: room.description || '',
      row_count: room.rows?.length || 8,
      seats_per_row: 10,
      vip_from_row: 6,
    });
    setRoomFormModal({ mode: 'edit', room });
  };

  const handleSaveRoom = async (e) => {
    e.preventDefault();
    setSavingRoom(true);
    try {
      if (roomFormModal.mode === 'create') {
        const rCount = Math.max(1, Math.min(20, Number(roomForm.row_count) || 8));
        const sCount = Math.max(1, Math.min(26, Number(roomForm.seats_per_row) || 10));
        const vipStart = Math.max(1, Math.min(rCount + 1, Number(roomForm.vip_from_row) || 6));
        const row_spec = Array.from({ length: rCount }, (_, idx) => ({
          row: String.fromCharCode(65 + idx),
          count: sCount,
          tier: idx + 1 >= vipStart ? 'VIP' : 'STANDARD',
        }));
        const res = await createRoom({
          room_id: roomForm.room_id,
          name: roomForm.name,
          screen_type: roomForm.screen_type,
          sound_system: roomForm.sound_system,
          status: roomForm.status,
          description: roomForm.description,
          row_spec,
        });
        showToast(res.message || 'Đã tạo phòng chiếu mới thành công.');
      } else {
        const res = await updateRoom(roomForm.room_id, {
          name: roomForm.name,
          screen_type: roomForm.screen_type,
          sound_system: roomForm.sound_system,
          status: roomForm.status,
          description: roomForm.description,
        });
        showToast(res.message || 'Đã cập nhật thông tin phòng.');
      }
      setRoomFormModal(null);
      await fetchRooms();
    } catch (err) {
      showToast(err.response?.data?.error || err.message || 'Lỗi lưu thông tin phòng', 'error');
    } finally {
      setSavingRoom(false);
    }
  };

  const handleDeleteOrCloseRoom = async () => {
    if (!roomFormModal?.room) return;
    const target = roomFormModal.room;
    if (
      !window.confirm(
        `Bạn có chắc muốn xóa hoặc tạm đóng "${target.name}"?\n(Nếu phòng đã có lịch sử suất chiếu/vé, hệ thống sẽ tự động chuyển sang trạng thái 'Tạm đóng' để bảo toàn dữ liệu.)`
      )
    ) {
      return;
    }
    setSavingRoom(true);
    try {
      const res = await deleteRoom(target.room_id);
      showToast(res.message || 'Đã xử lý phòng thành công.');
      setRoomFormModal(null);
      await fetchRooms();
    } catch (err) {
      showToast(err.response?.data?.error || err.message || 'Lỗi xóa phòng', 'error');
    } finally {
      setSavingRoom(false);
    }
  };

  // ================= SEAT MANAGEMENT STUDIO HANDLERS =================
  const loadSeatStudioData = useCallback(async (roomId, showId = null, { silent = false } = {}) => {
    if (!silent) setLoadingSeats(true);
    try {
      const data = await getRoomSeats(roomId, showId || null);
      setSeatData(data);
      if (!silent && data?.rows?.length) {
        setAddSeatForm(prev => ({
          ...prev,
          row_label: data.rows.includes(prev.row_label) ? prev.row_label : data.rows[0],
        }));
        const lastRow = data.rows[data.rows.length - 1];
        const nextChar = lastRow && lastRow.length === 1 && lastRow < 'Z'
          ? String.fromCharCode(lastRow.charCodeAt(0) + 1)
          : 'M';
        setAddRowForm(prev => ({ ...prev, row_label: nextChar }));
      }
    } catch (err) {
      if (!silent) {
        showToast(err.response?.data?.error || 'Không thể tải sơ đồ ghế của phòng.', 'error');
      }
    } finally {
      if (!silent) setLoadingSeats(false);
    }
  }, []);

  const handleOpenSeatStudio = async (room, initialMode = 'live') => {
    setSeatModalRoom(room);
    setSeatModalMode(initialMode);
    setSeatCameraView(false);
    setSelectedSeats(new Set());
    setMaintenanceNote('');
    setSeatData(null);

    const today = getTodayIso();
    let shows = await getShowtimes(room.room_id, today).catch(() => []);
    if (!shows || shows.length === 0) {
      shows = await getShowtimes(room.room_id).catch(() => []);
    }
    const safeShows = shows || [];
    setSeatModalShows(safeShows);
    const defaultShowId = pickBestDefaultShowId(safeShows);
    setSeatSelectedShowId(defaultShowId);
    await loadSeatStudioData(room.room_id, defaultShowId);
  };

  const handleSelectStudioShow = async (newShowId) => {
    setSeatSelectedShowId(newShowId);
    if (seatModalRoom) {
      await loadSeatStudioData(seatModalRoom.room_id, newShowId);
    }
  };

  // Polling 5 giây tự động đồng bộ vé mới quét từ Mobile App khi đang mở Sơ đồ ghế (Giám sát trực tiếp)
  const activeStudioRoomId = seatModalRoom?.room_id || '';
  useEffect(() => {
    if (!activeStudioRoomId || seatModalMode !== 'live') return undefined;
    const timer = setInterval(async () => {
      const today = getTodayIso();
      const [freshShows] = await Promise.all([
        getShowtimes(activeStudioRoomId, today).catch(() => null),
        loadSeatStudioData(activeStudioRoomId, seatSelectedShowId || null, { silent: true }),
      ]);
      if (Array.isArray(freshShows) && freshShows.length > 0) {
        setSeatModalShows(freshShows);
      }
    }, POLL_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [activeStudioRoomId, seatModalMode, seatSelectedShowId, loadSeatStudioData]);

  const toggleSeatSelection = (seatId) => {
    setSelectedSeats(prev => {
      const next = new Set(prev);
      if (next.has(seatId)) next.delete(seatId);
      else next.add(seatId);
      return next;
    });
  };

  const toggleRowSelection = (rowLabel) => {
    if (!seatData?.seat_details) return;
    const rowSeats = seatData.seat_details
      .filter(s => s.row_label === rowLabel && (showDisabledSeats || s.status !== 'disabled'))
      .map(s => s.seat_id);
    if (!rowSeats.length) return;
    setSelectedSeats(prev => {
      const allSelected = rowSeats.every(id => prev.has(id));
      const next = new Set(prev);
      if (allSelected) {
        rowSeats.forEach(id => next.delete(id));
      } else {
        rowSeats.forEach(id => next.add(id));
      }
      return next;
    });
  };

  const executeSeatAction = async (payload, clearSelection = false) => {
    if (!seatModalRoom) return;
    setSavingSeats(true);
    try {
      const res = await manageRoomSeats(seatModalRoom.room_id, payload);
      showToast(res.message || 'Đã lưu cập nhật sơ đồ ghế.');
      if (clearSelection) setSelectedSeats(new Set());
      await loadSeatStudioData(seatModalRoom.room_id, seatSelectedShowId);
      await fetchRooms();
    } catch (err) {
      showToast(err.response?.data?.error || err.message || 'Lỗi cập nhật sơ đồ ghế', 'error');
    } finally {
      setSavingSeats(false);
    }
  };

  const handleBatchUpdateSeats = (updates) => {
    if (selectedSeats.size === 0) {
      showToast('Hãy bấm chọn ít nhất 1 ghế hoặc bấm tên hàng ghế (A, B, C...) trước.', 'error');
      return;
    }
    executeSeatAction({
      action: 'update_seats',
      seat_ids: Array.from(selectedSeats),
      ...updates,
    });
  };

  const handleDeleteSelectedSeats = () => {
    if (selectedSeats.size === 0) return;
    const list = Array.from(selectedSeats).sort();
    if (
      !window.confirm(
        `Xác nhận XÓA vĩnh viễn ${list.length} ghế (${list.slice(0, 10).join(', ')}${list.length > 10 ? '...' : ''}) khỏi sơ đồ phòng?\n(Ghế đang có vé từ hôm nay trở đi sẽ được hệ thống chặn xóa tự động.)`
      )
    ) {
      return;
    }
    executeSeatAction({ action: 'delete_seats', seat_ids: list }, true);
  };

  const handleAddSingleSeat = (e) => {
    e.preventDefault();
    executeSeatAction({
      action: 'add_seat',
      row_label: addSeatForm.row_label,
      seat_number: addSeatForm.seat_number ? Number(addSeatForm.seat_number) : null,
      seat_tier: addSeatForm.seat_tier,
    });
    setAddSeatForm(prev => ({ ...prev, seat_number: '' }));
  };

  const handleAddNewRow = (e) => {
    e.preventDefault();
    executeSeatAction({
      action: 'add_row',
      row_label: addRowForm.row_label,
      count: Number(addRowForm.count),
      seat_tier: addRowForm.seat_tier,
    });
  };

  // Build structured 2D matrix from seatData.seat_details (dynamic for ANY room!)
  const seatMatrix = useMemo(() => {
    if (!seatData?.seat_details?.length) return { rows: [], maxCols: 0 };
    const mapByRow = {};
    let maxCol = 0;
    seatData.seat_details.forEach(s => {
      if (!showDisabledSeats && seatModalMode === 'live' && s.status === 'disabled') return;
      if (!showDisabledSeats && seatModalMode === 'editor' && s.status === 'disabled') return;
      maxCol = Math.max(maxCol, s.col_index || 0);
      if (!mapByRow[s.row_label]) mapByRow[s.row_label] = {};
      mapByRow[s.row_label][s.col_index] = s;
    });
    const rowLabels = Object.keys(mapByRow).sort();
    const orderedRows = seatCameraView ? [...rowLabels].reverse() : rowLabels;
    return {
      rows: orderedRows.map(rl => ({ rowLabel: rl, colsMap: mapByRow[rl] })),
      maxCols: maxCol + 1,
    };
  }, [seatData, seatCameraView, showDisabledSeats, seatModalMode]);

  const seatSummary = useMemo(() => {
    const list = seatData?.seat_details || [];
    let active = 0, maint = 0, disabled = 0, vip = 0, couple = 0, occ = 0, warn = 0, miss = 0, uncalib = 0;
    list.forEach(s => {
      if (s.status === 'disabled') {
        disabled++;
        return;
      }
      if (s.status === 'maintenance') maint++;
      else active++;
      if (s.seat_tier === 'VIP') vip++;
      if (s.seat_tier === 'COUPLE') couple++;
      if (s.is_occupied) occ++;
      if (s.is_warning) warn++;
      if (s.is_missing) miss++;
      if (!s.has_polygon) uncalib++;
    });
    return { active, maint, disabled, vip, couple, occ, warn, miss, uncalib, total: active + maint };
  }, [seatData]);

  // ================= CALIBRATION UPLOAD HANDLER =================
  const handleUploadCalibImage = async () => {
    if (!calibrationModal || !calibUploadFile) return;
    setCalibUploading(true);
    try {
      const res = await uploadCalibrationImage(calibrationModal.roomId, calibUploadFile);
      showToast(res.message || 'Đã cập nhật ảnh hiệu chuẩn camera.');
      setCalibUploadFile(null);
      setCalibImgBust(Date.now());
      await fetchRooms();
    } catch (err) {
      showToast(err.response?.data?.error || err.message || 'Lỗi tải ảnh hiệu chuẩn', 'error');
    } finally {
      setCalibUploading(false);
    }
  };

  // ================= AI VERIFICATION HANDLERS =================
  const handleOpenAiModal = (room, currentPlaying) => {
    setAiRunModal({ roomId: room.room_id, name: room.name });
    setAiSelectedShowId(currentPlaying?.show_id || '');
    setDetectPhoneUsage(false);
    setAiAnalysisResult(null);
    setAiError(null);
    setAiImageFile(null);
    setAiImagePreview(null);
  };

  const aiModalShows = [...previousShows, ...todayShows].filter(show => show.room_id === aiRunModal?.roomId);
  const activeAiShow = findPlayingShow(aiModalShows, Date.now());

  const handleScanCurrentShow = async () => {
    const currentShow = findPlayingShow(aiModalShows, Date.now());
    if (!currentShow) {
      setAiError('Phòng hiện không có suất đang chiếu để quét camera.');
      return;
    }
    setAiSelectedShowId(currentShow.show_id);
    setAiAnalyzing(true);
    setAiAnalysisResult(null);
    setAiError(null);
    try {
      const result = await scanRoomNow(aiRunModal.roomId, currentShow.show_id, detectPhoneUsage);
      setAiAnalysisResult(result);
    } catch (e) {
      setAiError(e.response?.data?.error || e.message || 'Lỗi khi quét camera.');
    } finally {
      setAiAnalyzing(false);
    }
  };

  const handleTriggerTimeWarp = async (roomIdOverride = null, showIdOverride = null, offsetMinutes = -3) => {
    const targetRoom = roomIdOverride || aiRunModal?.roomId;
    const targetShow = showIdOverride || aiSelectedShowId;
    if (!targetRoom || !targetShow) {
      setAiError('Vui lòng chọn suất chiếu trước khi mô phỏng mốc quét.');
      return;
    }
    setAiAnalyzing(true);
    setAiAnalysisResult(null);
    setAiError(null);
    try {
      const res = await triggerScheduledScan(targetRoom, targetShow, offsetMinutes);
      setAiAnalysisResult(res);
    } catch (e) {
      setAiError(e.response?.data?.error || e.message || 'Lỗi khi kích hoạt bộ lập lịch AI.');
    } finally {
      setAiAnalyzing(false);
    }
  };

  const handleExecuteAi = async () => {
    if (!aiRunModal || !aiSelectedShowId || !aiImageFile) {
      setAiError('Vui lòng chọn đầy đủ suất chiếu và tệp ảnh camera.');
      return;
    }
    setAiAnalyzing(true);
    setAiAnalysisResult(null);
    setAiError(null);
    try {
      const res = await analyzeRoom(aiRunModal.roomId, aiSelectedShowId, aiImageFile, 'MANUAL_OVERRIDE', detectPhoneUsage);
      setAiAnalysisResult(res);
    } catch (e) {
      setAiError(e.response?.data?.error || e.message || 'Lỗi khi gọi AI phân tích.');
    } finally {
      setAiAnalyzing(false);
    }
  };

  const getRoomOperationalBadge = (room, currentPlaying, roomShowsToday) => {
    if (room.status === 'closed') {
      return { text: 'TẠM ĐÓNG', bg: '#FEE2E2', color: '#B91C1C', border: '#FECACA' };
    }
    if (room.status === 'maintenance') {
      return { text: 'ĐANG BẢO TRÌ', bg: '#FEF3C7', color: '#B45309', border: '#FDE68A' };
    }
    if (currentPlaying) {
      return { text: `ĐANG CHIẾU: ${currentPlaying.movie_name || 'Phim'}`, bg: '#EFF6FF', color: '#2563EB', border: '#BFDBFE' };
    }
    if (!roomShowsToday.length) {
      return { text: 'CHƯA CÓ LỊCH HÔM NAY', bg: '#F1F5F9', color: '#64748B', border: '#CBD5E1' };
    }
    return { text: 'SẴN SÀNG HOẠT ĐỘNG', bg: '#DCFCE7', color: '#15803D', border: '#BBF7D0' };
  };

  const renderSeatTile = (seat) => {
    const isEditor = seatModalMode === 'editor';
    const isSelected = selectedSeats.has(seat.seat_id);
    const tier = (seat.seat_tier || 'STANDARD').toUpperCase();
    const st = seat.status || 'active';

    let bg = '#1E293B';
    let border = '#334155';
    let color = '#FFFFFF';
    let opacity = 1;
    let statusMark = '';

    if (st === 'disabled') {
      bg = '#F1F5F9';
      border = '#CBD5E1';
      color = '#94A3B8';
      opacity = 0.6;
    } else if (st === 'maintenance' || (!isEditor && seat.has_open_damage_incident)) {
      bg = '#F59E0B';
      border = '#D97706';
      statusMark = '⚙';
    } else if (!isEditor && seat.is_warning) {
      bg = '#DC2626';
      border = '#991B1B';
      statusMark = '!';
    } else if (!isEditor && seat.is_missing) {
      bg = '#EA580C';
      border = '#C2410C';
      color = '#FFFFFF';
      statusMark = '?';
    } else if (!isEditor && seat.is_occupied) {
      bg = '#2563EB';
      border = '#1D4ED8';
      statusMark = '✓';
    } else if (tier === 'VIP') {
      bg = '#312E81';
      border = '#F59E0B';
    } else if (tier === 'COUPLE') {
      bg = '#701A75';
      border = '#E879F9';
    }

    const tileW = seatMatrix.maxCols > 16 ? 29 : 34;
    const ticketSuffix = seat.ticket_id
      ? ` (Mã vé: ${seat.ticket_id}${seat.ticket_source === 'MANUAL_VERIFIED' ? ' • Xác nhận thủ công' : ' • Quét QR'})`
      : '';

    return (
      <button
        key={seat.seat_id}
        type="button"
        onClick={() => {
          if (isEditor) toggleSeatSelection(seat.seat_id);
          else {
            showToast(
              `Ghế ${seat.seat_id} • Hạng ${tier} • ${
                st === 'maintenance'
                  ? `Bảo trì${seat.note ? ': ' + seat.note : ''}`
                  : st === 'disabled'
                  ? 'Đã ẩn (Lối đi)'
                  : seat.is_warning
                  ? 'Khách chưa vé / Cảnh báo AI'
                  : seat.is_missing
                  ? `Đã soát vé nhưng ghế đang trống${ticketSuffix}`
                  : seat.is_occupied
                  ? `Đã soát vé hợp lệ${ticketSuffix}`
                  : 'Ghế trống'
              }${!seat.has_polygon ? ' • Chưa có tọa độ Polygon AI' : ''}`
            );
          }
        }}
        title={`Ghế ${seat.seat_id} | Hạng: ${tier} | Trạng thái: ${st}${
          !isEditor && seat.is_occupied ? ` | Đã soát vé${ticketSuffix}` : ''
        }${seat.note ? ` (${seat.note})` : ''}${!seat.has_polygon ? ' | Chưa hiệu chuẩn AI' : ''}`}
        style={{
          width: tileW,
          height: 26,
          background: bg,
          border: isSelected ? '2px solid #06B6D4' : `1.5px solid ${border}`,
          borderStyle: st === 'disabled' ? 'dashed' : 'solid',
          color,
          opacity,
          borderRadius: 4,
          fontSize: seatMatrix.maxCols > 16 ? 8.5 : 9.5,
          fontWeight: 700,
          fontFamily: 'JetBrains Mono, monospace',
          cursor: 'pointer',
          position: 'relative',
          padding: 0,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          boxShadow: isSelected ? '0 0 0 2px rgba(6, 182, 212, 0.35)' : 'none',
          transform: isSelected ? 'scale(1.06)' : 'none',
          transition: 'all 0.1s ease',
        }}
      >
        {seat.seat_id}
        {statusMark && (
          <span
            style={{
              position: 'absolute',
              top: -1,
              left: 2,
              fontSize: 7.5,
              lineHeight: 1,
              fontWeight: 900,
              color: '#FFFFFF',
            }}
          >
            {statusMark}
          </span>
        )}
        {/* Dấu chấm cam nếu ghế chưa có tọa độ Polygon AI */}
        {st !== 'disabled' && !seat.has_polygon && (
          <span
            style={{
              position: 'absolute',
              top: 1,
              right: 1,
              width: 5,
              height: 5,
              borderRadius: '50%',
              background: '#FB923C',
            }}
          />
        )}
      </button>
    );
  };

  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        height: '100%',
        padding: '16px 20px',
        boxSizing: 'border-box',
        gap: 14,
        background: 'var(--bg-dark)',
        color: 'var(--text-main)',
        overflowY: 'auto',
      }}
    >
      {/* TOAST THÔNG BÁO */}
      {toast && (
        <div
          style={{
            position: 'fixed',
            top: 20,
            right: 24,
            background: toast.type === 'error' ? '#991B1B' : '#0F172A',
            color: '#FFFFFF',
            padding: '10px 18px',
            borderRadius: 8,
            fontSize: 12.5,
            fontWeight: 600,
            boxShadow: '0 10px 25px rgba(0,0,0,0.2)',
            zIndex: 11000,
            border: toast.type === 'error' ? '1px solid #FCA5A5' : '1px solid #334155',
            maxWidth: 460,
          }}
        >
          {toast.msg}
        </div>
      )}

      {/* 1. HEADER */}
      <header
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 10,
          background: '#FFFFFF',
          padding: '12px 18px',
          borderRadius: 8,
          border: '1px solid #CBD5E1',
          boxShadow: '0 1px 3px rgba(15, 23, 42, 0.08)',
          flexShrink: 0,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
          <div style={{ fontSize: 17, fontWeight: 800, color: 'var(--brand-blue)', letterSpacing: '-0.3px' }}>
            QUẢN LÝ PHÒNG CHIẾU &amp; SƠ ĐỒ GHẾ
          </div>
          <span
            style={{
              fontSize: 11.5,
              fontWeight: 700,
              background: '#EFF6FF',
              color: '#1D4ED8',
              border: '1px solid #BFDBFE',
              padding: '3px 10px',
              borderRadius: 999,
            }}
          >
            {rooms.length} phòng • {totalClusterSeats} ghế
          </span>
        </div>

        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <button
            onClick={openCreateRoomModal}
            style={{
              background: 'var(--brand-blue)',
              border: '1px solid #1D4ED8',
              color: '#FFFFFF',
              padding: '7px 14px',
              borderRadius: 6,
              fontSize: 12.5,
              fontWeight: 700,
              cursor: 'pointer',
            }}
          >
            + Thêm phòng chiếu
          </button>
          <button
            onClick={() => fetchRooms()}
            disabled={loading}
            style={{
              background: '#FFFFFF',
              border: '1px solid #CBD5E1',
              color: '#0F172A',
              padding: '7px 14px',
              borderRadius: 6,
              fontSize: 12.5,
              fontWeight: 700,
              cursor: 'pointer',
            }}
          >
            {loading ? 'Đang tải...' : 'Tải lại'}
          </button>
        </div>
      </header>

      {/* 2. LƯỚI THẺ PHÒNG CHIẾU ĐỘNG TỪ SQLITE */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fill, minmax(460px, 1fr))',
          gap: 16,
          alignContent: 'start',
        }}
      >
        {rooms.map((room) => {
          const roomShowsToday = todayShows.filter(s => s.room_id === room.room_id);
          const roomShows = [...previousShows.filter(s => s.room_id === room.room_id), ...roomShowsToday];
          const currentPlaying = findPlayingShow(roomShows, Date.now());
          const badge = getRoomOperationalBadge(room, currentPlaying, roomShowsToday);
          const showsTodayCount = roomShowsToday.length;
          const roomTicketsToday = roomShowsToday.reduce((sum, s) => sum + (Number(s.sold_tickets_count) || 0), 0);
          const rowRange =
            room.rows && room.rows.length > 0
              ? `${room.rows.length} hàng (${room.rows[0]}–${room.rows[room.rows.length - 1]})`
              : 'Chưa có ghế';

          return (
            <div
              key={room.room_id}
              style={{
                background: '#FFFFFF',
                borderRadius: 10,
                border: room.status === 'active' ? '1px solid #CBD5E1' : '1.5px dashed #F59E0B',
                padding: '16px 18px',
                display: 'flex',
                flexDirection: 'column',
                justifyContent: 'space-between',
                gap: 12,
                boxShadow: '0 1px 3px rgba(15, 23, 42, 0.08)',
                opacity: room.status === 'closed' ? 0.78 : 1,
              }}
            >
              <div>
                {/* Tiêu đề & Badge trạng thái */}
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 10, marginBottom: 10 }}>
                  <div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <span style={{ fontSize: 16, fontWeight: 800, color: '#0F172A' }}>{room.name}</span>
                      <code style={{ fontSize: 11, background: '#F1F5F9', color: '#475569', padding: '1px 6px', borderRadius: 4 }}>
                        {room.room_id}
                      </code>
                      <span
                        style={{
                          fontSize: 10.5,
                          fontWeight: 700,
                          background: '#EEF2FF',
                          color: '#4338CA',
                          padding: '2px 7px',
                          borderRadius: 4,
                        }}
                      >
                        {room.screen_type || '2D Standard'}
                      </span>
                    </div>
                    <div style={{ fontSize: 12, color: '#64748B', marginTop: 3 }}>
                      {room.sound_system || 'Dolby Digital 7.1'} • {rowRange}
                    </div>
                  </div>

                  <span
                    style={{
                      fontSize: 11,
                      fontWeight: 700,
                      padding: '3px 9px',
                      borderRadius: 4,
                      background: badge.bg,
                      color: badge.color,
                      border: `1px solid ${badge.border}`,
                      whiteSpace: 'nowrap',
                      maxWidth: 210,
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                    }}
                    title={badge.text}
                  >
                    ● {badge.text}
                  </span>
                </div>

                {/* 4 chỉ số vận hành thực tế */}
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(2, minmax(0, 1fr))',
                    gap: '10px 14px',
                    padding: '10px 12px',
                    background: '#F8FAFC',
                    borderRadius: 8,
                    border: '1px solid #E2E8F0',
                  }}
                >
                  <div>
                    <span style={{ fontSize: 10.5, color: '#64748B', fontWeight: 700, textTransform: 'uppercase', display: 'block' }}>
                      Ghế hoạt động
                    </span>
                    <strong style={{ fontSize: 13, color: '#0F172A' }}>
                      {room.active_seats}/{room.total_seats} ghế
                    </strong>
                    {room.maintenance_seats > 0 && (
                      <span style={{ marginLeft: 6, fontSize: 11, color: '#D97706', fontWeight: 700 }}>
                        ({room.maintenance_seats} bảo trì)
                      </span>
                    )}
                  </div>

                  <div>
                    <span style={{ fontSize: 10.5, color: '#64748B', fontWeight: 700, textTransform: 'uppercase', display: 'block' }}>
                      Phân hạng ghế
                    </span>
                    <strong style={{ fontSize: 12.5, color: '#334155' }}>
                      {room.standard_seats} Thường • <span style={{ color: '#B45309' }}>{room.vip_seats} VIP</span>
                      {room.couple_seats > 0 && <span style={{ color: '#9333EA' }}> • {room.couple_seats} Đôi</span>}
                    </strong>
                  </div>

                  <div>
                    <span style={{ fontSize: 10.5, color: '#64748B', fontWeight: 700, textTransform: 'uppercase', display: 'block' }}>
                      Lịch chiếu &amp; Vé hôm nay
                    </span>
                    <strong style={{ fontSize: 13, color: '#0F172A' }}>
                      {showsTodayCount} suất •{' '}
                      <span style={{ color: roomTicketsToday > 0 ? '#2563EB' : '#64748B' }}>
                        {roomTicketsToday} vé đã soát
                      </span>
                    </strong>
                  </div>

                  <div>
                    <span style={{ fontSize: 10.5, color: '#64748B', fontWeight: 700, textTransform: 'uppercase', display: 'block' }}>
                      Hiệu chuẩn AI Camera
                    </span>
                    <strong style={{ fontSize: 12.5, color: room.uncalibrated_seats === 0 && room.is_calibrated ? '#15803D' : '#D97706' }}>
                      {room.calibrated_seats}/{room.total_seats} ghế có Polygon
                    </strong>
                  </div>
                </div>
              </div>

              {/* Thanh nút thao tác quản trị */}
              <div style={{ display: 'flex', gap: 7, flexWrap: 'wrap' }}>
                <button
                  onClick={() => handleOpenSeatStudio(room, 'live')}
                  style={{
                    flex: 1.35,
                    minWidth: 128,
                    height: 34,
                    background: '#EFF6FF',
                    border: '1px solid #93C5FD',
                    color: '#1D4ED8',
                    borderRadius: 6,
                    fontSize: 12,
                    fontWeight: 700,
                    cursor: 'pointer',
                  }}
                >
                  Sơ đồ ghế &amp; Vé
                </button>
                <button
                  onClick={() => handleOpenSeatStudio(room, 'editor')}
                  style={{
                    flex: 0.95,
                    minWidth: 82,
                    height: 34,
                    background: '#FFFFFF',
                    border: '1px solid #CBD5E1',
                    color: '#0F172A',
                    borderRadius: 6,
                    fontSize: 12,
                    fontWeight: 700,
                    cursor: 'pointer',
                  }}
                >
                  Sửa ghế
                </button>
                <button
                  onClick={() => openEditRoomModal(room)}
                  style={{
                    flex: 1,
                    minWidth: 96,
                    height: 34,
                    background: '#FFFFFF',
                    border: '1px solid #CBD5E1',
                    color: '#0F172A',
                    borderRadius: 6,
                    fontSize: 12,
                    fontWeight: 700,
                    cursor: 'pointer',
                  }}
                >
                  Cài đặt phòng
                </button>
                <button
                  onClick={() => {
                    setCalibUploadFile(null);
                    setCalibImgBust(Date.now());
                    setCalibrationModal({ roomId: room.room_id, name: room.name });
                  }}
                  style={{
                    flex: 1,
                    minWidth: 96,
                    height: 34,
                    background: '#FFFFFF',
                    border: '1px solid #CBD5E1',
                    color: '#0F172A',
                    borderRadius: 6,
                    fontSize: 12,
                    fontWeight: 700,
                    cursor: 'pointer',
                  }}
                >
                  Ảnh Camera
                </button>
                <button
                  onClick={() => handleOpenAiModal(room, findPlayingShow(roomShows, Date.now()))}
                  style={{
                    flex: 1,
                    minWidth: 96,
                    height: 34,
                    background: 'var(--brand-blue)',
                    border: '1px solid #1D4ED8',
                    color: '#FFFFFF',
                    borderRadius: 6,
                    fontSize: 12,
                    fontWeight: 700,
                    cursor: 'pointer',
                  }}
                >
                  Đối soát AI
                </button>
              </div>
            </div>
          );
        })}
      </div>

      {/* ================= MODAL 1: THÊM / CÀI ĐẶT PHÒNG CHIẾU ================= */}
      {roomFormModal && (
        <div
          style={{
            position: 'fixed',
            inset: 0,
            background: 'rgba(15, 23, 42, 0.45)',
            backdropFilter: 'blur(3px)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 9999,
            padding: 16,
          }}
          onClick={() => setRoomFormModal(null)}
        >
          <div
            style={{
              background: '#FFFFFF',
              borderRadius: 12,
              border: '1px solid #CBD5E1',
              width: 540,
              maxWidth: '96vw',
              overflow: 'hidden',
              boxShadow: '0 20px 25px -5px rgba(0, 0, 0, 0.15)',
            }}
            onClick={e => e.stopPropagation()}
          >
            <div style={{ padding: '12px 18px', background: '#F8FAFC', borderBottom: '1px solid #CBD5E1', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div style={{ fontWeight: 800, fontSize: 15, color: '#0F172A' }}>
                {roomFormModal.mode === 'create' ? 'THÊM PHÒNG CHIẾU MỚI' : `CÀI ĐẶT PHÒNG: ${roomFormModal.room?.name}`}
              </div>
              <button onClick={() => setRoomFormModal(null)} style={{ background: 'transparent', border: 'none', fontSize: 18, color: '#64748B', cursor: 'pointer' }}>✕</button>
            </div>

            <form onSubmit={handleSaveRoom} style={{ padding: '16px 20px', display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1.6fr', gap: 10 }}>
                <div>
                  <label style={{ display: 'block', fontSize: 12, fontWeight: 700, color: '#334155', marginBottom: 4 }}>Mã phòng (ID)</label>
                  <input
                    type="text"
                    value={roomForm.room_id}
                    disabled={roomFormModal.mode === 'edit'}
                    onChange={e => setRoomForm({ ...roomForm, room_id: e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, '') })}
                    className="soc-input"
                    style={{ width: '100%', boxSizing: 'border-box', fontFamily: 'JetBrains Mono, monospace' }}
                    placeholder="room5"
                    required
                  />
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: 12, fontWeight: 700, color: '#334155', marginBottom: 4 }}>Tên hiển thị phòng</label>
                  <input
                    type="text"
                    value={roomForm.name}
                    onChange={e => setRoomForm({ ...roomForm, name: e.target.value })}
                    className="soc-input"
                    style={{ width: '100%', boxSizing: 'border-box' }}
                    placeholder="Phòng chiếu số 5 (IMAX)"
                    required
                  />
                </div>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 10 }}>
                <div>
                  <label style={{ display: 'block', fontSize: 12, fontWeight: 700, color: '#334155', marginBottom: 4 }}>Chuẩn màn hình</label>
                  <select
                    value={roomForm.screen_type}
                    onChange={e => setRoomForm({ ...roomForm, screen_type: e.target.value })}
                    className="soc-input"
                    style={{ width: '100%' }}
                  >
                    {SCREEN_TYPES.map(t => <option key={t} value={t}>{t}</option>)}
                  </select>
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: 12, fontWeight: 700, color: '#334155', marginBottom: 4 }}>Hệ thống âm thanh</label>
                  <select
                    value={roomForm.sound_system}
                    onChange={e => setRoomForm({ ...roomForm, sound_system: e.target.value })}
                    className="soc-input"
                    style={{ width: '100%' }}
                  >
                    {SOUND_SYSTEMS.map(s => <option key={s} value={s}>{s}</option>)}
                  </select>
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: 12, fontWeight: 700, color: '#334155', marginBottom: 4 }}>Trạng thái vận hành</label>
                  <select
                    value={roomForm.status}
                    onChange={e => setRoomForm({ ...roomForm, status: e.target.value })}
                    className="soc-input"
                    style={{ width: '100%' }}
                  >
                    <option value="active">Đang hoạt động</option>
                    <option value="maintenance">Đang bảo trì</option>
                    <option value="closed">Tạm đóng</option>
                  </select>
                </div>
              </div>

              {roomForm.status !== 'active' && (
                <div style={{ background: '#FFFBEB', border: '1px solid #FDE68A', color: '#92400E', padding: '7px 10px', borderRadius: 6, fontSize: 11.5, fontWeight: 600 }}>
                  ⚠️ Phòng ở trạng thái <strong>{roomForm.status === 'maintenance' ? 'Bảo trì' : 'Tạm đóng'}</strong> sẽ tự động bị loại khỏi bộ Tự động Xếp lịch chiếu.
                </div>
              )}

              {roomFormModal.mode === 'create' && (
                <div style={{ background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 8, padding: 12 }}>
                  <div style={{ fontSize: 12, fontWeight: 800, color: '#0F172A', marginBottom: 8 }}>
                    Khởi tạo nhanh cấu trúc sơ đồ ghế
                  </div>
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 10 }}>
                    <div>
                      <label style={{ display: 'block', fontSize: 11, fontWeight: 700, color: '#475569', marginBottom: 3 }}>Số hàng (A..T)</label>
                      <input
                        type="number"
                        min={1}
                        max={20}
                        value={roomForm.row_count}
                        onChange={e => setRoomForm({ ...roomForm, row_count: Number(e.target.value) })}
                        className="soc-input"
                        style={{ width: '100%', boxSizing: 'border-box' }}
                      />
                    </div>
                    <div>
                      <label style={{ display: 'block', fontSize: 11, fontWeight: 700, color: '#475569', marginBottom: 3 }}>Ghế mỗi hàng</label>
                      <input
                        type="number"
                        min={1}
                        max={26}
                        value={roomForm.seats_per_row}
                        onChange={e => setRoomForm({ ...roomForm, seats_per_row: Number(e.target.value) })}
                        className="soc-input"
                        style={{ width: '100%', boxSizing: 'border-box' }}
                      />
                    </div>
                    <div>
                      <label style={{ display: 'block', fontSize: 11, fontWeight: 700, color: '#475569', marginBottom: 3 }}>Hàng VIP bắt đầu từ</label>
                      <input
                        type="number"
                        min={1}
                        max={21}
                        value={roomForm.vip_from_row}
                        onChange={e => setRoomForm({ ...roomForm, vip_from_row: Number(e.target.value) })}
                        className="soc-input"
                        style={{ width: '100%', boxSizing: 'border-box' }}
                      />
                    </div>
                  </div>
                  <div style={{ fontSize: 11.5, color: '#2563EB', fontWeight: 700, marginTop: 8 }}>
                    Dự kiến khởi tạo: {(Number(roomForm.row_count) || 0) * (Number(roomForm.seats_per_row) || 0)} ghế (sau khi tạo có thể chỉnh sửa chi tiết từng ghế/hàng trong Sơ đồ ghế).
                  </div>
                </div>
              )}

              <div>
                <label style={{ display: 'block', fontSize: 12, fontWeight: 700, color: '#334155', marginBottom: 4 }}>Ghi chú kỹ thuật / Mô tả phòng</label>
                <textarea
                  rows={2}
                  value={roomForm.description}
                  onChange={e => setRoomForm({ ...roomForm, description: e.target.value })}
                  className="soc-input"
                  style={{ width: '100%', boxSizing: 'border-box', resize: 'vertical' }}
                  placeholder="VD: Phòng tiêu chuẩn tầng 2, máy chiếu Sony 4K, camera góc rộng Hikvision..."
                />
              </div>

              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', borderTop: '1px solid #E2E8F0', paddingTop: 12 }}>
                {roomFormModal.mode === 'edit' ? (
                  <button
                    type="button"
                    disabled={savingRoom}
                    onClick={handleDeleteOrCloseRoom}
                    style={{
                      background: '#FEE2E2',
                      border: '1px solid #FCA5A5',
                      color: '#991B1B',
                      padding: '7px 12px',
                      borderRadius: 6,
                      fontSize: 12,
                      fontWeight: 700,
                      cursor: 'pointer',
                    }}
                  >
                    Xóa / Tạm đóng
                  </button>
                ) : (
                  <span />
                )}

                <div style={{ display: 'flex', gap: 8 }}>
                  <button
                    type="button"
                    onClick={() => setRoomFormModal(null)}
                    style={{ background: '#F1F5F9', border: '1px solid #CBD5E1', color: '#475569', padding: '7px 14px', borderRadius: 6, fontSize: 12, fontWeight: 700, cursor: 'pointer' }}
                  >
                    Hủy
                  </button>
                  <button
                    type="submit"
                    disabled={savingRoom}
                    style={{ background: 'var(--brand-blue)', border: 'none', color: '#FFFFFF', padding: '7px 18px', borderRadius: 6, fontSize: 12.5, fontWeight: 700, cursor: 'pointer' }}
                  >
                    {savingRoom ? 'Đang lưu...' : roomFormModal.mode === 'create' ? 'Tạo phòng chiếu' : 'Lưu cấu hình'}
                  </button>
                </div>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* ================= MODAL 2: SEAT MANAGEMENT STUDIO (LIVE + EDITOR) ================= */}
      {seatModalRoom && (
        <div
          style={{
            position: 'fixed',
            inset: 0,
            background: 'rgba(15, 23, 42, 0.5)',
            backdropFilter: 'blur(3px)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 9999,
            padding: 16,
          }}
          onClick={() => setSeatModalRoom(null)}
        >
          <div
            style={{
              background: '#FFFFFF',
              borderRadius: 12,
              border: '1px solid #CBD5E1',
              width: seatModalMode === 'editor' ? 1060 : 760,
              maxWidth: '98vw',
              maxHeight: '94vh',
              display: 'flex',
              flexDirection: 'column',
              overflow: 'hidden',
              boxShadow: '0 25px 35px -5px rgba(0, 0, 0, 0.22)',
            }}
            onClick={e => e.stopPropagation()}
          >
            {/* Header Studio */}
            <div style={{ padding: '10px 18px', background: '#F8FAFC', borderBottom: '1px solid #CBD5E1', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
              <div>
                <div style={{ fontWeight: 800, fontSize: 15, color: '#0F172A' }}>
                  SƠ ĐỒ &amp; QUẢN TRỊ GHẾ: {seatModalRoom.name} ({seatSummary.total} ghế)
                </div>
                <div style={{ fontSize: 11.5, color: '#64748B', marginTop: 1 }}>
                  {seatSummary.active} hoạt động • {seatSummary.vip} VIP{seatSummary.couple > 0 ? ` • ${seatSummary.couple} Đôi` : ''} • {seatSummary.maint} bảo trì
                  {seatSummary.uncalib > 0 && (
                    <span style={{ color: '#D97706', fontWeight: 700 }}> • {seatSummary.uncalib} ghế mới chưa có Polygon AI</span>
                  )}
                </div>
              </div>

              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                {/* Chuyển đổi 2 chế độ */}
                <div style={{ display: 'inline-flex', background: '#E2E8F0', padding: 3, borderRadius: 6 }}>
                  <button
                    type="button"
                    onClick={() => setSeatModalMode('live')}
                    style={{
                      padding: '5px 12px',
                      borderRadius: 4,
                      border: 'none',
                      fontSize: 11.5,
                      fontWeight: 700,
                      cursor: 'pointer',
                      background: seatModalMode === 'live' ? '#FFFFFF' : 'transparent',
                      color: seatModalMode === 'live' ? '#0F172A' : '#475569',
                    }}
                  >
                    Giám sát trực tiếp
                  </button>
                  <button
                    type="button"
                    onClick={() => setSeatModalMode('editor')}
                    style={{
                      padding: '5px 12px',
                      borderRadius: 4,
                      border: 'none',
                      fontSize: 11.5,
                      fontWeight: 700,
                      cursor: 'pointer',
                      background: seatModalMode === 'editor' ? '#2563EB' : 'transparent',
                      color: seatModalMode === 'editor' ? '#FFFFFF' : '#475569',
                    }}
                  >
                    Chỉnh sửa sơ đồ ghế
                  </button>
                </div>

                <button
                  type="button"
                  onClick={() => setSeatCameraView(v => !v)}
                  style={{
                    background: seatCameraView ? '#EFF6FF' : '#FFFFFF',
                    border: '1px solid #CBD5E1',
                    color: seatCameraView ? '#1D4ED8' : '#334155',
                    padding: '5px 10px',
                    borderRadius: 6,
                    fontSize: 11.5,
                    fontWeight: 700,
                    cursor: 'pointer',
                  }}
                >
                  {seatCameraView ? '📷 Góc Camera' : '🎬 Góc Khán giả'}
                </button>

                <button onClick={() => setSeatModalRoom(null)} style={{ background: 'transparent', border: 'none', fontSize: 18, color: '#64748B', cursor: 'pointer', fontWeight: 700 }}>✕</button>
              </div>
            </div>

            {/* Body Studio */}
            <div style={{ flex: 1, minHeight: 0, display: 'flex', overflow: 'hidden' }}>
              {/* TRÁI: Vùng hiển thị sơ đồ ghế động */}
              <div style={{ flex: 1, overflow: 'auto', padding: '12px 16px', display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
                {/* Thanh phụ theo từng chế độ */}
                {seatModalMode === 'live' ? (
                  <div style={{ width: '100%', maxWidth: 680, display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 10, background: '#F8FAFC', padding: '8px 12px', borderRadius: 8, border: '1px solid #E2E8F0' }}>
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
                      <span style={{ fontSize: 11.5, fontWeight: 700, color: '#334155', whiteSpace: 'nowrap' }}>Suất chiếu xem vé:</span>
                      <select
                        value={seatSelectedShowId}
                        onChange={e => handleSelectStudioShow(e.target.value)}
                        className="soc-input"
                        style={{ flex: 1, fontSize: 12, padding: '4px 8px' }}
                      >
                        <option value="">-- Chỉ xem tình trạng ghế vật lý --</option>
                        {seatModalShows.map(s => (
                          <option key={s.show_id} value={s.show_id}>
                            {s.date} {s.start_time} - {s.movie_name} ({s.sold_tickets_count || 0} vé đã soát)
                          </option>
                        ))}
                      </select>
                      <span style={{ fontSize: 10.5, color: '#15803D', fontWeight: 700, whiteSpace: 'nowrap' }} title="Tự động đồng bộ vé mới quét mỗi 5 giây">
                        ● Tự cập nhật 5s
                      </span>
                    </div>
                    {seatModalShows.some(s => (Number(s.sold_tickets_count) || 0) > 0) && (
                      <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 6, fontSize: 11 }}>
                        <span style={{ color: '#64748B', fontWeight: 700 }}>Suất đã có vé soát:</span>
                        {seatModalShows
                          .filter(s => (Number(s.sold_tickets_count) || 0) > 0)
                          .map(s => {
                            const active = s.show_id === seatSelectedShowId;
                            return (
                              <button
                                key={s.show_id}
                                type="button"
                                onClick={() => handleSelectStudioShow(s.show_id)}
                                style={{
                                  padding: '2px 8px',
                                  borderRadius: 999,
                                  fontSize: 11,
                                  fontWeight: 700,
                                  cursor: 'pointer',
                                  background: active ? '#2563EB' : '#EFF6FF',
                                  color: active ? '#FFFFFF' : '#1D4ED8',
                                  border: active ? '1px solid #1D4ED8' : '1px solid #93C5FD',
                                }}
                              >
                                {s.start_time} • {s.sold_tickets_count} vé
                              </button>
                            );
                          })}
                      </div>
                    )}
                  </div>
                ) : (
                  <div style={{ width: '100%', maxWidth: 680, display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, marginBottom: 10, background: '#EFF6FF', padding: '7px 12px', borderRadius: 8, border: '1px solid #BFDBFE', fontSize: 11.5, color: '#1E3A8A' }}>
                    <span>
                      <strong>Mẹo:</strong> Bấm từng ghế hoặc bấm chữ cái <strong>Tên hàng (A, B, C...)</strong> để chọn nhanh cả hàng. Mọi thay đổi được lưu trực tiếp vào SQLite.
                    </span>
                    <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, whiteSpace: 'nowrap', cursor: 'pointer', fontWeight: 700 }}>
                      <input type="checkbox" checked={showDisabledSeats} onChange={e => setShowDisabledSeats(e.target.checked)} />
                      Hiện ghế đã ẩn
                    </label>
                  </div>
                )}

                {/* Chú thích màu sắc */}
                <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'center', gap: 12, marginBottom: 10, fontSize: 11, fontWeight: 600, color: '#334155' }}>
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}><span style={{ width: 11, height: 11, background: '#1E293B', borderRadius: 2 }} /> Thường</span>
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}><span style={{ width: 11, height: 11, background: '#312E81', border: '1.5px solid #F59E0B', borderRadius: 2 }} /> VIP</span>
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}><span style={{ width: 11, height: 11, background: '#701A75', border: '1.5px solid #E879F9', borderRadius: 2 }} /> Ghế đôi</span>
                  {seatModalMode === 'live' && (
                    <>
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}><span style={{ width: 13, height: 13, background: '#2563EB', color: '#FFFFFF', fontSize: 8.5, fontWeight: 900, display: 'inline-flex', alignItems: 'center', justifyContent: 'center', borderRadius: 2 }}>✓</span> Đã soát vé ({seatSummary.occ})</span>
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}><span style={{ width: 13, height: 13, background: '#DC2626', color: '#FFFFFF', fontSize: 8.5, fontWeight: 900, display: 'inline-flex', alignItems: 'center', justifyContent: 'center', borderRadius: 2 }}>!</span> Khách chưa vé ({seatSummary.warn})</span>
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}><span style={{ width: 13, height: 13, background: '#EA580C', color: '#FFFFFF', fontSize: 8.5, fontWeight: 900, display: 'inline-flex', alignItems: 'center', justifyContent: 'center', borderRadius: 2 }}>?</span> Có vé - ghế trống ({seatSummary.miss})</span>
                    </>
                  )}
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}><span style={{ width: 11, height: 11, background: '#F59E0B', borderRadius: 2 }} /> Bảo trì ({seatSummary.maint})</span>
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}><span style={{ width: 7, height: 7, background: '#FB923C', borderRadius: '50%' }} /> Chưa có Polygon AI</span>
                </div>

                {/* Màn hình chiếu (đảo xuống dưới nếu đang bật Góc Camera) */}
                {!seatCameraView && (
                  <div style={{ width: '64%', textAlign: 'center', marginBottom: 10 }}>
                    <div style={{ height: 4, background: 'var(--brand-blue)', borderRadius: 2, marginBottom: 4 }} />
                    <div style={{ fontSize: 10, color: '#64748B', fontWeight: 700, letterSpacing: '2px' }}>MÀN HÌNH CHIẾU PHIM (SCREEN)</div>
                  </div>
                )}

                {loadingSeats ? (
                  <div style={{ padding: 40, color: '#64748B' }}>Đang tải cấu trúc sơ đồ ghế từ máy chủ...</div>
                ) : seatMatrix.rows.length === 0 ? (
                  <div style={{ padding: 40, color: '#64748B' }}>Phòng này chưa có ghế nào. Hãy dùng mục "Thêm hàng ghế mới" ở bảng bên phải.</div>
                ) : (
                  <div style={{ display: 'inline-flex', flexDirection: 'column', gap: 4, alignItems: 'center' }}>
                    {seatMatrix.rows.map(({ rowLabel, colsMap }) => {
                      const colIndices = Array.from({ length: seatMatrix.maxCols }, (_, i) =>
                        seatCameraView ? seatMatrix.maxCols - 1 - i : i
                      );
                      const tileW = seatMatrix.maxCols > 16 ? 29 : 34;
                      return (
                        <div key={rowLabel} style={{ display: 'flex', gap: 3, alignItems: 'center' }}>
                          <button
                            type="button"
                            onClick={() => seatModalMode === 'editor' && toggleRowSelection(rowLabel)}
                            title={seatModalMode === 'editor' ? `Bấm để chọn / bỏ chọn cả hàng ${rowLabel}` : `Hàng ${rowLabel}`}
                            style={{
                              width: 24,
                              height: 24,
                              borderRadius: 4,
                              border: seatModalMode === 'editor' ? '1px solid #CBD5E1' : 'none',
                              background: seatModalMode === 'editor' ? '#F1F5F9' : 'transparent',
                              color: '#334155',
                              fontSize: 11,
                              fontWeight: 800,
                              cursor: seatModalMode === 'editor' ? 'pointer' : 'default',
                              padding: 0,
                            }}
                          >
                            {rowLabel}
                          </button>
                          {colIndices.map((ci) => {
                            const s = colsMap[ci];
                            if (!s) {
                              return <span key={`gap-${rowLabel}-${ci}`} style={{ width: tileW, height: 26, display: 'inline-block' }} />;
                            }
                            return renderSeatTile(s);
                          })}
                          <span style={{ width: 22, fontSize: 10.5, fontWeight: 700, color: '#94A3B8', textAlign: 'center' }}>{rowLabel}</span>
                        </div>
                      );
                    })}
                  </div>
                )}

                {seatCameraView && (
                  <div style={{ width: '64%', textAlign: 'center', marginTop: 12 }}>
                    <div style={{ fontSize: 10, color: '#64748B', fontWeight: 700, letterSpacing: '2px', marginBottom: 4 }}>MÀN HÌNH CHIẾU PHIM (GÓC CAMERA CCTV)</div>
                    <div style={{ height: 4, background: 'var(--brand-blue)', borderRadius: 2 }} />
                  </div>
                )}
              </div>

              {/* PHẢI: BẢNG CÔNG CỤ BIÊN TẬP GHẾ (CHỈ HIỆN Ở CHẾ ĐỘ EDITOR) */}
              {seatModalMode === 'editor' && (
                <div
                  style={{
                    width: 300,
                    flexShrink: 0,
                    borderLeft: '1px solid #CBD5E1',
                    background: '#F8FAFC',
                    padding: 14,
                    overflowY: 'auto',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 14,
                  }}
                >
                  {/* Khối 1: Ghế đang chọn */}
                  <div style={{ background: '#FFFFFF', border: '1px solid #E2E8F0', borderRadius: 8, padding: 11 }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                      <strong style={{ fontSize: 12.5, color: '#0F172A' }}>
                        Đang chọn: <span style={{ color: '#2563EB' }}>{selectedSeats.size} ghế</span>
                      </strong>
                      <div style={{ display: 'flex', gap: 6 }}>
                        <button
                          type="button"
                          onClick={() => setSelectedSeats(new Set((seatData?.seat_details || []).map(s => s.seat_id)))}
                          style={{ fontSize: 10.5, background: '#F1F5F9', border: '1px solid #CBD5E1', borderRadius: 4, padding: '2px 6px', cursor: 'pointer', fontWeight: 600 }}
                        >
                          Tất cả
                        </button>
                        <button
                          type="button"
                          onClick={() => setSelectedSeats(new Set())}
                          style={{ fontSize: 10.5, background: '#F1F5F9', border: '1px solid #CBD5E1', borderRadius: 4, padding: '2px 6px', cursor: 'pointer', fontWeight: 600 }}
                        >
                          Bỏ chọn
                        </button>
                      </div>
                    </div>

                    <div style={{ fontSize: 11, fontWeight: 700, color: '#475569', marginBottom: 4 }}>Đổi hạng ghế:</div>
                    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 5, marginBottom: 10 }}>
                      <button
                        type="button"
                        disabled={savingSeats || selectedSeats.size === 0}
                        onClick={() => handleBatchUpdateSeats({ seat_tier: 'STANDARD' })}
                        style={{ padding: '6px 4px', borderRadius: 5, border: '1px solid #CBD5E1', background: '#1E293B', color: '#FFFFFF', fontSize: 11, fontWeight: 700, cursor: 'pointer', opacity: selectedSeats.size ? 1 : 0.45 }}
                      >
                        Thường
                      </button>
                      <button
                        type="button"
                        disabled={savingSeats || selectedSeats.size === 0}
                        onClick={() => handleBatchUpdateSeats({ seat_tier: 'VIP' })}
                        style={{ padding: '6px 4px', borderRadius: 5, border: '1.5px solid #F59E0B', background: '#312E81', color: '#FDE68A', fontSize: 11, fontWeight: 700, cursor: 'pointer', opacity: selectedSeats.size ? 1 : 0.45 }}
                      >
                        VIP
                      </button>
                      <button
                        type="button"
                        disabled={savingSeats || selectedSeats.size === 0}
                        onClick={() => handleBatchUpdateSeats({ seat_tier: 'COUPLE' })}
                        style={{ padding: '6px 4px', borderRadius: 5, border: '1.5px solid #E879F9', background: '#701A75', color: '#FFFFFF', fontSize: 11, fontWeight: 700, cursor: 'pointer', opacity: selectedSeats.size ? 1 : 0.45 }}
                      >
                        Ghế đôi
                      </button>
                    </div>

                    <div style={{ fontSize: 11, fontWeight: 700, color: '#475569', marginBottom: 4 }}>Đổi trạng thái vật lý:</div>
                    <input
                      type="text"
                      value={maintenanceNote}
                      onChange={e => setMaintenanceNote(e.target.value)}
                      placeholder="Ghi chú (VD: Lỏng tay vịn, rách đệm...)"
                      className="soc-input"
                      style={{ width: '100%', boxSizing: 'border-box', fontSize: 11.5, padding: '5px 8px', marginBottom: 6 }}
                    />
                    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 5, marginBottom: 10 }}>
                      <button
                        type="button"
                        disabled={savingSeats || selectedSeats.size === 0}
                        onClick={() => handleBatchUpdateSeats({ status: 'active', note: '' })}
                        style={{ padding: '6px 4px', borderRadius: 5, border: '1px solid #86EFAC', background: '#DCFCE7', color: '#166534', fontSize: 10.5, fontWeight: 700, cursor: 'pointer', opacity: selectedSeats.size ? 1 : 0.45 }}
                      >
                        Hoạt động
                      </button>
                      <button
                        type="button"
                        disabled={savingSeats || selectedSeats.size === 0}
                        onClick={() => handleBatchUpdateSeats({ status: 'maintenance', note: maintenanceNote || 'Đang bảo trì ghế' })}
                        style={{ padding: '6px 4px', borderRadius: 5, border: '1px solid #FCD34D', background: '#FEF3C7', color: '#92400E', fontSize: 10.5, fontWeight: 700, cursor: 'pointer', opacity: selectedSeats.size ? 1 : 0.45 }}
                      >
                        Bảo trì
                      </button>
                      <button
                        type="button"
                        disabled={savingSeats || selectedSeats.size === 0}
                        onClick={() => handleBatchUpdateSeats({ status: 'disabled', note: maintenanceNote || 'Ẩn tạo lối đi' })}
                        style={{ padding: '6px 4px', borderRadius: 5, border: '1px solid #CBD5E1', background: '#F1F5F9', color: '#475569', fontSize: 10.5, fontWeight: 700, cursor: 'pointer', opacity: selectedSeats.size ? 1 : 0.45 }}
                      >
                        Ẩn/Lối đi
                      </button>
                    </div>

                    <div style={{ display: 'flex', gap: 5, marginBottom: 8 }}>
                      <button
                        type="button"
                        disabled={savingSeats || selectedSeats.size === 0}
                        onClick={() => handleBatchUpdateSeats({ col_delta: -1 })}
                        style={{ flex: 1, padding: '5px', borderRadius: 5, border: '1px solid #CBD5E1', background: '#FFFFFF', color: '#334155', fontSize: 11, fontWeight: 700, cursor: 'pointer', opacity: selectedSeats.size ? 1 : 0.45 }}
                      >
                        ← Dịch cột trái
                      </button>
                      <button
                        type="button"
                        disabled={savingSeats || selectedSeats.size === 0}
                        onClick={() => handleBatchUpdateSeats({ col_delta: 1 })}
                        style={{ flex: 1, padding: '5px', borderRadius: 5, border: '1px solid #CBD5E1', background: '#FFFFFF', color: '#334155', fontSize: 11, fontWeight: 700, cursor: 'pointer', opacity: selectedSeats.size ? 1 : 0.45 }}
                      >
                        Dịch cột phải →
                      </button>
                    </div>

                    <button
                      type="button"
                      disabled={savingSeats || selectedSeats.size === 0}
                      onClick={handleDeleteSelectedSeats}
                      style={{
                        width: '100%',
                        padding: '6px',
                        borderRadius: 5,
                        border: '1px solid #FCA5A5',
                        background: '#FEE2E2',
                        color: '#991B1B',
                        fontSize: 11.5,
                        fontWeight: 700,
                        cursor: 'pointer',
                        opacity: selectedSeats.size ? 1 : 0.45,
                      }}
                    >
                      Xóa {selectedSeats.size > 0 ? `${selectedSeats.size} ghế đang chọn` : 'ghế đang chọn'}
                    </button>
                  </div>

                  {/* Khối 2: Thêm ghế vào hàng */}
                  <form onSubmit={handleAddSingleSeat} style={{ background: '#FFFFFF', border: '1px solid #E2E8F0', borderRadius: 8, padding: 11 }}>
                    <div style={{ fontSize: 12, fontWeight: 800, color: '#0F172A', marginBottom: 7 }}>+ Thêm ghế vào hàng</div>
                    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6, marginBottom: 6 }}>
                      <div>
                        <label style={{ fontSize: 10.5, fontWeight: 700, color: '#64748B', display: 'block' }}>Hàng</label>
                        <input
                          type="text"
                          maxLength={2}
                          value={addSeatForm.row_label}
                          onChange={e => setAddSeatForm({ ...addSeatForm, row_label: e.target.value.toUpperCase().replace(/[^A-Z]/g, '') })}
                          className="soc-input"
                          style={{ width: '100%', boxSizing: 'border-box', padding: '4px 7px', fontSize: 12 }}
                          required
                        />
                      </div>
                      <div>
                        <label style={{ fontSize: 10.5, fontWeight: 700, color: '#64748B', display: 'block' }}>Số ghế (trống=tự tăng)</label>
                        <input
                          type="number"
                          min={1}
                          max={99}
                          value={addSeatForm.seat_number}
                          onChange={e => setAddSeatForm({ ...addSeatForm, seat_number: e.target.value })}
                          className="soc-input"
                          style={{ width: '100%', boxSizing: 'border-box', padding: '4px 7px', fontSize: 12 }}
                          placeholder="Auto"
                        />
                      </div>
                    </div>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <select
                        value={addSeatForm.seat_tier}
                        onChange={e => setAddSeatForm({ ...addSeatForm, seat_tier: e.target.value })}
                        className="soc-input"
                        style={{ flex: 1, fontSize: 11.5, padding: '4px 6px' }}
                      >
                        <option value="STANDARD">Thường</option>
                        <option value="VIP">VIP</option>
                        <option value="COUPLE">Ghế đôi</option>
                      </select>
                      <button
                        type="submit"
                        disabled={savingSeats}
                        style={{ background: 'var(--brand-blue)', border: 'none', color: '#FFFFFF', borderRadius: 5, padding: '5px 12px', fontSize: 11.5, fontWeight: 700, cursor: 'pointer' }}
                      >
                        Thêm ghế
                      </button>
                    </div>
                  </form>

                  {/* Khối 3: Thêm hàng ghế mới */}
                  <form onSubmit={handleAddNewRow} style={{ background: '#FFFFFF', border: '1px solid #E2E8F0', borderRadius: 8, padding: 11 }}>
                    <div style={{ fontSize: 12, fontWeight: 800, color: '#0F172A', marginBottom: 7 }}>+ Thêm hàng ghế mới</div>
                    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6, marginBottom: 6 }}>
                      <div>
                        <label style={{ fontSize: 10.5, fontWeight: 700, color: '#64748B', display: 'block' }}>Tên hàng (VD: M)</label>
                        <input
                          type="text"
                          maxLength={2}
                          value={addRowForm.row_label}
                          onChange={e => setAddRowForm({ ...addRowForm, row_label: e.target.value.toUpperCase().replace(/[^A-Z]/g, '') })}
                          className="soc-input"
                          style={{ width: '100%', boxSizing: 'border-box', padding: '4px 7px', fontSize: 12 }}
                          required
                        />
                      </div>
                      <div>
                        <label style={{ fontSize: 10.5, fontWeight: 700, color: '#64748B', display: 'block' }}>Số lượng ghế</label>
                        <input
                          type="number"
                          min={1}
                          max={26}
                          value={addRowForm.count}
                          onChange={e => setAddRowForm({ ...addRowForm, count: Number(e.target.value) })}
                          className="soc-input"
                          style={{ width: '100%', boxSizing: 'border-box', padding: '4px 7px', fontSize: 12 }}
                          required
                        />
                      </div>
                    </div>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <select
                        value={addRowForm.seat_tier}
                        onChange={e => setAddRowForm({ ...addRowForm, seat_tier: e.target.value })}
                        className="soc-input"
                        style={{ flex: 1, fontSize: 11.5, padding: '4px 6px' }}
                      >
                        <option value="STANDARD">Thường</option>
                        <option value="VIP">VIP</option>
                        <option value="COUPLE">Ghế đôi</option>
                      </select>
                      <button
                        type="submit"
                        disabled={savingSeats}
                        style={{ background: '#0F766E', border: 'none', color: '#FFFFFF', borderRadius: 5, padding: '5px 12px', fontSize: 11.5, fontWeight: 700, cursor: 'pointer' }}
                      >
                        Thêm hàng
                      </button>
                    </div>
                  </form>

                  {/* Khối 4: Đồng bộ hiệu chuẩn AI */}
                  <div style={{ background: '#FFF7ED', border: '1px solid #FDBA74', borderRadius: 8, padding: 10, fontSize: 11.5, color: '#9A3412' }}>
                    <div style={{ fontWeight: 800, marginBottom: 4 }}>Đồng bộ tọa độ AI Camera</div>
                    <div style={{ lineHeight: 1.4, marginBottom: 8 }}>
                      {seatSummary.uncalib > 0
                        ? `Có ${seatSummary.uncalib} ghế mới thêm chưa có vùng đa giác Polygon trên ảnh CCTV.`
                        : 'Toàn bộ ghế đang hoạt động đã được gán tọa độ Polygon AI.'}
                    </div>
                    <a
                      href={`${API_BASE}/calibrator-124`}
                      target="_blank"
                      rel="noreferrer"
                      style={{
                        display: 'block',
                        textAlign: 'center',
                        background: '#EA580C',
                        color: '#FFFFFF',
                        padding: '6px 10px',
                        borderRadius: 5,
                        fontWeight: 700,
                        textDecoration: 'none',
                        fontSize: 11.5,
                      }}
                    >
                      Mở trình hiệu chuẩn Polygon AI ↗
                    </a>
                  </div>
                </div>
              )}
            </div>

            {/* Footer Studio */}
            <div style={{ padding: '9px 18px', background: '#F8FAFC', borderTop: '1px solid #CBD5E1', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span style={{ fontSize: 11.5, color: '#64748B' }}>
                Hạng ghế được hiển thị khi đối soát vé và camera.
              </span>
              <button
                onClick={() => setSeatModalRoom(null)}
                style={{ background: 'var(--brand-blue)', color: '#FFFFFF', border: 'none', padding: '6px 18px', borderRadius: 6, fontWeight: 700, fontSize: 12.5, cursor: 'pointer' }}
              >
                Hoàn tất
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ================= MODAL 3: ẢNH HIỆU CHUẨN CAMERA + UPLOAD ================= */}
      {calibrationModal && (
        <div
          style={{
            position: 'fixed',
            inset: 0,
            background: 'rgba(15, 23, 42, 0.45)',
            backdropFilter: 'blur(3px)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 9999,
            padding: 20,
          }}
          onClick={() => setCalibrationModal(null)}
        >
          <div
            style={{
              background: '#FFFFFF',
              borderRadius: 12,
              border: '1px solid #CBD5E1',
              width: 740,
              maxWidth: '100%',
              overflow: 'hidden',
              boxShadow: '0 20px 25px -5px rgba(0, 0, 0, 0.15)',
            }}
            onClick={e => e.stopPropagation()}
          >
            <div style={{ padding: '12px 18px', background: '#F8FAFC', borderBottom: '1px solid #CBD5E1', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div>
                <div style={{ fontWeight: 800, fontSize: 15, color: '#0F172A' }}>
                  ẢNH HIỆU CHUẨN CAMERA: {calibrationModal.name}
                </div>
                <div style={{ fontSize: 11.5, color: '#64748B', marginTop: 2 }}>
                  Góc nhìn camera CCTV dùng để gán khung tọa độ đa giác ghế (Polygon ROI)
                </div>
              </div>
              <button onClick={() => setCalibrationModal(null)} style={{ background: 'transparent', border: 'none', color: '#64748B', fontSize: 18, cursor: 'pointer', fontWeight: 700 }}>✕</button>
            </div>

            <div style={{ padding: 16 }}>
              <div style={{ height: 370, background: '#0F172A', borderRadius: 8, overflow: 'hidden', display: 'flex', alignItems: 'center', justifyContent: 'center', border: '1px solid #CBD5E1' }}>
                <img
                  key={calibImgBust}
                  src={`${API_BASE}/api/v1/calibration_image/${calibrationModal.roomId}?t=${calibImgBust}`}
                  alt="Camera view"
                  style={{ width: '100%', height: '100%', objectFit: 'contain' }}
                  onError={e => {
                    e.currentTarget.style.display = 'none';
                  }}
                />
              </div>

              {/* Khu vực tải ảnh mới & mở công cụ vẽ Polygon */}
              <div style={{ marginTop: 12, padding: 12, background: '#F8FAFC', borderRadius: 8, border: '1px solid #E2E8F0', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <label style={{ background: '#EFF6FF', border: '1px solid #BFDBFE', color: '#1D4ED8', padding: '6px 12px', borderRadius: 6, fontSize: 12, fontWeight: 700, cursor: 'pointer' }}>
                    📁 Chọn ảnh hiệu chuẩn mới
                    <input
                      type="file"
                      accept="image/*"
                      disabled={aiAnalyzing}
                      style={{ display: 'none' }}
                      onChange={e => setCalibUploadFile(e.target.files?.[0] || null)}
                    />
                  </label>
                  {calibUploadFile && (
                    <button
                      type="button"
                      disabled={calibUploading}
                      onClick={handleUploadCalibImage}
                      style={{ background: '#16A34A', color: '#FFFFFF', border: 'none', padding: '6px 12px', borderRadius: 6, fontSize: 12, fontWeight: 700, cursor: 'pointer' }}
                    >
                      {calibUploading ? 'Đang tải lên...' : `Lưu ảnh (${calibUploadFile.name.slice(0, 18)})`}
                    </button>
                  )}
                </div>

                <a
                  href={`${API_BASE}/calibrator-124`}
                  target="_blank"
                  rel="noreferrer"
                  style={{ background: '#FFFFFF', border: '1px solid #CBD5E1', color: '#0F172A', padding: '6px 12px', borderRadius: 6, fontSize: 12, fontWeight: 700, textDecoration: 'none' }}
                >
                  Mở công cụ vẽ tọa độ ghế AI ↗
                </a>
              </div>
            </div>

            <div style={{ padding: '10px 20px', background: '#F8FAFC', borderTop: '1px solid #CBD5E1', display: 'flex', justifyContent: 'flex-end' }}>
              <button onClick={() => setCalibrationModal(null)} style={{ background: 'var(--brand-blue)', color: '#FFFFFF', border: 'none', padding: '7px 18px', borderRadius: 6, fontWeight: 700, fontSize: 12.5, cursor: 'pointer' }}>
                Đóng
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ================= MODAL 4: ĐỐI SOÁT CAMERA AI THẬT ================= */}
      {aiRunModal && (
        <div
          style={{
            position: 'fixed',
            inset: 0,
            background: 'rgba(15, 23, 42, 0.5)',
            backdropFilter: 'blur(3px)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 9999,
            padding: 20,
          }}
          onClick={() => setAiRunModal(null)}
        >
          <div
            style={{
              background: '#FFFFFF',
              borderRadius: 12,
              border: '1px solid #CBD5E1',
              width: 580,
              maxWidth: '96vw',
              maxHeight: '90vh',
              display: 'flex',
              flexDirection: 'column',
              overflow: 'hidden',
              boxShadow: '0 20px 25px -5px rgba(0, 0, 0, 0.15)',
            }}
            onClick={e => e.stopPropagation()}
          >
            <div style={{ padding: '12px 20px', background: '#F8FAFC', borderBottom: '1px solid #CBD5E1', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div>
                <div style={{ fontWeight: 800, fontSize: 15, color: '#0F172A' }}>ĐỐI SOÁT CAMERA AI: {aiRunModal.name}</div>
                <div style={{ fontSize: 11.5, color: '#64748B', marginTop: 2 }}>So khớp vị trí người ngồi từ camera với danh sách vé đã quét</div>
              </div>
              <button onClick={() => setAiRunModal(null)} style={{ background: 'transparent', border: 'none', color: '#64748B', fontSize: 18, cursor: 'pointer', fontWeight: 700 }}>✕</button>
            </div>

            <div style={{ padding: '16px 20px', overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 14 }}>
              <div>
                <label htmlFor="ai-showtime" style={{ display: 'block', fontSize: 12, fontWeight: 700, color: '#334155', marginBottom: 6 }}>1. CHỌN SUẤT CHIẾU ĐỐI SOÁT</label>
                <select
                  id="ai-showtime"
                  value={aiSelectedShowId}
                  disabled={aiAnalyzing}
                  onChange={e => {
                    setAiSelectedShowId(e.target.value);
                    setAiAnalysisResult(null);
                    setAiError(null);
                  }}
                  className="soc-input"
                  style={{ width: '100%', boxSizing: 'border-box', fontSize: 13, fontWeight: 600 }}
                >
                  <option value="">{aiModalShows.length ? 'Chọn suất chiếu' : 'Không có suất chiếu hôm nay'}</option>
                  {aiModalShows.map(s => (
                      <option key={s.show_id} value={s.show_id}>
                        {s.start_time || s.show_id.split('T').pop()} - {s.movie_name || s.title_vi || 'Phim'} ({s.show_id})
                      </option>
                  ))}
                </select>
              </div>

              <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, color: '#334155' }}>
                <input type="checkbox" checked={detectPhoneUsage} disabled={aiAnalyzing} onChange={e => setDetectPhoneUsage(e.target.checked)} />
                Thử phát hiện dấu hiệu dùng điện thoại
              </label>

              <button type="button" className="soc-btn primary" disabled={aiAnalyzing || !activeAiShow} onClick={handleScanCurrentShow}>
                {activeAiShow ? `Quét camera bây giờ · ${activeAiShow.movie_name || 'Suất đang chiếu'}` : 'Phòng hiện không có suất đang chiếu'}
              </button>

              <div style={{ background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 8, padding: '12px 14px' }}>
                <div style={{ fontSize: 12, fontWeight: 700, color: '#0F172A', marginBottom: 6 }}>2A. MÔ PHỎNG MỐC QUÉT TỰ ĐỘNG</div>
                <div style={{ display: 'flex', gap: 8 }}>
                  <button
                    type="button"
                    disabled={aiAnalyzing || !aiSelectedShowId}
                    onClick={() => handleTriggerTimeWarp(aiRunModal.roomId, aiSelectedShowId, -3)}
                    style={{ flex: 1, padding: '8px 10px', background: '#FFFFFF', border: '1px solid #CBD5E1', color: '#0F172A', borderRadius: 6, fontSize: 12, fontWeight: 700, cursor: 'pointer' }}
                  >
                    T−3 · Trước giờ chiếu
                  </button>
                  <button
                    type="button"
                    disabled={aiAnalyzing || !aiSelectedShowId}
                    onClick={() => handleTriggerTimeWarp(aiRunModal.roomId, aiSelectedShowId, 25)}
                    style={{ flex: 1, padding: '8px 10px', background: '#16A34A', border: '1px solid #15803D', color: '#FFFFFF', borderRadius: 6, fontSize: 12, fontWeight: 700, cursor: 'pointer' }}
                  >
                    T+25 · Đang chiếu
                  </button>
                </div>
              </div>

              <div>
                <label style={{ display: 'block', fontSize: 12, fontWeight: 700, color: '#334155', marginBottom: 6 }}>2B. HOẶC TẢI LÊN ẢNH CHỤP CAMERA THỦ CÔNG</label>
                <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
                  <label style={{ background: '#EFF6FF', border: '1px solid #BFDBFE', color: '#2563EB', padding: '8px 16px', borderRadius: 6, fontSize: 12.5, fontWeight: 700, cursor: 'pointer', whiteSpace: 'nowrap' }}>
                    📁 Chọn ảnh từ máy...
                    <input
                      type="file"
                      accept="image/*"
                      style={{ display: 'none' }}
                      onChange={e => {
                        const file = e.target.files?.[0];
                        if (file) {
                          setAiImageFile(file);
                          setAiImagePreview(URL.createObjectURL(file));
                          setAiAnalysisResult(null);
                          setAiError(null);
                        }
                      }}
                    />
                  </label>
                  <span style={{ fontSize: 12, color: aiImageFile ? '#0F172A' : '#94A3B8', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {aiImageFile ? aiImageFile.name : 'Chưa chọn tệp ảnh'}
                  </span>
                </div>
                {aiImagePreview && (
                  <div style={{ marginTop: 10, height: 150, background: '#0F172A', borderRadius: 6, overflow: 'hidden', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                    <img src={aiImagePreview} alt="Preview" style={{ maxHeight: '100%', maxWidth: '100%', objectFit: 'contain' }} />
                  </div>
                )}
              </div>

              {aiError && (
                <div role="alert" style={{ padding: '8px 12px', background: '#FEF2F2', border: '1px solid #FECACA', borderRadius: 6, color: '#DC2626', fontSize: 12, fontWeight: 600 }}>
                  ⚠️ {aiError}
                </div>
              )}

              <button
                onClick={handleExecuteAi}
                disabled={aiAnalyzing || !aiImageFile || !aiSelectedShowId}
                style={{
                  width: '100%',
                  padding: '10px 0',
                  background: aiAnalyzing || !aiImageFile || !aiSelectedShowId ? '#94A3B8' : '#2563EB',
                  border: 'none',
                  borderRadius: 6,
                  color: '#FFFFFF',
                  fontSize: 13,
                  fontWeight: 800,
                  cursor: aiAnalyzing || !aiImageFile || !aiSelectedShowId ? 'not-allowed' : 'pointer',
                }}
              >
                {aiAnalyzing ? 'Đang phân tích hình ảnh...' : 'Bắt đầu phân tích AI'}
              </button>

              {aiAnalysisResult && (
                <div style={{ background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 8, padding: 14, display: 'flex', flexDirection: 'column', gap: 10 }}>
                  <div style={{ fontSize: 13, fontWeight: 800, color: '#0F172A', display: 'flex', justifyContent: 'space-between' }}>
                    <span>KẾT QUẢ ĐỐI SOÁT AI ({aiAnalysisResult.summary?.trigger_source || 'MANUAL'})</span>
                    <span style={{ color: '#2563EB' }}>Phát hiện {aiAnalysisResult.summary?.total_detected_people || 0} người</span>
                  </div>
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, fontSize: 12 }}>
                    <div style={{ background: '#FFFFFF', padding: '8px 10px', borderRadius: 6, border: '1px solid #E2E8F0' }}>
                      <div style={{ color: '#64748B', fontWeight: 600, marginBottom: 2 }}>Tập A (Vé đã soát):</div>
                      <div style={{ fontWeight: 700, color: '#16A34A' }}>{aiAnalysisResult.summary?.tap_A_from_app?.join(', ') || 'Chưa có vé'}</div>
                    </div>
                    <div style={{ background: '#FFFFFF', padding: '8px 10px', borderRadius: 6, border: '1px solid #E2E8F0' }}>
                      <div style={{ color: '#64748B', fontWeight: 600, marginBottom: 2 }}>Tập B (Camera thấy):</div>
                      <div style={{ fontWeight: 700, color: '#2563EB' }}>{aiAnalysisResult.summary?.tap_B_from_camera?.join(', ') || 'Không có người'}</div>
                    </div>
                  </div>
                  {aiAnalysisResult.alerts?.illegal_occupants?.length > 0 && (
                    <div style={{ background: '#FEF2F2', border: '1px solid #FECACA', borderRadius: 6, padding: '8px 12px', fontSize: 12, color: '#991B1B', fontWeight: 700 }}>
                      Ngồi sai ghế / Không vé: {aiAnalysisResult.alerts.illegal_occupants.join(', ')}
                    </div>
                  )}
                  {aiAnalysisResult.alerts?.missing_guests?.length > 0 && (
                    <div style={{ background: '#FEFCE8', border: '1px solid #FEF08A', borderRadius: 6, padding: '8px 12px', fontSize: 12, color: '#854D0E', fontWeight: 700 }}>
                      Ghế đã soát vé nhưng vắng người ngồi · {aiAnalysisResult.alerts.missing_guests.join(', ')}
                      {aiAnalysisResult.alerts.seat_change_suggestion && (
                        <div style={{ marginTop: 4, fontWeight: 400 }}>
                          <strong>Dự đoán</strong> · {aiAnalysisResult.alerts.seat_change_suggestion.from_seat} vắng, khách có thể đã đổi chỗ sang {aiAnalysisResult.alerts.seat_change_suggestion.to_seat}.
                        </div>
                      )}
                    </div>
                  )}
                  {aiAnalysisResult.alerts?.phone_usage_seats?.length > 0 && (
                    <div style={{ background: '#F5F3FF', border: '1px solid #DDD6FE', borderRadius: 6, padding: '8px 12px', fontSize: 12, color: '#5B21B6', fontWeight: 700 }}>
                      Nghi dùng điện thoại · {aiAnalysisResult.alerts.phone_usage_seats.join(', ')}
                    </div>
                  )}
                </div>
              )}
            </div>

            <div style={{ padding: '10px 20px', background: '#F8FAFC', borderTop: '1px solid #CBD5E1', display: 'flex', justifyContent: 'flex-end' }}>
              <button onClick={() => setAiRunModal(null)} style={{ background: '#FFFFFF', border: '1px solid #CBD5E1', color: '#0F172A', padding: '6px 16px', borderRadius: 6, fontWeight: 700, fontSize: 12.5, cursor: 'pointer' }}>
                Đóng
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
