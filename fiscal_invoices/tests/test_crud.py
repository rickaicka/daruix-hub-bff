from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from commercial.models import Party, Proposal
from quotation_maps.models import Supplier, PurchaseOrder
from integrations.legacy_bridge.client import LegacyBridgeHttpError
from ..models import FiscalInvoice as FI, FiscalInvoiceEvent
from .test_contract import example_page


@override_settings(ALLOWED_HOSTS=['testserver'])
class FiscalCRUDTests(TestCase):
    url = '/api/fiscal-invoices/'

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username='fiscal_crud', email='fiscal-crud@example.invalid',
            name='Fiscal CRUD', password='test-only-123')
        party = Party.objects.create(person_type='COMPANY', legal_name='Teste Fiscal')
        proposal = Proposal.objects.create(origin='LEGACY', code='PC25017', party=party,
                                            entry_date='2026-01-01', work_name='Teste Fiscal')
        supplier = Supplier.objects.create(source_key='fiscal_crud', name='Fornecedor Teste')
        cls.order = PurchaseOrder.objects.create(origin='MANUAL', proposal=proposal,
                                                  code='25017099', supplier=supplier,
                                                  total=Decimal('1000.00'), supplier_snapshot={},
                                                  lines=[], terms={})

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.scope = {'pc': 'PC25017', 'purchase_order_id': self.order.pk}

    def create(self, amount='1000.00', **fields):
        data = {**self.scope, 'kind': 0, 'invoice_number': '001072', 'amount': amount, **fields}
        result = self.client.post(self.url, data, format='json')
        self.assertEqual(result.status_code, 201, result.data)
        return FI.objects.get(pk=result.data['id'])

    def detail(self, item, action=''):
        return f'{self.url}{item.pk}/{action}'

    def tax(self, item, kind=3, rate='0.05'):
        result = self.client.post(self.detail(item, 'retentions/'),
                                  {'kind': kind, 'tax_rate': rate}, format='json')
        self.assertEqual(result.status_code, 201, result.data)
        return FI.objects.get(pk=result.data['id'])

    def test_access_and_immutable_fields(self):
        self.assertIn(APIClient().get(self.url, self.scope).status_code, (401, 403))
        item = self.create('100.00')  # user without group
        result = self.client.patch(self.detail(item), {'created_by_id': 99}, format='json')
        self.assertEqual(result.status_code, 400)
        result = self.client.patch(self.detail(item), {'legacy_oc_code': 1}, format='json')
        self.assertEqual(result.status_code, 400)
        self.assertEqual(self.client.get(self.detail(item)).status_code, 200)
        self.assertEqual(self.client.get(self.url, self.scope).data['count'], 1)
        self.assertEqual(item.invoice_number, '001072')
        self.assertEqual(item.created_by, self.user)
        self.assertEqual(item.supplier_name, 'Fornecedor Teste')

    def test_external_user_can_read_but_not_write(self):
        item = self.create('100')
        external = APIClient()
        external.force_authenticate(SimpleNamespace(is_authenticated=True, is_active=True,
                                                    user_type='FORNECEDOR'))
        self.assertEqual(external.get(self.detail(item)).status_code, 200)
        self.assertEqual(external.patch(self.detail(item), {'amount': '500'}, format='json').status_code, 403)

    def test_restore_tax_after_origin_change_requires_new_tax(self):
        item = self.create('900')
        tax = self.tax(item)
        self.assertEqual(self.client.delete(self.detail(tax)).status_code, 204)
        self.assertEqual(self.client.patch(self.detail(item), {'amount': '800'}, format='json').status_code, 200)
        self.assertEqual(self.client.post(self.detail(tax, 'restore/'), {}, format='json').status_code, 400)
        item.refresh_from_db()
        self.assertEqual(item.amount, Decimal('800'))

    def test_create_update_balance_and_rollback(self):
        item = self.create('600.00')
        self.create('400.00', invoice_number='001073')
        count = FI.objects.count()
        response = self.client.post(self.url, {**self.scope, 'kind': 0, 'invoice_number': '3',
                                              'amount': '0.01'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(FI.objects.count(), count)
        response = self.client.patch(self.detail(item), {'amount': '600.01'}, format='json')
        self.assertEqual(response.status_code, 400)
        item.refresh_from_db()
        self.assertEqual(item.amount, Decimal('600.00'))
        response = self.client.patch(self.detail(item), {'amount': '500.00'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        item.refresh_from_db()
        self.assertEqual(item.gross_amount, Decimal('500.00'))
        self.assertEqual(item.events.count(), 2)
        summary = self.client.get(self.url + 'summary/', self.scope)
        self.assertEqual(Decimal(summary.data['fiscal_balance']), Decimal('100'))
        self.assertFalse(summary.data['is_payment_balance'])

    def test_scope_and_kind_validation(self):
        for extra in ({'pc': 'PC25018'}, {'legacy_oc_code': 25017001}, {'kind': 3},
                      {'invoice_number': ''}, {'amount': '-1'}, {'status': 1}):
            response = self.client.post(self.url, {**self.scope, 'kind': 0,
                                                 'invoice_number': '1', 'amount': '100', **extra}, format='json')
            self.assertIn(response.status_code, (400, 404), response.data)
        self.assertEqual(FI.objects.count(), 0)

    def test_schedule_and_remittance_do_not_consume_balance(self):
        self.create()
        self.create('1500', kind=1, invoice_number='')
        self.create('1500', kind=5, invoice_number='')
        result = self.client.post(self.url, {**self.scope, 'kind': 2, 'amount': '1'}, format='json')
        self.assertEqual(result.status_code, 400)
        self.assertEqual(Decimal(self.client.get(self.url+'summary/', self.scope).data['fiscal_total']), Decimal('1000'))

    def test_two_retention_types_and_duplicate_prevention(self):
        item = self.create()
        iss = self.tax(item)
        inss = self.tax(item, 4, '0.11')
        item.refresh_from_db()
        self.assertEqual(item.amount, Decimal('840.00'))
        self.assertEqual(item.gross_amount, Decimal('1000.00'))
        self.assertEqual(iss.amount, Decimal('50.00'))
        self.assertEqual(inss.amount, Decimal('110.00'))
        result = self.client.post(self.detail(item, 'retentions/'), {'kind': 3, 'tax_rate': '0.05'}, format='json')
        self.assertEqual(result.status_code, 400)
        result = self.client.patch(self.detail(item), {'amount': '900'}, format='json')
        self.assertEqual(result.status_code, 400)
        result = self.client.patch(self.detail(iss), {'amount': '51'}, format='json')
        self.assertEqual(result.status_code, 400)
        self.assertEqual(Decimal(self.client.get(self.url+'summary/', self.scope).data['fiscal_total']), Decimal('1000'))

    def test_cancel_reactivate_cascades_and_rechecks_balance(self):
        item = self.create()
        tax = self.tax(item)
        result = self.client.post(self.detail(item, 'cancel/'), {'reason': 'Teste'}, format='json')
        self.assertEqual(result.status_code, 200, result.data)
        tax.refresh_from_db()
        self.assertEqual(tax.status, FI.Status.CANCELLED)
        other = self.create('1000', invoice_number='2')
        result = self.client.post(self.detail(item, 'reactivate/'), {}, format='json')
        self.assertEqual(result.status_code, 400)
        item.refresh_from_db()
        self.assertEqual(item.status, FI.Status.CANCELLED)
        self.assertEqual(self.client.delete(self.detail(other)).status_code, 204)
        self.assertEqual(self.client.post(self.detail(item, 'reactivate/'), {}, format='json').status_code, 200)
        tax.refresh_from_db()
        self.assertEqual(tax.status, FI.Status.ACTIVE)

    def test_delete_restore_origin_and_audit(self):
        item = self.create()
        tax = self.tax(item)
        self.assertEqual(self.client.delete(self.detail(item)).status_code, 204)
        item.refresh_from_db()
        tax.refresh_from_db()
        self.assertIsNotNone(item.deleted_at)
        self.assertEqual(item.deleted_at, tax.deleted_at)
        self.assertEqual(self.client.get(self.url, self.scope).data['count'], 0)
        self.assertEqual(self.client.get(self.url, {**self.scope, 'deleted': True}).data['count'], 2)
        self.assertEqual(self.client.post(self.detail(tax, 'restore/'), {}, format='json').status_code, 400)
        self.assertEqual(self.client.post(self.detail(item, 'restore/'), {}, format='json').status_code, 200)
        item.refresh_from_db()
        tax.refresh_from_db()
        self.assertIsNone(item.deleted_at)
        self.assertIsNone(tax.deleted_at)
        self.assertEqual(item.amount, Decimal('950.00'))
        actions = [e['action'] for e in self.client.get(self.detail(item, 'history/')).data['results']]
        self.assertIn('DELETED', actions)
        self.assertIn('RESTORED', actions)
        self.assertTrue(FiscalInvoiceEvent.objects.filter(invoice=item, actor=self.user).exists())

    def test_individual_tax_delete_restore_rebalances_origin(self):
        item = self.create()
        tax = self.tax(item)
        self.assertEqual(self.client.delete(self.detail(tax)).status_code, 204)
        item.refresh_from_db()
        self.assertEqual(item.amount, Decimal('1000'))
        self.assertEqual(self.client.post(self.detail(tax, 'restore/'), {}, format='json').status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.amount, Decimal('950'))
        self.assertEqual(self.client.delete(self.detail(tax)).status_code, 204)
        replacement = self.tax(item)
        self.assertEqual(self.client.post(self.detail(tax, 'restore/'), {}, format='json').status_code, 400)
        self.assertEqual(self.client.delete(self.detail(item)).status_code, 204)
        self.assertEqual(self.client.post(self.detail(item, 'restore/'), {}, format='json').status_code, 200)
        tax.refresh_from_db()
        replacement.refresh_from_db()
        self.assertIsNotNone(tax.deleted_at)
        self.assertIsNone(replacement.deleted_at)

    @patch('fiscal_invoices.services.LegacyBridgeClient')
    def test_legacy_balance_and_outage(self, bridge):
        payload = example_page()
        payload['purchase_order'].update(fornec='Fornecedor Legado', cancel=False)
        payload['limit'] = 200
        bridge.return_value.list_fiscal_invoices.return_value = payload
        scope = {'pc': 'PC25017', 'legacy_oc_code': 25017001}
        response = self.client.post(self.url, {**scope, 'kind': 0, 'invoice_number': '001',
                                              'amount': '6800'}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        item = FI.objects.get(pk=response.data['id'])
        self.assertIsNone(item.purchase_order_id)
        self.assertEqual(item.legacy_oc_code, 25017001)
        response = self.client.post(self.url, {**scope, 'kind': 0, 'invoice_number': '002',
                                              'amount': '0.01'}, format='json')
        self.assertEqual(response.status_code, 400, response.data)
        bridge.return_value.list_fiscal_invoices.side_effect = LegacyBridgeHttpError('private error', status_code=503)
        response = self.client.patch(self.detail(item), {'amount': '6700'}, format='json')
        self.assertEqual(response.status_code, 503, response.data)
        item.refresh_from_db()
        self.assertEqual(item.amount, Decimal('6800'))

    @patch('fiscal_invoices.extensions_views.LegacyBridgeClient')
    def test_automatic_iss_and_audit(self, bridge):
        from .test_extensions_contract import rate_page
        bridge.return_value._request.return_value = rate_page()
        item = self.create(issue_date='2026-12-15')
        response = self.client.post(self.detail(item, 'retentions/'), {'kind': 3}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        tax = FI.objects.get(pk=response.data['id'])
        self.assertEqual(tax.amount, Decimal('20'))
        item.refresh_from_db()
        self.assertEqual(item.amount, Decimal('980'))
        self.assertEqual(tax.events.get(action='CREATED').changes['metadata']['tax_rate']['rule_id'], 1)
        bridge.return_value._request.assert_called_once_with('GET', '/v1/fiscal-invoices/tax-rates/', query={'pc': 'PC25017', 'reference_date': '2026-12-15'})

    @patch('fiscal_invoices.extensions_views.LegacyBridgeClient')
    def test_unconfigured_or_unavailable_rate_requires_explicit_manual(self, bridge):
        from .test_extensions_contract import rate_page
        item = self.create(issue_date='2026-12-15')
        bridge.return_value._request.return_value = rate_page()
        response = self.client.post(self.detail(item, 'retentions/'), {'kind': 4}, format='json')
        self.assertEqual(response.status_code, 400, response.data)
        bridge.return_value._request.side_effect = LegacyBridgeHttpError('private', status_code=503)
        response = self.client.post(self.detail(item, 'retentions/'), {'kind': 3}, format='json')
        self.assertEqual(response.status_code, 503, response.data)
        item.refresh_from_db()
        self.assertEqual(item.amount, Decimal('1000'))
        tax = self.tax(item, kind=4, rate='0.11')
        self.assertEqual(tax.events.get(action='CREATED').changes['metadata']['tax_rate']['source'], 'MANUAL')

    @patch('fiscal_invoices.extensions_views.LegacyBridgeClient')
    def test_automatic_rate_requires_invoice_issue_date(self, bridge):
        item = self.create()
        response = self.client.post(self.detail(item, 'retentions/'), {'kind': 3}, format='json')
        self.assertEqual(response.status_code, 400, response.data)
        bridge.assert_not_called()
