from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIClient

from integrations.legacy_bridge.client import LegacyBridgeHttpError
from .test_contract import example_page


@override_settings(ALLOWED_HOSTS=['testserver'])
class FiscalAPITests(SimpleTestCase):
    url = '/api/fiscal-invoices/legacy/'
    query = {'pc': 'pc25017', 'oc_code': 25017001}

    def client_for(self, group=None, user_type='COLABORADOR'):
        client = APIClient()
        client.force_authenticate(SimpleNamespace(is_authenticated=True,
                                                 is_active=True, group=group,
                                                 user_type=user_type))
        return client

    @patch('fiscal_invoices.views.LegacyBridgeClient')
    def test_any_authenticated_group_and_no_group(self, bridge):
        bridge.return_value.list_fiscal_invoices.return_value = example_page()
        for group in ('COMPRAS', 'DIRETORIA', 'RH', 'OBRAS', None):
            with self.subTest(group=group):
                response = self.client_for(group).get(self.url, self.query)
                self.assertEqual(response.status_code, 200, response.data)
                self.assertEqual(response.data['items'][0]['numnf'], '001072')
        bridge.return_value.list_fiscal_invoices.assert_called_with(
            pc='PC25017', oc_code=25017001, after_id=None, limit=100)

    @patch('fiscal_invoices.views.LegacyBridgeClient')
    def test_anonymous_cannot_read(self, bridge):
        self.assertIn(APIClient().get(self.url, self.query).status_code, (401, 403))
        bridge.assert_not_called()

    @patch('fiscal_invoices.views.LegacyBridgeClient')
    def test_write_methods_not_allowed(self, bridge):
        for method in ('post', 'patch', 'put', 'delete'):
            self.assertEqual(getattr(self.client_for(), method)(self.url, {}, format='json').status_code, 405)
        bridge.assert_not_called()

    @patch('fiscal_invoices.views.LegacyBridgeClient')
    def test_bad_query_never_reaches_bridge(self, bridge):
        for query in ({}, {'pc': ' ', 'oc_code': 1}, {'pc': 'PC25017', 'oc_code': 0},
                      {**self.query, 'limit': 201}):
            self.assertEqual(self.client_for().get(self.url, query).status_code, 400)
        bridge.assert_not_called()

    @patch('fiscal_invoices.views.LegacyBridgeClient')
    def test_bridge_errors_are_controlled(self, bridge):
        method = bridge.return_value.list_fiscal_invoices
        for upstream, expected in [(404, 404), (503, 503), (401, 503)]:
            method.side_effect = LegacyBridgeHttpError('private upstream detail', status_code=upstream)
            response = self.client_for().get(self.url, self.query)
            self.assertEqual(response.status_code, expected)
            self.assertNotIn('private upstream detail', str(response.data))
        method.side_effect = None
        method.return_value = {'read_only': False}
        self.assertEqual(self.client_for().get(self.url, self.query).status_code, 503)

    @patch('fiscal_invoices.extensions_views.LegacyBridgeClient')
    def test_historical_endpoint(self, bridge):
        bridge.return_value._request.return_value = dict(example_page(), order_source='HISTORY', order_sources=['HISTORY'], conflicting_fields=[])
        url = '/api/fiscal-invoices/historical/'
        self.assertIn(APIClient().get(url, self.query).status_code, (401, 403))
        response = self.client_for().get(url, self.query)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['order_source'], 'HISTORY')
        self.assertEqual(self.client_for().post(url, {}, format='json').status_code, 405)
        bridge.return_value._request.side_effect = LegacyBridgeHttpError('private', status_code=409)
        self.assertEqual(self.client_for().get(url, self.query).status_code, 409)

    @patch('fiscal_invoices.extensions_views.LegacyBridgeClient')
    def test_tax_rate_endpoint(self, bridge):
        from .test_extensions_contract import rate_page
        bridge.return_value._request.return_value = rate_page()
        url = '/api/fiscal-invoices/tax-rates/'
        query = {'pc': 'pc25017', 'reference_date': '2026-12-15'}
        self.assertIn(APIClient().get(url, query).status_code, (401, 403))
        response = self.client_for().get(url, query)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['iss']['rate'], '0.02')
        self.assertEqual(self.client_for().get(url, {'pc': 'PC25017'}).status_code, 400)
        self.assertEqual(self.client_for().post(url, {}, format='json').status_code, 405)
