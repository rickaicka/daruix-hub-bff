import io
import os
import unittest
from unittest.mock import patch
from memorando_remessas.services import nota_fiscal_runtime as rt, nota_fiscal_reader as reader, nota_fiscal_ollama as ai
from memorando_remessas.services.nota_fiscal_fornecedor import clean_warnings, enrich_supplier


def upload(data=b'abc'):
    f=io.BytesIO(data); f.name='nota.jpg'; return f


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        rt._cache.clear()
        self.env=patch.dict(os.environ, {'INVOICE_FAST_MODE':'1','INVOICE_CACHE_SECONDS':'300','INVOICE_OLLAMA_ENABLED':'1'})
        self.env.start(); self.addCleanup(self.env.stop)

    def test_cache_scoped_to_user_and_bytes(self):
        a=rt.cache_key(upload(),1); b=rt.cache_key(upload(),2)
        rt.cache_put(a,{'number':'123'})
        self.assertIsNone(rt.cache_get(b)); self.assertIsNone(rt.cache_get(rt.cache_key(upload(b'xyz'),1)))
        v=rt.cache_get(a); v['number']='456'; self.assertEqual(rt.cache_get(a)['number'],'123')

    def test_cache_disabled(self):
        with patch.dict(os.environ, {'INVOICE_CACHE_SECONDS':'0'}):
            self.assertIsNone(rt.cache_key(upload(),1))

    def test_budget_exhausted_no_ocr_call(self):
        with rt.ocr_budget() as state, patch('pytesseract.image_to_string') as call:
            state['end']=0
            self.assertEqual(rt.ocr(None),''); call.assert_not_called(); self.assertTrue(state['limited'])

    def test_timeout_preserves_partial_flow(self):
        with rt.ocr_budget() as state, patch('pytesseract.image_to_string',side_effect=RuntimeError('Tesseract process timeout')) as call:
            self.assertEqual(rt.ocr(None,timeout=99),''); self.assertTrue(state['limited']); self.assertLessEqual(call.call_args.kwargs['timeout'],10)

    def test_registry_before_ai_avoids_call_and_cache_rechecks(self):
        base={'source':'OCR','number':'123','issue_date':'2026-10-28','issuer_document':'96221486000400','total_value':'650.00'}
        def enrich(result): result['issuer_name']='Fornecedor cadastrado'
        with patch.object(reader,'_READ_BEFORE_OLLAMA',return_value=base.copy()) as conventional, patch.object(ai,'_ask') as ask:
            result=reader.read_invoice(upload(),enrich=enrich,cache_scope=1)
            self.assertEqual(result['issuer_name'],'Fornecedor cadastrado')
            reader.read_invoice(upload(),enrich=enrich,cache_scope=1)
            conventional.assert_called_once(); ask.assert_not_called()

    def test_successful_ai_response_reused(self):
        with patch.object(ai,'_image_payload',return_value='abc'), patch.object(ai,'_ask',return_value={'number':'123'}) as ask:
            self.assertEqual(ai.complement_invoice(upload(),{},cache_key='a')['number'],'123')
            self.assertEqual(ai.complement_invoice(upload(),{},cache_key='a')['number'],'123'); ask.assert_called_once()

    def test_unconfirmed_date_not_filled(self):
        result=ai.merge_suggestions({'raw_text':'VENCIMENTO 28/02/2026'}, {'issue_date':'2026-02-28'})
        self.assertIsNone(result.get('issue_date')); self.assertTrue(any('sem confirmação' in w for w in result['warnings']))

    def test_date_supported(self):
        self.assertEqual(ai.merge_suggestions({'raw_text':'DATA DE EMISSÃO: 28/10/2026'}, {'issue_date':'2026-10-28'})['issue_date'],'2026-10-28')

    def test_warn_only_pending_and_conflicts(self):
        data={'issuer_name':'Empresa Ltda','number':'123','warnings':['Não foi possível identificar locador; preencha manualmente.','Não foi possível identificar CPF/CNPJ do locador; preencha manualmente.','Número da fatura não confirmado em duas regiões; confira e digite manualmente.']}
        clean_warnings(data); self.assertEqual(len(data['warnings']),2); self.assertIn('CPF/CNPJ',data['warnings'][0]); self.assertIn('sem confirmação',data['warnings'][1])

    def test_unique_registry_name(self):
        data={'issuer_name':'Parafusos Rudge Ramos Ltda.'}; enrich_supplier(data,[('PARAFUSOS RUDGE RAMOS LTDA','Rudge Ramos','96.221.486/0004-00')]); self.assertEqual(data['issuer_document'],'96221486000400')
