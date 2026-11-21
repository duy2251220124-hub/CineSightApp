import { useState } from 'react';
import { autoScheduleShowtimes } from '../../api/cineSightApi';

export default function AutoScheduleModal({ selectedDate, movies, rooms, rulesCatalog, onClose, onApplied, onError }) {
  const activeMovies = (movies || []).filter(m => m.is_active);
  const activeRooms = (rooms || []).filter(r => r.status === 'active');

  const [step, setStep] = useState(1); // 1: Config + 7 Rules, 2: Dry-Run Preview
  const [loading, setLoading] = useState(false);
  const [previewReport, setPreviewReport] = useState(null);

  const [config, setConfig] = useState({
    date: selectedDate,
    days: 1,
    open_time: '08:30',
    last_start_time: '22:30',
    gap_minutes: 15,
    cross_room_stagger_minutes: 30,
    prime_time_boost: true,
    allow_past_midnight: true,
    mode: 'fill_empty', // 'fill_empty' | 'rebuild_unlocked'
    use_custom_movies: false,
    selected_movie_ids: activeMovies.slice(0, 10).map(m => m.id),
    selected_room_ids: activeRooms.map(r => r.room_id),
  });

  const buildPayload = (dryRun) => ({
    date: config.date,
    days: Number(config.days),
    open_time: config.open_time,
    last_start_time: config.last_start_time,
    gap_minutes: Number(config.gap_minutes),
    cross_room_stagger_minutes: Number(config.cross_room_stagger_minutes),
    prime_time_boost: config.prime_time_boost,
    allow_past_midnight: config.allow_past_midnight,
    mode: config.mode,
    selected_movie_ids: config.use_custom_movies ? config.selected_movie_ids : null,
    room_ids: config.selected_room_ids.length ? config.selected_room_ids : null,
    dry_run: dryRun,
  });

  const handlePreview = async () => {
    setLoading(true);
    try {
      const res = await autoScheduleShowtimes(buildPayload(true));
      setPreviewReport(res.report);
      setStep(2);
    } catch (err) {
      onError(err.response?.data?.error || err.message || 'Lỗi mô phỏng tự động xếp lịch');
    } finally {
      setLoading(false);
    }
  };

  const handleApply = async () => {
    setLoading(true);
    try {
      const res = await autoScheduleShowtimes(buildPayload(false));
      onApplied(res.report);
    } catch (err) {
      onError(err.response?.data?.error || err.message || 'Lỗi lưu lịch tự động');
    } finally {
      setLoading(false);
    }
  };

  const toggleMovieId = (mid) => {
    setConfig(prev => {
      const has = prev.selected_movie_ids.includes(mid);
      return {
        ...prev,
        selected_movie_ids: has
          ? prev.selected_movie_ids.filter(id => id !== mid)
          : [...prev.selected_movie_ids, mid],
      };
    });
  };

  const toggleRoomId = (rid) => {
    setConfig(prev => {
      const has = prev.selected_room_ids.includes(rid);
      return {
        ...prev,
        selected_room_ids: has
          ? prev.selected_room_ids.filter(id => id !== rid)
          : [...prev.selected_room_ids, rid],
      };
    });
  };

  const displayRules = (previewReport?.rules_catalog?.length ? previewReport.rules_catalog : rulesCatalog) || [];

  return (
    <div
      style={{
        position: 'fixed',
        inset: 0,
        background: 'rgba(15, 23, 42, 0.55)',
        backdropFilter: 'blur(3px)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 10100,
        padding: 16,
      }}
      onClick={onClose}
    >
      <div
        style={{
          background: '#FFFFFF',
          borderRadius: 12,
          border: '1px solid #CBD5E1',
          width: 960,
          maxWidth: '98vw',
          maxHeight: '92vh',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
          boxShadow: '0 25px 35px -5px rgba(0,0,0,0.22)',
        }}
        onClick={e => e.stopPropagation()}
      >
        {/* Header */}
        <div style={{ padding: '12px 20px', background: '#F8FAFC', borderBottom: '1px solid #CBD5E1', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <div>
            <div style={{ fontWeight: 800, fontSize: 15.5, color: '#0F172A' }}>
              ⚡ HỆ THỐNG TỰ ĐỘNG XẾP LỊCH THÔNG MINH (AUTO-SCHEDULER V2)
            </div>
            <div style={{ fontSize: 11.5, color: '#64748B', marginTop: 2 }}>
              {step === 1
                ? 'Bước 1/2: Cấu hình tham số và kiểm tra 7 quy tắc nghiệp vụ xếp lịch rạp'
                : `Bước 2/2: Xem trước (Dry-Run) kế hoạch phân bổ cho ${previewReport?.days || 1} ngày trước khi ghi vào CSDL`}
            </div>
          </div>
          <button onClick={onClose} style={{ background: 'transparent', border: 'none', fontSize: 18, color: '#64748B', cursor: 'pointer', fontWeight: 700 }}>✕</button>
        </div>

        {/* Body */}
        <div style={{ flex: 1, overflowY: 'auto', padding: '16px 20px' }}>
          {step === 1 ? (
            <div style={{ display: 'grid', gridTemplateColumns: '1.15fr 1fr', gap: 16 }}>
              {/* TRÁI: Tham số xếp lịch */}
              <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                <div style={{ background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 8, padding: 12 }}>
                  <div style={{ fontSize: 12.5, fontWeight: 800, color: '#0F172A', marginBottom: 10 }}>1. Phạm vi &amp; Chế độ an toàn</div>
                  <div style={{ display: 'grid', gridTemplateColumns: '1.2fr 0.8fr', gap: 10, marginBottom: 10 }}>
                    <div>
                      <label style={{ display: 'block', fontSize: 11, fontWeight: 700, color: '#475569', marginBottom: 3 }}>Ngày bắt đầu</label>
                      <input type="date" value={config.date} onChange={e => setConfig({ ...config, date: e.target.value })} className="soc-input" style={{ width: '100%', boxSizing: 'border-box' }} />
                    </div>
                    <div>
                      <label style={{ display: 'block', fontSize: 11, fontWeight: 700, color: '#475569', marginBottom: 3 }}>Số ngày xếp</label>
                      <select value={config.days} onChange={e => setConfig({ ...config, days: Number(e.target.value) })} className="soc-input" style={{ width: '100%' }}>
                        <option value={1}>Chỉ 1 ngày ({config.date})</option>
                        <option value={3}>3 ngày liên tiếp</option>
                        <option value={7}>Cả tuần (7 ngày)</option>
                      </select>
                    </div>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                    <label
                      style={{
                        border: config.mode === 'fill_empty' ? '2px solid #2563EB' : '1px solid #CBD5E1',
                        background: config.mode === 'fill_empty' ? '#EFF6FF' : '#FFFFFF',
                        borderRadius: 8,
                        padding: 9,
                        cursor: 'pointer',
                      }}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, fontWeight: 800, color: '#0F172A' }}>
                        <input type="radio" checked={config.mode === 'fill_empty'} onChange={() => setConfig({ ...config, mode: 'fill_empty' })} />
                        Chỉ lấp khoảng trống
                      </div>
                      <div style={{ fontSize: 11, color: '#475569', marginTop: 3 }}>
                        Giữ nguyên 100% các suất hiện có, chỉ tự động chèn phim vào các khung giờ còn trống.
                      </div>
                    </label>
                    <label
                      style={{
                        border: config.mode === 'rebuild_unlocked' ? '2px solid #EA580C' : '1px solid #CBD5E1',
                        background: config.mode === 'rebuild_unlocked' ? '#FFF7ED' : '#FFFFFF',
                        borderRadius: 8,
                        padding: 9,
                        cursor: 'pointer',
                      }}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, fontWeight: 800, color: '#0F172A' }}>
                        <input type="radio" checked={config.mode === 'rebuild_unlocked'} onChange={() => setConfig({ ...config, mode: 'rebuild_unlocked' })} />
                        Xếp mới suất chưa có vé
                      </div>
                      <div style={{ fontSize: 11, color: '#475569', marginTop: 3 }}>
                        Tự động đóng băng mọi suất đã bán vé/có cảnh báo; tính toán xếp lại toàn bộ suất trống.
                      </div>
                    </label>
                  </div>
                </div>

                <div style={{ background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 8, padding: 12 }}>
                  <div style={{ fontSize: 12.5, fontWeight: 800, color: '#0F172A', marginBottom: 10 }}>2. Thông số khung giờ &amp; tối ưu</div>
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr 1fr', gap: 8, marginBottom: 10 }}>
                    <div>
                      <label style={{ display: 'block', fontSize: 10.5, fontWeight: 700, color: '#475569', marginBottom: 3 }}>Mở cửa</label>
                      <input type="time" value={config.open_time} onChange={e => setConfig({ ...config, open_time: e.target.value })} className="soc-input" style={{ width: '100%', boxSizing: 'border-box', fontFamily: 'JetBrains Mono, monospace', fontSize: 12 }} />
                    </div>
                    <div>
                      <label style={{ display: 'block', fontSize: 10.5, fontWeight: 700, color: '#475569', marginBottom: 3 }}>Suất cuối ≤</label>
                      <input type="time" value={config.last_start_time} onChange={e => setConfig({ ...config, last_start_time: e.target.value })} className="soc-input" style={{ width: '100%', boxSizing: 'border-box', fontFamily: 'JetBrains Mono, monospace', fontSize: 12 }} />
                    </div>
                    <div>
                      <label style={{ display: 'block', fontSize: 10.5, fontWeight: 700, color: '#475569', marginBottom: 3 }}>Nghỉ dọn (p)</label>
                      <input type="number" min={5} max={45} step={5} value={config.gap_minutes} onChange={e => setConfig({ ...config, gap_minutes: Number(e.target.value) })} className="soc-input" style={{ width: '100%', boxSizing: 'border-box', fontFamily: 'JetBrains Mono, monospace', fontSize: 12 }} />
                    </div>
                    <div>
                      <label style={{ display: 'block', fontSize: 10.5, fontWeight: 700, color: '#475569', marginBottom: 3 }}>Lệch phòng (p)</label>
                      <input type="number" min={15} max={90} step={5} value={config.cross_room_stagger_minutes} onChange={e => setConfig({ ...config, cross_room_stagger_minutes: Number(e.target.value) })} className="soc-input" style={{ width: '100%', boxSizing: 'border-box', fontFamily: 'JetBrains Mono, monospace', fontSize: 12 }} />
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', fontSize: 12, color: '#334155' }}>
                    <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer', fontWeight: 600 }}>
                      <input type="checkbox" checked={config.prime_time_boost} onChange={e => setConfig({ ...config, prime_time_boost: e.target.checked })} />
                      Ưu tiên Giờ vàng (18:00–22:00) cho Bom tấn &amp; khớp độ tuổi (R6)
                    </label>
                    <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer', fontWeight: 600 }}>
                      <input type="checkbox" checked={config.allow_past_midnight} onChange={e => setConfig({ ...config, allow_past_midnight: e.target.checked })} />
                      Cho phép kết thúc qua 00:00
                    </label>
                  </div>
                </div>

                {/* Chọn phòng & Chọn phim */}
                <div style={{ background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 8, padding: 12 }}>
                  <div style={{ fontSize: 12.5, fontWeight: 800, color: '#0F172A', marginBottom: 8 }}>3. Phòng chiếu tham gia ({config.selected_room_ids.length}/{activeRooms.length} phòng đang hoạt động)</div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 10 }}>
                    {activeRooms.map(r => {
                      const on = config.selected_room_ids.includes(r.room_id);
                      return (
                        <button
                          key={r.room_id}
                          type="button"
                          onClick={() => toggleRoomId(r.room_id)}
                          style={{
                            padding: '4px 10px',
                            borderRadius: 6,
                            fontSize: 11.5,
                            fontWeight: 700,
                            cursor: 'pointer',
                            background: on ? '#2563EB' : '#FFFFFF',
                            color: on ? '#FFFFFF' : '#475569',
                            border: on ? '1px solid #1D4ED8' : '1px solid #CBD5E1',
                          }}
                        >
                          {on ? '✓ ' : ''}{r.name} ({r.total_seats}g)
                        </button>
                      );
                    })}
                  </div>

                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, fontWeight: 700, color: '#0F172A', cursor: 'pointer' }}>
                    <input type="checkbox" checked={config.use_custom_movies} onChange={e => setConfig({ ...config, use_custom_movies: e.target.checked })} />
                    Chỉ định danh sách phim cụ thể (mặc định dùng toàn bộ phim đủ điều kiện)
                  </label>
                  {config.use_custom_movies && (
                    <div style={{ marginTop: 8, maxHeight: 130, overflowY: 'auto', border: '1px solid #CBD5E1', borderRadius: 6, background: '#FFFFFF', padding: 6, display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 4 }}>
                      {activeMovies.map(m => (
                        <label key={m.id} style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 11, color: '#334155', cursor: 'pointer' }}>
                          <input type="checkbox" checked={config.selected_movie_ids.includes(m.id)} onChange={() => toggleMovieId(m.id)} />
                          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{m.effective_title} ({m.effective_runtime}p)</span>
                        </label>
                      ))}
                    </div>
                  )}
                </div>
              </div>

              {/* PHẢI: Bảng minh bạch 7 Quy tắc Tự động Xếp lịch */}
              <div style={{ background: '#F8FAFC', border: '1px solid #CBD5E1', borderRadius: 8, padding: 14, display: 'flex', flexDirection: 'column', gap: 8 }}>
                <div style={{ fontSize: 13, fontWeight: 800, color: '#1E3A8A' }}>
                  📖 7 QUY TẮC LẬP LỊCH TỰ ĐỘNG (CINESIGHT ENGINE V2)
                </div>
                <div style={{ fontSize: 11.5, color: '#475569' }}>
                  Bộ thuật toán lập lịch hoạt động minh bạch theo 7 ràng buộc và hàm chấm điểm ưu tiên sau:
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 7 }}>
                  {displayRules.map(rule => (
                    <div key={rule.code} style={{ background: '#FFFFFF', border: '1px solid #E2E8F0', borderRadius: 6, padding: '8px 10px' }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 2 }}>
                        <span style={{ background: '#2563EB', color: '#FFFFFF', fontSize: 10, fontWeight: 800, padding: '1px 6px', borderRadius: 4 }}>
                          {rule.code}
                        </span>
                        <strong style={{ fontSize: 12, color: '#0F172A' }}>{rule.title}</strong>
                      </div>
                      <div style={{ fontSize: 11, color: '#475569', lineHeight: 1.4 }}>{rule.summary}</div>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          ) : (
            /* STEP 2: DRY-RUN PREVIEW */
            <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
              {/* KPI Preview */}
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 10 }}>
                <div style={{ background: '#EFF6FF', border: '1px solid #BFDBFE', borderRadius: 8, padding: '10px 14px' }}>
                  <div style={{ fontSize: 11, fontWeight: 700, color: '#1E40AF' }}>SUẤT SẼ TẠO MỚI</div>
                  <div style={{ fontSize: 22, fontWeight: 800, color: '#1D4ED8' }}>+{previewReport.total_new_shows}</div>
                </div>
                <div style={{ background: '#F0FDF4', border: '1px solid #BBF7D0', borderRadius: 8, padding: '10px 14px' }}>
                  <div style={{ fontSize: 11, fontWeight: 700, color: '#166534' }}>ĐÓNG BĂNG BẢO VỆ</div>
                  <div style={{ fontSize: 22, fontWeight: 800, color: '#15803D' }}>{previewReport.total_frozen_shows}</div>
                </div>
                <div style={{ background: '#FFF7ED', border: '1px solid #FDBA74', borderRadius: 8, padding: '10px 14px' }}>
                  <div style={{ fontSize: 11, fontWeight: 700, color: '#9A3412' }}>SUẤT TRỐNG THAY THẾ</div>
                  <div style={{ fontSize: 22, fontWeight: 800, color: '#EA580C' }}>{previewReport.total_replaced_shows}</div>
                </div>
                <div style={{ background: '#F8FAFC', border: '1px solid #CBD5E1', borderRadius: 8, padding: '10px 14px' }}>
                  <div style={{ fontSize: 11, fontWeight: 700, color: '#475569' }}>PHIM ĐƯỢC PHÂN BỔ</div>
                  <div style={{ fontSize: 22, fontWeight: 800, color: '#0F172A' }}>{previewReport.movie_summary?.length || 0} phim</div>
                </div>
              </div>

              {/* Bảng phân bổ theo phim */}
              {previewReport.movie_summary?.length > 0 && (
                <div style={{ background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 8, padding: 12 }}>
                  <div style={{ fontSize: 12.5, fontWeight: 800, color: '#0F172A', marginBottom: 8 }}>
                    Phân bổ số suất theo Phim (kiểm chứng quy tắc R5 &amp; R6 — Giờ vàng 18:00–22:00)
                  </div>
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(260px, 1fr))', gap: 8 }}>
                    {previewReport.movie_summary.map(ms => (
                      <div key={ms.movie_id} style={{ background: '#FFFFFF', border: '1px solid #E2E8F0', borderRadius: 6, padding: '7px 10px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 12 }}>
                        <div style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', paddingRight: 8 }}>
                          <strong style={{ color: '#0F172A' }}>{ms.title}</strong>
                          <div style={{ fontSize: 10.5, color: '#64748B' }}>
                            {ms.priority_tier === 'blockbuster' ? '🔥 Bom tấn' : ms.priority_tier === 'limited' ? 'Hạn chế' : 'Tiêu chuẩn'}
                            {ms.prime_time_shows > 0 && <span style={{ color: '#D97706', fontWeight: 700 }}> • {ms.prime_time_shows} suất Giờ vàng</span>}
                          </div>
                        </div>
                        <span style={{ background: '#EFF6FF', color: '#1D4ED8', fontWeight: 800, padding: '2px 8px', borderRadius: 999, fontSize: 11.5, whiteSpace: 'nowrap' }}>
                          {ms.new_shows} suất
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Chi tiết từng ngày / từng phòng */}
              {previewReport.days_report?.map(dayRep => (
                <div key={dayRep.date} style={{ border: '1px solid #CBD5E1', borderRadius: 8, overflow: 'hidden' }}>
                  <div style={{ padding: '8px 12px', background: '#F1F5F9', fontWeight: 800, fontSize: 12.5, color: '#0F172A', display: 'flex', justifyContent: 'space-between' }}>
                    <span>Ngày {dayRep.date}</span>
                    <span style={{ color: '#2563EB' }}>+{dayRep.new_shows_count} suất mới • {dayRep.frozen_shows_count} giữ nguyên</span>
                  </div>
                  <div style={{ padding: 10, display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 10 }}>
                    {Object.entries(dayRep.rooms || {}).map(([rid, rData]) => (
                      <div key={rid} style={{ background: '#FFFFFF', border: '1px solid #E2E8F0', borderRadius: 6, padding: 8 }}>
                        <div style={{ fontSize: 12, fontWeight: 800, color: '#0F172A', marginBottom: 6 }}>
                          {rData.room_name} <span style={{ color: '#64748B', fontWeight: 600 }}>({rData.planned.length} mới / {rData.kept.length} giữ)</span>
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 4, maxHeight: 165, overflowY: 'auto' }}>
                          {[
                            ...rData.kept.map(k => ({ ...k, _kind: 'kept' })),
                            ...rData.planned.map(p => ({ ...p, _kind: 'new' })),
                          ]
                            .sort((a, b) => a.start_min - b.start_min)
                            .map((s, idx) => (
                              <div
                                key={`${s.show_id}-${idx}`}
                                style={{
                                  fontSize: 11,
                                  padding: '4px 7px',
                                  borderRadius: 4,
                                  background: s._kind === 'kept' ? '#F1F5F9' : '#EFF6FF',
                                  borderLeft: s._kind === 'kept' ? '3px solid #64748B' : '3px solid #2563EB',
                                  display: 'flex',
                                  justifyContent: 'space-between',
                                  gap: 6,
                                }}
                              >
                                <span style={{ fontFamily: 'JetBrains Mono, monospace', fontWeight: 700, color: '#0F172A', whiteSpace: 'nowrap' }}>
                                  {s.start_time}–{s.end_time}
                                </span>
                                <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', fontWeight: 600, color: '#1E293B' }}>
                                  {s.title}
                                </span>
                                <span style={{ fontSize: 10, fontWeight: 700, color: s._kind === 'kept' ? '#475569' : '#1D4ED8', whiteSpace: 'nowrap' }}>
                                  {s._kind === 'kept' ? '🔒 Giữ' : s.rule_tags?.[0] || 'Mới'}
                                </span>
                              </div>
                            ))}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Footer */}
        <div style={{ padding: '10px 20px', background: '#F8FAFC', borderTop: '1px solid #CBD5E1', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          {step === 2 ? (
            <button
              type="button"
              onClick={() => setStep(1)}
              style={{ background: '#FFFFFF', border: '1px solid #CBD5E1', color: '#0F172A', padding: '7px 14px', borderRadius: 6, fontSize: 12.5, fontWeight: 700, cursor: 'pointer' }}
            >
              ← Quay lại chỉnh tham số
            </button>
          ) : (
            <span style={{ fontSize: 11.5, color: '#64748B' }}>
              Chạy Xem trước (Dry-Run) hoàn toàn không làm thay đổi dữ liệu trong SQLite.
            </span>
          )}

          <div style={{ display: 'flex', gap: 8 }}>
            <button onClick={onClose} style={{ background: '#F1F5F9', border: '1px solid #CBD5E1', color: '#475569', padding: '7px 14px', borderRadius: 6, fontSize: 12.5, fontWeight: 700, cursor: 'pointer' }}>
              Đóng
            </button>
            {step === 1 ? (
              <button
                type="button"
                disabled={loading || config.selected_room_ids.length === 0}
                onClick={handlePreview}
                style={{ background: 'var(--brand-blue)', border: 'none', color: '#FFFFFF', padding: '7px 18px', borderRadius: 6, fontSize: 12.5, fontWeight: 700, cursor: 'pointer' }}
              >
                {loading ? 'Đang tính toán...' : 'Xem trước kế hoạch (Dry-Run) →'}
              </button>
            ) : (
              <button
                type="button"
                disabled={loading || (previewReport?.total_new_shows || 0) === 0}
                onClick={handleApply}
                style={{ background: '#16A34A', border: 'none', color: '#FFFFFF', padding: '7px 20px', borderRadius: 6, fontSize: 12.5, fontWeight: 800, cursor: 'pointer' }}
              >
                {loading ? 'Đang ghi vào CSDL...' : `✓ Xác nhận lưu ${previewReport?.total_new_shows || 0} suất vào CSDL`}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
