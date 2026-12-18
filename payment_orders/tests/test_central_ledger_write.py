"""Central writer integration tests with synthetic records in a Django test DB."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, connections, DatabaseError, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User, UserGroup
from commercial.models import Party, Proposal
from quotation_maps.models import Supplier
from fiscal_invoices.models import PaymentInvoiceAllocation
from payment_orders.central_ledger_write import LEDGER, REQUESTS, ALL_FLAGS
from payment_orders.central_ledger_import import LedgerImportError
from payment_orders.central_ledger_prune import confirm_dependencies
from payment_orders.models import Beneficiary, CentralPaymentOrderEvent, CostCenter, Payer, PaymentCalendarDay, PaymentOrder


class CentralFixture:
    url = '/api/payment-orders/central/create/'

    @classmethod
    def make_records(cls):
        for role, attr in [('DIRETORIA', 'board'), ('CONTROLADORIA', 'control'), ('RH', 'hr'),
                           ('ADMINISTRADOR', 'admin'), ('COMPRAS', 'buyer')]:
            group = UserGroup.objects.create(name=role, user_type='COLABORADOR')
            setattr(cls, attr, User.objects.create_user(username=f'write_{attr}',
                email=f'write_{attr}@example.invalid', name=attr, group=group, password='test-only-123'))
        party = Party.objects.create(person_type='COMPANY', legal_name='Synthetic company')
        cls.proposal = Proposal.objects.create(origin='LEGACY', legacy_id=506, code='PC25017', party=party,
                                              entry_date='2026-01-01', work_name='Synthetic work')
        cls.payer = Payer.objects.create(name='Pagador teste', legacy_id=701)
        cls.beneficiary = Beneficiary.objects.create(name='Favorecido teste', legacy_id=702)
        cls.supplier = Supplier.objects.create(source_key='["Cadastro  Fornecedores",703]', name='Fornecedor teste')
        cls.beneficiary.suppliers.add(cls.supplier)
        cls.center = CostCenter.objects.create(name='Centro teste', legacy_id=704, category='WORK')
        cls.due = timezone.localdate() + timedelta(days=1)
        while cls.due.weekday() >= 5:
            cls.due += timedelta(days=1)
        PaymentCalendarDay.objects.create(date=cls.due, is_business_day=True, confirmed_by=cls.admin)

    def api(self, actor):
        client = APIClient()
        if actor is not None:
            client.force_authenticate(actor)
        return client

    def payload(self, **kwargs):
        return {'request_id': str(uuid4()), 'pc': 'PC25017', 'payer': self.payer.pk,
                'beneficiary': self.beneficiary.pk, 'supplier': self.supplier.pk,
                'cost_center': self.center.pk, 'amount': '123.45', 'due_date': self.due.isoformat(),
                'description': 'Avulsa de teste', 'reference': 'Referencia', 'notes': 'Observacao',
                'payment_method': 'DUPLICATA', **kwargs}

    def assert_counts(self, ledger, metadata):
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT (SELECT COUNT(*) FROM {LEDGER}), (SELECT COUNT(*) FROM {REQUESTS})')
            self.assertEqual(cursor.fetchone(), (ledger, metadata))
        self.assertFalse(PaymentOrder.objects.exists())
        self.assertFalse(PaymentInvoiceAllocation.objects.exists())


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL central ledger')
@override_settings(ALLOWED_HOSTS=['testserver'], PAYMENT_ORDER_CENTRAL_READ_ENABLED=True,
                   PAYMENT_ORDER_CENTRAL_WRITE_ENABLED=True, PAYMENT_ORDER_ADMIN_PCS=['AD00001'])
class CentralLedgerWriteTests(CentralFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_records()

    def test_single_official_identity_and_mapping(self):
        with connection.cursor() as cursor:
            cursor.execute(f'ALTER TABLE {LEDGER} ALTER COLUMN "CODCONTA" RESTART WITH 33178')
            cursor.execute(f'INSERT INTO {LEDGER} ("CODCONTA", "VENCIMENTO") OVERRIDING SYSTEM VALUE VALUES (33177, %s)', [self.due])
        payload = self.payload()
        client = self.api(self.board)
        with patch('payment_orders.views.LegacyBridgeClient') as bridge:
            response = client.post(self.url, payload, format='json')
            bridge.assert_not_called()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['codconta'], 33178)
        self.assertFalse(response.data['replayed'])
        row = response.data['order']
        self.assertEqual(row['origin'], 'CENTRAL')
        self.assertEqual(row['kind'], 'COMUM')
        self.assertTrue(row['read_only'])
        self.assertEqual(row['data']['VALORD'], '123.4500')
        self.assertEqual(row['data']['VALOR QUITADO'], '0.0000')
        self.assertEqual(row['data']['AUT'], 'Não')
        self.assertEqual(row['data']['statusD'], 'Em Aberto')
        self.assertIsNone(row['data']['PAGAMENTO'])
        self.assertNotIn('OBS', row['data'])
        with connection.cursor() as cursor:
            cursor.execute(f'''SELECT "propostaID", "pagadorID", "favorecidoID", "fornecedorID",
                "centronome", "SOLICITANTE", "lancamentoTipo", "LANÇAMENTO", "ref", "OBS",
                "contaBancariaId", "notaFiscalID", "ordemDeCompraNumero", "autorizadoEm"
                FROM {LEDGER} WHERE "CODCONTA" = 33178''')
            self.assertEqual(cursor.fetchone(), (506, 701, 702, 703, 'Centro teste', 'board', 'comum',
                'Avulsa de teste', 'Referencia', 'Observacao', None, None, None, None))
            flags = ', '.join(f'"{name}"' for name in ALL_FLAGS)
            cursor.execute(f'SELECT {flags} FROM {LEDGER} WHERE "CODCONTA" = 33178')
            self.assertEqual(cursor.fetchone(), tuple(name == 'duplicata' for name in ALL_FLAGS))
            cursor.execute(f'SELECT actor_id, codconta FROM {REQUESTS}')
            self.assertEqual(cursor.fetchone(), (self.board.pk, 33178))
            # Independent SQL writer gets the same identity sequence.
            cursor.execute(f'INSERT INTO {LEDGER} ("VENCIMENTO") VALUES (%s) RETURNING "CODCONTA"', [self.due])
            self.assertEqual(cursor.fetchone()[0], 33179)
        replay = client.post(self.url, payload, format='json')
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.data['codconta'], 33178)
        self.assertTrue(replay.data['replayed'])
        self.assert_counts(3, 1)
        self.assertEqual(client.get('/api/payment-orders/central/33178/').status_code, 200)

    def test_roles_and_pc_policy(self):
        for actor in (None, self.admin, self.buyer):
            self.assertIn(self.api(actor).post(self.url, self.payload(), format='json').status_code, (401, 403))
        self.assertEqual(self.api(self.hr).post(self.url, self.payload(pc='AD00001'), format='json').status_code, 403)
        hr = self.api(self.hr).post(self.url, self.payload(payment_method='DINHEIRO'), format='json')
        self.assertEqual(hr.status_code, 201, hr.data)
        self.assertEqual(hr.data['order']['kind'], 'RH')
        control = self.api(self.control).post(self.url, self.payload(pc='AD00001'), format='json')
        self.assertEqual(control.status_code, 201, control.data)
        self.assertEqual(self.api(self.hr).get(f'/api/payment-orders/central/{control.data["codconta"]}/').status_code, 404)
        self.assert_counts(2, 2)

    def test_changed_payload_or_actor_cannot_reuse_request(self):
        payload = self.payload()
        self.assertEqual(self.api(self.board).post(self.url, payload, format='json').status_code, 201)
        self.assertEqual(self.api(self.board).post(self.url, {**payload, 'amount': '124.00'}, format='json').status_code, 409)
        self.assertEqual(self.api(self.control).post(self.url, payload, format='json').status_code, 409)
        self.assert_counts(1, 1)

    def test_invalid_and_unsupported_fields_do_not_create(self):
        client = self.api(self.board)
        for values in ({'amount': '0'}, {'amount': '-1'}, {'description': 'x'*46},
                       {'due_date': '2019-01-01'}, {'CODCONTA': 123}, {'status': 'APPROVED'}, {'AUT': 'Sim'},
                       {'kind': 'RH'}, {'paid': True}, {'bank_account': 1}, {'purchase_order': 1},
                       {'invoice_number': '1'}, {'cost_center_item': 1}, {'payment_method': 'PIX'},
                       {'payer': 999999}, {'beneficiary': 999999}, {'pc': 'PC00000'}):
            with self.subTest(values=values):
                result = client.post(self.url, self.payload(**values), format='json')
                self.assertEqual(result.status_code, 400, result.data)
        self.assert_counts(0, 0)

    def test_missing_legacy_id_inactive_labels_and_supplier_link(self):
        client = self.api(self.board)
        unlinked = Payer.objects.create(name='Sem legado')
        long_name = Payer.objects.create(name='x'*21, legacy_id=706)
        inactive = Beneficiary.objects.create(name='Inativo', legacy_id=707, is_active=False)
        supplier = Supplier.objects.create(name='Sem vinculo', source_key='["Cadastro  Fornecedores",708]')
        new_supplier = Supplier.objects.create(name='Hub', source_key='hub-only')
        self.beneficiary.suppliers.add(new_supplier)
        Proposal.objects.create(code='PC25019', origin='LEGACY', party=self.proposal.party,
                                entry_date='2026-01-01', work_name='New work')
        for values in ({'payer': unlinked.pk}, {'payer': long_name.pk}, {'beneficiary': inactive.pk},
                       {'supplier': supplier.pk}, {'supplier': new_supplier.pk}, {'pc': 'PC25019'}):
            self.assertEqual(client.post(self.url, self.payload(**values), format='json').status_code, 400)
        self.assert_counts(0, 0)

    def test_flags_fail_closed_and_protect_old_write_routes(self):
        client = self.api(self.board)
        with override_settings(PAYMENT_ORDER_CENTRAL_WRITE_ENABLED=False):
            self.assertEqual(client.post(self.url, self.payload(), format='json').status_code, 503)
        with override_settings(PAYMENT_ORDER_CENTRAL_READ_ENABLED=False):
            self.assertEqual(client.post(self.url, self.payload(), format='json').status_code, 503)
        self.assertEqual(client.post('/api/payment-orders/', self.payload(), format='json').status_code, 503)
        self.assertEqual(client.post('/api/payment-orders/from-invoices/', {}, format='json').status_code, 503)
        self.assertFalse(client.get('/api/payment-orders/capabilities/').data['create'])
        self.assert_counts(0, 0)

    def test_refuses_while_old_hub_orders_exist(self):
        PaymentOrder.objects.create(pc='PC25017', kind='COMUM', payer=self.payer,
                                    amount=Decimal('1'), due_date=self.due, created_by=self.board)
        client = self.api(self.board)
        self.assertEqual(client.post(self.url, self.payload(), format='json').status_code, 503)
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT (SELECT COUNT(*) FROM {LEDGER}), (SELECT COUNT(*) FROM {REQUESTS})')
            self.assertEqual(cursor.fetchone(), (0, 0))

    def test_rollback_and_retry_no_record_or_metadata_leak(self):
        client = self.api(self.board)
        payload = self.payload()
        with patch('payment_orders.central_ledger_write.get_central_order', side_effect=DatabaseError('private info')):
            response = client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('private info', str(response.data))
        self.assert_counts(0, 0)
        self.assertEqual(client.post(self.url, payload, format='json').status_code, 201)
        self.assert_counts(1, 1)

    def test_database_protects_creator_and_official_row(self):
        response = self.api(self.board).post(self.url, self.payload(), format='json')
        self.assertEqual(response.status_code, 201)
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f'DELETE FROM {LEDGER} WHERE "CODCONTA" = %s', [response.data['codconta']])
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute('DELETE FROM public.usuarios WHERE id_usuario = %s', [self.board.pk])
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
        with self.assertRaisesRegex(LedgerImportError, 'solicitacoes de OP central'), connection.cursor() as cursor:
            confirm_dependencies(cursor)
        self.assert_counts(1, 1)


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL central ledger')
@override_settings(ALLOWED_HOSTS=['testserver'], PAYMENT_ORDER_CENTRAL_READ_ENABLED=True,
                   PAYMENT_ORDER_CENTRAL_WRITE_ENABLED=True, PAYMENT_ORDER_ADMIN_PCS=[])
class CentralLedgerConcurrentTests(CentralFixture, TransactionTestCase):
    def setUp(self):
        type(self).make_records()

    def tearDown(self):
        # Ledger is not ORM managed. Clean only committed test rows before
        # Django's flush of the managed metadata and other public tables.
        CentralPaymentOrderEvent.objects.filter(request__actor_id=self.board.pk).delete()
        with connection.cursor() as cursor:
            cursor.execute(f'DELETE FROM {REQUESTS} WHERE actor_id = %s RETURNING codconta', [self.board.pk])
            ids = [row[0] for row in cursor.fetchall()]
            cursor.execute(f'DELETE FROM {LEDGER} WHERE "CODCONTA" = ANY(%s)', [ids])
        super().tearDown()

    def test_concurrent_same_uuid_returns_one_codconta(self):
        payload = self.payload()
        barrier = Barrier(2)

        def send():
            try:
                actor = User.objects.get(pk=self.board.pk)
                barrier.wait(timeout=10)
                response = self.api(actor).post(self.url, payload, format='json')
                return response.status_code, response.data
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(send) for _ in range(2)]
            results = [future.result(timeout=20) for future in futures]
        self.assertEqual(sorted(code for code, _ in results), [200, 201], results)
        self.assertEqual(results[0][1]['codconta'], results[1][1]['codconta'])
        self.assert_counts(1, 1)

    def test_concurrent_edits_same_revision_only_one_succeeds(self):
        result = self.api(self.board).post(self.url, self.payload(), format='json')
        self.assertEqual(result.status_code, 201, result.data)
        code = result.data['codconta']
        barrier = Barrier(2)

        def send(amount):
            try:
                actor = User.objects.get(pk=self.board.pk)
                barrier.wait(timeout=10)
                result = self.api(actor).patch(f'/api/payment-orders/central/{code}/workflow/',
                    {'expected_revision': 1, 'reason': 'Teste concorrente', 'amount': amount}, format='json')
                return result.status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(send, amount) for amount in ('101.00', '102.00')]
            self.assertEqual(sorted(future.result(timeout=20) for future in futures), [200, 409])
        self.assertEqual(CentralPaymentOrderEvent.objects.count(), 2)
        self.assert_counts(1, 1)
