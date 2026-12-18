from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from payment_orders.holiday_calendar import sync_year
from payment_orders.holiday_provider import HolidayProviderError, validate_year


class Command(BaseCommand):
    help = 'Sincroniza feriados financeiros com a BrasilAPI (ano atual e próximos dois).'

    def add_arguments(self, parser):
        parser.add_argument('--year', type=int, action='append', help='Ano específico; pode ser repetido.')
        parser.add_argument('--force', action='store_true', help='Ignora intervalo de atualização de sete dias.')

    def handle(self, *args, **options):
        current = timezone.localdate().year
        years = sorted(set(options['year'] or range(current, current + 3)))
        try:
            for year in years:
                validate_year(year)
        except HolidayProviderError as exc:
            raise CommandError(str(exc)) from exc
        failures = []
        for year in years:
            try:
                row, updated = sync_year(year, force=options['force'])
            except HolidayProviderError as exc:
                failures.append(year)
                self.stderr.write(f'{year}: {exc} Cache anterior preservado.')
                continue
            self.stdout.write(f'{year}: {"sincronizado" if updated else "cache recente"}; '
                              f'{len(row.holidays)} datas; {row.synced_at.isoformat()}')
        if failures:
            raise CommandError(f'Falha na sincronização dos anos: {failures}')
