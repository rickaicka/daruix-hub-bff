"""Persistence tests only: no payment eligibility or balance is inferred."""
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import DataError, IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase

from payment_orders.models import Payer, PaymentOrder
from ..models import FiscalInvoice, PaymentInvoiceAllocation


class PaymentAllocationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username='allocation_test', email='allocation@example.invalid',
            name='Allocation test', password='test-only-123',
        )
        cls.payer = Payer.objects.create(name='Test payer')
        cls.op = cls.make_order()
        cls.other_op = cls.make_order()
        cls.invoice = cls.make_invoice()
        cls.other_invoice = cls.make_invoice()

    @classmethod
    def make_order(cls):
        return PaymentOrder.objects.create(pc='PC25017', kind='COMUM', payer=cls.payer,
                                           amount=Decimal('1000.00'), due_date=date(2026, 12, 16),
                                           created_by=cls.user)

    @classmethod
    def make_invoice(cls):
        return FiscalInvoice.objects.create(pc='PC25017', legacy_oc_code=25017001,
                                            kind=FiscalInvoice.Kind.INVOICE,
                                            amount=Decimal('1000.0000'), created_by=cls.user)

    def allocate(self, **changes):
        fields = dict(payment_order=self.op, invoice=self.invoice,
                      amount=Decimal('100.01'), created_by=self.user)
        fields.update(changes)
        return PaymentInvoiceAllocation.objects.create(**fields)

    def invalid(self, **changes):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.allocate(**changes)

    def test_many_orders_one_invoice(self):
        self.allocate()
        self.allocate(payment_order=self.other_op)
        self.assertEqual(self.invoice.payment_allocations.count(), 2)

    def test_many_invoices_one_order(self):
        self.allocate()
        self.allocate(invoice=self.other_invoice)
        self.assertEqual(self.op.invoice_allocations.count(), 2)

    def test_no_invoice_no_oc_order_still_possible(self):
        self.assertFalse(self.op.purchase_order_id)
        self.assertEqual(self.op.purchase_order_reference, '')
        self.assertFalse(self.op.invoice_allocations.exists())

    def test_legacy_namespace_and_money(self):
        self.allocate()
        linked = self.allocate(invoice=None, legacy_invoice_id=self.invoice.pk,
                               legacy_pc='PC25017', legacy_oc_code=25017001)
        linked.refresh_from_db()
        self.assertEqual(linked.amount, Decimal('100.01'))
        self.assertEqual(self.op.invoice_allocations.count(), 2)

    def test_invalid_source_combinations(self):
        self.invalid(invoice=None)
        self.invalid(legacy_invoice_id=10)
        self.invalid(legacy_pc='PC25017')
        self.invalid(invoice=None, legacy_invoice_id=10, legacy_pc='PC25017')
        self.invalid(invoice=None, legacy_invoice_id=0, legacy_pc='PC25017', legacy_oc_code=25017001)
        self.invalid(invoice=None, legacy_invoice_id=10, legacy_pc='', legacy_oc_code=25017001)
        self.invalid(invoice=None, legacy_invoice_id=10, legacy_pc='PC25017', legacy_oc_code=0)
        # PostgreSQL rejects an out-of-range integer before CHECK constraints.
        # Other databases may instead reject it through the range constraint.
        with self.assertRaises((DataError, IntegrityError)), transaction.atomic():
            self.allocate(invoice=None, legacy_invoice_id=2147483648,
                          legacy_pc='PC25017', legacy_oc_code=25017001)

    def test_positive_amount_required(self):
        self.invalid(amount=Decimal('0.00'))
        self.invalid(amount=Decimal('-1.00'))

    def test_duplicate_hub_link_rejected(self):
        self.allocate()
        self.invalid()

    def test_duplicate_legacy_link_rejected_even_if_reference_differs(self):
        fields = dict(invoice=None, legacy_invoice_id=70649,
                      legacy_pc='PC25017', legacy_oc_code=25017001)
        self.allocate(**fields)
        self.invalid(**dict(fields, legacy_oc_code=25017002))
        self.allocate(**dict(fields, payment_order=self.other_op))

    def test_referenced_rows_cannot_be_hard_deleted(self):
        self.allocate()
        with self.assertRaises(ProtectedError):
            self.op.delete()
        with self.assertRaises(ProtectedError):
            self.invoice.delete()
