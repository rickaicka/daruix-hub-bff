from io import StringIO
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from accounts.models import User, UserGroup
from commercial.models import Party, Proposal
from quotation_maps.models import Supplier, PurchaseOrder
from ..models import Payer, PaymentPayerDefault, PurchaseOrderPaymentResponsibility, PaymentOrder
from decimal import Decimal


@override_settings(ALLOWED_HOSTS=['testserver'], PAYMENT_ORDER_ADMIN_PCS=['AD00001'])
class PaymentConfigurationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for role, attr in [('ADMINISTRADOR', 'admin'), ('DIRETORIA', 'board'), ('RH', 'hr'), ('COMPRAS', 'buyer')]:
            group = UserGroup.objects.create(name=role, user_type='COLABORADOR')
            setattr(cls, attr, User.objects.create_user(username=f'cfg_{attr}', email=f'cfg_{attr}@example.invalid',
                        name=attr, group=group, password='test-only-123'))
        cls.party = Party.objects.create(person_type='COMPANY', legal_name='Fiscal test')
        cls.proposal = Proposal.objects.create(origin='LEGACY', code='PC25017', party=cls.party,
                                        entry_date='2026-01-01', work_name='Fiscal test')
        cls.payer1 = Payer.objects.create(name='Payer 1')
        cls.payer2 = Payer.objects.create(name='Payer 2')
        supplier = Supplier.objects.create(source_key='configuration_supplier', name='Supplier')
        cls.oc = PurchaseOrder.objects.create(origin='MANUAL', proposal=cls.proposal,
            supplier=supplier, code='25017991', total=Decimal('1000.00'), supplier_snapshot={}, lines=[], terms={})

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        self.base = '/api/payment-orders/'
        self.default_url = self.base + 'payer-defaults/'
        self.resp_url = self.base + f'oc-responsibility/{self.oc.pk}/'

    def put_default(self, **data):
        return self.client.put(self.default_url, data, format='json')

    def suggest(self, pc='PC25017'):
        return self.client.get(self.base + 'payer-suggestion/', {'pc': pc})

    def test_pc_priority_and_client_fallback(self):
        self.assertEqual(self.suggest().data['source'], 'MANUAL')
        self.assertEqual(self.put_default(party=self.party.pk, payer=self.payer1.pk).status_code, 200)
        self.assertEqual(self.suggest().data['source'], 'CLIENT')
        self.assertEqual(self.put_default(pc=' pc25017 ', payer=self.payer2.pk).status_code, 200)
        self.client.force_authenticate(self.board)
        response = self.suggest()
        self.assertEqual(response.data['source'], 'PC')
        self.assertEqual(response.data['payer']['id'], self.payer2.pk)
        self.assertFalse(PurchaseOrderPaymentResponsibility.objects.exists())

    def test_permissions_and_administrative_pc(self):
        self.assertEqual(self.put_default(pc='AD00001', payer=self.payer1.pk).status_code, 200)
        self.client.force_authenticate(self.hr)
        self.assertEqual(self.suggest('AD00001').status_code, 403)
        self.assertEqual(self.put_default(pc='PC25017', payer=self.payer1.pk).status_code, 403)
        self.assertEqual(self.client.get(self.default_url).status_code, 403)
        self.assertEqual(self.client.put(self.resp_url, {'responsibility': 'DARUIX'}, format='json').status_code, 403)
        self.client.force_authenticate(self.buyer)
        self.assertEqual(self.suggest().status_code, 403)

    def test_invalid_and_inactive_rules(self):
        self.assertEqual(self.put_default(pc='PC25017', party=self.party.pk, payer=self.payer1.pk).status_code, 400)
        self.assertEqual(self.put_default(pc='PC99999', payer=self.payer1.pk).status_code, 400)
        self.assertEqual(self.put_default(pc='PC25017', payer=self.payer1.pk).status_code, 200)
        Payer.objects.filter(pk=self.payer1.pk).update(is_active=False)
        self.assertEqual(self.suggest().data['source'], 'MANUAL')
        self.assertTrue(self.suggest().data['inactive_rule'])

    def test_responsibility_requires_confirmation(self):
        self.assertEqual(self.client.get(self.resp_url).data['responsibility'], 'UNCONFIRMED')
        self.assertEqual(self.client.put(self.resp_url, {'responsibility': 'CLIENT'}, format='json').status_code, 200)
        response = self.client.put(self.resp_url, {'responsibility': 'DARUIX'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['confirmed_by'], self.admin.pk)
        self.assertEqual(response.data['responsibility'], 'DARUIX')

    def test_existing_order_blocks_policy_change(self):
        self.assertEqual(self.client.put(self.resp_url, {'responsibility': 'DARUIX'}, format='json').status_code, 200)
        PaymentOrder.objects.create(pc='PC25017', kind='COMUM', payer=self.payer1,
            purchase_order=self.oc, amount=Decimal('100.00'), due_date='2026-12-18', created_by=self.board)
        self.assertEqual(self.client.put(self.resp_url, {'responsibility': 'CLIENT'}, format='json').status_code, 400)
        self.assertEqual(self.client.get(self.resp_url).data['responsibility'], 'DARUIX')

    def test_seed_is_read_only_by_default(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        out = StringIO()

        with TemporaryDirectory() as temp:
            fixture = Path(temp) / 'payer_defaults.json'
            fixture.write_text(
                json.dumps({
                    'pc': {
                        self.proposal.code: self.payer1.name
                    },
                    'client': {}
                }),
                encoding='utf-8'
            )

            call_command(
                'import_payer_defaults',
                file=fixture,
                stdout=out
            )

        self.assertIn('Novas: 1', out.getvalue())
        self.assertIn('Simulação', out.getvalue())
        self.assertFalse(PaymentPayerDefault.objects.exists())
