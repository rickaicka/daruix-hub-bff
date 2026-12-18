"""Workflow integration tests: synthetic orders in the isolated test database."""
from unittest import skipUnless
from unittest.mock import patch

from django.db import DatabaseError, connection
from django.test import TestCase, override_settings

from payment_orders.central_ledger_read import ATTACHMENTS, LEDGER
from payment_orders.models import Bank, BankAccount, CentralPaymentOrderEvent, CentralPaymentOrderRequest
from payment_orders.tests.test_central_ledger_write import CentralFixture


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL central ledger')
@override_settings(ALLOWED_HOSTS=['testserver'], PAYMENT_ORDER_CENTRAL_READ_ENABLED=True,
                   PAYMENT_ORDER_CENTRAL_WRITE_ENABLED=True, PAYMENT_ORDER_ADMIN_PCS=['AD00001'])
class CentralWorkflowTests(CentralFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_records()
        cls.bank = Bank.objects.create(legacy_id=811, name='Banco ficticio', code='001')
        cls.account = BankAccount.objects.create(
            legacy_id=812, name='Conta ficticia', beneficiary=cls.beneficiary, bank=cls.bank,
            bank_label='Banco ficticio', branch='0001', account_number='00001234', account_digit='0',
            account_type='Conta corrente', operation='0', pix_type='EMAIL',
            pix_key='dummy-test@example.invalid')

    def create(self, actor=None, **kwargs):
        result = self.api(actor or self.control).post(self.url, self.payload(**kwargs), format='json')
        self.assertEqual(result.status_code, 201, result.data)
        return result.data['codconta']

    def path(self, code, endpoint='workflow'):
        return f'/api/payment-orders/central/{code}/{endpoint}/'

    def get(self, code, actor=None, expected=200):
        result = self.api(actor or self.board).get(self.path(code))
        self.assertEqual(result.status_code, expected, result.data)
        return result.data

    def edit(self, code, actor=None, expected=200, revision=1, **changes):
        result = self.api(actor or self.control).patch(self.path(code),
            {'expected_revision': revision, 'reason': 'Revisão de teste', **changes}, format='json')
        self.assertEqual(result.status_code, expected, result.data)
        return result.data

    def decide(self, code, action, actor=None, expected=200, revision=1, reason='Revisão de teste'):
        result = self.api(actor or self.board).post(self.path(code, action),
            {'expected_revision': revision, 'reason': reason}, format='json')
        self.assertEqual(result.status_code, expected, result.data)
        return result.data

    def row(self, code, *fields):
        columns = ', '.join(f'"{field}"' for field in fields)
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT {columns} FROM {LEDGER} WHERE "CODCONTA"=%s', [code])
            return dict(zip(fields, cursor.fetchone()))

    def test_initial_state_and_history_no_historical_adoption(self):
        code = self.create()
        state = self.get(code, self.control)
        self.assertEqual((state['status'], state['revision']), ('PENDING', 1))
        self.assertEqual(state['created_by_id'], self.control.pk)
        self.assertEqual(state['actions'], {'edit': True, 'approve': False, 'reject': False, 'settle': False, 'attach_proof': False, 'void_proof': False})
        self.assertEqual(state['events'][0]['action'], 'CREATED')
        self.assertFalse(state['reconciliation_required'])
        with connection.cursor() as cursor:
            cursor.execute(f'''INSERT INTO {LEDGER} ("TIPO","pc","lancamentoTipo","VENCIMENTO")
                VALUES ('D','PC25017','comum',%s) RETURNING "CODCONTA"''', [self.due])
            legacy = cursor.fetchone()[0]
        self.get(legacy, expected=404)
        self.edit(legacy, self.board, expected=404, amount='9.00')
        self.assert_counts(2, 1)

    def test_creator_can_edit_before_first_approval_and_audit(self):
        code = self.create()
        self.edit(code, self.admin, expected=403, amount='110.00')
        self.edit(code, self.hr, expected=403, amount='110.00')
        changed = self.edit(code, amount='110.50', notes='Private test note')
        self.assertEqual(changed['revision'], 2)
        self.assertEqual(changed['events'][0]['actor_id'], self.control.pk)
        self.assertEqual(changed['events'][0]['changes']['VALORD'], {'before': '123.4500', 'after': '110.5000'})
        self.assertEqual(changed['events'][0]['changes']['OBS'], {'changed': True})
        self.assertNotIn('Private test note', str(changed))
        self.assert_counts(1, 1)

    def test_approval_and_rejection_preserve_payment_status(self):
        code = self.create()
        self.decide(code, 'approve', self.control, expected=403)
        approved = self.decide(code, 'approve', self.admin)
        self.assertEqual(approved['status'], 'APPROVED')
        self.assertIsNotNone(approved['first_approved_at'])
        row = self.row(code, 'AUT', 'autorizadoPor', 'autorizadoEm', 'statusD', 'PAGAMENTO', 'VALOR QUITADO')
        self.assertEqual(row['AUT'], 'Sim')
        self.assertEqual(row['autorizadoPor'], self.admin.name)
        self.assertIsNotNone(row['autorizadoEm'])
        self.assertEqual((row['statusD'], row['PAGAMENTO'], row['VALOR QUITADO']), ('Em Aberto', None, 0))
        self.decide(code, 'approve', revision=2, expected=409)
        self.decide(code, 'reject', revision=2, reason='', expected=400)
        rejected = self.decide(code, 'reject', revision=2)
        self.assertEqual(rejected['status'], 'REJECTED')
        self.assertEqual(approved['first_approved_at'], rejected['first_approved_at'])
        self.assertEqual(self.row(code, 'AUT', 'autorizadoPor', 'autorizadoEm', 'statusD'),
                         {'AUT': 'Não', 'autorizadoPor': None, 'autorizadoEm': None, 'statusD': 'Em Aberto'})

    def test_board_edit_revokes_approval_without_resetting_first_approval(self):
        code = self.create()
        approved = self.decide(code, 'approve')
        self.edit(code, expected=403, revision=2, amount='200.00')
        reopened = self.edit(code, self.board, revision=2, amount='200.00')
        self.assertEqual(reopened['status'], 'PENDING')
        self.assertEqual(reopened['first_approved_at'], approved['first_approved_at'])
        self.assertEqual(self.row(code, 'AUT', 'autorizadoPor'), {'AUT': 'Não', 'autorizadoPor': None})
        self.edit(code, expected=403, revision=3, amount='210.00')
        self.assertEqual(self.decide(code, 'approve', revision=3)['revision'], 4)
        self.assert_counts(1, 1)

    def test_rejected_never_approved_can_be_reopened_by_creator(self):
        code = self.create()
        self.decide(code, 'reject')
        reopened = self.edit(code, revision=2, description='Correção')
        self.assertEqual((reopened['status'], reopened['revision']), ('PENDING', 3))
        self.assertIsNone(reopened['first_approved_at'])

    def test_stale_revision_and_external_change_block_every_mutation(self):
        code = self.create()
        self.edit(code, description='Versao 2')
        self.edit(code, expected=409, amount='200.00')
        self.decide(code, 'approve', expected=409)
        with connection.cursor() as cursor:
            cursor.execute(f'UPDATE {LEDGER} SET "responsavel"=%s WHERE "CODCONTA"=%s', ['External writer', code])
        self.assertTrue(self.get(code)['reconciliation_required'])
        self.assertEqual(self.get(code)['actions'], {'edit': False, 'approve': False, 'reject': False, 'settle': False, 'attach_proof': False, 'void_proof': False})
        self.edit(code, revision=2, expected=409, amount='200.00')
        self.decide(code, 'approve', revision=2, expected=409)
        self.decide(code, 'reject', revision=2, expected=409)
        self.assertEqual(self.row(code, 'responsavel', 'LANÇAMENTO'), {'responsavel': 'External writer', 'LANÇAMENTO': 'Versao 2'})
        self.assertEqual(CentralPaymentOrderEvent.objects.count(), 2)

    def test_previous_requests_without_verified_snapshot_blocked(self):
        code = self.create()
        CentralPaymentOrderRequest.objects.filter(codconta=code).update(ledger_fingerprint='')
        self.assertTrue(self.get(code)['reconciliation_required'])
        self.edit(code, expected=409, amount='200.00')
        self.decide(code, 'approve', expected=409)

    def test_destination_is_preserved_unless_explicitly_replaced(self):
        code = self.create(payment_method='PIX', bank_account=self.account.pk, pix_mode='KEY')
        self.account.pix_key = 'new-key@example.invalid'
        self.account.save(update_fields=['pix_key'])
        self.edit(code, description='Teste')
        self.assertEqual(self.row(code, 'pixChave'), {'pixChave': 'dummy-test@example.invalid'})
        result = self.edit(code, revision=2, destination={'beneficiary': self.beneficiary.pk,
                           'supplier': self.supplier.pk, 'payment_method': 'DINHEIRO'})
        row = self.row(code, 'contaBancariaId', 'pixChave', 'pixTipo', 'pix', 'dinheiro', 'ag', 'cc')
        self.assertEqual(row, {'contaBancariaId': None, 'pixChave': None, 'pixTipo': None,
                              'pix': False, 'dinheiro': True, 'ag': '-', 'cc': '-'})
        self.assertNotIn('dummy-test@example.invalid', str(result))
        self.edit(code, revision=3, expected=400, destination={'beneficiary': self.beneficiary.pk,
                  'payment_method': 'PIX', 'bank_account': 99999, 'pix_mode': 'KEY'})

    def test_strict_payload_and_invalid_pc(self):
        code = self.create(self.hr)
        for changes in ({'AUT': 'Sim'}, {'kind': 'COMUM'}, {'amount': '0'},
                        {'due_date': '2019-01-01'}, {'destination': {'payment_method': 'PIX'}},
                        {'description': 'Avulsa de teste'}, {'codconta': 9}):
            self.edit(code, self.hr, expected=400, **changes)
        self.edit(code, self.hr, expected=403, pc='AD00001')
        self.assertEqual(self.get(code)['revision'], 1)
        self.assert_counts(1, 1)

    def test_scope_and_history_of_administrative_pc(self):
        code = self.create(self.board, pc='AD00001')
        self.get(code, self.hr, expected=404)
        self.edit(code, self.board, pc='PC25017')
        self.assertEqual(self.get(code, self.hr)['events'], [])

    def test_flag_gates_and_rollback_on_audit_error(self):
        code = self.create()
        with override_settings(PAYMENT_ORDER_CENTRAL_WRITE_ENABLED=False):
            self.assertFalse(self.get(code)['actions']['edit'])
            self.edit(code, expected=503, amount='200.00')
            self.decide(code, 'approve', expected=503)
        with override_settings(PAYMENT_ORDER_CENTRAL_READ_ENABLED=False):
            self.get(code, expected=503)
        with patch('payment_orders.central_ledger_workflow.record_event', side_effect=DatabaseError('private')):
            result = self.edit(code, expected=503, amount='200.00')
            self.assertNotIn('private', str(result))
            self.decide(code, 'approve', expected=503)
        self.assertEqual(self.get(code)['revision'], 1)
        self.assertEqual(self.row(code, 'AUT')['AUT'], 'Não')
        self.assertEqual(CentralPaymentOrderEvent.objects.count(), 1)
        self.assert_counts(1, 1)

    def test_separate_payment_proof_blocks_manual_workflow(self):
        code = self.create()
        with connection.cursor() as cursor:
            cursor.execute(f'INSERT INTO {ATTACHMENTS} (codconta,filename,storage_key,sha256,size_bytes) VALUES (%s,%s,%s,%s,%s)',
                           [code, 'test.pdf', 'synthetic/test.pdf', 'a'*64, 1])
        self.assertTrue(self.get(code)['reconciliation_required'])
        self.edit(code, expected=409, amount='200.00')
        self.decide(code, 'approve', expected=409)
