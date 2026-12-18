from datetime import date
from unittest import TestCase

from ..extensions_contract import validate_historical, validate_rates
from .test_contract import example_page


def rate_page():
    return {'pc': 'PC25017', 'reference_date': '2026-12-15', 'work_found': True,
            'municipality': 'LINS', 'uf': 'SP', 'location_source': 'Cadastro Obra.cident/estent',
            'read_only': True,
            'iss': {'rate': '0.02', 'source': 'MUNICIPAL', 'rule_id': 1, 'effective_at': '2026-01-01T00:00:00'},
            'inss': {'rate': None, 'source': 'UNCONFIGURED', 'rule_id': None, 'effective_at': None}}


class ExtensionContractTests(TestCase):
    def historical(self, payload):
        return validate_historical(payload, pc='PC25017', oc_code=25017001, after_id=None, limit=100)

    def rates(self, payload):
        return validate_rates(payload, pc='PC25017', reference_date=date(2026, 12, 15))

    def test_historical_sources(self):
        for sources in [['CURRENT', 'HISTORY', 'BACKUP'], ['HISTORY', 'BACKUP'], ['BACKUP']]:
            payload = dict(example_page(), order_source=sources[0], order_sources=sources, conflicting_fields=[])
            self.assertEqual(self.historical(payload)['order_source'], sources[0])

    def test_historical_rejects_bad_sources(self):
        for sources in [[], ['BACKUP', 'HISTORY'], ['HISTORY', 'HISTORY'], ['UNKNOWN']]:
            payload = dict(example_page(), order_source='HISTORY', order_sources=sources, conflicting_fields=[])
            with self.assertRaises(ValueError):
                self.historical(payload)

    def test_rates_preserve_configured_and_null(self):
        result = self.rates(rate_page())
        self.assertEqual(result['iss']['rate'], '0.02')
        self.assertIsNone(result['inss']['rate'])
        payload = rate_page()
        payload['inss'].update(rate='0.11', source='WORK')
        self.assertEqual(self.rates(payload)['inss']['rate'], '0.11')

    def test_rates_reject_invalid_configuration(self):
        for key, value in [('rate', 'NaN'), ('rate', '2'), ('rate', '0'), ('rate', 0.02),
                           ('effective_at', '2027-01-01'), ('rule_id', True), ('source', 'WORK')]:
            payload = rate_page()
            payload['iss'][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.rates(payload)

    def test_wrong_pc_date_or_untrusted_work(self):
        for key, value in [('pc', 'OTHER'), ('reference_date', '2025-01-01'), ('work_found', False), ('read_only', False)]:
            payload = rate_page()
            payload[key] = value
            with self.assertRaises(ValueError):
                self.rates(payload)
