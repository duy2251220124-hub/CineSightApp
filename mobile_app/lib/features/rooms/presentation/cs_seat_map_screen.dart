import 'dart:async';
import 'dart:convert';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';

import 'package:mobile_app/theme/app_theme.dart';
import 'package:mobile_app/core/network/api_client.dart';
import 'package:mobile_app/core/utils/room_utils.dart';
import 'package:mobile_app/core/utils/show_id_utils.dart';
import 'package:mobile_app/core/widgets/cs_app_card.dart';
import 'package:mobile_app/core/widgets/cs_primary_button.dart';
import 'package:mobile_app/core/widgets/cs_screen_header.dart';
import 'package:mobile_app/features/rooms/presentation/widgets/cs_seat_map.dart';
import 'package:mobile_app/features/alerts/presentation/cs_damaged_seat_screen.dart';
import 'package:mobile_app/features/alerts/presentation/cs_add_incident_screen.dart';
import 'package:mobile_app/features/alerts/presentation/cs_warning_detail_screen.dart';

class CSSeatMapScreen extends StatefulWidget {
  final String roomId;
  final String showId;
  final VoidCallback? onReportDamagedSeat;
  final void Function(String roomId, String showId, String movieTitle)?
  onGoToScanner;
  final VoidCallback? onGoToWarnings;

  const CSSeatMapScreen({
    super.key,
    required this.roomId,
    required this.showId,
    this.onReportDamagedSeat,
    this.onGoToScanner,
    this.onGoToWarnings,
  });

  @override
  State<CSSeatMapScreen> createState() => _CSSeatMapScreenState();
}

class _CSSeatMapScreenState extends State<CSSeatMapScreen> {
  int get _totalSeats =>
      _cleanRoomId.toLowerCase().contains('room3') || _cleanRoomId.contains('3')
      ? 132
      : 136;

  bool _isLoading = true;
  String? _seatStatusError;
  int _seatStatusRequest = 0;
  late String _cleanRoomId;
  String _selectedShowId = '';
  String _selectedMovieTitle = '';
  List<Map<String, dynamic>> _roomShowtimes = [];

  List<String> _occupiedSeats = [];
  final Set<String> _reportedSeats = {};
  List<String> _warningSeats = [];
  final Map<String, Map<String, dynamic>> _alertByNormSeat = {};

  bool _isScanningAi = false;
  int _scanCooldownRemaining = 0;
  Timer? _cooldownTimer;
  Map<String, dynamic>? _lastAiScanResult;
  String _lastAiScanShowId = '';

  static String _normSeatKey(String code) {
    final m = RegExp(r'^([a-zA-Z]+)\s*0*(\d+)$').firstMatch(code.trim());
    if (m != null) {
      return '${m.group(1)!.toUpperCase()}${int.parse(m.group(2)!)}';
    }
    return code.trim().toUpperCase();
  }

  @override
  void initState() {
    super.initState();
    _cleanRoomId = widget.roomId.replaceAll('seats_config_', '').trim();
    if (widget.showId.isNotEmpty &&
        widget.showId != 'auto' &&
        widget.showId != 'all') {
      _selectedShowId = widget.showId;
    }
    _syncScanCooldownFromShared();
    _syncServerScanCooldown();
    _initRoomData();
  }

  @override
  void dispose() {
    _cooldownTimer?.cancel();
    super.dispose();
  }

  Future<void> _syncServerScanCooldown() async {
    await ApiClient.syncRoomScanStatus(_cleanRoomId);
    if (mounted) {
      setState(() {
        _syncScanCooldownFromShared();
      });
    }
  }

  void _syncScanCooldownFromShared() {
    final rem = ApiClient.getEffectiveScanCooldownSeconds(_cleanRoomId);
    _scanCooldownRemaining = rem;
    if (rem > 0) {
      _cooldownTimer ??= Timer.periodic(const Duration(seconds: 1), (timer) {
        if (!mounted) {
          timer.cancel();
          _cooldownTimer = null;
          return;
        }
        final nextRem = ApiClient.getEffectiveScanCooldownSeconds(_cleanRoomId);
        setState(() {
          _scanCooldownRemaining = nextRem;
        });
        if (nextRem <= 0) {
          timer.cancel();
          _cooldownTimer = null;
        }
      });
    } else {
      _cooldownTimer?.cancel();
      _cooldownTimer = null;
    }
  }

  Future<void> _handleManualAiScan() async {
    if (_isScanningAi || _scanCooldownRemaining > 0) return;

    final messenger = ScaffoldMessenger.of(context);
    if (_selectedShowId.isEmpty ||
        _selectedShowId == 'auto' ||
        _selectedShowId == 'all') {
      messenger.hideCurrentSnackBar();
      messenger.showSnackBar(
        const SnackBar(
          content: Text('Vui lòng chọn suất chiếu cụ thể trước khi quét AI.'),
          backgroundColor: CSAppColors.warning,
        ),
      );
      return;
    }

    setState(() => _isScanningAi = true);
    final res = await ApiClient.triggerRoomAiScan(
      _cleanRoomId,
      _selectedShowId,
    );
    if (!mounted) return;

    setState(() {
      _isScanningAi = false;
      _syncScanCooldownFromShared();
    });

    if (res['success'] == true && res['data'] is Map) {
      final data = Map<String, dynamic>.from(res['data'] as Map);
      final summary = (data['summary'] is Map)
          ? Map<String, dynamic>.from(data['summary'] as Map)
          : <String, dynamic>{};
      final alerts = (data['alerts'] is Map)
          ? Map<String, dynamic>.from(data['alerts'] as Map)
          : <String, dynamic>{};

      final detectedPeople = summary['total_detected_people'] ?? 0;
      final tapACount = (summary['tap_A_from_app'] as List?)?.length ?? 0;
      final illegalCount = (alerts['illegal_occupants'] as List?)?.length ?? 0;
      final missingCount = (alerts['missing_guests'] as List?)?.length ?? 0;
      final totalViolations = illegalCount + missingCount;

      setState(() {
        _lastAiScanResult = data;
        _lastAiScanShowId = _selectedShowId;
      });

      await _loadSeatStatus();
      if (!mounted) return;

      messenger.hideCurrentSnackBar();
      messenger.showSnackBar(
        SnackBar(
          behavior: SnackBarBehavior.floating,
          margin: const EdgeInsets.fromLTRB(12, 0, 12, 86),
          backgroundColor: totalViolations > 0
              ? CSAppColors.danger
              : CSAppColors.success,
          duration: const Duration(seconds: 5),
          content: Text(
            totalViolations > 0
                ? 'Đã lưu vào Cảnh báo ("Kết quả của bạn"): $detectedPeople người • $tapACount vé • $totalViolations ghế lệch'
                : 'Quét AI xong: $detectedPeople người • $tapACount vé • Khớp hoàn toàn!',
            style: const TextStyle(fontWeight: FontWeight.w600, fontSize: 12.5),
          ),
          action: (totalViolations > 0 && widget.onGoToWarnings != null)
              ? SnackBarAction(
                  label: 'XEM NGAY',
                  textColor: Colors.amberAccent,
                  onPressed: widget.onGoToWarnings!,
                )
              : null,
        ),
      );
    } else {
      final isCooldown = res['isCooldown'] == true;
      messenger.hideCurrentSnackBar();
      messenger.showSnackBar(
        SnackBar(
          behavior: SnackBarBehavior.floating,
          margin: const EdgeInsets.fromLTRB(12, 0, 12, 86),
          backgroundColor: isCooldown
              ? CSAppColors.warning
              : CSAppColors.danger,
          content: Text(
            res['error']?.toString() ?? 'Không thể quét AI lúc này.',
          ),
        ),
      );
    }
  }

  DateTime? _parseShowTime(Map<String, dynamic> s, String field) {
    final raw = s[field]?.toString() ?? '';
    if (raw.isNotEmpty) {
      final dt = DateTime.tryParse(raw);
      if (dt != null) return dt.toLocal();
    }
    final showId = s['show_id']?.toString() ?? '';
    if (showId.contains('T')) {
      final dt = DateTime.tryParse(showId);
      if (dt != null) {
        return field == 'end_at' ? dt.add(const Duration(minutes: 120)) : dt;
      }
    }
    return null;
  }

  bool _isShowEnded(Map<String, dynamic> s, DateTime now) {
    final end = _parseShowTime(s, 'end_at');
    return end != null && end.isBefore(now);
  }

  bool _isShowOngoing(Map<String, dynamic> s, DateTime now) {
    final start = _parseShowTime(s, 'start_at');
    final end = _parseShowTime(s, 'end_at');
    if (start == null || end == null) return false;
    return !start.isAfter(now) && end.isAfter(now);
  }

  Future<void> _initRoomData() async {
    setState(() => _isLoading = true);

    try {
      final now = DateTime.now();
      final todayStr =
          '${now.year.toString().padLeft(4, '0')}-${now.month.toString().padLeft(2, '0')}-${now.day.toString().padLeft(2, '0')}';
      final targetDate =
          (_selectedShowId.contains('T') && _selectedShowId.length >= 10)
          ? _selectedShowId.substring(0, 10)
          : todayStr;

      var rawShows = await ApiClient.fetchShowtimes(
        roomId: _cleanRoomId,
        date: targetDate,
      );
      if (rawShows.isEmpty && targetDate != todayStr) {
        rawShows = await ApiClient.fetchShowtimes(
          roomId: _cleanRoomId,
          date: todayStr,
        );
      }

      final parsedShows = rawShows
          .map<Map<String, dynamic>>((e) => Map<String, dynamic>.from(e as Map))
          .toList();

      _roomShowtimes = parsedShows;

      if (_roomShowtimes.isNotEmpty) {
        Map<String, dynamic> matched = {};
        if (_selectedShowId.isNotEmpty) {
          matched = _roomShowtimes.firstWhere(
            (s) => '${s['show_id']}' == _selectedShowId,
            orElse: () => {},
          );
        }
        // Ưu tiên tự động chọn suất ĐANG CHIẾU -> suất SẮP CHIẾU gần nhất -> tránh chọn nhầm suất sáng đã kết thúc
        if (matched.isEmpty) {
          matched = _roomShowtimes.firstWhere(
            (s) => _isShowOngoing(s, now),
            orElse: () => {},
          );
        }
        if (matched.isEmpty) {
          matched = _roomShowtimes.firstWhere(
            (s) => !_isShowEnded(s, now),
            orElse: () => {},
          );
        }
        if (matched.isEmpty) {
          matched = _roomShowtimes.last;
        }
        _selectedShowId = '${matched['show_id'] ?? ''}';
        _selectedMovieTitle =
            '${matched['movie_name'] ?? matched['title'] ?? ''}';
      }
    } catch (_) {
      // Bỏ qua lỗi mạng tạm thời
    }

    await _loadSeatStatus();
  }

  Future<void> _loadSeatStatus() async {
    if (!mounted) return;
    final request = ++_seatStatusRequest;
    final showId = _selectedShowId;
    setState(() {
      _isLoading = true;
      _seatStatusError = null;
    });

    List<String> occupied = [];
    try {
      if (showId.isNotEmpty && showId != 'auto' && showId != 'all') {
        occupied = await ApiClient.fetchScannedSeatIds(_cleanRoomId, showId);
      }
    } catch (error) {
      if (!mounted || request != _seatStatusRequest) return;
      final status = error is DioException ? error.response?.statusCode : null;
      setState(() {
        _isLoading = false;
        _seatStatusError = switch (status) {
          401 => 'Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.',
          403 => 'Tài khoản chưa có quyền xem số ghế đã soát.',
          404 => 'Suất chiếu không còn trong lịch. Hãy chọn suất khác.',
          _ => 'Chưa tải được trạng thái ghế. Vui lòng thử lại.',
        };
      });
      return;
    }
    if (!mounted || request != _seatStatusRequest) return;

    final incidents = await ApiClient.getIncidents(
      roomId: _cleanRoomId,
      status: 'open',
    );
    final reported = <String>{};
    for (var inc in incidents) {
      if (inc['category'] == 'seat_damage' && inc['seat_ids'] != null) {
        final rawSeats = inc['seat_ids'];
        if (rawSeats is List) {
          for (var s in rawSeats) {
            reported.add(s.toString().trim());
          }
        } else if (rawSeats is String && rawSeats.trim().isNotEmpty) {
          try {
            final parsed = jsonDecode(rawSeats);
            if (parsed is List) {
              for (var s in parsed) {
                reported.add(s.toString().trim());
              }
            }
          } catch (_) {
            for (var s in rawSeats.split(RegExp(r'[,; ]+'))) {
              if (s.trim().isNotEmpty) reported.add(s.trim());
            }
          }
        }
      }
    }

    final alerts = await ApiClient.fetchAlerts(roomId: _cleanRoomId);
    final warnings = <String>{};
    final alertMap = <String, Map<String, dynamic>>{};
    for (var a in alerts) {
      if (a is! Map) continue;
      if (showId.isNotEmpty &&
          a['show_id'] != null &&
          a['show_id'].toString() != showId) {
        continue;
      }
      final atype = a['alert_type']?.toString() ?? '';
      if (atype == 'over_capacity' || atype == 'suspected_phone_usage') continue;
      final alertCopy = Map<String, dynamic>.from(a);
      if (a['seat_ids'] != null && a['seat_ids'] is List) {
        for (var s in a['seat_ids']) {
          final seatStr = s.toString().trim();
          if (seatStr.isNotEmpty) {
            warnings.add(seatStr);
            alertMap[_normSeatKey(seatStr)] = alertCopy;
          }
        }
      } else if (a['seat_id'] != null) {
        final seatStr = a['seat_id'].toString().trim();
        if (seatStr.isNotEmpty) {
          warnings.add(seatStr);
          alertMap[_normSeatKey(seatStr)] = alertCopy;
        }
      }
    }

    if (mounted && request == _seatStatusRequest) {
      setState(() {
        _occupiedSeats = occupied;
        _reportedSeats
          ..clear()
          ..addAll(reported);
        _warningSeats = warnings.toList();
        _alertByNormSeat
          ..clear()
          ..addAll(alertMap);
        _isLoading = false;
      });
    }
  }

  Future<void> _handleReportDamagedSeatFlow() async {
    if (widget.onReportDamagedSeat != null) {
      widget.onReportDamagedSeat!();
      return;
    }

    await Navigator.push(
      context,
      MaterialPageRoute(
        builder: (damagedCtx) => CSDamagedSeatScreen(
          roomId: _cleanRoomId,
          onAddPhoto: (selectedSeats) async {
            await Navigator.push(
              damagedCtx,
              MaterialPageRoute(
                builder: (addCtx) => CSAddIncidentScreen(
                  reportedSeats: selectedSeats,
                  roomId: _cleanRoomId,
                  showId: _selectedShowId.isNotEmpty ? _selectedShowId : null,
                  initialCategory: 'seat_damage',
                  onIncidentAdded: () {
                    Navigator.pop(addCtx);
                    Navigator.pop(damagedCtx);
                  },
                ),
              ),
            );
          },
        ),
      ),
    );

    if (mounted) {
      await _loadSeatStatus();
    }
  }

  String _formatShowLabel(Map<String, dynamic> s) {
    final start =
        s['start_time']?.toString() ??
        (s['show_id']?.toString().contains('T') == true
            ? s['show_id'].toString().split('T')[1]
            : s['show_id']?.toString() ?? '');
    final movie = s['movie_name']?.toString() ?? s['title']?.toString() ?? '';
    return movie.isNotEmpty ? '$start · $movie' : start;
  }

  String _formatFriendlyShowId(String raw) {
    if (raw.isEmpty) return 'Chưa chọn';
    if (raw.contains('T')) {
      final parts = raw.split('T');
      final datePart = parts[0];
      final timePart = parts.length > 1 ? parts[1] : '';
      final d = datePart.split('-');
      if (d.length == 3) {
        return '$timePart (${d[2]}/${d[1]}/${d[0]})';
      }
      return timePart;
    }
    return raw;
  }

  @override
  Widget build(BuildContext context) {
    final int percentage = ((_occupiedSeats.length / _totalSeats) * 100)
        .round()
        .clamp(0, 100);
    final title = formatRoomName(_cleanRoomId);

    return Scaffold(
      backgroundColor: CSAppColors.background,
      body: SafeArea(
        bottom: false,
        child: RefreshIndicator(
          onRefresh: _loadSeatStatus,
          child: ListView(
            padding: const EdgeInsets.fromLTRB(10, 0, 10, 125),
            children: [
              CSScreenHeader(
                title: 'Sơ đồ ghế - $title',
                subtitle:
                    'Tổng $_totalSeats ghế · Chạm suất chiếu bên dưới để xem trạng thái',
                trailingIcon: Icons.refresh,
                onTrailing: _loadSeatStatus,
              ),

              // Bộ chọn suất chiếu trong phòng
              if (_roomShowtimes.isNotEmpty) ...[
                SizedBox(
                  height: 36,
                  child: ListView.separated(
                    scrollDirection: Axis.horizontal,
                    itemCount: _roomShowtimes.length,
                    separatorBuilder: (_, _) => const SizedBox(width: 6),
                    itemBuilder: (context, idx) {
                      final s = _roomShowtimes[idx];
                      final sId = '${s['show_id'] ?? ''}';
                      final isSelected = sId == _selectedShowId;
                      return ChoiceChip(
                        label: Text(
                          _formatShowLabel(s),
                          style: TextStyle(
                            fontSize: 11,
                            fontWeight: FontWeight.w600,
                            color: isSelected
                                ? Colors.white
                                : CSAppColors.muted,
                          ),
                        ),
                        selected: isSelected,
                        selectedColor: CSAppColors.primary,
                        backgroundColor: CSAppColors.surface,
                        side: BorderSide(
                          color: isSelected
                              ? CSAppColors.primary
                              : CSAppColors.border,
                        ),
                        onSelected: (_) {
                          setState(() {
                            _selectedShowId = sId;
                            _selectedMovieTitle =
                                '${s['movie_name'] ?? s['title'] ?? ''}';
                          });
                          CSActiveShowtime.update(
                            roomId: _cleanRoomId,
                            showId: _selectedShowId,
                            movieTitle: _selectedMovieTitle,
                          );
                          _loadSeatStatus();
                        },
                      );
                    },
                  ),
                ),
                const SizedBox(height: 10),
              ],

              CSAppCard(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      _selectedMovieTitle.isNotEmpty
                          ? _selectedMovieTitle
                          : 'Suất chiếu hiện tại',
                      style: TextStyle(
                        fontWeight: FontWeight.w700,
                        fontSize: 15,
                        color: CSAppColors.textPrimary,
                      ),
                    ),
                    const SizedBox(height: 4),
                    Text(
                      'Suất chiếu: ${_formatFriendlyShowId(_selectedShowId)}  |  $title',
                      style: TextStyle(
                        color: CSAppColors.muted,
                        fontSize: 11.5,
                      ),
                    ),
                    const SizedBox(height: 8),
                    if (!_isLoading && _seatStatusError == null && _selectedShowId.isNotEmpty) Row(
                      children: [
                        Expanded(
                          child: ClipRRect(
                            borderRadius: BorderRadius.circular(4),
                            child: LinearProgressIndicator(
                              value: percentage / 100,
                              backgroundColor: CSAppColors.border,
                              color: CSAppColors.primary,
                              minHeight: 6,
                            ),
                          ),
                        ),
                        const SizedBox(width: 8),
                        Text(
                          '$percentage% (${_occupiedSeats.length}/$_totalSeats)',
                          style: const TextStyle(
                            fontSize: 11.5,
                            color: CSAppColors.primary,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                      ],
                    ),
                  ],
                ),
              ),

              const SizedBox(height: 10),

              // Ghi chú màu ghế trực quan — CĂN GIỮA CÂN ĐỐI HOÀN HẢO
              Container(
                width: double.infinity,
                padding: const EdgeInsets.symmetric(
                  vertical: 8,
                  horizontal: 10,
                ),
                decoration: BoxDecoration(
                  color: CSAppColors.surface,
                  borderRadius: BorderRadius.circular(8),
                  border: Border.all(
                    color: CSAppColors.border,
                  ),
                ),
                alignment: Alignment.center,
                child: Wrap(
                  alignment: WrapAlignment.center,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  spacing: 16,
                  runSpacing: 8,
                  children: [
                    _SeatLegendItem(
                      color: CSAppColors.seatEmpty,
                      label: 'Còn trống',
                    ),
                    const _SeatLegendItem(
                      color: CSAppColors.primary,
                      label: 'Đã soát vé',
                    ),
                    const _SeatLegendItem(
                      color: CSAppColors.warning,
                      label: 'Báo hỏng',
                    ),
                    const _SeatLegendItem(
                      color: CSAppColors.danger,
                      label: 'Cảnh báo AI',
                    ),
                  ],
                ),
              ),

              const SizedBox(height: 10),

              CSAppCard(
                child: Column(
                  children: [
                    if (_isLoading)
                      const Padding(
                            padding: EdgeInsets.symmetric(vertical: 40),
                            child: Center(child: CircularProgressIndicator()),
                      )
                    else if (_seatStatusError != null) ...[
                      Text(_seatStatusError!, textAlign: TextAlign.center),
                      TextButton(
                        onPressed: _loadSeatStatus,
                        child: const Text('Tải lại trạng thái ghế'),
                      ),
                    ] else
                      CSSeatMap(
                            roomId: _cleanRoomId,
                            showWarnings: true,
                            occupiedSeats: _occupiedSeats,
                            warningSeats: _warningSeats,
                            brokenSeats: _reportedSeats.toList(),
                            reportedSeats: _reportedSeats,
                            onSeatTapped: (seatId) async {
                              final matchedWarning =
                                  _alertByNormSeat[_normSeatKey(seatId)];
                              if (matchedWarning != null) {
                                final res = await Navigator.push(
                                  context,
                                  MaterialPageRoute(
                                    builder: (_) => CSWarningDetailScreen(
                                      alertId: matchedWarning['id'] ?? 1,
                                      alertData: matchedWarning,
                                      onResolved: _loadSeatStatus,
                                    ),
                                  ),
                                );
                                if (res == true && mounted) {
                                  await _loadSeatStatus();
                                }
                                return;
                              }

                              ScaffoldMessenger.of(context)
                                  .hideCurrentSnackBar();
                              final isOcc = _occupiedSeats.any(
                                (seat) => _normSeatKey(seat) == _normSeatKey(seatId),
                              );
                              final isRep = _reportedSeats.contains(seatId);
                              final isWarn = _warningSeats.contains(seatId);

                              String statusText = 'Ghế trống';
                              if (isWarn) {
                                statusText = '⚠️ Cảnh báo bất thường AI';
                              } else if (isRep) {
                                statusText = '🛠️ Đã báo hỏng / Đang bảo trì';
                              } else if (isOcc) {
                                statusText = '✅ Đã soát vé hợp lệ';
                              }

                              ScaffoldMessenger.of(context).showSnackBar(
                                SnackBar(
                                  behavior: SnackBarBehavior.floating,
                                  margin: const EdgeInsets.fromLTRB(
                                    12,
                                    0,
                                    12,
                                    86,
                                  ),
                                  content: Text(
                                    'Vị trí: $seatId · $statusText',
                                  ),
                                  duration: const Duration(seconds: 2),
                                ),
                              );
                            },
                          ),
                  ],
                ),
              ),

              const SizedBox(height: 14),
              if (_lastAiScanResult != null &&
                  _lastAiScanShowId == _selectedShowId) ...[
                _buildAiScanResultCard(),
                const SizedBox(height: 10),
              ],
              _buildAiScanButton(),
              const SizedBox(height: 10),
              Row(
                children: [
                  Expanded(
                    child: CSPrimaryButton(
                      label: 'Báo ghế hư',
                      icon: Icons.report_problem_outlined,
                      onPressed: _handleReportDamagedSeatFlow,
                    ),
                  ),
                  if (widget.onGoToScanner != null) ...[
                    const SizedBox(width: 10),
                    Expanded(
                      child: OutlinedButton.icon(
                        onPressed: () {
                          widget.onGoToScanner!(
                            _cleanRoomId,
                            _selectedShowId.isNotEmpty
                                ? _selectedShowId
                                : 'auto',
                            _selectedMovieTitle,
                          );
                        },
                        icon: const Icon(Icons.qr_code_scanner, size: 18),
                        label: const Text('Soát vé'),
                        style: OutlinedButton.styleFrom(
                          foregroundColor: CSAppColors.primary,
                          side: const BorderSide(color: CSAppColors.primary),
                          minimumSize: const Size(double.infinity, 48),
                          shape: RoundedRectangleBorder(
                            borderRadius: BorderRadius.circular(10),
                          ),
                        ),
                      ),
                    ),
                  ],
                ],
              ),
              const SizedBox(height: 16),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildAiScanButton() {
    final bool isCoolingDown = !_isScanningAi && _scanCooldownRemaining > 0;
    final bool isDisabled = _isScanningAi || isCoolingDown;
    const Color aiAccent = Color(0xFF0284C7);

    return AnimatedOpacity(
      opacity: isCoolingDown ? 0.52 : 1.0,
      duration: const Duration(milliseconds: 220),
      child: SizedBox(
        width: double.infinity,
        height: 48,
        child: ElevatedButton.icon(
          onPressed: isDisabled ? null : _handleManualAiScan,
          icon: _isScanningAi
              ? const SizedBox(
                  width: 16,
                  height: 16,
                  child: CircularProgressIndicator(
                    strokeWidth: 2,
                    color: Colors.white,
                  ),
                )
              : Icon(
                  isCoolingDown
                      ? Icons.hourglass_top_rounded
                      : Icons.radar_rounded,
                  size: 19,
                ),
          label: Text(
            _isScanningAi
                ? 'Đang quét camera AI...'
                : isCoolingDown
                ? 'Chờ ${_scanCooldownRemaining}s để quét lại...'
                : 'Quét AI phòng chiếu',
            style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 13.5),
          ),
          style: ElevatedButton.styleFrom(
            backgroundColor: aiAccent,
            foregroundColor: Colors.white,
            disabledBackgroundColor: _isScanningAi
                ? aiAccent.withValues(alpha: 0.72)
                : CSAppColors.surfaceStrong,
            disabledForegroundColor: _isScanningAi
                ? Colors.white
                : CSAppColors.muted,
            elevation: isDisabled ? 0 : 1,
            shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(10),
              side: BorderSide(
                color: isCoolingDown ? CSAppColors.border : Colors.transparent,
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildAiScanResultCard() {
    final data = _lastAiScanResult!;
    final summary = (data['summary'] is Map)
        ? Map<String, dynamic>.from(data['summary'] as Map)
        : <String, dynamic>{};
    final alerts = (data['alerts'] is Map)
        ? Map<String, dynamic>.from(data['alerts'] as Map)
        : <String, dynamic>{};
    final cam = (data['camera_capture'] is Map)
        ? Map<String, dynamic>.from(data['camera_capture'] as Map)
        : <String, dynamic>{};

    final detectedPeople = summary['total_detected_people'] ?? 0;
    final tapACount = (summary['tap_A_from_app'] as List?)?.length ?? 0;
    final illegalCount = (alerts['illegal_occupants'] as List?)?.length ?? 0;
    final missingCount = (alerts['missing_guests'] as List?)?.length ?? 0;
    final totalViolations = illegalCount + missingCount;
    final inferenceMs = (summary['inference_time_ms'] as num?)?.round();
    final tsLabel = cam['video_timestamp_label']?.toString();
    final accentColor = totalViolations > 0
        ? CSAppColors.danger
        : CSAppColors.success;

    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: accentColor.withValues(alpha: 0.08),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: accentColor.withValues(alpha: 0.45)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                decoration: BoxDecoration(
                  color: const Color(0xFF0284C7).withValues(alpha: 0.16),
                  borderRadius: BorderRadius.circular(999),
                  border: Border.all(
                    color: const Color(0xFF0284C7).withValues(alpha: 0.55),
                  ),
                ),
                child: const Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Icon(
                      Icons.person_rounded,
                      size: 11,
                      color: Color(0xFF0284C7),
                    ),
                    SizedBox(width: 3),
                    Text(
                      'Kết quả của bạn',
                      style: TextStyle(
                        fontSize: 10,
                        fontWeight: FontWeight.w800,
                        color: Color(0xFF0284C7),
                      ),
                    ),
                  ],
                ),
              ),
              const SizedBox(width: 6),
              Expanded(
                child: Text(
                  [
                    if (tsLabel != null) 'Cam $tsLabel',
                    if (inferenceMs != null) '${inferenceMs}ms',
                  ].join(' · '),
                  style: TextStyle(fontSize: 10.5, color: CSAppColors.muted),
                  overflow: TextOverflow.ellipsis,
                ),
              ),
              InkWell(
                onTap: () => setState(() => _lastAiScanResult = null),
                borderRadius: BorderRadius.circular(999),
                child: Padding(
                  padding: const EdgeInsets.all(2),
                  child: Icon(Icons.close, size: 16, color: CSAppColors.muted),
                ),
              ),
            ],
          ),
          const SizedBox(height: 6),
          Row(
            children: [
              Icon(
                totalViolations > 0
                    ? Icons.warning_amber_rounded
                    : Icons.verified_outlined,
                size: 16,
                color: accentColor,
              ),
              const SizedBox(width: 6),
              Expanded(
                child: Text(
                  totalViolations > 0
                      ? 'Phát hiện $totalViolations ghế chênh lệch — đã lưu vào mục Cảnh báo'
                      : 'Phòng khớp 100% — không phát hiện vi phạm',
                  style: TextStyle(
                    fontSize: 12,
                    fontWeight: FontWeight.w800,
                    color: accentColor,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 6),
          Text(
            'Trong rạp: $detectedPeople  •  Vé đã quét: $tapACount  •  Ghế cảnh báo: $totalViolations',
            style: TextStyle(
              fontSize: 11.5,
              fontWeight: FontWeight.w600,
              color: CSAppColors.textPrimary,
            ),
          ),
          if (totalViolations > 0 && widget.onGoToWarnings != null) ...[
            const SizedBox(height: 8),
            SizedBox(
              width: double.infinity,
              height: 36,
              child: OutlinedButton.icon(
                onPressed: widget.onGoToWarnings,
                icon: const Icon(Icons.notifications_active_outlined, size: 15),
                label: const Text(
                  'Mở mục Cảnh báo ("Kết quả của bạn")',
                  style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w800),
                ),
                style: OutlinedButton.styleFrom(
                  foregroundColor: CSAppColors.danger,
                  side: BorderSide(
                    color: CSAppColors.danger.withValues(alpha: 0.6),
                  ),
                  backgroundColor: CSAppColors.danger.withValues(alpha: 0.06),
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(8),
                  ),
                ),
              ),
            ),
          ],
        ],
      ),
    );
  }
}

class _SeatLegendItem extends StatelessWidget {
  final Color color;
  final String label;

  const _SeatLegendItem({required this.color, required this.label});

  @override
  Widget build(BuildContext context) {
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        Container(
          width: 12,
          height: 12,
          decoration: BoxDecoration(
            color: color,
            borderRadius: BorderRadius.circular(3),
            border: Border.all(color: CSAppColors.border, width: 0.8),
          ),
        ),
        const SizedBox(width: 5),
        Text(
          label,
          style: TextStyle(
            fontSize: 11.5,
            fontWeight: FontWeight.w600,
            color: CSAppColors.textSecondary,
          ),
        ),
      ],
    );
  }
}
