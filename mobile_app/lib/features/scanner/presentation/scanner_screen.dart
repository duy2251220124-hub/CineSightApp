import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import '../../../core/database/hive_service.dart';
import '../../../core/network/api_client.dart';
import '../../../core/utils/time_format.dart';
import '../../../core/utils/show_id_utils.dart';

import 'package:mobile_app/theme/app_theme.dart';
import 'package:mobile_app/core/models/scan_models.dart';
import 'package:mobile_app/core/widgets/cs_app_card.dart';
import 'package:mobile_app/features/scanner/presentation/widgets/cs_scan_result_view.dart';
import 'package:mobile_app/features/scanner/presentation/cs_scan_history_screen.dart';

import '../../../core/utils/room_utils.dart';

class ScannerScreen extends StatefulWidget {
  final String roomId;
  final String showId;
  final void Function(String roomId, String showId)? onShowtimeChanged;

  const ScannerScreen({
    super.key,
    this.roomId = 'room1',
    this.showId = '',
    this.onShowtimeChanged,
  });

  @override
  State<ScannerScreen> createState() => _ScannerScreenState();
}

class _ScannerScreenState extends State<ScannerScreen> {
  final MobileScannerController _controller = MobileScannerController();

  late String _activeRoomId;
  late String _activeShowId;
  String _activeMovieTitle = '';
  List<Map<String, dynamic>> _availableShowtimes = [];
  bool _isLoadingShowtimes = false;
  bool _isAutoMode = false;

  String? lastScannedCode;
  bool isProcessing = false;
  bool _isSyncingTickets = false;

  @override
  void initState() {
    super.initState();
    _activeRoomId = widget.roomId.isNotEmpty
        ? widget.roomId
        : CSActiveShowtime.roomId;
    _activeShowId = widget.showId.isNotEmpty
        ? widget.showId
        : CSActiveShowtime.showId;
    _activeMovieTitle = CSActiveShowtime.movieTitle;
    if (_activeShowId == 'all') {
      _isAutoMode = true;
    }

    CSActiveShowtime.notifier.addListener(_onGlobalShowtimeChanged);
    _loadShowtimes();
  }

  @override
  void dispose() {
    CSActiveShowtime.notifier.removeListener(_onGlobalShowtimeChanged);
    _controller.dispose();
    super.dispose();
  }

  void _onGlobalShowtimeChanged() {
    if (!mounted) return;
    final newRoom = CSActiveShowtime.roomId;
    final newShow = CSActiveShowtime.showId;
    final newTitle = CSActiveShowtime.movieTitle;

    if (newRoom != _activeRoomId || newShow != _activeShowId) {
      setState(() {
        _activeRoomId = newRoom;
        _activeShowId = newShow;
        _activeMovieTitle = newTitle;
        _isAutoMode = (newShow == 'all');
      });
      _loadShowtimes();
    }
  }

  static String _toDateStr(DateTime dt) {
    return '${dt.year.toString().padLeft(4, '0')}-${dt.month.toString().padLeft(2, '0')}-${dt.day.toString().padLeft(2, '0')}';
  }

  static DateTime? _parseShowDateTime(String dateStr, String timeStr) {
    try {
      final tParts = timeStr.trim().split(':');
      final dParts = dateStr.trim().split('-');
      if (tParts.length >= 2 && dParts.length >= 3) {
        return DateTime(
          int.parse(dParts[0]),
          int.parse(dParts[1]),
          int.parse(dParts[2]),
          int.parse(tParts[0]),
          int.parse(tParts[1]),
        );
      }
    } catch (_) {}
    return null;
  }

  /// Trả về trạng thái ưu tiên của suất chiếu:
  /// 0: Đang chiếu / Đang soát vé (Ưu tiên số 1 - đưa lên đầu danh sách)
  /// 1: Sắp chiếu hôm nay (Xếp theo thời gian tăng dần)
  /// 2: Đã kết thúc hôm nay (Đưa xuống cuối danh sách)
  static int _getShowtimePriority(Map<String, dynamic> s, DateTime now) {
    final date =
        (s['date'] ?? (s['show_id']?.toString().split('T').first ?? ''))
            .toString();
    final startTime =
        (s['start_time'] ?? (s['show_id']?.toString().split('T').last ?? ''))
            .toString();
    final endTime = (s['end_time'] ?? '').toString();

    final startDt = _parseShowDateTime(date, startTime);
    if (startDt == null) return 1;

    final endDt =
        _parseShowDateTime(date, endTime) ??
        startDt.add(const Duration(minutes: 110));

    // Khung giờ soát vé: 20 phút trước khi chiếu đến khi hết phim
    final checkInStart = startDt.subtract(const Duration(minutes: 20));
    final checkInEnd = endDt.add(const Duration(minutes: 10));

    if (now.isAfter(checkInStart) && now.isBefore(checkInEnd)) {
      return 0; // Đang chiếu / Đang soát vé
    }
    if (now.isBefore(checkInStart)) {
      return 1; // Sắp chiếu
    }
    return 2; // Đã kết thúc
  }

  static String _formatPosterUrl(String path) {
    if (path.isEmpty) return "";
    if (path.startsWith("http")) return path;
    final cleanPath = path.startsWith("/") ? path : "/$path";
    return "https://image.tmdb.org/t/p/w200$cleanPath";
  }

  static List<Map<String, dynamic>> _sortShowtimes(
    List<Map<String, dynamic>> list,
    DateTime now,
  ) {
    final sorted = List<Map<String, dynamic>>.from(list);
    sorted.sort((a, b) {
      final pA = _getShowtimePriority(a, now);
      final pB = _getShowtimePriority(b, now);
      if (pA != pB) {
        return pA.compareTo(pB);
      }
      final sA = (a['start_time'] ?? a['show_id'] ?? '').toString();
      final sB = (b['start_time'] ?? b['show_id'] ?? '').toString();
      return sA.compareTo(sB);
    });
    return sorted;
  }

  Future<void> _loadShowtimes({VoidCallback? onDone}) async {
    setState(() => _isLoadingShowtimes = true);
    final now = DateTime.now();
    final todayStr = _toDateStr(now);
    try {
      // 1. Chỉ gọi API lấy đúng các suất chiếu ngày hôm nay
      final list = await ApiClient.fetchShowtimes(
        roomId: _activeRoomId,
        date: todayStr,
      );
      if (!mounted) return;
      if (list.isNotEmpty) {
        // 2. Lọc chặt chẽ: Chỉ giữ lại các suất chiếu ngày hôm đó
        final parsed = list
            .map((e) => Map<String, dynamic>.from(e as Map))
            .where((s) {
              final itemDate =
                  (s['date'] ??
                          (s['show_id']?.toString().split('T').first ?? ''))
                      .toString();
              return itemDate.isEmpty || itemDate == todayStr;
            })
            .toList();

        // 3. Sắp xếp: Suất đang chiếu được ưu tiên đưa lên đầu danh sách
        final sorted = _sortShowtimes(parsed, now);

        setState(() {
          _availableShowtimes = sorted;
          _isLoadingShowtimes = false;
        });
        _resolveActiveShowTitle();
      } else {
        setState(() {
          _availableShowtimes = [];
          _isLoadingShowtimes = false;
        });
      }
    } catch (_) {
      if (mounted) setState(() => _isLoadingShowtimes = false);
    } finally {
      onDone?.call();
    }
  }

  void _resolveActiveShowTitle() {
    if (_isAutoMode) {
      _activeMovieTitle = 'Tất cả suất (Tự động)';
      return;
    }

    if (_availableShowtimes.isEmpty) {
      return;
    }

    final currentExists = _availableShowtimes.any(
      (s) =>
          '${s['show_id']}' == _activeShowId ||
          ('${s['show_id']}'.contains('T') &&
              _activeShowId.contains('T') &&
              '${s['show_id']}'.split('T')[1] == _activeShowId.split('T')[1]),
    );

    if (_activeShowId.isEmpty || !currentExists) {
      final topShow = _availableShowtimes.first;
      setState(() {
        _activeShowId = '${topShow['show_id']}';
        _activeMovieTitle =
            '${topShow['movie_name'] ?? topShow['title'] ?? ''}';
      });
      return;
    }

    final found = _availableShowtimes.firstWhere(
      (s) =>
          '${s['show_id']}' == _activeShowId ||
          ('${s['show_id']}'.contains('T') &&
              _activeShowId.contains('T') &&
              '${s['show_id']}'.split('T')[1] == _activeShowId.split('T')[1]),
      orElse: () => {},
    );
    if (found.isNotEmpty) {
      setState(() {
        _activeMovieTitle = '${found['movie_name'] ?? found['title'] ?? ''}';
      });
    }
  }

  String _formatRoomName(String rId) {
    return formatRoomName(rId);
  }

  String _formatTimeDisplay(String sId) {
    if (sId == 'all' || sId.isEmpty) return 'Tất cả suất';
    if (sId.contains('T')) {
      return sId.split('T')[1];
    }
    return sId;
  }

  String _getHeaderTitle() {
    final roomName = _formatRoomName(_activeRoomId);
    if (_isAutoMode) {
      return '$roomName · ⚡ Tự động nhận diện';
    }
    final timeStr = _formatTimeDisplay(_activeShowId);
    if (_activeMovieTitle.isNotEmpty) {
      return '$roomName · $timeStr ($_activeMovieTitle)';
    }
    return '$roomName · Suất $timeStr';
  }

  CSMockMovie get _movie => CSMockMovie(
    id: '1',
    title: _isAutoMode
        ? 'Tất cả suất'
        : (_activeMovieTitle.isNotEmpty ? _activeMovieTitle : 'Đang kiểm vé'),
    time: _isAutoMode ? 'Tự động' : _formatTimeDisplay(_activeShowId),
    room: _activeRoomId,
    roomId: _activeRoomId,
    showId: _activeShowId,
  );

  /// Số vé đã soát thật (đọc từ lịch sử Hive) của phòng + suất hiện tại.
  int get _scannedCount => HiveService.getScanHistory(
    roomId: _activeRoomId,
    showId: _isAutoMode ? null : _activeShowId,
  ).length;

  void _selectShowtime(
    String showId,
    String movieTitle, {
    required bool isAuto,
  }) {
    setState(() {
      _isAutoMode = isAuto;
      _activeShowId = showId;
      _activeMovieTitle = movieTitle;
    });

    CSActiveShowtime.update(
      roomId: _activeRoomId,
      showId: _activeShowId,
      movieTitle: _activeMovieTitle,
    );

    widget.onShowtimeChanged?.call(_activeRoomId, _activeShowId);

    ScaffoldMessenger.of(context).hideCurrentSnackBar();
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          isAuto
              ? 'Đã bật chế độ tự động nhận diện cho ${_formatRoomName(_activeRoomId)}'
              : 'Đã khóa cổng soát: ${_formatRoomName(_activeRoomId)} · ${_formatTimeDisplay(_activeShowId)} ($movieTitle)',
        ),
        backgroundColor: CSAppColors.primary,
        duration: const Duration(seconds: 2),
      ),
    );
  }

  void _openShowtimePickerModal() {
    showModalBottomSheet(
      context: context,
      useRootNavigator: true,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (sheetCtx) {
        return StatefulBuilder(
          builder: (modalCtx, setModalState) {
            final rooms = [
              {'id': 'room1', 'name': 'Phòng chiếu số 1'},
              {'id': 'room2', 'name': 'Phòng chiếu số 2'},
              {'id': 'room3', 'name': 'Phòng chiếu số 3'},
              {'id': 'room4', 'name': 'Phòng chiếu số 4'},
            ];

            final bottomInset = MediaQuery.of(sheetCtx).viewPadding.bottom;
            return Container(
              margin: EdgeInsets.fromLTRB(10, 0, 10, 92 + bottomInset),
              constraints: BoxConstraints(
                maxHeight: MediaQuery.of(sheetCtx).size.height * 0.78,
              ),
              decoration: BoxDecoration(
                color: CSAppColors.surface,
                borderRadius: BorderRadius.circular(24),
                border: Border.all(color: CSAppColors.border, width: 1.2),
              ),
              padding: const EdgeInsets.fromLTRB(16, 12, 16, 20),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Center(
                    child: Container(
                      width: 40,
                      height: 4,
                      margin: const EdgeInsets.only(bottom: 14),
                      decoration: BoxDecoration(
                        color: CSAppColors.border,
                        borderRadius: BorderRadius.circular(2),
                      ),
                    ),
                  ),
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    children: [
                      Text(
                        'Cấu hình cổng soát vé',
                        style: TextStyle(
                          fontSize: 18,
                          fontWeight: FontWeight.bold,
                          color: CSAppColors.textPrimary,
                        ),
                      ),
                      IconButton(
                        icon: Icon(
                          Icons.close,
                          color: CSAppColors.muted,
                          size: 20,
                        ),
                        onPressed: () => Navigator.pop(sheetCtx),
                      ),
                    ],
                  ),
                  const SizedBox(height: 10),
                  Text(
                    'PHÒNG CHIẾU',
                    style: TextStyle(
                      fontSize: 11,
                      fontWeight: FontWeight.w700,
                      letterSpacing: 1.1,
                      color: CSAppColors.muted,
                    ),
                  ),
                  const SizedBox(height: 8),
                  Wrap(
                    spacing: 8,
                    children: rooms.map((r) {
                      final isSelected = _activeRoomId == r['id'];
                      return ChoiceChip(
                        label: Text(
                          r['name']!,
                          style: TextStyle(
                            fontSize: 12,
                            fontWeight: FontWeight.w600,
                            color: isSelected
                                ? Colors.white
                                : CSAppColors.textSecondary,
                          ),
                        ),
                        selected: isSelected,
                        selectedColor: CSAppColors.primary,
                        backgroundColor: CSAppColors.surfaceStrong,
                        side: BorderSide(
                          color: isSelected
                              ? CSAppColors.primary
                              : CSAppColors.border,
                        ),
                        onSelected: (val) {
                          if (val && _activeRoomId != r['id']) {
                            setState(() {
                              _activeRoomId = r['id']!;
                            });
                            setModalState(() {});
                            _loadShowtimes(onDone: () => setModalState(() {}));
                          }
                        },
                      );
                    }).toList(),
                  ),
                  const SizedBox(height: 16),
                  Text(
                    'CHẾ ĐỘ SOÁT VÉ',
                    style: TextStyle(
                      fontSize: 11,
                      fontWeight: FontWeight.w700,
                      letterSpacing: 1.1,
                      color: CSAppColors.muted,
                    ),
                  ),
                  const SizedBox(height: 8),
                  // Chế độ Tự động
                  InkWell(
                    onTap: () {
                      _selectShowtime(
                        'all',
                        'Tất cả suất hôm nay (Tự động)',
                        isAuto: true,
                      );
                      Navigator.pop(sheetCtx);
                    },
                    borderRadius: BorderRadius.circular(12),
                    child: Container(
                      padding: const EdgeInsets.all(12),
                      decoration: BoxDecoration(
                        color: _isAutoMode
                            ? CSAppColors.primary.withValues(alpha: 0.15)
                            : CSAppColors.surfaceStrong,
                        borderRadius: BorderRadius.circular(12),
                        border: Border.all(
                          color: _isAutoMode
                              ? CSAppColors.primary
                              : CSAppColors.border,
                          width: _isAutoMode ? 1.5 : 1,
                        ),
                      ),
                      child: Row(
                        children: [
                          Container(
                            padding: const EdgeInsets.all(8),
                            decoration: BoxDecoration(
                              color: CSAppColors.primary.withValues(alpha: 0.2),
                              shape: BoxShape.circle,
                            ),
                            child: const Icon(
                              Icons.flash_auto,
                              color: CSAppColors.primary,
                              size: 20,
                            ),
                          ),
                          const SizedBox(width: 12),
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  '⚡ Tự động nhận diện (Tất cả suất)',
                                  style: TextStyle(
                                    fontWeight: FontWeight.bold,
                                    fontSize: 14,
                                    color: CSAppColors.textPrimary,
                                  ),
                                ),
                                const SizedBox(height: 3),
                                Text(
                                  'Chấp nhận mọi vé đúng phòng, tự khớp theo suất trên vé',
                                  style: TextStyle(
                                    fontSize: 11,
                                    color: CSAppColors.muted,
                                  ),
                                ),
                              ],
                            ),
                          ),
                          if (_isAutoMode)
                            const Icon(
                              Icons.check_circle,
                              color: CSAppColors.primary,
                              size: 22,
                            ),
                        ],
                      ),
                    ),
                  ),
                  const SizedBox(height: 14),
                  Row(
                    children: [
                      Text(
                        'HOẶC KHÓA THEO SUẤT CHIẾU HÔM NAY:',
                        style: TextStyle(
                          fontSize: 11,
                          fontWeight: FontWeight.w700,
                          letterSpacing: 1.1,
                          color: CSAppColors.muted,
                        ),
                      ),
                      const SizedBox(width: 6),
                      Text(
                        '(${_toDateStr(DateTime.now()).split('-').reversed.join('/')})',
                        style: const TextStyle(
                          fontSize: 11,
                          fontWeight: FontWeight.w600,
                          color: CSAppColors.primary,
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 8),
                  Expanded(
                    child: _isLoadingShowtimes
                        ? const Center(child: CircularProgressIndicator())
                        : _availableShowtimes.isEmpty
                        ? Center(
                            child: Padding(
                              padding: const EdgeInsets.all(20),
                              child: Column(
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  Icon(
                                    Icons.event_busy,
                                    color: CSAppColors.muted,
                                    size: 36,
                                  ),
                                  const SizedBox(height: 8),
                                  Text(
                                    'Không có suất chiếu nào hôm nay cho phòng này',
                                    style: TextStyle(
                                      color: CSAppColors.muted,
                                      fontSize: 13,
                                    ),
                                    textAlign: TextAlign.center,
                                  ),
                                ],
                              ),
                            ),
                          )
                        : ListView.separated(
                            itemCount: _availableShowtimes.length,
                            separatorBuilder: (_, _) =>
                                const SizedBox(height: 8),
                            itemBuilder: (context, idx) {
                              final s = _availableShowtimes[idx];
                              final showId = '${s['show_id']}';
                              final movieName =
                                  '${s['movie_name'] ?? s['title'] ?? 'Suất chiếu'}';
                              final startTime = '${s['start_time'] ?? ''}';
                              final endTime = '${s['end_time'] ?? ''}';
                              final posterPath = (s['poster_path'] ?? '')
                                  .toString();
                              final posterUrl = _formatPosterUrl(posterPath);

                              final now = DateTime.now();
                              final priority = _getShowtimePriority(s, now);
                              final isScreening = priority == 0;
                              final isUpcoming = priority == 1;
                              final isFinished = priority == 2;

                              final isCurrent =
                                  !_isAutoMode &&
                                  (_activeShowId == showId ||
                                      (_activeShowId.contains('T') &&
                                          showId.contains('T') &&
                                          _activeShowId.split('T')[1] ==
                                              showId.split('T')[1]));

                              return Opacity(
                                opacity: isFinished ? 0.6 : 1.0,
                                child: InkWell(
                                  onTap: () {
                                    _selectShowtime(
                                      showId,
                                      movieName,
                                      isAuto: false,
                                    );
                                    Navigator.pop(sheetCtx);
                                  },
                                  borderRadius: BorderRadius.circular(10),
                                  child: Container(
                                    padding: const EdgeInsets.symmetric(
                                      horizontal: 12,
                                      vertical: 10,
                                    ),
                                    decoration: BoxDecoration(
                                      color: isCurrent
                                          ? CSAppColors.primary.withValues(
                                              alpha: 0.15,
                                            )
                                          : isScreening
                                          ? const Color(0xFF10B981)
                                                .withValues(alpha: 0.12)
                                          : CSAppColors.surfaceStrong,
                                      borderRadius: BorderRadius.circular(10),
                                      border: Border.all(
                                        color: isCurrent
                                            ? CSAppColors.primary
                                            : isScreening
                                            ? const Color(0xFF10B981)
                                            : CSAppColors.border,
                                        width: (isCurrent || isScreening)
                                            ? 1.5
                                            : 1,
                                      ),
                                    ),
                                    child: Row(
                                      children: [
                                        ClipRRect(
                                          borderRadius: BorderRadius.circular(
                                            6,
                                          ),
                                          child: Container(
                                            width: 36,
                                            height: 48,
                                            color: CSAppColors.border,
                                            child: posterUrl.isNotEmpty
                                                ? Image.network(
                                                    posterUrl,
                                                    fit: BoxFit.cover,
                                                    errorBuilder:
                                                        (
                                                          context,
                                                          error,
                                                          stackTrace,
                                                        ) => Center(
                                                          child: Icon(
                                                            Icons
                                                                .movie_outlined,
                                                            color: CSAppColors
                                                                .muted,
                                                            size: 18,
                                                          ),
                                                        ),
                                                  )
                                                : Center(
                                                    child: Icon(
                                                      Icons.movie_outlined,
                                                      color: CSAppColors.muted,
                                                      size: 18,
                                                    ),
                                                  ),
                                          ),
                                        ),
                                        const SizedBox(width: 10),
                                        Container(
                                          padding: const EdgeInsets.symmetric(
                                            horizontal: 8,
                                            vertical: 4,
                                          ),
                                          decoration: BoxDecoration(
                                            color: isCurrent
                                                ? CSAppColors.primary
                                                : isScreening
                                                ? const Color(0xFF10B981)
                                                : CSAppColors.border,
                                            borderRadius: BorderRadius.circular(
                                              6,
                                            ),
                                          ),
                                          child: Text(
                                            startTime.isNotEmpty
                                                ? startTime
                                                : showId.split('T').last,
                                            style: TextStyle(
                                              color: (isCurrent || isScreening)
                                                  ? Colors.white
                                                  : CSAppColors.textPrimary,
                                              fontWeight: FontWeight.bold,
                                              fontSize: 13,
                                            ),
                                          ),
                                        ),
                                        const SizedBox(width: 12),
                                        Expanded(
                                          child: Column(
                                            crossAxisAlignment:
                                                CrossAxisAlignment.start,
                                            children: [
                                              Row(
                                                children: [
                                                  Expanded(
                                                    child: Text(
                                                      movieName,
                                                      maxLines: 1,
                                                      overflow:
                                                          TextOverflow.ellipsis,
                                                      style: TextStyle(
                                                        fontWeight:
                                                            FontWeight.w600,
                                                        fontSize: 13,
                                                        color: CSAppColors
                                                            .textPrimary,
                                                      ),
                                                    ),
                                                  ),
                                                  if (isScreening) ...[
                                                    const SizedBox(width: 6),
                                                    Container(
                                                      padding:
                                                          const EdgeInsets.symmetric(
                                                            horizontal: 6,
                                                            vertical: 2,
                                                          ),
                                                      decoration: BoxDecoration(
                                                        color:
                                                            const Color(
                                                              0xFF10B981,
                                                            ).withValues(
                                                              alpha: 0.2,
                                                            ),
                                                        borderRadius:
                                                            BorderRadius.circular(
                                                              4,
                                                            ),
                                                        border: Border.all(
                                                          color: const Color(
                                                            0xFF10B981,
                                                          ),
                                                          width: 1,
                                                        ),
                                                      ),
                                                      child: const Text(
                                                        '🟢 ĐANG CHIẾU',
                                                        style: TextStyle(
                                                          fontSize: 9,
                                                          fontWeight:
                                                              FontWeight.w800,
                                                          color: Color(
                                                            0xFF10B981,
                                                          ),
                                                        ),
                                                      ),
                                                    ),
                                                  ] else if (isUpcoming) ...[
                                                    const SizedBox(width: 6),
                                                    Container(
                                                      padding:
                                                          const EdgeInsets.symmetric(
                                                            horizontal: 6,
                                                            vertical: 2,
                                                          ),
                                                      decoration: BoxDecoration(
                                                        color: CSAppColors
                                                            .primary
                                                            .withValues(
                                                              alpha: 0.15,
                                                            ),
                                                        borderRadius:
                                                            BorderRadius.circular(
                                                              4,
                                                            ),
                                                      ),
                                                      child: const Text(
                                                        'Sắp chiếu',
                                                        style: TextStyle(
                                                          fontSize: 9,
                                                          fontWeight:
                                                              FontWeight.w600,
                                                          color: CSAppColors
                                                              .primary,
                                                        ),
                                                      ),
                                                    ),
                                                  ] else if (isFinished) ...[
                                                    const SizedBox(width: 6),
                                                    Container(
                                                      padding:
                                                          const EdgeInsets.symmetric(
                                                            horizontal: 6,
                                                            vertical: 2,
                                                          ),
                                                      decoration: BoxDecoration(
                                                        color:
                                                            CSAppColors.border,
                                                        borderRadius:
                                                            BorderRadius.circular(
                                                              4,
                                                            ),
                                                      ),
                                                      child: Text(
                                                        'Đã kết thúc',
                                                        style: TextStyle(
                                                          fontSize: 9,
                                                          fontWeight:
                                                              FontWeight.w600,
                                                          color:
                                                              CSAppColors.muted,
                                                        ),
                                                      ),
                                                    ),
                                                  ],
                                                ],
                                              ),
                                              const SizedBox(height: 2),
                                              Text(
                                                endTime.isNotEmpty
                                                    ? 'Khung giờ: $startTime - $endTime'
                                                    : 'Mã suất: $showId',
                                                style: TextStyle(
                                                  fontSize: 11,
                                                  color: CSAppColors.muted,
                                                ),
                                              ),
                                            ],
                                          ),
                                        ),
                                        if (isCurrent)
                                          const Icon(
                                            Icons.check_circle,
                                            color: CSAppColors.primary,
                                            size: 20,
                                          ),
                                      ],
                                    ),
                                  ),
                                ),
                              );
                            },
                          ),
                  ),
                ],
              ),
            );
          },
        );
      },
    );
  }

  void _handleBarcode(BarcodeCapture capture) async {
    if (isProcessing) return;

    final List<Barcode> barcodes = capture.barcodes;
    for (final barcode in barcodes) {
      final code = barcode.rawValue;
      if (code != null) {
        setState(() => isProcessing = true);

        try {
          final Map<String, dynamic> data = jsonDecode(code);

          if (data['ticket'] == null ||
              data['room'] == null ||
              data['seat'] == null ||
              data['show'] == null) {
            _showResultBottomSheet(
              'LỖI DỮ LIỆU',
              type: CSScanResultType.invalid,
              title: 'MÃ KHÔNG HỢP LỆ',
              time: formatScanTime(DateTime.now()),
            );
            return;
          }

          final String ticketRoom = ApiClient.normalizeRoomId(
            '${data['room']}',
          );
          final String currentRoom = ApiClient.normalizeRoomId(_activeRoomId);

          if (ticketRoom != currentRoom) {
            _showResultBottomSheet(
              '${data["ticket"] ?? "KHÔNG RÕ"}',
              seat: '${data["seat"] ?? ""}',
              type: CSScanResultType.invalid,
              title: 'VÉ SAI PHÒNG',
              time: formatScanTime(DateTime.now()),
              customer:
                  'QR: ${_formatRoomName(data["room"]?.toString() ?? "")} - Cổng soát: ${_formatRoomName(currentRoom)}',
            );
            return;
          }

          // Kiểm tra Suất Chiếu
          final String ticketShow = '${data['show']}'.trim();
          final String ticketTime = ticketShow.contains('T')
              ? ticketShow.split('T')[1]
              : ticketShow;
          final String activeTime = _activeShowId.contains('T')
              ? _activeShowId.split('T')[1]
              : _activeShowId;

          bool isShowtimeValid = false;
          if (_isAutoMode || _activeShowId == 'all' || _activeShowId.isEmpty) {
            isShowtimeValid = true;
          } else {
            if (ticketShow == _activeShowId || ticketTime == activeTime) {
              isShowtimeValid = true;
            }
          }

          if (!isShowtimeValid) {
            _showResultBottomSheet(
              '${data["ticket"] ?? "KHÔNG RÕ"}',
              seat: '${data["seat"] ?? ""}',
              type: CSScanResultType.invalid,
              title: 'VÉ SAI SUẤT',
              time: formatScanTime(DateTime.now()),
              customer: 'QR: $ticketTime - Cổng soát: $activeTime',
            );
            return;
          }

          final String ticketId = '${data['ticket']}'.trim();
          final String seat = ApiClient.normalizeSeatCode('${data['seat']}');
          final String customer = '${data['customer'] ?? data['name'] ?? ''}';
          final String? sig = (data['sig'] ?? data['signature'])?.toString();
          final String tier = (data['tier']?.toString().isNotEmpty ?? false)
              ? data['tier'].toString().toUpperCase()
              : ApiClient.getSeatTier(seat);

          if (!ApiClient.canVerifyTicketQr) {
            _showResultBottomSheet(
              ticketId,
              seat: seat,
              type: CSScanResultType.invalid,
              title: 'CHƯA CÓ KHÓA KIỂM TRA VÉ',
              time: formatScanTime(DateTime.now()),
              customer: 'Kết nối mạng và đăng nhập lại để nhận khóa kiểm tra.',
            );
            return;
          }
          final isSigValid = await ApiClient.verifyTicketQrSignature(
            room: ticketRoom,
            show: ticketShow,
            ticket: ticketId,
            seat: seat,
            signature: sig,
          );
          if (!mounted) return;
          if (!isSigValid) {
            _showResultBottomSheet(
              ticketId,
              seat: seat,
              type: CSScanResultType.invalid,
              title: 'VÉ GIẢ MẠO (SAI CHỮ KÝ SỐ)',
              time: formatScanTime(DateTime.now()),
              customer: 'Mã QR thiếu chữ ký Ed25519 hợp lệ. Cần kiểm tra với quầy vé.',
            );
            return;
          }

          final actualShowToRecord = ticketShow.isNotEmpty
              ? ticketShow
              : _activeShowId;

          // 2. Kiểm tra trùng bằng lịch sử vĩnh viễn (anti-passback theo mã vé hoặc vị trí ghế)
          final previous =
              HiveService.findScanRecord(ticketId) ??
              HiveService.findScanRecordBySeat(
                currentRoom,
                actualShowToRecord,
                seat,
              );
          if (previous != null) {
            _showResultBottomSheet(
              ticketId,
              seat: seat,
              type: CSScanResultType.used,
              title: 'VÉ ĐÃ QUÉT',
              time: formatScanTime(previous.scannedAt),
              previousGate: 'Máy soát này · ${_formatRoomName(currentRoom)}',
            );
            return;
          }

          final now = DateTime.now();

          await HiveService.addScanRecord(
            ScanRecord(
              ticket: ticketId,
              room: currentRoom,
              seat: seat,
              show: actualShowToRecord,
              scannedAt: now,
            ),
          );
          final enrichedPayload = jsonEncode({
            ...data,
            'ticket': ticketId,
            'room': currentRoom,
            'seat': seat,
            'tier': tier,
            'show': actualShowToRecord,
            'sig': sig,
          });
          await HiveService.saveScannedTicket(enrichedPayload);

          ApiClient.syncTicketsToServer(currentRoom, actualShowToRecord).then((
            success,
          ) {
            if (success) {
              debugPrint("Đã bắn vé $ticketId lên server!");
              if (mounted && ApiClient.lastSyncConflicts.isNotEmpty) {
                final c = ApiClient.lastSyncConflicts.first;
                ScaffoldMessenger.of(context).showSnackBar(
                  SnackBar(
                    content: Text(
                      '⚠️ CẢNH BÁO QUÉT TRÙNG ĐA THIẾT BỊ: Ghế ${c["seat"] ?? seat} đã được quét bởi máy khác!',
                    ),
                    backgroundColor: CSAppColors.danger,
                    duration: const Duration(seconds: 5),
                  ),
                );
              }
            }
          });

          if (!mounted) return;
          setState(() {}); // cập nhật bộ đếm "Đã soát"

          final tierText = tier == 'VIP' ? 'Ghế VIP' : 'Ghế Thường';
          _showResultBottomSheet(
            ticketId,
            seat: '$seat ($tierText)',
            type: CSScanResultType.success,
            title: 'QUÉT THÀNH CÔNG',
            time: formatScanTime(now),
            customer: customer,
          );
        } catch (e) {
          if (!mounted) return;
          _showResultBottomSheet(
            'LỖI ĐỊNH DẠNG',
            type: CSScanResultType.invalid,
            title: 'MÃ KHÔNG HỢP LỆ',
            time: formatScanTime(DateTime.now()),
          );
        }
      }
    }
  }

  void _showResultBottomSheet(
    String ticketCode, {
    String seat = '',
    CSScanResultType type = CSScanResultType.success,
    String title = 'Soát vé thành công',
    String time = '',
    String customer = '',
    String previousGate = '',
  }) {
    final movie = _movie;
    showModalBottomSheet(
      context: context,
      useRootNavigator: true,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (sheetContext) {
        final bottomInset = MediaQuery.of(sheetContext).viewPadding.bottom;
        return Padding(
          padding: EdgeInsets.only(bottom: 88 + bottomInset),
          child: CSScanResultView(
            result: CSMockScanResult(
              type: type,
              title: title,
              seat: seat,
              quantity: '1 vé',
              customer: customer,
              ticketCode: ticketCode,
              usedAt: time,
              previousGate: previousGate,
              scanned: _scannedCount,
              total: movie.capacity,
            ),
            movie: movie,
            onScanNext: () => Navigator.pop(sheetContext),
          ),
        );
      },
    ).then((_) {
      Future.delayed(const Duration(seconds: 2), () {
        if (mounted) setState(() => isProcessing = false);
      });
    });
  }

  void _toggleFlash() {
    _controller.toggleTorch();
  }

  Future<void> _syncPendingTickets() async {
    if (_isSyncingTickets || isProcessing) return;

    final pending = HiveService.getPendingTicketsCount();
    if (pending == 0) {
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(const SnackBar(content: Text('Không có vé chờ đồng bộ.')));
      return;
    }

    setState(() => _isSyncingTickets = true);
    try {
      await ApiClient.syncTicketsToServer(_activeRoomId, _activeShowId);
      if (!mounted) return;

      final remaining = HiveService.getPendingTicketsCount();
      final String message;
      final Color color;
      if (remaining == 0) {
        message = 'Đã đồng bộ vé lên máy chủ.';
        color = CSAppColors.success;
      } else if (remaining < pending) {
        message = 'Còn $remaining vé chờ đồng bộ. Bạn có thể thử lại.';
        color = CSAppColors.primary;
      } else {
        message = ApiClient.lastTicketSyncError ??
            'Chưa thể đồng bộ vé. Kiểm tra kết nối rồi thử lại.';
        color = CSAppColors.danger;
      }
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(SnackBar(content: Text(message), backgroundColor: color));
    } finally {
      if (mounted) setState(() => _isSyncingTickets = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final actionStyle = OutlinedButton.styleFrom(
      backgroundColor: CSAppColors.surface,
      side: BorderSide(color: CSAppColors.border),
      minimumSize: const Size(0, 48),
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 12),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
    );
    return Scaffold(
      backgroundColor: Colors.black,
      body: Stack(
        children: [
          MobileScanner(controller: _controller, onDetect: _handleBarcode),
          _ScannerOverlay(),

          // Thanh điều hướng & chọn suất chiếu trên đỉnh
          Positioned(
            top: 40,
            left: 12,
            right: 12,
            child: Row(
              children: [
                if (Navigator.canPop(context))
                  IconButton(
                    icon: const Icon(Icons.arrow_back, color: Colors.white),
                    onPressed: () => Navigator.maybePop(context),
                  )
                else
                  Container(
                    width: 38,
                    height: 38,
                    decoration: BoxDecoration(
                      color: Colors.black.withValues(alpha: 0.55),
                      shape: BoxShape.circle,
                    ),
                    child: const Icon(
                      Icons.qr_code_scanner,
                      color: CSAppColors.primary,
                      size: 20,
                    ),
                  ),
                const SizedBox(width: 8),
                Expanded(
                  child: InkWell(
                    onTap: _openShowtimePickerModal,
                    borderRadius: BorderRadius.circular(22),
                    child: Container(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 14,
                        vertical: 8,
                      ),
                      decoration: BoxDecoration(
                        color: Colors.black.withValues(alpha: 0.72),
                        borderRadius: BorderRadius.circular(22),
                        border: Border.all(
                          color: CSAppColors.primary.withValues(alpha: 0.75),
                          width: 1.2,
                        ),
                        boxShadow: [
                          BoxShadow(
                            color: CSAppColors.primary.withValues(alpha: 0.2),
                            blurRadius: 8,
                            spreadRadius: 1,
                          ),
                        ],
                      ),
                      child: Row(
                        mainAxisSize: MainAxisSize.min,
                        mainAxisAlignment: MainAxisAlignment.center,
                        children: [
                          const Icon(
                            Icons.meeting_room_outlined,
                            color: CSAppColors.primary,
                            size: 16,
                          ),
                          const SizedBox(width: 6),
                          Flexible(
                            child: Text(
                              _getHeaderTitle(),
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: const TextStyle(
                                color: Colors.white,
                                fontSize: 13,
                                fontWeight: FontWeight.w600,
                              ),
                            ),
                          ),
                          const SizedBox(width: 4),
                          const Icon(
                            Icons.arrow_drop_down,
                            color: Colors.white70,
                            size: 20,
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
                const SizedBox(width: 8),
                Container(
                  width: 38,
                  height: 38,
                  decoration: BoxDecoration(
                    color: Colors.black.withValues(alpha: 0.55),
                    shape: BoxShape.circle,
                  ),
                  child: IconButton(
                    padding: EdgeInsets.zero,
                    icon: const Icon(
                      Icons.flash_on,
                      color: Colors.white,
                      size: 20,
                    ),
                    onPressed: _toggleFlash,
                  ),
                ),
              ],
            ),
          ),

          if (isProcessing) const Center(child: CircularProgressIndicator()),

          Positioned(
            bottom: 0,
            left: 0,
            right: 0,
            child: Container(
              padding: const EdgeInsets.fromLTRB(20, 16, 20, 126),
              decoration: BoxDecoration(
                color: CSAppColors.background,
                borderRadius: const BorderRadius.vertical(
                  top: Radius.circular(24),
                ),
              ),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Text(
                    'Đưa mã QR vào khung hình',
                    style: TextStyle(
                      fontSize: 15.5,
                      fontWeight: FontWeight.bold,
                      color: CSAppColors.textPrimary,
                    ),
                  ),
                  const SizedBox(height: 12),
                  CSAppCard(
                    child: Row(
                      mainAxisAlignment: MainAxisAlignment.spaceAround,
                      children: [
                        _StatItem(
                          value: '$_scannedCount',
                          label: 'Đã soát',
                          color: CSAppColors.primary,
                        ),
                        Container(
                          width: 1,
                          height: 30,
                          color: CSAppColors.border,
                        ),
                        _StatItem(
                          value: '${_movie.capacity}',
                          label: 'Tổng vé',
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(height: 12),
                  Row(
                    children: [
                      Expanded(
                        child: OutlinedButton.icon(
                          onPressed: () async {
                            await Navigator.push(
                              context,
                              MaterialPageRoute(
                                builder: (_) => CSScanHistoryScreen(
                                  roomId: _activeRoomId,
                                  showId: _isAutoMode ? '' : _activeShowId,
                                ),
                              ),
                            );
                            if (mounted) setState(() {});
                          },
                          icon: const Icon(Icons.history, size: 18),
                          label: const Text('Lịch sử vé'),
                          style: actionStyle.copyWith(
                            foregroundColor: WidgetStatePropertyAll(
                              CSAppColors.textPrimary,
                            ),
                          ),
                        ),
                      ),
                      const SizedBox(width: 8),
                      Expanded(
                        child: OutlinedButton.icon(
                          onPressed: _isSyncingTickets || isProcessing
                              ? null
                              : _syncPendingTickets,
                          icon: _isSyncingTickets
                              ? const SizedBox(
                                  width: 18,
                                  height: 18,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                  ),
                                )
                              : const Icon(Icons.sync, size: 18),
                          label: Text(
                            _isSyncingTickets ? 'Đang đồng bộ' : 'Đồng bộ',
                          ),
                          style: actionStyle.copyWith(
                            foregroundColor: WidgetStatePropertyAll(
                              CSAppColors.primary,
                            ),
                          ),
                        ),
                      ),
                    ],
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _ScannerOverlay extends StatelessWidget {
  @override
  Widget build(BuildContext context) {
    return LayoutBuilder(
      builder: (context, constraints) {
        final double width = constraints.maxWidth;
        final double scanArea = width * 0.66;

        return Stack(
          children: [
            Container(
              decoration: ShapeDecoration(
                shape: _ScannerHoleShape(
                  holeSize: Size(scanArea, scanArea),
                  verticalOffset: -52,
                ),
              ),
            ),
            Align(
              alignment: Alignment.center,
              child: Transform.translate(
                offset: const Offset(0, -52),
                child: Container(
                  width: scanArea,
                  height: scanArea,
                  decoration: BoxDecoration(
                    border: Border.all(color: CSAppColors.primary, width: 2.2),
                    borderRadius: BorderRadius.circular(14),
                  ),
                ),
              ),
            ),
          ],
        );
      },
    );
  }
}

class _ScannerHoleShape extends ShapeBorder {
  final Size holeSize;
  final double verticalOffset;

  const _ScannerHoleShape({required this.holeSize, this.verticalOffset = 0});

  @override
  EdgeInsetsGeometry get dimensions => EdgeInsets.zero;

  @override
  Path getInnerPath(Rect rect, {TextDirection? textDirection}) => Path();

  @override
  Path getOuterPath(Rect rect, {TextDirection? textDirection}) {
    final holeRect = Rect.fromCenter(
      center: rect.center.translate(0, verticalOffset),
      width: holeSize.width,
      height: holeSize.height,
    );
    return Path()
      ..addRect(rect)
      ..addRRect(RRect.fromRectAndRadius(holeRect, const Radius.circular(14)))
      ..fillType = PathFillType.evenOdd;
  }

  @override
  void paint(Canvas canvas, Rect rect, {TextDirection? textDirection}) {
    final paint = Paint()
      ..color = Colors.black.withValues(alpha: 0.5)
      ..style = PaintingStyle.fill;
    canvas.drawPath(getOuterPath(rect), paint);
  }

  @override
  ShapeBorder scale(double t) => this;
}

class _StatItem extends StatelessWidget {
  final String value;
  final String label;
  final Color? color;

  const _StatItem({required this.value, required this.label, this.color});

  @override
  Widget build(BuildContext context) {
    return Column(
      children: [
        Text(
          value,
          style: TextStyle(
            fontSize: 20,
            fontWeight: FontWeight.bold,
            color: color ?? CSAppColors.textPrimary,
          ),
        ),
        Text(label, style: TextStyle(fontSize: 12, color: CSAppColors.muted)),
      ],
    );
  }
}
