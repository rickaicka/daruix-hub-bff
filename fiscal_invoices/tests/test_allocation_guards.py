"""Protect existing allocations before the financial write API is enabled."""
from decimal import Decimal

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import User, UserGroup
from commercial.models import Party, Proposal
from payment_orders.models import Payer, PaymentOrder, PaymentOrderEvent
from quotation_maps.models import Supplier, PurchaseOrder
from ..models import FiscalInvoice, PaymentInvoiceAllocation


@override_settings(ALLOWED_HOSTS=['testserver'], PAYMENT_ORDER_ADMIN_PCS=[])
class AllocationGuardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        board = UserGroup.objects.create(name='DIRETORIA', user_type='COLABORADOR')
        admin = UserGroup.objects.create(name='ADMINISTRADOR', user_type='COLABORADOR')
        cls.user = User.objects.create_user(username='guard_board', email='guard-board@example.invalid',
                                            name='Board', group=board, password='test-only-123')
        cls.admin = User.objects.create_user(username='guard_admin', email='guard-admin@example.invalid',
                                             name='Admin', group=admin, password='test-only-123')
        party = Party.objects.create(person_type='COMPANY', legal_name='Guard test')
        proposal = Proposal.objects.create(origin='LEGACY', code='PC25017', party=party,
                                            entry_date='2026-01-01', work_name='Guard test')
        supplier = Supplier.objects.create(source_key='allocation_guard', name='Guard supplier')
        cls.oc = PurchaseOrder.objects.create(origin='MANUAL', proposal=proposal, code='25017998',
                                             supplier=supplier, total=Decimal('1000.00'),
                                             supplier_snapshot={}, lines=[], terms={})
        cls.op = PaymentOrder.objects.create(pc='PC25017', kind='COMUM', payer=Payer.objects.create(name='Guard payer'),
                                             amount=Decimal('100.00'), due_date='2026-12-20',
                                             created_by=cls.user, purchase_order=cls.oc,
                                             purchase_order_reference=cls.oc.code)

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        result = self.client.post('/api/fiscal-invoices/', {
            'pc': 'PC25017', 'purchase_order_id': self.oc.pk, 'kind': 0,
            'invoice_number': '001', 'amount': '1000.00',
        }, format='json')
        self.assertEqual(result.status_code, 201, result.data)
        self.nf = FiscalInvoice.objects.get(pk=result.data['id'])
        self.url = f'/api/fiscal-invoices/{self.nf.pk}/'
        self.op_url = f'/api/payment-orders/{self.op.pk}/'

    def link(self, invoice):
        return PaymentInvoiceAllocation.objects.create(payment_order=self.op, invoice=invoice,
                                                        amount=Decimal('10.00'), created_by=self.user)

    def tax(self):
        result = self.client.post(self.url + 'retentions/', {'kind': 3, 'tax_rate': '0.05'}, format='json')
        self.assertEqual(result.status_code, 201, result.data)
        return FiscalInvoice.objects.get(pk=result.data['id'])

    def test_linked_nf_edit_cancel_delete_and_retention_blocked(self):
        self.link(self.nf)
        before = self.nf.events.count()
        for response in (
            self.client.patch(self.url, {'amount': '900'}, format='json'),
            self.client.post(self.url + 'cancel/', {}, format='json'),
            self.client.delete(self.url),
            self.client.post(self.url + 'retentions/', {'kind': 3, 'tax_rate': '0.05'}, format='json'),
        ):
            self.assertEqual(response.status_code, 400, response.data)
        self.nf.refresh_from_db()
        self.assertEqual(self.nf.amount, Decimal('1000'))
        self.assertEqual(self.nf.status, FiscalInvoice.Status.ACTIVE)
        self.assertIsNone(self.nf.deleted_at)
        self.assertEqual(self.nf.events.count(), before)
        self.assertFalse(self.nf.retentions.exists())

    def test_linked_tax_blocks_parent_cascade(self):
        tax = self.tax()
        self.link(tax)
        self.assertEqual(self.client.post(self.url + 'cancel/', {}, format='json').status_code, 400)
        self.assertEqual(self.client.delete(self.url).status_code, 400)
        tax.refresh_from_db()
        self.assertEqual(tax.status, FiscalInvoice.Status.ACTIVE)
        self.assertIsNone(tax.deleted_at)

    def test_linked_parent_blocks_tax_net_change(self):
        tax = self.tax()
        self.link(self.nf)
        self.assertEqual(self.client.delete(f'/api/fiscal-invoices/{tax.pk}/').status_code, 400)
        self.nf.refresh_from_db()
        self.assertEqual(self.nf.amount, Decimal('950'))

    def test_linked_op_financial_update_blocked_notes_allowed(self):
        self.link(self.nf)
        result = self.client.patch(self.op_url, {'amount': '200.00'}, format='json')
        self.assertEqual(result.status_code, 400, result.data)
        result = self.client.patch(self.op_url, {'notes': 'Conferência'}, format='json')
        self.assertEqual(result.status_code, 200, result.data)
        self.op.refresh_from_db()
        self.assertEqual(self.op.amount, Decimal('100.00'))
        self.assertEqual(self.op.notes, 'Conferência')

    def test_linked_op_admin_delete_returns_controlled_error(self):
        self.link(self.nf)
        self.client.force_authenticate(self.admin)
        result = self.client.delete(self.op_url)
        self.assertEqual(result.status_code, 400, result.data)
        self.assertTrue(PaymentOrder.objects.filter(pk=self.op.pk).exists())
        self.assertFalse(PaymentOrderEvent.objects.filter(order_id=self.op.pk, action='DELETED').exists())

    def test_linked_op_decisions_require_future_financial_validation(self):
        self.link(self.nf)
        for action in ('approve/', 'reject/'):
            result = self.client.post(self.op_url + action, {}, format='json')
            self.assertEqual(result.status_code, 400, result.data)
        self.op.refresh_from_db()
        self.assertEqual(self.op.status, PaymentOrder.Status.PENDING)
        self.assertFalse(PaymentOrderEvent.objects.filter(order_id=self.op.pk).exists())
