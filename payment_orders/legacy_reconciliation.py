"""Read-only financial triage of current Access invoices; never release payment."""
from collections import defaultdict
from decimal import Decimal

from django.db.models import Sum
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from fiscal_invoices.contract import validate_page
from fiscal_invoices.models import PaymentInvoiceAllocation
from fiscal_invoices.views import FiscalQuery, LegacyFiscalUnavailable
from integrations.legacy_bridge.client import LegacyBridgeClient, LegacyBridgeHttpError
from .policy import READ_ROLES, HR, role_of, can_see

ZERO = Decimal('0.00')


def responsibility_hint(order):
    flags = tuple(order[key] for key in ('pgCli', 'pgDaruix', 'pgOpcional'))
    return {(True, False, False): 'CLIENT', (False, True, False): 'DARUIX'}.get(flags, 'UNCONFIRMED')


def classify_invoice(order, invoice, reserved=ZERO, reference_conflict=False):
    status = (invoice['status'] or '').strip().casefold()
    amount = Decimal(invoice['valor'] or '0')
    paid = Decimal(invoice['valorQuitado'] or '0')
    responsibility = responsibility_hint(order)
    reasons = []
    if responsibility != 'DARUIX':
        reasons.append('CLIENT_RESPONSIBILITY' if responsibility == 'CLIENT' else 'RESPONSIBILITY_UNCONFIRMED')
    if order['cancel'] is not False or order['aut'] is not True:
        reasons.append('OC_CANCELLED_OR_AUTHORIZATION_UNCONFIRMED')
    if order['quitado'] is not False or order['encerrado'] is not False:
        reasons.append('OC_SETTLEMENT_OR_CLOSURE_REQUIRES_REVIEW')
    if invoice['nfTipoLancamento'] != 0 or invoice['nfSituacao'] != 0 or invoice['notacancelada'] is not False:
        reasons.append('NOT_CONFIRMED_ACTIVE_INVOICE')
    if status != 'em aberto':
        reasons.append('LEGACY_MARKED_SETTLED' if status == 'quitado' else 'UNKNOWN_LEGACY_STATUS')
    if amount <= ZERO or amount != amount.quantize(Decimal('0.01')) or not (invoice['numnf'] or '').strip():
        reasons.append('INVALID_INVOICE_AMOUNT_OR_NUMBER')
    if (paid != ZERO or invoice['dataPagamentoReal'] or invoice['usadaNaOP'] not in (None, 0)
            or invoice['solicitacaoDePagamentoID'] not in (None, 0)):
        reasons.append('LEGACY_PAYMENT_INDICATOR')
    if reserved > ZERO:
        reasons.append('HUB_ALLOCATION_EXISTS')
    if reference_conflict:
        reasons.append('HUB_REFERENCE_CONFLICT')
    return {
        'legacy_invoice_id': invoice['CODIGO'],
        'legacy_pc': invoice['pc'], 'legacy_oc_code': invoice['codreq'],
        'invoice_number': invoice['numnf'], 'supplier_name': invoice['fornecnf'],
        'amount': invoice['valor'], 'legacy_status': invoice['status'],
        'legacy_paid_indicator': invoice['valorQuitado'],
        'legacy_payment_date_indicator': invoice['dataPagamentoReal'],
        'legacy_responsibility_hint': responsibility,
        'hub_reserved': str(reserved),
        'review_status': 'BLOCKED' if reasons else 'REQUIRES_RECONCILIATION',
        'reasons': reasons,
        # Neither the absence of an indicator nor an empty allocation sum proves a balance.
        'confirmed_payment_balance': None,
        'can_create_payment_order': False,
    }


class LegacyReconciliationView(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ['get', 'head', 'options']

    def get(self, request):
        role = role_of(request.user)
        if role not in READ_ROLES:
            raise PermissionDenied()
        query = FiscalQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        args = dict(query.validated_data)
        args.setdefault('after_id', None)
        if not can_see(role, args['pc'], 'RH' if role == HR else 'COMUM'):
            raise PermissionDenied()
        try:
            page = validate_page(LegacyBridgeClient().list_fiscal_invoices(**args), **args)
            # Fail closed if malformed monetary values cannot be used for triage.
            for nf in page['items']:
                classify_invoice(page['purchase_order'], nf)
        except LegacyBridgeHttpError as exc:
            if exc.status_code == 404:
                raise NotFound('OC atual não localizada no PC informado.') from None
            raise LegacyFiscalUnavailable() from None
        except (ValueError, TypeError, KeyError, ArithmeticError):
            raise LegacyFiscalUnavailable() from None
        reserved = defaultdict(lambda: ZERO)
        conflicts = set()
        for row in (PaymentInvoiceAllocation.objects.filter(
                legacy_invoice_id__in=[nf['CODIGO'] for nf in page['items']])
                .values('legacy_invoice_id', 'legacy_pc', 'legacy_oc_code')
                .annotate(total=Sum('amount')).order_by()):
            identifier = row['legacy_invoice_id']
            if (row['legacy_pc'], row['legacy_oc_code']) != (args['pc'], args['oc_code']):
                conflicts.add(identifier)
            else:
                reserved[identifier] += row['total']
        return Response({
            'pc': args['pc'], 'oc_code': args['oc_code'], 'origin': 'LEGACY_CURRENT',
            'responsibility_hint': responsibility_hint(page['purchase_order']),
            'items': [classify_invoice(page['purchase_order'], nf, reserved[nf['CODIGO']],
                                       nf['CODIGO'] in conflicts) for nf in page['items']],
            'count': page['count'], 'limit': page['limit'], 'next_after_id': page['next_after_id'],
            'read_only': True, 'legacy_payments_reconciled': False,
            'can_create_payment_order': False,
        })
