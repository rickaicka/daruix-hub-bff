from unittest.mock import patch
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from accounts.models import User, UserGroup
from commercial.models import Party, Proposal
from ..models import Payer, PaymentOrder
from ..legacy_oc_catalog import LegacyOCCatalogUnavailable, list_legacy_purchase_orders


@override_settings(PAYMENT_ORDER_ADMIN_PCS=['PC25018'], ALLOWED_HOSTS=['testserver'])
class LegacyOCCatalogTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.users = {}
        for i, role in enumerate(('DIRETORIA', 'RH', 'COMPRAS')):
            group = UserGroup.objects.create(name=role, user_type='COLABORADOR')
            cls.users[role] = User.objects.create_user(username=f'ocop{i}', email=f'ocop{i}@example.invalid', name=role, group=group, password='test-only-123')
        party = Party.objects.create(person_type='COMPANY', legal_name='Teste')
        Proposal.objects.create(origin='LEGACY', code='PC25017', party=party, entry_date='2026-01-01', work_name='Teste')
        cls.payer = Payer.objects.create(name='Teste')
        cls.base = '/api/payment-orders/'

    def client_for(self, role):
        client = APIClient()
        client.force_authenticate(self.users[role])
        return client

    def test_catalog_pc_and_permission(self):
        with patch('payment_orders.views.list_legacy_purchase_orders') as lookup:
            lookup.return_value = [{'id': None, 'legacy_id': 1, 'code': '25017001', 'origin': 'LEGACY', 'proposal__code': 'PC25017'}]
            url = self.base + 'catalogs/purchase-orders/'
            response = self.client_for('RH').get(url, {'pc': 'PC25017', 'search': '001'})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data['results'][0]['code'], '25017001')
            lookup.assert_called_once_with('PC25017')
            lookup.reset_mock()
            self.assertEqual(self.client_for('RH').get(url, {'pc': 'PC25018'}).data['count'], 0)
            self.assertEqual(self.client_for('COMPRAS').get(url, {'pc': 'PC25017'}).status_code, 403)
            self.assertEqual(self.client_for('RH').get(url).status_code, 200)
            lookup.assert_not_called()

    def test_legacy_reference_is_validated(self):
        payload = {'pc': 'PC25017', 'payer': self.payer.pk, 'amount': '10.00', 'due_date': '2026-12-20', 'purchase_order_reference': '25017001'}
        with patch('payment_orders.serializers.list_legacy_purchase_orders') as lookup:
            lookup.return_value = []
            self.assertEqual(self.client_for('DIRETORIA').post(self.base, payload, format='json').status_code, 400)
            lookup.return_value = [{'code': '25017001'}, {'code': '25017001'}]
            self.assertEqual(self.client_for('DIRETORIA').post(self.base, payload, format='json').status_code, 400)
            lookup.return_value = [{'code': '25017001'}]
            response = self.client_for('DIRETORIA').post(self.base, payload, format='json')
            self.assertEqual(response.status_code, 201, response.data)
            order = PaymentOrder.objects.get(pk=response.data['id'])
            self.assertIsNone(order.purchase_order_id)
            self.assertEqual(order.purchase_order_reference, '25017001')
            lookup.reset_mock()
            response = self.client_for('DIRETORIA').patch(self.base + str(order.pk) + '/', {'description': 'Teste'}, format='json')
            self.assertEqual(response.status_code, 200, response.data)
            lookup.assert_not_called()

    def test_bridge_invalid_pc_fails_closed(self):
        with patch('payment_orders.legacy_oc_catalog.LegacyBridgeClient') as bridge:
            bridge.return_value.list_payment_purchase_orders.return_value = {'read_only': True, 'items': [{'legacy_id': 1, 'pc': 'PC25018', 'code': '25018001'}]}
            with self.assertRaises(LegacyOCCatalogUnavailable):
                list_legacy_purchase_orders('PC25017')
