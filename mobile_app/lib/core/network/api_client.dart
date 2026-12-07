import 'package:flutter/foundation.dart';
import 'package:dio/dio.dart';
import 'package:cryptography/cryptography.dart';

import 'dart:convert';
import 'dart:math';

import '../database/hive_service.dart';

class ApiClient {
  static String get baseUrl => HiveService.getServerUrl();

  static const Set<String> vipRows = {'F', 'G', 'H', 'I', 'J'};

  /// Chuẩn hóa mã ghế (A1 -> A01, 'g9' -> 'G09', 'C 4' -> 'C04', 'f12' -> 'F12')
  static String normalizeSeatCode(String seat) {
    final clean = seat.trim();
    final match = RegExp(r'^([a-zA-Z]+)\s*(\d+)$').firstMatch(clean);
    if (match != null) {
      final row = match.group(1)!.toUpperCase();
      final num = int.tryParse(match.group(2)!) ?? 0;
      return '$row${num.toString().padLeft(2, '0')}';
    }
    return clean.toUpperCase();
  }

  /// Chuẩn hóa mã phòng ('ROOM1' / '1' / 'seats_config_room1' -> 'room1') khớp security.py
  static String normalizeRoomId(String room) {
    final r = room.trim().toLowerCase().replaceAll('seats_config_', '');
    if (r.isNotEmpty && RegExp(r'^\d+$').hasMatch(r)) {
      return 'room$r';
    }
    return r;
  }

  /// Xác định hạng ghế: VIP (hàng F, G, H, I, J) hoặc STANDARD (hàng A..E, K, L)
  static String getSeatTier(String seat) {
    final clean = normalizeSeatCode(seat);
    if (clean.isEmpty) return 'STANDARD';
    return vipRows.contains(clean[0]) ? 'VIP' : 'STANDARD';
  }

  static final _ticketSignatureAlgorithm = Ed25519();
  static SimplePublicKey? _ticketQrPublicKey;
  static bool get canVerifyTicketQr => _ticketQrPublicKey != null;

  static SimplePublicKey? _decodeTicketQrPublicKey(String? encoded) {
    if (encoded == null || encoded.length != 43) return null;
    try {
      final key = base64Url.decode(base64Url.normalize(encoded));
      return key.length == 32
          ? SimplePublicKey(key, type: KeyPairType.ed25519)
          : null;
    } on FormatException {
      return null;
    }
  }

  @visibleForTesting
  static void setTicketQrPublicKeyForTest(String encoded) {
    _ticketQrPublicKey = _decodeTicketQrPublicKey(encoded);
  }

  /// Kiểm tra QR bằng khóa công khai nhận trong lúc đăng nhập.
  static Future<bool> verifyTicketQrSignature({
    required String room,
    required String show,
    required String ticket,
    required String seat,
    required String? signature,
  }) async {
    const prefix = 'ed25519.';
    final key = _ticketQrPublicKey;
    final signed = signature?.trim();
    if (key == null || signed == null || !signed.startsWith(prefix)) {
      return false;
    }
    final encoded = signed.substring(prefix.length);
    if (encoded.length != 86) return false;
    try {
      final bytes = base64Url.decode(base64Url.normalize(encoded));
      if (bytes.length != 64) return false;
      final canonical =
          '${normalizeRoomId(room)}|${show.trim()}|${ticket.trim()}|${normalizeSeatCode(seat)}';
      return await _ticketSignatureAlgorithm.verify(
        utf8.encode(canonical),
        signature: Signature(bytes, publicKey: key),
      );
    } on FormatException {
      return false;
    }
  }

  /// Danh sách xung đột quét trùng đa thiết bị từ lần đồng bộ gần nhất
  static List<Map<String, dynamic>> lastSyncConflicts = [];
  static String? lastTicketSyncError;

  /// Cập nhật địa chỉ máy chủ động mà không cần build lại APK
  static void updateBaseUrl(String newUrl) {
    HiveService.setServerUrl(newUrl);
    _dio.options.baseUrl = HiveService.getServerUrl();
  }

  static Map<String, dynamic>? currentUser;
  static String? authToken;
  static String? lastLoginError;

  /// Theo dõi thời gian đếm ngược (cooldown) quét AI theo từng phòng chiếu & toàn cục trên toàn app
  static final Map<String, DateTime> _roomScanCooldownUntil = {};
  static DateTime? _globalScanCooldownUntil;
  static const int defaultScanCooldownSeconds = 10;
  static const int defaultGlobalScanCooldownSeconds = 5;

  /// Lưu kết quả phiên quét AI thủ công gần nhất của nhân viên hiện tại (kể cả khi 0 vi phạm)
  static Map<String, dynamic>? lastManualScanSummary;

  static int getRemainingScanCooldownSeconds(String roomId) {
    final key = normalizeRoomId(roomId);
    final until = _roomScanCooldownUntil[key];
    if (until == null) return 0;
    final diffMs = until.difference(DateTime.now()).inMilliseconds;
    if (diffMs <= 0) {
      _roomScanCooldownUntil.remove(key);
      return 0;
    }
    return (diffMs / 1000).ceil();
  }

  static int getRemainingGlobalScanCooldownSeconds() {
    final until = _globalScanCooldownUntil;
    if (until == null) return 0;
    final diffMs = until.difference(DateTime.now()).inMilliseconds;
    if (diffMs <= 0) {
      _globalScanCooldownUntil = null;
      return 0;
    }
    return (diffMs / 1000).ceil();
  }

  static int getEffectiveScanCooldownSeconds(String roomId) {
    final roomRem = getRemainingScanCooldownSeconds(roomId);
    final globalRem = getRemainingGlobalScanCooldownSeconds();
    return roomRem > globalRem ? roomRem : globalRem;
  }

  static void setRoomScanCooldown(String roomId, int seconds) {
    final key = normalizeRoomId(roomId);
    if (seconds <= 0) {
      _roomScanCooldownUntil.remove(key);
    } else {
      _roomScanCooldownUntil[key] =
          DateTime.now().add(Duration(seconds: seconds));
    }
  }

  static void setGlobalScanCooldown(int seconds) {
    if (seconds <= 0) {
      _globalScanCooldownUntil = null;
    } else {
      _globalScanCooldownUntil =
          DateTime.now().add(Duration(seconds: seconds));
    }
  }

  static void dismissLastManualScanSummary() {
    if (lastManualScanSummary != null) {
      lastManualScanSummary!['dismissed'] = true;
    }
  }

  static void logout() {
    currentUser = null;
    authToken = null;
    _ticketQrPublicKey = null;
    _roomScanCooldownUntil.clear();
    _globalScanCooldownUntil = null;
    lastManualScanSummary = null;
    _dio.options.headers.remove('Authorization');
  }

  /// Nhận diện ca trực tự động phủ kín 24h kèm khoảng đệm ±30 phút (UC01)
  static String getDynamicShiftLabel(
    String? role, [
    DateTime? time,
    String? assignedShift,
  ]) {
    final now = time ?? DateTime.now();
    final minuteOfDay = now.hour * 60 + now.minute;
    final r = (role ?? '').trim().toLowerCase();
    final isManager =
        r.contains('quản lý') || r.contains('manager') || r.contains('admin');

    final assigned =
        (assignedShift ?? currentUser?['shift']?.toString() ?? '').trim();

    if (isManager) {
      if (assigned == 'ca_sang' && minuteOfDay >= 420 && minuteOfDay <= 990) {
        return 'Ca sáng (07:30 - 16:00)';
      }
      if (assigned == 'ca_toi' && minuteOfDay >= 930 && minuteOfDay <= 1440) {
        return 'Ca tối (16:00 - 24:00)';
      }
      // Đệm 30 phút đầu ngày (07:00 - 07:30) và lấp khoảng trống 16:00 - 16:30
      if (minuteOfDay >= 420 && minuteOfDay < 960) {
        return 'Ca sáng (07:30 - 16:00)';
      } else if (minuteOfDay >= 960 && minuteOfDay < 1440) {
        return 'Ca tối (16:00 - 24:00)';
      } else {
        return 'Ca đêm (00:00 - 07:30)';
      }
    } else {
      if (assigned == 'ca_sang' && minuteOfDay >= 420 && minuteOfDay <= 810) {
        return 'Ca sáng (07:30 - 13:00)';
      }
      if (assigned == 'ca_chieu' && minuteOfDay >= 750 && minuteOfDay <= 990) {
        return 'Ca chiều (13:00 - 16:00)';
      }
      if (assigned == 'ca_toi' && minuteOfDay >= 930 && minuteOfDay <= 1410) {
        return 'Ca tối (16:00 - 23:00)';
      }
      // Đệm 30 phút trước ca sáng (07:00) và 30 phút bàn giao sau ca tối (23:30)
      if (minuteOfDay >= 420 && minuteOfDay < 780) {
        return 'Ca sáng (07:30 - 13:00)';
      } else if (minuteOfDay >= 780 && minuteOfDay < 960) {
        return 'Ca chiều (13:00 - 16:00)';
      } else if (minuteOfDay >= 960 && minuteOfDay <= 1410) {
        return 'Ca tối (16:00 - 23:00)';
      } else {
        return 'Ca đêm (23:00 - 07:30)';
      }
    }
  }

  static Future<bool> login(String username, String password) async {
    final cleanUser = username.trim();
    final cleanPass = password.trim();
    if (cleanUser.isEmpty || cleanPass.isEmpty) {
      lastLoginError = 'Vui lòng nhập đầy đủ tài khoản và mật khẩu';
      return false;
    }
    try {
      final response = await _dio.post(
        '/api/v1/login',
        data: {'username': cleanUser, 'password': cleanPass},
      );
      if (response.statusCode == 200) {
        currentUser = response.data['user'];
        authToken = response.data['token']?.toString();
        _ticketQrPublicKey = _decodeTicketQrPublicKey(
          response.data['ticket_qr_public_key']?.toString(),
        );
        if (authToken != null && authToken!.isNotEmpty) {
          _dio.options.headers['Authorization'] = 'Bearer $authToken';
        }
        lastLoginError = null;
        return true;
      }
      lastLoginError = response.data?['error']?.toString() ?? 'Lỗi đăng nhập';
      return false;
    } on DioException catch (e) {
      if (e.response != null &&
          e.response?.data is Map &&
          e.response?.data['error'] != null) {
        lastLoginError = e.response?.data['error'].toString();
      } else if (e.type == DioExceptionType.connectionTimeout ||
          e.type == DioExceptionType.receiveTimeout) {
        lastLoginError = 'Kết nối mạng quá chậm, vui lòng thử lại';
      } else {
        lastLoginError = 'Không thể kết nối đến máy chủ (kiểm tra Ngrok)';
      }
      debugPrint('[NETWORK] Login error: ${e.message}');
      return false;
    } catch (e) {
      lastLoginError = 'Lỗi kết nối: $e';
      debugPrint('[NETWORK] Login error: $e');
      return false;
    }
  }

  static final Dio _dio =
      Dio(
          BaseOptions(
            baseUrl: HiveService.getServerUrl(),
            connectTimeout: const Duration(seconds: 15),
            receiveTimeout: const Duration(seconds: 15),
            headers: {
              'ngrok-skip-browser-warning': 'true', // Bypass ngrok free warning
            },
          ),
        )
        ..interceptors.add(
          InterceptorsWrapper(
            onRequest: (options, handler) {
              if (authToken != null && authToken!.isNotEmpty) {
                options.headers['Authorization'] = 'Bearer $authToken';
              }
              handler.next(options);
            },
          ),
        );

  /// Hàm đóng gói danh sách vé quét được bắn lên AI Server (kèm chữ ký số & device_id)
  static Future<bool> syncTicketsToServer(String roomId, String showId) async {
    lastTicketSyncError = null;
    try {
      final rawTickets = HiveService.getAllScannedTickets();
      if (rawTickets.isEmpty) return true; // Không có gì để đồng bộ

      final Map<String, Map<String, List<Map<String, dynamic>>>> groups = {};
      final Map<String, Map<String, List<String>>> groupRawTickets = {};
      final deviceId = HiveService.getDeviceId();
      lastSyncConflicts = [];

      for (var raw in rawTickets) {
        try {
          final Map<String, dynamic> parsed = jsonDecode(raw);
          final ticketRoom = parsed['room']?.toString() ?? roomId;
          final ticketShow = parsed['show']?.toString() ?? showId;
          final seatStr = parsed['seat']?.toString() ?? '';

          groups.putIfAbsent(ticketRoom, () => {});
          groups[ticketRoom]!.putIfAbsent(ticketShow, () => []);
          groups[ticketRoom]![ticketShow]!.add({
            'ticket': parsed['ticket'],
            'seat': seatStr,
            'tier': parsed['tier'] ?? getSeatTier(seatStr),
            'sig': parsed['sig'] ?? parsed['signature'],
            'device_id': deviceId,
          });

          groupRawTickets.putIfAbsent(ticketRoom, () => {});
          groupRawTickets[ticketRoom]!.putIfAbsent(ticketShow, () => []);
          groupRawTickets[ticketRoom]![ticketShow]!.add(raw);
        } catch (e) {
          // Bỏ qua các chuỗi không hợp lệ
        }
      }

      bool allSuccess = true;
      List<String> successfullySyncedRawTickets = [];

      for (var rId in groups.keys) {
        for (var sId in groups[rId]!.keys) {
          final tickets = groups[rId]![sId]!;
          final rawList = groupRawTickets[rId]![sId]!;

          final formData = FormData.fromMap({
            'room_id': rId,
            'show_id': sId,
            'device_id': deviceId,
            'scanned_tickets': jsonEncode(tickets),
          });

          try {
            final response = await _dio.post(
              '/api/v1/sync_tickets',
              data: formData,
            );
            if (response.statusCode == 200 && response.data?['status'] == 'success') {
              debugPrint(
                '[NETWORK] Đồng bộ thành công ${tickets.length} vé cho phòng $rId, suất $sId',
              );
              final conflicts = response.data?['conflicts'];
              if (conflicts is List && conflicts.isNotEmpty) {
                for (final c in conflicts) {
                  if (c is Map) {
                    lastSyncConflicts.add(Map<String, dynamic>.from(c));
                  }
                }
              }
              final forged = response.data?['forged_tickets'];
              final rejected = <(String, String)>{};
              if (forged is List) {
                for (final item in forged.whereType<Map>()) {
                  rejected.add((
                    item['ticket']?.toString().trim() ?? '',
                    normalizeSeatCode(item['seat']?.toString() ?? ''),
                  ));
                }
              }
              if (rejected.isNotEmpty) {
                allSuccess = false;
                lastTicketSyncError =
                    'Có vé chưa đồng bộ vì chữ ký không được máy chủ chấp nhận. Cần đối soát với quản lý.';
              }
              for (var i = 0; i < tickets.length; i++) {
                final sent = tickets[i];
                final identity = (
                  sent['ticket']?.toString().trim() ?? '',
                  normalizeSeatCode(sent['seat']?.toString() ?? ''),
                );
                if (!rejected.contains(identity)) {
                  successfullySyncedRawTickets.add(rawList[i]);
                }
              }
            } else {
              allSuccess = false;
            }
          } catch (e) {
            debugPrint('[NETWORK] Lỗi đồng bộ phòng $rId suất $sId: $e');
            allSuccess = false;
          }
        }
      }

      if (successfullySyncedRawTickets.isNotEmpty) {
        await HiveService.clearTicketsAfterSync(successfullySyncedRawTickets);
      }

      return allSuccess;
    } catch (e) {
      debugPrint('[NETWORK] Lỗi đồng bộ chung: $e');
      return false;
    }
  }

  static Future<List<dynamic>> fetchRooms() async {
    try {
      final response = await _dio.get('/api/v1/rooms');
      if (response.statusCode == 200 && response.data['status'] == 'success') {
        return response.data['rooms'] ?? [];
      }
      return [];
    } catch (e) {
      debugPrint('[NETWORK] Lỗi fetchRooms: $e');
      return [];
    }
  }

  static Future<List<dynamic>> fetchShowtimes({
    String? roomId,
    String? date,
  }) async {
    try {
      final params = <String, dynamic>{};
      if (roomId != null && roomId.isNotEmpty) params['room_id'] = roomId;
      if (date != null && date.isNotEmpty) params['date'] = date;
      final response = await _dio.get(
        '/api/v1/showtimes',
        queryParameters: params.isEmpty ? null : params,
      );
      if (response.statusCode == 200 && response.data['status'] == 'success') {
        return response.data['showtimes'] ?? [];
      }
      return [];
    } catch (e) {
      debugPrint('[NETWORK] Lỗi fetchShowtimes: $e');
      return [];
    }
  }

  static Future<List<dynamic>> fetchAlerts({String? roomId}) async {
    try {
      final response = await _dio.get(
        '/api/v1/alerts',
        queryParameters: roomId != null ? {'room_id': roomId} : null,
      );
      if (response.statusCode == 200 && response.data['status'] == 'success') {
        return response.data['alerts'] ?? [];
      }
      return [];
    } catch (e) {
      debugPrint('[NETWORK] Lỗi fetchAlerts: $e');
      return [];
    }
  }

  static Future<List<dynamic>> fetchAlertsHistory({String? roomId}) async {
    try {
      final response = await _dio.get(
        '/api/v1/alerts/history',
        queryParameters: roomId != null ? {'room_id': roomId} : null,
      );
      if (response.statusCode == 200 && response.data['status'] == 'success') {
        return response.data['alerts'] ?? [];
      }
      return [];
    } catch (e) {
      debugPrint('[NETWORK] Lỗi fetchAlertsHistory: $e');
      return [];
    }
  }

  static Future<bool> createAlert({
    required String roomId,
    required String showId,
    required String alertType,
    required List<String> seats,
  }) async {
    try {
      final response = await _dio.post(
        '/api/v1/alerts',
        data: {
          'room_id': roomId,
          'show_id': showId,
          'alert_type': alertType,
          'seats': seats,
        },
      );
      return response.statusCode == 200 && response.data['status'] == 'success';
    } catch (e) {
      debugPrint('[NETWORK] Lỗi createAlert: $e');
      return false;
    }
  }

  static Future<bool> resolveAlert(
    int alertId, {
    String resolution = 'violation_handled',
  }) async {
    try {
      final response = await _dio.post(
        '/api/v1/resolve_alert/$alertId',
        data: {'resolution': resolution},
      );
      return response.statusCode == 200 && response.data['status'] == 'success';
    } catch (e) {
      debugPrint('[NETWORK] Lỗi resolveAlert: $e');
      return false;
    }
  }

  /// Xử lý hàng loạt toàn bộ cảnh báo của 1 phòng chiếu (One-Tap Batch Resolve)
  /// resolution: 'violation_handled' (mời về đúng ghế/ra ngoài) | 'ticket_verified' (bổ sung ghế vào Tập A)
  static Future<bool> resolveRoomAlerts(
    String roomId,
    String showId, {
    String resolution = 'violation_handled',
  }) async {
    try {
      final response = await _dio.post(
        '/api/v1/resolve_room_alerts',
        data: {
          'room_id': roomId,
          'show_id': showId,
          'resolution': resolution,
        },
      );
      return response.statusCode == 200 && response.data['status'] == 'success';
    } catch (e) {
      debugPrint('[NETWORK] Lỗi resolveRoomAlerts: $e');
      return false;
    }
  }

  static Future<List<dynamic>> fetchGroupedAlerts({String? roomId}) async {
    try {
      final response = await _dio.get(
        '/api/v1/alerts',
        queryParameters: roomId != null ? {'room_id': roomId} : null,
      );
      if (response.statusCode == 200 && response.data['status'] == 'success') {
        return response.data['grouped_alerts'] ?? [];
      }
      return [];
    } catch (e) {
      debugPrint('[NETWORK] Lỗi fetchGroupedAlerts: $e');
      return [];
    }
  }

  static Future<List<String>> fetchScannedSeatIds(
    String roomId,
    String showId,
  ) async {
    final response = await _dio.get(
      '/api/v1/tickets/seats',
      queryParameters: {'room_id': roomId, 'show_id': showId},
    );
    final data = response.data;
    if (data is! Map ||
        data['status'] != 'success' ||
        data['seat_ids'] is! List) {
      throw const FormatException('Phản hồi danh sách ghế không hợp lệ');
    }
    return (data['seat_ids'] as List).cast<String>().toList();
  }

  static Future<Map<String, dynamic>> createIncident({
    required String category,
    required String severity,
    required String title,
    required String description,
    String? roomId,
    String? showId,
    List<String> seatIds = const [],
  }) async {
    try {
      if (currentUser == null) throw Exception("Bạn chưa đăng nhập");

      final response = await _dio.post(
        '/api/v1/incidents',
        data: {
          'category': category,
          'severity': severity,
          'title': title,
          'description': description,
          'room_id': roomId,
          'show_id': showId,
          'seat_ids': seatIds,
          'reporter_id': currentUser!['id'],
          'reporter_name': currentUser!['name'],
          'reporter_role': currentUser!['role'],
        },
      );
      if (response.statusCode == 200 && response.data['status'] == 'success') {
        return {'success': true, 'data': response.data};
      }
      return {
        'success': false,
        'error': response.data['error'] ?? 'Lỗi không xác định',
      };
    } on DioException catch (e) {
      debugPrint('[NETWORK] Lỗi createIncident: $e');
      return {
        'success': false,
        'error': e.response?.data?['error'] ?? 'Lỗi kết nối máy chủ',
      };
    } catch (e) {
      debugPrint('[NETWORK] Lỗi createIncident: $e');
      return {'success': false, 'error': e.toString()};
    }
  }

  /// Chuyển đổi đường dẫn ảnh tương đối thành URL đầy đủ
  static String getImageUrl(String? path) {
    if (path == null || path.trim().isEmpty) return '';
    final clean = path.trim();
    if (clean.startsWith('http://') || clean.startsWith('https://')) {
      return clean;
    }
    final base = baseUrl.replaceAll(RegExp(r'/+$'), '');
    final prefix = clean.startsWith('/') ? '' : '/';
    return '$base$prefix$clean';
  }

  static Future<bool> uploadIncidentPhoto(
    int incidentId,
    dynamic fileOrBytes, {
    String? filename,
  }) async {
    try {
      MultipartFile multipartFile;
      if (fileOrBytes is Uint8List) {
        multipartFile = MultipartFile.fromBytes(
          fileOrBytes,
          filename: filename ?? ('incident_$incidentId.jpg'),
        );
      } else if (fileOrBytes is List<int>) {
        multipartFile = MultipartFile.fromBytes(
          Uint8List.fromList(fileOrBytes),
          filename: filename ?? ('incident_$incidentId.jpg'),
        );
      } else if (kIsWeb) {
        debugPrint(
          '[NETWORK] Trên Web bắt buộc phải truyền byte ảnh (Uint8List)',
        );
        return false;
      } else {
        final pathStr = fileOrBytes.toString();
        final fname = filename ?? pathStr.split(RegExp(r'[/\\]')).last;
        multipartFile = await MultipartFile.fromFile(pathStr, filename: fname);
      }
      final formData = FormData.fromMap({'image': multipartFile});
      final response = await _dio.post(
        '/api/v1/incidents/$incidentId/photo',
        data: formData,
      );
      return response.statusCode == 200 && response.data['status'] == 'success';
    } catch (e) {
      debugPrint('[NETWORK] Lỗi uploadIncidentPhoto: $e');
      return false;
    }
  }

  static Future<List<dynamic>> getIncidents({
    String? roomId,
    String? status,
    String? category,
    int? limit,
  }) async {
    try {
      final queryParams = <String, dynamic>{};
      if (roomId != null) queryParams['room_id'] = roomId;
      if (status != null) queryParams['status'] = status;
      if (category != null) queryParams['category'] = category;
      if (limit != null) queryParams['limit'] = limit;

      final response = await _dio.get(
        '/api/v1/incidents',
        queryParameters: queryParams,
      );
      if (response.statusCode == 200 && response.data['status'] == 'success') {
        return response.data['incidents'] ?? [];
      }
      return [];
    } catch (e) {
      debugPrint('[NETWORK] Lỗi getIncidents: $e');
      return [];
    }
  }

  static Future<Map<String, dynamic>?> getIncident(int id) async {
    try {
      final response = await _dio.get('/api/v1/incidents/$id');
      if (response.statusCode == 200 && response.data['status'] == 'success') {
        return response.data['incident'];
      }
      return null;
    } catch (e) {
      debugPrint('[NETWORK] Lỗi getIncident: $e');
      return null;
    }
  }

  static Future<Map<String, dynamic>> resolveIncident(int incidentId) async {
    try {
      if (currentUser == null) throw Exception("Bạn chưa đăng nhập");

      final response = await _dio.post(
        '/api/v1/incidents/$incidentId/resolve',
        data: {
          'resolver_id': currentUser!['id'],
          'resolver_name': currentUser!['name'],
        },
      );
      if (response.statusCode == 200 && response.data['status'] == 'success') {
        return {'success': true, 'data': response.data};
      }
      return {
        'success': false,
        'error': response.data['error'] ?? 'Lỗi không xác định',
      };
    } on DioException catch (e) {
      debugPrint('[NETWORK] Lỗi resolveIncident: $e');
      return {
        'success': false,
        'error': e.response?.data?['error'] ?? 'Lỗi kết nối máy chủ',
      };
    } catch (e) {
      debugPrint('[NETWORK] Lỗi resolveIncident: $e');
      return {'success': false, 'error': e.toString()};
    }
  }

  static Future<List<dynamic>> getIncidentCategories() async {
    try {
      final response = await _dio.get('/api/v1/incident_categories');
      if (response.statusCode == 200 && response.data['status'] == 'success') {
        return response.data['categories'] ?? [];
      }
      return [];
    } catch (e) {
      debugPrint('[NETWORK] Lỗi getIncidentCategories: $e');
      return [];
    }
  }

  static Future<Map<String, dynamic>> deleteIncident(int incidentId) async {
    try {
      final response = await _dio.delete('/api/v1/incidents/$incidentId');
      if (response.statusCode == 200 && response.data['status'] == 'success') {
        return {'success': true, 'data': response.data};
      }
      return {
        'success': false,
        'error': response.data['error'] ?? 'Lỗi không xác định',
      };
    } catch (e) {
      debugPrint('[NETWORK] Lỗi deleteIncident: $e');
      return {'success': false, 'error': e.toString()};
    }
  }

  static Future<bool> clearResolvedIncidents() async {
    try {
      final response = await _dio.delete('/api/v1/incidents/resolved/clear');
      return response.statusCode == 200 && response.data['status'] == 'success';
    } catch (e) {
      debugPrint('[NETWORK] Lỗi clearResolvedIncidents: $e');
      return false;
    }
  }

  /// Đồng bộ trạng thái cooldown hiện tại từ Server cho phòng chiếu
  static Future<void> syncRoomScanStatus(String roomId) async {
    final cleanRoom = normalizeRoomId(roomId);
    if (cleanRoom.isEmpty) return;
    try {
      final response = await _dio.get('/api/v1/rooms/$cleanRoom/scan_status');
      if (response.statusCode == 200 &&
          response.data is Map &&
          response.data['status'] == 'success') {
        final roomRem =
            (response.data['cooldown_remaining_seconds'] as num?)?.toInt() ?? 0;
        final userRem =
            (response.data['user_cooldown_remaining_seconds'] as num?)
                ?.toInt() ??
            0;
        if (roomRem > getRemainingScanCooldownSeconds(cleanRoom)) {
          setRoomScanCooldown(cleanRoom, roomRem);
        }
        if (userRem > getRemainingGlobalScanCooldownSeconds()) {
          setGlobalScanCooldown(userRem);
        }
      }
    } catch (_) {
      // Bỏ qua lỗi mạng nhẹ khi kiểm tra trạng thái nền
    }
  }

  /// Kích hoạt quét AI trực tiếp từ camera phòng chiếu trên Server (không truyền ảnh khách về điện thoại)
  static Future<Map<String, dynamic>> triggerRoomAiScan(
    String roomId,
    String showId,
  ) async {
    final cleanRoom = normalizeRoomId(roomId);
    final cleanShow = showId.trim();
    if (cleanRoom.isEmpty || cleanShow.isEmpty) {
      return {
        'success': false,
        'isCooldown': false,
        'error': 'Thiếu thông tin phòng chiếu hoặc suất chiếu để quét AI.',
      };
    }
    try {
      final random = Random.secure();
      final bytes = List.generate(16, (_) => random.nextInt(256));
      bytes[6] = (bytes[6] & 0x0f) | 0x40;
      bytes[8] = (bytes[8] & 0x3f) | 0x80;
      final scanId = bytes.map((byte) => byte.toRadixString(16).padLeft(2, '0')).join();
      final response = await _dio.post(
        '/api/v1/rooms/$cleanRoom/scan_now',
        data: {'show_id': cleanShow, 'scan_id': scanId},
        options: Options(receiveTimeout: const Duration(seconds: 30)),
      );
      if (response.statusCode == 200 &&
          response.data is Map &&
          response.data['status'] == 'success') {
        final data = Map<String, dynamic>.from(response.data as Map);
        final cooldownSec =
            (data['cooldown_seconds'] as num?)?.toInt() ??
            defaultScanCooldownSeconds;
        final globalCooldownSec =
            (data['global_cooldown_seconds'] as num?)?.toInt() ??
            defaultGlobalScanCooldownSeconds;
        setRoomScanCooldown(cleanRoom, cooldownSec);
        setGlobalScanCooldown(globalCooldownSec);

        final summary = (data['summary'] is Map)
            ? Map<String, dynamic>.from(data['summary'] as Map)
            : <String, dynamic>{};
        final alerts = (data['alerts'] is Map)
            ? Map<String, dynamic>.from(data['alerts'] as Map)
            : <String, dynamic>{};
        final cam = (data['camera_capture'] is Map)
            ? Map<String, dynamic>.from(data['camera_capture'] as Map)
            : <String, dynamic>{};
        final illegalCount =
            (alerts['illegal_occupants'] as List?)?.length ?? 0;
        final missingCount = (alerts['missing_guests'] as List?)?.length ?? 0;
        lastManualScanSummary = {
          'room_id': cleanRoom,
          'show_id': cleanShow,
          'detected_people': summary['total_detected_people'] ?? 0,
          'scanned_tickets': (summary['tap_A_from_app'] as List?)?.length ?? 0,
          'violations_count': illegalCount + missingCount,
          'illegal_count': illegalCount,
          'missing_count': missingCount,
          'video_timestamp_label': cam['video_timestamp_label']?.toString(),
          'inference_time_ms': (summary['inference_time_ms'] as num?)?.round(),
          'scanned_at': DateTime.now().toIso8601String(),
          'dismissed': false,
        };

        return {
          'success': true,
          'isCooldown': false,
          'cooldown_seconds': cooldownSec,
          'global_cooldown_seconds': globalCooldownSec,
          'data': data,
        };
      }
      final errMsg = (response.data is Map)
          ? (response.data['error']?.toString() ?? 'Không thể quét AI.')
          : 'Không thể quét AI.';
      return {'success': false, 'isCooldown': false, 'error': errMsg};
    } on DioException catch (e) {
      final status = e.response?.statusCode;
      final respData = e.response?.data;
      if (status == 429 && respData is Map) {
        final retryAfter =
            (respData['retry_after_seconds'] as num?)?.toInt() ??
            defaultScanCooldownSeconds;
        final scope = respData['cooldown_scope']?.toString() ?? 'room';
        if (scope == 'user') {
          setGlobalScanCooldown(retryAfter);
        } else {
          setRoomScanCooldown(cleanRoom, retryAfter);
        }
        return {
          'success': false,
          'isCooldown': true,
          'cooldown_scope': scope,
          'retry_after_seconds': retryAfter,
          'error':
              respData['error']?.toString() ??
              'Vui lòng chờ $retryAfter giây nữa để quét tiếp.',
        };
      }
      String errMsg = 'Không thể kết nối máy chủ AI (kiểm tra mạng/Ngrok).';
      if (respData is Map && respData['error'] != null) {
        errMsg = respData['error'].toString();
      } else if (e.type == DioExceptionType.receiveTimeout ||
          e.type == DioExceptionType.connectionTimeout) {
        errMsg = 'Quét AI quá thời gian chờ, vui lòng thử lại.';
      }
      debugPrint('[NETWORK] Lỗi triggerRoomAiScan: ${e.message}');
      return {'success': false, 'isCooldown': false, 'error': errMsg};
    } catch (e) {
      debugPrint('[NETWORK] Lỗi triggerRoomAiScan: $e');
      return {'success': false, 'isCooldown': false, 'error': e.toString()};
    }
  }
}
