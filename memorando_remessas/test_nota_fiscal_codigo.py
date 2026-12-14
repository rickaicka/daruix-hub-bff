"""Independent tests for fiscal keys, not verification of fiscal status."""
import unittest
from memorando_remessas.services import nota_fiscal_codigo as codes
from memorando_remessas.services import nota_fiscal_reader as reader


def with_dv(body):
    remainder = sum(int(d) * (2 + i % 8) for i, d in enumerate(reversed(body))) % 11
    return body + str(0 if remainder < 2 else 11 - remainder)


# Synthetic values, not the fiscal keys of uploaded documents.
NFS = with_dv('3550308' + '2' + '2' + '12345678000100' + '0000000000042' + '2612' + '123456789')
NFE = with_dv('35' + '2612' + '12345678000100' + '55' + '001' + '000000042' + '1' + '12345678')


class FiscalCodeTests(unittest.TestCase):
    def test_national_url(self):
        self.assertEqual(codes.key_from_payload('https://www.nfse.gov.br/ConsultaPublica?tpc=1&chave=' + NFS), NFS)
        fields = codes.fiscal_key_fields(NFS)
        self.assertEqual(fields['number'], '42')
        self.assertEqual(fields['issuer_document'], '12345678000100')
        self.assertEqual(fields['year_month'], '2026-12')
        self.assertEqual(fields['series'], '')

    def test_nfe_barcode_payload(self):
        fields = codes.fiscal_key_fields(NFE)
        self.assertEqual(fields['number'], '42')
        self.assertEqual(fields['series'], '1')
        self.assertEqual(codes.key_from_payload(NFE), NFE)

    def test_invalid_digit_and_untrusted_url(self):
        self.assertIsNone(codes.fiscal_key_fields(NFS[:-1] + str((int(NFS[-1]) + 1) % 10)))
        self.assertIsNone(codes.key_from_payload('https://evil.example/ConsultaPublica?chave=' + NFS))

    def test_no_day_or_value_inferred(self):
        result = {'number': '', 'issue_date': None, 'total_value': None}
        codes.enrich_from_key(result, {NFS})
        self.assertEqual(result['number'], '42')
        self.assertIsNone(result['issue_date'])
        self.assertIsNone(result['total_value'])

    def test_inconsistent_date(self):
        result = {'issue_date': '2026-11-01'}
        codes.enrich_from_key(result, {NFS})
        self.assertIsNone(result['issue_date'])

    def test_multiple_keys_do_not_override(self):
        result = {'number': '123'}
        codes.enrich_from_key(result, {NFS, NFE})
        self.assertEqual(result['number'], '123')
        self.assertTrue(result['warnings'])

    def test_text_requires_label(self):
        self.assertEqual(codes.keys_from_text('CHAVE DE ACESSO DA NFS-e\n' + NFS), {NFS})
        self.assertEqual(codes.keys_from_text('OUTRO DOCUMENTO\n' + NFS), set())

    def test_danfse_columns_with_ocr_typo(self):
        text = ('DANFSe v2.0\nNUMERO DA NFS-e COMPETÊNCIA DA NFS-e DATA E HORA DA EMISSÃO DA NFS-s\n'
                '42 01/12/2026 03/12/2026 08:59:15\nNÚMERO DA DPS SÉRIE DA DPS\n43 70000')
        self.assertEqual(reader._national_table_fields(text), {'number': '42', 'issue_date': '2026-12-03', 'series': ''})

    def test_rental_written_amount(self):
        self.assertEqual(reader._rental_written_amount('VALOR POR EXTENSO ( SEISCENTOS E CINQUENTA REAIS )'), '650.00')
        self.assertIsNone(reader._rental_written_amount('VALOR POR EXTENSO ( SEISCENTOS E PALAVRA INCERTA REAIS )'))
