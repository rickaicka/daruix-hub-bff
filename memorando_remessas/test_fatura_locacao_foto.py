import io
import unittest
from unittest.mock import patch
from PIL import Image
from memorando_remessas.services import nota_fiscal_reader as reader

class RentalPhotoTests(unittest.TestCase):
    def photo(self):
        upload = io.BytesIO()
        Image.new('RGB', (800, 1200), 'white').save(upload, format='JPEG')
        upload.seek(0)
        return upload

    def result(self):
        return {'number': '888888', 'issuer_name': '', 'issuer_document': '', 'issue_date': None, 'total_value': '650.00', 'raw_text': 'OC Nº 888888'}

    def test_sparse_segmentation_recovers_receipt(self):
        with patch('pytesseract.image_to_string', side_effect=['FATURA DE LOCAÇÃO DE BENS MÓVEIS', 'FATURA DE LOCAÇÃO\nNº 132:\nNOME DOC 123456', 'FATURA DE LOCAÇÃO\nDE BENS MÓVEIS\nNº 123456']) as ocr:
            result = reader._rental_photo_enrichment(self.photo(), self.result())
        self.assertEqual(result['number'], '123456')
        self.assertEqual(result['total_value'], '650.00')
        self.assertIsNone(result['issue_date'])
        self.assertEqual(ocr.call_count, 3)
        self.assertIn('--psm 11', ocr.call_args.kwargs['config'])

    def test_primary_receipt_not_overridden(self):
        with patch('pytesseract.image_to_string', side_effect=['FATURA DE LOCAÇÃO DE BENS MÓVEIS', 'DE BENS MÓVEIS\nNOME Nº 123456']) as ocr:
            result = reader._rental_photo_enrichment(self.photo(), self.result())
        self.assertEqual(result['number'], '123456')
        self.assertEqual(ocr.call_count, 2)

    def test_conflicting_explicit_numbers_not_guessed(self):
        with patch('pytesseract.image_to_string', side_effect=['FATURA DE LOCAÇÃO DE BENS MÓVEIS\nNÚMERO 999999 VALOR 650,00', 'DE BENS MÓVEIS\nNº 123456']):
            result = reader._rental_photo_enrichment(self.photo(), self.result())
        self.assertEqual(result['number'], '')
        self.assertTrue(any('conflitantes' in w for w in result['warnings']))

    def test_unlabelled_and_oc_numbers_not_accepted(self):
        self.assertEqual(reader._rental_receipt_numbers('DE BENS MÓVEIS\nOC Nº 123456\nNOME 456789'), set())
        self.assertEqual(reader._rental_receipt_numbers('Nº 123456'), set())
        self.assertEqual(reader._rental_heading_numbers('OC Nº 123456\nNº 654321'), set())

    def test_explicit_issued_date_not_due_date(self):
        with patch('pytesseract.image_to_string', side_effect=['FATURA DE LOCAÇÃO DE BENS MÓVEIS\nDATA DE EMISSÃO 28/10/2026\nVENCIMENTO 25/11/2026', 'DE BENS MÓVEIS\nNº 123456']):
            result = reader._rental_photo_enrichment(self.photo(), self.result())
        self.assertEqual(result['issue_date'], '2026-10-28')

    def test_written_amount_ocr_parenthesis(self):
        self.assertEqual(reader._rental_written_amount('VALOR POR EXTENSO | SEISCENTOS E CINQUENTA REAIS )'), '650.00')
        self.assertIsNone(reader._rental_written_amount('VALOR POR EXTENSO | SEISCENTOS E CINQUENTA REAIS E DEZ CENTAVOS )'))
