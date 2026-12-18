"""Proof flows with synthetic PDFs and a temporary private directory."""
import hashlib
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection, transaction
from django.test import TestCase, override_settings
from pypdf import PdfWriter

from payment_orders.central_ledger_read import ATTACHMENTS, LEDGER
from payment_orders.models import CentralPaymentOrderProof, CentralPaymentOrderSettlement
from payment_orders.tests.test_central_ledger_settlement import SettlementFixture


def pdf(width=100):
    writer = PdfWriter()
    writer.add_blank_page(width=width, height=100)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL central ledger')
@override_settings(ALLOWED_HOSTS=['testserver'], PAYMENT_ORDER_CENTRAL_READ_ENABLED=True,
                   PAYMENT_ORDER_CENTRAL_WRITE_ENABLED=True, PAYMENT_ORDER_ADMIN_PCS=['AD00001'],
                   PAYMENT_ORDER_CENTRAL_SETTLEMENT_ENABLED=True,
                   PAYMENT_ORDER_CENTRAL_SETTLEMENT_ROLES=['DIRETORIA', 'CONTROLADORIA'],
                   PAYMENT_ORDER_CENTRAL_PROOF_READ_ENABLED=True,
                   PAYMENT_ORDER_CENTRAL_PROOF_UPLOAD_ENABLED=True)
class CentralProofTests(SettlementFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_records()

    def setUp(self):
        self.temp = TemporaryDirectory(prefix='daruix-proof-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        opts = override_settings(PAYMENT_ORDER_PRIVATE_ATTACHMENTS_ROOT=str(self.root))
        opts.enable()
        self.addCleanup(opts.disable)

    def approved(self, creator=None, **kwargs):
        code = self.create(creator, **kwargs)
        self.approve(code)
        return code

    def upload(self, code, *, actor=None, expected=201, upload_id=None, content=None,
               name='comprovante.pdf', amount='40.00', revision=2, **kwargs):
        result = self.api(actor or self.control).post(self.path(code, 'attachments'),
            {'upload_id': upload_id or str(uuid4()), 'expected_revision': revision, 'amount': amount,
             'file': SimpleUploadedFile(name, pdf() if content is None else content, 'application/pdf'),
             **kwargs}, format='multipart')
        self.assertEqual(result.status_code, expected, result.data)
        return result.data

    def void(self, code, attachment_id, expected=200, actor=None):
        result = self.api(actor or self.control).post(self.path(code, f'attachments/{attachment_id}/void'),
            {'reason': 'Comprovante incorreto'}, format='json')
        self.assertEqual(result.status_code, expected, result.data)
        return result.data

    def get_list(self, code, actor=None, expected=200, query=''):
        response = self.api(actor or self.board).get(self.path(code, 'attachments') + query)
        self.assertEqual(response.status_code, expected, response.data)
        return response.data

    def download(self, code, attachment_id, actor=None, expected=200):
        result = self.api(actor or self.board).get(self.path(code, f'attachments/{attachment_id}'))
        self.assertEqual(result.status_code, expected, getattr(result, 'data', None))
        if expected == 200:
            self.assertIn('attachment;', result['Content-Disposition'])
            self.assertEqual(result['Content-Type'], 'application/octet-stream')
            self.assertEqual(result['Cache-Control'], 'private, no-store')
            content = b''.join(result.streaming_content)
            # Django's test client closes the streaming response when exhausted.
            return content
        return result.data

    def legacy_attachment(self, code, *, content=None):
        content = pdf() if content is None else content
        key = 'legacy-access/' + 'a'*64 + '-' + 'b'*64 + '/attachments/0000000001-00001.bin'
        target = self.root / key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        with connection.cursor() as cursor:
            cursor.execute(f'''INSERT INTO {ATTACHMENTS} (codconta,filename,storage_key,sha256,size_bytes)
                VALUES (%s,%s,%s,%s,%s) RETURNING id''',
                [code, 'historico.pdf', key, hashlib.sha256(content).hexdigest(), len(content)])
            return cursor.fetchone()[0], target

    def historical(self, pc='PC25017'):
        with connection.cursor() as cursor:
            cursor.execute(f'''INSERT INTO {LEDGER} ("TIPO","pc","lancamentoTipo","VENCIMENTO")
                VALUES ('D',%s,'comum',%s) RETURNING "CODCONTA"''', [pc, self.due])
            return cursor.fetchone()[0]

    def test_multiple_pdfs_before_integral_settlement(self):
        code = self.approved()
        self.settle(code, expected=409)
        first = self.upload(code)['proof']
        self.assertEqual(first['status'], 'PENDING')
        self.assertIsNone(first['settlement_id'])
        self.assertEqual(self.row(code, 'VALOR QUITADO')['VALOR QUITADO'], 0)
        self.settle(code, expected=409)
        self.upload(code, amount='83.46', content=pdf(110), expected=400)
        second = self.upload(code, amount='83.45', actor=self.board, content=pdf(110))['proof']
        self.assertEqual(second['uploaded_by_id'], self.board.pk)
        self.assertFalse(CentralPaymentOrderSettlement.objects.exists())
        self.assertEqual(self.workflow(code)['financial']['status'], 'OPEN')
        self.assertTrue(self.workflow(code)['actions']['settle'])
        self.assertEqual(self.row(code, 'statusD')['statusD'], 'Em Aberto')
        settlement = self.settle(code)['settlement']['settlement_id']
        self.assertEqual(CentralPaymentOrderSettlement.objects.count(), 1)
        self.assertEqual(CentralPaymentOrderProof.objects.filter(settlement_id=settlement).count(), 2)
        self.assert_counts(1, 1)
        self.assertEqual({x['status'] for x in self.get_list(code)['items']}, {'LINKED'})
        self.assertEqual(self.download(code, first['id']), pdf())
        self.assertEqual(self.download(code, second['id']), pdf(110))
        self.assertFalse(self.workflow(code)['reconciliation_required'])
        self.assertNotIn('hub-payments', str(self.get_list(code)))
        self.upload(code, content=pdf(120), expected=409, revision=3)
        self.void(code, first['id'], expected=409)

    def test_invalidation_preserves_audit_and_excludes_amount(self):
        code = self.approved()
        first = self.upload(code, amount='123.45')['proof']
        self.assertTrue(self.workflow(code)['actions']['settle'])
        self.void(code, first['id'], actor=self.hr, expected=403)
        invalid = self.void(code, first['id'])
        self.assertEqual(invalid['status'], 'VOIDED')
        self.assertEqual(invalid['voided_by_id'], self.control.pk)
        self.assertEqual(self.download(code, first['id']), pdf())
        self.assertFalse(self.workflow(code)['actions']['settle'])
        self.settle(code, expected=409)
        second = self.upload(code, amount='123.45')['proof']
        self.settle(code)
        self.assertEqual(CentralPaymentOrderProof.objects.filter(settlement__isnull=False).count(), 1)
        self.assertEqual({x['status'] for x in self.get_list(code)['items']}, {'LINKED','VOIDED'})
        self.assertNotEqual(first['id'], second['id'])

    def test_individual_value_validation_and_void_before_edit(self):
        code = self.approved()
        for amount in ('0', '-1', '1.001', '123.46'):
            self.upload(code, amount=amount, expected=400)
        first = self.upload(code)['proof']
        self.assertFalse(self.workflow(code)['actions']['edit'])
        result = self.api(self.board).patch(self.path(code, 'workflow'),
            {'expected_revision': 2, 'amount': '200.00', 'reason': 'Teste'}, format='json')
        self.assertEqual(result.status_code, 409, result.data)
        self.void(code, first['id'])
        self.assertTrue(self.workflow(code)['actions']['edit'])
        self.assertEqual(self.workflow(code)['proofs']['declared_total'], '0.00')

    def test_declared_amount_tampering_blocks_quit(self):
        code = self.approved()
        first = self.upload(code)['proof']
        CentralPaymentOrderProof.objects.filter(attachment_id=first['id']).update(amount='123.45')
        self.assertTrue(self.workflow(code)['reconciliation_required'])
        self.settle(code, expected=409)

    def test_retry_uuid_exact_and_duplicate_file(self):
        code = self.approved()
        upload_id = str(uuid4())
        a = self.upload(code, upload_id=upload_id)
        b = self.upload(code, expected=200, upload_id=upload_id)
        self.assertTrue(b['replayed'])
        self.assertEqual(a['proof']['id'], b['proof']['id'])
        self.upload(code, expected=409, upload_id=upload_id, content=pdf(120))
        self.upload(code, expected=409, upload_id=upload_id, amount='41.00')
        self.upload(code, expected=409)
        self.upload(code, actor=self.board, expected=409, upload_id=upload_id)
        self.assertEqual(CentralPaymentOrderProof.objects.count(), 1)
        self.assertEqual(len(list((self.root / 'hub-payments').iterdir())), 1)

    def test_upload_requires_authorized_profile_and_own_op_scope(self):
        code = self.approved()
        for actor in (self.hr, self.admin, self.buyer):
            self.upload(code, actor=actor, expected=403)
        restricted = self.approved(pc='AD00001')
        with override_settings(PAYMENT_ORDER_CENTRAL_SETTLEMENT_ROLES=['RH']):
            self.upload(code, actor=self.hr, expected=403)
            self.upload(restricted, actor=self.hr, expected=404)
        self.assertFalse(CentralPaymentOrderProof.objects.exists())
        self.assertFalse((self.root / 'hub-payments').exists())

    def test_upload_uuid_cannot_be_reused_for_another_op(self):
        code = self.approved()
        other = self.approved()
        upload_id = str(uuid4())
        self.upload(code, upload_id=upload_id)
        self.upload(other, upload_id=upload_id, expected=409)
        self.assertEqual(CentralPaymentOrderProof.objects.count(), 1)

    def test_pending_or_stale_revision_cannot_upload(self):
        code = self.create()
        self.upload(code, revision=1, expected=409)
        self.approve(code)
        self.upload(code, revision=1, expected=409)
        self.upload(code)

    def test_invalid_pdf_name_content_limit_and_extra_field(self):
        code = self.approved()
        for kwargs in ({'name': 'malware.exe'}, {'content': b'not a pdf'},
                       {'content': b'%PDF-1.7\nunfinished'}, {'unexpected': 'x'},
                       {'content': b''}):
            self.upload(code, expected=400, **kwargs)
        with patch('payment_orders.central_proof_storage.MAX_PROOF_BYTES', 10):
            self.upload(code, expected=400)
        self.assertFalse(CentralPaymentOrderProof.objects.exists())
        self.assertEqual(list((self.root/'hub-payments').glob('*.pdf')), [])

    def test_disabled_flags_and_unconfigured_root(self):
        code = self.approved()
        with override_settings(PAYMENT_ORDER_CENTRAL_PROOF_UPLOAD_ENABLED=False):
            self.upload(code, expected=503)
        with override_settings(PAYMENT_ORDER_CENTRAL_PROOF_READ_ENABLED=False):
            self.get_list(code, expected=503)
            self.upload(code, expected=503)
        with override_settings(PAYMENT_ORDER_CENTRAL_WRITE_ENABLED=False):
            self.upload(code, expected=503)
        with override_settings(PAYMENT_ORDER_PRIVATE_ATTACHMENTS_ROOT=''):
            self.upload(code, expected=503)
        self.assertFalse(CentralPaymentOrderProof.objects.exists())

    def test_legacy_read_only_download_and_pc_scope(self):
        code = self.historical()
        attachment, target = self.legacy_attachment(code)
        item = self.get_list(code)['items'][0]
        self.assertEqual(item['source'], 'LEGACY')
        self.assertIsNone(item['settlement_id'])
        self.assertEqual(self.download(code, attachment), target.read_bytes())
        self.upload(code, expected=404)
        hidden = self.historical('AD00001')
        self.get_list(hidden, self.hr, expected=404)
        self.download(hidden, attachment, self.hr, expected=404)
        self.download(code, attachment, self.buyer, expected=403)

    def test_cross_op_download_forbidden_and_pagination(self):
        code = self.approved()
        first = self.upload(code)['proof']['id']
        second = self.upload(code, content=pdf(110))['proof']['id']
        other = self.approved()
        self.download(other, first, expected=404)
        page = self.get_list(code, query='?limit=1')
        self.assertEqual(page['next_after_id'], first)
        page2 = self.get_list(code, query=f'?limit=1&after_id={first}')
        self.assertEqual(page2['items'][0]['id'], second)
        self.assertIsNone(page2['next_after_id'])

    def test_file_missing_or_tampered_not_served(self):
        code = self.approved()
        upload_id = str(uuid4())
        result = self.upload(code, upload_id=upload_id, amount='123.45')
        target = self.root / 'hub-payments' / (upload_id.replace('-', '') + '.pdf')
        target.write_bytes(b'changed')
        self.download(code, result['proof']['id'], expected=503)
        self.settle(code, expected=503)
        target.unlink()
        self.download(code, result['proof']['id'], expected=503)
        # Exact retry re-publishes verified original bytes; no new row.
        self.upload(code, expected=200, upload_id=upload_id, amount='123.45')
        self.assertEqual(self.download(code, result['proof']['id']), pdf())

    def test_attachment_metadata_tamper_blocks_download_and_later_settlement(self):
        code = self.approved()
        proof = self.upload(code)['proof']
        with connection.cursor() as cursor:
            cursor.execute(f'UPDATE {ATTACHMENTS} SET filename=%s WHERE id=%s', ['other.pdf', proof['id']])
        self.download(code, proof['id'], expected=409)
        self.assertTrue(self.workflow(code)['reconciliation_required'])
        self.settle(code, expected=409)

    def test_symlinks_not_followed_and_public_media_rejected(self):
        code = self.approved()
        with TemporaryDirectory(prefix='daruix-proof-outside-') as outside:
            (self.root/'hub-payments').symlink_to(outside, target_is_directory=True)
            self.upload(code, expected=503)
            self.assertEqual(list(Path(outside).iterdir()), [])
        (self.root/'hub-payments').unlink()
        with override_settings(MEDIA_ROOT=str(self.root)):
            self.upload(code, expected=503)
        self.assertFalse(CentralPaymentOrderProof.objects.exists())

    def test_database_failure_rolls_back_link_and_retry_reuses_file(self):
        code = self.approved()
        upload_id = str(uuid4())
        with patch('payment_orders.central_ledger_proofs.CentralPaymentOrderProof.objects.create',
                   side_effect=DatabaseError('private error')):
            result = self.upload(code, expected=503, upload_id=upload_id)
            self.assertNotIn('private error', str(result))
        self.assertFalse(CentralPaymentOrderProof.objects.exists())
        self.assertEqual(self.get_list(code)['items'], [])
        self.upload(code, upload_id=upload_id)
        self.assertEqual(CentralPaymentOrderProof.objects.count(), 1)
        self.assertEqual(len(list((self.root/'hub-payments').glob('*.pdf'))), 1)

    def test_physical_fk_protects_attachment_and_link(self):
        code = self.approved()
        proof = self.upload(code)['proof']
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f'DELETE FROM {ATTACHMENTS} WHERE id=%s', [proof['id']])
