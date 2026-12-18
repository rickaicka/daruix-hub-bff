"""Simulate or explicitly apply a cutoff to an unchanged local initial load."""
import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection

from payment_orders.central_ledger_import import LedgerImportError, prepare_export, private_root
from payment_orders.central_ledger_prune import prune_existing_snapshot


class Command(BaseCommand):
    help = 'Recorte local da carga integral imutavel, comparada com a exportacao original. Padrao: simulacao.'

    def add_arguments(self, parser):
        parser.add_argument('--export-dir', type=Path, required=True)
        parser.add_argument('--storage-dir', type=Path, required=True)
        parser.add_argument('--expected-database', required=True)
        parser.add_argument('--from-year', type=int, required=True)
        parser.add_argument('--keep-older-open', action='store_true')
        parser.add_argument('--keep-undated', action='store_true')
        parser.add_argument('--confirm-isolated-local', action='store_true')
        recovery = parser.add_mutually_exclusive_group()
        recovery.add_argument('--confirm-backup', action='store_true',
                              help='Confirma backup atualizado do PostgreSQL antes do recorte e exportacao integral preservada.')
        recovery.add_argument('--confirm-legacy-history', action='store_true',
                              help='Confirma historico integral preservado no Access e exportacao de origem, sem novo backup PostgreSQL.')
        parser.add_argument('--expected-removed', type=int, help='Quantidade de lancamentos a remover na simulacao revisada.')
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        apply = options['apply']
        if apply and (not options['confirm_isolated_local']
                      or options['confirm_backup'] == options['confirm_legacy_history']
                      or options['expected_removed'] is None or options['expected_removed'] < 0):
            raise CommandError(
                'Para gravar: --confirm-isolated-local, --expected-removed N e uma confirmacao '
                '(--confirm-backup ou --confirm-legacy-history), apos simulacao.'
            )
        if connection.vendor != 'postgresql' or connection.settings_dict['NAME'] != options['expected_database']:
            raise CommandError('Banco configurado nao corresponde ao PostgreSQL explicitamente esperado.')
        try:
            source = options['export_dir']
            root = private_root(options['storage_dir'], source, settings.MEDIA_ROOT, settings.BASE_DIR)
            full = prepare_export(source, self.stdout.write)
            result = prune_existing_snapshot(
                connection, full, root, options['expected_database'], from_year=options['from_year'],
                keep_older_open=options['keep_older_open'], keep_undated=options['keep_undated'],
                apply=apply, expected_removed=options['expected_removed'], progress=self.stdout.write,
            )
        except LedgerImportError as exc:
            raise CommandError(str(exc)) from None
        except DatabaseError:
            raise CommandError('Falha PostgreSQL. Verifique o estado do destino; nenhum arquivo privado foi removido.') from None
        except OSError:
            raise CommandError('Falha na leitura dos arquivos. Nenhum arquivo privado foi removido.') from None
        if apply:
            result['politica_historico'] = (
                'Access e exportacao integral; sem novo backup PostgreSQL'
                if options['confirm_legacy_history']
                else 'Backup PostgreSQL e exportacao integral'
            )
        self.stdout.write(json.dumps(result, indent=2, ensure_ascii=True))
        self.stdout.write(self.style.SUCCESS(
            'RECORTE CONCLUIDO' if apply else 'SIMULACAO DO RECORTE CONCLUIDA: nenhuma alteracao persistida.'
        ))
