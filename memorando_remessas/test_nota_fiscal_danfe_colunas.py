import unittest
from memorando_remessas.services.nota_fiscal_foto import printed_keys, _danfe_total_values
from memorando_remessas.services.nota_fiscal_reader import _fiscal_metadata
from memorando_remessas.services.nota_fiscal_codigo import fiscal_key_fields


class DanfeColunasTest(unittest.TestCase):
    def test_chave_rotulo_ocr(self):
        key = '35261210599285000182550010000063811611595946'
        text = 'Nro. 6381 | Chave de Acosso\n3526 1210 5992 8500 0182 5500 1000 0063 8116 1159 5946'
        self.assertEqual(printed_keys(text), {key})
        self.assertEqual(fiscal_key_fields(key)['number'], '6381')
        self.assertFalse(printed_keys(text[:-1] + '7'))

    def test_total_colunas(self):
        self.assertEqual(_danfe_total_values('Outras Desp. Valor Total IPI Valor Total da Nota\n0,00 0,00) 3.558,00'), {'3558.00'})
        self.assertFalse(_danfe_total_values('Valor Total IPI Valor Total da Nota\n0,00'))

    def test_emissao_colunas(self):
        text = ('DANFE\n| Razão Social == CNPJCPI Data de Emissão.\n'
                '| CLIENTE LTDA 10.250.585/0035-09 15/12/2026\n'
                'Dt. Saida/Entrada\n16/12/2026\nVencimento\n12/01/2027')
        self.assertEqual(_fiscal_metadata(text)['issue_date'], '2026-12-15')
        self.assertIsNone(_fiscal_metadata(text.replace('Data de Emissão', 'Vencimento'))['issue_date'])
