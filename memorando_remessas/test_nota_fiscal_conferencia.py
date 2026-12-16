import unittest
from memorando_remessas.services.nota_fiscal_fornecedor import enrich_supplier
from memorando_remessas.services.nota_fiscal_ollama import merge_suggestions, complement_invoice
from unittest.mock import patch
from memorando_remessas.services import nota_fiscal_ollama as ai
import io

class InvoiceReviewTests(unittest.TestCase):
    def test_unique_name_match(self):
        data = {'issuer_name':'Parafusos Rudge Ramos Ltda.'}
        enrich_supplier(data, [('PARAFUSOS RUDGE RAMOS LTDA', 'Rudge Ramos', '96.221.486/0004-00')])
        self.assertEqual(data['issuer_document'], '96221486000400')
        self.assertEqual(data['trade_name'], 'Rudge Ramos')

    def test_ambiguous_name(self):
        data = {'issuer_name':'Empresa Ltda'}
        enrich_supplier(data, [('Empresa Ltda', '', '96.221.486/0004-00'), ('Empresa Ltda.', '', '55.944.482/0001-20')])
        self.assertNotIn('issuer_document', data)

    def test_invalid_document(self):
        data = {'issuer_name':'Empresa Ltda'}
        enrich_supplier(data, [('Empresa Ltda', '', '00000000000000')])
        self.assertNotIn('issuer_document', data)

    def test_wrong_ai_value(self):
        data = {'description':'Fatura de locação', 'raw_text':'VALOR POR EXTENSO ( SEISCENTOS E CINQUENTA REAIS )'}
        merge_suggestions(data, {'total_value':'63812.00'})
        self.assertNotIn('total_value', data)

    def test_corroborated_ai_value(self):
        data = {'description':'Fatura de locação', 'raw_text':'VALOR POR EXT\nENSO ( SEISCENTOS E CINQUENTA REAIS )'}
        merge_suggestions(data, {'total_value':'650.00'})
        self.assertEqual(data['total_value'], '650.00')

    def test_no_evidence(self):
        data = {'raw_text':'Contrato 63812'}
        merge_suggestions(data, {'total_value':'63812.00'})
        self.assertNotIn('total_value', data)

    def test_labeled_amount(self):
        data = {'raw_text':'VALOR TOTAL DA NOTA: R$ 334,41'}
        merge_suggestions(data, {'total_value':'334.41'})
        self.assertEqual(data['total_value'], '334.41')

    def test_conflicting_conventional_rental_amount(self):
        data = {'description':'Fatura de locação', 'raw_text':'VALOR POR EXTENSO ( SEISCENTOS E CINQUENTA REAIS )', 'total_value':'63812.00'}
        upload = io.BytesIO(); upload.name = 'foto.jpg'
        with patch.object(ai, 'enabled', return_value=True), patch.object(ai, '_image_payload', return_value='abc'), patch.object(ai, '_ask', return_value={'total_value':'63812.00'}):
            complement_invoice(upload, data)
        self.assertIsNone(data['total_value'])

    def test_keep_conventional_amount(self):
        data = {'total_value':'650.00'}
        merge_suggestions(data, {'total_value':'63812.00'})
        self.assertEqual(data['total_value'], '650.00')
