from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import User, UserGroup
from fiscal_invoices.models import PaymentInvoiceAllocation
from integrations.legacy_bridge.client import LegacyBridgeHttpError
from ..legacy_responsibility import fingerprint
from ..models import LegacyInvoiceBalanceConfirmation, LegacyOCResponsibilityConfirmation, PaymentOrder, Payer
from .test_legacy_reconciliation import review_page


@override_settings(ALLOWED_HOSTS=['testserver'], PAYMENT_ORDER_ADMIN_PCS=['AD00001'])
class LegacyInvoiceBalanceTests(TestCase):
    url = '/api/payment-orders/legacy-invoice-balance/'
    scope = {'pc': 'PC25017', 'oc_code': 25017001, 'invoice_id': 70649}

    @classmethod
    def setUpTestData(cls):
        for role, attr in [('ADMINISTRADOR', 'admin'), ('DIRETORIA', 'board'), ('COMPRAS', 'buyer')]:
            group = UserGroup.objects.create(name=role, user_type='COLABORADOR')
            setattr(cls, attr, User.objects.create_user(username=f'legacy_balance_{attr}',
                    email=f'legacy_balance_{attr}@example.invalid', name=attr, group=group,
                    password='test-only-123'))

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        patcher = patch('payment_orders.legacy_balance.LegacyBridgeClient')
        self.bridge = patcher.start().return_value
        self.addCleanup(patcher.stop)
        self.page = review_page()
        self.page['limit'] = 1
        self.bridge.list_fiscal_invoices.return_value = self.page
        self.resp = self.confirm_responsibility()

    def confirm_responsibility(self, revision=1, responsibility='DARUIX'):
        order = self.page['purchase_order']
        return LegacyOCResponsibilityConfirmation.objects.create(
            pc=self.scope['pc'], legacy_oc_code=self.scope['oc_code'], revision=revision,
            responsibility=responsibility, source_snapshot=order,
            source_fingerprint=fingerprint(order), confirmed_by=self.admin, reason='Documentos conferidos')

    def get_data(self):
        res = self.client.get(self.url, self.scope)
        self.assertEqual(res.status_code, 200, res.data)
        return res.data

    def payload(self, paid='1000.00'):
        d = self.get_data()
        return {**self.scope, 'source_fingerprint': d['source_fingerprint'],
                'expected_revision': d['revision'], 'expected_responsibility_revision': d['responsibility_revision'],
                'expected_hub_reserved': d['hub_reserved'], 'previously_paid': paid,
                'reason': 'Comprovantes anteriores conferidos; valor ainda não autorizado.'}

    def post(self, data):
        return self.client.post(self.url, data, format='json')

    def order(self, ref=''):
        return PaymentOrder.objects.create(pc=self.scope['pc'], kind='COMUM', payer=Payer.objects.create(name='Test payer'),
            amount=Decimal('200.00'), due_date='2026-12-18', created_by=self.board, purchase_order_reference=ref)

    def reserve(self, pc=None):
        return PaymentInvoiceAllocation.objects.create(payment_order=self.order(), legacy_invoice_id=self.scope['invoice_id'],
            legacy_pc=pc or self.scope['pc'], legacy_oc_code=self.scope['oc_code'], amount=Decimal('200.00'), created_by=self.board)

    def test_partial_balance_revision_and_no_payment_release(self):
        self.reserve()
        payload = self.payload()
        res = self.post(payload)
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data['review_status'], 'RECONCILED')
        self.assertEqual(res.data['confirmed_payment_balance'], '2800.00')
        self.assertEqual(res.data['reconciled_balance_after_reservations'], '2600.00')
        self.assertFalse(res.data['can_create_payment_order'])
        self.assertFalse(res.data['legacy_payment_cutover_verified'])
        self.assertEqual(self.post(payload).status_code, 409)
        self.assertEqual(self.post(self.payload('2000.00')).status_code, 201)
        self.assertEqual(LegacyInvoiceBalanceConfirmation.objects.count(), 2)
        self.assertEqual(PaymentOrder.objects.count(), 1)

    def test_paid_indicator_and_overallocation(self):
        self.page['items'][0]['valorQuitado'] = '500.0000'
        self.reserve()
        self.assertEqual(self.post(self.payload('499.99')).status_code, 400)
        self.assertEqual(self.post(self.payload('3600.01')).status_code, 400)
        self.assertEqual(self.post(self.payload('3600.00')).status_code, 201)
        self.assertEqual(self.get_data()['reconciled_balance_after_reservations'], '0.00')

    def test_stale_source_and_responsibility(self):
        payload = self.payload()
        self.page['items'][0]['valor'] = '3900.0000'
        self.assertEqual(self.post(payload).status_code, 409)
        self.assertEqual(self.post(self.payload()).status_code, 201)
        self.confirm_responsibility(2, 'CLIENT')
        d = self.get_data()
        self.assertEqual(d['review_status'], 'STALE')
        self.assertIsNone(d['confirmed_payment_balance'])
        self.assertEqual(self.post(self.payload()).status_code, 400)

    def test_stale_reservations_and_manual_order(self):
        payload = self.payload()
        self.reserve()
        self.assertEqual(self.post(payload).status_code, 409)
        self.assertEqual(self.post(self.payload()).status_code, 201)
        self.order(str(self.scope['oc_code']))
        d = self.get_data()
        self.assertEqual(d['review_status'], 'STALE')
        self.assertIn('UNALLOCATED_HUB_ORDER_ON_OC', d['reasons'])
        self.assertIsNone(d['reconciled_balance_after_reservations'])

    def test_blocked_and_wrong_reference(self):
        self.page['items'][0]['status'] = 'Quitado'
        self.assertEqual(self.post(self.payload()).status_code, 400)
        self.page['items'][0]['status'] = 'Em Aberto'
        self.reserve('PC25018')
        self.assertIn('HUB_REFERENCE_CONFLICT', self.get_data()['reasons'])
        self.assertEqual(self.post(self.payload()).status_code, 400)
        self.page['items'][0]['CODIGO'] += 1
        self.assertEqual(self.client.get(self.url, self.scope).status_code, 404)
        self.bridge.list_fiscal_invoices.side_effect = LegacyBridgeHttpError('private', status_code=503)
        self.assertEqual(self.client.get(self.url, self.scope).status_code, 503)
        self.assertFalse(LegacyInvoiceBalanceConfirmation.objects.exists())

    def test_permissions_and_missing_responsibility(self):
        payload = self.payload()
        self.client.force_authenticate(self.board)
        self.assertEqual(self.client.get(self.url, self.scope).status_code, 200)
        self.assertEqual(self.post(payload).status_code, 403)
        self.client.force_authenticate(self.buyer)
        self.assertEqual(self.client.get(self.url, self.scope).status_code, 403)
        self.client.force_authenticate(self.admin)
        self.resp.delete()
        self.assertIn('DARUIX_RESPONSIBILITY_NOT_CONFIRMED', self.get_data()['reasons'])
        self.assertEqual(self.post(payload).status_code, 409)
        self.assertFalse(LegacyInvoiceBalanceConfirmation.objects.exists())
