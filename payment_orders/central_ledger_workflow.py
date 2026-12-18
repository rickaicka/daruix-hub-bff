"""Opt-in workflow for Hub-created, unpaid, manual central OPs."""
from datetime import date, datetime, time
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError

from fiscal_invoices.crud_serializers import StrictSerializer
from .central_ledger_read import LEDGER, MAX_ID, START_DATE
from .central_ledger_write import (
    MAX_DJANGO_ID, CentralUnavailable, catalog, destination_values, label,
    proposal_legacy_id, require_central_enabled, validate_destination_input,
)
from .central_payment_methods import METHODS
from .central_proof_state import MAX_PROOFS_PER_ORDER
from .central_settlement_state import can_settle, payment_state
from .central_workflow_state import record_event, row_snapshot
from .fiscal_payments import validate_dates
from .models import CentralPaymentOrderRequest, CostCenter, Payer, PaymentOrder
from .policy import APPROVAL_ROLES, READ_ROLES, can_edit, can_see, normalize_pc, role_of


class WorkflowConflict(APIException):
    status_code = 409
    default_detail = 'OP alterada ou indisponível para esta operação. Atualize a consulta; divergências exigem revisão.'


class DestinationInput(StrictSerializer):
    beneficiary = serializers.IntegerField(min_value=1, max_value=MAX_DJANGO_ID)
    supplier = serializers.IntegerField(min_value=1, max_value=MAX_DJANGO_ID, required=False, allow_null=True, default=None)
    payment_method = serializers.ChoiceField(choices=tuple(METHODS))
    bank_account = serializers.IntegerField(min_value=1, max_value=MAX_DJANGO_ID, required=False, allow_null=True)
    pix_mode = serializers.ChoiceField(choices=('KEY', 'ACCOUNT'), required=False, allow_null=True)

    def validate(self, attrs):
        return validate_destination_input(attrs)


class EditInput(StrictSerializer):
    expected_revision = serializers.IntegerField(min_value=1, max_value=MAX_ID)
    reason = serializers.CharField(max_length=5000)
    pc = serializers.CharField(max_length=20, required=False)
    payer = serializers.IntegerField(min_value=1, max_value=MAX_DJANGO_ID, required=False)
    cost_center = serializers.IntegerField(min_value=1, max_value=MAX_DJANGO_ID, required=False, allow_null=True)
    amount = serializers.DecimalField(max_digits=16, decimal_places=2, min_value=Decimal('0.01'), required=False)
    due_date = serializers.DateField(required=False)
    description = serializers.CharField(max_length=45, required=False)
    reference = serializers.CharField(max_length=5000, required=False, allow_blank=True)
    notes = serializers.CharField(max_length=5000, required=False, allow_blank=True)
    destination = DestinationInput(required=False)

    def validate_pc(self, value):
        return normalize_pc(value)


class DecisionInput(StrictSerializer):
    expected_revision = serializers.IntegerField(min_value=1, max_value=MAX_ID)
    reason = serializers.CharField(max_length=5000, required=False, allow_blank=True, default='')


def _scope(role, row):
    pc, kind = normalize_pc(row['pc']), normalize_pc(row['lancamentoTipo'])
    if (normalize_pc(row['TIPO']) != 'D'
            or not row['dataDeEmissao']
            or date.fromisoformat(row['dataDeEmissao'][:10]) < START_DATE
            or not can_see(role, pc, kind)):
        raise NotFound('Ordem de pagamento não localizada.')
    return pc, kind


def _load(cursor, user, codconta, *, lock=False):
    role = role_of(user)
    if role not in READ_ROLES:
        raise PermissionDenied()
    if not 1 <= codconta <= MAX_ID:
        raise NotFound('Ordem de pagamento não localizada.')
    qs = CentralPaymentOrderRequest.objects
    if lock:
        qs = qs.select_for_update()
    metadata = qs.filter(codconta=codconta).first()
    if metadata is None:
        raise NotFound('OP sem fluxo de edição central do Hub.')
    row, digest = row_snapshot(cursor, codconta, lock=lock)
    if row is None:
        raise NotFound('Ordem de pagamento não localizada.')
    pc, kind = _scope(role, row)
    return metadata, row, digest, role, pc, kind


def _safe(metadata, row, digest):
    state = payment_state(metadata, row, digest)
    # Freeze the approved revision while active evidence exists or after settlement.
    return state is not None and state['status'] == 'OPEN' and state['proofs']['pending_count'] == 0


def _can_edit(metadata, user, role, pc, kind):
    order = SimpleNamespace(pc=pc, kind=kind, created_by_id=metadata.actor_id,
                            status=metadata.workflow_status, first_approved_at=metadata.first_approved_at)
    return can_edit(role, user.pk, order)


def _response(metadata, row, digest, user, role, pc, kind):
    state = payment_state(metadata, row, digest)
    writable = settings.PAYMENT_ORDER_CENTRAL_WRITE_ENABLED and not PaymentOrder.objects.exists()
    enabled = state is not None and state['status'] == 'OPEN' and state['proofs']['pending_count'] == 0 and writable
    settlement_enabled = (
        state is not None and state['status'] == 'OPEN' and writable
        and state['proofs']['pending_count'] > 0 and state['proofs']['pending'] == state['amount']
        and settings.PAYMENT_ORDER_CENTRAL_PROOF_READ_ENABLED
        and settings.PAYMENT_ORDER_CENTRAL_SETTLEMENT_ENABLED
        and metadata.workflow_status == 'APPROVED'
        and can_settle(metadata, user, role, pc, kind)
    )
    events = []
    # Bound the history query; do not expose previous administrative PCs to RH.
    for event in metadata.workflow_events.filter(revision__lte=metadata.revision).select_related('settlement')[:100]:
        if not can_see(role, event.pc_after, event.kind):
            continue
        if event.pc_before and not can_see(role, event.pc_before, event.kind):
            continue
        entry = {
            'revision': event.revision, 'action': event.action, 'actor_id': event.actor_id,
            'created_at': event.created_at, 'previous_status': event.previous_status,
            'status': event.status, 'reason': event.reason, 'changes': event.changes,
        }
        if event.action == 'SETTLED' and hasattr(event, 'settlement'):
            entry['settlement'] = {'settlement_id': str(event.settlement.pk),
                                   'amount': format(event.settlement.amount, '.2f'),
                                   'paid_on': event.settlement.paid_on}
        events.append(entry)
    return {
        'codconta': metadata.codconta, 'status': metadata.workflow_status,
        'revision': metadata.revision, 'created_by_id': metadata.actor_id,
        'first_approved_at': metadata.first_approved_at,
        'reconciliation_required': state is None,
        'financial': {
            'status': state['status'],
            'amount': format(state['amount'], '.2f'),
            'paid': format(state['paid'], '.2f'),
            'balance': format(state['balance'], '.2f'),
            'last_payment_date': state['last_payment_date'],
        } if state is not None else None,
        'proofs': {
            'declared_total': format(state['proofs']['pending'] + state['proofs']['linked'], '.2f'),
            'remaining': format(state['amount'] - state['proofs']['pending'] - state['proofs']['linked'], '.2f'),
            'pending_count': state['proofs']['pending_count'],
            'linked_count': state['proofs']['linked_count'],
            'voided_count': state['proofs']['voided_count'],
        } if state is not None else None,
        'actions': {
            'edit': enabled and _can_edit(metadata, user, role, pc, kind),
            'approve': enabled and role in APPROVAL_ROLES and metadata.workflow_status != 'APPROVED',
            'reject': enabled and role in APPROVAL_ROLES and metadata.workflow_status != 'REJECTED',
            'settle': settlement_enabled,
            'attach_proof': (
                state is not None and state['status'] == 'OPEN' and writable
                and metadata.workflow_status == 'APPROVED'
                and state['proofs']['pending'] < state['amount']
                and state['proofs']['count'] < MAX_PROOFS_PER_ORDER
                and settings.PAYMENT_ORDER_CENTRAL_PROOF_READ_ENABLED
                and settings.PAYMENT_ORDER_CENTRAL_PROOF_UPLOAD_ENABLED
                and can_settle(metadata, user, role, pc, kind)
            ),
            'void_proof': (
                state is not None and state['status'] == 'OPEN' and writable
                and metadata.workflow_status == 'APPROVED' and state['proofs']['pending_count'] > 0
                and settings.PAYMENT_ORDER_CENTRAL_PROOF_READ_ENABLED
                and settings.PAYMENT_ORDER_CENTRAL_PROOF_UPLOAD_ENABLED
                and can_settle(metadata, user, role, pc, kind)
            ),
        },
        'events': events,
    }


@transaction.atomic
def workflow(codconta, user):
    if not settings.PAYMENT_ORDER_CENTRAL_READ_ENABLED:
        raise CentralUnavailable('Consulta central ainda não habilitada.')
    with connection.cursor() as cursor:
        metadata, row, digest, role, pc, kind = _load(cursor, user, codconta)
        return _response(metadata, row, digest, user, role, pc, kind)


def _verify(metadata, row, digest, revision):
    if not _safe(metadata, row, digest) or metadata.revision != revision:
        raise WorkflowConflict()


def _guard():
    require_central_enabled()
    if PaymentOrder.objects.exists():
        raise CentralUnavailable('Existem OPs na estrutura antiga do Hub. Reconciliação necessária.')


def _equal(old, new):
    if isinstance(new, date):
        return old is not None and datetime.fromisoformat(old) == datetime.combine(new, time.min)
    return old == new


def _edit_values(data, row, role, kind):
    values = {}
    if 'pc' in data:
        pc = data['pc']
        if not can_see(role, pc, kind):
            raise PermissionDenied('PC indisponível para edição de OP.')
        values.update(pc=pc, propostaID=proposal_legacy_id(pc))
    if 'payer' in data:
        payer = catalog(Payer, data['payer'], 'payer')
        values.update(pagadorID=payer.legacy_id, pagador=label(payer.name, 20, 'payer'))
    if 'cost_center' in data:
        center = catalog(CostCenter, data['cost_center'], 'cost_center') if data['cost_center'] else None
        values['centronome'] = label(center.name, 50, 'cost_center') if center else None
    if 'destination' in data:
        values.update(destination_values(data['destination']))
    for field, column in {
        'amount': 'VALORD', 'description': 'LANÇAMENTO', 'reference': 'ref',
        'notes': 'OBS', 'due_date': 'VENCIMENTO',
    }.items():
        if field in data:
            values[column] = data[field]
    if 'VENCIMENTO' in values and not _equal(row['VENCIMENTO'], values['VENCIMENTO']):
        validate_dates([values['VENCIMENTO']])
    return {key: value for key, value in values.items() if not _equal(row[key], value)}


def _persist_event(cursor, metadata, user, row, pc, kind, values, status, action, reason):
    previous = metadata.workflow_status
    # Only names from fixed mappings; no identifiers supplied by callers.
    assignments = ', '.join(f'"{key}" = %s' for key in values)
    cursor.execute(f'UPDATE {LEDGER} SET {assignments} WHERE "CODCONTA" = %s',
                   [*values.values(), metadata.codconta])
    updated, digest = row_snapshot(cursor, metadata.codconta)
    if updated is None:
        raise CentralUnavailable()
    metadata.workflow_status = status
    metadata.revision += 1
    metadata.ledger_fingerprint = digest
    if status == 'APPROVED' and metadata.first_approved_at is None:
        metadata.first_approved_at = timezone.now()
    metadata.save(update_fields=['workflow_status', 'revision', 'ledger_fingerprint', 'first_approved_at'])
    # Retain useful financial deltas, but never record raw destination data,
    # free-text fields or authorization labels in audit changes.
    changes = {}
    for field in values:
        if field in {'VALORD', 'VENCIMENTO', 'pc', 'VALOR QUITADO', 'statusD', 'PAGAMENTO'}:
            changes[field] = {'before': str(row[field]), 'after': str(updated[field])}
        else:
            changes[field] = {'changed': True}
    new_pc = normalize_pc(updated['pc'])
    event = record_event(metadata, user, action, pc_before=pc, pc_after=new_pc, kind=kind,
                         previous_status=previous, reason=reason, changes=changes)
    return updated, digest, event


def _persist(cursor, metadata, user, row, pc, kind, values, status, action, reason):
    updated, digest, _ = _persist_event(cursor, metadata, user, row, pc, kind, values, status, action, reason)
    return _response(metadata, updated, digest, user, role_of(user), normalize_pc(updated['pc']), kind)


@transaction.atomic
def edit(codconta, data, user):
    _guard()
    with connection.cursor() as cursor:
        metadata, row, digest, role, pc, kind = _load(cursor, user, codconta, lock=True)
        if not _can_edit(metadata, user, role, pc, kind):
            raise PermissionDenied('Edição não autorizada.')
        _verify(metadata, row, digest, data['expected_revision'])
        values = _edit_values(data, row, role, kind)
        if not values:
            raise ValidationError('Nenhuma alteração identificada.')
        # Reopen any previously decided OP; never retain an authorization
        # after changing the approved data. First approval remains recorded.
        if metadata.workflow_status != 'PENDING':
            values.update(AUT='Não', autorizadoPor=None, autorizadoEm=None)
        return _persist(cursor, metadata, user, row, pc, kind, values, 'PENDING', 'UPDATED', data['reason'])


@transaction.atomic
def decide(codconta, data, user, *, approve):
    _guard()
    with connection.cursor() as cursor:
        metadata, row, digest, role, pc, kind = _load(cursor, user, codconta, lock=True)
        if role not in APPROVAL_ROLES:
            raise PermissionDenied('Decisão não autorizada.')
        _verify(metadata, row, digest, data['expected_revision'])
        status = 'APPROVED' if approve else 'REJECTED'
        if metadata.workflow_status == status:
            raise WorkflowConflict('OP já se encontra nesta situação.')
        if approve:
            validate_dates([date.fromisoformat(row['VENCIMENTO'][:10])], check_past=False)
            values = {'AUT': 'Sim', 'autorizadoPor': label(user.name, 255, 'autorizadoPor'),
                      'autorizadoEm': timezone.localtime(timezone.now(), ZoneInfo('America/Sao_Paulo')).replace(tzinfo=None)}
        else:
            if not data['reason']:
                raise ValidationError({'reason': 'Informe o motivo da reprovação.'})
            values = {'AUT': 'Não', 'autorizadoPor': None, 'autorizadoEm': None}
        return _persist(cursor, metadata, user, row, pc, kind, values, status, status, data['reason'])
