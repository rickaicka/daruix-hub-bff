"""Record an already executed payment, never initiate a bank transaction."""
from datetime import date
from decimal import Decimal
import hashlib
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError

from fiscal_invoices.crud_serializers import StrictSerializer
from .central_ledger_read import MAX_ID
from .central_ledger_workflow import WorkflowConflict, _guard, _load, _persist_event, _response
from .central_ledger_write import CentralUnavailable, fingerprint, label
from .central_ledger_proofs import verify_pending_files
from .central_settlement_state import can_settle, payment_state
from .models import CentralPaymentOrderSettlement


class SettlementInput(StrictSerializer):
    settlement_id = serializers.UUIDField()
    expected_revision = serializers.IntegerField(min_value=1, max_value=MAX_ID)
    amount = serializers.DecimalField(max_digits=16, decimal_places=2, min_value=Decimal('0.01'))
    paid_on = serializers.DateField()
    reason = serializers.CharField(max_length=5000)


def _lock_id(cursor, settlement_id):
    # Idempotency serialization across different OPs as well as the same OP.
    key = hashlib.sha256(b'daruix:central-settlement:' + settlement_id.bytes).digest()
    cursor.execute('SELECT pg_advisory_xact_lock(%s)', [int.from_bytes(key[:8], 'big', signed=True)])


def _settlement_response(metadata, row, digest, user, role, pc, kind, settlement, replayed):
    result = _response(metadata, row, digest, user, role, pc, kind)
    return {
        'settlement': {'settlement_id': str(settlement.pk), 'revision': settlement.event.revision,
                       'amount': format(settlement.amount, '.2f'), 'paid_on': settlement.paid_on,
                       'actor_id': settlement.event.actor_id},
        'replayed': replayed, 'workflow': result,
    }


@transaction.atomic
def settle(codconta, data, user):
    _guard()
    if not settings.PAYMENT_ORDER_CENTRAL_SETTLEMENT_ENABLED:
        raise CentralUnavailable('Baixa central ainda não habilitada.')
    settlement_id = data['settlement_id']
    signed = fingerprint(data)
    with connection.cursor() as cursor:
        _lock_id(cursor, settlement_id)
        metadata, row, digest, role, pc, kind = _load(cursor, user, codconta, lock=True)
        if not can_settle(metadata, user, role, pc, kind):
            raise PermissionDenied('Baixa não autorizada.')
        state = payment_state(metadata, row, digest)
        if state is None:
            raise WorkflowConflict()
        existing = CentralPaymentOrderSettlement.objects.select_related('event').filter(pk=settlement_id).first()
        if existing:
            if (existing.event.request_id != metadata.pk or existing.event.actor_id != user.pk
                    or existing.fingerprint != signed):
                raise WorkflowConflict('Identificador de baixa já utilizado com outros dados.')
            return _settlement_response(metadata, row, digest, user, role, pc, kind, existing, True)
        if (metadata.revision != data['expected_revision'] or metadata.workflow_status != 'APPROVED'
                or state['status'] != 'OPEN' or state['paid'] != 0 or not row['autorizadoEm']):
            raise WorkflowConflict('OP precisa estar aprovada, conciliada e com saldo. Atualize a consulta.')
        amount, paid_on = data['amount'], data['paid_on']
        # Business rule: full approved OP only. No feature flag can
        # authorize a partial settlement.
        if amount != state['amount']:
            raise ValidationError({'amount': 'Baixa somente integral: informe exatamente o valor total aprovado.'})
        if not state["proofs"]["pending_count"] or state["proofs"]["pending"] != state["amount"]:
            raise WorkflowConflict("A soma dos comprovantes ativos deve ser igual ao total da OP.")
        proof_ids = verify_pending_files(metadata, cursor)
        today = timezone.localdate(timezone=ZoneInfo('America/Sao_Paulo'))
        # A payment can be recorded after its actual date, including weekends.
        # Reject dates before approval or in the future.
        if paid_on > today or paid_on < date.fromisoformat(row['autorizadoEm'][:10]):
            raise ValidationError({'paid_on': 'Data deve estar entre a aprovação e hoje.'})
        values = {'VALOR QUITADO': state['amount'], 'statusD': 'Quitado',
                  'PAGAMENTO': paid_on, 'baixadopor': label(user.name, 255, 'baixadopor')}
        updated, new_digest, event = _persist_event(
            cursor, metadata, user, row, pc, kind, values, 'APPROVED', 'SETTLED', data['reason'])
        payment = CentralPaymentOrderSettlement.objects.create(
            settlement_id=settlement_id, event=event, amount=amount, paid_on=paid_on, fingerprint=signed)
        if metadata.proofs.filter(attachment_id__in=proof_ids, settlement__isnull=True,
                                  voided_at__isnull=True).update(settlement=payment) != len(proof_ids):
            raise WorkflowConflict("Comprovantes alterados durante a baixa.")
        result = _settlement_response(metadata, updated, new_digest, user, role, pc, kind, payment, False)
        # Never commit a settlement that fails the same reconciliation checks
        # used by subsequent readers/writers.
        if result['workflow']['reconciliation_required']:
            raise WorkflowConflict('Resultado da baixa não conciliado; nenhuma alteração foi persistida.')
        return result
