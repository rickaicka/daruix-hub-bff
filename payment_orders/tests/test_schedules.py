from datetime import date
from decimal import Decimal
from unittest import TestCase
from ..schedules import plan_schedule, ScheduleError


class ScheduleTests(TestCase):
    def plan(self, **changes):
        options = dict(start=date(2027, 1, 29), count=3, mode='MONTHLY', fixed_day=29,
                       amount=Decimal('100.00'), amount_mode='TOTAL', business_day=lambda day: True)
        options.update(changes)
        return plan_schedule(**options)

    def test_month_end_and_cent_remainder(self):
        plan = self.plan()
        self.assertEqual([row['nominal_date'] for row in plan], ['2027-01-29', '2027-02-28', '2027-03-29'])
        self.assertEqual([row['amount'] for row in plan], ['33.33', '33.33', '33.34'])
        self.assertEqual(plan[1]['due_date'], '2027-03-01')

    def test_interval_anchored_and_holiday(self):
        plan = self.plan(start=date(2027, 1, 4), mode='INTERVAL', fixed_day=None, interval_days=7,
                         business_day=lambda day: day != date(2027, 1, 11), amount_mode='REPEAT')
        self.assertEqual([row['due_date'] for row in plan], ['2027-01-04', '2027-01-12', '2027-01-18'])
        self.assertEqual([row['amount'] for row in plan], ['100.00'] * 3)

    def test_missing_calendar_fails(self):
        with self.assertRaisesRegex(ScheduleError, 'Calendário não confirmado'):
            self.plan(business_day=lambda day: None)

    def test_insufficient_total_fails(self):
        with self.assertRaises(ScheduleError):
            self.plan(amount=Decimal('0.02'))

    def test_inconsistent_monthly_anchor_fails(self):
        with self.assertRaises(ScheduleError):
            self.plan(fixed_day=31)
