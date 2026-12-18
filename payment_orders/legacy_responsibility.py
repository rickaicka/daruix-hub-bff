"""Auditable responsibility confirmation, separate from legacy balance and payment."""
import hashlib
import json

from django.db import IntegrityError, transaction
from rest_framework import serializers
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from fiscal_invoices.contract import validate_page
from fiscal_invoices.crud_serializers import StrictSerializer
from fiscal_invoices.models import PaymentInvoiceAllocation
from fiscal_invoices.views import LegacyFiscalUnavailable
from integrations.legacy_bridge.client import LegacyBridgeClient, LegacyBridgeHttpError
from .legacy_reconciliation import responsibility_hint
from .models import LegacyOCResponsibilityConfirmation, PaymentOrder, PurchaseOrderPaymentResponsibility
from .payment_configuration import require_admin
from .policy import READ_ROLES, HR, can_see, normalize_pc, role_of


class Conflict(APIException):
    status_code = 409
    default_detail = 'Confirmação ou referência alterada; consulte novamente.'
    default_code = 'legacy_responsibility_conflict'


class Scope(StrictSerializer):
    pc = serializers.CharField(max_length=20)
    oc_code = serializers.IntegerField(min_value=1, max_value=2147483647)

    def validate_pc(self, value):
        return normalize_pc(value)


class Confirmation(Scope):
    responsibility = serializers.ChoiceField(choices=PurchaseOrderPaymentResponsibility.Kind.choices)
    reason = serializers.CharField(max_length=2000, min_length=1)
    source_fingerprint = serializers.RegexField(regex=r'\A[0-9a-f]{64}\Z')
    expected_revision = serializers.IntegerField(min_value=0, max_value=2147483646)


def fetch_order(pc, oc_code):
    args = dict(pc=pc, oc_code=oc_code, after_id=None, limit=1)
    try:
        return validate_page(LegacyBridgeClient().list_fiscal_invoices(**args), **args)['purchase_order']
    except LegacyBridgeHttpError as exc:
        if exc.status_code == 404:
            raise NotFound('OC atual não localizada no PC informado.') from None
        raise LegacyFiscalUnavailable() from None
    except (ValueError, TypeError, KeyError, ArithmeticError):
        raise LegacyFiscalUnavailable() from None


def fingerprint(order):
    return hashlib.sha256(json.dumps(order, sort_keys=True, ensure_ascii=True,
                                     separators=(',', ':')).encode()).hexdigest()


def latest(pc, oc_code):
    row = LegacyOCResponsibilityConfirmation.objects.filter(legacy_oc_code=oc_code).order_by('-revision').first()
    if row and row.pc != pc:
        raise Conflict('Referência legada já confirmada em outro PC; revisão necessária.')
    return row


def response_data(order, row):
    token = fingerprint(order)
    stale = bool(row and row.source_fingerprint != token)
    return {'pc': order['pc'], 'oc_code': order['codigo'],
            'responsibility_hint': responsibility_hint(order), 'source_snapshot': order,
            'source_fingerprint': token, 'revision': row.revision if row else 0,
            'confirmation_status': 'STALE' if stale else ('CONFIRMED' if row else 'UNCONFIRMED'),
            'confirmed_responsibility': row.responsibility if row and not stale else None,
            'last_confirmation': {'responsibility': row.responsibility, 'reason': row.reason,
                                  'confirmed_by': row.confirmed_by_id, 'confirmed_at': row.confirmed_at,
                                  'source_snapshot': row.source_snapshot} if row else None,
            'legacy_payments_reconciled': False, 'can_create_payment_order': False}


class LegacyOCResponsibilityView(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ['get', 'post', 'head', 'options']

    def get(self, request):
        role = role_of(request.user)
        if role not in READ_ROLES:
            raise PermissionDenied()
        query = Scope(data=request.query_params)
        query.is_valid(raise_exception=True)
        pc, code = query.validated_data['pc'], query.validated_data['oc_code']
        if not can_see(role, pc, 'RH' if role == HR else 'COMUM'):
            raise PermissionDenied()
        return Response(response_data(fetch_order(pc, code), latest(pc, code)))

    def post(self, request):
        require_admin(request.user)
        serializer = Confirmation(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        pc, code = data['pc'], data['oc_code']
        order = fetch_order(pc, code)
        token = fingerprint(order)
        if token != data['source_fingerprint']:
            raise Conflict()
        if order['cancel'] is not False:
            raise ValidationError('OC cancelada ou situação de cancelamento indefinida.')
        try:
            with transaction.atomic():
                previous = latest(pc, code)
                if previous:
                    LegacyOCResponsibilityConfirmation.objects.select_for_update().filter(legacy_oc_code=code).order_by('revision').first()
                    previous = latest(pc, code)
                revision = previous.revision if previous else 0
                if revision != data['expected_revision']:
                    raise Conflict()
                # Existing references require separate financial review, not a policy change.
                if (PaymentInvoiceAllocation.objects.filter(legacy_oc_code=code).exists() or
                        PaymentOrder.objects.filter(pc__iexact=pc, purchase_order_reference=str(code)).exists()):
                    raise Conflict('OC com vínculo financeiro no Hub: revisão específica necessária.')
                row = LegacyOCResponsibilityConfirmation.objects.create(
                    legacy_oc_code=code, pc=pc, revision=revision + 1,
                    responsibility=data['responsibility'], source_snapshot=order,
                    source_fingerprint=token, reason=data['reason'], confirmed_by=request.user)
        except IntegrityError:
            # Unique OC/revision prevents two competing confirmations at the same revision.
            raise Conflict() from None
        return Response(response_data(order, row), status=201)
