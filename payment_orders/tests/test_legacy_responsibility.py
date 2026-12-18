from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from accounts.models import User, UserGroup
from fiscal_invoices.models import PaymentInvoiceAllocation
from integrations.legacy_bridge.client import LegacyBridgeHttpError
from ..models import LegacyOCResponsibilityConfirmation, PaymentOrder, Payer
from .test_legacy_reconciliation import review_page


@override_settings(ALLOWED_HOSTS=['testserver'], PAYMENT_ORDER_ADMIN_PCS=['AD00001'])
class LegacyOCResponsibilityTests(TestCase):
    url = '/api/payment-orders/legacy-oc-responsibility/'
    scope = {'pc': 'PC25017', 'oc_code': 25017001}

    @classmethod
    def setUpTestData(cls):
        for role, attr in [('ADMINISTRADOR', 'admin'), ('DIRETORIA', 'board'), ('COMPRAS', 'buyer')]:
            group = UserGroup.objects.create(name=role, user_type='COLABORADOR')
            setattr(cls, attr, User.objects.create_user(username=f'legacy_resp_{attr}',
                    email=f'legacy_resp_{attr}@example.invalid', name=attr, group=group,
                    password='test-only-123'))

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        patcher = patch('payment_orders.legacy_responsibility.LegacyBridgeClient')
        self.bridge = patcher.start()
        self.addCleanup(patcher.stop)
        self.page = review_page()
        self.page['limit'] = 1
        self.bridge.return_value.list_fiscal_invoices.return_value = self.page

    def get_data(self):
        res = self.client.get(self.url, self.scope)
        self.assertEqual(res.status_code, 200, res.data)
        return res.data

    def input(self, responsibility='DARUIX'):
        current = self.get_data()
        return {**self.scope, 'responsibility': responsibility, 'reason': 'Conferência documental',
                'source_fingerprint': current['source_fingerprint'], 'expected_revision': current['revision']}

    def post(self, payload):
        return self.client.post(self.url, payload, format='json')

    def test_confirmation_and_revision_history(self):
        self.assertEqual(self.get_data()['confirmation_status'], 'UNCONFIRMED')
        payload = self.input()
        self.assertEqual(self.post(payload).status_code, 201)
        self.assertEqual(self.post(payload).status_code, 409)
        self.assertEqual(self.post(self.input('CLIENT')).status_code, 201)
        self.assertEqual(list(LegacyOCResponsibilityConfirmation.objects.order_by('revision').values_list('responsibility', flat=True)), ['DARUIX', 'CLIENT'])
        current = self.get_data()
        self.assertEqual(current['confirmed_responsibility'], 'CLIENT')
        self.assertEqual(current['last_confirmation']['confirmed_by'], self.admin.pk)
        self.assertFalse(current['can_create_payment_order'])
        self.assertFalse(current['legacy_payments_reconciled'])

    def test_stale_source_and_changed_snapshot(self):
        payload = self.input()
        self.page['purchase_order']['vconf'] = '12000.0000'
        self.assertEqual(self.post(payload).status_code, 409)
        self.assertEqual(self.post(self.input()).status_code, 201)
        self.page['purchase_order']['pgOpcional'] = True
        current = self.get_data()
        self.assertEqual(current['confirmation_status'], 'STALE')
        self.assertIsNone(current['confirmed_responsibility'])
        self.assertFalse(current['can_create_payment_order'])

    def test_permissions(self):
        payload = self.input()
        self.client.force_authenticate(self.board)
        self.assertEqual(self.client.get(self.url, self.scope).status_code, 200)
        self.assertEqual(self.post(payload).status_code, 403)
        self.client.force_authenticate(self.buyer)
        self.assertEqual(self.client.get(self.url, self.scope).status_code, 403)
        self.assertFalse(LegacyOCResponsibilityConfirmation.objects.exists())

    def test_cancelled_and_upstream_failure(self):
        self.page['purchase_order']['cancel'] = True
        self.assertEqual(self.post(self.input()).status_code, 400)
        self.bridge.return_value.list_fiscal_invoices.side_effect = LegacyBridgeHttpError('private', status_code=404)
        self.assertEqual(self.client.get(self.url, self.scope).status_code, 404)
        self.assertFalse(LegacyOCResponsibilityConfirmation.objects.exists())

    def test_existing_allocation_blocks_confirmation(self):
        payload = self.input()
        op = PaymentOrder.objects.create(pc='PC25017', kind='COMUM', payer=Payer.objects.create(name='Test payer'), amount=Decimal('100.00'),
                                        due_date='2026-12-18', created_by=self.board)
        PaymentInvoiceAllocation.objects.create(payment_order=op, legacy_invoice_id=70649,
            legacy_pc='PC25017', legacy_oc_code=25017001, amount=Decimal('100.00'), created_by=self.board)
        self.assertEqual(self.post(payload).status_code, 409)
        self.assertFalse(LegacyOCResponsibilityConfirmation.objects.exists())
