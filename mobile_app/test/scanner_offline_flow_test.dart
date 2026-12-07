import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:hive/hive.dart';
import 'package:mobile_app/core/database/hive_service.dart';
import 'package:mobile_app/core/network/api_client.dart';
import 'package:mobile_app/features/scanner/presentation/scanner_screen.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

class _TestCamera extends MobileScannerPlatform {
  @override
  Stream<BarcodeCapture?> get barcodesStream => const Stream.empty();

  @override
  Stream<TorchState> get torchStateStream => const Stream.empty();

  @override
  Stream<double> get zoomScaleStateStream => const Stream.empty();

  @override
  Future<MobileScannerViewAttributes> start(StartOptions options) async {
    return MobileScannerViewAttributes(
      cameraDirection: options.cameraDirection,
      currentTorchMode: TorchState.unavailable,
      size: const Size(640, 480),
    );
  }

  @override
  Widget buildCameraView() => const ColoredBox(color: Colors.black);

  @override
  Future<void> stop() async {}

  @override
  Future<void> dispose() async {}
}

void main() {
  const room = 'room1';
  const show = '2099-12-05T15:05';
  const ticket = 'ZZTEST-OFFLINE-SCANNER';
  late Directory directory;
  late MobileScannerPlatform originalPlatform;

  setUp(() async {
    directory = await Directory.systemTemp.createTemp('cs_offline_scanner_');
    Hive.init(directory.path);
    await Hive.openBox<String>('scanned_tickets_box');
    await Hive.openBox<String>('scan_history_box');
    await HiveService.setServerUrl('http://127.0.0.1:1');
    ApiClient.setTicketQrPublicKeyForTest('Kh2ZJ95QJebzAhF2G_Hq3E4fHALdxmS4DG8F-88eO0A');
    originalPlatform = MobileScannerPlatform.instance;
    MobileScannerPlatform.instance = _TestCamera();
  });

  tearDown(() async {
    ApiClient.logout();
    MobileScannerPlatform.instance = originalPlatform;
    await Hive.close();
    await directory.delete(recursive: true);
  });

  testWidgets('Đồng bộ cạnh Lịch sử vé và giữ vé chờ khi mất mạng', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(640, 1440);
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.reset);
    await tester.pumpWidget(
      const MaterialApp(
        home: ScannerScreen(roomId: room, showId: show),
      ),
    );
    await tester.pump(const Duration(milliseconds: 500));

    final history = find.text('Lịch sử vé');
    final sync = find.text('Đồng bộ');
    expect(tester.getCenter(history).dy, tester.getCenter(sync).dy);
    expect(tester.getCenter(history).dx, lessThan(tester.getCenter(sync).dx));

    await tester.tap(sync);
    await tester.pumpAndSettle();
    expect(find.text('Không có vé chờ đồng bộ.'), findsOneWidget);
    ScaffoldMessenger.of(tester.element(sync)).removeCurrentSnackBar();

    final pending = jsonEncode({
      'room': room,
      'show': show,
      'ticket': ticket,
      'seat': 'C11',
    });
    await tester.runAsync(() async {
      await HiveService.saveScannedTicket(pending);
      await tester.tap(sync);
    });
    final failure = find.text(
      'Chưa thể đồng bộ vé. Kiểm tra kết nối rồi thử lại.',
    );
    for (var i = 0; i < 40 && failure.evaluate().isEmpty; i++) {
      await tester.pump(const Duration(milliseconds: 25));
      await tester.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 20)),
      );
    }

    expect(failure, findsOneWidget);
    expect(HiveService.getAllScannedTickets(), [pending]);
    expect(sync, findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
  });

  for (final changedSeat in [false, true]) {
    testWidgets(
      changedSeat ? 'TC05 từ chối QR đổi ghế và không lưu vé' : 'TC04 scanner chấp nhận vé QR và giữ vé chờ đồng bộ khi ngoại tuyến',
      (tester) async {
        tester.view.physicalSize = const Size(1000, 1800);
        tester.view.devicePixelRatio = 2;
        addTearDown(tester.view.reset);

        await tester.pumpWidget(
          const MaterialApp(
            home: ScannerScreen(roomId: room, showId: show),
          ),
        );
        await tester.pump(const Duration(milliseconds: 500));
        const signature = 'ed25519.qzRbabXlzaF53eQrcZvx14QB8qwO2h_FB0QxZdPKoLyERy8cgVkVK5tu_8JCOnck8brhi6FXenA2ScI_NQI6Ag';
        final scanner = tester.widget<MobileScanner>(
          find.byType(MobileScanner),
        );
        final detection = BarcodeCapture(
          barcodes: [
            Barcode(
              rawValue: jsonEncode({
                'v': 2,
                'room': room,
                'show': show,
                'ticket': ticket,
                'seat': changedSeat ? 'C10' : 'C11',
                'sig': signature,
              }),
            ),
          ],
        );
        await tester.runAsync(() async {
          // Keep Hive's real file I/O outside the widget test's fake clock.
          scanner.onDetect!(detection);
          if (!changedSeat) {
            for (
              var i = 0;
              i < 30 && HiveService.getAllScannedTickets().isEmpty;
              i++
            ) {
              await Future<void>.delayed(const Duration(milliseconds: 20));
            }
          }
        });
        final status = find.text(
          changedSeat ? 'VÉ GIẢ MẠO (SAI CHỮ KÝ SỐ)' : 'QUÉT THÀNH CÔNG',
        );
        for (var i = 0; i < 40 && status.evaluate().isEmpty; i++) {
          await tester.pump(const Duration(milliseconds: 25));
          await tester.runAsync(
            () => Future<void>.delayed(const Duration(milliseconds: 20)),
          );
        }
        expect(status, findsOneWidget);
        if (changedSeat) {
          expect(HiveService.findScanRecord(ticket), isNull);
          expect(HiveService.getAllScannedTickets(), isEmpty);
        } else {
          expect(HiveService.findScanRecord(ticket)?.seat, 'C11');
          expect(HiveService.getAllScannedTickets(), hasLength(1));
        }

        Navigator.of(tester.element(status)).pop();
        await tester.pump(const Duration(milliseconds: 500));
        await tester.pump(const Duration(seconds: 3));
        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pump();
      },
    );
  }
}
