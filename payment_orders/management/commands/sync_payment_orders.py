from django.core.management.base import BaseCommand, CommandError

from integrations.legacy_bridge.client import LegacyBridgeHttpError
from payment_orders.consolidation import ConsolidationError, sync_payment_orders


class Command(BaseCommand):
    help = 'Consolida OPs Access (somente leitura) e Hub em um espelho de consulta PostgreSQL.'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Publica o espelho. Sem esta opção, apenas simula.')

    def handle(self, *args, **options):
        try:
            result = sync_payment_orders(apply=options['apply'])
        except (LegacyBridgeHttpError, ConsolidationError) as exc:
            raise CommandError('Consolidação abortada; espelho anterior preservado. ' + str(exc)) from exc
        self.stdout.write(str(result))
