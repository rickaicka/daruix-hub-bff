"""Regressions for selective OCR/AI; no database or Ollama required."""
import io
import unittest
from unittest.mock import Mock, patch
from memorando_remessas.services import nota_fiscal_reader as reader, nota_fiscal_ollama as ai

KEY = '35261259154237000170550010003142261844130481'

class FocusedInvoiceTests(unittest.TestCase):
    def test_date_in_adjacent_cnpj_column(self):
        raw = 'DANFE\nCNPJ/CPF DATA DA EMISSÃO\n\n10.250.585/0012-04 10/12/2026\nVENCIMENTO 25/12/2026'
        self.assertEqual(reader._fiscal_metadata(raw)['issue_date'], '2026-12-10')
        self.assertIsNone(reader._fiscal_metadata(raw+'\nDATA DE EMISSÃO: 11/12/2026')['issue_date'])

    def test_only_missing_fields_and_no_items(self):
        raw = 'DANFE\nCNPJ/CPF DATA DA EMISSÃO\n10.250.585/0012-04 10/12/2026\nDADOS DO PRODUTO\n'+'PRODUTO 12345 ICMS 10,00\n'*400
        result = dict.fromkeys(ai.REQUIRED, 'preenchido')
        result['issue_date'] = None
        with patch.object(ai, '_request', return_value={'issue_date':'2026-12-10'}) as call:
            ai._ask_text(raw, result)
        prompt = call.call_args.args[0]
        self.assertIn('10/12/2026', prompt)
        self.assertNotIn('PRODUTO 12345', prompt)
        self.assertLess(len(prompt), 1600)
        self.assertEqual(call.call_args.kwargs['schema']['required'], ['issue_date'])

    def test_no_evidence_skips_network(self):
        result = dict.fromkeys(ai.REQUIRED, 'preenchido'); result['issue_date'] = None
        with patch.object(ai, '_request') as call:
            self.assertEqual(ai._ask_text('DADOS DO PRODUTO\nPRODUTO 12345', result), {})
            call.assert_not_called()

    def test_focused_danfe_skips_products(self):
        photo = Mock()
        photo.region.return_value = ('DANFE\nEMPRESA COMERCIAL LTDA\nCHAVE DE ACESSO\n'+KEY+'\n'
            'DESTINATÁRIO\nCNPJ/CPF DATA DA EMISSÃO\n10.250.585/0012-04 10/12/2026\nVALOR TOTAL DA NOTA\n63.812,00')
        with patch('memorando_remessas.services.nota_fiscal_foto.photo_context',return_value=photo):
            r = reader._focused_photo_read(io.BytesIO(),set())
        self.assertEqual(r['issuer_document'],'59154237000170')
        self.assertEqual(r['number'],'314226')
        self.assertEqual(r['issue_date'],'2026-12-10')
        self.assertEqual(r['total_value'],'63812.00')
        photo.region.assert_called_once()

    def test_focused_rental_not_recipient(self):
        photo = Mock()
        photo.region.side_effect = [
            'EMPRESA LOCADORA LTDA\nFATURA DE LOCAÇÃO DE BENS MÓVEIS\nDATA DE EMISSÃO: 28/10/2026\nDESTINATÁRIO\n10.250.585/0012-04\nNÚMERO 123456 VALOR 650,00',
            'VALOR POR EXTENSO (SEISCENTOS E CINQUENTA REAIS)\nFATURA DE LOCAÇÃO\nNº 123456']
        with patch('memorando_remessas.services.nota_fiscal_foto.photo_context',return_value=photo):
            r = reader._focused_photo_read(io.BytesIO(),set())
        self.assertEqual(r['number'],'123456')
        self.assertEqual(r['total_value'],'650.00')
        self.assertEqual(r['issuer_document'],'')
        self.assertEqual(photo.region.call_count,2)
        suggestions = ai._text_evidence(r,{'issuer_document':'10250585001204'})
        self.assertNotIn('issuer_document',suggestions)

    def test_unknown_layout_preserves_fallback(self):
        photo=Mock();photo.region.return_value='DOCUMENTO DESCONHECIDO'
        with patch('memorando_remessas.services.nota_fiscal_foto.photo_context',return_value=photo):
            self.assertIsNone(reader._focused_photo_read(io.BytesIO(),set()))
