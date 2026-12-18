"""Read persisted calendars inside payment transactions; never call HTTP there."""
from datetime import timedelta
from django.db import transaction
from django.utils import timezone

from .models import PaymentCalendarDay, PaymentHolidayYear
from .holiday_provider import fetch_holidays, validate_year, required_dates

REFRESH_INTERVAL = timedelta(days=7)
MAX_CACHE_AGE = timedelta(days=30)


def sync_year(year, *, force=False):
    validate_year(year)
    started = timezone.now()
    previous = PaymentHolidayYear.objects.filter(pk=year).first()
    if (not force and previous and started - previous.synced_at < REFRESH_INTERVAL):
        return previous, False
    # Fetch before DB locks. Failed fetch never destroys a prior snapshot.
    holidays = fetch_holidays(year)
    with transaction.atomic():
        row, created = PaymentHolidayYear.objects.get_or_create(
            pk=year, defaults={'holidays': holidays, 'source': 'BRASILAPI', 'synced_at': started})
        if not created:
            row = PaymentHolidayYear.objects.select_for_update().get(pk=year)
            # A slower concurrent request must not replace a newer snapshot.
            if row.synced_at >= started:
                return row, False
            row.holidays = holidays
            row.source = 'BRASILAPI'
            row.synced_at = started
            row.save(update_fields=['holidays', 'source', 'synced_at'])
        return row, True


class CalendarLookup:
    def __init__(self, *, lock=False):
        self.lock = lock
        self.years = {}
        self.days = {}
        self.now = timezone.now()

    def business_day(self, day):
        if day.weekday() >= 5:
            return False
        if day.year not in self.years:
            qs = PaymentHolidayYear.objects
            if self.lock:
                qs = qs.select_for_update()
            self.years[day.year] = qs.filter(pk=day.year).first()
        row = self.years[day.year]
        if day not in self.days:
            qs = PaymentCalendarDay.objects
            if self.lock:
                qs = qs.select_for_update()
            self.days[day] = qs.filter(date=day).values_list('is_business_day', flat=True).first()
        manual = self.days[day]
        # A manual closure always wins; a manual working day cannot reopen
        # a closure already known from the provider, even if cache is stale.
        if manual is False or (row and isinstance(row.holidays, dict) and day.isoformat() in row.holidays):
            return False
        if manual is True:
            return True
        if (row and row.source == 'BRASILAPI' and isinstance(row.holidays, dict)
                and {d.isoformat() for d in required_dates(day.year)}.issubset(row.holidays)
                and timedelta(0) <= self.now - row.synced_at <= MAX_CACHE_AGE):
            return True
        return None
