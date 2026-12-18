"""Verified financial state of Hub-created OPs, independent of approval."""
from datetime import date
from decimal import Decimal

from django.conf import settings

from .central_ledger_read import MAX_ID
from .central_proof_state import verified_proofs
from .models import CentralPaymentOrderSettlement
from .policy import ADMIN, BOARD, CONTROL, HR, can_see


def can_settle(metadata, user, role, pc, kind):
    permitted = {str(value).strip().upper() for value in settings.PAYMENT_ORDER_CENTRAL_SETTLEMENT_ROLES}
    if role not in {ADMIN, BOARD, CONTROL, HR} or role not in permitted or not can_see(role, pc, kind):
        return False
    if role == HR:
        return kind == 'RH' and metadata.actor_id == user.pk
    return True


def _base_safe(metadata, row, digest):
    eligible = (
        bool(metadata.ledger_fingerprint)
        and metadata.ledger_fingerprint == digest
        and metadata.revision < MAX_ID
        and row['TIPO'] == 'D' and row['lancamentoTipo'] in {'comum', 'rh'}
        and row['cancelada'] is False and row['opDescartada'] is False
        and row['notaFiscalID'] is None and row['notaFiscalNúmero'] is None
        and row['ordemDeCompraNumero'] is None
        and row['AUT'] == ('Sim' if metadata.workflow_status == 'APPROVED' else 'Não')
    )
    if not eligible:
        return False
    return eligible


def payment_state(metadata, row, digest):
    """Return verified totals, or None on uncertain provenance/state.

    New Hub orders permit precisely one integral settlement. Historical or
    previously recorded partial/multiple payments are not silently adopted.
    """
    if not _base_safe(metadata, row, digest):
        return None
    proof_state = verified_proofs(metadata)
    if proof_state is None:
        return None
    total, paid = row['VALORD'], row['VALOR QUITADO']
    if total is None or paid is None:
        return None
    total, paid = Decimal(total), Decimal(paid)
    if not (total.is_finite() and paid.is_finite() and total > 0 and paid in {Decimal(0), total}
            and total == total.quantize(Decimal('0.01')) and paid == paid.quantize(Decimal('0.01'))):
        return None
    payments = CentralPaymentOrderSettlement.objects.filter(event__request=metadata)
    events = metadata.workflow_events.filter(action='SETTLED')
    # Require precisely one payment/event for a fully paid OP, or none
    # while open. A sum of several payments is not an integral settlement.
    count = 1 if paid else 0
    if events.count() != count or payments.count() != count or payments.exclude(
        event__action='SETTLED', event__status='APPROVED', event__revision__lte=metadata.revision
    ).exists():
        return None
    latest = payments.first() if count else None
    if latest is not None:
        if (metadata.workflow_status != 'APPROVED' or latest.amount != total
                or not row['autorizadoEm']
                or latest.paid_on < date.fromisoformat(row['autorizadoEm'][:10])):
            return None
        if (row['statusD'] != 'Quitado' or row['PAGAMENTO'] != latest.paid_on.isoformat() + 'T00:00:00'
                or not row['baixadopor']):
            return None
        if (proof_state['pending_count'] or proof_state['linked'] != total
                or not proof_state['linked_count']
                or proof_state['settlement_ids'] != {latest.pk}):
            return None
        status = 'PAID'
    else:
        if row['statusD'] != 'Em Aberto' or row['PAGAMENTO'] is not None or row['baixadopor'] is not None:
            return None
        if (proof_state['linked_count'] or proof_state['pending'] > total
                or (proof_state['pending_count'] and metadata.workflow_status != 'APPROVED')):
            return None
        status = 'OPEN'
    return {'status': status, 'amount': total, 'paid': paid, 'balance': total - paid,
            'last_payment_date': latest.paid_on if latest else None, 'proofs': proof_state}
