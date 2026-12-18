"""Explicitly import an isolated DAO export into the empty local ledger."""
import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection

from payment_orders.central_ledger_import import (
    LedgerImportError, prepare_export, private_root, run_import, select_by_issue_year,
)


class Command(BaseCommand):
    help = 'Valida a exportacao Access e, apenas com --apply, carrega o livro financeiro central vazio.'

    def add_arguments(self, parser):
        parser.add_argument('--export-dir', type=Path, required=True)
        parser.add_argument('--storage-dir', type=Path, required=True)
        parser.add_argument('--expected-database', required=True, help='Nome exato do banco PostgreSQL local.')
        parser.add_argument('--confirm-isolated-local', action='store_true',
                            help='Confirma que o destino e exclusivamente de desenvolvimento, sem clientes operacionais.')
        parser.add_argument('--from-year', type=int, help='Data de emissao a partir de 1 de janeiro deste ano.')
        parser.add_argument('--keep-older-open', action='store_true',
                            help='Mantem debitos ativos com status Em Aberto anteriores ao corte ou sem emissao.')
        parser.add_argument('--keep-undated', action='store_true', help='Mantem todos os lancamentos sem data de emissao.')
        parser.add_argument('--apply', action='store_true', help='Efetiva a carga. Padrao: somente leitura.')

    def handle(self, *args, **options):
        apply = options['apply']
        if apply and not options['confirm_isolated_local']:
            raise CommandError('Para gravar, informe --confirm-isolated-local apenas em um ambiente local isolado.')
        if connection.vendor != 'postgresql' or connection.settings_dict['NAME'] != options['expected_database']:
            raise CommandError('Banco configurado nao corresponde ao PostgreSQL explicitamente esperado.')
        try:
            source = options['export_dir']
            root = private_root(
                options['storage_dir'], source, settings.MEDIA_ROOT, settings.BASE_DIR,
            )
            prepared = prepare_export(source, self.stdout.write)
            prepared = select_by_issue_year(
                prepared, options['from_year'],
                keep_older_open=options['keep_older_open'], keep_undated=options['keep_undated'],
            )
            result = run_import(
                connection, prepared, root, options['expected_database'],
                apply=apply, progress=self.stdout.write,
            )
        except LedgerImportError as exc:
            raise CommandError(str(exc)) from None
        except DatabaseError:
            # SQL exceptions may include actual personal/financial values. Do not
            # emit their contents in logs. A commit failure can be ambiguous.
            raise CommandError(
                'Falha PostgreSQL na carga. Verifique o estado do destino antes de repetir. '
                'A copia privada publicada nao foi apagada.'
            ) from None
        except OSError:
            raise CommandError(
                'Falha de acesso ao arquivo/armazenamento. Confira as montagens, permissoes e espaco, '
                'sem remover arquivos publicados.'
            ) from None
        self.stdout.write(json.dumps(result, indent=2, ensure_ascii=True))
        self.stdout.write(self.style.SUCCESS(
            'IMPORTACAO CONCLUIDA' if apply else 'SIMULACAO CONCLUIDA: nenhuma alteracao persistida.'
        ))
