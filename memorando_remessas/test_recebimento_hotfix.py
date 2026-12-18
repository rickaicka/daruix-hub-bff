from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from memorando_remessas.models import ShipmentMemo, ShipmentMemoHistory, ShipmentMemoStatus


class ReceiptHotfixTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.actor = get_user_model().objects.create_superuser(
            username='receipt-test', email='receipt-test@example.invalid',
            name='Colaborador', password='test-only',
        )
        cls.memo = ShipmentMemo.objects.create(
            code='MR21065-001', sequence_number=1, cost_center='PC21065',
            legacy_work_id=519, shipping_date=date(2026, 12, 15),
            subject='Original', notes='Preservar', attention_to='Original',
            created_by=cls.actor, updated_by=cls.actor,
        )
        ShipmentMemo.objects.filter(pk=cls.memo.pk).update(
            status=ShipmentMemoStatus.SENT, sent_by=cls.actor, sent_at=timezone.now(),
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.actor)
        self.url = f'/api/memorando-remessas/memorandos/{self.memo.pk}/'
        self.receipt = {'received_by_name': '  Recebedora  ', 'received_at': '2026-12-15'}

    def assert_receipt(self):
        memo = ShipmentMemo.objects.get(pk=self.memo.pk)
        self.assertEqual(memo.received_by_name, 'Recebedora')
        self.assertEqual(memo.received_at, date(2026, 12, 15))
        self.assertEqual(memo.status, ShipmentMemoStatus.SENT)
        self.assertEqual(memo.subject, 'Original')
        self.assertEqual(memo.notes, 'Preservar')
        self.assertEqual(memo.attention_to, 'Original')
        self.assertEqual(memo.legacy_work_id, 519)
        self.assertEqual(memo.shipping_date, date(2026, 12, 15))
        event = ShipmentMemoHistory.objects.get(shipment_memo=memo)
        self.assertEqual(event.actor_id, self.actor.pk)
        self.assertEqual(event.before_data['received_by_name'], '')
        self.assertEqual(event.after_data['received_by_name'], 'Recebedora')
        self.assertEqual(event.after_data['received_at'], '2026-12-15')

    def test_dedicated_route_and_idempotency(self):
        for _ in range(2):
            response = self.client.patch(self.url + 'recebimento/', self.receipt, format='json')
            self.assertEqual(response.status_code, 200, response.data)
        self.assert_receipt()

    def test_legacy_payload_preserves_sent_content(self):
        response = self.client.patch(self.url, {
            'legacy_work_id': 519, 'shipping_date': '2026-12-15',
            'subject': '', 'attention_to': '', 'notes': '', 'option_ids': [], **self.receipt,
        }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assert_receipt()

    def test_ineligible_statuses_rejected(self):
        for status in (ShipmentMemoStatus.DRAFT, ShipmentMemoStatus.PROCESSING,
                       ShipmentMemoStatus.CANCELLED):
            ShipmentMemo.objects.filter(pk=self.memo.pk).update(status=status)
            response = self.client.patch(self.url + 'recebimento/', self.receipt, format='json')
            self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(ShipmentMemoHistory.objects.filter(shipment_memo=self.memo).exists())

    def _mark_failed(self):
        ShipmentMemo.objects.filter(pk=self.memo.pk).update(
            status=ShipmentMemoStatus.FAILED, sent_by=None, sent_at=None,
            last_send_error='SMTP failure',
        )

    def _assert_failed_receipt(self):
        memo = ShipmentMemo.objects.get(pk=self.memo.pk)
        self.assertEqual(memo.status, ShipmentMemoStatus.FAILED)
        self.assertIsNone(memo.sent_at)
        self.assertIsNone(memo.sent_by_id)
        self.assertEqual(memo.last_send_error, 'SMTP failure')
        self.assertEqual(memo.received_by_name, 'Recebedora')
        self.assertEqual(memo.received_at, date(2026, 12, 15))
        self.assertEqual(memo.subject, 'Original')
        self.assertEqual(memo.notes, 'Preservar')
        self.assertEqual(memo.attention_to, 'Original')
        self.assertEqual(memo.shipping_date, date(2026, 12, 15))
        self.assertEqual(memo.legacy_work_id, 519)
        event = ShipmentMemoHistory.objects.get(shipment_memo=memo)
        self.assertEqual(event.metadata['operation'], 'RECEIPT')
        self.assertEqual(event.actor_id, self.actor.pk)
        self.assertEqual(event.after_data['status'], ShipmentMemoStatus.FAILED)

    def test_failed_receipt_legacy_payload(self):
        self._mark_failed()
        response = self.client.patch(self.url, {
            'legacy_work_id': 519, 'shipping_date': '2026-12-15',
            'subject': '', 'attention_to': '', 'notes': '', 'option_ids': [], **self.receipt,
        }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self._assert_failed_receipt()
        response = self.client.patch(self.url, {'subject': 'Alteração'}, format='json')
        self.assertEqual(response.status_code, 400, response.data)
        self._assert_failed_receipt()

    def test_failed_receipt_dedicated_and_idempotent(self):
        self._mark_failed()
        for _ in range(2):
            response = self.client.patch(self.url + 'recebimento/', self.receipt, format='json')
            self.assertEqual(response.status_code, 200, response.data)
        self._assert_failed_receipt()

    def test_original_update_still_blocked(self):
        response = self.client.patch(self.url, {'subject': 'Alteração'}, format='json')
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(ShipmentMemo.objects.get(pk=self.memo.pk).subject, 'Original')

    def test_invalid_receipt_or_extra_fields_rejected(self):
        for payload in ({'received_by_name': ' ' , 'received_at': '2026-12-15'},
                        {'received_by_name': 'Pessoa'},
                        {'received_by_name': 'Pessoa', 'received_at': 'invalid'},
                        {**self.receipt, 'subject': 'Não alterar'}):
            response = self.client.patch(self.url + 'recebimento/', payload, format='json')
            self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(ShipmentMemoHistory.objects.filter(shipment_memo=self.memo).exists())

    def test_anonymous_cannot_register(self):
        self.client.force_authenticate(user=None)
        response = self.client.patch(self.url + 'recebimento/', self.receipt, format='json')
        self.assertIn(response.status_code, (401, 403))
        self.assertFalse(ShipmentMemoHistory.objects.filter(shipment_memo=self.memo).exists())
