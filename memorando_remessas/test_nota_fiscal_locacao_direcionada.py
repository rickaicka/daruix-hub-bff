"""Regressions: rental receipt, explicit dates and incomplete identities."""
import io
import unittest
from unittest.mock import Mock, patch
from memorando_remessas.services import nota_fiscal_reader as reader, nota_fiscal_ollama as ai

class TargetedRentalTests(unittest.TestCase):
    def test_same_receipt_two_segmentations_is_reviewable_suggestion(self):
        photo = Mock()
        photo.region.side_effect = [
            'Equipamentos Ltda\nFATURA DE LOCAÇÃO DE BENS MÓVEIS\nDESTINATÁRIO\nCliente Ltda\n10.250.585/0012-04',
            'VALOR POR EXTENSO (SEISCENTOS E CINQUENTA REAIS)',
            '',
            'DE BENS MÓVEIS\nNº 123456',
            'FATURA DE LOCAÇÃO\nNº 123456',
            'DATA DE EMISSÃO: 28/10/2026\nVENCIMENTO 25/11/2026',
        ]
        with patch('memorando_remessas.services.nota_fiscal_foto.photo_context', return_value=photo):
            result = reader._focused_photo_read(io.BytesIO(), set())
        self.assertEqual(result['number'], '123456')
        self.assertEqual(result['total_value'], '650.00')
        self.assertEqual(result['issuer_name'], '')
        self.assertEqual(result['issuer_document'], '')
        self.assertEqual(result['issue_date'], '2026-10-28')
        self.assertTrue(any('mesmo canhoto' in w for w in result['warnings']))

    def test_conflicting_body_and_receipt_do_not_retry_to_choose_one(self):
        photo = Mock()
        self.assertEqual(reader._rental_targeted_receipt(photo, {'123456'}, {'23456'}), ('', '', ''))
        photo.region.assert_not_called()

    def test_two_segmentations_must_agree_and_not_be_oc(self):
        photo = Mock(); photo.region.side_effect = ['DE BENS MÓVEIS\nNº 123456', 'DE BENS MÓVEIS\nOC Nº 123456']
        self.assertEqual(reader._rental_targeted_receipt(photo, set(), set())[0], '')
        photo.region.side_effect = ['DE BENS MÓVEIS\nNº 123456', 'DE BENS MÓVEIS\nNº 23456']
        self.assertEqual(reader._rental_targeted_receipt(photo, set(), set())[0], '')

    def test_rental_fragment_or_recipient_not_filled_by_ai(self):
        result = {'description':'Fatura de locação', 'raw_text':'Equipamentos Ltda\nDESTINATÁRIO\nCliente Exemplo Ltda', 'issuer_name':''}
        for name in ('Equipamentos Ltda', 'Cliente Exemplo Ltda'):
            self.assertNotIn('issuer_name', ai._text_evidence(result, {'issuer_name':name}))
        self.assertFalse(reader._rental_generic_name('Empresa Exemplo Ltda'))

    def test_due_date_not_issue_date(self):
        self.assertIsNone(reader._fiscal_metadata('VENCIMENTO 25/11/2026')['issue_date'])
