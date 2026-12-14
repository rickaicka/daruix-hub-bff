import base64
import io
import json
import os
import unittest
from unittest.mock import patch
from PIL import Image
from memorando_remessas.services import nota_fiscal_avancada as adv

KEY = '35261296221486000400550030000102811794370261'


def photo(name='nota.jpg'):
    f = io.BytesIO()
    Image.new('RGB', (720, 1280), 'white').save(f, 'JPEG')
    f.size = f.tell()
    f.seek(0)
    f.name = name
    return f


class AdvancedInvoiceTests(unittest.TestCase):
    def test_disabled_by_default(self):
        with patch.dict(os.environ, {'INVOICE_OLLAMA_ENABLED':'1'}, clear=True), patch.object(adv.ai, '_request') as ask:
            with self.assertRaises(RuntimeError):
                adv.read_advanced(photo(), {})
            ask.assert_not_called()

    def test_only_pending_fields_visual_suggestions_not_mutation(self):
        current = {'total_value':'650.00','description':'Fatura de locação'}
        answer = {'number':'132534','issue_date':'2026-10-28','issuer_name':'CPL Locação de Máquinas e Equipamentos Ltda','issuer_document':'00000000000000','total_value':'900.00'}
        with patch.object(adv, 'available', return_value=True), patch.object(adv.ai, '_request', return_value=answer) as ask:
            out = adv.read_advanced(photo(), current)
        self.assertEqual(set(out['suggestions']), {'number','issue_date','issuer_name'})
        self.assertEqual(current, {'total_value':'650.00','description':'Fatura de locação'})
        self.assertIn('sem confirmação independente', out['warnings'][0])
        self.assertEqual(ask.call_count, 1)
        self.assertNotIn('total_value', ask.call_args.kwargs['schema']['properties'])
        self.assertNotIn('650.00', ask.call_args.args[0])
        self.assertTrue(ask.call_args.kwargs['image'])

    def test_known_identity_conflict_rejects_all(self):
        out, _ = adv._suggestions({'number':'123'}, {'number':'124','issue_date':'2026-10-28'}, ('issue_date',))
        self.assertEqual(out,{})

    def test_invalid_and_fragment_rejected(self):
        out, _ = adv._suggestions({}, {'issuer_name':'Equipamentos Ltda','issuer_document':'11111111111111','issue_date':'2026-02-30','total_value':'650'}, adv.FIELDS)
        self.assertEqual(out,{})

    def test_key_date_conflict(self):
        out, _ = adv._suggestions({'access_key':KEY}, {'issue_date':'2026-11-07'}, ('issue_date',))
        self.assertEqual(out,{})

    def test_key_number_conflict(self):
        out, _ = adv._suggestions({'access_key':KEY}, {'number':'132534','issuer_name':'CPL Locação'}, ('number','issuer_name'))
        self.assertEqual(out,{})

    def test_parse_current(self):
        self.assertEqual(adv.parse_current(json.dumps({'number':'132534','total_value':None}))['number'],'132534')
        for bad in ('[]','{','{"number":1}', '{"number":"'+ 'x'*256 +'"}'):
            with self.assertRaises(ValueError): adv.parse_current(bad)

    def test_crops_single_bounded_image(self):
        f = photo()
        with Image.open(io.BytesIO(base64.b64decode(adv._image(f, ('number','issue_date','issuer_name'), True)))) as im:
            self.assertLess(im.height,1280)
            self.assertLessEqual(max(im.size),1280)
        self.assertEqual(f.tell(),0)

    def test_pdf_not_sent(self):
        with patch.object(adv, 'available', return_value=True), patch.object(adv.ai, '_request') as ask:
            with self.assertRaises(ValueError): adv.read_advanced(photo('nota.pdf'), {})
            ask.assert_not_called()

    def test_complete_no_call(self):
        with patch.object(adv, 'available', return_value=True), patch.object(adv.ai, '_request') as ask:
            self.assertEqual(adv.read_advanced(photo(), dict.fromkeys(adv.FIELDS,'ok'))['suggestions'],{})
            ask.assert_not_called()

    def test_timeout_preserves_current(self):
        current={'total_value':'650.00'}
        with patch.object(adv, 'available', return_value=True), patch.object(adv.ai, '_request', side_effect=TimeoutError):
            with self.assertRaisesRegex(RuntimeError,'preservados'): adv.read_advanced(photo(), current)
        self.assertEqual(current,{'total_value':'650.00'})

    def test_busy(self):
        with adv._single_request():
            with self.assertRaises(adv.AdvancedBusy):
                with adv._single_request(): pass

    def test_registry_completes_without_overwrite(self):
        current={'total_value':'650.00'}
        def enrich(d):
            d['issuer_document']='59154237000170'; d['issuer_name']='NOME CADASTRAL'; d['total_value']='1.00'
        with patch.object(adv,'available',return_value=True), patch.object(adv.ai,'_request',return_value={'issuer_name':'Empresa Exemplo Ltda'}):
            out=adv.read_advanced(photo(),current,enrich=enrich)
        self.assertEqual(out['suggestions'],{'issuer_name':'Empresa Exemplo Ltda','issuer_document':'59154237000170'})
        self.assertEqual(current['total_value'],'650.00')
