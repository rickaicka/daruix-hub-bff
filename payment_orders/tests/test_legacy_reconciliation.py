from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIClient

from fiscal_invoices.tests.test_contract import example_page
from integrations.legacy_bridge.client import LegacyBridgeHttpError
from ..legacy_reconciliation import classify_invoice, responsibility_hint


def review_page():
    page = example_page()
    page['purchase_order'].update(pgCli=False, pgDaruix=True, pgOpcional=False,
                                  cancel=False, aut=True, quitado=False, encerrado=False)
    page['items'][0].update(notacancelada=False)
    return page


@override_settings(ALLOWED_HOSTS=['testserver'], PAYMENT_ORDER_ADMIN_PCS=['AD00001'])
class LegacyReconciliationTests(SimpleTestCase):
    url = '/api/payment-orders/legacy-reconciliation/'
    query = {'pc': 'pc25017', 'oc_code': 25017001}

    def client_for(self, role):
        client = APIClient()
        group = SimpleNamespace(is_active=True, user_type='COLABORADOR', name=role)
        client.force_authenticate(SimpleNamespace(is_authenticated=True, is_active=True,
                                  user_type='COLABORADOR', group_id=1, group=group))
        return client

    def test_responsibility_flags(self):
        oc = review_page()['purchase_order']
        for flags, expected in [((False, True, False), 'DARUIX'), ((True, False, False), 'CLIENT'),
                                ((True, True, False), 'UNCONFIRMED'), ((False, False, True), 'UNCONFIRMED'),
                                ((False, False, False), 'UNCONFIRMED'), ((None, True, False), 'UNCONFIRMED')]:
            oc.update(zip(('pgCli', 'pgDaruix', 'pgOpcional'), flags))
            self.assertEqual(responsibility_hint(oc), expected)

    def test_clean_invoice_still_requires_reconciliation(self):
        page = review_page()
        result = classify_invoice(page['purchase_order'], page['items'][0])
        self.assertEqual(result['review_status'], 'REQUIRES_RECONCILIATION')
        self.assertFalse(result['can_create_payment_order'])
        self.assertIsNone(result['confirmed_payment_balance'])

    def test_settlement_and_inconsistent_status_blocked(self):
        for fields, expected in [({'status': ' qUiTaDo '}, 'LEGACY_MARKED_SETTLED'),
                                 ({'status': '76'}, 'UNKNOWN_LEGACY_STATUS'),
                                 ({'valorQuitado': '0.0100'}, 'LEGACY_PAYMENT_INDICATOR'),
                                 ({'usadaNaOP': 1}, 'LEGACY_PAYMENT_INDICATOR'),
                                 ({'nfSituacao': 1}, 'NOT_CONFIRMED_ACTIVE_INVOICE'),
                                 ({'valor': '10.0001'}, 'INVALID_INVOICE_AMOUNT_OR_NUMBER')]:
            page = review_page()
            page['items'][0].update(fields)
            result = classify_invoice(page['purchase_order'], page['items'][0])
            self.assertEqual(result['review_status'], 'BLOCKED')
            self.assertIn(expected, result['reasons'])
            self.assertFalse(result['can_create_payment_order'])

    def test_existing_reservation_and_reference_conflict(self):
        page = review_page()
        result = classify_invoice(page['purchase_order'], page['items'][0], Decimal('5.00'), True)
        self.assertEqual(result['hub_reserved'], '5.00')
        self.assertIn('HUB_ALLOCATION_EXISTS', result['reasons'])
        self.assertIn('HUB_REFERENCE_CONFLICT', result['reasons'])
        self.assertIsNone(result['confirmed_payment_balance'])

    @patch('payment_orders.legacy_reconciliation.LegacyBridgeClient')
    def test_permissions_and_read_only(self, bridge):
        self.assertEqual(self.client_for('COMPRAS').get(self.url, self.query).status_code, 403)
        self.assertEqual(self.client_for('RH').get(self.url, {**self.query, 'pc': 'AD00001'}).status_code, 403)
        self.assertEqual(self.client_for('DIRETORIA').post(self.url, {}, format='json').status_code, 405)
        bridge.assert_not_called()

    @patch('payment_orders.legacy_reconciliation.PaymentInvoiceAllocation')
    @patch('payment_orders.legacy_reconciliation.LegacyBridgeClient')
    def test_read_only_page_and_upstream_errors(self, bridge, allocation):
        method = bridge.return_value.list_fiscal_invoices
        method.return_value = review_page()
        allocation.objects.filter.return_value.values.return_value.annotate.return_value.order_by.return_value = [
            {'legacy_invoice_id': 70649, 'legacy_pc': 'PC25017', 'legacy_oc_code': 25017001, 'total': Decimal('10.00')},
            {'legacy_invoice_id': 70649, 'legacy_pc': 'PC25018', 'legacy_oc_code': 25017001, 'total': Decimal('20.00')},
        ]
        client = self.client_for('CONTROLADORIA')
        response = client.get(self.url, self.query)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data['read_only'])
        self.assertFalse(response.data['legacy_payments_reconciled'])
        self.assertFalse(response.data['can_create_payment_order'])
        self.assertEqual(response.data['items'][0]['hub_reserved'], '10.00')
        self.assertIn('HUB_REFERENCE_CONFLICT', response.data['items'][0]['reasons'])
        method.side_effect = LegacyBridgeHttpError('private', status_code=404)
        self.assertEqual(client.get(self.url, self.query).status_code, 404)
        method.side_effect = None
        method.return_value = {'read_only': False}
        self.assertEqual(client.get(self.url, self.query).status_code, 503)
