from copy import deepcopy
from unittest import TestCase

from ..contract import NF_FIELDS, OC_FIELDS, validate_page


def example_page():
    order = dict.fromkeys(OC_FIELDS)
    order.update(codigo=25017001, pc='PC25017', vconf='10600.0000', pgCli=True,
                 pgDaruix=False, pgOpcional=False)
    item = dict.fromkeys(NF_FIELDS)
    item.update(CODIGO=70649, codreq=25017001, pc='PC25017', numnf='001072',
                valor='3800.0000', nfTipoLancamento=0, nfSituacao=0,
                status='Em Aberto', valorQuitado='0.0000')
    return {'purchase_order': order, 'items': [item], 'count': 1, 'limit': 100,
            'next_after_id': None, 'read_only': True}


class FiscalContractTests(TestCase):
    def validate(self, payload, **kwargs):
        return validate_page(payload, **{'pc': 'PC25017', 'oc_code': 25017001,
                                       'after_id': None, 'limit': 100, **kwargs})

    def test_preserves_raw_values_and_filters_extra_fields(self):
        payload = example_page()
        payload['items'][0]['unexpected'] = 'private'
        result = self.validate(payload)
        self.assertEqual(result['items'][0]['numnf'], '001072')
        self.assertEqual(result['items'][0]['valor'], '3800.0000')
        self.assertIsNone(result['items'][0]['nfValorBruto'])
        self.assertNotIn('unexpected', result['items'][0])
        self.assertTrue(result['purchase_order']['pgCli'])

    def test_rejects_invalid_reference_or_contract(self):
        for path, value in [('pc', 'PC25018'), ('codreq', 25017002), ('CODIGO', True),
                            ('valor', 3800.0), ('valor', 'NaN'), ('autpg', 'false'),
                            ('nfAliquotaCalculada', float('inf'))]:
            with self.subTest(field=path, value=value):
                payload = example_page()
                payload['items'][0][path] = value
                with self.assertRaises(ValueError):
                    self.validate(payload)

    def test_rejects_wrong_order(self):
        payload = example_page()
        payload['purchase_order']['codigo'] = 25017002
        with self.assertRaises(ValueError):
            self.validate(payload)

    def test_rejects_missing_field(self):
        payload = example_page()
        del payload['items'][0]['nfTipoLancamento']
        with self.assertRaises(ValueError):
            self.validate(payload)

    def test_rejects_non_read_only(self):
        payload = example_page()
        payload['read_only'] = False
        with self.assertRaises(ValueError):
            self.validate(payload)

    def test_cursor_and_order(self):
        payload = example_page()
        payload.update(limit=1, count=2, next_after_id=70649)
        self.assertEqual(self.validate(payload, limit=1)['next_after_id'], 70649)
        with self.assertRaises(ValueError):
            self.validate(payload, limit=1, after_id=70649)
        payload['next_after_id'] = 70650
        with self.assertRaises(ValueError):
            self.validate(payload, limit=1)

    def test_rejects_duplicate_identifier(self):
        payload = example_page()
        payload['items'].append(deepcopy(payload['items'][0]))
        payload['count'] = 2
        with self.assertRaises(ValueError):
            self.validate(payload)

    def test_empty_page(self):
        payload = example_page()
        payload.update(items=[], count=0)
        self.assertEqual(self.validate(payload)['items'], [])
