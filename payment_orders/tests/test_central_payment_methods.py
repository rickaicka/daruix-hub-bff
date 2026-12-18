"""Bank snapshots and payment flags, using only synthetic catalog data."""
from unittest import skipUnless
from django.db import connection
from django.test import TestCase, override_settings

from payment_orders.central_ledger_read import LEDGER
from payment_orders.central_payment_methods import ALL_FLAGS, METHODS
from payment_orders.models import Bank, BankAccount, Beneficiary
from payment_orders.tests.test_central_ledger_write import CentralFixture


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL central ledger')
@override_settings(ALLOWED_HOSTS=['testserver'], PAYMENT_ORDER_CENTRAL_READ_ENABLED=True,
                   PAYMENT_ORDER_CENTRAL_WRITE_ENABLED=True, PAYMENT_ORDER_ADMIN_PCS=['AD00001'])
class CentralPaymentMethodsTests(CentralFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_records()
        cls.bank = Bank.objects.create(legacy_id=811, name='Banco ficticio', code='001')
        cls.account = BankAccount.objects.create(
            legacy_id=812, name='Conta ficticia', beneficiary=cls.beneficiary, bank=cls.bank,
            bank_label='Banco ficticio', branch='0001', account_number='00001234', account_digit='0',
            account_type='Conta corrente', operation='0', pix_type='EMAIL',
            pix_key='dummy-test@example.invalid')
        cls.key_account = BankAccount.objects.create(
            legacy_id=813, name='Chave ficticia', beneficiary=cls.beneficiary,
            pix_type='EMAIL', pix_key='key-only@example.invalid')

    def post(self, expected=201, **kwargs):
        result = self.api(self.board).post(self.url, self.payload(**kwargs), format='json')
        self.assertEqual(result.status_code, expected, result.data)
        return result

    def ledger_values(self, codconta, *fields):
        columns = ', '.join(f'"{name}"' for name in fields)
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT {columns} FROM {LEDGER} WHERE "CODCONTA"=%s', [codconta])
            return dict(zip(fields, cursor.fetchone()))

    def test_all_eight_methods_select_exactly_one_legacy_flag(self):
        for method, flag in METHODS.items():
            kwargs = {'payment_method': method}
            if method == 'DEPOSITO':
                kwargs['bank_account'] = self.account.pk
            if method == 'PIX':
                kwargs.update(bank_account=self.key_account.pk, pix_mode='KEY')
            result = self.post(**kwargs)
            self.assertEqual(result.data['order']['payment_methods'], [method])
            flags = self.ledger_values(result.data['codconta'], *ALL_FLAGS)
            self.assertEqual(flags, {name: name == flag for name in ALL_FLAGS})
        self.assert_counts(8, 8)

    def test_deposit_copies_snapshot_not_hub_primary_key(self):
        result = self.post(payment_method='DEPOSITO', bank_account=self.account.pk)
        row = self.ledger_values(result.data['codconta'], 'contaBancariaId', 'ag', 'cc', 'nombanco',
             'numbanco', 'contatipo', 'operacaoNumero', 'bc', 'c-c', 'poup', 'pixChave', 'pixTipo')
        self.assertEqual(row, {
            'contaBancariaId': 812, 'ag': '0001', 'cc': '00001234-0',
            'nombanco': 'Banco ficticio', 'numbanco': '001', 'contatipo': 'Conta corrente',
            'operacaoNumero': '0', 'bc': '-', 'c-c': None, 'poup': None,
            'pixChave': None, 'pixTipo': None,
        })
        # No raw bank info in the public central read projection.
        self.assertNotIn('00001234', str(result.data))
        detail = self.api(self.board).get(f'/api/payment-orders/central/{result.data["codconta"]}/')
        self.assertEqual(detail.data['payment_methods'], ['DEPOSITO'])
        for field in row:
            self.assertNotIn(field, detail.data['data'])

    def test_pix_by_key_accepts_key_only_account(self):
        result = self.post(payment_method='PIX', bank_account=self.key_account.pk, pix_mode='KEY')
        row = self.ledger_values(result.data['codconta'], 'contaBancariaId', 'pixTipo',
                                 'pixChave', 'ag', 'cc', 'nombanco', 'numbanco')
        self.assertEqual(row, {'contaBancariaId': 813, 'pixTipo': 'EMAIL',
                               'pixChave': 'key-only@example.invalid',
                               'ag': '-', 'cc': '-', 'nombanco': '-', 'numbanco': '-'})
        self.assertNotIn('key-only@example.invalid', str(result.data))
        self.assert_counts(1, 1)

    def test_pix_by_key_does_not_copy_unused_bank_coords(self):
        result = self.post(payment_method='PIX', bank_account=self.account.pk, pix_mode='KEY')
        row = self.ledger_values(result.data['codconta'], 'pixChave', 'ag', 'cc', 'numbanco')
        self.assertEqual(row, {'pixChave': 'dummy-test@example.invalid', 'ag': '-', 'cc': '-', 'numbanco': '-'})

    def test_pix_by_account_does_not_copy_unused_key(self):
        result = self.post(payment_method='PIX', bank_account=self.account.pk, pix_mode='ACCOUNT')
        row = self.ledger_values(result.data['codconta'], 'ag', 'cc', 'pixChave', 'pixTipo', 'contaBancariaId')
        self.assertEqual(row, {'ag': '0001', 'cc': '00001234-0',
                               'pixChave': None, 'pixTipo': None, 'contaBancariaId': 812})

    def test_optional_account_for_other_methods_requires_valid_snapshot(self):
        no_account = self.post(payment_method='DDA')
        self.assertIsNone(self.ledger_values(no_account.data['codconta'], 'contaBancariaId')['contaBancariaId'])
        with_account = self.post(payment_method='CHEQUE', bank_account=self.account.pk)
        self.assertEqual(self.ledger_values(with_account.data['codconta'], 'cc'), {'cc': '00001234-0'})
        self.post(expected=400, payment_method='CHEQUE', bank_account=self.key_account.pk)
        self.assert_counts(2, 2)

    def test_invalid_modalities_and_raw_bank_fields_rejected(self):
        for values in (
            {'payment_method': 'DEPOSITO'},
            {'payment_method': 'PIX', 'pix_mode': 'KEY'},
            {'payment_method': 'PIX', 'bank_account': self.account.pk},
            {'payment_method': 'PIX', 'bank_account': self.account.pk, 'pix_mode': 'UNKNOWN'},
            {'payment_method': 'DDA', 'pix_mode': 'KEY'},
            {'payment_method': ['DINHEIRO', 'PIX']},
            {'payment_method': 'DINHEIRO + PIX'},
            {'pixChave': 'secret raw key'},
            {'contaBancariaId': 812},
            {'ag': '123'}, {'deposito': True},
        ):
            self.post(expected=400, **values)
        self.assert_counts(0, 0)

    def test_account_ownership_active_and_legacy_identity_enforced(self):
        other = Beneficiary.objects.create(name='Outro', legacy_id=850)
        wrong = BankAccount.objects.create(name='Outra', beneficiary=other, legacy_id=851,
                                           pix_type='EMAIL', pix_key='other@example.invalid')
        inactive = BankAccount.objects.create(name='Inativa', beneficiary=self.beneficiary,
                        is_active=False, legacy_id=852, pix_type='EMAIL', pix_key='inactive@example.invalid')
        no_legacy = BankAccount.objects.create(name='Sem origem', beneficiary=self.beneficiary,
                                     pix_type='EMAIL', pix_key='unlinked@example.invalid')
        for key in (wrong.pk, inactive.pk, no_legacy.pk, 999999):
            self.post(expected=400, payment_method='PIX', bank_account=key, pix_mode='KEY')
        self.assert_counts(0, 0)

    def test_bank_missing_inactive_incomplete_or_overflow_refused(self):
        self.post(expected=400, payment_method='DEPOSITO', bank_account=self.key_account.pk)
        self.bank.is_active = False
        self.bank.save(update_fields=['is_active'])
        self.post(expected=400, payment_method='DEPOSITO', bank_account=self.account.pk)
        self.bank.is_active = True
        self.bank.save(update_fields=['is_active'])
        for field, value in (('branch', ' '), ('account_number', '-'),
                             ('account_number', '9'*50), ('account_type', '')):
            old_value = getattr(self.account, field)
            setattr(self.account, field, value)
            self.account.save(update_fields=[field])
            response = self.post(expected=400, payment_method='DEPOSITO', bank_account=self.account.pk)
            self.assertNotIn('9'*50, str(response.data))
            setattr(self.account, field, old_value)
            self.account.save(update_fields=[field])
        self.assert_counts(0, 0)

    def test_pix_requires_key_and_type_or_coordinates(self):
        self.post(expected=400, payment_method='PIX', bank_account=self.key_account.pk, pix_mode='ACCOUNT')
        for field in ('pix_key', 'pix_type'):
            old = getattr(self.key_account, field)
            setattr(self.key_account, field, '-')
            self.key_account.save(update_fields=[field])
            self.post(expected=400, payment_method='PIX', bank_account=self.key_account.pk, pix_mode='KEY')
            setattr(self.key_account, field, old)
            self.key_account.save(update_fields=[field])
        self.assert_counts(0, 0)

    def test_snapshot_and_idempotency_survive_catalog_change(self):
        client = self.api(self.board)
        payload = self.payload(payment_method='DEPOSITO', bank_account=self.account.pk)
        first = client.post(self.url, payload, format='json')
        self.assertEqual(first.status_code, 201, first.data)
        code = first.data['codconta']
        self.account.account_number = '98765'
        self.account.save(update_fields=['account_number'])
        replay = client.post(self.url, payload, format='json')
        self.assertEqual(replay.status_code, 200, replay.data)
        self.assertEqual(replay.data['codconta'], code)
        self.assertEqual(self.ledger_values(code, 'cc'), {'cc': '00001234-0'})
        conflict = client.post(self.url, {**payload, 'payment_method': 'PIX', 'pix_mode': 'ACCOUNT'}, format='json')
        self.assertEqual(conflict.status_code, 409)
        second = self.post(payment_method='DEPOSITO', bank_account=self.account.pk)
        self.assertEqual(self.ledger_values(second.data['codconta'], 'cc'), {'cc': '98765-0'})
        self.assert_counts(2, 2)

    def test_old_payload_digest_compatible_with_explicit_nulls(self):
        client = self.api(self.board)
        previous_shape = self.payload()
        first = client.post(self.url, previous_shape, format='json')
        self.assertEqual(first.status_code, 201, first.data)
        next_shape = {**previous_shape, 'bank_account': None, 'pix_mode': None}
        replay = client.post(self.url, next_shape, format='json')
        self.assertEqual(replay.status_code, 200, replay.data)
        self.assertEqual(first.data['codconta'], replay.data['codconta'])
        self.assert_counts(1, 1)

    def test_historical_empty_and_multiple_methods_are_not_normalized(self):
        with connection.cursor() as cursor:
            cursor.execute(f'''INSERT INTO {LEDGER} ("TIPO", "pc", "lancamentoTipo", "VENCIMENTO", "duplicata", "pix")
                VALUES ('D', %s, 'comum', %s, TRUE, TRUE), ('D', %s, 'comum', %s, NULL, FALSE)
                RETURNING "CODCONTA"''', [self.proposal.code, self.due, self.proposal.code, self.due])
            ids = [row[0] for row in cursor.fetchall()]
        client = self.api(self.board)
        first = client.get(f'/api/payment-orders/central/{ids[0]}/')
        second = client.get(f'/api/payment-orders/central/{ids[1]}/')
        self.assertEqual(first.data['payment_methods'], ['DUPLICATA', 'PIX'])
        self.assertEqual(second.data['payment_methods'], [])
        self.assertEqual(self.ledger_values(ids[0], 'duplicata', 'pix'), {'duplicata': True, 'pix': True})
        self.assertEqual(self.ledger_values(ids[1], 'duplicata', 'pix'), {'duplicata': None, 'pix': False})
        self.assert_counts(2, 0)
