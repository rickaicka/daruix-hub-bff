"""Tests on a fully imported synthetic snapshot; no real financial records."""
from datetime import datetime
from io import StringIO
from unittest import skipUnless
from unittest.mock import patch

from django.core.management import call_command, CommandError
from django.db import connection
from django.test import TestCase

from payment_orders.central_ledger_import import (
    ATTACHMENTS, INDEX, LEDGER, LedgerImportError, compare_readback, prepare_export, run_import,
)
from payment_orders.central_ledger_prune import identity_state, prune_existing_snapshot
from payment_orders.tests.test_central_ledger_import import ExportFixture


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL central ledger schema')
class CentralLedgerPruneTests(ExportFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.rows[0][INDEX['dataDeEmissao']] = '2019-12-31T23:59:59.0000000'
        self.rows[1][INDEX['dataDeEmissao']] = '2020-01-01T00:00:00.0000000'
        self.write_export()
        self.full = prepare_export(self.source)
        self.database = connection.settings_dict['NAME']
        run_import(connection, self.full, self.storage, self.database, apply=True)

    def contents(self):
        with connection.cursor() as c:
            c.execute(f'SELECT "CODCONTA" FROM {LEDGER} ORDER BY "CODCONTA"')
            ids = [r[0] for r in c.fetchall()]
            c.execute(f'SELECT count(*) FROM {ATTACHMENTS}')
            return ids, c.fetchone()[0], identity_state(c)

    def prune(self, **kwargs):
        return prune_existing_snapshot(connection, self.full, self.storage, self.database,
                                       from_year=2020, **kwargs)

    def test_dry_run_does_not_modify_and_apply_preserves_files_and_sequence(self):
        before = self.contents()
        source_files = {a.relative_path: (self.storage / self.full.namespace / a.relative_path).read_bytes()
                        for a in self.full.attachments}
        preview = self.prune()
        self.assertFalse(preview['applied'])
        self.assertEqual(preview['lancamentos_a_remover'], 1)
        self.assertEqual(preview['metadados_comprovantes_a_remover'], 2)
        self.assertEqual(self.contents(), before)
        result = self.prune(apply=True, expected_removed=1)
        self.assertTrue(result['applied'])
        self.assertEqual(result['arquivos_privados_removidos'], 0)
        self.assertEqual(self.contents(), ([33177], 0, before[2]))
        for key, data in source_files.items():
            self.assertEqual((self.storage / self.full.namespace / key).read_bytes(), data)
        with connection.cursor() as c:
            c.execute(f'INSERT INTO {LEDGER} ("pagador","VENCIMENTO") VALUES (%s,%s) RETURNING "CODCONTA"',
                      ['Ficticio', datetime(2026, 12, 20)])
            self.assertEqual(c.fetchone()[0], 33178)

    def test_changed_snapshot_is_not_pruned(self):
        with connection.cursor() as c:
            c.execute(f'UPDATE {LEDGER} SET "OBS" = %s WHERE "CODCONTA" = 107', ['changed after import'])
        before = self.contents()
        with self.assertRaisesRegex(LedgerImportError, 'divergiu'):
            self.prune(apply=True, expected_removed=1)
        self.assertEqual(self.contents(), before)

    def test_wrong_confirmation_does_not_delete(self):
        before = self.contents()
        with self.assertRaisesRegex(LedgerImportError, 'Quantidade de exclusoes'):
            self.prune(apply=True, expected_removed=2)
        self.assertEqual(self.contents(), before)

    def test_readback_failure_rolls_back_deletes(self):
        before = self.contents()
        with patch('payment_orders.central_ledger_prune.compare_readback',
                   side_effect=[None, LedgerImportError('forced failure')]):
            with self.assertRaisesRegex(LedgerImportError, 'forced failure'):
                self.prune(apply=True, expected_removed=1)
        self.assertEqual(self.contents(), before)
        with connection.cursor() as c:
            compare_readback(c, self.full)

    def test_new_foreign_key_prevents_prune(self):
        with connection.cursor() as c:
            c.execute(f'CREATE TABLE financeiro.unexpected_relation (cod integer REFERENCES {LEDGER} ("CODCONTA") ON DELETE CASCADE)')
        with self.assertRaisesRegex(LedgerImportError, 'Dependencias externas'):
            self.prune(apply=True, expected_removed=1)
        self.assertEqual(self.contents()[:2], ([107, 33177], 2))

    def test_cli_requires_confirmations(self):
        with self.assertRaisesRegex(CommandError, 'confirm-backup'):
            call_command('prune_central_financial_ledger', export_dir=self.source, storage_dir=self.storage,
                         expected_database=self.database, from_year=2020, apply=True, stdout=StringIO())

    def test_cli_preview_of_populated_ledger(self):
        out = StringIO()
        call_command('prune_central_financial_ledger', export_dir=self.source, storage_dir=self.storage,
                     expected_database=self.database, from_year=2020, stdout=out)
        self.assertIn('SIMULACAO DO RECORTE CONCLUIDA', out.getvalue())
        self.assertIn('"lancamentos_a_remover": 1', out.getvalue())
        self.assertEqual(self.contents()[:2], ([107, 33177], 2))


    def test_cli_accepts_confirmed_legacy_history_without_database_backup(self):
        out = StringIO()
        call_command('prune_central_financial_ledger', export_dir=self.source, storage_dir=self.storage,
                     expected_database=self.database, from_year=2020, apply=True,
                     confirm_isolated_local=True, confirm_legacy_history=True,
                     expected_removed=1, stdout=out)
        self.assertIn('RECORTE CONCLUIDO', out.getvalue())
        self.assertIn('sem novo backup PostgreSQL', out.getvalue())
        self.assertEqual(self.contents()[:2], ([33177], 0))
        self.assertEqual(self.contents()[2]['proximo_codconta'], 33178)

    def test_cli_legacy_history_still_requires_explicit_count_and_local_isolation(self):
        before = self.contents()
        with self.assertRaises(CommandError):
            call_command('prune_central_financial_ledger', export_dir=self.source, storage_dir=self.storage,
                         expected_database=self.database, from_year=2020, apply=True,
                         confirm_legacy_history=True, expected_removed=1, stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command('prune_central_financial_ledger', export_dir=self.source, storage_dir=self.storage,
                         expected_database=self.database, from_year=2020, apply=True,
                         confirm_isolated_local=True, confirm_legacy_history=True, stdout=StringIO())
        self.assertEqual(self.contents(), before)
