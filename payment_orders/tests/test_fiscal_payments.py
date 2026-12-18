"""Integration tests for grouped/partial requests, no Access mutation."""
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User, UserGroup
from commercial.models import Party, Proposal
from fiscal_invoices.models import FiscalInvoice, PaymentInvoiceAllocation
from quotation_maps.models import Supplier, PurchaseOrder
from ..models import (Payer, PaymentOrder, PaymentOrderEvent, FiscalPaymentBatch,
                     PurchaseOrderPaymentResponsibility, PaymentCalendarDay)


@override_settings(ALLOWED_HOSTS=['testserver'], PAYMENT_ORDER_ADMIN_PCS=[])
class FiscalPaymentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for role, attr in [('DIRETORIA', 'board'), ('ADMINISTRADOR', 'admin'), ('COMPRAS', 'buyer')]:
            group = UserGroup.objects.create(name=role, user_type='COLABORADOR')
            setattr(cls, attr, User.objects.create_user(username=f'fiscal_{attr}',
                    email=f'{attr}@example.invalid', name=attr, group=group, password='test-only-123'))
        party = Party.objects.create(person_type='COMPANY', legal_name='Fiscal test')
        proposal = Proposal.objects.create(origin='LEGACY', code='PC25017', party=party,
                                            entry_date='2026-01-01', work_name='Fiscal test')
        cls.supplier = Supplier.objects.create(source_key='fiscal_payment_supplier', name='Supplier')
        cls.payer = Payer.objects.create(name='Payer')
        cls.invoices = []
        for n in (1, 2):
            oc = PurchaseOrder.objects.create(origin='MANUAL', proposal=proposal,
                supplier=cls.supplier, code=f'2501799{n}', total=Decimal('1000.00'),
                supplier_snapshot={}, lines=[], terms={})
            PurchaseOrderPaymentResponsibility.objects.create(purchase_order=oc,
                responsibility='DARUIX', confirmed_by=cls.admin)
            cls.invoices.append(FiscalInvoice.objects.create(pc='PC25017', purchase_order=oc,
                supplier=cls.supplier, supplier_name=cls.supplier.name, kind=FiscalInvoice.Kind.INVOICE,
                invoice_number=f'000{n}', amount=Decimal('1000.00'), created_by=cls.board))
        due = timezone.localdate() + timedelta(days=1)
        while due.weekday() >= 5:
            due += timedelta(days=1)
        cls.due = due
        cls.due2 = due + timedelta(days=7)
        for day in (cls.due, cls.due2):
            PaymentCalendarDay.objects.create(date=day, is_business_day=True, confirmed_by=cls.admin)

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.board)
        self.base = '/api/payment-orders/'
        self.url = self.base + 'from-invoices/'

    def payload(self):
        a, b = self.invoices
        return {'request_id': str(uuid4()), 'pc': 'PC25017', 'payer': self.payer.pk,
                'supplier': self.supplier.pk, 'installments': [
                    {'due_date': self.due.isoformat(), 'allocations': [
                        {'invoice_id': a.pk, 'amount': '400.00'}, {'invoice_id': b.pk, 'amount': '500.00'}]},
                    {'due_date': self.due2.isoformat(), 'allocations': [
                        {'invoice_id': a.pk, 'amount': '600.00'}]},
                ]}

    def create(self, payload=None):
        return self.client.post(self.url, payload or self.payload(), format='json')

    def assert_empty(self):
        self.assertFalse(PaymentOrder.objects.exists())
        self.assertFalse(PaymentInvoiceAllocation.objects.exists())
        self.assertFalse(FiscalPaymentBatch.objects.exists())
        self.assertFalse(PaymentOrderEvent.objects.exists())

    def test_grouped_partial_and_audit(self):
        response = self.create()
        self.assertEqual(response.status_code, 201, response.data)
        first, second = [PaymentOrder.objects.get(pk=pk) for pk in response.data['order_ids']]
        self.assertEqual(first.amount, Decimal('900.00'))
        self.assertEqual(second.amount, Decimal('600.00'))
        self.assertIsNone(first.purchase_order_id)
        self.assertEqual(second.purchase_order_id, self.invoices[0].purchase_order_id)
        self.assertEqual(first.status, 'PENDING')
        self.assertIn('0001', first.reference)
        self.assertIn('0002', first.reference)
        self.assertEqual(PaymentInvoiceAllocation.objects.count(), 3)
        self.assertEqual(PaymentOrderEvent.objects.filter(action='CREATED').count(), 2)
        details = self.client.get(f'{self.base}{first.pk}/invoice-allocations/')
        self.assertEqual(details.status_code, 200, details.data)
        self.assertEqual(len(details.data['items']), 2)

    def test_idempotency_and_changed_payload(self):
        payload = self.payload()
        first = self.create(payload)
        self.assertEqual(first.status_code, 201, first.data)
        replay = self.create(payload)
        self.assertEqual(replay.status_code, 200, replay.data)
        self.assertEqual(first.data['order_ids'], replay.data['order_ids'])
        self.assertTrue(replay.data['replayed'])
        payload['description'] = 'changed'
        self.assertEqual(self.create(payload).status_code, 400)
        self.assertEqual(PaymentOrder.objects.count(), 2)

    def test_total_excess_rolls_back(self):
        payload = self.payload()
        payload['installments'][1]['allocations'][0]['amount'] = '600.01'
        self.assertEqual(self.create(payload).status_code, 400)
        self.assert_empty()

    def test_existing_allocations_reserve_even_after_reject(self):
        response = self.create()
        self.assertEqual(response.status_code, 201, response.data)
        pk = response.data['order_ids'][0]
        self.assertEqual(self.client.post(f'{self.base}{pk}/reject/', {}, format='json').status_code, 200)
        self.assertEqual(self.create().status_code, 400)
        self.assertEqual(PaymentOrder.objects.count(), 2)

    def test_missing_or_client_responsibility_blocks(self):
        policy = PurchaseOrderPaymentResponsibility.objects.get(purchase_order=self.invoices[1].purchase_order)
        policy.responsibility = 'CLIENT'
        policy.save()
        self.assertEqual(self.create().status_code, 400)
        self.assert_empty()
        policy.delete()
        self.assertEqual(self.create().status_code, 400)
        self.assert_empty()

    def test_calendar_missing_or_nonworking_blocks(self):
        PaymentCalendarDay.objects.filter(date=self.due2).update(is_business_day=False)
        self.assertEqual(self.create().status_code, 400)
        self.assert_empty()
        PaymentCalendarDay.objects.filter(date=self.due2).delete()
        self.assertEqual(self.create().status_code, 400)
        self.assert_empty()

    def test_wrong_pc_supplier_or_cancelled(self):
        payload = self.payload()
        payload['pc'] = 'PC25018'
        self.assertEqual(self.create(payload).status_code, 400)
        payload = self.payload()
        payload['supplier'] = Supplier.objects.create(source_key='other_fiscal_supplier', name='Other').pk
        self.assertEqual(self.create(payload).status_code, 400)
        FiscalInvoice.objects.filter(pk=self.invoices[1].pk).update(status=FiscalInvoice.Status.CANCELLED)
        self.assertEqual(self.create().status_code, 400)
        self.assert_empty()

    def test_duplicate_and_legacy_invoice_blocked(self):
        FiscalInvoice.objects.filter(pk=self.invoices[1].pk).update(invoice_number='0001')
        self.assertEqual(self.create().status_code, 400)
        self.assert_empty()
        FiscalInvoice.objects.filter(pk=self.invoices[1].pk).update(invoice_number='0002', purchase_order=None, legacy_oc_code=25017001)
        self.assertEqual(self.create().status_code, 400)
        self.assert_empty()

    def test_role_and_approval_revalidation(self):
        for user in (self.admin, self.buyer):
            self.client.force_authenticate(user)
            self.assertEqual(self.create().status_code, 403)
        self.client.force_authenticate(self.board)
        response = self.create()
        self.assertEqual(response.status_code, 201, response.data)
        pk, other = response.data['order_ids']
        self.client.force_authenticate(self.admin)
        approved = self.client.post(f'{self.base}{pk}/approve/', {}, format='json')
        self.assertEqual(approved.status_code, 200, approved.data)
        self.assertEqual(approved.data['status'], 'APPROVED')
        PurchaseOrderPaymentResponsibility.objects.filter(purchase_order=self.invoices[0].purchase_order).update(responsibility='CLIENT')
        self.assertEqual(self.client.post(f'{self.base}{other}/approve/', {}, format='json').status_code, 400)
        self.assertEqual(PaymentOrder.objects.get(pk=other).status, 'PENDING')

    def test_candidate_selection_respects_reservations(self):
        url = f'{self.base}fiscal-candidates/?pc=PC25017&supplier={self.supplier.pk}'
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['count'], 2)
        self.assertEqual(self.create().status_code, 201)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(response.data['results'][0]['invoice_id'], self.invoices[1].pk)
        self.assertEqual(Decimal(response.data['results'][0]['available_for_request']), Decimal('500'))
