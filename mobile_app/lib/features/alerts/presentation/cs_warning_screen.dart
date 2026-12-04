import 'dart:async';

import 'package:flutter/material.dart';
import 'package:mobile_app/core/network/api_client.dart';
import 'package:mobile_app/theme/app_theme.dart';
import 'package:mobile_app/features/alerts/presentation/cs_warning_detail_screen.dart';
import 'package:mobile_app/features/rooms/presentation/widgets/cs_seat_map.dart';
import 'package:mobile_app/core/utils/room_utils.dart';

class CSWarningScreen extends StatefulWidget {
  final ValueChanged<int>? onNavigationChanged;
  final ValueChanged<Map<String, dynamic>>? onWarningSelected;
  final VoidCallback? onIgnoreAll;

  const CSWarningScreen({
    super.key,
    this.onNavigationChanged,
    this.onWarningSelected,
    this.onIgnoreAll,
  });

  @override
  State<CSWarningScreen> createState() => CSWarningScreenState();
}

class CSWarningScreenState extends State<CSWarningScreen> {
  List<dynamic> _alerts = [];
  bool _isLoading = true;
  final Set<String> _expandedRooms = {};
  bool _isBatchResolving = false;
  bool _isCameraView = false;
  String _sourceFilter = 'all'; // 'all' | 'mine' | 'auto'
  final Set<String> _scanningRooms = {};
  Timer? _cooldownTimer;

  @override
  void initState() {
    super.initState();
    loadAlerts();
  }

  @override
  void dispose() {
    _cooldownTimer?.cancel();
    super.dispose();
  }

  bool _isManualAlert(dynamic a) {
    if (a is! Map) return false;
    final src = (a['trigger_source']?.toString() ?? '').trim().toUpperCase();
    return src == 'STAFF_MOBILE_MANUAL';
  }

  bool _isMyManualAlert(dynamic a) {
    if (!_isManualAlert(a)) return false;
    final curUser = ApiClient.currentUser;
    if (curUser == null) return true;
    final myId = curUser['id'];
    final byId = a['triggered_by_id'];
    if (myId != null && byId != null) {
      return '$myId' == '$byId';
    }
    final myName = (curUser['name'] ?? curUser['username'] ?? '')
        .toString()
        .trim()
        .toLowerCase();
    final byName = (a['triggered_by_name'] ?? '').toString().trim().toLowerCase();
    if (myName.isNotEmpty && byName.isNotEmpty) {
      return myName == byName;
    }
    return true;
  }

  String _formatShortTime(String? rawTs) {
    if (rawTs == null || rawTs.trim().isEmpty) return '';
    final dt = DateTime.tryParse(rawTs.trim())?.toLocal();
    if (dt == null) return '';
    final hh = dt.hour.toString().padLeft(2, '0');
    final mm = dt.minute.toString().padLeft(2, '0');
    final ss = dt.second.toString().padLeft(2, '0');
    return '$hh:$mm:$ss';
  }

  void _ensureCooldownTicker() {
    final hasAnyActiveCooldown =
        ApiClient.getRemainingGlobalScanCooldownSeconds() > 0 ||
        _alerts.any((a) {
          final rid = a['room_id']?.toString() ?? '';
          return rid.isNotEmpty &&
              ApiClient.getEffectiveScanCooldownSeconds(rid) > 0;
        });

    if (hasAnyActiveCooldown) {
      _cooldownTimer ??= Timer.periodic(const Duration(seconds: 1), (timer) {
        if (!mounted) {
          timer.cancel();
          _cooldownTimer = null;
          return;
        }
        final stillCooling =
            ApiClient.getRemainingGlobalScanCooldownSeconds() > 0 ||
            _alerts.any((a) {
              final rid = a['room_id']?.toString() ?? '';
              return rid.isNotEmpty &&
                  ApiClient.getEffectiveScanCooldownSeconds(rid) > 0;
            });
        setState(() {});
        if (!stillCooling) {
          timer.cancel();
          _cooldownTimer = null;
        }
      });
    } else {
      _cooldownTimer?.cancel();
      _cooldownTimer = null;
    }
  }

  Future<void> _handleRescanRoom(
    String roomId,
    String showId,
    String roomDisplayName,
  ) async {
    final normRoom = ApiClient.normalizeRoomId(roomId);
    if (_scanningRooms.contains(normRoom) ||
        ApiClient.getEffectiveScanCooldownSeconds(normRoom) > 0) {
      return;
    }

    final messenger = ScaffoldMessenger.of(context);
    setState(() => _scanningRooms.add(normRoom));

    final res = await ApiClient.triggerRoomAiScan(normRoom, showId);
    if (!mounted) return;

    setState(() {
      _scanningRooms.remove(normRoom);
    });
    _ensureCooldownTicker();

    if (res['success'] == true && res['data'] is Map) {
      final data = Map<String, dynamic>.from(res['data'] as Map);
      final summary = (data['summary'] is Map)
          ? Map<String, dynamic>.from(data['summary'] as Map)
          : <String, dynamic>{};
      final alerts = (data['alerts'] is Map)
          ? Map<String, dynamic>.from(data['alerts'] as Map)
          : <String, dynamic>{};
      final detectedPeople = summary['total_detected_people'] ?? 0;
      final illegalCount = (alerts['illegal_occupants'] as List?)?.length ?? 0;
      final missingCount = (alerts['missing_guests'] as List?)?.length ?? 0;
      final totalViolations = illegalCount + missingCount;

      await loadAlerts();
      if (!mounted) return;

      messenger.hideCurrentSnackBar();
      messenger.showSnackBar(
        SnackBar(
          behavior: SnackBarBehavior.floating,
          backgroundColor: totalViolations > 0
              ? CSAppColors.danger
              : CSAppColors.success,
          content: Text(
            totalViolations > 0
                ? 'Đã quét lại $roomDisplayName: $detectedPeople người • còn $totalViolations ghế cảnh báo'
                : 'Đã quét lại $roomDisplayName: Không còn vi phạm!',
          ),
        ),
      );
    } else {
      final isCooldown = res['isCooldown'] == true;
      messenger.hideCurrentSnackBar();
      messenger.showSnackBar(
        SnackBar(
          behavior: SnackBarBehavior.floating,
          backgroundColor: isCooldown
              ? CSAppColors.warning
              : CSAppColors.danger,
          content: Text(
            res['error']?.toString() ?? 'Không thể quét lại AI cho $roomDisplayName.',
          ),
        ),
      );
    }
  }

  /// Hàm công khai cho phép HomeShell gọi tải lại từ ngoài
  Future<void> loadAlerts() async {
    final alerts = await ApiClient.fetchAlerts();
    if (mounted) {
      setState(() {
        _alerts = alerts;
        _isLoading = false;
      });
      _ensureCooldownTicker();
    }
  }

  String _formatRoomName(String? rId) => formatRoomName(rId);

  Color _color(String type) {
    if (type == 'illegal_occupant' ||
        type == 'duplicate_scan' ||
        type == 'forged_ticket') {
      return CSAppColors.danger;
    }
    if (type == 'missing_guest') return CSAppColors.warning;
    return CSAppColors.primary;
  }

  Map<String, List<dynamic>> _groupByRoomAndShow() {
    final Map<String, List<dynamic>> groups = {};
    for (final a in _alerts) {
      final key = '${a['room_id']}__${a['show_id']}';
      groups.putIfAbsent(key, () => []).add(a);
    }
    return groups;
  }

  static bool _isSeatAlert(dynamic a) {
    if (a is! Map) return false;
    final atype = a['alert_type']?.toString() ?? '';
    final sid = a['seat_id']?.toString().trim() ?? '';
    return atype != 'over_capacity' && sid.isNotEmpty;
  }

  static String _normSeatKey(String code) {
    final m = RegExp(r'^([a-zA-Z]+)\s*0*(\d+)$').firstMatch(code.trim());
    if (m != null) {
      return '${m.group(1)!.toUpperCase()}${int.parse(m.group(2)!)}';
    }
    return code.trim().toUpperCase();
  }

  Future<void> _showResolveOptionsSheet(
    String roomId,
    String showId,
    String roomDisplayName,
    int count,
  ) async {
    final selectedResolution = await showModalBottomSheet<String>(
      context: context,
      useRootNavigator: true,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (ctx) {
        final bottomInset = MediaQuery.of(ctx).viewPadding.bottom;
        return Padding(
          // Đẩy toàn bộ khung hộp thoại cao lên trên thanh điều hướng dưới (98px)
          padding: EdgeInsets.fromLTRB(12, 0, 12, 98 + bottomInset),
          child: Container(
            padding: const EdgeInsets.fromLTRB(18, 14, 18, 18),
            decoration: BoxDecoration(
              color: CSAppColors.surface,
              borderRadius: BorderRadius.circular(22),
              border: Border.all(color: CSAppColors.border, width: 1.2),
              boxShadow: [
                BoxShadow(
                  color: Colors.black.withValues(alpha: 0.28),
                  blurRadius: 24,
                  offset: const Offset(0, 8),
                ),
              ],
            ),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Center(
                  child: Container(
                    width: 40,
                    height: 4,
                    margin: const EdgeInsets.only(bottom: 12),
                    decoration: BoxDecoration(
                      color: CSAppColors.border,
                      borderRadius: BorderRadius.circular(2),
                    ),
                  ),
                ),
                Text(
                  'Chọn kết quả xử lý ($roomDisplayName)',
                  style: TextStyle(
                    fontWeight: FontWeight.w800,
                    fontSize: 15,
                    color: CSAppColors.textPrimary,
                  ),
                ),
                const SizedBox(height: 6),
                Text(
                  'Chọn phương thức phù hợp để hệ thống AI đồng bộ chính xác cho các mốc quét tiếp theo (UC06):',
                  style: TextStyle(fontSize: 12, color: CSAppColors.muted),
                ),
                const SizedBox(height: 14),
                ListTile(
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(12),
                    side: BorderSide(color: CSAppColors.danger.withValues(alpha: 0.5)),
                  ),
                  leading: const Icon(Icons.gpp_maybe_outlined, color: CSAppColors.danger),
                  title: Text(
                    '1. Đã xử lý vi phạm',
                    style: TextStyle(
                      fontWeight: FontWeight.bold,
                      fontSize: 13,
                      color: CSAppColors.textPrimary,
                    ),
                  ),
                  subtitle: Text(
                    'Đã yêu cầu khách về đúng ghế hoặc mời ra ngoài',
                    style: TextStyle(fontSize: 11.5, color: CSAppColors.muted),
                  ),
                  onTap: () => Navigator.pop(ctx, 'violation_handled'),
                ),
                const SizedBox(height: 10),
                ListTile(
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(12),
                    side: BorderSide(color: CSAppColors.success.withValues(alpha: 0.5)),
                  ),
                  leading: const Icon(Icons.verified_outlined, color: CSAppColors.success),
                  title: Text(
                    '2. Khách có vé hợp lệ bị sót quét (Bổ sung Tập A)',
                    style: TextStyle(
                      fontWeight: FontWeight.bold,
                      fontSize: 13,
                      color: CSAppColors.textPrimary,
                    ),
                  ),
                  subtitle: Text(
                    'Cập nhật ghế vào Tập A để Mốc 2 & Mốc 3 không báo động giả lại',
                    style: TextStyle(fontSize: 11.5, color: CSAppColors.muted),
                  ),
                  onTap: () => Navigator.pop(ctx, 'ticket_verified'),
                ),
              ],
            ),
          ),
        );
      },
    );
    if (selectedResolution != null) {
      await _handleResolveRoom(
        roomId,
        showId,
        roomDisplayName,
        count,
        resolution: selectedResolution,
      );
    }
  }

  Future<void> _handleResolveRoom(
    String roomId,
    String showId,
    String roomDisplayName,
    int count, {
    String resolution = 'violation_handled',
  }) async {
    setState(() => _isBatchResolving = true);
    final messenger = ScaffoldMessenger.of(context);
    final success = await ApiClient.resolveRoomAlerts(
      roomId,
      showId,
      resolution: resolution,
    );
    if (!mounted) return;
    setState(() => _isBatchResolving = false);
    if (success) {
      final msg = resolution == 'ticket_verified'
          ? 'Đã xác nhận vé hợp lệ & bổ sung vào Tập A cho $roomDisplayName!'
          : 'Đã xử lý xong toàn bộ $count cảnh báo cho $roomDisplayName!';
      messenger.showSnackBar(
        SnackBar(
          content: Text(msg),
          backgroundColor: CSAppColors.success,
        ),
      );
      loadAlerts();
    } else {
      messenger.showSnackBar(
        const SnackBar(
          content: Text('Không thể xử lý hàng loạt, vui lòng thử lại!'),
          backgroundColor: CSAppColors.danger,
        ),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final grouped = _groupByRoomAndShow();
    // Sắp xếp ưu tiên "Kết quả của bạn" lên đầu, sau đó tới quét thủ công khác, rồi mới tới quét tự động
    final sortedEntries = grouped.entries.toList()
      ..sort((a, b) {
        final aFirst = a.value.first;
        final bFirst = b.value.first;
        int rankOf(dynamic item) {
          if (_isMyManualAlert(item)) return 0;
          if (_isManualAlert(item)) return 1;
          return 2;
        }

        final rDiff = rankOf(aFirst).compareTo(rankOf(bFirst));
        if (rDiff != 0) return rDiff;
        final tsA = aFirst['timestamp']?.toString() ?? '';
        final tsB = bFirst['timestamp']?.toString() ?? '';
        return tsB.compareTo(tsA);
      });

    final myCount =
        sortedEntries.where((e) => _isMyManualAlert(e.value.first)).length;
    final autoCount =
        sortedEntries.where((e) => !_isManualAlert(e.value.first)).length;

    final filteredEntries = sortedEntries.where((entry) {
      final first = entry.value.first;
      if (_sourceFilter == 'mine') return _isMyManualAlert(first);
      if (_sourceFilter == 'auto') return !_isManualAlert(first);
      return true;
    }).toList();

    final lastCleanSummary = ApiClient.lastManualScanSummary;
    final bool showCleanManualBanner = lastCleanSummary != null &&
        lastCleanSummary['dismissed'] != true &&
        ((lastCleanSummary['violations_count'] as num?)?.toInt() ?? 0) == 0 &&
        _sourceFilter != 'auto';

    final totalSeatAlertsAllRooms = _alerts.where(_isSeatAlert).length;
    final bool isLight = CSAppColors.isLight;

    return Scaffold(
      backgroundColor: CSAppColors.background,
      body: SafeArea(
        bottom: false,
        child: RefreshIndicator(
          onRefresh: loadAlerts,
          child: Column(
            children: [
              // Banner tiêu đề Cảnh báo AI
              Container(
                width: double.infinity,
                padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
                decoration: BoxDecoration(
                  color: _alerts.isNotEmpty
                      ? CSAppColors.danger.withValues(alpha: 0.12)
                      : CSAppColors.surface,
                  border: Border(
                    bottom: BorderSide(
                      color: _alerts.isNotEmpty ? CSAppColors.danger : CSAppColors.border,
                      width: 1.5,
                    ),
                  ),
                ),
                child: Row(
                  children: [
                    Icon(
                      _alerts.isNotEmpty ? Icons.notifications_active : Icons.check_circle_outline,
                      color: _alerts.isNotEmpty ? CSAppColors.danger : CSAppColors.success,
                      size: 26,
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            _alerts.isNotEmpty
                                ? 'CẢNH BÁO TỪ HỆ THỐNG AI (${grouped.length} PHÒNG • $totalSeatAlertsAllRooms GHẾ)'
                                : 'HỆ THỐNG AN TOÀN',
                            style: TextStyle(
                              color: _alerts.isNotEmpty ? CSAppColors.danger : CSAppColors.success,
                              fontWeight: FontWeight.w800,
                              fontSize: 13,
                              letterSpacing: 0.8,
                            ),
                          ),
                          Text(
                            _alerts.isNotEmpty
                                ? 'Phát hiện chênh lệch đối soát qua camera phòng chiếu'
                                : 'Không phát hiện vi phạm nào trong các phòng chiếu',
                            style: TextStyle(color: CSAppColors.muted, fontSize: 11),
                          ),
                        ],
                      ),
                    ),
                    IconButton(
                      tooltip: 'Tải lại',
                      icon: Icon(Icons.refresh, size: 20, color: CSAppColors.textPrimary),
                      onPressed: () {
                        setState(() => _isLoading = true);
                        loadAlerts();
                      },
                    ),
                  ],
                ),
              ),

              // Thanh lọc phân tách nguồn quét: Tất cả | Kết quả của bạn | Hệ thống tự động
              if (_alerts.isNotEmpty || showCleanManualBanner)
                Container(
                  width: double.infinity,
                  padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                  decoration: BoxDecoration(
                    color: CSAppColors.surface,
                    border: Border(
                      bottom: BorderSide(color: CSAppColors.border),
                    ),
                  ),
                  child: SingleChildScrollView(
                    scrollDirection: Axis.horizontal,
                    child: Row(
                      children: [
                        _buildSourceFilterChip(
                          id: 'all',
                          label: 'Tất cả (${sortedEntries.length})',
                          icon: Icons.layers_outlined,
                          activeColor: CSAppColors.primary,
                        ),
                        const SizedBox(width: 8),
                        _buildSourceFilterChip(
                          id: 'mine',
                          label: 'Kết quả của bạn ($myCount)',
                          icon: Icons.person_rounded,
                          activeColor: const Color(0xFF0284C7),
                        ),
                        const SizedBox(width: 8),
                        _buildSourceFilterChip(
                          id: 'auto',
                          label: 'Hệ thống tự động ($autoCount)',
                          icon: Icons.smart_toy_outlined,
                          activeColor: const Color(0xFF7C3AED),
                        ),
                      ],
                    ),
                  ),
                ),

              // Danh sách cảnh báo gom nhóm theo phòng
              Expanded(
                child: _isLoading
                    ? const Center(child: CircularProgressIndicator())
                    : (filteredEntries.isEmpty && !showCleanManualBanner)
                        ? ListView(
                            children: [
                              Padding(
                                padding: const EdgeInsets.symmetric(vertical: 80, horizontal: 20),
                                child: Column(
                                  children: [
                                    Icon(
                                      _sourceFilter == 'mine'
                                          ? Icons.person_search_outlined
                                          : Icons.verified_user_outlined,
                                      color: _sourceFilter == 'mine'
                                          ? const Color(0xFF0284C7)
                                          : CSAppColors.success,
                                      size: 54,
                                    ),
                                    const SizedBox(height: 12),
                                    Text(
                                      _sourceFilter == 'mine'
                                          ? 'Chưa có cảnh báo nào từ nút quét của bạn'
                                          : _sourceFilter == 'auto'
                                              ? 'Không có cảnh báo quét tự động nào!'
                                              : 'Không có cảnh báo vi phạm nào!',
                                      style: TextStyle(
                                        fontWeight: FontWeight.bold,
                                        fontSize: 16,
                                        color: CSAppColors.textPrimary,
                                      ),
                                      textAlign: TextAlign.center,
                                    ),
                                    const SizedBox(height: 6),
                                    Text(
                                      _sourceFilter == 'mine'
                                          ? 'Bấm nút "Quét AI phòng chiếu" trong Sơ đồ phòng để xem kết quả được lưu tại đây.'
                                          : 'Mọi vị trí ngồi trong rạp đều khớp với vé đã soát.',
                                      style: TextStyle(color: CSAppColors.muted, fontSize: 12),
                                      textAlign: TextAlign.center,
                                    ),
                                  ],
                                ),
                              ),
                            ],
                          )
                        : ListView(
                            padding: const EdgeInsets.fromLTRB(12, 12, 12, 110),
                            children: [
                              if (showCleanManualBanner)
                                _buildCleanManualScanBanner(lastCleanSummary),
                              ...filteredEntries.map((entry) {
                              final groupKey = entry.key;
                              final roomAlerts = entry.value;
                              final first = roomAlerts.first;
                              final roomId = first['room_id']?.toString() ?? '';
                              final showId = first['show_id']?.toString() ?? '';
                              final roomName = _formatRoomName(roomId);
                              final timeDisplay = showId.contains('T') ? showId.split('T')[1] : showId;
                              final isMine = _isMyManualAlert(first);
                              final isManual = _isManualAlert(first);
                              final byName = first['triggered_by_name']?.toString() ?? '';
                              final trigSrc = (first['trigger_source']?.toString() ?? '').trim().toUpperCase();
                              final scanTimeStr = _formatShortTime(first['timestamp']?.toString());

                              // 3 chỉ số nghiệp vụ (tách cờ tổng hợp over_capacity khỏi số ghế vi phạm)
                              final scannedTickets = first['scanned_tickets_count'] ?? 0;
                              final detectedPeople = first['detected_people_count'] ?? 0;
                              final seatAlerts = roomAlerts.where(_isSeatAlert).toList();
                              final hasOverCapacity =
                                  roomAlerts.any((a) => a['alert_type'] == 'over_capacity') ||
                                  first['over_capacity'] == true;
                              final totalRoomAlerts = seatAlerts.length;

                              final isExpanded = _expandedRooms.contains(groupKey);

                              return Padding(
                                padding: const EdgeInsets.only(bottom: 14),
                                child: Container(
                                  decoration: BoxDecoration(
                                    color: CSAppColors.surface,
                                    borderRadius: BorderRadius.circular(12),
                                    border: Border.all(
                                      color: isMine
                                          ? const Color(0xFF0284C7).withValues(alpha: 0.75)
                                          : CSAppColors.danger.withValues(alpha: 0.6),
                                      width: isMine ? 1.8 : 1.5,
                                    ),
                                    boxShadow: [
                                      BoxSideShadow(
                                        color: Colors.black.withValues(alpha: isLight ? 0.06 : 0.25),
                                        blurRadius: 8,
                                        offset: const Offset(0, 3),
                                      ),
                                    ],
                                  ),
                                  child: Column(
                                    crossAxisAlignment: CrossAxisAlignment.start,
                                    children: [
                                      // Header nhóm phòng
                                      Container(
                                        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                                        decoration: BoxDecoration(
                                          color: CSAppColors.danger.withValues(alpha: 0.12),
                                          borderRadius: const BorderRadius.vertical(top: Radius.circular(10)),
                                        ),
                                        child: Column(
                                          crossAxisAlignment: CrossAxisAlignment.start,
                                          children: [
                                            Row(
                                              children: [
                                                const Icon(Icons.meeting_room_outlined, color: CSAppColors.danger, size: 20),
                                                const SizedBox(width: 8),
                                                Expanded(
                                                  child: Text(
                                                    '$roomName • Suất $timeDisplay',
                                                    style: TextStyle(
                                                      fontWeight: FontWeight.w800,
                                                      fontSize: 14,
                                                      color: CSAppColors.textPrimary,
                                                    ),
                                                  ),
                                                ),
                                                if (hasOverCapacity)
                                                  Container(
                                                    margin: const EdgeInsets.only(right: 6),
                                                    padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 3),
                                                    decoration: BoxDecoration(
                                                      color: const Color(0xFFF59E0B).withValues(alpha: 0.2),
                                                      borderRadius: BorderRadius.circular(6),
                                                      border: Border.all(
                                                        color: const Color(0xFFF59E0B).withValues(alpha: 0.7),
                                                      ),
                                                    ),
                                                    child: const Text(
                                                      'Vượt ngưỡng',
                                                      style: TextStyle(
                                                        color: Color(0xFFD97706),
                                                        fontSize: 10,
                                                        fontWeight: FontWeight.w800,
                                                      ),
                                                    ),
                                                  ),
                                                Container(
                                                  padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                                                  decoration: BoxDecoration(
                                                    color: CSAppColors.danger,
                                                    borderRadius: BorderRadius.circular(6),
                                                  ),
                                                  child: Text(
                                                    '$totalRoomAlerts ghế',
                                                    style: const TextStyle(
                                                      color: Colors.white,
                                                      fontSize: 11,
                                                      fontWeight: FontWeight.bold,
                                                    ),
                                                  ),
                                                ),
                                              ],
                                            ),
                                            const SizedBox(height: 6),
                                            // Title nhỏ phân biệt rõ "Kết quả của bạn" vs "Hệ thống tự động"
                                            Row(
                                              children: [
                                                Flexible(
                                                  child: Container(
                                                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                                                    decoration: BoxDecoration(
                                                      color: isMine
                                                          ? const Color(0xFF0284C7).withValues(alpha: 0.16)
                                                          : isManual
                                                              ? const Color(0xFF0D9488).withValues(alpha: 0.16)
                                                              : const Color(0xFF7C3AED).withValues(alpha: 0.14),
                                                      borderRadius: BorderRadius.circular(999),
                                                      border: Border.all(
                                                        color: isMine
                                                            ? const Color(0xFF0284C7).withValues(alpha: 0.65)
                                                            : isManual
                                                                ? const Color(0xFF0D9488).withValues(alpha: 0.55)
                                                                : const Color(0xFF7C3AED).withValues(alpha: 0.45),
                                                      ),
                                                    ),
                                                    child: Row(
                                                      mainAxisSize: MainAxisSize.min,
                                                      children: [
                                                        Icon(
                                                          isMine || isManual
                                                              ? Icons.person_rounded
                                                              : Icons.smart_toy_outlined,
                                                          size: 12,
                                                          color: isMine
                                                              ? const Color(0xFF0284C7)
                                                              : isManual
                                                                  ? const Color(0xFF0D9488)
                                                                  : const Color(0xFF7C3AED),
                                                        ),
                                                        const SizedBox(width: 4),
                                                        Flexible(
                                                          child: Text(
                                                            isMine
                                                                ? 'Kết quả của bạn'
                                                                : isManual
                                                                    ? (byName.isNotEmpty
                                                                        ? 'Quét thủ công • $byName'
                                                                        : 'Quét thủ công nhân viên')
                                                                    : trigSrc == 'AUTO_T_MINUS_5'
                                                                        ? 'Hệ thống tự động (T−5)'
                                                                        : trigSrc == 'AUTO_T_MINUS_3'
                                                                            ? 'Hệ thống tự động (T−3)'
                                                                            : 'Hệ thống tự động',
                                                            maxLines: 1,
                                                            overflow: TextOverflow.ellipsis,
                                                            style: TextStyle(
                                                              fontSize: 10.5,
                                                              fontWeight: FontWeight.w800,
                                                              color: isMine
                                                                  ? const Color(0xFF0284C7)
                                                                  : isManual
                                                                      ? const Color(0xFF0D9488)
                                                                      : const Color(0xFF7C3AED),
                                                            ),
                                                          ),
                                                        ),
                                                      ],
                                                    ),
                                                  ),
                                                ),
                                                if (scanTimeStr.isNotEmpty) ...[
                                                  const SizedBox(width: 8),
                                                  Text(
                                                    'Lúc $scanTimeStr',
                                                    style: TextStyle(
                                                      fontSize: 10.5,
                                                      color: CSAppColors.muted,
                                                      fontWeight: FontWeight.w600,
                                                    ),
                                                  ),
                                                ],
                                              ],
                                            ),
                                          ],
                                        ),
                                      ),

                                      // 3 Chỉ số nghiệp vụ cốt lõi
                                      Padding(
                                        padding: const EdgeInsets.fromLTRB(14, 12, 14, 8),
                                        child: Row(
                                          children: [
                                            Expanded(
                                              child: _buildMetricTile(
                                                label: 'Vé đã quét',
                                                value: '$scannedTickets',
                                                icon: Icons.confirmation_number_outlined,
                                                color: CSAppColors.primary,
                                              ),
                                            ),
                                            const SizedBox(width: 8),
                                            Expanded(
                                              child: _buildMetricTile(
                                                label: 'Trong rạp',
                                                value: '$detectedPeople',
                                                icon: Icons.groups_outlined,
                                                color: isLight ? const Color(0xFF0284C7) : Colors.cyanAccent,
                                              ),
                                            ),
                                            const SizedBox(width: 8),
                                            Expanded(
                                              child: _buildMetricTile(
                                                label: 'Ghế vi phạm',
                                                value: '$totalRoomAlerts',
                                                icon: Icons.warning_amber_rounded,
                                                color: CSAppColors.danger,
                                              ),
                                            ),
                                          ],
                                        ),
                                      ),

                                      // Sơ đồ ghế cảnh báo trực quan ngay trong thẻ phòng
                                      Builder(
                                        builder: (context) {
                                          final redSeats = <String>[];
                                          final amberSeats = <String>[];
                                          final Map<String, Map<String, dynamic>> alertByNormSeat = {};

                                          for (final w in roomAlerts) {
                                            final sName = w['seat_id']?.toString() ?? '';
                                            if (sName.isEmpty) continue;
                                            final atype = w['alert_type']?.toString() ?? '';
                                            final isIll = atype == 'illegal_occupant' ||
                                                atype == 'duplicate_scan' ||
                                                atype == 'forged_ticket';
                                            if (isIll) {
                                              redSeats.add(sName);
                                            } else {
                                              amberSeats.add(sName);
                                            }
                                            alertByNormSeat[_normSeatKey(sName)] =
                                                Map<String, dynamic>.from(w as Map);
                                          }

                                          return Padding(
                                            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
                                            child: Container(
                                              width: double.infinity,
                                              padding: const EdgeInsets.fromLTRB(10, 10, 10, 8),
                                              decoration: BoxDecoration(
                                                color: CSAppColors.surfaceStrong,
                                                borderRadius: BorderRadius.circular(10),
                                                border: Border.all(
                                                  color: CSAppColors.border,
                                                ),
                                              ),
                                              child: Column(
                                                crossAxisAlignment: CrossAxisAlignment.start,
                                                children: [
                                                  SizedBox(
                                                    width: double.infinity,
                                                    child: Wrap(
                                                      alignment: WrapAlignment.spaceBetween,
                                                      crossAxisAlignment: WrapCrossAlignment.center,
                                                      spacing: 8,
                                                      runSpacing: 6,
                                                      children: [
                                                        Row(
                                                          mainAxisSize: MainAxisSize.min,
                                                          children: [
                                                            const Icon(
                                                              Icons.grid_view_rounded,
                                                              size: 14,
                                                              color: CSAppColors.danger,
                                                            ),
                                                            const SizedBox(width: 5),
                                                            Text(
                                                              'SƠ ĐỒ GHẾ CẢNH BÁO TRỰC QUAN',
                                                              style: TextStyle(
                                                                fontSize: 10.5,
                                                                fontWeight: FontWeight.w800,
                                                                color: CSAppColors.textPrimary,
                                                                letterSpacing: 0.2,
                                                              ),
                                                            ),
                                                          ],
                                                        ),
                                                        Row(
                                                          mainAxisSize: MainAxisSize.min,
                                                          children: [
                                                            _buildMiniLegendDot(CSAppColors.danger, 'Vi phạm (${redSeats.length})'),
                                                            if (amberSeats.isNotEmpty) ...[
                                                              const SizedBox(width: 8),
                                                              _buildMiniLegendDot(CSAppColors.warning, 'Vắng (${amberSeats.length})'),
                                                            ],
                                                          ],
                                                        ),
                                                      ],
                                                    ),
                                                  ),
                                                    const SizedBox(height: 6),
                                                    Row(
                                                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                                                      children: [
                                                        Expanded(
                                                          child: Text(
                                                            'Chạm vào ô ghế màu đỏ trên sơ đồ để xử lý từng ghế',
                                                            style: TextStyle(
                                                              fontSize: 10.5,
                                                              color: CSAppColors.muted,
                                                            ),
                                                          ),
                                                        ),
                                                        const SizedBox(width: 6),
                                                        InkWell(
                                                          borderRadius: BorderRadius.circular(999),
                                                          onTap: () => setState(() => _isCameraView = !_isCameraView),
                                                          child: Container(
                                                            padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                                                            decoration: BoxDecoration(
                                                              color: _isCameraView
                                                                  ? CSAppColors.primary.withValues(alpha: 0.16)
                                                                  : CSAppColors.surface,
                                                              borderRadius: BorderRadius.circular(999),
                                                              border: Border.all(
                                                                color: _isCameraView
                                                                    ? CSAppColors.primary
                                                                    : CSAppColors.border,
                                                              ),
                                                            ),
                                                            child: Row(
                                                              mainAxisSize: MainAxisSize.min,
                                                              children: [
                                                                Icon(
                                                                  _isCameraView
                                                                      ? Icons.videocam_rounded
                                                                      : Icons.event_seat_rounded,
                                                                  size: 12,
                                                                  color: _isCameraView
                                                                      ? CSAppColors.primary
                                                                      : CSAppColors.muted,
                                                                ),
                                                                const SizedBox(width: 4),
                                                                Text(
                                                                  _isCameraView ? 'Góc Camera' : 'Góc Khán giả',
                                                                  style: TextStyle(
                                                                    fontSize: 10,
                                                                    fontWeight: FontWeight.w700,
                                                                    color: _isCameraView
                                                                        ? CSAppColors.primary
                                                                        : CSAppColors.textPrimary,
                                                                  ),
                                                                ),
                                                              ],
                                                            ),
                                                          ),
                                                        ),
                                                      ],
                                                    ),
                                                    const SizedBox(height: 8),
                                                    CSSeatMap(
                                                      roomId: roomId,
                                                      showWarnings: true,
                                                      fitToWidth: true,
                                                      cameraView: _isCameraView,
                                                    warningSeats: redSeats,
                                                    missingSeats: amberSeats,
                                                    onSeatTapped: (tappedSeat) async {
                                                      final matchedWarning =
                                                          alertByNormSeat[_normSeatKey(tappedSeat)];
                                                      if (matchedWarning != null) {
                                                        final res = await Navigator.push(
                                                          context,
                                                          MaterialPageRoute(
                                                            builder: (_) => CSWarningDetailScreen(
                                                              alertId: matchedWarning['id'] ?? 1,
                                                              alertData: matchedWarning,
                                                              onResolved: loadAlerts,
                                                            ),
                                                          ),
                                                        );
                                                        if (!mounted) return;
                                                      if (res == true) loadAlerts();
                                                      } else {
                                                        ScaffoldMessenger.of(context).hideCurrentSnackBar();
                                                        ScaffoldMessenger.of(context).showSnackBar(
                                                          SnackBar(
                                                            content: Text(
                                                              'Ghế $tappedSeat không có cảnh báo vi phạm.',
                                                            ),
                                                            duration: const Duration(seconds: 1),
                                                          ),
                                                        );
                                                      }
                                                    },
                                                  ),
                                                ],
                                              ),
                                            ),
                                          );
                                        },
                                      ),

                                      if ((first['vip_seat_hopping'] as List?)?.isNotEmpty ?? false)
                                        Padding(
                                          padding: const EdgeInsets.fromLTRB(14, 4, 14, 2),
                                          child: Container(
                                            width: double.infinity,
                                            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
                                            decoration: BoxDecoration(
                                              color: const Color(0xFFF59E0B).withValues(alpha: 0.14),
                                              borderRadius: BorderRadius.circular(8),
                                              border: Border.all(color: const Color(0xFFF59E0B).withValues(alpha: 0.6)),
                                            ),
                                            child: Text(
                                              '🔄 VIP Seat Hopping: ${(first['vip_seat_hopping'] as List).map((p) => p['message'] ?? 'Từ ${p['from_seat']} -> ${p['to_seat']}').join(' • ')}',
                                              style: const TextStyle(
                                                color: Color(0xFFD97706),
                                                fontSize: 11,
                                                fontWeight: FontWeight.w700,
                                              ),
                                            ),
                                          ),
                                        ),

                                      const SizedBox(height: 10),

                                      // Nút Quét lại AI theo phòng (có hiệu ứng nhạt đi + đếm giây cooldown)
                                      Builder(
                                        builder: (_) {
                                          final normRoom = ApiClient.normalizeRoomId(roomId);
                                          final isScanning = _scanningRooms.contains(normRoom);
                                          final cooldownSec =
                                              ApiClient.getEffectiveScanCooldownSeconds(normRoom);
                                          final isCoolingDown = !isScanning && cooldownSec > 0;
                                          final isDisabled = isScanning || isCoolingDown;
                                          const Color aiAccent = Color(0xFF0284C7);

                                          return Padding(
                                            padding: const EdgeInsets.fromLTRB(14, 0, 14, 8),
                                            child: AnimatedOpacity(
                                              opacity: isCoolingDown ? 0.5 : 1.0,
                                              duration: const Duration(milliseconds: 220),
                                              child: SizedBox(
                                                width: double.infinity,
                                                height: 40,
                                                child: OutlinedButton.icon(
                                                  onPressed: isDisabled
                                                      ? null
                                                      : () => _handleRescanRoom(
                                                          roomId,
                                                          showId,
                                                          roomName,
                                                        ),
                                                  icon: isScanning
                                                      ? const SizedBox(
                                                          width: 14,
                                                          height: 14,
                                                          child: CircularProgressIndicator(
                                                            strokeWidth: 2,
                                                            color: aiAccent,
                                                          ),
                                                        )
                                                      : Icon(
                                                          isCoolingDown
                                                              ? Icons.hourglass_top_rounded
                                                              : Icons.radar_rounded,
                                                          size: 16,
                                                        ),
                                                  label: Text(
                                                    isScanning
                                                        ? 'Đang quét lại AI...'
                                                        : isCoolingDown
                                                        ? 'Chờ ${cooldownSec}s để quét lại...'
                                                        : 'Quét lại AI kiểm tra phòng này',
                                                    style: const TextStyle(
                                                      fontWeight: FontWeight.w700,
                                                      fontSize: 12,
                                                    ),
                                                  ),
                                                  style: OutlinedButton.styleFrom(
                                                    foregroundColor: aiAccent,
                                                    disabledForegroundColor: isScanning
                                                        ? aiAccent
                                                        : CSAppColors.muted,
                                                    backgroundColor: isCoolingDown
                                                        ? CSAppColors.surfaceStrong
                                                        : aiAccent.withValues(alpha: 0.08),
                                                    side: BorderSide(
                                                      color: isCoolingDown
                                                          ? CSAppColors.border
                                                          : aiAccent.withValues(alpha: 0.6),
                                                    ),
                                                    shape: RoundedRectangleBorder(
                                                      borderRadius: BorderRadius.circular(8),
                                                    ),
                                                  ),
                                                ),
                                              ),
                                            ),
                                          );
                                        },
                                      ),

                                      // Hàng nút bấm: Xử lý 1 chạm & Xem chi tiết
                                      Padding(
                                        padding: const EdgeInsets.fromLTRB(14, 0, 14, 12),
                                        child: Row(
                                          children: [
                                            Expanded(
                                              child: ElevatedButton.icon(
                                                style: ElevatedButton.styleFrom(
                                                  backgroundColor: CSAppColors.danger,
                                                  foregroundColor: Colors.white,
                                                  padding: const EdgeInsets.symmetric(vertical: 10),
                                                  shape: RoundedRectangleBorder(
                                                    borderRadius: BorderRadius.circular(8),
                                                  ),
                                                ),
                                                onPressed: _isBatchResolving
                                                    ? null
                                                    : () => _showResolveOptionsSheet(roomId, showId, roomName, totalRoomAlerts),
                                                icon: const Icon(Icons.check_circle_outline, size: 18),
                                                label: Text(
                                                  'XỬ LÝ TOÀN BỘ PHÒNG ($totalRoomAlerts GHẾ)',
                                                  style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 12),
                                                ),
                                              ),
                                            ),
                                            const SizedBox(width: 8),
                                            IconButton(
                                              tooltip: isExpanded ? 'Thu gọn' : 'Xem từng ghế',
                                              style: IconButton.styleFrom(
                                                backgroundColor: CSAppColors.surfaceStrong,
                                                shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                                              ),
                                              icon: Icon(
                                                isExpanded ? Icons.expand_less : Icons.expand_more,
                                                color: CSAppColors.textPrimary,
                                              ),
                                              onPressed: () {
                                                setState(() {
                                                  if (isExpanded) {
                                                    _expandedRooms.remove(groupKey);
                                                  } else {
                                                    _expandedRooms.add(groupKey);
                                                  }
                                                });
                                              },
                                            ),
                                          ],
                                        ),
                                      ),

                                      // Danh sách chi tiết từng ghế khi bấm mở rộng (chỉ hiển thị các ghế thật, kèm banner vượt ngưỡng riêng nếu có)
                                      if (isExpanded)
                                        Container(
                                          padding: const EdgeInsets.fromLTRB(14, 6, 14, 12),
                                          decoration: BoxDecoration(
                                            color: CSAppColors.surfaceStrong,
                                            borderRadius: const BorderRadius.vertical(bottom: Radius.circular(10)),
                                          ),
                                          child: Column(
                                            children: [
                                              if (hasOverCapacity)
                                                Container(
                                                  width: double.infinity,
                                                  margin: const EdgeInsets.only(top: 6, bottom: 4),
                                                  padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                                                  decoration: BoxDecoration(
                                                    color: const Color(0xFFF59E0B).withValues(alpha: 0.14),
                                                    borderRadius: BorderRadius.circular(8),
                                                    border: Border.all(
                                                      color: const Color(0xFFF59E0B).withValues(alpha: 0.55),
                                                    ),
                                                  ),
                                                  child: const Row(
                                                    children: [
                                                      Icon(Icons.groups_rounded, color: Color(0xFFD97706), size: 18),
                                                      SizedBox(width: 8),
                                                      Expanded(
                                                        child: Text(
                                                          'Cảnh báo tổng hợp: Phòng vượt ngưỡng chênh lệch tải đã cấu hình (không tính thêm vào số ghế).',
                                                          style: TextStyle(
                                                            color: Color(0xFFD97706),
                                                            fontSize: 11,
                                                            fontWeight: FontWeight.w700,
                                                          ),
                                                        ),
                                                      ),
                                                    ],
                                                  ),
                                                ),
                                              ...seatAlerts.map((warning) {
                                                final atype = warning['alert_type']?.toString() ?? '';
                                                final color = _color(atype);
                                                final isHopping = warning['suspected_type'] == 'vip_seat_hopping';
                                                final isDup = atype == 'duplicate_scan';
                                                final isForged = atype == 'forged_ticket';
                                                final isIll = atype == 'illegal_occupant' || isDup || isForged;
                                                final seat = warning['seat_id'] ?? 'N/A';
                                                final tier = warning['seat_tier']?.toString() ?? '';
                                                final title = isHopping
                                                    ? '🔄 Nghi vấn tự ý chuyển từ ghế Thường ${warning["hopping_from"]} lên VIP $seat'
                                                    : isDup
                                                        ? '⚠️ Gian lận quét trùng vé đa thiết bị'
                                                        : isForged
                                                            ? '🚨 Phát hiện vé giả mạo chữ ký số'
                                                            : isIll
                                                                ? 'Khách ngồi sai ghế / Không có vé'
                                                                : 'Ghế trống bất thường (Đã có vé)';

                                                return Padding(
                                                  padding: const EdgeInsets.only(top: 8),
                                                  child: InkWell(
                                                    onTap: () async {
                                                      final res = await Navigator.push(
                                                        context,
                                                        MaterialPageRoute(
                                                          builder: (_) => CSWarningDetailScreen(
                                                            alertId: warning['id'] ?? 1,
                                                            alertData: warning,
                                                            onResolved: loadAlerts,
                                                          ),
                                                        ),
                                                      );
                                                      if (!mounted) return;
                                                      if (res == true) loadAlerts();
                                                    },
                                                    child: Container(
                                                      padding: const EdgeInsets.all(10),
                                                      decoration: BoxDecoration(
                                                        color: CSAppColors.surface,
                                                        borderRadius: BorderRadius.circular(8),
                                                        border: Border.all(color: color.withValues(alpha: 0.5)),
                                                      ),
                                                      child: Row(
                                                        children: [
                                                          Icon(isIll ? Icons.person_off : Icons.event_seat, color: color, size: 20),
                                                          const SizedBox(width: 8),
                                                          Expanded(
                                                            child: Column(
                                                              crossAxisAlignment: CrossAxisAlignment.start,
                                                              children: [
                                                                Text(title, style: TextStyle(color: color, fontWeight: FontWeight.bold, fontSize: 12)),
                                                                Text(
                                                                  'Vị trí ghế: $seat${tier == "VIP" ? " (Hạng VIP)" : (tier == "COUPLE" ? " (Ghế đôi)" : " (Hạng Thường)")}',
                                                                  style: TextStyle(fontSize: 11, color: CSAppColors.muted),
                                                                ),
                                                              ],
                                                            ),
                                                          ),
                                                          Icon(Icons.arrow_forward_ios, size: 12, color: CSAppColors.muted),
                                                        ],
                                                      ),
                                                    ),
                                                  ),
                                                );
                                              }),
                                            ],
                                          ),
                                        ),
                                    ],
                                  ),
                                ),
                              );
                            }),
                            ],
                          ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildSourceFilterChip({
    required String id,
    required String label,
    required IconData icon,
    required Color activeColor,
  }) {
    final bool selected = _sourceFilter == id;
    return InkWell(
      onTap: () => setState(() => _sourceFilter = id),
      borderRadius: BorderRadius.circular(999),
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
        decoration: BoxDecoration(
          color: selected
              ? activeColor.withValues(alpha: 0.16)
              : CSAppColors.surfaceStrong,
          borderRadius: BorderRadius.circular(999),
          border: Border.all(
            color: selected ? activeColor : CSAppColors.border,
            width: selected ? 1.4 : 1.0,
          ),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(
              icon,
              size: 13,
              color: selected ? activeColor : CSAppColors.muted,
            ),
            const SizedBox(width: 5),
            Text(
              label,
              style: TextStyle(
                fontSize: 11,
                fontWeight: selected ? FontWeight.w800 : FontWeight.w600,
                color: selected ? activeColor : CSAppColors.textSecondary,
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildCleanManualScanBanner(Map<String, dynamic> summary) {
    final roomName = _formatRoomName(summary['room_id']?.toString());
    final showId = summary['show_id']?.toString() ?? '';
    final showTime = showId.contains('T') ? showId.split('T')[1] : showId;
    final people = summary['detected_people'] ?? 0;
    final tickets = summary['scanned_tickets'] ?? 0;
    final scannedAt = _formatShortTime(summary['scanned_at']?.toString());

    return Padding(
      padding: const EdgeInsets.only(bottom: 12),
      child: Container(
        padding: const EdgeInsets.all(12),
        decoration: BoxDecoration(
          color: CSAppColors.success.withValues(alpha: 0.1),
          borderRadius: BorderRadius.circular(12),
          border: Border.all(
            color: CSAppColors.success.withValues(alpha: 0.55),
            width: 1.4,
          ),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                  decoration: BoxDecoration(
                    color: const Color(0xFF0284C7).withValues(alpha: 0.16),
                    borderRadius: BorderRadius.circular(999),
                    border: Border.all(
                      color: const Color(0xFF0284C7).withValues(alpha: 0.6),
                    ),
                  ),
                  child: const Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Icon(Icons.person_rounded, size: 11, color: Color(0xFF0284C7)),
                      SizedBox(width: 4),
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
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    scannedAt.isNotEmpty ? 'Quét lúc $scannedAt' : 'Vừa quét xong',
                    style: TextStyle(fontSize: 10.5, color: CSAppColors.muted),
                  ),
                ),
                InkWell(
                  onTap: () {
                    ApiClient.dismissLastManualScanSummary();
                    setState(() {});
                  },
                  child: Icon(Icons.close, size: 16, color: CSAppColors.muted),
                ),
              ],
            ),
            const SizedBox(height: 8),
            Row(
              children: [
                const Icon(Icons.verified_outlined, color: CSAppColors.success, size: 20),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    '$roomName • Suất $showTime: Khớp 100% (0 vi phạm)',
                    style: const TextStyle(
                      fontWeight: FontWeight.w800,
                      fontSize: 13,
                      color: CSAppColors.success,
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 4),
            Text(
              'Trong rạp: $people người  •  Vé đã quét: $tickets vé',
              style: TextStyle(
                fontSize: 11.5,
                fontWeight: FontWeight.w600,
                color: CSAppColors.textPrimary,
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildMiniLegendDot(Color color, String label) {
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        Container(
          width: 10,
          height: 10,
          decoration: BoxDecoration(
            color: color,
            borderRadius: BorderRadius.circular(3),
          ),
        ),
        const SizedBox(width: 4),
        Text(
          label,
          style: TextStyle(
            fontSize: 10.5,
            fontWeight: FontWeight.w700,
            color: CSAppColors.textSecondary,
          ),
        ),
      ],
    );
  }

  Widget _buildMetricTile({
    required String label,
    required String value,
    required IconData icon,
    required Color color,
  }) {
    return Container(
      padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 6),
      decoration: BoxDecoration(
        color: CSAppColors.surfaceStrong,
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: color.withValues(alpha: 0.3)),
      ),
      child: Column(
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              Icon(icon, color: color, size: 14),
              const SizedBox(width: 4),
              Text(
                value,
                style: TextStyle(
                  color: color,
                  fontWeight: FontWeight.w900,
                  fontSize: 15,
                ),
              ),
            ],
          ),
          const SizedBox(height: 2),
          Text(
            label,
            style: TextStyle(color: CSAppColors.muted, fontSize: 10),
            textAlign: TextAlign.center,
          ),
        ],
      ),
    );
  }
}

class BoxSideShadow extends BoxShadow {
  const BoxSideShadow({
    super.color = const Color(0x33000000),
    super.offset = Offset.zero,
    super.blurRadius = 0.0,
    super.spreadRadius = 0.0,
  });
}
