import { useState, useEffect, useMemo, useCallback } from 'react';
import {
  getActiveAlertsData,
  getAlertHistory,
  getAlertSnapshotInfo,
  getAlertSnapshotUrl,
  getRoomsConfig,
  getRoomSeats,
  resolveAlert,
  resolveRoomAlerts,
  scanRoomNow,
} from '../api/cineSightApi';
import {
  ShieldAlert,
  ShieldCheck,
  Search,
  Check,
  AlertCircle,
} from '../components/Icons';
import '../styles/dashboard.css';

const VIOLATION_TYPES = new Set(['illegal_occupant', 'duplicate_scan', 'forged_ticket']);

const normSeat = (code) => {
  const s = String(code || '').trim().toUpperCase();
  const m = s.match(/^([A-Z]+)\s*0*(\d+)$/);
  if (m) return `${m[1]}${String(parseInt(m[2], 10)).padStart(2, '0')}`;
  return s;
};

const formatShowTime = (showId) => {
  if (!showId) return '--';
  if (showId.includes('T')) {
    const [d, t] = showId.split('T');
    const parts = d.split('-');
    const shortDate = parts.length === 3 ? `${parts[2]}/${parts[1]}` : d;
    return `${t.slice(0, 5)} · ${shortDate}`;
  }
  return showId;
};

const formatAlertTypeLabel = (type) => {
  switch (type) {
    case 'illegal_occupant': return 'Ngồi không vé / Sai ghế';
    case 'missing_guest': return 'Ghế đã soát vé nhưng vắng người ngồi';
    case 'duplicate_scan': return 'Quét trùng đa thiết bị';
    case 'forged_ticket': return 'Vé giả chữ ký số';
    case 'over_capacity': return 'Cảnh báo vượt ngưỡng tải';
    case 'damaged_seat': return 'Ghế hư hỏng';
    case 'suspected_phone_usage': return 'Nghi dùng điện thoại';
    default: return type || 'Cảnh báo';
  }
};

const formatResolutionLabel = (res) => {
  switch (res) {
    case 'violation_handled': return 'Đã xử lý vi phạm';
    case 'ticket_verified': return 'Xác nhận vé hợp lệ';
    case 'auto_resolved': return 'Tự động gỡ (khách vào đúng ghế)';
    default: return 'Đã xử lý';
  }
};

function groupSeatsByRow(seats) {
  const map = new Map();
  const sorted = [...seats].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
  for (const s of sorted) {
    const row = s.replace(/\d+$/, '') || '#';
    if (!map.has(row)) map.set(row, []);
    map.get(row).push(s);
  }
  return Array.from(map.entries());
}

export default function Alerts() {
  const [activeTab, setActiveTab] = useState('live'); // 'live' | 'history'
  const [roomsList, setRoomsList] = useState([]);

  // Live alerts state
  const [liveAlerts, setLiveAlerts] = useState([]);
  const [groupedLive, setGroupedLive] = useState([]);
  const [selectedGroupKey, setSelectedGroupKey] = useState(null);
  const [roomSeatLayout, setRoomSeatLayout] = useState(null);
  const [visualMode, setVisualMode] = useState('snapshot'); // 'snapshot' (Ảnh đã quét Trước/Sau) | 'seatmap' (Góc Camera CCTV)
  const [compareLayout, setCompareLayout] = useState('split'); // 'split' (Chia đôi 2 ảnh) | 'slider' (Thanh kéo so sánh)
  const [sliderPos, setSliderPos] = useState(50);
  const [snapshotInfo, setSnapshotInfo] = useState(null);
  const [snapshotLoading, setSnapshotLoading] = useState(false);
  const [snapshotError, setSnapshotError] = useState(null);
  const [snapshotRefreshSeq, setSnapshotRefreshSeq] = useState(0);
  const [snapshotImgError, setSnapshotImgError] = useState(false);
  const [lightboxOpen, setLightboxOpen] = useState(false);
  const [scanningNow, setScanningNow] = useState(false);
  const [focusedSeat, setFocusedSeat] = useState(null);
  const [showRawLiveTable, setShowRawLiveTable] = useState(false);
  const [busyAction, setBusyAction] = useState(false);
  const [toast, setToast] = useState(null);

  // History state
  const [filterRoom, setFilterRoom] = useState('ALL');
  const [filterType, setFilterType] = useState('ALL');
  const [filterStatus, setFilterStatus] = useState('ALL');
  const [searchQuery, setSearchQuery] = useState('');
  const [historyAlerts, setHistoryAlerts] = useState([]);
  const [loading, setLoading] = useState(false);
  const [expandedHistoryKey, setExpandedHistoryKey] = useState(null);
  const [historyPage, setHistoryPage] = useState(1);

  const showToast = useCallback((text, tone = 'success') => {
    setToast({ text, tone });
    setTimeout(() => setToast(prev => (prev?.text === text ? null : prev)), 3500);
  }, []);

  const roomNameMap = useMemo(() => {
    const m = {
      room1: 'Phòng chiếu số 1',
      room2: 'Phòng chiếu số 2',
      room3: 'Phòng chiếu số 3',
      room4: 'Phòng chiếu số 4',
    };
    roomsList.forEach(r => {
      const id = r.room_id || r.id;
      if (id) m[id] = r.name || id;
    });
    return m;
  }, [roomsList]);

  const getRoomName = useCallback(
    (rid) => roomNameMap[rid] || rid || 'Phòng chiếu',
    [roomNameMap]
  );

  // Load rooms list once
  useEffect(() => {
    getRoomsConfig()
      .then(list => setRoomsList(Array.isArray(list) ? list : []))
      .catch(() => {});
  }, []);

  // Load live alerts (auto-refresh every 5s)
  const fetchLive = useCallback(async () => {
    try {
      const data = await getActiveAlertsData();
      const rawAlerts = data.alerts || [];
      const groups = data.grouped_alerts || [];
      setLiveAlerts(rawAlerts);
      setGroupedLive(groups);
      setSelectedGroupKey(prev => {
        if (groups.length === 0) return null;
        if (prev && groups.some(g => `${g.room_id}__${g.show_id}` === prev)) return prev;
        return `${groups[0].room_id}__${groups[0].show_id}`;
      });
    } catch (e) {
      console.error('Lỗi tải cảnh báo live:', e);
    }
  }, []);

  const fetchHistory = useCallback(async () => {
    setLoading(true);
    try {
      const data = await getAlertHistory(filterRoom, filterType, filterStatus);
      setHistoryAlerts(Array.isArray(data) ? data : []);
      setHistoryPage(1);
    } catch (e) {
      showToast('Lỗi tải lịch sử cảnh báo: ' + (e.response?.data?.error || e.message), 'error');
    } finally {
      setLoading(false);
    }
  }, [filterRoom, filterType, filterStatus, showToast]);

  useEffect(() => {
    fetchLive();
    const t = setInterval(fetchLive, 5000);
    return () => clearInterval(t);
  }, [fetchLive]);

  useEffect(() => {
    fetchHistory();
  }, [fetchHistory]);

  const selectedGroup = useMemo(() => {
    if (!selectedGroupKey) return null;
    return groupedLive.find(g => `${g.room_id}__${g.show_id}` === selectedGroupKey) || groupedLive[0] || null;
  }, [groupedLive, selectedGroupKey]);

  const selectedGroupRoomId = selectedGroup?.room_id || '';
  const selectedGroupShowId = selectedGroup?.show_id || '';
  const selectedGroupLatestTs = selectedGroup?.latest_timestamp || '';

  // Load 2D seat layout for selected alert room
  useEffect(() => {
    if (!selectedGroupRoomId) {
      setRoomSeatLayout(null);
      setFocusedSeat(null);
      return;
    }
    let cancelled = false;
    getRoomSeats(selectedGroupRoomId, selectedGroupShowId)
      .then(data => {
        if (!cancelled) setRoomSeatLayout(data);
      })
      .catch(() => {
        if (!cancelled) setRoomSeatLayout(null);
      });
    setFocusedSeat(null);
    return () => { cancelled = true; };
  }, [selectedGroupRoomId, selectedGroupShowId]);

  // Individual alerts for selected live room
  const selectedGroupAlerts = useMemo(() => {
    if (!selectedGroup) return [];
    return liveAlerts.filter(
      a => a.room_id === selectedGroup.room_id && a.show_id === selectedGroup.show_id
    );
  }, [liveAlerts, selectedGroup]);

  const selectedSeatAlertMap = useMemo(() => {
    const m = new Map();
    selectedGroupAlerts.forEach(a => {
      if (a.seat_id && a.alert_type !== 'suspected_phone_usage') m.set(normSeat(a.seat_id), a);
    });
    return m;
  }, [selectedGroupAlerts]);

  // Accurate KPI counts (strictly count real seat alerts, NEVER inflate with over_capacity)
  const kpi = useMemo(() => {
    let violationSeats = 0;
    let missingSeats = 0;
    let overCapRooms = 0;
    groupedLive.forEach(g => {
      const viol = new Set([
        ...(g.illegal_seats || []),
        ...(g.duplicate_scan_seats || []),
        ...(g.forged_ticket_seats || []),
      ]);
      violationSeats += viol.size;
      missingSeats += (g.missing_seats || []).length;
      if (g.over_capacity) overCapRooms += 1;
    });
    return {
      roomsCount: groupedLive.length,
      violationSeats,
      missingSeats,
      overCapRooms,
    };
  }, [groupedLive]);

  // Grouped History (by room_id + show_id + resolved state)
  const historySessions = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const map = new Map();
    for (const a of historyAlerts) {
      if (q) {
        const hay = `${a.room_id || ''} ${a.show_id || ''} ${a.seat_id || ''} ${getRoomName(a.room_id)}`.toLowerCase();
        if (!hay.includes(q)) continue;
      }
      const isRes = Boolean(a.resolved);
      const key = `${a.room_id}__${a.show_id}__${isRes ? '1' : '0'}`;
      if (!map.has(key)) {
        map.set(key, {
          key,
          room_id: a.room_id,
          show_id: a.show_id,
          resolved: isRes,
          resolution: a.resolution || null,
          latest_ts: a.timestamp,
          violationSeats: [],
          missingSeats: [],
          overCapacity: false,
          phoneSeats: [],
          items: [],
        });
      }
      const grp = map.get(key);
      grp.items.push(a);
      if (a.timestamp && (!grp.latest_ts || a.timestamp > grp.latest_ts)) {
        grp.latest_ts = a.timestamp;
      }
      if (!grp.resolution && a.resolution) grp.resolution = a.resolution;
      if (a.alert_type === 'over_capacity') {
        grp.overCapacity = true;
      } else if (a.seat_id) {
        const sid = normSeat(a.seat_id);
        if (VIOLATION_TYPES.has(a.alert_type)) {
          if (!grp.violationSeats.includes(sid)) grp.violationSeats.push(sid);
        } else if (a.alert_type === 'suspected_phone_usage') {
          if (!grp.phoneSeats.includes(sid)) grp.phoneSeats.push(sid);
        } else {
          if (!grp.missingSeats.includes(sid)) grp.missingSeats.push(sid);
        }
      }
    }
    const list = Array.from(map.values());
    list.forEach(g => {
      g.violationSeats.sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
      g.missingSeats.sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
    });
    list.sort((a, b) => String(b.latest_ts || '').localeCompare(String(a.latest_ts || '')));
    return list;
  }, [historyAlerts, searchQuery, getRoomName]);

  const PAGE_SIZE = 15;
  const totalHistoryPages = Math.max(1, Math.ceil(historySessions.length / PAGE_SIZE));
  const pagedHistorySessions = useMemo(() => {
    const start = (historyPage - 1) * PAGE_SIZE;
    return historySessions.slice(start, start + PAGE_SIZE);
  }, [historySessions, historyPage]);

  // Actions
  const handleResolveEntireRoom = async (roomId, showId, resolution) => {
    setBusyAction(true);
    try {
      await resolveRoomAlerts(roomId, showId, resolution);
      showToast(
        resolution === 'ticket_verified'
          ? `Đã xác nhận vé hợp lệ & bổ sung Tập A cho ${getRoomName(roomId)}.`
          : `Đã xử lý xong toàn bộ cảnh báo của ${getRoomName(roomId)}.`,
        'success'
      );
      setFocusedSeat(null);
      await Promise.all([fetchLive(), fetchHistory()]);
    } catch (e) {
      showToast('Không thể xử lý cảnh báo phòng: ' + (e.response?.data?.error || e.message), 'error');
    } finally {
      setBusyAction(false);
    }
  };

  const handleResolveSingleSeat = async (alertObj, resolution) => {
    if (!alertObj?.id) return;
    setBusyAction(true);
    try {
      await resolveAlert(alertObj.id, resolution, true);
      showToast(
        resolution === 'ticket_verified'
          ? `Đã xác nhận vé hợp lệ cho ghế ${alertObj.seat_id}.`
          : `Đã xử lý vi phạm ghế ${alertObj.seat_id || '#' + alertObj.id}.`,
        'success'
      );
      setFocusedSeat(null);
      await Promise.all([fetchLive(), fetchHistory()]);
    } catch (e) {
      showToast('Lỗi xử lý ghế: ' + (e.response?.data?.error || e.message), 'error');
    } finally {
      setBusyAction(false);
    }
  };

  const handleScanRoomNow = async () => {
    if (!selectedGroup || scanningNow) return;
    setScanningNow(true);
    try {
      await scanRoomNow(selectedGroup.room_id, selectedGroup.show_id);
      showToast(`Đã quét AI trực tiếp cho ${getRoomName(selectedGroup.room_id)} và cập nhật hình ảnh.`, 'success');
      setSnapshotImgError(false);
      setSnapshotRefreshSeq(s => s + 1);
      await Promise.all([fetchLive(), fetchHistory()]);
    } catch (e) {
      const msg = e.response?.data?.error || e.message || 'Không thể kích hoạt quét AI lúc này.';
      showToast(msg, 'error');
    } finally {
      setScanningNow(false);
    }
  };

  // Build 2D grid rows from roomSeatLayout (Góc Camera CCTV: hàng cuối ở trên, hàng A sát màn hình ở dưới)
  const seatGridRows = useMemo(() => {
    const details = (roomSeatLayout?.seat_details || []).filter(s => s.status !== 'disabled');
    if (details.length === 0) return { rows: [], maxCol: 0 };
    const byRow = new Map();
    let maxCol = 0;
    details.forEach(s => {
      if (!byRow.has(s.row_label)) byRow.set(s.row_label, new Map());
      byRow.get(s.row_label).set(s.col_index, s);
      if (s.col_index > maxCol) maxCol = s.col_index;
    });
    const labels = Array.from(byRow.keys()).sort().reverse();
    const rows = labels.map(rl => {
      const colMap = byRow.get(rl);
      const cols = [];
      for (let c = 0; c <= maxCol; c++) cols.push(c);
      cols.reverse();
      return {
        label: rl,
        cells: cols.map(c => colMap.get(c) || null),
      };
    });
    return { rows, maxCol };
  }, [roomSeatLayout]);

  const selectedViolationSeats = useMemo(() => {
    if (!selectedGroup) return [];
    return Array.from(
      new Set([
        ...(selectedGroup.illegal_seats || []),
        ...(selectedGroup.duplicate_scan_seats || []),
        ...(selectedGroup.forged_ticket_seats || []),
      ])
    ).sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
  }, [selectedGroup]);

  const selectedMissingSeats = useMemo(() => {
    if (!selectedGroup) return [];
    return [...(selectedGroup.missing_seats || [])].sort((a, b) =>
      a.localeCompare(b, undefined, { numeric: true })
    );
  }, [selectedGroup]);

  const snapshotVersionKey = useMemo(
    () =>
      `${selectedGroupRoomId}_${selectedGroupShowId}_${selectedGroupLatestTs}_${selectedViolationSeats.join('-')}_${selectedMissingSeats.join('-')}_${snapshotRefreshSeq}`,
    [
      selectedGroupRoomId,
      selectedGroupShowId,
      selectedGroupLatestTs,
      selectedViolationSeats,
      selectedMissingSeats,
      snapshotRefreshSeq,
    ]
  );

  // Tải metadata ảnh Trước / Sau quét AI (chỉ gọi lại khi phòng, suất hoặc danh sách ghế cảnh báo đổi)
  useEffect(() => {
    if (!selectedGroupRoomId) {
      setSnapshotInfo(null);
      setSnapshotError(null);
      return;
    }
    let cancelled = false;
    setSnapshotLoading(true);
    setSnapshotError(null);
    setSnapshotImgError(false);
    getAlertSnapshotInfo(selectedGroupRoomId, selectedGroupShowId)
      .then(data => {
        if (!cancelled) setSnapshotInfo(data);
      })
      .catch(err => {
        if (!cancelled) {
          setSnapshotInfo(null);
          setSnapshotError(err.response?.data?.error || 'Không thể tải hình ảnh camera đã quét.');
        }
      })
      .finally(() => {
        if (!cancelled) setSnapshotLoading(false);
      });
    return () => { cancelled = true; };
  }, [selectedGroupRoomId, selectedGroupShowId, snapshotVersionKey]);

  const emptyRoomSnapshotUrl = useMemo(
    () =>
      selectedGroupRoomId
        ? getAlertSnapshotUrl(selectedGroupRoomId, selectedGroupShowId, 'empty', snapshotVersionKey)
        : '',
    [selectedGroupRoomId, selectedGroupShowId, snapshotVersionKey]
  );

  const annotatedSnapshotUrl = useMemo(
    () =>
      selectedGroupRoomId
        ? getAlertSnapshotUrl(selectedGroupRoomId, selectedGroupShowId, 'annotated', snapshotVersionKey)
        : '',
    [selectedGroupRoomId, selectedGroupShowId, snapshotVersionKey]
  );

  const interactiveRegions = useMemo(
    () => (snapshotInfo?.seat_regions || []).filter(r => r.status === 'violation' || r.status === 'missing'),
    [snapshotInfo]
  );

  const violationSet = useMemo(() => new Set(selectedViolationSeats.map(normSeat)), [selectedViolationSeats]);
  const missingSet = useMemo(() => new Set(selectedMissingSeats.map(normSeat)), [selectedMissingSeats]);
  const focusedAlert = focusedSeat ? selectedSeatAlertMap.get(normSeat(focusedSeat)) : null;

  return (
    <div className="soc-container" style={{ gap: 14 }}>
      {/* TOAST */}
      {toast && (
        <div
          style={{
            position: 'fixed',
            top: 18,
            right: 20,
            zIndex: 1200,
            padding: '10px 16px',
            borderRadius: 8,
            fontSize: 13,
            fontWeight: 600,
            color: '#FFFFFF',
            background: toast.tone === 'error' ? '#DC2626' : '#059669',
            boxShadow: '0 8px 24px rgba(15, 23, 42, 0.2)',
          }}
        >
          {toast.text}
        </div>
      )}

      {/* HEADER + KPI STRIP */}
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 12,
        }}
      >
        <div>
          <div style={{ fontSize: 18, fontWeight: 800, color: '#0F172A', letterSpacing: '-0.3px' }}>
            TRUNG TÂM CẢNH BÁO PHÒNG CHIẾU
          </div>
          <div style={{ fontSize: 12.5, color: '#475569', marginTop: 2 }}>
            Trực quan hóa nhanh ghế vi phạm theo từng phòng chiếu — nhìn sơ đồ & xử lý 1 chạm
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          {/* Tab Switcher */}
          <div
            style={{
              display: 'inline-flex',
              background: '#FFFFFF',
              border: '1px solid #CBD5E1',
              borderRadius: 8,
              padding: 3,
              gap: 4,
            }}
          >
            <button
              onClick={() => setActiveTab('live')}
              style={{
                border: 'none',
                borderRadius: 6,
                padding: '6px 14px',
                fontSize: 12.5,
                fontWeight: 700,
                cursor: 'pointer',
                display: 'inline-flex',
                alignItems: 'center',
                gap: 6,
                background: activeTab === 'live' ? (kpi.roomsCount > 0 ? '#DC2626' : '#2563EB') : 'transparent',
                color: activeTab === 'live' ? '#FFFFFF' : '#475569',
              }}
            >
              <ShieldAlert size={15} />
              Đang chờ xử lý ({kpi.roomsCount} phòng)
            </button>
            <button
              onClick={() => setActiveTab('history')}
              style={{
                border: 'none',
                borderRadius: 6,
                padding: '6px 14px',
                fontSize: 12.5,
                fontWeight: 700,
                cursor: 'pointer',
                background: activeTab === 'history' ? '#0F172A' : 'transparent',
                color: activeTab === 'history' ? '#FFFFFF' : '#475569',
              }}
            >
              Lịch sử theo phiên ({historySessions.length})
            </button>
          </div>

          <button
            className="soc-btn primary"
            onClick={() => {
              fetchLive();
              fetchHistory();
            }}
            disabled={loading}
          >
            {loading ? 'Đang tải...' : 'Làm mới'}
          </button>
        </div>
      </div>

      {/* 4 COMPACT KPI CARDS */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))',
          gap: 10,
          flexShrink: 0,
        }}
      >
        <div
          className="soc-panel"
          style={{
            padding: '12px 14px',
            borderLeft: `4px solid ${kpi.roomsCount > 0 ? '#DC2626' : '#10B981'}`,
          }}
        >
          <div className="stat-label">Phòng đang cảnh báo</div>
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 6, marginTop: 6 }}>
            <span
              style={{
                fontSize: 26,
                fontWeight: 800,
                color: kpi.roomsCount > 0 ? '#DC2626' : '#059669',
                lineHeight: 1,
              }}
            >
              {kpi.roomsCount}
            </span>
            <span style={{ fontSize: 12, color: '#64748B', fontWeight: 600 }}>
              {kpi.roomsCount > 0 ? 'phòng cần kiểm tra' : 'tất cả an toàn'}
            </span>
          </div>
        </div>

        <div className="soc-panel" style={{ padding: '12px 14px', borderLeft: '4px solid #DC2626' }}>
          <div className="stat-label">Ghế vi phạm đang mở</div>
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 6, marginTop: 6 }}>
            <span style={{ fontSize: 26, fontWeight: 800, color: '#DC2626', lineHeight: 1 }}>
              {kpi.violationSeats}
            </span>
            <span style={{ fontSize: 12, color: '#64748B', fontWeight: 600 }}>
              ghế không vé / sai ghế
            </span>
          </div>
        </div>

        <div className="soc-panel" style={{ padding: '12px 14px', borderLeft: '4px solid #D97706' }}>
          <div className="stat-label">Ghế đã soát vé nhưng trống</div>
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 6, marginTop: 6 }}>
            <span style={{ fontSize: 26, fontWeight: 800, color: '#D97706', lineHeight: 1 }}>
              {kpi.missingSeats}
            </span>
            <span style={{ fontSize: 12, color: '#64748B', fontWeight: 600 }}>
              ghế trống
            </span>
          </div>
        </div>

        <div className="soc-panel" style={{ padding: '12px 14px', borderLeft: '4px solid #2563EB' }}>
          <div className="stat-label">Phiên cảnh báo đã lưu</div>
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 6, marginTop: 6 }}>
            <span style={{ fontSize: 26, fontWeight: 800, color: '#2563EB', lineHeight: 1 }}>
              {historySessions.length}
            </span>
            <span style={{ fontSize: 12, color: '#64748B', fontWeight: 600 }}>
              suất chiếu ({historyAlerts.length} bản ghi)
            </span>
          </div>
        </div>
      </div>

      {/* ===================================================================== */}
      {/* TAB 1: LIVE ALERTS (MASTER-DETAIL VISUAL SEAT MAP)                    */}
      {/* ===================================================================== */}
      {activeTab === 'live' && (
        <>
          {groupedLive.length === 0 ? (
            <div
              className="soc-panel"
              style={{
                padding: '54px 24px',
                alignItems: 'center',
                justifyContent: 'center',
                textAlign: 'center',
                gap: 10,
              }}
            >
              <div
                style={{
                  width: 54,
                  height: 54,
                  borderRadius: '50%',
                  background: '#ECFDF5',
                  color: '#059669',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                }}
              >
                <ShieldCheck size={30} />
              </div>
              <div style={{ fontSize: 16, fontWeight: 800, color: '#0F172A' }}>
                Hệ thống an toàn — Không có phòng nào đang cảnh báo
              </div>
              <div style={{ fontSize: 13, color: '#64748B', maxWidth: 460 }}>
                Khi camera AI phát hiện chênh lệch giữa người ngồi thực tế và vé đã soát, phòng chiếu và sơ đồ ghế đỏ sẽ tự động hiển thị tại đây.
              </div>
              <button
                className="soc-btn"
                style={{ marginTop: 6 }}
                onClick={() => setActiveTab('history')}
              >
                Xem lịch sử các phiên đã xử lý →
              </button>
            </div>
          ) : (
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: groupedLive.length > 1 ? '268px minmax(0, 1fr)' : 'minmax(0, 1fr)',
                gap: 14,
                alignItems: 'start',
              }}
            >
              {/* LEFT: DANH SÁCH PHÒNG ĐANG CẢNH BÁO (chỉ hiện cột trái khi >= 2 phòng, hoặc luôn gọn) */}
              {groupedLive.length > 1 && (
                <div className="soc-panel" style={{ overflow: 'visible' }}>
                  <div className="panel-title">PHÒNG ĐANG CẢNH BÁO ({groupedLive.length})</div>
                  <div style={{ padding: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
                    {groupedLive.map(g => {
                      const key = `${g.room_id}__${g.show_id}`;
                      const isSel = selectedGroup && `${selectedGroup.room_id}__${selectedGroup.show_id}` === key;
                      const violCount = new Set([
                        ...(g.illegal_seats || []),
                        ...(g.duplicate_scan_seats || []),
                        ...(g.forged_ticket_seats || []),
                      ]).size;
                      const previewSeats = (g.all_alerted_seats || []).slice(0, 7);
                      const moreCnt = Math.max(0, (g.all_alerted_seats || []).length - previewSeats.length);
                      return (
                        <button
                          key={key}
                          onClick={() => setSelectedGroupKey(key)}
                          style={{
                            textAlign: 'left',
                            padding: '11px 12px',
                            borderRadius: 8,
                            cursor: 'pointer',
                            border: isSel ? '2px solid #DC2626' : '1px solid #E2E8F0',
                            background: isSel ? '#FEF2F2' : '#FFFFFF',
                            display: 'flex',
                            flexDirection: 'column',
                            gap: 6,
                          }}
                        >
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                            <span style={{ fontWeight: 800, fontSize: 13.5, color: '#0F172A' }}>
                              {getRoomName(g.room_id)}
                            </span>
                            <span
                              style={{
                                background: '#DC2626',
                                color: '#FFFFFF',
                                fontSize: 11,
                                fontWeight: 700,
                                padding: '2px 7px',
                                borderRadius: 999,
                              }}
                            >
                              {violCount} ghế
                            </span>
                          </div>
                          <div style={{ fontSize: 11.5, color: '#64748B', fontWeight: 600 }}>
                            Suất {formatShowTime(g.show_id)}
                            {g.over_capacity && (
                              <span style={{ color: '#D97706', marginLeft: 6 }}>• Vượt ngưỡng</span>
                            )}
                            {g.phone_usage_seats?.length > 0 && (
                              <span style={{ color: '#6D28D9', marginLeft: 6 }}>· {g.phone_usage_seats.length} ghế nghi dùng điện thoại</span>
                            )}
                          </div>
                          <div style={{ display: 'flex', gap: 10, fontSize: 11.5, color: '#334155', fontWeight: 600 }}>
                            <span>Vé: <strong>{g.scanned_tickets_count}</strong></span>
                            <span>Trong rạp: <strong>{g.detected_people_count}</strong></span>
                          </div>
                          {previewSeats.length > 0 && (
                            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                              {previewSeats.map(s => (
                                <span
                                  key={s}
                                  className="mono"
                                  style={{
                                    fontSize: 10.5,
                                    fontWeight: 700,
                                    padding: '1px 5px',
                                    borderRadius: 4,
                                    background: '#FEE2E2',
                                    color: '#B91C1C',
                                  }}
                                >
                                  {s}
                                </span>
                              ))}
                              {moreCnt > 0 && (
                                <span style={{ fontSize: 10.5, color: '#64748B', fontWeight: 700 }}>
                                  +{moreCnt}
                                </span>
                              )}
                            </div>
                          )}
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              {/* RIGHT: CHI TIẾT TRỰC QUAN PHÒNG ĐANG CHỌN */}
              {selectedGroup && (
                <div className="soc-panel" style={{ overflow: 'visible' }}>
                  {/* ROOM HEADER + ONE-TAP RESOLVE ACTIONS */}
                  <div
                    style={{
                      padding: '14px 16px',
                      background: '#FEF2F2',
                      borderBottom: '1px solid #FECACA',
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      flexWrap: 'wrap',
                      gap: 12,
                    }}
                  >
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                        <span style={{ fontSize: 16, fontWeight: 800, color: '#991B1B' }}>
                          {getRoomName(selectedGroup.room_id)} · Suất {formatShowTime(selectedGroup.show_id)}
                        </span>
                        <span
                          style={{
                            background: '#DC2626',
                            color: '#FFFFFF',
                            fontSize: 11.5,
                            fontWeight: 700,
                            padding: '2px 9px',
                            borderRadius: 999,
                          }}
                        >
                          {selectedViolationSeats.length} ghế vi phạm
                        </span>
                        {selectedGroup.over_capacity && (
                          <span
                            style={{
                              background: '#FEF3C7',
                              color: '#B45309',
                              border: '1px solid #FCD34D',
                              fontSize: 11,
                              fontWeight: 700,
                              padding: '2px 8px',
                              borderRadius: 999,
                            }}
                          >
                            Vượt ngưỡng cảnh báo
                          </span>
                        )}
                      </div>
                      <div style={{ display: 'flex', gap: 16, fontSize: 13, color: '#334155', flexWrap: 'wrap' }}>
                        <span>
                          Vé đã quét: <strong style={{ color: '#2563EB' }}>{selectedGroup.scanned_tickets_count}</strong>
                        </span>
                        <span>
                          Trong rạp (AI): <strong style={{ color: '#0F172A' }}>{selectedGroup.detected_people_count}</strong>
                        </span>
                        <span>
                          Ghế vi phạm: <strong style={{ color: '#DC2626' }}>{selectedViolationSeats.length}</strong>
                        </span>
                        {selectedMissingSeats.length > 0 && (
                          <span>
                            Ghế trống có vé: <strong style={{ color: '#D97706' }}>{selectedMissingSeats.length}</strong>
                          </span>
                        )}
                      </div>
                    </div>

                    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                      <button
                        className="soc-btn"
                        disabled={busyAction}
                        onClick={() =>
                          handleResolveEntireRoom(
                            selectedGroup.room_id,
                            selectedGroup.show_id,
                            'violation_handled'
                          )
                        }
                        style={{
                          background: '#DC2626',
                          borderColor: '#DC2626',
                          color: '#FFFFFF',
                          fontWeight: 700,
                        }}
                      >
                        <Check size={15} />
                        Xử lý toàn bộ phòng ({selectedGroup.seat_alerts_count ?? selectedViolationSeats.length + selectedMissingSeats.length} ghế)
                      </button>
                      <button
                        className="soc-btn"
                        disabled={busyAction || (selectedGroup.phone_usage_seats?.length > 0 && !selectedGroup.illegal_seats?.length)}
                        onClick={() =>
                          handleResolveEntireRoom(
                            selectedGroup.room_id,
                            selectedGroup.show_id,
                            'ticket_verified'
                          )
                        }
                        style={{
                          background: '#ECFDF5',
                          borderColor: '#6EE7B7',
                          color: '#047857',
                          fontWeight: 700,
                        }}
                      >
                        Xác nhận có vé hợp lệ (Bổ sung Tập A)
                      </button>
                    </div>
                  </div>

                  {/* BODY: GIÁM SÁT TRỰC QUAN TOÀN CHIỀU RỘNG + DANH SÁCH GHẾ VI PHẠM NẰM NGAY BÊN DƯỚI */}
                  <div
                    style={{
                      padding: 16,
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 14,
                    }}
                  >
                    {/* VISUAL PANEL: FIXED HEADER BAR + SEPARATE CAMERA / SEATMAP BODY */}
                    <div
                      style={{
                        border: '1px solid #E2E8F0',
                        borderRadius: 10,
                        background: '#FFFFFF',
                        overflow: 'hidden',
                        display: 'flex',
                        flexDirection: 'column',
                      }}
                    >
                      {/* THANH TIÊU ĐỀ & NÚT CHUYỂN CHẾ ĐỘ CỐ ĐỊNH VỊ TRÍ (KHÔNG BAO GIỜ NHẢY KHI BẤM TAB) */}
                      <div
                        style={{
                          padding: '10px 14px',
                          background: '#FFFFFF',
                          borderBottom: '1px solid #E2E8F0',
                          display: 'flex',
                          justifyContent: 'space-between',
                          alignItems: 'center',
                          gap: 12,
                        }}
                      >
                        <div style={{ fontSize: 12.5, fontWeight: 800, color: '#0F172A', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                          GIÁM SÁT CẢNH BÁO TRỰC QUAN
                        </div>

                        <div
                          style={{
                            display: 'inline-flex',
                            flexShrink: 0,
                            background: '#F1F5F9',
                            border: '1px solid #CBD5E1',
                            borderRadius: 7,
                            padding: 2,
                            gap: 2,
                          }}
                        >
                          <button
                            type="button"
                            onClick={() => setVisualMode('snapshot')}
                            style={{
                              border: 'none',
                              borderRadius: 5,
                              padding: '5px 12px',
                              fontSize: 11.5,
                              fontWeight: 700,
                              whiteSpace: 'nowrap',
                              cursor: 'pointer',
                              background: visualMode === 'snapshot' ? '#DC2626' : 'transparent',
                              color: visualMode === 'snapshot' ? '#FFFFFF' : '#475569',
                            }}
                          >
                            Ảnh vi phạm AI
                          </button>
                          <button
                            type="button"
                            onClick={() => setVisualMode('seatmap')}
                            style={{
                              border: 'none',
                              borderRadius: 5,
                              padding: '5px 12px',
                              fontSize: 11.5,
                              fontWeight: 700,
                              whiteSpace: 'nowrap',
                              cursor: 'pointer',
                              background: visualMode === 'seatmap' ? '#2563EB' : 'transparent',
                              color: visualMode === 'seatmap' ? '#FFFFFF' : '#475569',
                            }}
                          >
                            Góc Camera CCTV
                          </button>
                        </div>
                      </div>

                      {/* PHẦN NỘI DUNG RIÊNG BIỆT CHO TỪNG CHẾ ĐỘ HIỂN THỊ */}
                      <div
                        style={{
                          padding: 14,
                          background: '#F8FAFC',
                          display: 'flex',
                          flexDirection: 'column',
                          gap: 10,
                        }}
                      >
                        {visualMode === 'snapshot' ? (
                          <>
                            {/* Mô tả ngắn + thanh công cụ riêng của chế độ Ảnh vi phạm */}
                            <div
                              style={{
                                display: 'flex',
                                justifyContent: 'space-between',
                                alignItems: 'center',
                                flexWrap: 'wrap',
                                gap: 8,
                                padding: '7px 10px',
                                borderRadius: 8,
                                background: '#FFFFFF',
                                border: '1px solid #E2E8F0',
                              }}
                            >
                              <div style={{ display: 'inline-flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                                <div
                                  style={{
                                    display: 'inline-flex',
                                    background: '#F1F5F9',
                                    borderRadius: 6,
                                    padding: 2,
                                  }}
                                >
                                  <button
                                    type="button"
                                    onClick={() => setCompareLayout('split')}
                                    style={{
                                      border: 'none',
                                      borderRadius: 4,
                                      padding: '3px 9px',
                                      fontSize: 11,
                                      fontWeight: 700,
                                      cursor: 'pointer',
                                      background: compareLayout === 'split' ? '#0F172A' : 'transparent',
                                      color: compareLayout === 'split' ? '#FFFFFF' : '#475569',
                                    }}
                                  >
                                    Chia đôi 2 ảnh
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => setCompareLayout('slider')}
                                    style={{
                                      border: 'none',
                                      borderRadius: 4,
                                      padding: '3px 9px',
                                      fontSize: 11,
                                      fontWeight: 700,
                                      cursor: 'pointer',
                                      background: compareLayout === 'slider' ? '#0F172A' : 'transparent',
                                      color: compareLayout === 'slider' ? '#FFFFFF' : '#475569',
                                    }}
                                  >
                                    Thanh kéo so sánh
                                  </button>
                                </div>

                                {snapshotInfo && (
                                  <span
                                    style={{
                                      fontSize: 11,
                                      fontWeight: 700,
                                      padding: '2px 8px',
                                      borderRadius: 999,
                                      background: snapshotInfo.has_live_snapshot ? '#ECFDF5' : '#FFFBEB',
                                      color: snapshotInfo.has_live_snapshot ? '#047857' : '#B45309',
                                      border: `1px solid ${snapshotInfo.has_live_snapshot ? '#A7F3D0' : '#FDE68A'}`,
                                    }}
                                  >
                                    {snapshotInfo.has_live_snapshot
                                      ? `● Quét lúc ${
                                          snapshotInfo.captured_at
                                            ? new Date(snapshotInfo.captured_at).toLocaleTimeString('vi-VN')
                                            : 'gần nhất'
                                        }`
                                      : '● Chưa có ảnh quét mới — bấm Quét lại AI'}
                                  </span>
                                )}
                              </div>

                              <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexShrink: 0 }}>
                                <button
                                  type="button"
                                  className="soc-btn"
                                  disabled={scanningNow || busyAction}
                                  onClick={handleScanRoomNow}
                                  style={{
                                    fontSize: 11,
                                    padding: '4px 10px',
                                    background: '#EFF6FF',
                                    borderColor: '#93C5FD',
                                    color: '#1D4ED8',
                                    fontWeight: 700,
                                  }}
                                >
                                  {scanningNow ? 'Đang quét AI...' : 'Quét lại AI'}
                                </button>
                                <button
                                  type="button"
                                  className="soc-btn"
                                  disabled={!emptyRoomSnapshotUrl || snapshotImgError}
                                  onClick={() => setLightboxOpen(true)}
                                  style={{ fontSize: 11, padding: '4px 10px', fontWeight: 700 }}
                                >
                                  Phóng to
                                </button>
                              </div>
                            </div>

                            {/* 3 trạng thái: Đang tải / Lỗi / Hiển thị ảnh Ghế trống vs Vi phạm */}
                            {snapshotLoading && !snapshotInfo ? (
                              <div
                                style={{
                                  textAlign: 'center',
                                  padding: '42px 16px',
                                  color: '#64748B',
                                  fontSize: 12.5,
                                  background: '#FFFFFF',
                                  borderRadius: 8,
                                  border: '1px dashed #CBD5E1',
                                }}
                              >
                                Đang tải hình ảnh ghế trống và hình ảnh vi phạm từ máy chủ...
                              </div>
                            ) : snapshotError || snapshotImgError ? (
                              <div
                                style={{
                                  textAlign: 'center',
                                  padding: '28px 16px',
                                  background: '#FEF2F2',
                                  border: '1px solid #FECACA',
                                  borderRadius: 8,
                                  color: '#991B1B',
                                  display: 'flex',
                                  flexDirection: 'column',
                                  alignItems: 'center',
                                  gap: 8,
                                }}
                              >
                                <div style={{ fontSize: 13, fontWeight: 700 }}>
                                  {snapshotError || 'Không thể tải ảnh chụp camera từ máy chủ.'}
                                </div>
                                <button
                                  type="button"
                                  className="soc-btn"
                                  onClick={() => {
                                    setSnapshotImgError(false);
                                    setSnapshotRefreshSeq(s => s + 1);
                                  }}
                                >
                                  Thử tải lại ảnh
                                </button>
                              </div>
                            ) : compareLayout === 'split' ? (
                              /* CHẾ ĐỘ 1: CHIA ĐÔI 2 ẢNH NGANG CỐ ĐỊNH (TRÁI: GHẾ TRỐNG | PHẢI: VI PHẠM ĐÃ QUÉT) */
                              <div
                                style={{
                                  display: 'grid',
                                  gridTemplateColumns: 'repeat(2, minmax(0, 1fr))',
                                  gap: 10,
                                }}
                              >
                                {/* ẢNH TRÁI: PHÒNG GHẾ TRỐNG */}
                                <div
                                  style={{
                                    background: '#0F172A',
                                    borderRadius: 8,
                                    overflow: 'hidden',
                                    border: '1px solid #CBD5E1',
                                    display: 'flex',
                                    flexDirection: 'column',
                                  }}
                                >
                                  <div
                                    style={{
                                      padding: '6px 10px',
                                      background: '#1E293B',
                                      color: '#E2E8F0',
                                      fontSize: 11,
                                      fontWeight: 800,
                                      display: 'flex',
                                      justifyContent: 'space-between',
                                      alignItems: 'center',
                                      letterSpacing: '0.3px',
                                    }}
                                  >
                                    <span>HÌNH ẢNH GHẾ TRỐNG</span>
                                    <span style={{ fontSize: 10.5, fontWeight: 600, color: '#94A3B8' }}>
                                      Đối chiếu phòng trống
                                    </span>
                                  </div>
                                  <div style={{ position: 'relative', width: '100%', aspectRatio: '16 / 9', background: '#020617' }}>
                                    <img
                                      src={emptyRoomSnapshotUrl}
                                      alt={`Ảnh phòng ghế trống đối chiếu - ${getRoomName(selectedGroup.room_id)}`}
                                      onError={() => setSnapshotImgError(true)}
                                      style={{ width: '100%', height: '100%', objectFit: 'contain', display: 'block' }}
                                    />
                                  </div>
                                </div>

                                {/* ẢNH PHẢI: HÌNH ẢNH VI PHẠM (ĐÃ QUÉT AI - Ô ĐỎ + SỐ GHẾ + CLICK XỬ LÝ) */}
                                <div
                                  style={{
                                    background: '#0F172A',
                                    borderRadius: 8,
                                    overflow: 'hidden',
                                    border: '2px solid #DC2626',
                                    display: 'flex',
                                    flexDirection: 'column',
                                  }}
                                >
                                  <div
                                    style={{
                                      padding: '6px 10px',
                                      background: '#991B1B',
                                      color: '#FFFFFF',
                                      fontSize: 11,
                                      fontWeight: 800,
                                      display: 'flex',
                                      justifyContent: 'space-between',
                                      alignItems: 'center',
                                      letterSpacing: '0.3px',
                                    }}
                                  >
                                    <span>HÌNH ẢNH VI PHẠM (ĐÃ QUÉT)</span>
                                    <span style={{ fontSize: 10.5, fontWeight: 700, color: '#FECACA' }}>
                                      {selectedViolationSeats.length} ô đỏ vi phạm
                                    </span>
                                  </div>
                                  <div style={{ position: 'relative', width: '100%', aspectRatio: '16 / 9', background: '#020617' }}>
                                    <img
                                      src={annotatedSnapshotUrl}
                                      alt={`Ảnh hành khách vi phạm đã quét AI khoanh đỏ kèm mã ghế - ${getRoomName(selectedGroup.room_id)}`}
                                      onError={() => setSnapshotImgError(true)}
                                      style={{ width: '100%', height: '100%', objectFit: 'contain', display: 'block' }}
                                    />
                                    {/* Lớp vùng bấm tương tác đồng bộ với từng ghế vi phạm trên ảnh */}
                                    {interactiveRegions.map(reg => {
                                      const sid = normSeat(reg.seat_id);
                                      const isFocused = focusedSeat && normSeat(focusedSeat) === sid;
                                      return (
                                        <button
                                          key={`${reg.status}_${sid}`}
                                          type="button"
                                          title={`Ghế ${sid} (${reg.status === 'violation' ? 'Vi phạm' : 'Vắng mặt'}) — Bấm để chọn xử lý`}
                                          onClick={() => setFocusedSeat(prev => (prev && normSeat(prev) === sid ? null : sid))}
                                          style={{
                                            position: 'absolute',
                                            left: `${reg.x_pct}%`,
                                            top: `${reg.y_pct}%`,
                                            width: `${reg.w_pct}%`,
                                            height: `${reg.h_pct}%`,
                                            background: isFocused ? 'rgba(250, 204, 21, 0.26)' : 'transparent',
                                            border: isFocused ? '2.5px solid #FACC15' : '1px solid transparent',
                                            borderRadius: 3,
                                            boxShadow: isFocused ? '0 0 0 2px #0F172A, 0 0 12px rgba(250,204,21,0.9)' : 'none',
                                            cursor: 'pointer',
                                            padding: 0,
                                          }}
                                        />
                                      );
                                    })}
                                  </div>
                                </div>
                              </div>
                            ) : (
                              /* CHẾ ĐỘ 2: THANH KÉO SO SÁNH GHẾ TRỐNG / VI PHẠM */
                              <div
                                style={{
                                  position: 'relative',
                                  width: '100%',
                                  aspectRatio: '16 / 9',
                                  background: '#020617',
                                  borderRadius: 8,
                                  overflow: 'hidden',
                                  border: '1.5px solid #CBD5E1',
                                  userSelect: 'none',
                                }}
                              >
                                <img
                                  src={annotatedSnapshotUrl}
                                  alt="Hình ảnh vi phạm đã quét AI"
                                  onError={() => setSnapshotImgError(true)}
                                  style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', objectFit: 'contain' }}
                                />
                                <img
                                  src={emptyRoomSnapshotUrl}
                                  alt="Hình ảnh ghế trống đối chiếu"
                                  onError={() => setSnapshotImgError(true)}
                                  style={{
                                    position: 'absolute',
                                    inset: 0,
                                    width: '100%',
                                    height: '100%',
                                    objectFit: 'contain',
                                    clipPath: `inset(0 ${100 - sliderPos}% 0 0)`,
                                  }}
                                />
                                <span
                                  style={{
                                    position: 'absolute',
                                    top: 8,
                                    left: 10,
                                    background: 'rgba(15, 23, 42, 0.84)',
                                    color: '#FFFFFF',
                                    fontSize: 11,
                                    fontWeight: 800,
                                    padding: '3px 9px',
                                    borderRadius: 5,
                                    pointerEvents: 'none',
                                  }}
                                >
                                  GHẾ TRỐNG
                                </span>
                                <span
                                  style={{
                                    position: 'absolute',
                                    top: 8,
                                    right: 10,
                                    background: 'rgba(185, 28, 28, 0.92)',
                                    color: '#FFFFFF',
                                    fontSize: 11,
                                    fontWeight: 800,
                                    padding: '3px 9px',
                                    borderRadius: 5,
                                    pointerEvents: 'none',
                                  }}
                                >
                                  VI PHẠM ({selectedViolationSeats.length} ghế)
                                </span>
                                <div
                                  style={{
                                    position: 'absolute',
                                    top: 0,
                                    bottom: 0,
                                    left: `${sliderPos}%`,
                                    width: 2,
                                    background: '#FFFFFF',
                                    boxShadow: '0 0 8px rgba(0,0,0,0.8)',
                                    pointerEvents: 'none',
                                  }}
                                >
                                  <div
                                    style={{
                                      position: 'absolute',
                                      top: '50%',
                                      left: '50%',
                                      transform: 'translate(-50%, -50%)',
                                      width: 28,
                                      height: 28,
                                      borderRadius: '50%',
                                      background: '#FFFFFF',
                                      color: '#0F172A',
                                      fontSize: 11,
                                      fontWeight: 900,
                                      display: 'flex',
                                      alignItems: 'center',
                                      justifyContent: 'center',
                                      boxShadow: '0 2px 10px rgba(0,0,0,0.45)',
                                    }}
                                  >
                                    ◀▶
                                  </div>
                                </div>
                                <input
                                  type="range"
                                  min={0}
                                  max={100}
                                  value={sliderPos}
                                  aria-label="Kéo để so sánh hình ảnh ghế trống và hình ảnh vi phạm"
                                  onChange={e => setSliderPos(Number(e.target.value))}
                                  style={{
                                    position: 'absolute',
                                    inset: 0,
                                    width: '100%',
                                    height: '100%',
                                    opacity: 0,
                                    cursor: 'ew-resize',
                                    margin: 0,
                                  }}
                                />
                              </div>
                            )}

                            {/* Chú thích màu sắc kèm ký hiệu */}
                            <div
                              style={{
                                display: 'flex',
                                justifyContent: 'center',
                                gap: 14,
                                flexWrap: 'wrap',
                                fontSize: 11,
                                color: '#475569',
                                paddingTop: 4,
                                borderTop: '1px solid #E2E8F0',
                              }}
                            >
                              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                                <span style={{ width: 14, height: 14, borderRadius: 3, background: '#DC2626', color: '#FFFFFF', fontSize: 9.5, fontWeight: 900, display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}>!</span>
                                Ô đỏ + Số ghế: Hành khách vi phạm ({selectedViolationSeats.length})
                              </span>
                              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                                <span style={{ width: 14, height: 14, borderRadius: 3, background: '#EA580C', color: '#FFFFFF', fontSize: 9.5, fontWeight: 900, display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}>?</span>
                                Khung cam: Có vé nhưng trống ({selectedMissingSeats.length})
                              </span>
                              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                                <span style={{ width: 14, height: 14, borderRadius: 3, background: '#16A34A', color: '#FFFFFF', fontSize: 9.5, fontWeight: 900, display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}>✓</span>
                                Khung xanh: Khách có vé hợp lệ
                              </span>
                            </div>
                          </>
                        ) : (
                          <>
                            <div style={{ fontSize: 11.5, color: '#64748B' }}>
                              Sơ đồ lưới ghế 2D theo góc nhìn Camera CCTV — bấm vào ô màu đỏ hoặc cam để xử lý nhanh từng ghế.
                            </div>

                            {/* Seat Grid (Góc Camera CCTV) */}
                            <div style={{ overflowX: 'auto', padding: '4px 0' }}>
                              {seatGridRows.rows.length === 0 ? (
                                <div style={{ textAlign: 'center', padding: 24, color: '#64748B', fontSize: 12.5 }}>
                                  Đang tải sơ đồ ghế của {getRoomName(selectedGroup.room_id)}...
                                </div>
                              ) : (
                                <div
                                  style={{
                                    display: 'flex',
                                    flexDirection: 'column',
                                    gap: 4,
                                    alignItems: 'center',
                                    minWidth: 'fit-content',
                                  }}
                                >
                                  {seatGridRows.rows.map(row => (
                                    <div key={row.label} style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                                      <span
                                        className="mono"
                                        style={{ width: 16, fontSize: 10.5, fontWeight: 800, color: '#64748B', textAlign: 'center' }}
                                      >
                                        {row.label}
                                      </span>
                                      {row.cells.map((cell, idx) => {
                                        if (!cell) {
                                          return <span key={idx} style={{ width: 26, height: 24, display: 'inline-block' }} />;
                                        }
                                        const sid = normSeat(cell.seat_id);
                                        const isViol = violationSet.has(sid);
                                        const isMiss = missingSet.has(sid);
                                        const isBooked = Boolean(cell.is_occupied);
                                        const isFocused = focusedSeat && normSeat(focusedSeat) === sid;

                                        let bg = '#FFFFFF';
                                        let border = '#CBD5E1';
                                        let color = '#64748B';
                                        let shadow = 'none';
                                        if (isViol) {
                                          bg = '#DC2626';
                                          border = isFocused ? '#0F172A' : '#991B1B';
                                          color = '#FFFFFF';
                                          shadow = isFocused ? '0 0 0 2.5px #0F172A' : '0 2px 6px rgba(220,38,38,0.35)';
                                        } else if (isMiss) {
                                          bg = '#EA580C';
                                          border = isFocused ? '#0F172A' : '#C2410C';
                                          color = '#FFFFFF';
                                          shadow = isFocused ? '0 0 0 2.5px #0F172A' : 'none';
                                        } else if (isBooked) {
                                          bg = '#DCFCE7';
                                          border = '#86EFAC';
                                          color = '#166534';
                                        } else if (cell.seat_tier === 'VIP') {
                                          bg = '#FFFBEB';
                                          border = '#FDE68A';
                                          color = '#92400E';
                                        }

                                        return (
                                          <button
                                            key={sid}
                                            type="button"
                                            title={`${sid} (${cell.seat_tier})${isViol ? ' — VI PHẠM' : isMiss ? ' — VẮNG MẶT' : isBooked ? ' — Đã soát vé' : ''}`}
                                            onClick={() => {
                                              if (isViol || isMiss) {
                                                setFocusedSeat(prev => (prev === sid ? null : sid));
                                              }
                                            }}
                                            style={{
                                              width: 26,
                                              height: 24,
                                              borderRadius: 5,
                                              border: `1.5px solid ${border}`,
                                              background: bg,
                                              color,
                                              fontSize: 9.5,
                                              fontWeight: isViol || isMiss ? 800 : 600,
                                              cursor: isViol || isMiss ? 'pointer' : 'default',
                                              boxShadow: shadow,
                                              padding: 0,
                                              display: 'inline-flex',
                                              alignItems: 'center',
                                              justifyContent: 'center',
                                              transition: 'transform 0.1s',
                                            }}
                                          >
                                            {sid.replace(/^[A-Z]+/, '')}
                                          </button>
                                        );
                                      })}
                                      <span
                                        className="mono"
                                        style={{ width: 16, fontSize: 10.5, fontWeight: 800, color: '#64748B', textAlign: 'center' }}
                                      >
                                        {row.label}
                                      </span>
                                    </div>
                                  ))}
                                </div>
                              )}
                            </div>

                            {/* Screen bar bottom (camera view) */}
                            <div
                              style={{
                                width: '78%',
                                margin: '4px auto 2px auto',
                                textAlign: 'center',
                                fontSize: 10,
                                fontWeight: 800,
                                letterSpacing: 1.5,
                                color: '#1D4ED8',
                                padding: '4px 0',
                                borderBottom: '3px solid #3B82F6',
                                borderRadius: '0 0 50% 50% / 0 0 10px 10px',
                                background: 'linear-gradient(0deg, rgba(59,130,246,0.14), transparent)',
                              }}
                            >
                              MÀN HÌNH CHIẾU / VỊ TRÍ CAMERA (HÀNG A GẦN NHẤT)
                            </div>

                            {/* Legend */}
                            <div
                              style={{
                                display: 'flex',
                                justifyContent: 'center',
                                gap: 14,
                                flexWrap: 'wrap',
                                fontSize: 11,
                                color: '#475569',
                                paddingTop: 4,
                                borderTop: '1px solid #E2E8F0',
                              }}
                            >
                              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                                <span style={{ width: 13, height: 13, borderRadius: 3, background: '#DC2626', color: '#FFFFFF', fontSize: 9, fontWeight: 900, display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}>!</span>
                                Vi phạm ({selectedViolationSeats.length})
                              </span>
                              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                                <span style={{ width: 13, height: 13, borderRadius: 3, background: '#EA580C', color: '#FFFFFF', fontSize: 9, fontWeight: 900, display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}>?</span>
                                Vắng mặt ({selectedMissingSeats.length})
                              </span>
                              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                                <span style={{ width: 13, height: 13, borderRadius: 3, background: '#DCFCE7', border: '1px solid #86EFAC', color: '#166534', fontSize: 9, fontWeight: 900, display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}>✓</span>
                                Vé hợp lệ
                              </span>
                              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                                <span style={{ width: 13, height: 13, borderRadius: 3, background: '#FFFFFF', border: '1px solid #CBD5E1', display: 'inline-block' }} />
                                Ghế trống
                              </span>
                            </div>
                          </>
                        )}

                        {/* Quick single-seat action bar when a red/amber seat is clicked */}
                        {focusedAlert && (
                          <div
                            style={{
                              marginTop: 4,
                              padding: '10px 12px',
                              borderRadius: 8,
                              background: '#FFFFFF',
                              border: `1.5px solid ${focusedAlert.alert_type === 'missing_guest' ? '#D97706' : '#DC2626'}`,
                              display: 'flex',
                              justifyContent: 'space-between',
                              alignItems: 'center',
                              flexWrap: 'wrap',
                              gap: 8,
                            }}
                          >
                            <div>
                              <div style={{ fontSize: 13, fontWeight: 800, color: '#0F172A' }}>
                                Ghế <span className="mono" style={{ color: focusedAlert.alert_type === 'missing_guest' ? '#92400E' : '#DC2626' }}>{focusedAlert.seat_id}</span>
                                {focusedAlert.seat_tier && (
                                  <span style={{ fontSize: 11, color: '#64748B', marginLeft: 6 }}>
                                    (Hạng {focusedAlert.seat_tier})
                                  </span>
                                )}
                              </div>
                              <div style={{ fontSize: 12, color: '#475569' }}>
                                {formatAlertTypeLabel(focusedAlert.alert_type)}
                              </div>
                            </div>
                            <div style={{ display: 'flex', gap: 6 }}>
                              <button
                                className="soc-btn"
                                disabled={busyAction}
                                onClick={() => handleResolveSingleSeat(focusedAlert, 'violation_handled')}
                                style={{ background: '#DC2626', borderColor: '#DC2626', color: '#FFFFFF', fontSize: 12, padding: '5px 10px' }}
                              >
                                Xử lý ghế {focusedAlert.seat_id}
                              </button>
                              <button
                                className="soc-btn"
                                disabled={busyAction}
                                onClick={() => handleResolveSingleSeat(focusedAlert, 'ticket_verified')}
                                style={{ background: '#ECFDF5', borderColor: '#6EE7B7', color: '#047857', fontSize: 12, padding: '5px 10px' }}
                              >
                                Khách có vé
                              </button>
                            </div>
                          </div>
                        )}
                      </div>
                    </div>

                    {/* RIGHT SUMMARY: ROW-GROUPED SEAT CHIPS (FAST 2-SECOND SCAN!) */}
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                      {selectedGroup.phone_usage_seats?.length > 0 && (
                        <div style={{ display: 'grid', gap: 8, padding: '12px', border: '1px solid #DDD6FE', borderRadius: 8, background: '#F5F3FF', color: '#5B21B6', fontSize: 12 }}>
                          <strong>Nghi dùng điện thoại</strong>
                          <span>{snapshotInfo?.seat_regions?.some(region => region.status === 'phone_usage')
                            ? 'Đối chiếu các ghế khoanh tím trên ảnh camera.'
                            : 'Kiểm tra ảnh nguồn của lượt quét hoặc quan sát tại ghế.'}</span>
                          {selectedGroupAlerts.filter(a => a.alert_type === 'suspected_phone_usage').map(a => (
                            <div key={a.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                              <strong>Ghế {a.seat_id}</strong>
                              <button type="button" className="soc-btn" disabled={busyAction} onClick={() => handleResolveSingleSeat(a, 'violation_handled')}>
                                Đã kiểm tra
                              </button>
                            </div>
                          ))}
                        </div>
                      )}
                      {/* Violating seats grouped by row */}
                      <div
                        style={{
                          border: '1px solid #FECACA',
                          borderRadius: 10,
                          background: '#FFFFFF',
                          overflow: 'hidden',
                        }}
                      >
                        <div
                          style={{
                            padding: '8px 12px',
                            background: '#FEF2F2',
                            borderBottom: '1px solid #FECACA',
                            fontSize: 12,
                            fontWeight: 800,
                            color: '#991B1B',
                            display: 'flex',
                            justifyContent: 'space-between',
                          }}
                        >
                          <span>DANH SÁCH GHẾ VI PHẠM THEO HÀNG</span>
                          <span>{selectedViolationSeats.length} ghế</span>
                        </div>
                        <div style={{ padding: '10px 12px', display: 'flex', flexDirection: 'column', gap: 8 }}>
                          {selectedViolationSeats.length === 0 ? (
                            <div style={{ fontSize: 12, color: '#64748B' }}>Không có ghế vi phạm.</div>
                          ) : (
                            groupSeatsByRow(selectedViolationSeats).map(([rowLbl, seats]) => (
                              <div key={rowLbl} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                                <span
                                  style={{
                                    width: 54,
                                    flexShrink: 0,
                                    fontSize: 11.5,
                                    fontWeight: 800,
                                    color: '#475569',
                                  }}
                                >
                                  Hàng {rowLbl}
                                </span>
                                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5 }}>
                                  {seats.map(s => {
                                    const active = focusedSeat && normSeat(focusedSeat) === normSeat(s);
                                    return (
                                      <button
                                        key={s}
                                        type="button"
                                        onClick={() => setFocusedSeat(prev => (prev === s ? null : s))}
                                        className="mono"
                                        style={{
                                          padding: '3px 8px',
                                          borderRadius: 6,
                                          fontSize: 12,
                                          fontWeight: 800,
                                          cursor: 'pointer',
                                          border: active ? '1.5px solid #0F172A' : '1px solid #FCA5A5',
                                          background: active ? '#DC2626' : '#FEE2E2',
                                          color: active ? '#FFFFFF' : '#991B1B',
                                        }}
                                      >
                                        {s}
                                      </button>
                                    );
                                  })}
                                </div>
                              </div>
                            ))
                          )}
                        </div>
                      </div>

                      {/* Missing guests (if any) */}
                      {selectedMissingSeats.length > 0 && (
                        <div
                          style={{
                            border: '1px solid #FDE68A',
                            borderRadius: 10,
                            background: '#FFFFFF',
                            overflow: 'hidden',
                          }}
                        >
                          <div
                            style={{
                              padding: '8px 12px',
                              background: '#FFFBEB',
                              borderBottom: '1px solid #FDE68A',
                              fontSize: 12,
                              fontWeight: 800,
                              color: '#92400E',
                              display: 'flex',
                              justifyContent: 'space-between',
                            }}
                          >
                            <span>GHẾ ĐÃ SOÁT VÉ NHƯNG VẮNG NGƯỜI NGỒI</span>
                            <span>{selectedMissingSeats.length} ghế</span>
                          </div>
                          <div style={{ padding: '10px 12px', display: 'flex', flexWrap: 'wrap', gap: 5 }}>
                            {selectedMissingSeats.map(s => (
                              <button
                                key={s}
                                type="button"
                                onClick={() => setFocusedSeat(prev => (prev === s ? null : s))}
                                className="mono"
                                style={{
                                  padding: '3px 8px',
                                  borderRadius: 6,
                                  fontSize: 12,
                                  fontWeight: 800,
                                  cursor: 'pointer',
                                  border: '1px solid #FCD34D',
                                  background: '#FEF3C7',
                                  color: '#92400E',
                                }}
                              >
                                {s}
                              </button>
                            ))}
                          </div>
                          {selectedGroup.seat_change_suggestion && (
                            <p style={{ margin: '0 12px 10px', color: '#92400E', fontSize: 12, lineHeight: 1.5 }}>
                              <strong>Dự đoán</strong> · {selectedGroup.seat_change_suggestion.from_seat} vắng, khách có thể đã đổi chỗ sang {selectedGroup.seat_change_suggestion.to_seat}.
                            </p>
                          )}
                        </div>
                      )}

                      {/* Optional collapsible raw detail table */}
                      <button
                        type="button"
                        className="soc-btn"
                        style={{ justifyContent: 'center', fontSize: 12 }}
                        onClick={() => setShowRawLiveTable(v => !v)}
                      >
                        <AlertCircle size={14} />
                        {showRawLiveTable
                          ? 'Ẩn danh sách bản ghi chi tiết'
                          : `Xem chi tiết từng bản ghi (${selectedGroupAlerts.length} dòng)`}
                      </button>
                    </div>
                  </div>

                  {/* OPTIONAL COLLAPSIBLE RAW AUDIT LIST */}
                  {showRawLiveTable && (
                    <div style={{ borderTop: '1px solid #E2E8F0', maxHeight: 280, overflowY: 'auto' }}>
                      <table className="soc-table">
                        <thead>
                          <tr>
                            <th>Thời gian</th>
                            <th>Ghế</th>
                            <th>Loại cảnh báo</th>
                            <th className="align-right">Xử lý lẻ</th>
                          </tr>
                        </thead>
                        <tbody>
                          {selectedGroupAlerts.map(a => (
                            <tr key={a.id}>
                              <td className="mono" style={{ fontSize: 12 }}>
                                {a.timestamp ? new Date(a.timestamp).toLocaleTimeString('vi-VN') : '--'}
                              </td>
                              <td className="mono font-bold">{a.seat_id || 'Toàn phòng'}</td>
                              <td>{formatAlertTypeLabel(a.alert_type)}</td>
                              <td className="align-right">
                                <button
                                  className="soc-btn"
                                  style={{ padding: '3px 9px', fontSize: 11.5 }}
                                  disabled={busyAction}
                                  onClick={() => handleResolveSingleSeat(a, 'violation_handled')}
                                >
                                  Xử lý
                                </button>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </>
      )}

      {/* ===================================================================== */}
      {/* TAB 2: GROUPED HISTORY (GOM THEO PHIÊN CHIẾU, KHÔNG CÒN DÀN TRẢI)      */}
      {/* ===================================================================== */}
      {activeTab === 'history' && (
        <div className="soc-panel" style={{ overflow: 'visible' }}>
          {/* Compact 1-row filter bar */}
          <div
            style={{
              padding: '10px 14px',
              background: '#F8FAFC',
              borderBottom: '1px solid #CBD5E1',
              display: 'flex',
              alignItems: 'center',
              gap: 10,
              flexWrap: 'wrap',
            }}
          >
            <select
              value={filterRoom}
              onChange={e => setFilterRoom(e.target.value)}
              className="soc-input"
              style={{ fontSize: 12.5 }}
            >
              <option value="ALL">Tất cả phòng</option>
              {Object.entries(roomNameMap).map(([id, name]) => (
                <option key={id} value={id}>{name}</option>
              ))}
            </select>

            <select
              value={filterType}
              onChange={e => setFilterType(e.target.value)}
              className="soc-input"
              style={{ fontSize: 12.5 }}
            >
              <option value="ALL">Tất cả loại</option>
              <option value="illegal_occupant">Ngồi không vé / Sai ghế</option>
              <option value="missing_guest">Vắng mặt</option>
              <option value="duplicate_scan">Quét trùng đa thiết bị</option>
              <option value="forged_ticket">Vé giả chữ ký số</option>
              <option value="over_capacity">Vượt ngưỡng tải</option>
              <option value="suspected_phone_usage">Nghi dùng điện thoại</option>
            </select>

            <select
              value={filterStatus}
              onChange={e => setFilterStatus(e.target.value)}
              className="soc-input"
              style={{ fontSize: 12.5 }}
            >
              <option value="ALL">Tất cả trạng thái</option>
              <option value="active">Chờ xử lý</option>
              <option value="resolved">Đã xử lý</option>
            </select>

            <div style={{ position: 'relative', flex: '1 1 180px', maxWidth: 260 }}>
              <span style={{ position: 'absolute', left: 9, top: '50%', transform: 'translateY(-50%)', color: '#64748B' }}>
                <Search size={14} />
              </span>
              <input
                type="text"
                className="soc-input"
                placeholder="Tìm mã ghế, suất, phòng..."
                value={searchQuery}
                onChange={e => {
                  setSearchQuery(e.target.value);
                  setHistoryPage(1);
                }}
                style={{ width: '100%', paddingLeft: 28, fontSize: 12.5 }}
              />
            </div>

            <div style={{ marginLeft: 'auto', fontSize: 12, color: '#64748B', fontWeight: 600 }}>
              Hiển thị {pagedHistorySessions.length} / {historySessions.length} phiên
            </div>
          </div>

          {/* Grouped session list */}
          <div style={{ padding: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
            {pagedHistorySessions.length === 0 ? (
              <div style={{ textAlign: 'center', padding: 36, color: '#64748B', fontSize: 13 }}>
                Không có phiên cảnh báo nào khớp bộ lọc.
              </div>
            ) : (
              pagedHistorySessions.map(sess => {
                const isOpen = expandedHistoryKey === sess.key;
                const previewViol = sess.violationSeats.slice(0, 12);
                const extraViol = Math.max(0, sess.violationSeats.length - previewViol.length);
                return (
                  <div
                    key={sess.key}
                    style={{
                      border: `1px solid ${sess.resolved ? '#E2E8F0' : '#FECACA'}`,
                      borderRadius: 8,
                      background: sess.resolved ? '#FFFFFF' : '#FEF2F2',
                      overflow: 'hidden',
                    }}
                  >
                    <div
                      style={{
                        padding: '10px 14px',
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        gap: 12,
                        flexWrap: 'wrap',
                      }}
                    >
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 5, flex: 1, minWidth: 240 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                          <span style={{ fontWeight: 800, fontSize: 13.5, color: '#0F172A' }}>
                            {getRoomName(sess.room_id)}
                          </span>
                          <span className="mono" style={{ fontSize: 12, color: '#475569', fontWeight: 600 }}>
                            Suất {formatShowTime(sess.show_id)}
                          </span>
                          <span style={{ fontSize: 11.5, color: '#64748B' }}>
                            ({sess.latest_ts ? new Date(sess.latest_ts).toLocaleString('vi-VN') : '--'})
                          </span>
                          {sess.violationSeats.length > 0 && (
                            <span
                              style={{
                                fontSize: 11,
                                fontWeight: 700,
                                padding: '2px 7px',
                                borderRadius: 999,
                                background: '#FEE2E2',
                                color: '#B91C1C',
                              }}
                            >
                              {sess.violationSeats.length} ghế vi phạm
                            </span>
                          )}
                          {sess.missingSeats.length > 0 && (
                            <span
                              style={{
                                fontSize: 11,
                                fontWeight: 700,
                                padding: '2px 7px',
                                borderRadius: 999,
                                background: '#FEF3C7',
                                color: '#B45309',
                              }}
                            >
                              {sess.missingSeats.length} ghế vắng
                            </span>
                          )}
                          {sess.phoneSeats.length > 0 && (
                            <span style={{ color: '#6D28D9', fontSize: 11, fontWeight: 700 }}>
                              Nghi dùng điện thoại · {sess.phoneSeats.join(', ')}
                            </span>
                          )}
                          {sess.overCapacity && (
                            <span
                              style={{
                                fontSize: 10.5,
                                fontWeight: 700,
                                padding: '2px 7px',
                                borderRadius: 999,
                                background: '#DBEAFE',
                                color: '#1E40AF',
                              }}
                            >
                              Vượt ngưỡng
                            </span>
                          )}
                        </div>

                        {/* Compact seat chips */}
                        {(previewViol.length > 0 || sess.missingSeats.length > 0) && (
                          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                            {previewViol.map(s => (
                              <span
                                key={s}
                                className="mono"
                                style={{
                                  fontSize: 11,
                                  fontWeight: 700,
                                  padding: '1px 6px',
                                  borderRadius: 4,
                                  background: sess.resolved ? '#F1F5F9' : '#FEE2E2',
                                  color: sess.resolved ? '#334155' : '#991B1B',
                                  border: '1px solid #E2E8F0',
                                }}
                              >
                                {s}
                              </span>
                            ))}
                            {extraViol > 0 && (
                              <span style={{ fontSize: 11, color: '#64748B', fontWeight: 700, alignSelf: 'center' }}>
                                +{extraViol} ghế khác
                              </span>
                            )}
                            {sess.missingSeats.slice(0, 6).map(s => (
                              <span
                                key={`m_${s}`}
                                className="mono"
                                style={{
                                  fontSize: 11,
                                  fontWeight: 700,
                                  padding: '1px 6px',
                                  borderRadius: 4,
                                  background: '#FEF3C7',
                                  color: '#92400E',
                                }}
                              >
                                {s} (vắng)
                              </span>
                            ))}
                          </div>
                        )}
                      </div>

                      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                        <span
                          style={{
                            fontSize: 11.5,
                            fontWeight: 700,
                            color: sess.resolved ? '#059669' : '#D97706',
                          }}
                        >
                          {sess.resolved ? formatResolutionLabel(sess.resolution) : 'Chờ xử lý'}
                        </span>
                        {!sess.resolved && (
                          <button
                            className="soc-btn primary"
                            style={{ fontSize: 11.5, padding: '5px 10px' }}
                            disabled={busyAction}
                            onClick={() => handleResolveEntireRoom(sess.room_id, sess.show_id, 'violation_handled')}
                          >
                            Xử lý phòng
                          </button>
                        )}
                        <button
                          className="soc-btn"
                          style={{ fontSize: 11.5, padding: '5px 10px' }}
                          onClick={() => setExpandedHistoryKey(isOpen ? null : sess.key)}
                        >
                          {isOpen ? 'Thu gọn' : 'Chi tiết'}
                        </button>
                      </div>
                    </div>

                    {isOpen && (
                      <div style={{ borderTop: '1px solid #E2E8F0', background: '#FFFFFF', padding: '10px 14px' }}>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                          {groupSeatsByRow(sess.violationSeats).map(([rowLbl, seats]) => (
                            <div key={rowLbl} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                              <span style={{ width: 54, fontSize: 11.5, fontWeight: 700, color: '#64748B' }}>
                                Hàng {rowLbl}:
                              </span>
                              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                                {seats.map(s => (
                                  <span
                                    key={s}
                                    className="mono"
                                    style={{
                                      fontSize: 11.5,
                                      fontWeight: 700,
                                      padding: '2px 7px',
                                      borderRadius: 4,
                                      background: '#FEE2E2',
                                      color: '#991B1B',
                                    }}
                                  >
                                    {s}
                                  </span>
                                ))}
                              </div>
                            </div>
                          ))}
                          {sess.overCapacity && (
                            <div style={{ fontSize: 12, color: '#1E40AF', marginTop: 4 }}>
                              • Ghi nhận thêm 1 cờ tổng hợp <strong>Vượt ngưỡng tải</strong> cho phiên này (không tính vào số ghế).
                            </div>
                          )}
                        </div>
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>

          {/* Pagination */}
          {totalHistoryPages > 1 && (
            <div
              style={{
                padding: '10px 14px',
                borderTop: '1px solid #E2E8F0',
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                fontSize: 12.5,
              }}
            >
              <button
                className="soc-btn"
                disabled={historyPage <= 1}
                onClick={() => setHistoryPage(p => Math.max(1, p - 1))}
              >
                ← Trang trước
              </button>
              <span style={{ color: '#475569', fontWeight: 600 }}>
                Trang {historyPage} / {totalHistoryPages}
              </span>
              <button
                className="soc-btn"
                disabled={historyPage >= totalHistoryPages}
                onClick={() => setHistoryPage(p => Math.min(totalHistoryPages, p + 1))}
              >
                Trang sau →
              </button>
            </div>
          )}
        </div>
      )}

      {/* LIGHTBOX PHÓNG TO SO SÁNH ẢNH TRƯỚC / SAU QUÉT AI */}
      {lightboxOpen && selectedGroup && (
        <div
          onClick={() => setLightboxOpen(false)}
          style={{
            position: 'fixed',
            inset: 0,
            zIndex: 9999,
            background: 'rgba(2, 6, 23, 0.84)',
            backdropFilter: 'blur(4px)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: 18,
          }}
        >
          <div
            onClick={e => e.stopPropagation()}
            style={{
              width: '96vw',
              maxWidth: 1440,
              maxHeight: '94vh',
              background: '#0F172A',
              borderRadius: 12,
              border: '1px solid #334155',
              overflow: 'hidden',
              display: 'flex',
              flexDirection: 'column',
              boxShadow: '0 25px 50px rgba(0, 0, 0, 0.5)',
            }}
          >
            <div
              style={{
                padding: '10px 16px',
                background: '#1E293B',
                borderBottom: '1px solid #334155',
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                flexWrap: 'wrap',
                gap: 10,
              }}
            >
              <div style={{ color: '#FFFFFF', fontWeight: 800, fontSize: 14 }}>
                SO SÁNH HÌNH ẢNH CAMERA: {getRoomName(selectedGroup.room_id)} · Suất {formatShowTime(selectedGroup.show_id)} ({selectedViolationSeats.length} ghế vi phạm)
              </div>
              <div style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
                <div style={{ display: 'inline-flex', background: '#0F172A', borderRadius: 6, padding: 2 }}>
                  <button
                    type="button"
                    onClick={() => setCompareLayout('split')}
                    style={{
                      border: 'none',
                      borderRadius: 4,
                      padding: '4px 10px',
                      fontSize: 11.5,
                      fontWeight: 700,
                      cursor: 'pointer',
                      background: compareLayout === 'split' ? '#2563EB' : 'transparent',
                      color: '#FFFFFF',
                    }}
                  >
                    Chia đôi 2 ảnh
                  </button>
                  <button
                    type="button"
                    onClick={() => setCompareLayout('slider')}
                    style={{
                      border: 'none',
                      borderRadius: 4,
                      padding: '4px 10px',
                      fontSize: 11.5,
                      fontWeight: 700,
                      cursor: 'pointer',
                      background: compareLayout === 'slider' ? '#2563EB' : 'transparent',
                      color: '#FFFFFF',
                    }}
                  >
                    Thanh kéo so sánh
                  </button>
                </div>
                <button
                  type="button"
                  onClick={() => setLightboxOpen(false)}
                  style={{
                    background: '#334155',
                    border: 'none',
                    color: '#FFFFFF',
                    borderRadius: 6,
                    padding: '5px 12px',
                    fontWeight: 700,
                    cursor: 'pointer',
                  }}
                >
                  Đóng ✕
                </button>
              </div>
            </div>

            <div style={{ padding: 14, overflow: 'auto', flex: 1 }}>
              {compareLayout === 'split' ? (
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 12 }}>
                  <div style={{ border: '1px solid #334155', borderRadius: 8, overflow: 'hidden', background: '#020617' }}>
                    <div style={{ padding: '6px 12px', background: '#1E293B', color: '#E2E8F0', fontSize: 12, fontWeight: 800 }}>
                      HÌNH ẢNH GHẾ TRỐNG — Đối chiếu phòng trống
                    </div>
                    <img src={emptyRoomSnapshotUrl} alt="Hình ảnh ghế trống" style={{ width: '100%', display: 'block', objectFit: 'contain' }} />
                  </div>
                  <div style={{ border: '2px solid #DC2626', borderRadius: 8, overflow: 'hidden', background: '#020617' }}>
                    <div style={{ padding: '6px 12px', background: '#991B1B', color: '#FFFFFF', fontSize: 12, fontWeight: 800 }}>
                      HÌNH ẢNH VI PHẠM (ĐÃ QUÉT) — Ô đỏ + Số ghế
                    </div>
                    <img src={annotatedSnapshotUrl} alt="Hình ảnh vi phạm đã quét" style={{ width: '100%', display: 'block', objectFit: 'contain' }} />
                  </div>
                </div>
              ) : (
                <div
                  style={{
                    position: 'relative',
                    width: '100%',
                    maxWidth: 1180,
                    margin: '0 auto',
                    aspectRatio: '16 / 9',
                    background: '#020617',
                    borderRadius: 8,
                    overflow: 'hidden',
                    border: '1px solid #334155',
                    userSelect: 'none',
                  }}
                >
                  <img
                    src={annotatedSnapshotUrl}
                    alt="Hình ảnh vi phạm đã quét"
                    style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', objectFit: 'contain' }}
                  />
                  <img
                    src={emptyRoomSnapshotUrl}
                    alt="Hình ảnh ghế trống"
                    style={{
                      position: 'absolute',
                      inset: 0,
                      width: '100%',
                      height: '100%',
                      objectFit: 'contain',
                      clipPath: `inset(0 ${100 - sliderPos}% 0 0)`,
                    }}
                  />
                  <span style={{ position: 'absolute', top: 10, left: 12, background: 'rgba(15,23,42,0.88)', color: '#FFFFFF', fontSize: 12, fontWeight: 800, padding: '4px 10px', borderRadius: 5, pointerEvents: 'none' }}>
                    GHẾ TRỐNG
                  </span>
                  <span style={{ position: 'absolute', top: 10, right: 12, background: 'rgba(185,28,28,0.92)', color: '#FFFFFF', fontSize: 12, fontWeight: 800, padding: '4px 10px', borderRadius: 5, pointerEvents: 'none' }}>
                    VI PHẠM ({selectedViolationSeats.length} ghế)
                  </span>
                  <div style={{ position: 'absolute', top: 0, bottom: 0, left: `${sliderPos}%`, width: 2, background: '#FFFFFF', pointerEvents: 'none' }}>
                    <div style={{ position: 'absolute', top: '50%', left: '50%', transform: 'translate(-50%, -50%)', width: 34, height: 34, borderRadius: '50%', background: '#FFFFFF', color: '#0F172A', fontSize: 12, fontWeight: 900, display: 'flex', alignItems: 'center', justifyContent: 'center', boxShadow: '0 2px 10px rgba(0,0,0,0.5)' }}>
                      ◀▶
                    </div>
                  </div>
                  <input
                    type="range"
                    min={0}
                    max={100}
                    value={sliderPos}
                    aria-label="Kéo để so sánh ảnh phóng to trước và sau khi quét AI"
                    onChange={e => setSliderPos(Number(e.target.value))}
                    style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', opacity: 0, cursor: 'ew-resize', margin: 0 }}
                  />
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
