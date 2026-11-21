import { useState, useEffect } from 'react';
import { createMovie, updateMovie } from '../../api/cineSightApi';

const AGE_RATINGS = [
  { value: 'P', label: 'P — Mọi lứa tuổi', color: '#16A34A' },
  { value: 'K', label: 'K — Dưới 13t có giám hộ', color: '#0284C7' },
  { value: 'T13', label: 'T13 — Từ 13 tuổi', color: '#D97706' },
  { value: 'T16', label: 'T16 — Từ 16 tuổi', color: '#EA580C' },
  { value: 'T18', label: 'T18 — Từ 18 tuổi', color: '#DC2626' },
];

const PRIORITY_TIERS = [
  { value: 'blockbuster', label: 'Bom tấn (Ưu tiên Giờ vàng ×2.5)' },
  { value: 'standard', label: 'Tiêu chuẩn (Cân bằng ×1.2)' },
  { value: 'limited', label: 'Suất hạn chế (Phim phụ / cuối kỳ ×0.6)' },
];

const FORMAT_OPTIONS = ['2D Phụ đề', '2D Lồng tiếng', '3D Phụ đề', '3D Lồng tiếng', 'IMAX 2D', 'IMAX 3D'];

const GENRE_PRESETS = [
  'Hành động',
  'Phiêu lưu',
  'Hoạt hình',
  'Hài',
  'Kinh dị',
  'Khoa học Viễn tưởng',
  'Chính kịch',
  'Gia đình',
  'Tâm lý',
  'Gây cấn',
  'Lãng mạn',
  'Âm nhạc',
];

function resolvePosterPreview(pathVal) {
  if (!pathVal) return null;
  if (pathVal.startsWith('http://') || pathVal.startsWith('https://')) return pathVal;
  if (pathVal.startsWith('/')) return `https://image.tmdb.org/t/p/w342${pathVal}`;
  return pathVal;
}

export default function MovieEditorModal({ movie, onClose, onSaved, onError }) {
  const isCreate = !movie;
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState({
    title_vi: '',
    title_original: '',
    title_override: '',
    runtime_min: 115,
    runtime_override: '',
    release_date: new Date().toISOString().slice(0, 10),
    end_date: '',
    genres: '',
    age_rating: 'P',
    format_type: '2D Phụ đề',
    priority_tier: 'standard',
    popularity: 50,
    vote_average: 7.0,
    original_language: 'vi',
    poster_path: '',
    overview: '',
    notes: '',
    is_active: true,
  });

  useEffect(() => {
    if (movie) {
      setForm({
        title_vi: movie.title_vi || '',
        title_original: movie.title_original || '',
        title_override: movie.title_override || '',
        runtime_min: movie.runtime_min || 115,
        runtime_override: movie.runtime_override || '',
        release_date: movie.release_date || '',
        end_date: movie.end_date || '',
        genres: movie.genres || '',
        age_rating: movie.age_rating || 'P',
        format_type: movie.format_type || '2D Phụ đề',
        priority_tier: movie.priority_tier || 'standard',
        popularity: movie.popularity ?? 50,
        vote_average: movie.vote_average ?? 0,
        original_language: movie.original_language || '',
        poster_path: movie.poster_path || '',
        overview: movie.overview || '',
        notes: movie.notes || '',
        is_active: movie.is_active !== false,
      });
    }
  }, [movie]);

  const toggleGenreChip = (gName) => {
    const current = (form.genres || '')
      .split(',')
      .map(x => x.trim())
      .filter(Boolean);
    const exists = current.some(x => x.toLowerCase() === gName.toLowerCase());
    const next = exists
      ? current.filter(x => x.toLowerCase() !== gName.toLowerCase())
      : [...current, gName];
    setForm(prev => ({ ...prev, genres: next.join(', ') }));
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setSaving(true);
    try {
      const payload = {
        ...form,
        runtime_min: Number(form.runtime_min),
        runtime_override: form.runtime_override === '' ? null : Number(form.runtime_override),
        popularity: Number(form.popularity || 0),
        vote_average: Number(form.vote_average || 0),
        end_date: form.end_date ? form.end_date : null,
      };
      const res = isCreate ? await createMovie(payload) : await updateMovie(movie.id, payload);
      onSaved(res.movie, res.message);
    } catch (err) {
      onError(err.response?.data?.error || err.message || 'Lỗi lưu thông tin phim');
    } finally {
      setSaving(false);
    }
  };

  const posterPreview = resolvePosterPreview(form.poster_path);
  const selectedGenreLower = new Set(
    (form.genres || '')
      .split(',')
      .map(x => x.trim().toLowerCase())
      .filter(Boolean)
  );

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
        zIndex: 10200,
        padding: 16,
      }}
      onClick={onClose}
    >
      <div
        style={{
          background: '#FFFFFF',
          borderRadius: 12,
          border: '1px solid #CBD5E1',
          width: 780,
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
            <div style={{ fontWeight: 800, fontSize: 15, color: '#0F172A' }}>
              {isCreate ? 'THÊM PHIM MỚI VÀO KHO PHIM' : `CHỈNH SỬA CHI TIẾT PHIM #${movie.id}`}
            </div>
            <div style={{ fontSize: 11.5, color: '#64748B', marginTop: 2 }}>
              {isCreate
                ? 'Nhập đầy đủ siêu dữ liệu để bộ Tự động Xếp lịch phân bổ khung giờ và phòng chiếu chính xác.'
                : `Nguồn: ${movie.source === 'tmdb' ? `TMDB #${movie.tmdb_id} (Các trường Override & phân loại sẽ được bảo toàn khi đồng bộ lại)` : 'Thủ công (Manual)'}`}
            </div>
          </div>
          <button onClick={onClose} style={{ background: 'transparent', border: 'none', fontSize: 18, color: '#64748B', cursor: 'pointer', fontWeight: 700 }}>✕</button>
        </div>

        {/* Form Body */}
        <form onSubmit={handleSubmit} style={{ flex: 1, overflowY: 'auto', padding: '16px 20px', display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div style={{ display: 'flex', gap: 16, alignItems: 'flex-start' }}>
            {/* Poster Preview */}
            <div style={{ width: 128, flexShrink: 0 }}>
              <div style={{ width: 128, height: 185, borderRadius: 8, overflow: 'hidden', background: '#F1F5F9', border: '1px solid #CBD5E1', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                {posterPreview ? (
                  <img src={posterPreview} alt="Poster" style={{ width: '100%', height: '100%', objectFit: 'cover' }} />
                ) : (
                  <span style={{ fontSize: 11, color: '#94A3B8', textAlign: 'center', padding: 8 }}>Chưa có poster</span>
                )}
              </div>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6, marginTop: 8, fontSize: 12, fontWeight: 700, color: form.is_active ? '#15803D' : '#DC2626', cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={form.is_active}
                  onChange={e => setForm({ ...form, is_active: e.target.checked })}
                />
                {form.is_active ? 'Đang kích hoạt' : 'Tạm ngừng chiếu'}
              </label>
            </div>

            {/* Core metadata */}
            <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: 10 }}>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
                <div>
                  <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: '#334155', marginBottom: 3 }}>Tên tiếng Việt *</label>
                  <input
                    type="text"
                    value={form.title_vi}
                    onChange={e => setForm({ ...form, title_vi: e.target.value })}
                    className="soc-input"
                    style={{ width: '100%', boxSizing: 'border-box' }}
                    required
                  />
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: '#334155', marginBottom: 3 }}>Tên gốc (Original Title)</label>
                  <input
                    type="text"
                    value={form.title_original}
                    onChange={e => setForm({ ...form, title_original: e.target.value })}
                    className="soc-input"
                    style={{ width: '100%', boxSizing: 'border-box' }}
                  />
                </div>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: '1.3fr 0.8fr 0.9fr', gap: 10 }}>
                <div>
                  <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: '#1D4ED8', marginBottom: 3 }}>
                    Tên hiển thị tùy chỉnh (Override — giữ qua TMDB sync)
                  </label>
                  <input
                    type="text"
                    value={form.title_override}
                    onChange={e => setForm({ ...form, title_override: e.target.value })}
                    placeholder="Để trống để dùng Tên tiếng Việt"
                    className="soc-input"
                    style={{ width: '100%', boxSizing: 'border-box' }}
                  />
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: '#334155', marginBottom: 3 }}>Thời lượng gốc (phút) *</label>
                  <input
                    type="number"
                    min={30}
                    max={360}
                    value={form.runtime_min}
                    onChange={e => setForm({ ...form, runtime_min: e.target.value })}
                    className="soc-input"
                    style={{ width: '100%', boxSizing: 'border-box', fontFamily: 'JetBrains Mono, monospace' }}
                    required
                  />
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: '#1D4ED8', marginBottom: 3 }}>Thời lượng chiếu rạp (Override)</label>
                  <input
                    type="number"
                    min={30}
                    max={360}
                    value={form.runtime_override}
                    onChange={e => setForm({ ...form, runtime_override: e.target.value })}
                    placeholder="VD: rút credits"
                    className="soc-input"
                    style={{ width: '100%', boxSizing: 'border-box', fontFamily: 'JetBrains Mono, monospace' }}
                  />
                </div>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 10 }}>
                <div>
                  <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: '#334155', marginBottom: 3 }}>Ngày khởi chiếu *</label>
                  <input
                    type="date"
                    value={form.release_date}
                    onChange={e => setForm({ ...form, release_date: e.target.value })}
                    className="soc-input"
                    style={{ width: '100%', boxSizing: 'border-box' }}
                    required
                  />
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: '#334155', marginBottom: 3 }}>Ngày ngừng chiếu (tùy chọn)</label>
                  <input
                    type="date"
                    value={form.end_date}
                    onChange={e => setForm({ ...form, end_date: e.target.value })}
                    className="soc-input"
                    style={{ width: '100%', boxSizing: 'border-box' }}
                  />
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: '#334155', marginBottom: 3 }}>Định dạng chiếu mặc định</label>
                  <select
                    value={form.format_type}
                    onChange={e => setForm({ ...form, format_type: e.target.value })}
                    className="soc-input"
                    style={{ width: '100%' }}
                  >
                    {FORMAT_OPTIONS.map(f => <option key={f} value={f}>{f}</option>)}
                  </select>
                </div>
              </div>
            </div>
          </div>

          {/* Classification & Auto-Scheduler Controls */}
          <div style={{ background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 8, padding: 12, display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div style={{ fontSize: 12, fontWeight: 800, color: '#0F172A' }}>
              Phân loại &amp; Tham số ưu tiên cho Bộ Tự động Xếp lịch (R5 &amp; R6)
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1.4fr 0.7fr 0.7fr 0.6fr', gap: 10 }}>
              <div>
                <label style={{ display: 'block', fontSize: 11, fontWeight: 700, color: '#475569', marginBottom: 3 }}>Nhãn độ tuổi</label>
                <select value={form.age_rating} onChange={e => setForm({ ...form, age_rating: e.target.value })} className="soc-input" style={{ width: '100%' }}>
                  {AGE_RATINGS.map(a => <option key={a.value} value={a.value}>{a.label}</option>)}
                </select>
              </div>
              <div>
                <label style={{ display: 'block', fontSize: 11, fontWeight: 700, color: '#475569', marginBottom: 3 }}>Mức ưu tiên xếp lịch</label>
                <select value={form.priority_tier} onChange={e => setForm({ ...form, priority_tier: e.target.value })} className="soc-input" style={{ width: '100%' }}>
                  {PRIORITY_TIERS.map(t => <option key={t.value} value={t.value}>{t.label}</option>)}
                </select>
              </div>
              <div>
                <label style={{ display: 'block', fontSize: 11, fontWeight: 700, color: '#475569', marginBottom: 3 }}>Độ hot (Pop)</label>
                <input
                  type="number"
                  step="0.1"
                  min={0}
                  value={form.popularity}
                  onChange={e => setForm({ ...form, popularity: e.target.value })}
                  className="soc-input"
                  style={{ width: '100%', boxSizing: 'border-box', fontFamily: 'JetBrains Mono, monospace' }}
                />
              </div>
              <div>
                <label style={{ display: 'block', fontSize: 11, fontWeight: 700, color: '#475569', marginBottom: 3 }}>Điểm ★ (0-10)</label>
                <input
                  type="number"
                  step="0.1"
                  min={0}
                  max={10}
                  value={form.vote_average}
                  onChange={e => setForm({ ...form, vote_average: e.target.value })}
                  className="soc-input"
                  style={{ width: '100%', boxSizing: 'border-box', fontFamily: 'JetBrains Mono, monospace' }}
                />
              </div>
              <div>
                <label style={{ display: 'block', fontSize: 11, fontWeight: 700, color: '#475569', marginBottom: 3 }}>Ngôn ngữ</label>
                <input
                  type="text"
                  maxLength={8}
                  value={form.original_language}
                  onChange={e => setForm({ ...form, original_language: e.target.value })}
                  className="soc-input"
                  style={{ width: '100%', boxSizing: 'border-box' }}
                  placeholder="vi/en/ja"
                />
              </div>
            </div>

            {/* Thể loại */}
            <div>
              <label style={{ display: 'block', fontSize: 11, fontWeight: 700, color: '#475569', marginBottom: 4 }}>Thể loại (chọn nhanh hoặc nhập cách nhau bằng dấu phẩy):</label>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5, marginBottom: 6 }}>
                {GENRE_PRESETS.map(g => {
                  const active = selectedGenreLower.has(g.toLowerCase());
                  return (
                    <button
                      key={g}
                      type="button"
                      onClick={() => toggleGenreChip(g)}
                      style={{
                        padding: '3px 8px',
                        borderRadius: 999,
                        fontSize: 11,
                        fontWeight: 600,
                        cursor: 'pointer',
                        background: active ? '#2563EB' : '#FFFFFF',
                        color: active ? '#FFFFFF' : '#475569',
                        border: active ? '1px solid #1D4ED8' : '1px solid #CBD5E1',
                      }}
                    >
                      {active ? '✓ ' : '+ '}{g}
                    </button>
                  );
                })}
              </div>
              <input
                type="text"
                value={form.genres}
                onChange={e => setForm({ ...form, genres: e.target.value })}
                placeholder="VD: Hành động, Khoa học Viễn tưởng"
                className="soc-input"
                style={{ width: '100%', boxSizing: 'border-box', fontSize: 12 }}
              />
            </div>
          </div>

          {/* Poster URL + Overview + Notes */}
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
            <div>
              <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: '#334155', marginBottom: 3 }}>Đường dẫn Poster (TMDB path hoặc URL ảnh)</label>
              <input
                type="text"
                value={form.poster_path}
                onChange={e => setForm({ ...form, poster_path: e.target.value })}
                placeholder="/abc123.jpg hoặc https://..."
                className="soc-input"
                style={{ width: '100%', boxSizing: 'border-box', fontSize: 12 }}
              />
            </div>
            <div>
              <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: '#334155', marginBottom: 3 }}>Ghi chú vận hành nội bộ</label>
              <input
                type="text"
                value={form.notes}
                onChange={e => setForm({ ...form, notes: e.target.value })}
                placeholder="VD: Có 2 cảnh after-credit, không bật đèn sớm..."
                className="soc-input"
                style={{ width: '100%', boxSizing: 'border-box', fontSize: 12 }}
              />
            </div>
          </div>

          <div>
            <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: '#334155', marginBottom: 3 }}>Tóm tắt nội dung phim (Overview)</label>
            <textarea
              rows={3}
              value={form.overview}
              onChange={e => setForm({ ...form, overview: e.target.value })}
              placeholder="Nội dung tóm tắt phim hiển thị cho quản lý & nhân viên..."
              className="soc-input"
              style={{ width: '100%', boxSizing: 'border-box', resize: 'vertical', fontSize: 12 }}
            />
          </div>

          {/* Footer */}
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, borderTop: '1px solid #E2E8F0', paddingTop: 12 }}>
            <button
              type="button"
              onClick={onClose}
              style={{ background: '#F1F5F9', border: '1px solid #CBD5E1', color: '#475569', padding: '7px 16px', borderRadius: 6, fontSize: 12.5, fontWeight: 700, cursor: 'pointer' }}
            >
              Đóng
            </button>
            <button
              type="submit"
              disabled={saving}
              style={{ background: 'var(--brand-blue)', border: 'none', color: '#FFFFFF', padding: '7px 20px', borderRadius: 6, fontSize: 12.5, fontWeight: 700, cursor: 'pointer' }}
            >
              {saving ? 'Đang lưu...' : isCreate ? 'Thêm vào kho phim' : 'Lưu thông tin phim'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
