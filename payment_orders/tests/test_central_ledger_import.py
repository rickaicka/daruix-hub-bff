"""Synthetic exports; tests never need real Access or payment records."""
from datetime import datetime
from decimal import Decimal
import hashlib
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

from django.core.management import call_command, CommandError
from django.db import connection
from django.test import SimpleTestCase, TestCase

from payment_orders.central_ledger_import import (
    ATTACHMENTS, COLUMNS, INDEX, LEDGER, LedgerImportError,
    prepare_export, publish_private_files, run_import, select_by_issue_year,
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_json_lines(path, values):
    data = ''.join(json.dumps(value, ensure_ascii=False, separators=(',', ':')) + '\n'
                   for value in values).encode('utf-8')
    path.write_bytes(data)
    return digest(data)


class ExportFixture:
    def setUp(self):
        super().setUp()
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.source = root / 'export'
        self.storage = root / 'storage'
        self.source.mkdir()
        self.storage.mkdir()
        (self.source / 'attachments').mkdir()

        def row(**values):
            record = [None] * len(COLUMNS)
            for name, value in values.items():
                record[INDEX[name]] = value
            return record

        self.rows = [
            row(CODCONTA=107, TIPO='D', pagador='Pagador ficticio', VENCIMENTO='2026-12-18T10:11:12.1234560',
                pc='PC00000', VALORC='0.0000', VALORD='12.3400', **{
                    'VALOR QUITADO': '2.3400', 'OBS': 'Observação\nlinha 2',
                    'salarioTotal': '-1.2345', 'cheque': False,
                    'valorDaNotafiscalAtual': '0.12345678901234566',
                }),
            row(CODCONTA=33177, TIPO='Outro', pagador=None, VENCIMENTO='2026-12-19T00:00:00.0000000',
                VALORC='0.0000', VALORD=None),
        ]
        self.metadata = []
        for ordinal, (filename, data) in enumerate([('comprovante.PDF', b'%PDF synthetic'), ('outro.txt', b'fixture only')], 1):
            key = f'attachments/0000000107-{ordinal:05d}.bin'
            (self.source / key).write_bytes(data)
            self.metadata.append(dict(codconta=107, ordinal=ordinal, filename=filename, storage_key=key,
                                      sha256=digest(data), size_bytes=len(data)))
        self.manifest = {
            'version': 1, 'status': 'completed', 'source_file': 'synthetic.accdb',
            'source_sha256': 'a' * 64, 'source_unchanged': True,
            'columns': {'Count': len(COLUMNS),
                        'value': [{'name': n, 'type': t, 'size': s} for n, t, s in COLUMNS]},
            'lancamentos': {
                'total': dict(rows=2, valorc='0.0000', valord='12.3400', valor_quitado='2.3400'),
                'debit': dict(rows=1, valorc='0.0000', valord='12.3400', valor_quitado='2.3400'),
                'credit': dict(rows=0, valorc=None, valord=None, valor_quitado=None),
                'other': dict(rows=1, valorc='0.0000', valord=None, valor_quitado=None),
            },
            'min_codconta': 107, 'max_codconta': 33177, 'pagador_null': 1, 'vencimento_null': 0,
            'text_nul_cells': 0, 'date_values_beyond_microsecond': 0,
            'comprovantes': {
                'parent_rows': 2, 'parent_rows_with_attachments': 1, 'count': 2,
                'pdf_extension_count': 1, 'other_extension_count': 1, 'unknown_extension_count': 0,
                'actual_extracted_bytes': sum(a['size_bytes'] for a in self.metadata),
                'zero_size_count': 0, 'filename_empty_count': 0, 'filename_over_255_count': 0,
            },
        }
        self.write_export()

    def write_export(self):
        self.manifest['lancamentos_sha256'] = write_json_lines(self.source / 'lancamentos.ndjson', self.rows)
        self.manifest['comprovantes_sha256'] = write_json_lines(self.source / 'comprovantes.ndjson', self.metadata)
        (self.source / 'export-manifest.json').write_text(json.dumps(self.manifest, ensure_ascii=False), encoding='utf-8')


class CentralLedgerExportTests(ExportFixture, SimpleTestCase):
    def test_valid_wrapped_manifest_preserves_scalars_and_attachments(self):
        result = prepare_export(self.source)
        self.assertEqual(result.next_codconta, 33178)
        row = result.rows[0]
        self.assertEqual(row[INDEX['VENCIMENTO']], datetime(2026, 12, 18, 10, 11, 12, 123456))
        self.assertEqual(row[INDEX['salarioTotal']], Decimal('-1.2345'))
        self.assertEqual(row[INDEX['OBS']], 'Observação\nlinha 2')
        self.assertIs(row[INDEX['cheque']], False)
        self.assertIsNone(result.rows[1][INDEX['pagador']])
        self.assertIsNone(result.rows[1][INDEX['VALORD']])
        self.assertEqual(len(result.attachments), 2)
        self.assertEqual(list(self.storage.iterdir()), [])

    def test_tampered_scalar_file_hash_rejected(self):
        path = self.source / 'lancamentos.ndjson'
        path.write_bytes(path.read_bytes() + b' ')
        with self.assertRaises(LedgerImportError):
            prepare_export(self.source)

    def test_duplicate_codconta_rejected_even_with_updated_hash(self):
        self.rows[1][0] = self.rows[0][0]
        self.write_export()
        with self.assertRaisesRegex(LedgerImportError, 'CODCONTA'):
            prepare_export(self.source)

    def test_mismatched_manifest_totals_rejected(self):
        self.manifest['lancamentos']['total']['valord'] = '99.0000'
        self.write_export()
        with self.assertRaisesRegex(LedgerImportError, 'Totais'):
            prepare_export(self.source)

    def test_submicrosecond_precision_rejected(self):
        self.rows[0][INDEX['VENCIMENTO']] = '2026-12-18T00:00:00.1234561'
        self.write_export()
        with self.assertRaisesRegex(LedgerImportError, 'VENCIMENTO'):
            prepare_export(self.source)

    def test_invalid_currency_rejected(self):
        self.rows[0][INDEX['VALORD']] = '12.34001'
        self.write_export()
        with self.assertRaisesRegex(LedgerImportError, 'VALORD'):
            prepare_export(self.source)

    def test_attachment_orphan_and_traversal_rejected(self):
        self.metadata[0]['codconta'] = 999
        self.write_export()
        with self.assertRaisesRegex(LedgerImportError, 'Vinculo'):
            prepare_export(self.source)
        self.metadata[0]['codconta'] = 107
        self.metadata[0]['storage_key'] = '../private.pdf'
        self.write_export()
        with self.assertRaisesRegex(LedgerImportError, 'Caminho'):
            prepare_export(self.source)

    def test_tampered_attachment_rejected(self):
        (self.source / self.metadata[0]['storage_key']).write_bytes(b'corrupt')
        with self.assertRaisesRegex(LedgerImportError, 'Comprovante divergente'):
            prepare_export(self.source)

    def test_private_publication_is_reusable_but_never_overwrites(self):
        result = prepare_export(self.source)
        publish_private_files(result, self.storage, lambda msg: None)
        target = self.storage / result.namespace / self.metadata[0]['storage_key']
        self.assertEqual(target.read_bytes(), (self.source / self.metadata[0]['storage_key']).read_bytes())
        publish_private_files(result, self.storage, lambda msg: None)
        target.write_bytes(b'corrupted')
        with self.assertRaisesRegex(LedgerImportError, 'preexistente divergente'):
            publish_private_files(result, self.storage, lambda msg: None)
        self.assertEqual(target.read_bytes(), b'corrupted')


class CentralLedgerCutoffTests(ExportFixture, SimpleTestCase):
    def set_issue(self, first, second):
        self.rows[0][INDEX['dataDeEmissao']] = first
        self.rows[1][INDEX['dataDeEmissao']] = second
        self.write_export()

    def test_cutoff_is_inclusive_and_sequence_uses_full_export_maximum(self):
        self.set_issue('2020-01-01T00:00:00.0000000', '2019-12-31T23:59:59.0000000')
        prepared = prepare_export(self.source)
        scoped = select_by_issue_year(prepared, 2020)
        self.assertEqual([r[0] for r in scoped.rows], [107])
        self.assertEqual(scoped.next_codconta, 33178)
        self.assertEqual(len(scoped.attachments), 2)
        self.assertEqual(len(prepared.rows), 2)
        self.assertEqual(scoped.selection['anteriores_excluidos'], 1)
        self.assertEqual(scoped.selection['totais_excluidos']['total']['rows'], 1)
        self.assertNotEqual(scoped.namespace, prepared.namespace)

    def test_excludes_attachments_of_older_debit(self):
        self.set_issue('2019-12-31T23:59:59.0000000', '2020-01-01T00:00:00.0000000')
        scoped = select_by_issue_year(prepare_export(self.source), 2020)
        self.assertEqual([r[0] for r in scoped.rows], [33177])
        self.assertEqual(scoped.attachments, [])
        self.assertEqual(scoped.selection['comprovantes_excluidos'], 2)
        self.assertEqual(scoped.selection['totais_excluidos']['total']['valord'], '12.3400')

    def test_keep_older_open_is_explicit_and_does_not_keep_cancelled(self):
        self.set_issue('2019-01-01T00:00:00.0000000', '2026-01-01T00:00:00.0000000')
        self.rows[0][INDEX['statusD']] = ' Em Aberto '
        self.write_export()
        prepared = prepare_export(self.source)
        strict = select_by_issue_year(prepared, 2020)
        self.assertEqual(strict.selection['anteriores_em_aberto_excluidos'], 1)
        kept = select_by_issue_year(prepared, 2020, keep_older_open=True)
        self.assertEqual(kept.selection['anteriores_em_aberto_mantidos'], 1)
        self.assertEqual(len(kept.rows), 2)
        self.assertNotEqual(strict.namespace, kept.namespace)
        self.rows[0][INDEX['cancelada']] = True
        self.write_export()
        kept = select_by_issue_year(prepare_export(self.source), 2020, keep_older_open=True)
        self.assertEqual(len(kept.rows), 1)

    def test_null_emission_is_reported_and_can_be_explicitly_retained(self):
        self.set_issue('2020-01-01T00:00:00.0000000', None)
        prepared = prepare_export(self.source)
        strict = select_by_issue_year(prepared, 2020)
        self.assertEqual(strict.selection['sem_emissao_excluidos'], 1)
        self.assertEqual(strict.next_codconta, 33178)
        kept = select_by_issue_year(prepared, 2020, keep_undated=True)
        self.assertEqual(kept.selection['sem_emissao_mantidos'], 1)
        self.assertEqual(len(kept.rows), 2)

    def test_cutoff_cannot_skip_validation_of_excluded_attachments(self):
        self.set_issue('2019-01-01T00:00:00.0000000', '2020-01-01T00:00:00.0000000')
        (self.source / self.metadata[0]['storage_key']).write_bytes(b'tampered')
        with self.assertRaisesRegex(LedgerImportError, 'Comprovante divergente'):
            select_by_issue_year(prepare_export(self.source), 2020)

    def test_empty_and_unscoped_exception_are_rejected(self):
        self.set_issue('2019-01-01T00:00:00.0000000', '2019-12-31T00:00:00.0000000')
        prepared = prepare_export(self.source)
        with self.assertRaisesRegex(LedgerImportError, 'Nenhum lancamento'):
            select_by_issue_year(prepared, 2020)
        with self.assertRaisesRegex(LedgerImportError, '--from-year'):
            select_by_issue_year(prepared, keep_undated=True)


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL central ledger schema')
class CentralLedgerDatabaseTests(ExportFixture, TestCase):
    def counts(self):
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT COUNT(*) FROM {LEDGER}')
            rows = cursor.fetchone()[0]
            cursor.execute(f'SELECT COUNT(*) FROM {ATTACHMENTS}')
            return rows, cursor.fetchone()[0]

    def test_simulation_never_inserts_or_copies(self):
        out = StringIO()
        call_command('import_central_financial_ledger', export_dir=self.source, storage_dir=self.storage,
                     expected_database=connection.settings_dict['NAME'], stdout=out)
        self.assertIn('SIMULACAO CONCLUIDA', out.getvalue())
        self.assertEqual(self.counts(), (0, 0))
        self.assertEqual(list(self.storage.iterdir()), [])

    def test_apply_requires_explicit_local_confirmation(self):
        with self.assertRaisesRegex(CommandError, 'confirm-isolated-local'):
            call_command('import_central_financial_ledger', export_dir=self.source, storage_dir=self.storage,
                         expected_database=connection.settings_dict['NAME'], apply=True, stdout=StringIO())

    def test_wrong_database_aborts(self):
        result = prepare_export(self.source)
        with self.assertRaisesRegex(LedgerImportError, 'banco'):
            run_import(connection, result, self.storage, 'wrong-db', apply=True)
        self.assertEqual(self.counts(), (0, 0))

    def test_apply_preserves_ids_and_restarts_identity_refuses_duplicate(self):
        result = prepare_export(self.source)
        summary = run_import(connection, result, self.storage, connection.settings_dict['NAME'], apply=True)
        self.assertTrue(summary['applied'])
        self.assertEqual(self.counts(), (2, 2))
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT "pagador", "VALORD" FROM {LEDGER} WHERE "CODCONTA" = 33177')
            self.assertEqual(cursor.fetchone(), (None, None))
            cursor.execute(f'SELECT codconta, count(*) FROM {ATTACHMENTS} GROUP BY codconta')
            self.assertEqual(cursor.fetchall(), [(107, 2)])
            cursor.execute(f'INSERT INTO {LEDGER} ("pagador", "VENCIMENTO") VALUES (%s,%s) RETURNING "CODCONTA"',
                           ['Ficticio', datetime(2026, 12, 20)])
            self.assertEqual(cursor.fetchone()[0], 33178)
        with self.assertRaisesRegex(LedgerImportError, 'ja contem dados'):
            run_import(connection, result, self.storage, connection.settings_dict['NAME'], apply=True)
        self.assertEqual(self.counts(), (3, 2))

    def test_readback_failure_rolls_back_database_and_retry_reuses_files(self):
        result = prepare_export(self.source)
        with patch('payment_orders.central_ledger_import.compare_readback',
                   side_effect=LedgerImportError('forced failure')):
            with self.assertRaisesRegex(LedgerImportError, 'forced failure'):
                run_import(connection, result, self.storage, connection.settings_dict['NAME'], apply=True)
        self.assertEqual(self.counts(), (0, 0))
        self.assertTrue((self.storage / result.namespace / self.metadata[0]['storage_key']).is_file())
        run_import(connection, result, self.storage, connection.settings_dict['NAME'], apply=True)
        self.assertEqual(self.counts(), (2, 2))


    def test_scoped_cli_simulation_and_apply_preserve_full_sequence(self):
        self.rows[0][INDEX['dataDeEmissao']] = '2020-01-01T00:00:00.0000000'
        self.rows[1][INDEX['dataDeEmissao']] = '2019-12-31T23:59:59.0000000'
        self.write_export()
        out = StringIO()
        options = dict(export_dir=self.source, storage_dir=self.storage,
                       expected_database=connection.settings_dict['NAME'], from_year=2020)
        call_command('import_central_financial_ledger', **options, stdout=out)
        self.assertIn('"lancamentos_excluidos": 1', out.getvalue())
        self.assertEqual(self.counts(), (0, 0))
        self.assertEqual(list(self.storage.iterdir()), [])
        call_command('import_central_financial_ledger', **options, apply=True,
                     confirm_isolated_local=True, stdout=StringIO())
        self.assertEqual(self.counts(), (1, 2))
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT "CODCONTA" FROM {LEDGER}')
            self.assertEqual(cursor.fetchall(), [(107,)])
            cursor.execute(f'INSERT INTO {LEDGER} ("pagador", "VENCIMENTO") VALUES (%s,%s) RETURNING "CODCONTA"',
                           ['Ficticio', datetime(2026, 12, 20)])
            self.assertEqual(cursor.fetchone()[0], 33178)
