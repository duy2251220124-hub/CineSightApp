import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:hive/hive.dart';

import 'package:mobile_app/core/database/hive_service.dart';
import 'package:mobile_app/core/network/api_client.dart';
import 'package:mobile_app/features/alerts/presentation/cs_damaged_seat_screen.dart';

void main() {
  test('Vé do backend ký hợp lệ, vé đổi ghế và chữ ký cũ bị từ chối', () async {
    const room = 'room1';
    const show = '2099-12-05T15:05';
    const ticket = 'ZZTEST-OFFLINE-01';
    ApiClient.setTicketQrPublicKeyForTest('Kh2ZJ95QJebzAhF2G_Hq3E4fHALdxmS4DG8F-88eO0A');
    addTearDown(ApiClient.logout);
    const signature = 'ed25519.nwAacyfMmbqKdfgDUX2CIVf0mwrja5ueWG1ZiidEYsd-iiSUwACT6JuoGAIwaz8BprOl8oyxcG3A6eSkSgtrAg';
    expect(await ApiClient.verifyTicketQrSignature(
      room: room, show: show, ticket: ticket, seat: 'C11', signature: signature,
    ), isTrue);
    expect(await ApiClient.verifyTicketQrSignature(
      room: room, show: show, ticket: ticket, seat: 'C10', signature: signature,
    ), isFalse);
    expect(await ApiClient.verifyTicketQrSignature(
      room: room, show: show, ticket: ticket, seat: 'C11', signature: '0000deadbeef0000',
    ), isFalse);
  });

  group('Báo ghế hư', () {
    testWidgets(
      'Không còn ghế chọn sẵn; chọn và bỏ chọn ghế trực tiếp trên sơ đồ Báo ghế hư',
      (tester) async {
        tester.view.physicalSize = const Size(1440, 2800);
        tester.view.devicePixelRatio = 2;
        addTearDown(tester.view.reset);

        await tester.pumpWidget(
          const MaterialApp(home: CSDamagedSeatScreen(roomId: 'room1')),
        );
        await tester.pumpAndSettle();

        // Ban đầu không có ghế nào được chọn sẵn.
        expect(find.text('Chưa chọn ghế nào'), findsOneWidget);

        // Chạm chọn F5 và H1 trên sơ đồ 2D.
        await tester.ensureVisible(find.text('F5'));
        await tester.tap(find.text('F5'));
        await tester.pump();

        await tester.ensureVisible(find.text('H1'));
        await tester.tap(find.text('H1'));
        await tester.pump();

        expect(find.text('Ghế đã chọn (2)'), findsOneWidget);
        expect(find.widgetWithText(InputChip, 'F5'), findsOneWidget);
        expect(find.widgetWithText(InputChip, 'H1'), findsOneWidget);

        // Chạm lại F5 trên sơ đồ -> bỏ chọn F5, chỉ còn H1.
        await tester.ensureVisible(find.text('F5').first);
        await tester.tap(find.text('F5').first);
        await tester.pump();

        expect(find.text('Ghế đã chọn (1)'), findsOneWidget);
        expect(find.widgetWithText(InputChip, 'F5'), findsNothing);
        expect(find.widgetWithText(InputChip, 'H1'), findsOneWidget);

        // Bấm 'Bỏ chọn tất cả' -> trở về trạng thái trống.
        await tester.ensureVisible(find.text('Bỏ chọn tất cả'));
        await tester.tap(find.text('Bỏ chọn tất cả'));
        await tester.pump();
        expect(find.text('Chưa chọn ghế nào'), findsOneWidget);
      },
    );
  });

  group('Lịch sử quét vé', () {
    late Directory dir;

    setUpAll(() async {
      dir = await Directory.systemTemp.createTemp('cs_hive_test');
      Hive.init(dir.path);
      await Hive.openBox<String>('scanned_tickets_box');
      await Hive.openBox<String>('scan_history_box');
    });

    tearDownAll(() async {
      await Hive.close();
      await dir.delete(recursive: true);
    });

    test('Vé vẫn bị phát hiện ĐÃ QUÉT sau khi hộp chờ sync bị dọn', () async {
      const raw =
          '{"v":1,"ticket":"T-001","room":"room1","seat":"F5","show":"S1"}';
      final at = DateTime(2026, 10, 3, 19, 30);

      await HiveService.addScanRecord(
        ScanRecord(
          ticket: 'T-001',
          room: 'room1',
          seat: 'F5',
          show: 'S1',
          scannedAt: at,
        ),
      );
      await HiveService.saveScannedTicket(raw);

      // Giả lập sync thành công -> hộp chờ bị xoá.
      await HiveService.clearTicketsAfterSync(
        HiveService.getAllScannedTickets(),
      );

      expect(HiveService.getAllScannedTickets(), isEmpty);
      final found = HiveService.findScanRecord('T-001');
      expect(found, isNotNull);
      expect(found!.seat, equals('F5'));
      expect(found.room, equals('room1'));
    });
  });
}
