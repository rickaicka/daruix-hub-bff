from unittest.mock import Mock, patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import User, UserGroup
from integrations.legacy_bridge.client import LegacyBridgeHttpError
from ..consolidation import ConsolidationError, LEGACY_FIELDS, sync_payment_orders
from ..models import ConsolidatedPaymentOrder, PaymentConsolidationRun, PaymentOrder, Payer


def row(identifier=1, pc='PC25017', kind='comum', status='Em Aberto'):
    return {**dict.fromkeys(LEGACY_FIELDS), 'CODCONTA': identifier, 'TIPO': 'D',
            'pc': pc, 'lancamentoTipo': kind, 'statusD': status, 'VALORD': '100.0000'}


def page(items, scanned, after=None):
    return {'items': items, 'scanned': scanned, 'limit': 200, 'next_after_id': after}


def bridge(pages, count, *, repeat=True):
    client = Mock()
    client._request.return_value = {'status': 'ok', 'database': 'reachable', 'table': 'T_LANÇAMENTOS',
                                    'row_count': count, 'read_only': True}
    client.list_payment_orders.side_effect = pages * 2 if repeat else pages
    return client


@override_settings(ALLOWED_HOSTS=['testserver'], PAYMENT_ORDER_ADMIN_PCS=['AD00001'])
class PaymentConsolidationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for name, attr in [('ADMINISTRADOR', 'admin'), ('RH', 'hr'), ('COMPRAS', 'buyer')]:
            group = UserGroup.objects.create(name=name, user_type='COLABORADOR')
            setattr(cls, attr, User.objects.create_user(username=f'sync_{attr}',
                email=f'sync_{attr}@example.invalid', name=attr, group=group, password='test-only-123'))
        cls.order = PaymentOrder.objects.create(pc='PC25017', payer=Payer.objects.create(name='Test'),
            amount='150.00', due_date='2026-12-18', kind='COMUM', created_by=cls.hr)

    def test_dry_run_does_not_persist(self):
        result = sync_payment_orders(client=bridge([page([row()], 1)], 1))
        self.assertFalse(result['published'])
        self.assertEqual(result['hub_count'], 1)
        self.assertFalse(PaymentConsolidationRun.objects.exists())
        self.assertFalse(ConsolidatedPaymentOrder.objects.exists())

    def test_refresh_keeps_origins_separate_and_updates_status(self):
        identifier = self.order.pk
        sync_payment_orders(apply=True, client=bridge([page([row(identifier), row(identifier+1)], 2)], 2))
        self.assertEqual(ConsolidatedPaymentOrder.objects.count(), 3)
        sync_payment_orders(apply=True, client=bridge([page([row(identifier, status='Quitado')], 1)], 1))
        self.assertEqual(ConsolidatedPaymentOrder.objects.count(), 2)
        self.assertEqual(PaymentConsolidationRun.objects.count(), 2)
        self.assertEqual(ConsolidatedPaymentOrder.objects.get(origin='LEGACY').payload['statusD'], 'Quitado')
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, 'PENDING')

    def test_empty_intermediate_page_is_not_terminal(self):
        client = bridge([page([], 1, 1), page([row(2)], 1, 2), page([], 0)], 2)
        result = sync_payment_orders(apply=True, client=client)
        self.assertEqual(result['legacy_count'], 1)
        self.assertEqual(client.list_payment_orders.call_count, 6)

    def test_failure_preserves_previous_snapshot(self):
        sync_payment_orders(apply=True, client=bridge([page([row()], 1)], 1))
        with self.assertRaises(LegacyBridgeHttpError):
            sync_payment_orders(apply=True, client=bridge([page([row(2)], 1, 2), LegacyBridgeHttpError('offline')], 2))
        self.assertEqual(PaymentConsolidationRun.objects.count(), 1)
        self.assertEqual(ConsolidatedPaymentOrder.objects.get(origin='LEGACY').source_id, 1)

    def test_failed_publication_rolls_back_mirror(self):
        sync_payment_orders(apply=True, client=bridge([page([row()], 1)], 1))
        with patch('payment_orders.consolidation.ConsolidatedPaymentOrder.objects.bulk_create',
                   side_effect=RuntimeError('publication failed')):
            with self.assertRaises(RuntimeError):
                sync_payment_orders(apply=True, client=bridge([page([row(2)], 1)], 1))
        self.assertEqual(PaymentConsolidationRun.objects.count(), 1)
        self.assertEqual(ConsolidatedPaymentOrder.objects.get(origin='LEGACY').source_id, 1)

    def test_changed_source_count_blocks_publication(self):
        client = bridge([page([row()], 1)] * 3, 1, repeat=False)
        ready = client._request.return_value
        client._request.side_effect = [ready, {**ready, 'row_count': 2}] * 3
        with self.assertRaises(ConsolidationError):
            sync_payment_orders(apply=True, client=client)
        self.assertFalse(PaymentConsolidationRun.objects.exists())

    def test_stable_index_count_above_jackcess_is_accepted(self):
        client = bridge([page([row(1), row(2)], 3)], 1)
        result = sync_payment_orders(apply=True, client=client)
        self.assertEqual(result['legacy_scanned'], 3)
        self.assertEqual(result['legacy_count'], 2)
        self.assertEqual(client.list_payment_orders.call_count, 2)
        self.assertEqual(ConsolidatedPaymentOrder.objects.filter(origin='LEGACY').count(), 2)

    def test_same_count_changed_payload_retries_and_recovers(self):
        old = page([row(status='Em Aberto')], 1)
        new = page([row(status='Quitado')], 1)
        client = bridge([old, new, new, new], 1, repeat=False)
        result = sync_payment_orders(apply=True, client=client)
        self.assertTrue(result['published'])
        self.assertEqual(client.list_payment_orders.call_count, 4)
        self.assertEqual(ConsolidatedPaymentOrder.objects.get(origin='LEGACY').payload['statusD'], 'Quitado')

    def test_persistent_drift_preserves_previous_mirror(self):
        sync_payment_orders(apply=True, client=bridge([page([row()], 1)], 1))
        a = page([row(2)], 1)
        b = page([row(3)], 1)
        client = bridge([a, b] * 3, 1, repeat=False)
        with self.assertRaises(ConsolidationError):
            sync_payment_orders(apply=True, client=client)
        self.assertEqual(client.list_payment_orders.call_count, 6)
        self.assertEqual(PaymentConsolidationRun.objects.count(), 1)
        self.assertEqual(ConsolidatedPaymentOrder.objects.get(origin='LEGACY').source_id, 1)

    def test_scanned_count_drift_blocks_even_with_same_debits(self):
        client = bridge([page([row()], 2), page([row()], 3)] * 3, 1, repeat=False)
        with self.assertRaises(ConsolidationError):
            sync_payment_orders(apply=True, client=client)
        self.assertFalse(PaymentConsolidationRun.objects.exists())

    def test_invalid_cursor_and_partial_scan_are_rejected(self):
        for pages, count in [([page([row()], 1, 1), page([], 1, 1)], 2),
                             ([page([row()], 1)], 2), ([page([], 0)], 0)]:
            with self.subTest(pages=pages), self.assertRaises(ConsolidationError):
                sync_payment_orders(apply=True, client=bridge(pages, count))
        self.assertFalse(PaymentConsolidationRun.objects.exists())

    def test_endpoint_respects_roles_and_pc_and_is_read_only(self):
        url = '/api/payment-orders/consolidated/'
        api = APIClient()
        api.force_authenticate(self.admin)
        self.assertEqual(api.get(url).status_code, 503)
        sync_payment_orders(apply=True, client=bridge([page([row(1), row(2, 'AD00001'), row(3, kind='unknown')], 3)], 3))
        self.assertEqual(api.get(url).data['count'], 4)
        self.assertEqual(api.get(url, {'origin': 'LEGACY'}).data['count'], 3)
        self.assertEqual(api.post(url, {}, format='json').status_code, 405)
        api.force_authenticate(self.hr)
        self.assertEqual(api.get(url).data['count'], 2)
        self.assertEqual(api.get(url, {'pc': 'AD00001'}).data['count'], 0)
        api.force_authenticate(self.buyer)
        self.assertEqual(api.get(url).status_code, 403)
