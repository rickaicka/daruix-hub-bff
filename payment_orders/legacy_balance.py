"""Documentary balance review for current Access NFs. No payment authorization."""
from decimal import Decimal

from django.db import IntegrityError, transaction
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from fiscal_invoices.contract import validate_page
from fiscal_invoices.models import PaymentInvoiceAllocation
from fiscal_invoices.views import LegacyFiscalUnavailable
from integrations.legacy_bridge.client import LegacyBridgeClient, LegacyBridgeHttpError
from .legacy_reconciliation import classify_invoice, ZERO
from .legacy_responsibility import Scope, Conflict, fingerprint, latest
from .models import LegacyInvoiceBalanceConfirmation, PaymentOrder
from .payment_configuration import require_admin
from .policy import READ_ROLES, HR, can_see, role_of

CENT = Decimal('0.01')
MAX_AMOUNT = Decimal('99999999999999.99')


class InvoiceScope(Scope):
    invoice_id = serializers.IntegerField(min_value=1, max_value=2147483647)


class BalanceInput(InvoiceScope):
    source_fingerprint = serializers.RegexField(regex=r'\A[0-9a-f]{64}\Z')
    expected_revision = serializers.IntegerField(min_value=0, max_value=2147483646)
    expected_responsibility_revision = serializers.IntegerField(min_value=1, max_value=2147483647)
    expected_hub_reserved = serializers.DecimalField(max_digits=16, decimal_places=2, min_value=ZERO)
    previously_paid = serializers.DecimalField(max_digits=16, decimal_places=2, min_value=ZERO)
    reason = serializers.CharField(max_length=2000, min_length=1)


def fetch_source(pc, oc_code, invoice_id):
    args = dict(pc=pc, oc_code=oc_code, after_id=invoice_id - 1, limit=1)
    try:
        page = validate_page(LegacyBridgeClient().list_fiscal_invoices(**args), **args)
    except LegacyBridgeHttpError as exc:
        if exc.status_code == 404:
            raise NotFound('OC atual não localizada.') from None
        raise LegacyFiscalUnavailable() from None
    except (ValueError, TypeError, KeyError, ArithmeticError):
        raise LegacyFiscalUnavailable() from None
    if not page['items'] or page['items'][0]['CODIGO'] != invoice_id:
        raise NotFound('NF atual não localizada na OC informada.')
    return {'purchase_order': page['purchase_order'], 'invoice': page['items'][0]}


def state(source, pc, code, identifier):
    order, nf = source['purchase_order'], source['invoice']
    resp = latest(pc, code)
    previous = LegacyInvoiceBalanceConfirmation.objects.filter(legacy_invoice_id=identifier).order_by('-revision').first()
    if previous and (previous.pc, previous.legacy_oc_code) != (pc, code):
        raise Conflict('NF conciliada em outra referência; revisão necessária.')
    reserved = ZERO
    conflict = False
    for link in PaymentInvoiceAllocation.objects.filter(legacy_invoice_id=identifier).values('legacy_pc', 'legacy_oc_code', 'amount', 'payment_order__pc'):
        if (link['legacy_pc'], link['legacy_oc_code'], link['payment_order__pc']) != (pc, code, pc):
            conflict = True
        else:
            reserved += link['amount']
    # An unallocated manual order on this OC may overlap the invoice balance.
    manual = PaymentOrder.objects.filter(pc__iexact=pc, purchase_order_reference=str(code), invoice_allocations__isnull=True).exists()
    try:
        triage = classify_invoice(order, nf, reserved, conflict)
        amount = Decimal(nf['valor'] or '0')
        paid = Decimal(nf['valorQuitado'] or '0')
        # Documentary review may resolve payment indicators and ambiguous payer flags,
        # but not cancellation, settlement, malformed references or authorization.
        reasons = [r for r in triage['reasons'] if r not in {
            'CLIENT_RESPONSIBILITY', 'RESPONSIBILITY_UNCONFIRMED',
            'LEGACY_PAYMENT_INDICATOR', 'HUB_ALLOCATION_EXISTS'}]
        if not resp or resp.source_fingerprint != fingerprint(order) or resp.responsibility != 'DARUIX':
            reasons.append('DARUIX_RESPONSIBILITY_NOT_CONFIRMED')
        if amount > MAX_AMOUNT or paid < ZERO or paid > amount or paid != paid.quantize(CENT):
            reasons.append('INVALID_LEGACY_PAYMENT_AMOUNT')
        if reserved > amount or reserved > MAX_AMOUNT:
            reasons.append('HUB_RESERVATION_EXCEEDS_INVOICE')
        if manual:
            reasons.append('UNALLOCATED_HUB_ORDER_ON_OC')
    except (ValueError, TypeError, KeyError, ArithmeticError):
        raise LegacyFiscalUnavailable() from None
    token = fingerprint(source)
    stale = bool(previous and (previous.source_fingerprint != token or not resp or
                previous.responsibility_id != resp.pk or previous.hub_reserved_at_confirmation != reserved or reasons))
    current = previous if previous and not stale else None
    return resp, previous, reasons, {
        'pc': pc, 'oc_code': code, 'invoice_id': identifier,
        'source_snapshot': source, 'source_fingerprint': token,
        'responsibility_revision': resp.revision if resp else 0,
        'revision': previous.revision if previous else 0,
        'review_status': 'STALE' if stale else ('RECONCILED' if current else ('BLOCKED' if reasons else 'UNCONFIRMED')),
        'reasons': reasons, 'invoice_amount': str(amount),
        'legacy_paid_indicator': nf['valorQuitado'], 'hub_reserved': str(reserved),
        'last_confirmation': {'previously_paid': str(previous.previously_paid), 'reason': previous.reason,
                              'confirmed_by': previous.confirmed_by_id, 'confirmed_at': previous.confirmed_at,
                              'responsibility_revision': previous.responsibility.revision} if previous else None,
        'confirmed_payment_balance': str(current.invoice_amount - current.previously_paid) if current else None,
        'reconciled_balance_after_reservations': str(current.invoice_amount - current.previously_paid - reserved) if current else None,
        'can_create_payment_order': False, 'legacy_payment_cutover_verified': False,
    }


class LegacyInvoiceBalanceView(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ['get', 'post', 'head', 'options']

    def get(self, request):
        role = role_of(request.user)
        if role not in READ_ROLES:
            raise PermissionDenied()
        query = InvoiceScope(data=request.query_params)
        query.is_valid(raise_exception=True)
        d = query.validated_data
        pc, code, identifier = d['pc'], d['oc_code'], d['invoice_id']
        if not can_see(role, pc, 'RH' if role == HR else 'COMUM'):
            raise PermissionDenied()
        return Response(state(fetch_source(pc, code, identifier), pc, code, identifier)[3])

    def post(self, request):
        require_admin(request.user)
        serializer = BalanceInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        pc, code, identifier = d['pc'], d['oc_code'], d['invoice_id']
        source = fetch_source(pc, code, identifier)
        try:
            with transaction.atomic():
                # Serialize competing confirmations for this OC against the current
                # responsibility revision; a later revision invalidates our record.
                resp = latest(pc, code)
                if resp:
                    type(resp).objects.select_for_update().filter(legacy_oc_code=code).order_by('revision').first()
                resp, previous, reasons, data = state(source, pc, code, identifier)
                if (data['source_fingerprint'] != d['source_fingerprint'] or
                        data['revision'] != d['expected_revision'] or
                        data['responsibility_revision'] != d['expected_responsibility_revision'] or
                        Decimal(data['hub_reserved']) != d['expected_hub_reserved']):
                    raise Conflict('NF, responsabilidade ou reserva alterada; consulte novamente.')
                if reasons:
                    raise ValidationError({'reasons': reasons})
                amount = Decimal(data['invoice_amount'])
                reserved = Decimal(data['hub_reserved'])
                paid = d['previously_paid']
                if paid < Decimal(data['legacy_paid_indicator'] or '0') or paid + reserved > amount:
                    raise ValidationError({'previously_paid': 'Valor incompatível com indicadores do legado ou reservas do Hub.'})
                LegacyInvoiceBalanceConfirmation.objects.create(
                    legacy_invoice_id=identifier, pc=pc, legacy_oc_code=code,
                    revision=data['revision'] + 1, responsibility=resp,
                    source_snapshot=source, source_fingerprint=data['source_fingerprint'],
                    invoice_amount=amount, previously_paid=paid, hub_reserved_at_confirmation=reserved,
                    reason=d['reason'], confirmed_by=request.user)
                result = state(source, pc, code, identifier)[3]
        except IntegrityError:
            raise Conflict('Conciliação concorrente ou incompatível; consulte novamente.') from None
        return Response(result, status=201)
