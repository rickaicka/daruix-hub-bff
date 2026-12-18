"""Protected proof list/download and audited staging before integral settlement."""
import hashlib
import ntpath
from decimal import Decimal
from django.utils import timezone

from django.conf import settings
from django.db import connection, transaction
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from fiscal_invoices.crud_serializers import StrictSerializer
from .central_ledger_read import ATTACHMENTS, LEDGER, MAX_ID, _where
from .central_ledger_workflow import WorkflowConflict, _guard, _load
from .central_ledger_write import CentralUnavailable
from .central_proof_state import PROOFS, SETTLEMENTS, EVENTS, REQUESTS, MAX_PROOFS_PER_ORDER, attachment_fingerprint, hub_storage_key
from .central_proof_storage import open_verified, proof_filename, publish_pdf, stage_pdf
from .central_settlement_state import can_settle, payment_state
from .models import CentralPaymentOrderProof

MAX_ATTACHMENT_ID = 9223372036854775807


class ProofUploadInput(StrictSerializer):
    upload_id = serializers.UUIDField()
    expected_revision = serializers.IntegerField(min_value=1, max_value=MAX_ID)
    amount = serializers.DecimalField(max_digits=16, decimal_places=2, min_value=Decimal("0.01"))
    file = serializers.FileField(allow_empty_file=False, max_length=255)


class ProofVoidInput(StrictSerializer):
    reason = serializers.CharField(max_length=5000)


def require_proof_read():
    if not (settings.PAYMENT_ORDER_CENTRAL_READ_ENABLED and settings.PAYMENT_ORDER_CENTRAL_PROOF_READ_ENABLED):
        raise CentralUnavailable('Consulta de comprovantes ainda não habilitada.')


def require_proof_upload():
    require_proof_read()
    _guard()
    if not settings.PAYMENT_ORDER_CENTRAL_PROOF_UPLOAD_ENABLED:
        raise CentralUnavailable('Upload de comprovantes ainda não habilitado.')


def _visible_lock(cursor, role, codconta):
    if not 1 <= codconta <= MAX_ID:
        raise NotFound('Ordem de pagamento não localizada.')
    clauses, params = _where(role)
    clauses.append('l."CODCONTA" = %s')
    cursor.execute(f'SELECT l."CODCONTA" FROM {LEDGER} l WHERE ' + ' AND '.join(clauses)
                   + ' FOR SHARE OF l', [*params, codconta])
    if cursor.fetchone() is None:
        raise NotFound('Ordem de pagamento não localizada.')


SELECT_ATTACHMENTS = f'''
    SELECT a.id, a.codconta, a.filename, a.storage_key, a.sha256, a.size_bytes, a.created_at,
           p.upload_id, p.settlement_id, p.uploader_id, p.created_at, p.attachment_fingerprint,
           r.codconta, e.action, p.request_id, p.amount, p.order_revision,
           p.voided_at, p.voided_by_id, p.void_reason, e.request_id, e.revision
      FROM {ATTACHMENTS} a
      LEFT JOIN {PROOFS} p ON p.attachment_id=a.id
      LEFT JOIN {SETTLEMENTS} s ON s.settlement_id=p.settlement_id
      LEFT JOIN {EVENTS} e ON e.id=s.event_id
      LEFT JOIN {REQUESTS} r ON r.request_id=p.request_id
'''


def _read_attachment(cursor, codconta, attachment_id):
    cursor.execute(SELECT_ATTACHMENTS + ' WHERE a.codconta=%s AND a.id=%s FOR SHARE OF a',
                   [codconta, attachment_id])
    row = cursor.fetchone()
    if row is None:
        raise NotFound('Comprovante não localizado.')
    return row


def _safe_name(name):
    # Older imported names may be Windows paths; never display a path or
    # reflect control characters in response headers.
    base = ntpath.basename(str(name or '')).strip()
    cleaned = ''.join(ch for ch in base if ord(ch) >= 32 and ord(ch) != 127)
    return cleaned[:255] or 'comprovante.bin'


def _check_binding(row):
    (_, parent, name, key, sha, size, _, upload_id, settlement_id, _, _, fingerprint,
     linked_parent, action, request_id, amount, revision, voided_at, voided_by,
     void_reason, event_request, event_revision) = row
    if upload_id is None:
        if not key.startswith('legacy-access/'):
            raise WorkflowConflict('Comprovante sem vínculo verificado.')
        return
    if (linked_parent != parent or request_id is None or amount is None or amount <= 0
            or key != hub_storage_key(upload_id)
            or fingerprint != attachment_fingerprint(parent, name, key, sha, size,
                                                      request_id, amount, revision)
            or (settlement_id is not None and (action != 'SETTLED' or event_request != request_id
                                               or event_revision != revision + 1 or voided_at))
            or (voided_at is not None and (voided_by is None or not void_reason))):
        raise WorkflowConflict('Vínculo do comprovante divergente.')


def _public(row):
    _check_binding(row)
    (attachment_id, parent, name, _, _, size, created, upload_id, settlement_id,
     uploader, uploaded, _, _, _, _, amount, revision, voided_at, voided_by,
     void_reason, _, _) = row
    status = ('LEGACY' if upload_id is None else 'VOIDED' if voided_at else
              'LINKED' if settlement_id else 'PENDING')
    return {'id': attachment_id, 'codconta': parent, 'filename': _safe_name(name),
            'size_bytes': size, 'created_at': created, 'source': 'HUB' if upload_id else 'LEGACY',
            'settlement_id': str(settlement_id) if settlement_id else None,
            'upload_id': str(upload_id) if upload_id else None,
            'uploaded_by_id': uploader, 'uploaded_at': uploaded,
            'amount': format(amount, '.2f') if amount is not None else None,
            'order_revision': revision, 'status': status,
            'voided_at': voided_at, 'voided_by_id': voided_by, 'void_reason': void_reason}


@transaction.atomic
def list_proofs(role, codconta, *, after_id, limit):
    require_proof_read()
    with connection.cursor() as cursor:
        _visible_lock(cursor, role, codconta)
        cursor.execute(SELECT_ATTACHMENTS + ' WHERE a.codconta=%s AND a.id>%s ORDER BY a.id LIMIT %s',
                       [codconta, after_id, limit + 1])
        rows = cursor.fetchall()
        items = [_public(row) for row in rows[:limit]]
        return {'items': items, 'next_after_id': items[-1]['id'] if len(rows) > limit else None}


@transaction.atomic
def download_proof(role, codconta, attachment_id):
    require_proof_read()
    if not 1 <= attachment_id <= MAX_ATTACHMENT_ID:
        raise NotFound('Comprovante não localizado.')
    with connection.cursor() as cursor:
        _visible_lock(cursor, role, codconta)
        row = _read_attachment(cursor, codconta, attachment_id)
        info = _public(row)
        stream = open_verified(row[3], row[5], row[4])
        return info, stream


@transaction.atomic
def upload_proof(codconta, data, user):
    require_proof_upload()
    upload_id = data['upload_id']
    filename = proof_filename(data['file'].name)
    key = hub_storage_key(upload_id)
    with connection.cursor() as cursor:
        # Same UUID globally serialized; parent metadata/ledger lock also
        # serializes proof upload with settlement and other financial writes.
        lock = hashlib.sha256(b'daruix:central-proof:' + upload_id.bytes).digest()
        cursor.execute('SELECT pg_advisory_xact_lock(%s)', [int.from_bytes(lock[:8], 'big', signed=True)])
        metadata, row, digest, role, pc, kind = _load(cursor, user, codconta, lock=True)
        if not can_settle(metadata, user, role, pc, kind):
            raise PermissionDenied('Upload de comprovante não autorizado.')
        state = payment_state(metadata, row, digest)
        if state is None:
            raise WorkflowConflict('OP com divergência.')
        existing = CentralPaymentOrderProof.objects.filter(pk=upload_id).first()
        if existing and (existing.request_id != metadata.pk or existing.uploader_id != user.pk):
            raise WorkflowConflict('Identificador de upload já utilizado.')
        amount, revision = data['amount'], data['expected_revision']
        if not existing:
            if (metadata.workflow_status != 'APPROVED' or state['status'] != 'OPEN'
                    or metadata.revision != revision):
                raise WorkflowConflict('OP deve estar aprovada, em aberto e na revisão atual.')
            if amount > state['amount'] - state['proofs']['pending']:
                raise ValidationError({'amount': 'A soma dos comprovantes não pode exceder o total aprovado.'})
            if metadata.proofs.count() >= MAX_PROOFS_PER_ORDER:
                raise ValidationError({'file': f'Limite de {MAX_PROOFS_PER_ORDER} comprovantes por OP, incluindo invalidados.'})
        with stage_pdf(data['file']) as (fd, temporary, size, sha):
            fingerprint = attachment_fingerprint(codconta, filename, key, sha, size,
                                                 metadata.pk, amount, revision)
            if existing:
                if existing.attachment_fingerprint != fingerprint:
                    raise WorkflowConflict('Identificador de upload já utilizado com outros dados.')
                info = _public(_read_attachment(cursor, codconta, existing.attachment_id))
                publish_pdf(fd, temporary, key, size, sha)
                return {'proof': info, 'replayed': True}
            cursor.execute(f"""SELECT EXISTS (
                SELECT 1 FROM {ATTACHMENTS} a JOIN {PROOFS} p ON a.id=p.attachment_id
                WHERE p.request_id=%s AND p.voided_at IS NULL AND a.sha256=%s
            )""", [metadata.pk, sha])
            if cursor.fetchone()[0]:
                raise WorkflowConflict('Este arquivo já está anexado à OP.')
            publish_pdf(fd, temporary, key, size, sha)
            cursor.execute(f"""INSERT INTO {ATTACHMENTS} (codconta,filename,storage_key,sha256,size_bytes)
                VALUES (%s,%s,%s,%s,%s) RETURNING id""", [codconta, filename, key, sha, size])
            attachment_id = cursor.fetchone()[0]
            CentralPaymentOrderProof.objects.create(
                upload_id=upload_id, request=metadata, amount=amount, order_revision=revision,
                attachment_id=attachment_id, uploader=user, attachment_fingerprint=fingerprint)
            info = _public(_read_attachment(cursor, codconta, attachment_id))
            return {'proof': info, 'replayed': False}


@transaction.atomic
def void_proof(codconta, attachment_id, data, user):
    require_proof_upload()
    if not 1 <= attachment_id <= MAX_ATTACHMENT_ID:
        raise NotFound('Comprovante não localizado.')
    with connection.cursor() as cursor:
        metadata, row, digest, role, pc, kind = _load(cursor, user, codconta, lock=True)
        if not can_settle(metadata, user, role, pc, kind):
            raise PermissionDenied('Invalidação de comprovante não autorizada.')
        state = payment_state(metadata, row, digest)
        if state is None or state['status'] != 'OPEN' or metadata.workflow_status != 'APPROVED':
            raise WorkflowConflict('OP deve estar aprovada e em aberto.')
        proof = metadata.proofs.filter(attachment_id=attachment_id).first()
        if proof is None:
            raise NotFound('Comprovante não localizado.')
        if proof.settlement_id or proof.voided_at:
            raise WorkflowConflict('Comprovante já vinculado ou invalidado.')
        proof.voided_at = timezone.now()
        proof.voided_by = user
        proof.void_reason = data['reason']
        proof.save(update_fields=['voided_at', 'voided_by', 'void_reason'])
        return _public(_read_attachment(cursor, codconta, attachment_id))


def verify_pending_files(metadata, cursor):
    require_proof_read()
    ids = list(metadata.proofs.filter(settlement__isnull=True, voided_at__isnull=True)
               .order_by('attachment_id').values_list('attachment_id', flat=True))
    for attachment_id in ids:
        row = _read_attachment(cursor, metadata.codconta, attachment_id)
        _check_binding(row)
        with open_verified(row[3], row[5], row[4]):
            pass
    return ids
