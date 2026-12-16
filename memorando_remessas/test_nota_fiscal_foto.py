import unittest
from unittest.mock import Mock
from memorando_remessas.services import nota_fiscal_foto as photo
# Chave sintética para não incluir documentos reais no pacote.
body = '35' + '2612' + '12345678000100' + '55' + '001' + '000000042' + '1' + '12345678'
remainder = sum(int(d) * (2 + i % 8) for i, d in enumerate(reversed(body))) % 11
NFE = body + str(0 if remainder < 2 else 11 - remainder)


class PhotoFiscalTests(unittest.TestCase):
    def test_printed_key_with_table_borders(self):
        spaced = ' '.join(NFE[i:i+4] for i in range(0,44,4))
        self.assertEqual(photo.printed_keys('| CHAVE DE ACESSO DA NE-E\n| '+spaced+' |'), {NFE})

    def test_bad_check_digit_and_unlabelled_key(self):
        bad = NFE[:-1] + str((int(NFE[-1])+1)%10)
        self.assertEqual(photo.printed_keys('CHAVE DE ACESSO\n'+bad), set())
        self.assertEqual(photo.printed_keys(NFE), set())

    def test_uses_complete_key_only(self):
        ocr = Mock(); ocr.region.side_effect = ['CHAVE DE ACESSO\n'+NFE[:-1], 'CHAVE DE ACESSO\n'+NFE]
        self.assertEqual(photo.recover_printed_keys(ocr,''),{NFE})

    def test_total_has_own_label(self):
        self.assertEqual(photo._danfe_total('VALOR TOTAL DOS PRODUTOS\n314,00\nVALOR TOTAL DA NOTA\n334.41'), '334.41')
        self.assertIsNone(photo._danfe_total('VALOR TOTAL DOS PRODUTOS\n314,00'))
        self.assertIsNone(photo._danfe_total('VALOR TOTAL DA NOTA\n33441'))

    def test_rental_partial_number_not_accepted(self):
        ocr = Mock(); ocr.region.side_effect=['', '', 'FATURA DE LOCAÇÃO\nNº 32534']
        result = {'number':'32534','total_value':'650.00','description':'Fatura de locação'}
        photo.confirm_rental_number(ocr,result)
        self.assertEqual(result['number'],'')
        self.assertEqual(result['total_value'],'650.00')

    def test_rental_agreement_in_separate_regions(self):
        ocr=Mock();ocr.region.side_effect=['FATURA DE LOCAÇÃO\nNÚMERO 123456 VALOR 10,00','', 'FATURA DE LOCAÇÃO\nNº 123456']
        result={'number':'','total_value':'10.00','description':'Fatura de locação'}
        photo.confirm_rental_number(ocr,result)
        self.assertEqual(result['number'],'123456')

    def test_rental_conflicting_numbers_not_completed(self):
        ocr=Mock();ocr.region.side_effect=['NÚMERO 123456 VALOR 10,00','', 'FATURA DE LOCAÇÃO\nNº 23456']
        result={'number':'23456','total_value':'10.00','description':'Fatura de locação'}
        photo.confirm_rental_number(ocr,result)
        self.assertEqual(result['number'],'')

    def test_rental_raw_separate_regions(self):
        ocr=Mock();ocr.region.return_value=''
        result={'number':'','total_value':'10.00','description':'Fatura de locação', 'raw_text':'FATURA DE LOCAÇÃO\nNÚMERO 123456 VALOR 10,00\nNÃO VALE COMO RECIBO\nFATURA DE LOCAÇÃO\nNº 123456'}
        photo.confirm_rental_number(ocr,result)
        self.assertEqual(result['number'],'123456')

    def test_issuer_on_row_with_matching_number_and_customer_block(self):
        raw = ('Empresa Exemplo Ltda N. 000000042 consulta de autenticidade\n'
               'MESTINATARDO/REMETENTE\nCliente Exemplo Ltda')
        self.assertEqual(photo._issuer_names(raw, '42'), {'Empresa Exemplo Ltda'})
        self.assertEqual(photo._issuer_names(raw, '43'), set())

    def test_total_digits_confirmed_by_labeled_crop(self):
        raw = ('VALOR DO FRETE VALOR DO SEGURO VALOR DO IP | wioRToTAL nANoTA |\n'
               '0,00 0.00 0,00 20,41 33441')
        self.assertEqual(photo._danfe_confirmed_total(raw, ['VALOR TOTAL DA NOTA\n33441']), ('334.41', True))
        self.assertEqual(photo._danfe_confirmed_total(raw, ['VALOR TOTAL DA NOTA\n13441']), (None, False))
        self.assertEqual(photo._danfe_confirmed_total(raw, ['VALOR TOTAL DOS PRODUTOS\n33441']), (None, False))
        self.assertEqual(photo._danfe_confirmed_total(raw, []), (None, False))

    def test_danfe_no_unlabelled_product_value(self):
        self.assertEqual(photo._danfe_confirmed_total('VALOR TOTAL DOS PRODUTOS\n33441', ['VALOR TOTAL DA NOTA\n33441']), (None, False))

    def test_danfe_raw_name_and_value_complement(self):
        ocr = Mock()
        ocr.region.return_value = 'VALOR TOTAL DA NOTA\n33441'
        result = {'raw_text': 'Empresa Exemplo Ltda N. 000000042 consulta\nREMETENTE\nCliente Ltda\nVALOR DO IPI | wioRToTAL nANoTA |\n0,00 20,41 33441', 'number': '42', 'issue_date': '2026-12-07', 'warnings': []}
        photo.supplement_danfe(ocr, result, photo.fiscal_key_fields(NFE))
        self.assertEqual(result['issuer_name'], 'Empresa Exemplo Ltda')
        self.assertEqual(result['total_value'], '334.41')
        self.assertTrue(any('separador decimal' in w for w in result['warnings']))
        self.assertEqual(result['issue_date'], '2026-12-07')

    def test_rental_name_from_receipt_is_only_suggestion(self):
        ocr = Mock(); ocr.region.return_value = ''
        result = {'number':'','total_value':'650.00','description':'Fatura de locação','issuer_name':'','raw_text':'NECEBNEMOS) DE Empresa de Locação Ltda. A PATUMA DE LOCAÇÃO DE BENS MÓVEIS'}
        photo.confirm_rental_number(ocr, result)
        self.assertEqual(result['issuer_name'], '')
        self.assertTrue(any('Empresa de Locação Ltda' in w for w in result['warnings']))

    def test_rental_wrapped_written_amount(self):
        from memorando_remessas.services.nota_fiscal_reader import _rental_written_amount
        self.assertEqual(_rental_written_amount('VALOR POR EXT\nENSO ( SEISCENTOS E CINQUENTA REAIS )'), '650.00')
        self.assertIsNone(_rental_written_amount('VALOR POR EXT\nENSO ( SEISCENTOS E CINQUENTA REAIS E DEZ CENTAVOS )'))

    def test_danfe_merged_row_uses_last_cell(self):
        self.assertEqual(photo._danfe_total('VALOR DO FRETE | VALOR DO IPI | VALOR TOTAL DA NOTA\n0,00 20,41 334,41'), '334.41')
        self.assertEqual(photo._danfe_confirmed_total('VALOR TOTAL DA NOTA\n334,41\nVALOR TOTAL DA NOTA\n134,41', ['VALOR TOTAL DA NOTA\n334,41']), (None, False))
