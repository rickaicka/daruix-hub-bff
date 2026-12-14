"""Regressão do reconhecimento de número/data, sem banco de dados."""
import io
import unittest
from unittest.mock import patch

from memorando_remessas.services import nota_fiscal_reader as reader


class NotaFiscalMetadadosTest(unittest.TestCase):
    def test_numero_e_data_em_linhas_separadas(self):
        text = 'Número da Nota Fiscal\n209\nData de Emissão\n09/12/2026'
        self.assertEqual(reader._fiscal_metadata(text), {'number': '209', 'issue_date': '2026-12-09'})

    def test_colunas_competencia_e_emissao(self):
        text = ('Número da NFS-e    Competência da NFS-e    Data e Hora da emissão da NFS-e\n'
                '247                01/12/2026             09/12/2026 09:15')
        self.assertEqual(reader._fiscal_metadata(text), {'number': '247', 'issue_date': '2026-12-09'})

    def test_danfe_numero_com_pontos(self):
        text = 'DANFE\nNº 000.000.247\nDATA DA EMISSÃO\n09/12/2026'
        self.assertEqual(reader._fiscal_metadata(text), {'number': '000000247', 'issue_date': '2026-12-09'})

    def test_data_hora_e_numero_serie(self):
        self.assertEqual(reader._fiscal_metadata('Data/Hora de Emissão: 9/12/2026\nNúmero / Série 3737/U'),
                         {'number': '3737', 'issue_date': '2026-12-09'})

    def test_nao_usa_dps_competencia_vencimento(self):
        text = 'Número da DPS: 99\nData de emissão da DPS: 01/12/2026\nCompetência: 01/12/2026\nVencimento: 20/12/2026'
        self.assertEqual(reader._fiscal_metadata(text), {'number': '', 'issue_date': None})

    def test_data_invalida(self):
        self.assertIsNone(reader._fiscal_metadata('Data de emissão: 31/02/2026')['issue_date'])

    def test_datas_conflitantes(self):
        self.assertIsNone(reader._fiscal_metadata('Data de emissão: 09/12/2026\nData de emissão: 10/12/2026')['issue_date'])

    def test_numero_nao_usa_data_ou_nome_arquivo(self):
        upload = io.BytesIO(); upload.name = 'NF 209 - DARUIX.pdf'
        with patch.object(reader, '_read_pdf', return_value={'number': '', 'raw_text': 'Data de emissão: 09/12/2026', 'warnings': []}):
            result = reader.read_invoice(upload)
        self.assertEqual(result['number'], '')
        self.assertEqual(result['issue_date'], '2026-12-09')

    def test_data_ocr_nao_sobrescrita(self):
        upload = io.BytesIO(); upload.name = 'nota.jpeg'
        with patch.object(reader, '_read_image', return_value={'number': '209', 'issue_date': '2026-12-09', 'raw_text': '', 'warnings': []}):
            result = reader.read_invoice(upload)
        self.assertEqual(result['issue_date'], '2026-12-09')

    def test_xml_preserva_data_e_numero(self):
        upload = io.BytesIO(b'<NFe xmlns="http://www.portalfiscal.inf.br/nfe"><infNFe><ide><nNF>209</nNF><serie>1</serie><dhEmi>2026-12-09T10:00:00-03:00</dhEmi></ide><emit><xNome>TESTE</xNome><CNPJ>12345678000100</CNPJ></emit></infNFe></NFe>')
        upload.name = 'nota.xml'
        result = reader.read_invoice(upload)
        self.assertEqual(result['number'], '209')
        self.assertEqual(result['issue_date'], '2026-12-09')

    def test_recorte_ocr_recupera_numero_e_data(self):
        from PIL import Image
        image = Image.new('RGB', (800, 1000), 'white')
        result = {'number': '', 'issuer_name': 'TESTE', 'issue_date': None}
        with patch('pytesseract.image_to_string', return_value='Número da NFS-e\n209\nData/Hora de Emissão\n09/12/2026'):
            reader._recover_header_metadata(image, result)
        self.assertEqual(result['number'], '209')
        self.assertEqual(result['issue_date'], '2026-12-09')
        self.assertEqual(result['issuer_name'], 'TESTE')

    def test_pdf_tenta_modo_texto_alternativo(self):
        from unittest.mock import MagicMock
        upload = io.BytesIO(b'pdf'); upload.name = 'nota.pdf'
        page = MagicMock()
        page.extract_text.side_effect = ['Razão Social: TESTE LTDA\nCNPJ: 12.345.678/0001-00\nValor total da nota: 80,00',
                                         'Número da Nota Fiscal\n209\nData de Emissão\n09/12/2026']
        doc = MagicMock(); doc.is_encrypted = False; doc.pages = [page]
        with patch('pypdf.PdfReader', return_value=doc):
            result = reader.read_invoice(upload)
        self.assertEqual(result['number'], '209')
        self.assertEqual(result['issue_date'], '2026-12-09')
        self.assertEqual(result['total_value'], '80.00')
