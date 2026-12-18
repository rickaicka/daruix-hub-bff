"""Central read contract tested against synthetic PostgreSQL ledger rows."""
from datetime import datetime
from decimal import Decimal
from unittest import skipUnless
from unittest.mock import patch

from django.db import connection, DatabaseError
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import User, UserGroup
from payment_orders.central_ledger_read import ATTACHMENTS, LEDGER
from payment_orders.consolidation import LEGACY_FIELDS


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL central ledger schema')
@override_settings(ALLOWED_HOSTS=['testserver'], PAYMENT_ORDER_CENTRAL_READ_ENABLED=True,
                   PAYMENT_ORDER_ADMIN_PCS=['PC25002'])
class CentralLedgerReadTests(TestCase):
    url = '/api/payment-orders/central/'

    @classmethod
    def setUpTestData(cls):
        for name, attr in [('ADMINISTRADOR', 'admin'), ('DIRETORIA', 'board'),
                           ('CONTROLADORIA', 'control'), ('RH', 'hr'), ('COMPRAS', 'buyer')]:
            group = UserGroup.objects.create(name=name, user_type='COLABORADOR')
            setattr(cls, attr, User.objects.create_user(username=f'central_{attr}',
                email=f'central_{attr}@example.invalid', name=attr, group=group,
                password='test-only-123'))
        # 10+ IDs intentionally interleaved: filtering must precede pagination.
        with connection.cursor() as cursor:
            for ident, pc, kind, typ, date, status in [
                (10, 'PC25001', 'comum', 'D', datetime(2020, 1, 1), 'Em Aberto'),
                (11, 'PC25002', 'comum', 'D', datetime(2026, 1, 1), 'Quitado'),
                (12, '  pc25003  ', ' rh ', ' d ', datetime(2026, 1, 2), 'Em Aberto'),
                (13, 'PC25003', 'desconhecido', 'D', datetime(2026, 1, 3), 'Em Aberto'),
                (14, 'PC25001', 'comum', 'C', datetime(2026, 1, 4), 'Quitado'),
                (15, 'PC25001', 'comum', 'D', datetime(2019, 12, 31, 23, 59), 'Quitado'),
                (16, 'PC25001', 'comum', 'D', None, 'Quitado'),
                (17, 'ADM-TEST', 'comum', 'D', datetime(2026, 1, 5), 'Quitado'),
                (18, 'PC25003', 'comum', 'D', datetime(2026, 1, 6), 'Quitado'),
            ]:
                cursor.execute(f"""
                    INSERT INTO {LEDGER}
                    ("CODCONTA", "pc", "lancamentoTipo", "TIPO", "dataDeEmissao", "VENCIMENTO",
                     "statusD", "VALORD", "VALOR QUITADO", "LANÇAMENTO", "notaFiscalNúmero",
                     "notaFiscalID", "fornec", "pagador", "pixChave", "cc", "salarioTotal", "OBS")
                    OVERRIDING SYSTEM VALUE
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """, [ident, pc, kind, typ, date, datetime(2026, 12, 18), status,
                      Decimal('123.4567'), None, 'Teste 100% literal' if ident == 10 else 'Outra OP',
                      '000010', 77, 'Prestador fictício', 'Pagador fictício', 'secret-pix', 'secret-account',
                      Decimal('9000.0000'), 'secret-note'])
            cursor.execute(f"""
                INSERT INTO {ATTACHMENTS} (codconta, filename, storage_key, sha256, size_bytes)
                VALUES (%s,%s,%s,%s,%s), (%s,%s,%s,%s,%s)
            """, [10, 'privado.pdf', 'private/a', 'a'*64, 100, 10, 'privado2.pdf', 'private/b', 'b'*64, 200])

    def api(self, user):
        client = APIClient()
        if user:
            client.force_authenticate(user)
        return client

    def ids(self, data):
        return [row['source_id'] for row in data['items']]

    def test_admin_reads_only_current_debits_from_central(self):
        with patch('payment_orders.views.LegacyBridgeClient') as bridge, \
             patch('payment_orders.models.ConsolidatedPaymentOrder.objects.filter') as mirror:
            response = self.api(self.admin).get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.ids(response.data), [10, 11, 12, 13, 17, 18])
        self.assertEqual(response.data['source'], 'POSTGRESQL')
        self.assertIsNone(response.data['next_after_id'])
        bridge.assert_not_called()
        mirror.assert_not_called()

    def test_role_and_pc_restrictions_before_pagination(self):
        client = self.api(self.hr)
        page = client.get(self.url, {'limit': 2}).data
        self.assertEqual(self.ids(page), [10, 12])
        self.assertEqual(page['next_after_id'], 12)
        next_page = client.get(self.url, {'limit': 2, 'after_id': 12}).data
        self.assertEqual(self.ids(next_page), [18])
        self.assertIsNone(next_page['next_after_id'])
        self.assertEqual(self.ids(client.get(self.url, {'pc': 'PC25002'}).data), [])
        self.assertEqual(self.ids(self.api(self.control).get(self.url).data), [10, 11, 12, 17, 18])
        self.assertEqual(self.ids(self.api(self.board).get(self.url).data), [10, 11, 12, 17, 18])

    def test_filter_pc_kind_status_and_literal_search(self):
        client = self.api(self.admin)
        self.assertEqual(self.ids(client.get(self.url, {'pc': ' pc25003 ', 'kind': 'rh', 'status': 'em aberto'}).data), [12])
        self.assertEqual(self.ids(client.get(self.url, {'search': '%'}).data), [10])
        self.assertEqual(self.ids(client.get(self.url, {'search': 'Prestador'}).data), [10, 11, 12, 13, 17, 18])
        self.assertEqual(self.ids(client.get(self.url, {'search': "' OR 1=1 --"}).data), [])
        self.assertEqual(self.ids(client.get(self.url, {'after_id': 2147483647}).data), [])

    def test_detail_returns_same_values_and_no_sensitive_columns_or_paths(self):
        client = self.api(self.admin)
        result = client.get(self.url + '10/').data
        self.assertEqual(result['origin'], 'CENTRAL')
        self.assertTrue(result['read_only'])
        self.assertEqual(result['attachment_count'], 2)
        data = result['data']
        self.assertTrue(set(LEGACY_FIELDS).issubset(data))
        self.assertEqual(data['VALORD'], '123.4567')
        self.assertIsNone(data['VALOR QUITADO'])
        self.assertEqual(data['dataDeEmissao'], '2020-01-01T00:00:00')
        self.assertEqual(data['notaFiscalNúmero'], '000010')
        self.assertEqual(data['notaFiscalID'], 77)
        for field in ('pixChave', 'cc', 'salarioTotal', 'OBS', 'comprovante', 'storage_key', 'filename'):
            self.assertNotIn(field, data)
            self.assertNotIn(field, result)
        # Role-protected IDs, nondebits and out-of-cutoff rows all appear absent.
        for identifier in (11, 13, 14, 15, 16, 17, 999999999999):
            self.assertEqual(self.api(self.hr).get(self.url + f'{identifier}/').status_code, 404)
        self.assertEqual(client.get(self.url + '15/').status_code, 404)

    def test_role_required_and_read_only(self):
        self.assertEqual(self.api(self.buyer).get(self.url).status_code, 403)
        self.assertIn(self.api(None).get(self.url).status_code, (401, 403))
        self.assertEqual(self.api(self.admin).post(self.url, {}, format='json').status_code, 405)
        self.assertEqual(self.api(self.admin).patch(self.url + '10/', {}, format='json').status_code, 405)
        self.assertEqual(self.api(self.admin).delete(self.url + '10/').status_code, 405)

    def test_invalid_limits_filters_and_cursor(self):
        client = self.api(self.admin)
        for query in ({'limit': 0}, {'limit': 201}, {'after_id': -1}, {'after_id': 'foo'},
                      {'pc': 'x'*51}, {'origin': 'LEGACY'}):
            self.assertEqual(client.get(self.url, query).status_code, 400)
        self.assertEqual(client.get(self.url + '?pc=PC25001&pc=PC25002').status_code, 400)

    @override_settings(PAYMENT_ORDER_CENTRAL_READ_ENABLED=False)
    def test_disabled_by_default_does_not_query(self):
        with patch('payment_orders.central_ledger_views.list_central_orders') as read:
            self.assertEqual(self.api(self.admin).get(self.url).status_code, 503)
            read.assert_not_called()

    def test_database_failure_does_not_fallback(self):
        with patch('payment_orders.central_ledger_views.list_central_orders',
                   side_effect=DatabaseError('potential sensitive row')) as read:
            response = self.api(self.admin).get(self.url)
        read.assert_called_once()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('sensitive', str(response.data))
