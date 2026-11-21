import { useState, useEffect, useMemo } from 'react';
import { createShowtime, updateShowtime, deleteShowtime, getFreeSlots } from '../../api/cineSightApi';

const FORMAT_OPTIONS = ['2D Phụ đề', '2D Lồng tiếng', '3D Phụ đề', '3D Lồng tiếng', 'IMAX 2D', 'IMAX 3D'];

function timeToMinutes(t = '') {
  if (!t || !t.includes(':')) return 510;
  const [h, m] = t.split(':').map(Number);
  return h * 60 + m;
}

function minutesToTime(total) {
  const norm = ((total % 1440) + 1440) % 1440;
  return `${String(Math.floor(norm / 60)).padStart(2, '0')}:${String(norm % 60).padStart(2, '0')}`;
}

export default function ShowtimeEditorModal({
  mode, // 'create' | 'edit'
  initialShow, // for edit
  initialMovieId,
  initialRoomId,
  initialDate,
  initialStartTime,
  movies,
  rooms,
  onClose,
  onSaved,
  onDeleted,
  onOpenMovieEditor,
  onNavigateToTickets,
  onError,
}) {
  const isEdit = mode === 'edit' && !!initialShow;
  const activeMovies = useMemo(() => (movies || []).filter(m => m.is_active || (isEdit && m.id === initialShow.movie_id)), [movies, isEdit, initialShow]);
  const usableRooms = useMemo(() => (rooms || []).filter(r => r.status !== 'closed' || (isEdit && r.room_id === initialShow.room_id)), [rooms, isEdit, initialShow]);

  const defaultMovie = activeMovies.find(m => m.id === (isEdit ? initialShow.movie_id : initialMovieId)) || activeMovies[0];

  const [form, setForm] = useState({
    movie_id: isEdit ? initialShow.movie_id : (defaultMovie?.id || ''),
    room_id: isEdit ? initialShow.room_id : (initialRoomId || usableRooms[0]?.room_id || 'room1'),
    date: isEdit ? initialShow.date : (initialDate || new Date().toISOString().slice(0, 10)),
    start_time: isEdit ? initialShow.start_time : (initialStartTime || '09:00'),
    duration_minutes: isEdit ? (initialShow.duration_minutes || 110) : (defaultMovie?.effective_runtime || 110),
    format_type: isEdit ? (initialShow.format_type || '2D Phụ đề') : (defaultMovie?.format_type || '2D Phụ đề'),
    reason: isEdit ? (initialShow.edited_reason || 'Điều chỉnh thủ công theo vận hành rạp') : '',
    cascade_shift: false,
    allow_short_gap: false,
  });

  const [freeSlots, setFreeSlots] = useState([]);
  const [loadingSlots, setLoadingSlots] = useState(false);
  const [saving, setSaving] = useState(false);
  const [conflictMsg, setConflictMsg] = useState(null);

  const selectedMovieObj = useMemo(
    () => (movies || []).find(m => Number(m.id) === Number(form.movie_id)),
    [movies, form.movie_id]
  );

  // Tự tải khung giờ trống gợi ý mỗi khi đổi Phòng / Ngày / Thời lượng
  useEffect(() => {
    let mounted = true;
    if (!form.room_id || !form.date) return;
    setLoadingSlots(true);
    getFreeSlots(form.room_id, form.date, Number(form.duration_minutes) || 100, 15, isEdit ? initialShow.id : null)
      .then(slots => {
        if (mounted) setFreeSlots(slots || []);
      })
      .catch(() => {
        if (mounted) setFreeSlots([]);
      })
      .finally(() => {
        if (mounted) setLoadingSlots(false);
      });
    return () => { mounted = false; };
  }, [form.room_id, form.date, form.duration_minutes, isEdit, initialShow]);

  const calculatedEndTime = useMemo(() => {
    return minutesToTime(timeToMinutes(form.start_time) + Number(form.duration_minutes || 0));
  }, [form.start_time, form.duration_minutes]);

  const nudgeStartTime = (deltaMin) => {
    const cur = timeToMinutes(form.start_time);
    const next = Math.max(480, Math.min(1430, cur + deltaMin));
    setForm(prev => ({ ...prev, start_time: minutesToTime(next) }));
    setConflictMsg(null);
  };

  const handleMovieChange = (newMid) => {
    const m = (movies || []).find(item => Number(item.id) === Number(newMid));
    setForm(prev => ({
      ...prev,
      movie_id: Number(newMid),
      duration_minutes: m?.effective_runtime || prev.duration_minutes,
      format_type: m?.format_type || prev.format_type,
    }));
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setSaving(true);
    setConflictMsg(null);
    try {
      const payload = {
        movie_id: Number(form.movie_id),
        room_id: form.room_id,
        date: form.date,
        start_time: form.start_time,
        duration_minutes: Number(form.duration_minutes),
        format_type: form.format_type,
        reason: form.reason,
        cascade_shift: form.cascade_shift,
        allow_short_gap: form.allow_short_gap,
        gap_minutes: 15,
      };
      const res = isEdit
        ? await updateShowtime(initialShow.id, payload)
        : await createShowtime(payload);
      onSaved(res.showtime, res.message, isEdit ? initialShow : null);
    } catch (err) {
      const errMsg = err.response?.data?.error || err.message || 'Lỗi lưu suất chiếu';
      setConflictMsg(errMsg);
      onError(errMsg);
    } finally {
      setSaving(false);
    }
  };

  const handleDuplicate = async () => {
    setSaving(true);
    setConflictMsg(null);
    try {
      const nextSlot = freeSlots[0]?.start_time || minutesToTime(timeToMinutes(form.start_time) + Number(form.duration_minutes) + 15);
      const res = await createShowtime({
        movie_id: Number(form.movie_id),
        room_id: form.room_id,
        date: form.date,
        start_time: nextSlot,
        duration_minutes: Number(form.duration_minutes),
        format_type: form.format_type,
        reason: 'Nhân bản suất chiếu',
        gap_minutes: 15,
      });
      onSaved(res.showtime, `Đã nhân bản suất mới lúc ${res.showtime.start_time} tại ${res.showtime.room_name}.`, null);
    } catch (err) {
      const errMsg = err.response?.data?.error || err.message || 'Không thể nhân bản suất';
      setConflictMsg(errMsg);
      onError(errMsg);
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async () => {
    if (!isEdit) return;
    const hasTickets = (initialShow.sold_tickets_count || 0) > 0;
    const confirmMsg = hasTickets
      ? `Suất chiếu này đã có ${initialShow.sold_tickets_count} vé đã soát! Bạn có chắc muốn chuyển suất sang trạng thái ĐÃ HỦY (cancelled)?`
      : `Bạn có chắc chắn muốn xóa suất "${initialShow.movie_name}" (${initialShow.start_time} tại ${initialShow.room_name}) khỏi CSDL?`;
    if (!window.confirm(confirmMsg)) return;
    setSaving(true);
    try {
      const res = await deleteShowtime(initialShow.id, hasTickets);
      onDeleted(initialShow, res.message);
    } catch (err) {
      const errMsg = err.response?.data?.error || err.message || 'Không thể hủy suất chiếu';
      setConflictMsg(errMsg);
      onError(errMsg);
    } finally {
      setSaving(false);
    }
  };

  const isLockedTickets = isEdit && (initialShow.sold_tickets_count || 0) > 0;

  return (
    <div
      style={{
        position: 'fixed',
        inset: 0,
        background: 'rgba(15, 23, 42, 0.5)',
        backdropFilter: 'blur(3px)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 10050,
        padding: 16,
      }}
      onClick={onClose}
    >
      <div
        style={{
          background: '#FFFFFF',
          borderRadius: 12,
          border: '1px solid #CBD5E1',
          width: 600,
          maxWidth: '98vw',
          maxHeight: '92vh',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
          boxShadow: '0 25px 35px -5px rgba(0,0,0,0.2)',
        }}
        onClick={e => e.stopPropagation()}
      >
        {/* Header */}
        <div style={{ padding: '12px 20px', background: '#F8FAFC', borderBottom: '1px solid #CBD5E1', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <div>
            <div style={{ fontWeight: 800, fontSize: 15, color: '#0F172A' }}>
              {isEdit ? 'ĐIỀU CHỈNH SUẤT CHIẾU (LƯU TRỰC TIẾP SQLITE)' : 'THÊM SUẤT CHIẾU THỦ CÔNG MỚI'}
            </div>
            <div style={{ fontSize: 11.5, color: '#64748B', marginTop: 2 }}>
              {isEdit
                ? `Mã suất: ${initialShow.show_id} • Đã soát: ${initialShow.sold_tickets_count || 0}/${initialShow.room_total_seats || 136} vé`
                : 'Hệ thống tự kiểm tra trùng giờ & khoảng nghỉ dọn phòng 15 phút trước khi lưu'}
            </div>
          </div>
          <button onClick={onClose} style={{ background: 'transparent', border: 'none', fontSize: 18, color: '#64748B', cursor: 'pointer', fontWeight: 700 }}>✕</button>
        </div>

        <form onSubmit={handleSubmit} style={{ padding: '16px 20px', overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 12 }}>
          {isLockedTickets && (
            <div style={{ background: '#FFF7ED', border: '1px solid #FDBA74', color: '#9A3412', padding: '8px 12px', borderRadius: 6, fontSize: 11.5, fontWeight: 600 }}>
              🔒 Suất chiếu này đã có <strong>{initialShow.sold_tickets_count} vé đã quét</strong>. Hệ thống khóa đổi Phòng/Giờ bắt đầu để bảo toàn dữ liệu soát vé (chỉ cho phép chỉnh thời lượng/định dạng/lý do).
            </div>
          )}

          {/* Chọn Phim + Nút sửa thông tin phim */}
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
              <label style={{ fontSize: 12, fontWeight: 700, color: '#334155' }}>Bộ phim chiếu *</label>
              {selectedMovieObj && onOpenMovieEditor && (
                <button
                  type="button"
                  onClick={() => onOpenMovieEditor(selectedMovieObj)}
                  style={{ background: '#EFF6FF', border: '1px solid #BFDBFE', color: '#1D4ED8', fontSize: 11, fontWeight: 700, padding: '2px 8px', borderRadius: 4, cursor: 'pointer' }}
                >
                  ✎ Chỉnh sửa hồ sơ phim này
                </button>
              )}
            </div>
            <select
              value={form.movie_id}
              onChange={e => handleMovieChange(e.target.value)}
              className="soc-input"
              style={{ width: '100%', boxSizing: 'border-box', fontWeight: 600 }}
              required
            >
              {activeMovies.map(m => (
                <option key={m.id} value={m.id}>
                  {m.effective_title} — {m.effective_runtime}p • {m.age_rating || 'P'} {m.priority_tier === 'blockbuster' ? '🔥' : ''}
                </option>
              ))}
            </select>
          </div>

          {/* Phòng, Ngày, Định dạng */}
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 10 }}>
            <div>
              <label style={{ display: 'block', fontSize: 12, fontWeight: 700, color: '#334155', marginBottom: 4 }}>Phòng chiếu *</label>
              <select
                value={form.room_id}
                disabled={isLockedTickets}
                onChange={e => setForm({ ...form, room_id: e.target.value })}
                className="soc-input"
                style={{ width: '100%', boxSizing: 'border-box' }}
              >
                {usableRooms.map(r => (
                  <option key={r.room_id} value={r.room_id}>
                    {r.name} ({r.total_seats}g){r.status === 'maintenance' ? ' [Bảo trì]' : ''}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label style={{ display: 'block', fontSize: 12, fontWeight: 700, color: '#334155', marginBottom: 4 }}>Ngày chiếu *</label>
              <input
                type="date"
                value={form.date}
                disabled={isLockedTickets}
                onChange={e => setForm({ ...form, date: e.target.value })}
                className="soc-input"
                style={{ width: '100%', boxSizing: 'border-box' }}
                required
              />
            </div>
            <div>
              <label style={{ display: 'block', fontSize: 12, fontWeight: 700, color: '#334155', marginBottom: 4 }}>Định dạng suất</label>
              <select
                value={form.format_type}
                onChange={e => setForm({ ...form, format_type: e.target.value })}
                className="soc-input"
                style={{ width: '100%', boxSizing: 'border-box' }}
              >
                {FORMAT_OPTIONS.map(f => <option key={f} value={f}>{f}</option>)}
              </select>
            </div>
          </div>

          {/* Giờ bắt đầu + Nút dịch nhanh + Thời lượng */}
          <div style={{ display: 'grid', gridTemplateColumns: '1.15fr 1fr', gap: 12 }}>
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
                <label style={{ fontSize: 12, fontWeight: 700, color: '#334155' }}>Giờ bắt đầu *</label>
                <span style={{ fontSize: 11.5, color: '#2563EB', fontWeight: 700 }}>Kết thúc: {calculatedEndTime}</span>
              </div>
              <div style={{ display: 'flex', gap: 5 }}>
                <input
                  type="time"
                  step="300"
                  disabled={isLockedTickets}
                  value={form.start_time}
                  onChange={e => { setForm({ ...form, start_time: e.target.value }); setConflictMsg(null); }}
                  className="soc-input"
                  style={{ width: 105, fontFamily: 'JetBrains Mono, monospace', fontWeight: 700 }}
                  required
                />
                {!isLockedTickets && (
                  <div style={{ display: 'flex', gap: 3, flex: 1 }}>
                    {[-15, -5, 5, 15].map(d => (
                      <button
                        key={d}
                        type="button"
                        onClick={() => nudgeStartTime(d)}
                        style={{ flex: 1, background: '#F1F5F9', border: '1px solid #CBD5E1', borderRadius: 4, fontSize: 10.5, fontWeight: 700, color: '#334155', cursor: 'pointer', padding: '0 2px' }}
                      >
                        {d > 0 ? `+${d}p` : `${d}p`}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            </div>

            <div>
              <label style={{ display: 'block', fontSize: 12, fontWeight: 700, color: '#334155', marginBottom: 4 }}>Thời lượng (phút) &amp; Rút outro</label>
              <div style={{ display: 'flex', gap: 5 }}>
                <input
                  type="number"
                  min={30}
                  max={360}
                  value={form.duration_minutes}
                  onChange={e => setForm({ ...form, duration_minutes: Number(e.target.value) })}
                  className="soc-input"
                  style={{ width: 72, fontFamily: 'JetBrains Mono, monospace', fontWeight: 700 }}
                  required
                />
                <button
                  type="button"
                  onClick={() => setForm(prev => ({ ...prev, duration_minutes: Math.max(30, (selectedMovieObj?.effective_runtime || prev.duration_minutes) - 10), reason: 'Rút gọn 10p outro/credits' }))}
                  style={{ flex: 1, background: '#FEF3C7', border: '1px solid #FCD34D', color: '#92400E', borderRadius: 4, fontSize: 10.5, fontWeight: 700, cursor: 'pointer' }}
                >
                  -10p Outro
                </button>
                <button
                  type="button"
                  onClick={() => setForm(prev => ({ ...prev, duration_minutes: selectedMovieObj?.effective_runtime || 110 }))}
                  style={{ background: '#F1F5F9', border: '1px solid #CBD5E1', color: '#475569', borderRadius: 4, fontSize: 10.5, fontWeight: 600, padding: '0 8px', cursor: 'pointer' }}
                >
                  Gốc
                </button>
              </div>
            </div>
          </div>

          {/* Gợi ý khung giờ trống thông minh */}
          {!isLockedTickets && (
            <div style={{ background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 8, padding: '8px 10px' }}>
              <div style={{ fontSize: 11, fontWeight: 800, color: '#334155', marginBottom: 6 }}>
                💡 Khung giờ trống hợp lệ tại phòng (đủ ≥15p dọn phòng):
              </div>
              {loadingSlots ? (
                <div style={{ fontSize: 11, color: '#64748B' }}>Đang tìm khung giờ trống...</div>
              ) : freeSlots.length === 0 ? (
                <div style={{ fontSize: 11, color: '#DC2626' }}>Phòng này đã kín lịch trong ngày {form.date}. Hãy chọn phòng khác hoặc rút ngắn thời lượng.</div>
              ) : (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5 }}>
                  {freeSlots.map((slot, idx) => (
                    <button
                      key={idx}
                      type="button"
                      onClick={() => { setForm(prev => ({ ...prev, start_time: slot.start_time })); setConflictMsg(null); }}
                      style={{
                        background: form.start_time === slot.start_time ? '#2563EB' : '#FFFFFF',
                        color: form.start_time === slot.start_time ? '#FFFFFF' : '#1E3A8A',
                        border: '1px solid #93C5FD',
                        borderRadius: 5,
                        padding: '3px 8px',
                        fontSize: 11,
                        fontWeight: 700,
                        fontFamily: 'JetBrains Mono, monospace',
                        cursor: 'pointer',
                      }}
                      title={`Cửa sổ trống: bắt đầu từ ${slot.start_time} đến muộn nhất ${slot.latest_start_time}`}
                    >
                      {slot.start_time} → {slot.end_time_if_earliest}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Tùy chọn nâng cao (Cascade Shift & Short Gap) */}
          <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', fontSize: 11.5, color: '#334155' }}>
            {isEdit && (
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5, cursor: 'pointer', fontWeight: 700, color: '#1D4ED8' }}>
                <input type="checkbox" checked={form.cascade_shift} onChange={e => setForm({ ...form, cascade_shift: e.target.checked })} />
                Tự động đẩy lùi các suất phía sau (Cascade) để giữ đủ 15p dọn phòng
              </label>
            )}
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5, cursor: 'pointer', fontWeight: 600 }}>
              <input type="checkbox" checked={form.allow_short_gap} onChange={e => setForm({ ...form, allow_short_gap: e.target.checked })} />
              Cho phép nghỉ dọn phòng &lt; 15p (linh hoạt khẩn cấp)
            </label>
          </div>

          <div>
            <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: '#334155', marginBottom: 3 }}>Lý do / Ghi chú vận hành</label>
            <input
              type="text"
              value={form.reason}
              onChange={e => setForm({ ...form, reason: e.target.value })}
              placeholder="VD: Thêm suất tăng cường cuối tuần / Rút gọn outro / Đổi phòng đông khách..."
              className="soc-input"
              style={{ width: '100%', boxSizing: 'border-box', fontSize: 12 }}
            />
          </div>

          {conflictMsg && (
            <div style={{ background: '#FEF2F2', border: '1px solid #FCA5A5', color: '#991B1B', padding: '8px 12px', borderRadius: 6, fontSize: 12, fontWeight: 600 }}>
              ⚠️ {conflictMsg}
            </div>
          )}

          {/* Footer actions */}
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', borderTop: '1px solid #E2E8F0', paddingTop: 12, gap: 8, flexWrap: 'wrap' }}>
            <div style={{ display: 'flex', gap: 6 }}>
              {isEdit && (
                <>
                  <button
                    type="button"
                    disabled={saving}
                    onClick={handleDelete}
                    style={{ background: '#FEE2E2', border: '1px solid #FCA5A5', color: '#991B1B', padding: '7px 11px', borderRadius: 6, fontSize: 12, fontWeight: 700, cursor: 'pointer' }}
                  >
                    Huỷ suất
                  </button>
                  <button
                    type="button"
                    disabled={saving}
                    onClick={handleDuplicate}
                    style={{ background: '#F0FDF4', border: '1px solid #86EFAC', color: '#166534', padding: '7px 11px', borderRadius: 6, fontSize: 12, fontWeight: 700, cursor: 'pointer' }}
                    title="Tạo thêm 1 suất tương tự vào khung trống kế tiếp"
                  >
                    + Nhân bản
                  </button>
                </>
              )}
            </div>

            <div style={{ display: 'flex', gap: 7 }}>
              {isEdit && onNavigateToTickets && (
                <button
                  type="button"
                  onClick={() => {
                    const s = initialShow;
                    onClose();
                    onNavigateToTickets(s.room_id, s.show_id);
                  }}
                  style={{ background: '#0284C7', border: 'none', color: '#FFFFFF', padding: '7px 12px', borderRadius: 6, fontSize: 12, fontWeight: 700, cursor: 'pointer' }}
                >
                  Xem vé ({initialShow.sold_tickets_count || 0})
                </button>
              )}
              <button
                type="button"
                onClick={onClose}
                style={{ background: '#F1F5F9', border: '1px solid #CBD5E1', color: '#475569', padding: '7px 13px', borderRadius: 6, fontSize: 12, fontWeight: 700, cursor: 'pointer' }}
              >
                Đóng
              </button>
              <button
                type="submit"
                disabled={saving}
                style={{ background: 'var(--brand-blue)', border: 'none', color: '#FFFFFF', padding: '7px 18px', borderRadius: 6, fontSize: 12.5, fontWeight: 700, cursor: 'pointer' }}
              >
                {saving ? 'Đang lưu...' : isEdit ? 'Lưu thay đổi' : 'Tạo suất chiếu'}
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
