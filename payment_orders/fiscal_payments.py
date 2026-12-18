"""Atomic requests for *new Hub invoices on Hub OCs*, not settlements.

No Access NF or OC is eligible for financial creation in this phase. The
legacy flags alone do not establish how much has already been paid.
Responsibility and calendar confirmation have no public write API yet.
"""
from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
import json

from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Sum, F, Value, DecimalField, Exists, OuterRef
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError

from fiscal_invoices.models import FiscalInvoice, PaymentInvoiceAllocation
from fiscal_invoices.crud_serializers import StrictSerializer
from quotation_maps.models import PurchaseOrder
from .models import (PaymentOrder, FiscalPaymentBatch,
                     PurchaseOrderPaymentResponsibility)
from .policy import CREATE_ROLES, HR, can_see, role_of, normalize_pc
from .serializers import PaymentOrderSerializer
from .schedules import plan_schedule, ScheduleError
from .holiday_calendar import CalendarLookup

ZERO = Decimal('0.00')


class AllocationInput(StrictSerializer):
    invoice_id = serializers.IntegerField(min_value=1, max_value=9223372036854775807)
    amount = serializers.DecimalField(max_digits=16, decimal_places=2, min_value=Decimal('0.01'))


class InstallmentInput(StrictSerializer):
    due_date = serializers.DateField()
    allocations = AllocationInput(many=True, allow_empty=False, max_length=50)

    def validate_allocations(self, rows):
        if len({r['invoice_id'] for r in rows}) != len(rows):
            raise ValidationError('NF repetida na mesma OP.')
        return rows


class FiscalPaymentInput(StrictSerializer):
    request_id = serializers.UUIDField()
    pc = serializers.CharField(max_length=20)
    payer = serializers.IntegerField(min_value=1, max_value=9223372036854775807)
    supplier = serializers.IntegerField(min_value=1, max_value=9223372036854775807)
    beneficiary = serializers.IntegerField(min_value=1, max_value=9223372036854775807, required=False, allow_null=True)
    bank_account = serializers.IntegerField(min_value=1, max_value=9223372036854775807, required=False, allow_null=True)
    cost_center = serializers.IntegerField(min_value=1, max_value=9223372036854775807, required=False, allow_null=True)
    cost_center_item = serializers.IntegerField(min_value=1, max_value=9223372036854775807, required=False, allow_null=True)
    payment_method = serializers.CharField(max_length=40, required=False, allow_blank=True)
    description = serializers.CharField(max_length=5000, required=False, allow_blank=True)
    notes = serializers.CharField(max_length=5000, required=False, allow_blank=True)
    installments = InstallmentInput(many=True, allow_empty=False, max_length=60)

    def validate_pc(self, value):
        return normalize_pc(value)

    def validate_installments(self, rows):
        if sum(len(row['allocations']) for row in rows) > 300:
            raise ValidationError('Limite de 300 vínculos por solicitação.')
        return rows


class ScheduleInput(StrictSerializer):
    start = serializers.DateField()
    count = serializers.IntegerField(min_value=1, max_value=60)
    mode = serializers.ChoiceField(choices=['MONTHLY', 'INTERVAL'])
    amount = serializers.DecimalField(max_digits=16, decimal_places=2, min_value=Decimal('0.01'))
    amount_mode = serializers.ChoiceField(choices=['TOTAL', 'REPEAT'])
    interval_days = serializers.IntegerField(min_value=1, max_value=366, required=False)
    fixed_day = serializers.IntegerField(min_value=1, max_value=31, required=False)


def preview_schedule(data):
    if data['start'] < timezone.localdate():
        invalid('Primeiro vencimento anterior à emissão.')
    calendar = CalendarLookup()
    try:
        rows = plan_schedule(**data, business_day=calendar.business_day)
    except ScheduleError as exc:
        invalid(str(exc))
    total = sum((Decimal(row['amount']) for row in rows), ZERO)
    return {'items': rows, 'total': str(total), 'read_only': True}


class CandidateQuery(StrictSerializer):
    pc = serializers.CharField(max_length=20)
    supplier = serializers.IntegerField(min_value=1, max_value=9223372036854775807)

    def validate_pc(self, value):
        return normalize_pc(value)


def candidates(pc, supplier, user):
    role = role_of(user)
    if role not in CREATE_ROLES or not can_see(role, pc, 'RH' if role == HR else 'COMUM'):
        raise PermissionDenied('PC indisponível para criação de OP.')
    duplicate = FiscalInvoice.objects.filter(supplier_id=OuterRef('supplier_id'),
                    invoice_number__iexact=OuterRef('invoice_number'),
                    kind=FiscalInvoice.Kind.INVOICE, status=FiscalInvoice.Status.ACTIVE,
                    deleted_at__isnull=True).exclude(pk=OuterRef('pk'))
    precision = DecimalField(max_digits=36, decimal_places=4)
    return (FiscalInvoice.objects.filter(pc=pc, supplier_id=supplier, supplier__active=True,
                purchase_order__supplier_id=supplier, purchase_order__proposal__code__iexact=pc,
                purchase_order__payment_responsibility__responsibility='DARUIX',
                kind=FiscalInvoice.Kind.INVOICE, status=FiscalInvoice.Status.ACTIVE,
                deleted_at__isnull=True, amount__gt=ZERO).exclude(invoice_number='')
            .annotate(duplicate=Exists(duplicate),
                      reserved=Coalesce(Sum('payment_allocations__amount'), Value(ZERO), output_field=precision))
            .annotate(available=F('amount') - F('reserved'))
            .filter(duplicate=False, available__gte=Decimal('0.01'))
            .select_related('purchase_order').order_by('-purchase_order__code', 'invoice_number', 'pk'))


def candidate_data(nf):
    return {'invoice_id': nf.pk, 'origin': 'HUB', 'pc': nf.pc,
            'oc_code': nf.purchase_order.code, 'invoice_number': nf.invoice_number,
            'supplier_id': nf.supplier_id, 'amount': str(nf.amount),
            'reserved': str(nf.reserved), 'available_for_request': str(nf.available),
            'is_payment_balance': False}


def invalid(message):
    raise ValidationError(message)


def lock_invoices(ids):
    """Same OC -> NF lock order as fiscal_invoices.services._locked_item."""
    ids = set(ids)
    initial = dict(FiscalInvoice.objects.filter(pk__in=ids).values_list('pk', 'purchase_order_id'))
    if set(initial) != ids or any(oc is None for oc in initial.values()):
        invalid('Somente NFs do Hub vinculadas a OCs do Hub podem gerar OP nesta etapa.')
    oc_ids = set(initial.values())
    orders = {oc.pk: oc for oc in PurchaseOrder.objects.select_for_update().filter(pk__in=oc_ids).order_by('pk')}
    invoices = {nf.pk: nf for nf in FiscalInvoice.objects.select_for_update().filter(pk__in=ids).order_by('pk')}
    if set(invoices) != ids or set(orders) != oc_ids or any(nf.purchase_order_id != initial[nf.pk] for nf in invoices.values()):
        invalid('A referência fiscal foi alterada. Consulte novamente.')
    return invoices, orders


def reserved_amounts(ids):
    # Until settlement/release rules are established, all existing allocations
    # remain reserved, including rejected orders. Never call them paid amounts.
    return {row['invoice_id']: row['total'] for row in
            PaymentInvoiceAllocation.objects.filter(invoice_id__in=ids)
            .values('invoice_id').annotate(total=Sum('amount')).order_by()}


def validate_eligibility(invoices, orders, pc, supplier_id):
    confirmed = {row.purchase_order_id: row.responsibility for row in
                 PurchaseOrderPaymentResponsibility.objects.select_for_update()
                 .filter(purchase_order_id__in=orders).order_by('purchase_order_id')}
    for nf in invoices.values():
        oc = orders[nf.purchase_order_id]
        if (nf.status != FiscalInvoice.Status.ACTIVE or nf.deleted_at is not None
                or nf.kind != FiscalInvoice.Kind.INVOICE or not nf.invoice_number.strip()
                or nf.amount <= ZERO):
            invalid(f'NF {nf.pk} não é uma nota fiscal ativa com valor positivo.')
        if (normalize_pc(nf.pc) != pc or normalize_pc(oc.proposal.code) != pc
                or nf.supplier_id != supplier_id or oc.supplier_id != supplier_id):
            invalid('Todas as NFs devem pertencer ao mesmo PC e fornecedor da OP.')
        if confirmed.get(oc.pk) != PurchaseOrderPaymentResponsibility.Kind.DARUIX:
            invalid(f'OC {oc.code}: responsabilidade Daruix não confirmada.')
        # Hub NF creation does not require a globally unique NF number. Do not
        # release payment if another active Hub NF has the same supplier/number.
        if FiscalInvoice.objects.filter(supplier_id=supplier_id, kind=FiscalInvoice.Kind.INVOICE,
                status=FiscalInvoice.Status.ACTIVE, deleted_at__isnull=True,
                invoice_number__iexact=nf.invoice_number.strip()).exclude(pk=nf.pk).exists():
            invalid(f'NF {nf.invoice_number}: possível duplicidade fiscal; revise antes de solicitar pagamento.')


def validate_dates(dates, *, check_past=True):
    dates = set(dates)
    calendar = CalendarLookup(lock=True)
    today = timezone.localdate()
    for due in sorted(dates):
        if (check_past and due < today) or due.weekday() >= 5:
            invalid(f'Vencimento inválido: {due.isoformat()}. Informe um dia útil não anterior à emissão.')
        if calendar.business_day(due) is not True:
            invalid(f'Vencimento {due.isoformat()}: calendário não confirmado ou dia não útil.')


def allocation_snapshot(order):
    return [{'invoice_id': r.invoice_id, 'legacy_invoice_id': r.legacy_invoice_id,
             'legacy_pc': r.legacy_pc, 'legacy_oc_code': r.legacy_oc_code, 'amount': str(r.amount)}
            for r in order.invoice_allocations.all().order_by('pk')]


def reference_text(rows, invoices, orders):
    grouped = defaultdict(list)
    for row in rows:
        nf = invoices[row['invoice_id']]
        grouped[orders[nf.purchase_order_id].code].append(nf.invoice_number)
    return '\n'.join(f'OC: {code} Referente às NFs: {"; ".join(numbers)};'
                     for code, numbers in sorted(grouped.items()))


@transaction.atomic
def create_batch(data, request):
    # Import here to avoid a views -> service -> views import cycle.
    from .views import event, snapshot
    user = request.user
    role = role_of(user)
    if role not in CREATE_ROLES:
        raise PermissionDenied('Criação de solicitação não autorizada.')
    data = dict(data)
    request_id = data.pop('request_id')
    fingerprint = sha256(json.dumps(data, cls=DjangoJSONEncoder, sort_keys=True).encode()).hexdigest()
    batch, created = FiscalPaymentBatch.objects.get_or_create(request_id=request_id,
                         defaults={'actor': user, 'fingerprint': fingerprint})
    if not created:
        if batch.actor_id != user.pk or batch.fingerprint != fingerprint:
            invalid('Identificador da solicitação já utilizado com outros dados.')
        previous = list(PaymentOrder.objects.filter(pk__in=batch.order_ids))
        if not batch.order_ids or len(previous) != len(batch.order_ids):
            invalid('Solicitação anterior não está mais integralmente disponível. Não foi recriada.')
        if any(not can_see(role, op.pc, op.kind) for op in previous):
            raise PermissionDenied('Solicitação anterior indisponível para este usuário.')
        return batch.order_ids, True
    installments = data.pop('installments')
    ids = {r['invoice_id'] for part in installments for r in part['allocations']}
    invoices, orders = lock_invoices(ids)
    validate_eligibility(invoices, orders, data['pc'], data['supplier'])
    validate_dates(part['due_date'] for part in installments)
    requested = defaultdict(lambda: ZERO)
    for part in installments:
        for r in part['allocations']:
            requested[r['invoice_id']] += r['amount']
    reserved = reserved_amounts(ids)
    for pk, amount in requested.items():
        if amount + reserved.get(pk, ZERO) > invoices[pk].amount:
            invalid(f'NF {invoices[pk].invoice_number}: valor solicitado excede o disponível para vínculo.')
    result = []
    for part in installments:
        rows = part['allocations']
        refs = reference_text(rows, invoices, orders)
        codes = {invoices[r['invoice_id']].purchase_order_id for r in rows}
        numbers = '; '.join(invoices[r['invoice_id']].invoice_number for r in rows)
        payload = {**data, 'due_date': part['due_date'], 'amount': sum((r['amount'] for r in rows), ZERO),
                   'reference': refs if len(refs) <= 255 else f'{len(rows)} notas fiscais vinculadas (ver detalhes)',
                   'invoice_number': numbers if len(numbers) <= 255 else '',
                   'notes': '\n'.join(filter(None, [data.get('notes', ''), refs]))}
        if len(codes) == 1:
            payload['purchase_order'] = next(iter(codes))
        serializer = PaymentOrderSerializer(data=payload, context={'request': request})
        serializer.is_valid(raise_exception=True)
        op = serializer.save(created_by=user, kind='RH' if role == HR else 'COMUM')
        PaymentInvoiceAllocation.objects.bulk_create([
            PaymentInvoiceAllocation(payment_order=op, invoice_id=r['invoice_id'], amount=r['amount'], created_by=user)
            for r in rows])
        event(op, user, 'CREATED', {'order': snapshot(op), 'invoice_allocations': allocation_snapshot(op),
                                    'request_id': str(request_id)})
        result.append(op.pk)
    batch.order_ids = result
    batch.save(update_fields=['order_ids'])
    return result, False


def validate_linked_decision(order, *, approve):
    """Called under an existing OP row lock. No settlement or release."""
    links = list(order.invoice_allocations.all().order_by('pk'))
    if not links:
        return
    if any(link.invoice_id is None for link in links) or sum((link.amount for link in links), ZERO) != order.amount:
        invalid('Vínculos financeiros incompletos ou legados. Revisão necessária.')
    invoices, orders = lock_invoices(link.invoice_id for link in links)
    if not approve:
        # Rejection must remain possible even if responsibility was revoked;
        # no amount is released by the rejection itself.
        return
    if not order.supplier_id or not order.supplier.active or not order.payer.is_active:
        invalid('Pagador ou fornecedor não confirmado.')
    validate_eligibility(invoices, orders, normalize_pc(order.pc), order.supplier_id)
    validate_dates([order.due_date], check_past=False)
    reserved = reserved_amounts(invoices)
    if any(reserved.get(pk, ZERO) > nf.amount for pk, nf in invoices.items()):
        invalid('Valor vinculado superior ao disponível na NF.')
