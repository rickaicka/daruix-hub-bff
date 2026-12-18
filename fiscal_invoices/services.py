"""New fiscal entries live in PostgreSQL. Access is consulted, never changed.

All Hub writes for one OC serialize on the same lock. Access writers cannot
participate in that transaction; use a single fiscal-entry writer at cutover.
"""
import json
from decimal import Decimal, ROUND_HALF_EVEN, localcontext

from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from integrations.legacy_bridge.client import LegacyBridgeClient, LegacyBridgeHttpError
from quotation_maps.models import PurchaseOrder
from .contract import validate_page
from .models import FiscalInvoice as FI, FiscalInvoiceEvent, PaymentInvoiceAllocation
from .views import LegacyFiscalUnavailable
from .extensions_views import configured_rates

TAXES = (FI.Kind.ISS, FI.Kind.INSS)
# Conservative policy: rental invoices also consume OC balance. Payment
# schedules and rental remittances are informational, as in the VBA module.
BALANCE_KINDS = (FI.Kind.INVOICE, FI.Kind.RENTAL_INVOICE, *TAXES)
ZERO = Decimal('0')
MONEY_LIMIT = Decimal('1e32')
DOCS = {0: 'NOTA FISCAL', 1: 'PROGRAMAÇÃO DE PAGAMENTO', 2: 'FATURA DE LOCAÇÃO',
        3: 'ISS', 4: 'INSS', 5: 'REMESSA DE LOCAÇÃO'}


def invalid(message):
    raise ValidationError(message)


def money(value):
    if value is None:
        raise LegacyFiscalUnavailable()
    result = Decimal(value)
    if not result.is_finite() or abs(result) >= MONEY_LIMIT:
        raise LegacyFiscalUnavailable()
    return result


def snapshot(item):
    fields = ('pc', 'purchase_order_id', 'legacy_oc_code', 'kind', 'nature', 'status',
              'invoice_number', 'supplier_id', 'supplier_name', 'document_description',
              'issue_date', 'due_date', 'amount', 'gross_amount', 'origin_invoice_id',
              'legacy_origin_invoice_id', 'tax_rate', 'calculated_tax_amount',
              'adjustment_reason', 'has_bank_slip', 'measurement', 'deleted_at', 'deleted_by_id')
    return json.loads(json.dumps({f: getattr(item, f) for f in fields}, cls=DjangoJSONEncoder))


def audit(item, actor, action, before=None, reason='', *, metadata=None):
    after = snapshot(item)
    changes = {'before': before, 'after': after}
    if reason:
        changes['reason'] = reason
    if metadata is not None:
        changes['metadata'] = metadata
    FiscalInvoiceEvent.objects.create(invoice=item, actor=actor, action=action, changes=changes)


def scope_of(item):
    return {'pc': item.pc, 'purchase_order_id': item.purchase_order_id,
            'legacy_oc_code': item.legacy_oc_code}


def scoped(scope):
    return FI.objects.filter(pc=scope['pc'], purchase_order_id=scope.get('purchase_order_id'),
                             legacy_oc_code=scope.get('legacy_oc_code'))


def legacy_context(scope):
    pc, code = scope['pc'], scope['legacy_oc_code']
    cursor = None
    entries = []
    order = None
    count = None
    try:
        client = LegacyBridgeClient()
        # Bounded pagination; never validate against a truncated set of NFs.
        for _ in range(100):
            args = dict(pc=pc, oc_code=code, after_id=cursor, limit=200)
            page = validate_page(client.list_fiscal_invoices(**args), **args)
            if order is None:
                order, count = page['purchase_order'], page['count']
            if order != page['purchase_order'] or count != page['count']:
                raise LegacyFiscalUnavailable()
            entries.extend(page['items'])
            cursor = page['next_after_id']
            if cursor is None:
                if len(entries) != count:
                    raise LegacyFiscalUnavailable()
                break
        else:
            raise LegacyFiscalUnavailable()
    except LegacyBridgeHttpError as exc:
        if exc.status_code == 404:
            raise NotFound('OC legada não localizada no PC informado.') from None
        raise LegacyFiscalUnavailable() from None
    except (ValueError, TypeError, KeyError, ArithmeticError):
        raise LegacyFiscalUnavailable() from None
    with localcontext() as ctx:
        ctx.prec = 64
        used = ZERO
        for row in entries:
            kind, status = row['nfTipoLancamento'], row['nfSituacao']
            # Null type is the legacy default real invoice. Unknown values
            # fail closed. Count status=0/NULL even if old cancel flag differs.
            if kind not in (None, 0, 1, 2, 3, 4, 5) or status not in (None, 0, 1):
                raise LegacyFiscalUnavailable()
            if status != 1 and (kind is None or kind in BALANCE_KINDS):
                # Never let a negative legacy adjustment expand write capacity
                # until its meaning is confirmed by the fiscal workflow.
                used += max(ZERO, money(row['valor']))
        return {'total': money(order['vconf']), 'legacy_used': used,
                'supplier_name': order['fornec'] or '', 'supplier_id': None,
                'cancelled': order['cancel'], 'source': 'LEGACY'}


def context_for(scope, *, lock=False):
    if scope.get('purchase_order_id') is not None:
        qs = PurchaseOrder.objects.all()
        if lock:
            qs = qs.select_for_update()
        oc = get_object_or_404(qs, pk=scope['purchase_order_id'])
        if str(oc.proposal.code).strip().upper() != scope['pc']:
            raise NotFound('OC não localizada no PC informado.')
        return {'total': oc.total, 'legacy_used': ZERO, 'supplier_id': oc.supplier_id,
                'supplier_name': str(oc.supplier.name or ''), 'cancelled': False, 'source': 'HUB'}
    if lock:
        # Namespace dedicated to fiscal OC locks. The legacy code is a signed
        # 32-bit positive Access LONG. Independent of OP numbering/locks.
        if connection.vendor != 'postgresql':
            raise LegacyFiscalUnavailable()
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock(%s, %s)', [706401, scope['legacy_oc_code']])
    return legacy_context(scope)


def used_by_hub(scope):
    # Use explicit precision for amounts with up to 36 digits.
    with localcontext() as ctx:
        ctx.prec = 64
        values = scoped(scope).filter(deleted_at__isnull=True, status=FI.Status.ACTIVE,
                                      kind__in=BALANCE_KINDS).values_list('amount', flat=True)
        return sum(values, ZERO)


def check_balance(scope, context, old_used):
    with localcontext() as ctx:
        ctx.prec = 64
        new_used = used_by_hub(scope) + context['legacy_used']
        old_used += context['legacy_used']
        # Corrections that reduce an existing excess and tax splits that do
        # not increase the total remain possible; new consumption cannot exceed OC.
        if new_used > context['total'] and new_used > old_used:
            invalid('O lançamento ultrapassa o saldo fiscal da OC.')


def check_oc(context):
    if context['cancelled'] is not False:
        invalid('OC cancelada ou com situação não confirmada.')
    if not context['supplier_name'].strip():
        invalid('OC sem fornecedor identificado.')
    if len(context['supplier_name']) > 255:
        invalid('Nome do fornecedor excede o limite do cadastro fiscal.')


def check_number(item):
    if item.kind == FI.Kind.INVOICE and not item.invoice_number.strip():
        invalid('Informe o número da nota fiscal.')


def document_text(item):
    if item.kind == FI.Kind.INVOICE:
        return {1: 'NOTA FISCAL DE MATERIAL', 2: 'NOTA FISCAL DE SERVIÇO'}.get(item.nature, DOCS[0])
    return DOCS[item.kind]


def _locked_item(pk):
    # Scope is immutable through the API. Always take OC lock before row lock.
    item = get_object_or_404(FI, pk=pk)
    scope = scope_of(item)
    context = context_for(scope, lock=True)
    item = get_object_or_404(scoped(scope).select_for_update(), pk=pk)
    # A retention can change its parent's net amount, and a fiscal action
    # on the parent can cascade to its children. Protect the entire family.
    # Future allocation writers must take the same OC lock before inserting
    # or releasing a link. No allocation writer is exposed in this patch.
    root_id = item.origin_invoice_id or item.pk
    family = FI.objects.filter(Q(pk=root_id) | Q(origin_invoice_id=root_id))
    if PaymentInvoiceAllocation.objects.filter(invoice_id__in=family.values('pk')).exists():
        invalid('Lançamento vinculado a uma ordem de pagamento. Alteração fiscal exige revisão do vínculo financeiro.')
    return item, scope, context


def _not_deleted(item):
    if item.deleted_at is not None:
        invalid('Lançamento excluído. Utilize a recuperação.')


def _active(item):
    _not_deleted(item)
    if item.status != FI.Status.ACTIVE:
        invalid('Lançamento cancelado.')


def _children(item):
    rows = item.retentions.select_for_update().filter(deleted_at__isnull=True).order_by('pk')
    if rows.exclude(kind__in=TAXES, pc=item.pc, purchase_order_id=item.purchase_order_id,
                    legacy_oc_code=item.legacy_oc_code).exists():
        invalid('Vínculo de retenção inconsistente. Revise o lançamento.')
    return rows


def _origin(item, scope):
    # Never create/rebalance an Access source NF: its net amount is read-only.
    if not item.origin_invoice_id or item.legacy_origin_invoice_id:
        invalid('Retenção de NF legada não pode alterar a nota de origem.')
    origin = get_object_or_404(scoped(scope).select_for_update(), pk=item.origin_invoice_id)
    _active(origin)
    if origin.kind != FI.Kind.INVOICE:
        invalid('Origem do imposto deve ser uma nota fiscal real.')
    return origin


def _change_net(origin, delta, actor, action):
    before = snapshot(origin)
    if origin.gross_amount is None:
        origin.gross_amount = origin.amount
    with localcontext() as ctx:
        ctx.prec = 64
        value = origin.amount + delta
    if value < ZERO or origin.gross_amount is None or value > origin.gross_amount:
        invalid('Valor líquido incompatível com a retenção.')
    origin.amount = value
    origin.save(update_fields=['amount', 'gross_amount', 'updated_at'])
    audit(origin, actor, action, before)


@transaction.atomic
def create_entry(data, actor):
    data = dict(data)
    scope = {k: data.pop(k) for k in ('pc', 'purchase_order_id', 'legacy_oc_code') if k in data}
    context = context_for(scope, lock=True)
    check_oc(context)
    old = used_by_hub(scope)
    if data['kind'] in TAXES:
        invalid('Utilize a ação específica de retenção.')
    item = FI(**scope, **data, supplier_id=context['supplier_id'],
              supplier_name=context['supplier_name'], created_by=actor)
    check_number(item)
    if item.kind == FI.Kind.INVOICE:
        item.gross_amount = item.amount
    if not item.document_description:
        item.document_description = document_text(item)
    item.save()
    check_balance(scope, context, old)
    audit(item, actor, 'CREATED')
    return item


@transaction.atomic
def update_entry(pk, data, actor):
    item, scope, context = _locked_item(pk)
    _active(item)
    check_oc(context)
    if item.kind in TAXES:
        allowed = {'due_date', 'document_description', 'has_bank_slip', 'measurement'}
        if set(data) - allowed:
            invalid('Valor, natureza e origem da retenção não podem ser editados diretamente.')
    elif _children(item).exists():
        if set(data) & {'amount', 'nature', 'invoice_number', 'issue_date'}:
            invalid('Remova as retenções antes de alterar valor, natureza, número ou emissão da NF.')
    before = snapshot(item)
    old = used_by_hub(scope)
    for key, value in data.items():
        setattr(item, key, value)
    if 'amount' in data and item.kind == FI.Kind.INVOICE:
        item.gross_amount = item.amount
    check_number(item)
    item.save()
    check_balance(scope, context, old)
    if before != snapshot(item):
        audit(item, actor, 'UPDATED', before)
    return item


@transaction.atomic
def create_retention(pk, data, actor):
    origin, scope, context = _locked_item(pk)
    _active(origin)
    check_oc(context)
    if origin.kind != FI.Kind.INVOICE:
        invalid('ISS e INSS exigem uma nota fiscal real ativa.')
    if _children(origin).filter(kind=data['kind'], status=FI.Status.ACTIVE).exists():
        invalid('Já existe retenção ativa desse tipo para a NF.')
    rate = data.get('tax_rate')
    reference_date = origin.issue_date
    rate_metadata = {'source': 'MANUAL', 'rate': str(rate), 'rule_id': None,
                     'effective_at': None, 'reference_date': reference_date.isoformat() if reference_date else None}
    if rate is None:
        if reference_date is None:
            invalid('Informe a data de emissão da NF para consultar a alíquota automática, ou informe a alíquota manualmente.')
        rates = configured_rates(origin.pc, reference_date)
        selected = rates['iss' if data['kind'] == FI.Kind.ISS else 'inss']
        if selected['rate'] is None:
            invalid('Alíquota não configurada. Informe a alíquota manualmente.')
        rate = Decimal(selected['rate'])
        rate_metadata = dict(selected, reference_date=reference_date.isoformat(),
                             municipality=rates['municipality'], uf=rates['uf'])
    old = used_by_hub(scope)
    base = origin.gross_amount if origin.gross_amount is not None else origin.amount
    with localcontext() as ctx:
        ctx.prec = 64
        amount = (base * rate).quantize(Decimal('0.01'), rounding=ROUND_HALF_EVEN)
    if amount <= ZERO or amount > origin.amount:
        invalid('Retenção superior ao valor líquido disponível ou igual a zero.')
    item = FI.objects.create(**scope, kind=data['kind'], nature=origin.nature,
                             invoice_number=origin.invoice_number, supplier_id=origin.supplier_id,
                             supplier_name=origin.supplier_name, origin_invoice=origin,
                             issue_date=origin.issue_date, due_date=data.get('due_date'),
                             gross_amount=base, amount=amount, calculated_tax_amount=amount,
                             tax_rate=rate, measurement=origin.measurement,
                             adjustment_reason=data.get('adjustment_reason', ''),
                             document_description=DOCS[data['kind']], created_by=actor)
    _change_net(origin, amount.copy_negate(), actor, 'RETENTION_ADDED')
    check_balance(scope, context, old)
    audit(item, actor, 'CREATED', metadata={'tax_rate': rate_metadata})
    return item


@transaction.atomic
def set_cancelled(pk, cancelled, actor, reason=''):
    item, scope, context = _locked_item(pk)
    _not_deleted(item)
    if item.kind != FI.Kind.INVOICE:
        invalid('Cancelamento e reativação se aplicam à nota fiscal real.')
    target = FI.Status.CANCELLED if cancelled else FI.Status.ACTIVE
    if item.status == target:
        invalid('A nota já está na situação solicitada.')
    old = used_by_hub(scope)
    if not cancelled:
        check_oc(context)
    for obj in [item, *list(_children(item))]:
        before = snapshot(obj)
        obj.status = target
        obj.save(update_fields=['status', 'updated_at'])
        audit(obj, actor, 'CANCELLED' if cancelled else 'REACTIVATED', before, reason)
    check_balance(scope, context, old)
    return item


@transaction.atomic
def delete_entry(pk, actor, reason=''):
    item, scope, context = _locked_item(pk)
    _not_deleted(item)
    if item.kind in TAXES:
        origin = _origin(item, scope)
        _change_net(origin, item.amount, actor, 'RETENTION_REMOVED')
    stamp = timezone.now()
    for obj in [item, *list(_children(item))]:
        before = snapshot(obj)
        obj.deleted_at, obj.deleted_by = stamp, actor
        obj.save(update_fields=['deleted_at', 'deleted_by', 'updated_at'])
        audit(obj, actor, 'DELETED', before, reason)
    return item


@transaction.atomic
def restore_entry(pk, actor, reason=''):
    item, scope, context = _locked_item(pk)
    if item.deleted_at is None:
        invalid('Lançamento não está excluído.')
    check_oc(context)
    old = used_by_hub(scope)
    if item.kind in TAXES:
        origin = _origin(item, scope)
        if _children(origin).filter(kind=item.kind, status=FI.Status.ACTIVE).exists():
            invalid('Já existe retenção ativa desse tipo para a NF.')
        if (origin.gross_amount != item.gross_amount or origin.invoice_number != item.invoice_number
                or origin.nature != item.nature or origin.issue_date != item.issue_date):
            invalid('A nota de origem foi alterada. Cadastre uma nova retenção.')
        _change_net(origin, item.amount.copy_negate(), actor, 'RETENTION_RESTORED')
    # Restore only children deleted in the same atomic operation; independent
    # prior deletions remain archived. All retain their original identifiers.
    children = list(item.retentions.select_for_update().filter(deleted_at=item.deleted_at))
    if any(scope_of(child) != scope or child.kind not in TAXES for child in children):
        invalid('Vínculo de retenção inconsistente. Revise o lançamento.')
    for obj in [item, *children]:
        before = snapshot(obj)
        obj.deleted_at = obj.deleted_by = None
        obj.save(update_fields=['deleted_at', 'deleted_by', 'updated_at'])
        audit(obj, actor, 'RESTORED', before, reason)
    check_balance(scope, context, old)
    return item


def fiscal_summary(scope):
    context = context_for(scope)
    with localcontext() as ctx:
        ctx.prec = 64
        hub = used_by_hub(scope)
        total = context['legacy_used'] + hub
        return {'oc_amount': str(context['total']), 'legacy_fiscal_total': str(context['legacy_used']),
                'hub_fiscal_total': str(hub), 'fiscal_total': str(total),
                'fiscal_balance': str(context['total'] - total),
                'source': context['source'], 'is_payment_balance': False}
