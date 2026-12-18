from datetime import date, timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command, CommandError
from django.test import TestCase
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from accounts.models import User, UserGroup
from ..holiday_calendar import CalendarLookup, sync_year
from ..holiday_provider import HolidayProviderError, parse_holidays
from ..models import PaymentCalendarDay, PaymentHolidayYear
from ..fiscal_payments import validate_dates, preview_schedule
from .test_holiday_provider import payload_for
from decimal import Decimal


class HolidayCalendarTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        group = UserGroup.objects.create(name='ADMINISTRADOR', user_type='COLABORADOR')
        cls.actor = User.objects.create_user(username='holiday_admin', email='holiday@example.invalid',
                                             name='Holiday admin', group=group, password='test-only-123')

    def seed(self, year=2027, age=0):
        return PaymentHolidayYear.objects.create(year=year, holidays=parse_holidays(year, payload_for(year)),
                                                 synced_at=timezone.now()-timedelta(days=age))

    @patch('payment_orders.holiday_calendar.fetch_holidays')
    def test_sync_and_recent_cache(self, fetch):
        fetch.return_value = parse_holidays(2027, payload_for(2027))
        row, updated = sync_year(2027)
        self.assertTrue(updated)
        self.assertIn('2027-11-20', row.holidays)
        self.assertFalse(sync_year(2027)[1])
        fetch.assert_called_once_with(2027)

    @patch('payment_orders.holiday_calendar.fetch_holidays', side_effect=HolidayProviderError('offline'))
    def test_failure_preserves_cache(self, fetch):
        old = self.seed(age=8)
        with self.assertRaises(HolidayProviderError):
            sync_year(2027)
        old.refresh_from_db()
        self.assertIn('2027-11-20', old.holidays)
        self.assertTrue(CalendarLookup().business_day(date(2027, 1, 4)))
        self.assertFalse(CalendarLookup().business_day(date(2027, 1, 1)))
        self.assertEqual(PaymentHolidayYear.objects.count(), 1)

    def test_manual_closure_and_no_reopening(self):
        self.seed()
        for day, flag in ((date(2027, 1, 4), False), (date(2027, 1, 1), True)):
            PaymentCalendarDay.objects.create(date=day, is_business_day=flag, confirmed_by=self.actor)
        lookup = CalendarLookup()
        self.assertFalse(lookup.business_day(date(2027, 1, 4)))
        self.assertFalse(lookup.business_day(date(2027, 1, 1)))
        self.assertFalse(lookup.business_day(date(2027, 1, 2)))
        self.assertTrue(lookup.business_day(date(2027, 1, 5)))

    def test_missing_or_stale_cache_fails_closed(self):
        self.assertIsNone(CalendarLookup().business_day(date(2027, 1, 4)))
        self.seed(age=31)
        self.assertIsNone(CalendarLookup().business_day(date(2027, 1, 4)))
        self.assertFalse(CalendarLookup().business_day(date(2027, 1, 1)))
        PaymentCalendarDay.objects.create(date=date(2027, 1, 4), is_business_day=True, confirmed_by=self.actor)
        self.assertTrue(CalendarLookup().business_day(date(2027, 1, 4)))

    def test_preview_and_financial_validation_share_calendar(self):
        self.seed()
        with patch('payment_orders.fiscal_payments.timezone.localdate', return_value=date(2026, 12, 15)):
            rows = preview_schedule({'start': date(2027, 2, 8), 'count': 1, 'mode': 'MONTHLY',
                                     'amount': Decimal('10.00'), 'amount_mode': 'TOTAL'})
            self.assertEqual(rows['items'][0]['due_date'], '2027-02-10')
            validate_dates([date(2027, 2, 10)])
            with self.assertRaises(ValidationError):
                validate_dates([date(2027, 2, 8)])

    @patch('payment_orders.management.commands.sync_payment_holidays.sync_year')
    def test_command_current_and_next_two_years(self, sync):
        from types import SimpleNamespace
        sync.return_value = (SimpleNamespace(holidays={}, synced_at=timezone.now()), True)
        with patch('payment_orders.management.commands.sync_payment_holidays.timezone.localdate',
                   return_value=date(2026, 12, 15)):
            call_command('sync_payment_holidays', stdout=StringIO())
        self.assertEqual([c.args[0] for c in sync.call_args_list], [2026, 2027, 2028])

    @patch('payment_orders.management.commands.sync_payment_holidays.sync_year')
    def test_command_failure_keeps_processing_other_years(self, sync):
        from types import SimpleNamespace
        sync.side_effect = [HolidayProviderError('offline'), (SimpleNamespace(holidays={}, synced_at=timezone.now()), True)]
        with self.assertRaises(CommandError):
            call_command('sync_payment_holidays', year=[2027, 2028], stdout=StringIO(), stderr=StringIO())
        self.assertEqual(sync.call_count, 2)
