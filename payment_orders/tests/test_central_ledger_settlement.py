"""Central settlement tests, with synthetic OPs in a PostgreSQL test DB."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from tempfile import TemporaryDirectory
from django.core.files.uploadedfile import SimpleUploadedFile
from pypdf import PdfWriter
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.db import DatabaseError, connection, connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from accounts.models import User
from payment_orders.central_ledger_read import ATTACHMENTS, LEDGER
from payment_orders.central_ledger_write import REQUESTS
from payment_orders.central_workflow_state import row_snapshot
from payment_orders.models import CentralPaymentOrderEvent, CentralPaymentOrderRequest, CentralPaymentOrderSettlement, CentralPaymentOrderProof
from payment_orders.tests.test_central_ledger_write import CentralFixture


class SettlementFixture(CentralFixture):
    def proof_root(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        opts = override_settings(PAYMENT_ORDER_PRIVATE_ATTACHMENTS_ROOT=temp.name,
                                 PAYMENT_ORDER_CENTRAL_PROOF_READ_ENABLED=True,
                                 PAYMENT_ORDER_CENTRAL_PROOF_UPLOAD_ENABLED=True)
        opts.enable()
        self.addCleanup(opts.disable)

    def stage(self, code):
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        output = BytesIO()
        writer.write(output)
        res = self.api(self.control).post(self.path(code, 'attachments'), {
            'upload_id': str(uuid4()), 'expected_revision': 2, 'amount': '123.45',
            'file': SimpleUploadedFile('test.pdf', output.getvalue(), 'application/pdf'),
        }, format='multipart')
        self.assertEqual(res.status_code, 201, res.data)


    def create(self, actor=None, **kwargs):
        result = self.api(actor or self.control).post(self.url, self.payload(**kwargs), format='json')
        self.assertEqual(result.status_code, 201, result.data)
        return result.data['codconta']

    def path(self, code, action):
        return f'/api/payment-orders/central/{code}/{action}/'

    def approve(self, code):
        result = self.api(self.board).post(self.path(code, 'approve'), {'expected_revision': 1}, format='json')
        self.assertEqual(result.status_code, 200, result.data)
        if getattr(self, "auto_proof", False):
            self.stage(code)

    def settlement_data(self, **kwargs):
        return {'settlement_id': str(uuid4()), 'expected_revision': 2, 'amount': '123.45',
                'paid_on': timezone.localdate(timezone=ZoneInfo('America/Sao_Paulo')).isoformat(),
                'reason': 'Pagamento de teste', **kwargs}

    def settle(self, code, actor=None, expected=201, **kwargs):
        result = self.api(actor or self.control).post(self.path(code, 'settle'),
            self.settlement_data(**kwargs), format='json')
        self.assertEqual(result.status_code, expected, result.data)
        return result.data

    def workflow(self, code, actor=None):
        result = self.api(actor or self.board).get(self.path(code, 'workflow'))
        self.assertEqual(result.status_code, 200, result.data)
        return result.data

    def row(self, code, *fields):
        columns = ', '.join(f'"{field}"' for field in fields)
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT {columns} FROM {LEDGER} WHERE "CODCONTA"=%s', [code])
            return dict(zip(fields, cursor.fetchone()))


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL central ledger')
@override_settings(ALLOWED_HOSTS=['testserver'], PAYMENT_ORDER_CENTRAL_READ_ENABLED=True,
                   PAYMENT_ORDER_CENTRAL_WRITE_ENABLED=True, PAYMENT_ORDER_ADMIN_PCS=['AD00001'],
                   PAYMENT_ORDER_CENTRAL_SETTLEMENT_ENABLED=True,
                   PAYMENT_ORDER_CENTRAL_SETTLEMENT_ROLES=['DIRETORIA', 'CONTROLADORIA'])
class CentralSettlementTests(SettlementFixture, TestCase):
    auto_proof = True

    def setUp(self):
        self.proof_root()
    @classmethod
    def setUpTestData(cls):
        cls.make_records()

    def test_full_settlement_updates_same_op_and_records_actor_date(self):
        code = self.create()
        self.approve(code)
        paid = self.settle(code)
        self.assertFalse(paid['replayed'])
        self.assertEqual(paid['workflow']['status'], 'APPROVED')
        self.assertEqual(paid['workflow']['revision'], 3)
        self.assertEqual(paid['workflow']['financial']['status'], 'PAID')
        self.assertEqual(paid['workflow']['financial']['balance'], '0.00')
        self.assertFalse(paid['workflow']['reconciliation_required'])
        row = self.row(code, 'AUT', 'VALORD', 'VALOR QUITADO', 'statusD', 'PAGAMENTO', 'baixadopor')
        self.assertEqual(row['AUT'], 'Sim')
        self.assertEqual(row['VALORD'], row['VALOR QUITADO'])
        self.assertEqual(row['statusD'], 'Quitado')
        self.assertEqual(row['PAGAMENTO'].date().isoformat(), self.settlement_data()['paid_on'])
        self.assertEqual(row['baixadopor'], self.control.name)
        event = CentralPaymentOrderEvent.objects.get(action='SETTLED')
        self.assertEqual(event.actor_id, self.control.pk)
        self.assertEqual(event.settlement.amount, Decimal('123.45'))
        self.assertEqual(event.revision, 3)
        self.assert_counts(1, 1)

    def test_partial_payment_rejected_no_mutation_then_full(self):
        code = self.create()
        self.approve(code)
        original = self.row(code, 'VALOR QUITADO', 'statusD', 'PAGAMENTO', 'baixadopor')
        self.settle(code, expected=400, amount='40.00')
        self.settle(code, expected=400, amount='123.44')
        self.assertEqual(self.row(code, 'VALOR QUITADO', 'statusD', 'PAGAMENTO', 'baixadopor'), original)
        self.assertEqual(self.workflow(code)['revision'], 2)
        self.assertFalse(CentralPaymentOrderSettlement.objects.exists())
        payment = self.settle(code)
        self.assertEqual(payment['workflow']['financial']['status'], 'PAID')
        self.assertEqual(payment['workflow']['financial']['balance'], '0.00')
        self.assertFalse(payment['workflow']['actions']['settle'])
        self.assertFalse(payment['workflow']['reconciliation_required'])
        self.assertEqual(CentralPaymentOrderSettlement.objects.count(), 1)

    def test_retry_exact_payload_returns_original_after_integral_payment(self):
        code = self.create()
        self.approve(code)
        data = self.settlement_data()
        first = self.settle(code, **data)
        self.settle(code, expected=409, expected_revision=3)
        again = self.settle(code, expected=200, **data)
        self.assertTrue(again['replayed'])
        self.assertEqual(again['settlement'], first['settlement'])
        self.assertEqual(again['workflow']['revision'], 3)
        self.assertEqual(CentralPaymentOrderSettlement.objects.count(), 1)

    def test_idempotency_conflicts_actor_payload_and_other_order(self):
        code = self.create()
        self.approve(code)
        data = self.settlement_data()
        self.settle(code, **data)
        self.settle(code, expected=409, **{**data, 'amount': '41.00'})
        self.settle(code, self.board, expected=409, **data)
        other = self.create()
        self.approve(other)
        self.settle(other, expected=409, **data)
        self.assertEqual(CentralPaymentOrderSettlement.objects.count(), 1)

    def test_pending_and_rejected_blocked(self):
        code = self.create()
        self.settle(code, expected=409, expected_revision=1)
        result = self.api(self.board).post(self.path(code, 'reject'),
            {'expected_revision': 1, 'reason': 'Teste'}, format='json')
        self.assertEqual(result.status_code, 200)
        self.settle(code, expected=409)
        self.assertFalse(CentralPaymentOrderSettlement.objects.exists())

    def test_role_and_flag_defaults_fail_closed(self):
        code = self.create()
        self.approve(code)
        for actor in (self.hr, self.admin, self.buyer):
            self.settle(code, actor, expected=403)
        with override_settings(PAYMENT_ORDER_CENTRAL_SETTLEMENT_ROLES=[]):
            self.settle(code, expected=403)
            self.assertFalse(self.workflow(code, self.control)['actions']['settle'])
        with override_settings(PAYMENT_ORDER_CENTRAL_SETTLEMENT_ENABLED=False):
            self.settle(code, expected=503)
            self.assertFalse(self.workflow(code)['actions']['settle'])
        with override_settings(PAYMENT_ORDER_CENTRAL_WRITE_ENABLED=False):
            self.settle(code, expected=503)
        self.assertFalse(CentralPaymentOrderSettlement.objects.exists())

    def test_hr_only_own_rh_if_explicitly_enabled(self):
        common = self.create()
        self.approve(common)
        hr = self.create(self.hr)
        self.approve(hr)
        adm = self.create(pc='AD00001')
        self.approve(adm)
        with override_settings(PAYMENT_ORDER_CENTRAL_SETTLEMENT_ROLES=['RH']):
            self.settle(common, self.hr, expected=403)
            self.settle(adm, self.hr, expected=404)
            self.settle(hr, self.hr)
        self.assertEqual(CentralPaymentOrderSettlement.objects.count(), 1)

    def test_even_obsolete_flag_cannot_enable_partial_payment(self):
        code = self.create()
        self.approve(code)
        with override_settings(PAYMENT_ORDER_CENTRAL_PARTIAL_SETTLEMENT_ENABLED=True):
            self.settle(code, expected=400, amount='40.00')
            self.settle(code)
        self.assertEqual(CentralPaymentOrderSettlement.objects.count(), 1)

    def test_validate_amount_date_and_unknown_fields(self):
        code = self.create()
        self.approve(code)
        today = timezone.localdate(timezone=ZoneInfo('America/Sao_Paulo'))
        for kwargs in ({'amount': '0'}, {'amount': '-2'}, {'amount': '1.001'},
                       {'amount': '123.46'}, {'paid_on': (today + timedelta(days=1)).isoformat()},
                       {'paid_on': (today - timedelta(days=1)).isoformat()},
                       {'statusD': 'Quitado'}, {'reason': ''}):
            self.settle(code, expected=400, **kwargs)
        self.assertFalse(CentralPaymentOrderSettlement.objects.exists())

    def test_stale_revision_and_second_full_payment_rejected(self):
        code = self.create()
        self.approve(code)
        self.settle(code, expected=409, expected_revision=1)
        self.settle(code)
        self.settle(code, expected=409, expected_revision=3)
        self.assertEqual(CentralPaymentOrderSettlement.objects.count(), 1)

    def test_edit_and_reverse_approval_after_full_are_blocked(self):
        code = self.create()
        self.approve(code)
        self.settle(code)
        result = self.api(self.board).patch(self.path(code, 'workflow'),
            {'expected_revision': 3, 'amount': '200.00', 'reason': 'Teste'}, format='json')
        self.assertEqual(result.status_code, 409, result.data)
        result = self.api(self.board).post(self.path(code, 'reject'),
            {'expected_revision': 3, 'reason': 'Teste'}, format='json')
        self.assertEqual(result.status_code, 409, result.data)

    def test_external_ledger_changes_and_untracked_proof_block_payment(self):
        code = self.create()
        self.approve(code)
        with connection.cursor() as cursor:
            cursor.execute(f'INSERT INTO {ATTACHMENTS} (codconta,filename,storage_key,sha256,size_bytes) VALUES (%s,%s,%s,%s,%s)',
                           [code, 'test.pdf', 'synthetic/settlement-test.pdf', 'a'*64, 1])
        self.settle(code, expected=409)
        self.assertTrue(self.workflow(code)['reconciliation_required'])
        other = self.create()
        self.approve(other)
        with connection.cursor() as cursor:
            cursor.execute(f'UPDATE {LEDGER} SET "VALOR QUITADO"=%s WHERE "CODCONTA"=%s', ['10.00', other])
        self.settle(other, expected=409)
        self.assertTrue(self.workflow(other)['reconciliation_required'])
        self.assertFalse(CentralPaymentOrderSettlement.objects.exists())

    def test_external_historical_op_is_never_adopted(self):
        with connection.cursor() as cursor:
            cursor.execute(f'''INSERT INTO {LEDGER} ("TIPO","pc","lancamentoTipo","VENCIMENTO")
                VALUES ('D','PC25017','comum',%s) RETURNING "CODCONTA"''', [self.due])
            code = cursor.fetchone()[0]
        self.settle(code, expected=404)

    def test_inconsistent_settlement_record_blocks_later_payments(self):
        code = self.create()
        self.approve(code)
        self.settle(code)
        CentralPaymentOrderSettlement.objects.all().update(amount=Decimal("1.00"))
        self.assertTrue(self.workflow(code)['reconciliation_required'])
        self.settle(code, expected=409, expected_revision=3)

    def test_preexisting_partial_hub_payment_requires_reconciliation(self):
        code = self.create()
        self.approve(code)
        self.settle(code)
        # Simulate a partially paid OP from an earlier pilot, with coherent
        # metadata and a matching exact snapshot (synthetic test DB only).
        with connection.cursor() as cursor:
            cursor.execute(f'''UPDATE {LEDGER} SET "VALOR QUITADO"=40, "statusD"='Em Aberto',
                "PAGAMENTO"=NULL, "baixadopor"=NULL WHERE "CODCONTA"=%s''', [code])
            _, digest = row_snapshot(cursor, code)
        CentralPaymentOrderRequest.objects.filter(codconta=code).update(ledger_fingerprint=digest)
        CentralPaymentOrderSettlement.objects.filter(event__request__codconta=code).update(amount=Decimal('40.00'))
        state = self.workflow(code)
        self.assertTrue(state['reconciliation_required'])
        self.assertIsNone(state['financial'])
        self.assertFalse(state['actions']['settle'])
        self.settle(code, expected=409, expected_revision=3, amount='83.45')
        self.assertEqual(CentralPaymentOrderSettlement.objects.count(), 1)

    def test_db_error_rolls_back_ledger_metadata_and_event(self):
        code = self.create()
        self.approve(code)
        with patch('payment_orders.central_ledger_settlement.CentralPaymentOrderSettlement.objects.create',
                   side_effect=DatabaseError('Private error')):
            result = self.settle(code, expected=503)
            self.assertNotIn('Private error', str(result))
        self.assertEqual(self.row(code, 'VALOR QUITADO')['VALOR QUITADO'], 0)
        self.assertEqual(self.workflow(code)['revision'], 2)
        self.assertEqual(CentralPaymentOrderEvent.objects.count(), 2)
        self.assertFalse(CentralPaymentOrderSettlement.objects.exists())


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL central ledger')
@override_settings(ALLOWED_HOSTS=['testserver'], PAYMENT_ORDER_CENTRAL_READ_ENABLED=True,
                   PAYMENT_ORDER_CENTRAL_WRITE_ENABLED=True,
                   PAYMENT_ORDER_CENTRAL_SETTLEMENT_ENABLED=True,
                   PAYMENT_ORDER_CENTRAL_SETTLEMENT_ROLES=['DIRETORIA', 'CONTROLADORIA'])
class ConcurrentSettlementTests(SettlementFixture, TransactionTestCase):
    auto_proof = True
    def setUp(self):
        type(self).make_records()
        self.proof_root()

    def tearDown(self):
        CentralPaymentOrderProof.objects.filter(request__actor_id=self.control.pk).delete()
        CentralPaymentOrderSettlement.objects.filter(event__request__actor_id=self.control.pk).delete()
        CentralPaymentOrderEvent.objects.filter(request__actor_id=self.control.pk).delete()
        with connection.cursor() as cursor:
            cursor.execute(f'DELETE FROM {REQUESTS} WHERE actor_id=%s RETURNING codconta', [self.control.pk])
            ids = [row[0] for row in cursor.fetchall()]
            cursor.execute(f'DELETE FROM {ATTACHMENTS} WHERE codconta = ANY(%s)', [ids])
            cursor.execute(f'DELETE FROM {LEDGER} WHERE "CODCONTA" = ANY(%s)', [ids])
        super().tearDown()

    def _concurrent(self, code, requests):
        barrier = Barrier(2)
        def send(data):
            try:
                actor = User.objects.get(pk=self.control.pk)
                barrier.wait(timeout=10)
                result = self.api(actor).post(self.path(code, 'settle'), data, format='json')
                return result.status_code
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(send, data) for data in requests]
            return sorted(future.result(timeout=20) for future in futures)

    def test_concurrent_same_uuid_single_record(self):
        code = self.create()
        self.approve(code)
        data = self.settlement_data()
        self.assertEqual(self._concurrent(code, [data, data]), [200, 201])
        self.assertEqual(CentralPaymentOrderSettlement.objects.count(), 1)

    def test_concurrent_two_payments_same_revision_no_overpayment(self):
        code = self.create()
        self.approve(code)
        self.assertEqual(self._concurrent(code, [self.settlement_data(),
                                                self.settlement_data()]), [201, 409])
        self.assertEqual(self.row(code, 'VALOR QUITADO')['VALOR QUITADO'], Decimal('123.45'))
        self.assertEqual(CentralPaymentOrderSettlement.objects.count(), 1)
