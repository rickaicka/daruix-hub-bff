from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase
from django.utils import timezone

from ..models import FiscalInvoice, FiscalInvoiceEvent


class FiscalModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username='fiscal_model_test', email='fiscal-model@example.invalid',
            name='Fiscal test', password='test-only-123',
        )

    def create_entry(self, **overrides):
        fields = dict(pc='PC25017', legacy_oc_code=25017001,
                      kind=FiscalInvoice.Kind.INVOICE, invoice_number='001072',
                      amount=Decimal('1000.1234'), created_by=self.user)
        fields.update(overrides)
        return FiscalInvoice.objects.create(**fields)

    def test_money_and_number_preserved(self):
        item = self.create_entry()
        item.refresh_from_db()
        self.assertEqual(item.amount, Decimal('1000.1234'))
        self.assertEqual(item.invoice_number, '001072')
        self.assertEqual(item.status, FiscalInvoice.Status.ACTIVE)

    def test_number_is_not_globally_unique(self):
        first = self.create_entry()
        second = self.create_entry(legacy_oc_code=25017002)
        self.assertNotEqual(first.pk, second.pk)

    def test_requires_oc_reference(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.create_entry(legacy_oc_code=None)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.create_entry(legacy_oc_code=0)

    def test_tax_origin_required_and_protected(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.create_entry(kind=FiscalInvoice.Kind.ISS)
        origin = self.create_entry()
        tax = self.create_entry(kind=FiscalInvoice.Kind.ISS, origin_invoice=origin,
                                amount=Decimal('50.00'), tax_rate=Decimal('0.05'))
        self.assertEqual(tax.origin_invoice_id, origin.pk)
        with self.assertRaises(ProtectedError):
            origin.delete()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.create_entry(kind=FiscalInvoice.Kind.ISS, origin_invoice=origin,
                              legacy_origin_invoice_id=70649)

    def test_legacy_tax_origin_is_separate(self):
        item = self.create_entry(kind=FiscalInvoice.Kind.INSS, legacy_origin_invoice_id=70649)
        self.assertIsNone(item.origin_invoice_id)
        self.assertEqual(item.legacy_origin_invoice_id, 70649)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.create_entry(legacy_origin_invoice_id=70649)

    def test_valid_enums_and_deletion_metadata(self):
        for invalid in [dict(kind=99), dict(nature=99), dict(status=99), dict(deleted_at=timezone.now())]:
            with self.assertRaises(IntegrityError), transaction.atomic():
                self.create_entry(**invalid)

    def test_audit_history_protects_entry(self):
        item = self.create_entry()
        FiscalInvoiceEvent.objects.create(invoice=item, actor=self.user, action='CREATED',
                                          changes={'amount': '1000.1234'})
        with self.assertRaises(ProtectedError):
            item.delete()
