from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from ..models import FiscalInvoice
from .test_search_contract import sample

URL = '/api/fiscal-invoices/search/'


@override_settings(ALLOWED_HOSTS=['testserver'])
class SearchAPITests(SimpleTestCase):
    @patch('fiscal_invoices.extensions_views.LegacyBridgeClient')
    def test_legacy_auth_filters_and_errors(self, bridge):
        bridge.return_value._request.return_value = sample()
        params = {'origin': 'LEGACY', 'pc': 'pc25017', 'oc_code': '25017001', 'amount': '100'}
        client = APIClient()
        self.assertIn(client.get(URL, params).status_code, (401, 403))
        bridge.assert_not_called()
        client.force_authenticate(SimpleNamespace(is_authenticated=True, is_active=True, group=None))
        response = client.get(URL, params)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['items'][0]['numnf'], '001072')
        self.assertEqual(response.data['origin'], 'LEGACY')
        self.assertEqual(client.get(URL, dict(params, oc_code='bad')).status_code, 400)
        self.assertEqual(client.post(URL, {}, format='json').status_code, 405)
        bridge.return_value._request.return_value = dict(sample(), read_only=False)
        self.assertEqual(client.get(URL, params).status_code, 503)


@override_settings(ALLOWED_HOSTS=['testserver'])
class HubSearchTests(TestCase):
    def test_search_filter_pagination_and_deleted(self):
        user = get_user_model().objects.create_user(username='search-fiscal', email='search-fiscal@example.invalid',
                                                    name='Fiscal Search', password='test-only-123')
        first = FiscalInvoice.objects.create(pc='PC25017', legacy_oc_code=25017001, kind=0,
                                               invoice_number='001072', supplier_name='Fornecedor Teste',
                                               amount='100.0000', created_by=user)
        second = FiscalInvoice.objects.create(pc='PC25017', legacy_oc_code=25017001, kind=0,
                                                invoice_number='001073', supplier_name='Fornecedor Teste',
                                                amount='100.0000', created_by=user)
        FiscalInvoice.objects.create(pc='PC00001', legacy_oc_code=1, kind=0, invoice_number='001072',
                                     amount='100.0000', created_by=user)
        client = APIClient()
        client.force_authenticate(user)
        params = {'pc': 'PC25017', 'oc_code': '25017001', 'supplier': 'teste', 'amount': '100', 'limit': 1}
        response = client.get(URL, params)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['items'][0]['id'], first.pk)
        self.assertEqual(response.data['next_after_id'], first.pk)
        response = client.get(URL, dict(params, after_id=first.pk))
        self.assertEqual(response.data['items'][0]['id'], second.pk)
        self.assertIsNone(response.data['next_after_id'])
        self.assertEqual(client.get(URL, dict(params, invoice_number='001073')).data['items'][0]['id'], second.pk)
        self.assertEqual(client.get(URL, dict(params, deleted='true')).data['items'], [])
