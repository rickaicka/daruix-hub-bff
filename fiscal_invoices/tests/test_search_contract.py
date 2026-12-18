from decimal import Decimal
from unittest import TestCase

from ..contract import NF_FIELDS
from ..search_contract import validate_search


def sample():
    row = dict.fromkeys(NF_FIELDS)
    row.update(CODIGO=3, codreq=25017001, pc='PC25017', numnf='001072', fornecnf='Fornecedor Teste', valor='100.0000')
    return dict(items=[row], limit=50, scanned=1, next_after_id=None, read_only=True, oc_verified=False)


class SearchContractTests(TestCase):
    def test_filters_preserve_values(self):
        result = validate_search(sample(), pc='PC25017', oc_code=25017001, supplier='teste',
                                 invoice_number='001', amount=Decimal('100'))
        self.assertEqual(result['items'][0]['numnf'], '001072')
        self.assertEqual(result['items'][0]['valor'], '100.0000')

    def test_reject_wrong_filter(self):
        for args in ({'pc': 'PC00000'}, {'oc_code': 1}, {'amount': Decimal('50')},
                     {'supplier': 'outro'}, {'invoice_number': '999'}, {'after_id': 3}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                validate_search(sample(), **args)

    def test_empty_window_and_bad_cursor(self):
        page = dict(sample(), items=[], scanned=2000, next_after_id=10000)
        self.assertEqual(validate_search(page, after_id=5)['next_after_id'], 10000)
        for update in ({'next_after_id': 5}, {'scanned': 2001}, {'read_only': False}, {'oc_verified': True}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                validate_search(dict(page, **update), after_id=5)
