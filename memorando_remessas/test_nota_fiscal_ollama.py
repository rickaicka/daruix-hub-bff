import io
import os
import unittest
from unittest.mock import patch
from memorando_remessas.services import nota_fiscal_ollama as ai

KEY = '35261296221486000400550030000102811794370261'

def upload(name='nota.jpg'):
    f = io.BytesIO(b'example')
    f.name = name
    return f

class OllamaTests(unittest.TestCase):
    def test_disabled_default(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(ai, '_ask') as ask:
            r = {'source': 'OCR'}
            self.assertIs(ai.complement_invoice(upload(), r), r)
            ask.assert_not_called()

    def test_xml_skips(self):
        with patch.object(ai, 'enabled', return_value=True), patch.object(ai, '_ask') as ask:
            ai.complement_invoice(upload('nota.xml'), {'source': 'XML'})
            ask.assert_not_called()

    def test_complete_skips(self):
        with patch.object(ai, 'enabled', return_value=True), patch.object(ai, '_ask') as ask:
            ai.complement_invoice(upload(), dict.fromkeys(ai.REQUIRED, 'x'))
            ask.assert_not_called()

    def test_fills_missing(self):
        r = ai.merge_suggestions({'total_value': '650.00', 'raw_text': 'DATA DE EMISSÃO: 28/10/2026'}, {'number': '132534', 'issue_date': '2026-10-28', 'issuer_name': 'CPL Locação', 'total_value': '650.00'})
        self.assertEqual(r['number'], '132534')
        self.assertEqual(r['issue_date'], '2026-10-28')
        self.assertIn('IA local', r['warnings'][-1])

    def test_no_overwrite(self):
        r = ai.merge_suggestions({'total_value': '650.00'}, {'total_value': '651.00'})
        self.assertEqual(r['total_value'], '650.00')
        self.assertTrue(any('divergência' in w for w in r['warnings']))

    def test_key_date(self):
        r = ai.merge_suggestions({'access_key': KEY, 'number': '10281', 'issuer_document': '96221486000400'}, {'issue_date': '2026-11-07', 'number': '10281'})
        self.assertNotIn('issue_date', r)

    def test_key_fields_preserved(self):
        r = ai.merge_suggestions({'access_key': KEY, 'number': '10281', 'series': '3'}, {'number': '10281', 'series': '4', 'issuer_name': 'Parafusos Rudge Ramos Ltda.'})
        self.assertEqual(r['series'], '3')
        self.assertEqual(r['issuer_name'], 'Parafusos Rudge Ramos Ltda.')

    def test_different_identity_rejects_all(self):
        r = ai.merge_suggestions({'number': '10281'}, {'number': '10282', 'issuer_name': 'Outro fornecedor'})
        self.assertNotIn('issuer_name', r)

    def test_invalid_fields(self):
        r = ai.merge_suggestions({}, {'issuer_document': '00000000000000', 'issue_date': '2026-02-30', 'total_value': '33441', 'number': 'não informado'})
        self.assertFalse(any(k in r for k in ai.FIELDS))

    def test_document_validation(self):
        self.assertEqual(ai._normalize('issuer_document', '96.221.486/0004-00'), '96221486000400')

    def test_model_key_never_accepted(self):
        self.assertNotIn('access_key', ai.merge_suggestions({}, {'access_key': KEY}))

    def test_service_failure_preserves(self):
        with patch.object(ai, 'enabled', return_value=True), patch.object(ai, '_image_payload', return_value='abc'), patch.object(ai, '_ask', side_effect=TimeoutError):
            r = ai.complement_invoice(upload(), {'total_value': '650.00'})
        self.assertEqual(r['total_value'], '650.00')
        self.assertIn('indisponível', r['warnings'][-1])

    def test_fallback_success(self):
        with patch.object(ai, 'enabled', return_value=True), patch.object(ai, '_image_payload', return_value='abc'), patch.object(ai, '_ask', return_value={'number': '132534'}) as ask:
            r = ai.complement_invoice(upload(), {'total_value': '650.00'})
        ask.assert_called_once_with('abc')
        self.assertEqual(r['number'], '132534')

    def test_external_endpoint_rejected(self):
        with patch.dict(os.environ, {'INVOICE_OLLAMA_URL': 'https://example.com'}), patch.object(ai.ollama, 'build_opener') as opener:
            with self.assertRaises(ValueError):
                ai._ask('abc')
            opener.assert_not_called()

    def test_multi_page_skip(self):
        with patch.object(ai, 'enabled', return_value=True), patch.object(ai, '_image_payload', return_value=None), patch.object(ai, '_ask') as ask:
            ai.complement_invoice(upload('nota.pdf'), {})
            ask.assert_not_called()

    def test_multiple_keys_skip(self):
        with patch.object(ai, 'enabled', return_value=True), patch.object(ai, '_ask') as ask:
            ai.complement_invoice(upload(), {'warnings': ['Mais de uma chave fiscal encontrada']})
            ask.assert_not_called()

    def test_remote_transport_settings_and_text_without_image(self):
        with patch.dict(os.environ, {'INVOICE_OLLAMA_URL':'http://100.91.222.100:11434', 'INVOICE_OLLAMA_MODEL':'qwen3-vl:2b-instruct', 'INVOICE_OLLAMA_THREADS':'3', 'INVOICE_OLLAMA_CONTEXT':'6144', 'INVOICE_OLLAMA_TEXT_TIMEOUT':'30'}), patch.object(ai.ollama, 'chat_json', return_value={}) as chat:
            ai._ask_text('Texto de uma nota')
            args = chat.call_args.kwargs
            self.assertEqual(args['endpoint'], 'http://100.91.222.100:11434')
            self.assertEqual(args['model'], 'qwen3-vl:2b-instruct')
            self.assertEqual(args['options']['num_thread'], 3)
            self.assertEqual(args['options']['num_ctx'], 6144)
            self.assertEqual(args['timeout'], 30)
            self.assertNotIn('images', args['messages'][0])

    def test_private_endpoint_request(self):
        import json
        response = io.BytesIO(json.dumps({'done':True, 'message':{'content':'{"number":"123"}'}}).encode())
        with patch.dict(os.environ, {'INVOICE_OLLAMA_URL':'http://100.91.222.100:11434'}), patch.object(ai.ollama, 'build_opener') as opener:
            opener.return_value.open.return_value = response
            self.assertEqual(ai._ask('abc'), {'number':'123'})
            req = opener.return_value.open.call_args.args[0]
            self.assertEqual(req.full_url, 'http://100.91.222.100:11434/api/chat')
            self.assertEqual(json.loads(req.data)['messages'][0]['images'], ['abc'])

    def test_text_complete_skips_vision(self):
        raw = 'DOCUMENTO FISCAL DE SERVIÇO\nEMITENTE: Empresa Ltda\nCNPJ: 96.221.486/0004-00\nNÚMERO: 123\nVALOR TOTAL: R$ 650,00'
        result = {'raw_text':raw, 'issuer_name':'Empresa Ltda', 'issuer_document':'96221486000400', 'issue_date':'2026-10-28', 'total_value':'650.00'}
        with patch.dict(os.environ, {'INVOICE_OLLAMA_TEXT_FIRST':'1','INVOICE_OLLAMA_VISION_ENABLED':'1'}), patch.object(ai,'enabled',return_value=True), patch.object(ai,'_ask_text',return_value={'number':'123'}), patch.object(ai,'_image_payload') as image:
            self.assertEqual(ai.complement_invoice(upload(),result)['number'],'123')
            image.assert_not_called()

    def test_text_invented_number_rejected_and_vision_disabled(self):
        result = {'raw_text':'DOCUMENTO FISCAL DE SERVIÇO\nEMITENTE: Empresa Ltda\nCNPJ: 96.221.486/0004-00\nNÚMERO: 123\nVALOR TOTAL: R$ 650,00'}
        with patch.dict(os.environ, {'INVOICE_OLLAMA_TEXT_FIRST':'1','INVOICE_OLLAMA_VISION_ENABLED':'0'}), patch.object(ai,'enabled',return_value=True), patch.object(ai,'_ask_text',return_value={'number':'999999'}), patch.object(ai,'_image_payload') as image:
            self.assertNotIn('number', ai.complement_invoice(upload(),result))
            image.assert_not_called()

    def test_text_timeout_no_second_request(self):
        with patch.dict(os.environ, {'INVOICE_OLLAMA_TEXT_FIRST':'1','INVOICE_OLLAMA_VISION_ENABLED':'1'}), patch.object(ai,'enabled',return_value=True), patch.object(ai,'_ask_text',side_effect=TimeoutError), patch.object(ai,'_ask') as ask:
            r = ai.complement_invoice(upload(),{'raw_text':'texto fiscal ' * 20, 'total_value':'650.00'})
            self.assertEqual(r['total_value'],'650.00')
            ask.assert_not_called()

    def test_text_multiple_pages_skipped(self):
        with patch.dict(os.environ, {'INVOICE_OLLAMA_TEXT_FIRST':'1'}), patch.object(ai,'enabled',return_value=True), patch.object(ai,'_single_page',return_value=False), patch.object(ai,'_ask_text') as ask:
            ai.complement_invoice(upload('nota.pdf'),{'raw_text':'texto fiscal ' * 20})
            ask.assert_not_called()

    def test_text_conflicting_identity_not_hidden_by_evidence_filter(self):
        result = {'raw_text':'NÚMERO: 123\nEMITENTE: Empresa Ltda', 'number':'123'}
        self.assertEqual(ai._text_evidence(result, {'number':'999', 'issuer_name':'Empresa Ltda'}), {})
        self.assertIn('divergente', result['warnings'][0])
