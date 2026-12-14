from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.core.mail import EmailMultiAlternatives
from django.test import SimpleTestCase
from rest_framework.exceptions import ValidationError

from memorando_remessas.services.nota_fiscal_duplicidade import (
    identidade, localizar_duplicidade, mesma_nota,
)
from memorando_remessas.services.memorando_email_service import _attach_uploaded_files


def nf(number='000123', name='Fornecedor Ágil Ltda.', doc='11.222.333/0001-81'):
    return {'number': number, 'issuer_name': name, 'issuer_document': doc}


class InvoiceIdentityTests(SimpleTestCase):
    def test_same_number_and_document_despite_format_and_name(self):
        self.assertTrue(mesma_nota(identidade(nf()), identidade(nf('123', 'Outro nome', '11222333000181'))))

    def test_same_number_different_valid_documents(self):
        self.assertFalse(mesma_nota(identidade(nf()), identidade(nf('123', doc='04.252.011/0001-10'))))

    def test_name_fallback_without_document(self):
        self.assertTrue(mesma_nota(identidade(nf()), identidade(nf('123', 'FORNECEDOR AGIL LTDA', ''))))

    def test_different_number(self):
        self.assertFalse(mesma_nota(identidade(nf()), identidade(nf('124'))))

    def test_batch_duplicate(self):
        result = localizar_duplicidade([nf(), nf('123')])
        self.assertEqual(result['code'], 'duplicate_invoice')

    def test_missing_supplier(self):
        with self.assertRaises(ValidationError):
            localizar_duplicidade([nf(name='', doc='')])

    def test_incomplete_ocr_can_still_be_reviewed(self):
        self.assertIsNone(localizar_duplicidade([nf(name='', doc='')], require_identity=False))

    @patch('memorando_remessas.services.nota_fiscal_duplicidade.ShipmentMemoInvoice')
    def test_conflict_returns_original_memo_code(self, model):
        query = model.objects.select_related.return_value
        query.order_by.return_value.values.return_value.iterator.return_value = iter([
            dict(nf('123'), memo__code='MR21065-001', memo_id=1, memo__status='ENVIADO')
        ])
        conflict = localizar_duplicidade([nf()])
        self.assertEqual(conflict['memo_code'], 'MR21065-001')
        self.assertIn('MR21065-001', conflict['detail'])


class InvoiceEmailAttachmentTests(SimpleTestCase):
    def test_original_file_is_attached_with_original_bytes(self):
        content = b'original-invoice-image'
        storage = MagicMock()
        storage.exists.return_value = True
        storage.open.return_value = BytesIO(content)
        attachment = SimpleNamespace(
            file=SimpleNamespace(storage=storage, name='nota.jpg'),
            original_name='nota.jpg', content_type='image/jpeg',
        )
        memo = MagicMock()
        memo.files.all.return_value.order_by.return_value = [attachment]
        email = EmailMultiAlternatives()
        size = _attach_uploaded_files(email=email, shipment_memo=memo,
                                      current_total_size=0, maximum_total_size=1024)
        self.assertEqual(size, len(content))
        self.assertEqual(tuple(email.attachments[0]), ('nota.jpg', content, 'image/jpeg'))
