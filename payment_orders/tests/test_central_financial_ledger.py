"""PostgreSQL contract tests for the central ledger, not integration with Access."""
from decimal import Decimal
from importlib import import_module

from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import TestCase


LEDGER = 'financeiro."T_LANÇAMENTOS"'
ATTACHMENTS = 'financeiro.payment_order_attachments'
EXPECTED_COLUMNS = (
    "CODCONTA",
    "centronome",
    "notaFiscalID",
    "notaFiscalNúmero",
    "pc",
    "propostaID",
    "fornec",
    "fornecedorID",
    "favorecido",
    "favorecidoID",
    "pagador",
    "pagadorID",
    "LANÇAMENTO",
    "dataDeEmissao",
    "TIPO",
    "VALORC",
    "statusC",
    "VALORD",
    "statusD",
    "VENCIMENTO",
    "OBS",
    "PAGAMENTO",
    "AUT",
    "SOLICITANTE",
    "responsavel",
    "cheque",
    "cartaoDeCredito",
    "duplicata",
    "deposito",
    "dinheiro",
    "debitoCC",
    "dda",
    "pix",
    "ag",
    "cc",
    "bc",
    "operacaoNumero",
    "ref",
    "c-c",
    "poup",
    "cf",
    "nombanco",
    "numbanco",
    "DO",
    "ve",
    "baixadopor",
    "lancamentoTipo",
    "permitirEdicao",
    "vencimentoParaOProximoMes",
    "ordemDeCompraNumero",
    "contatipo",
    "valorDaNotaFiscalAnterior",
    "valorDaNotafiscalAtual",
    "numeroNotaFiscalAnterior",
    "numeroNotaFiscalAtual",
    "notafiscalUsada",
    "controleDeDuplicidade",
    "contaBancariaId",
    "contarop",
    "ocultarRegistro",
    "salarioTotal",
    "adiantamento",
    "planoMedico",
    "valeAlimentacao",
    "horaExtra60Valor",
    "horaExtra100Valor",
    "horaExtra60Quantidade",
    "horaExtra100Quantidade",
    "valorTotalAReceber",
    "cancelada",
    "motivoDoCancelamento",
    "VALOR QUITADO",
    "parcelaInicial",
    "quantidadeDeParcelas",
    "pixTipo",
    "pixChave",
    "autorizadoPor",
    "autorizadoEm",
    "cnoID",
    "opDescartada",
)


class CentralLedgerSchemaTests(TestCase):
    def insert_entry(self, kind='D'):
        with connection.cursor() as cursor:
            cursor.execute(
                f'INSERT INTO {LEDGER} ("TIPO", "pagador", "VENCIMENTO", "VALORD", "VALORC") '
                'VALUES (%s, %s, %s, %s, %s) RETURNING "CODCONTA"',
                [kind, 'Pagador ficticio', '2026-12-18 12:30:00',
                 Decimal('135.1234') if kind == 'D' else Decimal('0'),
                 Decimal('135.1234') if kind == 'C' else Decimal('0')],
            )
            return cursor.fetchone()[0]

    def test_source_columns_and_types(self):
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT column_name, data_type, character_maximum_length,
                       numeric_precision, numeric_scale, is_nullable, identity_generation
                  FROM information_schema.columns
                 WHERE table_schema = 'financeiro' AND table_name = 'T_LANÇAMENTOS'
                 ORDER BY ordinal_position
                """
            )
            columns = {row[0]: row[1:] for row in cursor.fetchall()}
            self.assertEqual(tuple(columns), EXPECTED_COLUMNS)
            self.assertEqual(columns['CODCONTA'], ('integer', None, 32, 0, 'NO', 'ALWAYS'))
            self.assertEqual(columns['pagador'][:3], ('character varying', 20, None))
            self.assertEqual(columns['pagador'][4], 'YES')
            self.assertEqual(columns['VENCIMENTO'][0], 'timestamp without time zone')
            self.assertEqual(columns['VENCIMENTO'][4], 'NO')
            for name in ('VALORD', 'VALORC', 'VALOR QUITADO', 'salarioTotal'):
                self.assertEqual(columns[name][0], 'numeric')
                self.assertEqual(columns[name][2:4], (19, 4))
            cursor.execute(
                "SELECT count(*) FROM pg_indexes WHERE schemaname='financeiro' "
                "AND tablename='T_LANÇAMENTOS'"
            )
            self.assertEqual(cursor.fetchone()[0], 9)  # PK + 8 nonredundant indexes

    def test_shared_identity_preserves_debit_and_credit_values(self):
        debit = self.insert_entry('D')
        credit = self.insert_entry('C')
        self.assertGreater(credit, debit)
        with connection.cursor() as cursor:
            cursor.execute(
                f'SELECT "VALORD", "VALORC", "statusD", "AUT" FROM {LEDGER} WHERE "CODCONTA" = %s',
                [debit],
            )
            self.assertEqual(cursor.fetchone(), (Decimal('135.1234'), Decimal('0'), 'Em Aberto', 'Não'))
            cursor.execute(
                f'SELECT "VALORC", "VALORD" FROM {LEDGER} WHERE "CODCONTA" = %s', [credit]
            )
            self.assertEqual(cursor.fetchone(), (Decimal('135.1234'), Decimal('0')))

    def test_normal_insert_cannot_assign_codconta(self):
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                f'INSERT INTO {LEDGER} ("CODCONTA", "pagador", "VENCIMENTO") VALUES (%s, %s, %s)',
                [123, 'Pagador ficticio', '2026-12-18'],
            )

    def test_preserve_historical_null_payer_and_require_due_date(self):
        # The physical Access snapshot has legacy NULL payers despite Required.
        # Preserve those values; operational validation is a separate cutover step.
        with connection.cursor() as cursor:
            cursor.execute(
                f'INSERT INTO {LEDGER} ("VENCIMENTO") VALUES (%s) RETURNING "pagador"',
                ['2026-12-18'],
            )
            self.assertIsNone(cursor.fetchone()[0])
        with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f'INSERT INTO {LEDGER} ("pagador") VALUES (%s)', ['Pagador ficticio'])

    def test_multiple_attachments_and_protected_parent(self):
        codconta = self.insert_entry()
        with connection.cursor() as cursor:
            for n in (1, 2):
                cursor.execute(
                    f'INSERT INTO {ATTACHMENTS} (codconta, filename, storage_key, sha256, size_bytes) '
                    'VALUES (%s, %s, %s, %s, %s)',
                    [codconta, f'fake-{n}.pdf', f'test/{n}', str(n) * 64, 200],
                )
            cursor.execute(f'SELECT count(*) FROM {ATTACHMENTS} WHERE codconta=%s', [codconta])
            self.assertEqual(cursor.fetchone()[0], 2)
        with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f'DELETE FROM {LEDGER} WHERE "CODCONTA"=%s', [codconta])

    def test_attachment_requires_existing_codconta(self):
        with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                f'INSERT INTO {ATTACHMENTS} (codconta, filename, storage_key, sha256, size_bytes) '
                'VALUES (%s, %s, %s, %s, %s)',
                [-1, 'fake.pdf', 'test/missing', 'a' * 64, 200],
            )

    def test_rollback_guard_rejects_nonempty_ledger(self):
        codconta = self.insert_entry()
        migration = import_module('payment_orders.migrations.0008_central_financial_ledger')
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            for statement in migration.REVERSE_SQL[:2]:
                cursor.execute(statement)
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT count(*) FROM {LEDGER} WHERE "CODCONTA"=%s', [codconta])
            self.assertEqual(cursor.fetchone()[0], 1)
