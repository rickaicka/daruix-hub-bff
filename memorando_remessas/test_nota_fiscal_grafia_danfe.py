"""Regressões de grafia do emitente: apenas evidência fiscal localizada."""
import io
import os
import unittest
from unittest.mock import patch
from memorando_remessas.services import nota_fiscal_reader as reader
from memorando_remessas.services import nota_fiscal_ollama as ai
from memorando_remessas.services.nota_fiscal_foto import recover_danfe_issuer_spelling

KEY = '35261210599285000182550010000063811611595946'
DOC = '10599285000182'
BAD = 'Rof e Mag Com. Vare] de Mat. Eletr.Ltda Me'
GOOD = 'Rof e Mag Com. Varej. de Mat. Eletr.Ltda Me'
HEADER = ('Rof e Mag Com. Varej. de Mat. DANFE\n'
          'Eletr.Ltda Me Documento Auxiliar da\n'
          'Chave de Acesso\n' + KEY + '\n'
          'Inscrição Estadual CNPJ\n148464675112 10.599.285/0001-82\n')
RAW = ('NF-e\nRecebemos de ' + BAD + ' os produtos\n'
       'DESTINATÁRIO\nCliente Ltda\n--- OCR alternativo ---\n' + HEADER +
       'DESTINATÁRIO / REMETENTE\nCliente Ltda 10.250.585/0035-09')

def result(**overrides):
    return {'source':'OCR','access_key':KEY,'number':'6381','series':'1',
            'issue_date':'2026-12-15','issuer_document':DOC,'issuer_name':BAD,
            'total_value':'3558.00','raw_text':RAW,'warnings':[],**overrides}

class DanfeIssuerSpellingTests(unittest.TestCase):
    def test_real_ocr_alternate_header(self):
        data = recover_danfe_issuer_spelling(result())
        self.assertEqual(data['issuer_name'], GOOD)
        self.assertEqual(data['issuer_document'], DOC)
        self.assertEqual(data['number'], '6381')
        self.assertEqual(data['issue_date'], '2026-12-15')
        self.assertEqual(data['total_value'], '3558.00')
        self.assertIn('CNPJ correspondente', data['warnings'][-1])

    def test_same_header_must_contain_document(self):
        data = result(raw_text=RAW.replace('10.599.285/0001-82','59.154.237/0001-70'))
        self.assertEqual(recover_danfe_issuer_spelling(data)['issuer_name'], BAD)

    def test_key_digits_are_not_second_cnpj_evidence(self):
        grouped = KEY[:6] + ' ' + DOC + ' ' + KEY[20:]
        raw = HEADER.replace(KEY, grouped).replace('10.599.285/0001-82','')
        self.assertEqual(recover_danfe_issuer_spelling(result(raw_text=raw))['issuer_name'], BAD)

    def test_recipient_and_localized_crops_are_not_evidence(self):
        for raw in ('DANFE\nDESTINATÁRIO\n'+HEADER,'DANFE\n--- OCR data e totais ---\n'+HEADER):
            self.assertEqual(recover_danfe_issuer_spelling(result(raw_text=raw))['issuer_name'], BAD)

    def test_no_expansion_or_change_of_legible_letters(self):
        for candidate in ('Varejo', 'Varej.', 'VareX'):
            head = HEADER.replace('Varej.', candidate)
            if candidate == 'Varej.':
                head = head.replace('Rof e Mag', 'Rof e Max')
            if candidate == 'VareX':
                # An X is acceptable at the corrupted position if read on
                # its own, but contradictory alternatives are not.
                head += '\n--- OCR alternativo ---\n' + HEADER
            self.assertEqual(recover_danfe_issuer_spelling(result(raw_text=head))['issuer_name'], BAD)

    def test_valid_name_and_mismatched_identity_are_protected(self):
        cases = [{'issuer_name':'Empresa Correta Ltda'},{'issuer_document':'59154237000170'},
                 {'number':'6382'},{'source':'XML'},{'warnings':['Mais de uma chave fiscal encontrada']}]
        for fields in cases:
            data = result(**fields)
            before = data['issuer_name']
            self.assertEqual(recover_danfe_issuer_spelling(data)['issuer_name'], before)

    def test_no_external_ai_call_when_existing_ocr_is_sufficient(self):
        upload = io.BytesIO(b'example'); upload.name = 'nota.jpeg'
        with patch.object(reader, '_READ_BEFORE_OLLAMA', return_value=result()), \
             patch.dict(os.environ, {'INVOICE_OLLAMA_ENABLED':'1','INVOICE_OLLAMA_TEXT_FIRST':'1'}), \
             patch.object(ai, '_request') as ask:
            data = reader.read_invoice(upload)
        self.assertEqual(data['issuer_name'], GOOD)
        ask.assert_not_called()

    def test_ia_continua_sendo_chamada_se_grafia_nao_puder_ser_recuperada(self):
        upload = io.BytesIO(b'example'); upload.name = 'nota.jpeg'
        raw = RAW.replace('10.599.285/0001-82','')
        with patch.object(reader, '_READ_BEFORE_OLLAMA', return_value=result(raw_text=raw)), \
             patch.dict(os.environ, {'INVOICE_OLLAMA_ENABLED':'1','INVOICE_OLLAMA_TEXT_FIRST':'1'}), \
             patch.object(ai, '_ask_text', return_value={}) as ask:
            data = reader.read_invoice(upload)
        self.assertEqual(data['issuer_name'], BAD)
        ask.assert_called_once()
