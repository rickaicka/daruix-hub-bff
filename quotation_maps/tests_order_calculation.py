from decimal import Decimal
from unittest import TestCase
from .order_calculation import line_amounts, order_amounts

class OrderCalculationTests(TestCase):
    def test_legacy_example(self):
        line = line_amounts('1', '238500', 1, 12, '3.25')
        self.assertEqual(line['icms_value'], '28620.00')
        self.assertEqual(line['ipi_value'], '7751.25')
        self.assertEqual(order_amounts([line], {})[1], Decimal('246251.25'))

    def test_multiple_items_period_and_adjustments(self):
        lines = [line_amounts('2', '100', 3, 18, 5), line_amounts('1', '50', 1, 0, 10)]
        terms, total = order_amounts(lines, {'freight': '20', 'discount': '10', 'other': '3.50'})
        self.assertEqual(terms['subtotal'], '650.00')
        self.assertEqual(terms['icms'], '108.00')
        self.assertEqual(terms['ipi'], '35.00')
        self.assertEqual(total, Decimal('698.50'))

    def test_round_half_up(self):
        line = line_amounts('3', '1.005', 1, 0, 50)
        self.assertEqual(line['total'], '3.02')
        self.assertEqual(line['ipi_value'], '1.51')
        self.assertEqual(line_amounts('1', '525', 1, 0, '2.0125')['ipi_value'], '10.57')

    def test_old_header(self):
        line = line_amounts('1', '100')
        terms, total = order_amounts([line], {'ipi':'5','icms':'18'}, per_item=False)
        self.assertEqual(total, Decimal('105.00'))
        self.assertEqual(terms['icms'], '18.00')

    def test_invalid_rate_and_negative_total(self):
        for rate in (-1, 101, 'NaN'):
            with self.assertRaises(ValueError): line_amounts(1, 100, 1, rate)
        with self.assertRaises(ValueError): order_amounts([line_amounts(1, 100)], {'discount': '101'})

    def test_undeclared_rates_distinct_from_zero(self):
        missing = line_amounts('1', '100', 1, None, None)
        zero = line_amounts('1', '100', 1, 0, 0)
        self.assertIsNone(missing['ipi_rate'])
        self.assertEqual(zero['ipi_rate'], '0')
        self.assertEqual(missing['ipi_value'], zero['ipi_value'])
        self.assertEqual(order_amounts([missing], {})[1], Decimal('100.00'))
