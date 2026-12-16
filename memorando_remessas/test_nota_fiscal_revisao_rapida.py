"""OCR and AI regression tests; no database or network required."""
import io
import os
import unittest
from unittest.mock import Mock, patch
from memorando_remessas.services import nota_fiscal_reader as reader
from memorando_remessas.services import nota_fiscal_ollama as ai
from memorando_remessas.services.nota_fiscal_foto import _issuer_names

KEY = '35261296221486000400550030000102811794370261'
DOC = '96221486000400'
NAME = 'Empresa Comercial Varej. de Materiais Eletr.Ltda Me'
BAD_NAME = NAME.replace('Varej.', 'Vare]')
HEADER = 'Empresa Comercial Varej. de Materiais DANFE\nEletr.Ltda Me Documento Auxiliar da\n'
RAW = HEADER + 'CHAVE DE ACESSO\n' + KEY + '\nCNPJ 96.221.486/0004-00\nDESTINATÁRIO\nCliente Ltda\nDATA DA EMISSÃO: 15/12/2026\nVALOR TOTAL IPI VALOR TOTAL DA NOTA\n0,00 3.558,00'


def upload():
    f = io.BytesIO(b'photo')
    f.name = 'nota.webp'
    return f


def result(**kwargs):
    return {'source': 'OCR', 'number': '10281', 'series': '3', 'issue_date': '2026-12-15',
            'issuer_name': BAD_NAME, 'issuer_document': DOC, 'total_value': '3558.00',
            'access_key': KEY, 'raw_text': RAW, 'warnings': [], **kwargs}


class QuickInvoiceReviewTests(unittest.TestCase):
    def test_danfe_header_split(self):
        self.assertEqual(_issuer_names(HEADER + 'DESTINATÁRIO\nCliente Ltda'), {NAME})

    def test_complete_evidence_does_not_require_new_metadata_ocr(self):
        self.assertTrue(reader._danfe_ready_in_text(RAW))
        with patch.dict(os.environ, {'INVOICE_FAST_MODE':'1'}), \
             patch.object(reader, '_METADATA_IMAGE', return_value={'raw_text':RAW}), \
             patch.object(reader, '_recover_header_metadata') as rec:
            reader._read_image(upload())
            rec.assert_not_called()

    def test_no_shortcut_with_ambiguous_value_or_date(self):
        self.assertFalse(reader._danfe_ready_in_text(RAW + '\nVALOR TOTAL DA NOTA\n1,00'))
        self.assertFalse(reader._danfe_ready_in_text(RAW + '\nDATA DE EMISSÃO: 16/12/2026'))
        self.assertFalse(reader._danfe_ready_in_text(RAW.replace(KEY, KEY[:-1]+'0')))

    def test_one_pass_with_complete_header(self):
        photo = Mock()
        photo.region.return_value = RAW
        with patch('memorando_remessas.services.nota_fiscal_foto.photo_context', return_value=photo):
            data = reader._focused_photo_read(upload(), {KEY})
        self.assertEqual(data['number'], '10281')
        self.assertEqual(data['issue_date'], '2026-12-15')
        self.assertEqual(data['total_value'], '3558.00')
        self.assertEqual(data['issuer_name'], NAME)
        photo.region.assert_called_once()

    def test_second_region_completes_date_and_total(self):
        photo = Mock()
        photo.region.side_effect = [HEADER + 'CHAVE DE ACESSO\n'+KEY,
                                    'DATA DE EMISSÃO: 15/12/2026\nVALOR TOTAL DA NOTA\n3.558,00']
        with patch('memorando_remessas.services.nota_fiscal_foto.photo_context', return_value=photo):
            data = reader._focused_photo_read(upload(), {KEY})
        self.assertEqual(data['issue_date'], '2026-12-15')
        self.assertEqual(data['total_value'], '3558.00')
        self.assertEqual(photo.region.call_count, 2)

    def test_complete_but_corrupted_name_triggers_text_ai(self):
        with patch.dict(os.environ, {'INVOICE_OLLAMA_TEXT_FIRST':'1', 'INVOICE_OLLAMA_VISION_ENABLED':'1'}), \
             patch.object(ai, 'enabled', return_value=True), \
             patch.object(ai, '_request', return_value={'issuer_name':NAME, 'issuer_document':DOC}) as ask, \
             patch.object(ai, '_image_payload') as image:
            data = ai.complement_invoice(upload(), result())
        self.assertEqual(data['issuer_name'], NAME)
        self.assertEqual(data['number'], '10281')
        self.assertEqual(data['total_value'], '3558.00')
        self.assertEqual(data['issue_date'], '2026-12-15')
        self.assertEqual(ask.call_args.kwargs['schema']['required'], ['issuer_name','issuer_document'])
        self.assertIn('Varej.', ask.call_args.args[0])
        ask.assert_called_once()
        image.assert_not_called()

    def test_name_repair_requires_same_document_and_issuer_evidence(self):
        for suggestion, raw in [
            ({'issuer_name':NAME}, RAW),
            ({'issuer_name':NAME,'issuer_document':'59154237000170'}, RAW),
            ({'issuer_name':'Outra Empresa Ltda','issuer_document':DOC}, RAW),
            ({'issuer_name':NAME,'issuer_document':DOC}, 'DESTINATÁRIO\n'+HEADER),
            ({'issuer_name':NAME,'issuer_document':DOC}, 'DANFE\n--- OCR data e totais ---\n'+HEADER),
        ]:
            with self.subTest(suggestion=suggestion, raw=raw):
                data = ai.merge_suggestions(result(raw_text=raw), suggestion)
                self.assertEqual(data['issuer_name'], BAD_NAME)

    def test_clean_name_protected(self):
        data = ai.merge_suggestions(result(issuer_name='Empresa Original Ltda'), {'issuer_name':NAME, 'issuer_document':DOC})
        self.assertEqual(data['issuer_name'], 'Empresa Original Ltda')

    def test_zero_without_evidence_is_pending_but_true_zero_preserved(self):
        with patch.object(ai, 'enabled', return_value=True), \
             patch.dict(os.environ, {'INVOICE_OLLAMA_TEXT_FIRST':'0', 'INVOICE_OLLAMA_VISION_ENABLED':'0'}):
            unknown = ai.complement_invoice(upload(), result(issuer_name=NAME,total_value='0.00',raw_text=HEADER))
            confirmed = ai.complement_invoice(upload(), result(issuer_name=NAME,total_value='0.00',raw_text='VALOR TOTAL DA NOTA\n0,00'))
        self.assertIsNone(unknown['total_value'])
        self.assertEqual(confirmed['total_value'], '0.00')
