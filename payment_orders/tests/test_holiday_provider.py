from datetime import date
from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import patch, MagicMock

from ..holiday_provider import (HolidayProviderError, easter, required_dates,
                               parse_holidays, fetch_holidays)


def payload_for(year):
    return [{'date': d.isoformat(), 'name': 'Feriado nacional', 'type': 'national'}
            for d in sorted(required_dates(year))]


class HolidayProviderTests(TestCase):
    def test_2026_and_2027_movable_dates(self):
        for year, dates in [(2026, ['2026-02-16', '2026-02-17', '2026-04-03', '2026-06-04']),
                            (2027, ['2027-02-08', '2027-02-09', '2027-03-26', '2027-05-27'])]:
            calendar = parse_holidays(year, payload_for(year))
            for day in dates + [f'{year}-07-09', f'{year}-11-20']:
                self.assertIn(day, calendar)
            self.assertNotIn(f'{year}-12-24', calendar)
            self.assertNotIn(f'{year}-12-31', calendar)
        self.assertEqual(easter(2026), date(2026, 4, 5))

    def test_optional_day_does_not_become_closure(self):
        rows = payload_for(2026) + [{'date': '2026-02-18', 'name': 'Cinzas', 'type': 'optional'}]
        self.assertNotIn('2026-02-18', parse_holidays(2026, rows))

    def test_incomplete_wrong_year_duplicate_and_bad_response(self):
        rows = payload_for(2026)
        for invalid in ([], {}, rows[:-1], rows + rows[:1], rows + payload_for(2027)[:1],
                        rows + [{'date': '2026-06-31', 'name': 'x', 'type': 'national'}]):
            with self.subTest(invalid=invalid), self.assertRaises(HolidayProviderError):
                parse_holidays(2026, invalid)

    @patch('payment_orders.holiday_provider.urlopen')
    def test_http_contract(self, urlopen):
        response = MagicMock()
        response.status = 200
        response.read.return_value = json.dumps(payload_for(2027)).encode()
        urlopen.return_value.__enter__.return_value = response
        calendar = fetch_holidays(2027)
        self.assertIn('2027-11-20', calendar)
        self.assertEqual(urlopen.call_args.args[0].full_url,
                         'https://brasilapi.com.br/api/feriados/v1/2027')
        self.assertEqual(urlopen.call_args.kwargs['timeout'], 10)
        response.read.return_value = b'not json'
        with self.assertRaises(HolidayProviderError):
            fetch_holidays(2027)

    @patch('payment_orders.holiday_provider.urlopen', side_effect=TimeoutError)
    def test_timeout_is_controlled(self, urlopen):
        with self.assertRaises(HolidayProviderError):
            fetch_holidays(2027)
