import unittest
from memorando_remessas.services.nota_fiscal_foto import danfe_amount_evidence
from memorando_remessas.services.nota_fiscal_ollama import merge_suggestions
from memorando_remessas.services.nota_fiscal_fornecedor import enrich_supplier

KEY = '35261296221486000400550030000102811794370261'
BRAG_KEY = '35261259154237000170550010003142261844130481'
RUDGE = 'VALOR DO FRETE VALOR DO SEGURO pesconto OUTRAS DESPESAS ACESSÓRIAS. VALOR DO IP | wioRToTAL nANoTA |\n1,00 0.00 0,00 20,41 33441'
BRAG = 'VALOR TOTAL DOS PRODUTOS VALOR DO FRETE VALOR DO SEGURO DESCONTO OUTRAS DESPESAS ACESSÓRIAS | VALOR TOTAL DANOTA\n63.812,00 63 812,00'

class EvidenceTests(unittest.TestCase):
    def test_ai_and_ocr_missing_decimal(self):
        result=merge_suggestions({'access_key': KEY, 'raw_text': RUDGE}, {'total_value':'334.41'})
        self.assertEqual(result['total_value'],'334.41')
        self.assertTrue(any('separador decimal' in w for w in result['warnings']))

    def test_dropped_digit_cannot_be_guessed(self):
        raw=RUDGE.replace('33441','3441')
        self.assertNotIn('total_value',merge_suggestions({'access_key': KEY,'raw_text':raw},{'total_value':'334.41'}))

    def test_without_key_cents_not_accepted(self):
        self.assertNotIn('total_value',merge_suggestions({'raw_text':RUDGE},{'total_value':'334.41'}))

    def test_joined_heading_space_thousands(self):
        self.assertEqual(danfe_amount_evidence(BRAG),({'63812.00'},set()))
        self.assertEqual(merge_suggestions({'access_key':BRAG_KEY,'raw_text':BRAG},{'total_value':'63812.00'})['total_value'],'63812.00')

    def test_products_not_total(self):
        self.assertEqual(danfe_amount_evidence('VALOR TOTAL DOS PRODUTOS\n314,00'),(set(),set()))

    def test_ambiguous_single_value_in_table(self):
        self.assertEqual(danfe_amount_evidence('VALOR DO FRETE VALOR TOTAL DA NOTA\n314,00'),(set(),set()))

    def test_conflicting_readings_rejected(self):
        self.assertNotIn('total_value',merge_suggestions({'access_key':KEY,'raw_text':RUDGE+'\nVALOR TOTAL DA NOTA\n333,41'},{'total_value':'334.41'}))

    def test_duplicate_supplier_exact_identity(self):
        data={'issuer_document':'59154237000170','issuer_name':'COMERCIO DE FERRO E ACO LTDA'}
        enrich_supplier(data,[('BRAGANFER INDUSTRIA E COMERCIO DE FERRO E ACO LTDA','','59.154.237/0001-70'),('Braganfer Industria e Comercio de Ferro e Aco Ltda.','BRAGANFER','59154237000170')])
        self.assertTrue(data['issuer_name'].startswith('BRAGANFER'))
        self.assertEqual(data['trade_name'],'BRAGANFER')

    def test_distinct_names_still_ambiguous(self):
        data={'issuer_document':'59154237000170','issuer_name':'Parcial'}
        enrich_supplier(data,[('Empresa A','','59154237000170'),('Empresa B','','59154237000170')])
        self.assertEqual(data['issuer_name'],'Parcial')
        self.assertTrue(any('ambígua' in w for w in data['warnings']))

    def test_no_registry_match_warns_without_guessing(self):
        data={'issuer_name':'CPL Locação'}
        enrich_supplier(data,[])
        self.assertNotIn('issuer_document',data)
        self.assertTrue(any('nenhum registro' in w for w in data['warnings']))
