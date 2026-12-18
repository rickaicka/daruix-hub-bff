"""Payment suggestions and explicit responsibility; no automatic payment authorization."""
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from commercial.models import Party, Proposal
from fiscal_invoices.crud_serializers import StrictSerializer
from fiscal_invoices.models import PaymentInvoiceAllocation
from quotation_maps.models import PurchaseOrder
from .models import Payer, PaymentPayerDefault, PurchaseOrderPaymentResponsibility, PaymentOrder
from .policy import ADMIN, READ_ROLES, HR, role_of, can_see, normalize_pc, administrative_pc_codes


def require_admin(user):
    if role_of(user) != ADMIN:
        raise PermissionDenied('Configuração financeira restrita ao administrador.')


def proposal_for_pc(pc):
    matches = list(Proposal.objects.filter(code__iexact=pc).select_related('party')[:2])
    if len(matches) > 1:
        raise ValidationError('PC ambíguo.')
    if not matches and pc not in administrative_pc_codes():
        raise ValidationError('PC não cadastrado.')
    return matches[0] if matches else None


def suggestion(pc):
    proposal = proposal_for_pc(pc)
    rule = PaymentPayerDefault.objects.filter(pc=pc).select_related('payer').first()
    source = 'PC'
    # An inactive PC override requires explicit review, not a silent fallback.
    if rule is None and proposal is not None:
        rule = PaymentPayerDefault.objects.filter(party_id=proposal.party_id).select_related('payer').first()
        source = 'CLIENT'
    if rule is None or not rule.payer.is_active:
        return {'pc': pc, 'payer': None, 'source': 'MANUAL', 'inactive_rule': rule is not None}
    return {'pc': pc, 'payer': {'id': rule.payer_id, 'name': rule.payer.name},
            'source': source, 'inactive_rule': False}


class PCQuery(StrictSerializer):
    pc = serializers.CharField(max_length=20)

    def validate_pc(self, value):
        return normalize_pc(value)


class PayerSuggestionView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        role = role_of(request.user)
        if role not in READ_ROLES:
            raise PermissionDenied()
        query = PCQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        pc = query.validated_data['pc']
        if not can_see(role, pc, 'RH' if role == HR else 'COMUM'):
            raise PermissionDenied()
        return Response(suggestion(pc))


class DefaultInput(StrictSerializer):
    pc = serializers.CharField(max_length=20, required=False)
    party = serializers.IntegerField(min_value=1, max_value=9223372036854775807, required=False)
    payer = serializers.IntegerField(min_value=1, max_value=9223372036854775807)

    def validate(self, attrs):
        if ('pc' in attrs) == ('party' in attrs):
            raise ValidationError('Informe exatamente um PC ou cliente.')
        return attrs


def rule_data(rule):
    return {'id': rule.pk, 'pc': rule.pc, 'party': rule.party_id,
            'payer': rule.payer_id, 'payer_name': rule.payer.name,
            'updated_by': rule.updated_by_id, 'updated_at': rule.updated_at}


class PayerDefaultsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        require_admin(request.user)
        # Small configuration catalog, not the complete list of proposals.
        return Response({'items': [rule_data(r) for r in
            PaymentPayerDefault.objects.select_related('payer').order_by('pk')]})

    @transaction.atomic
    def put(self, request):
        require_admin(request.user)
        serializer = DefaultInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        payer = get_object_or_404(Payer.objects.filter(is_active=True), pk=data['payer'])
        if 'pc' in data:
            pc = normalize_pc(data['pc'])
            proposal_for_pc(pc)
            key = {'pc': pc}
        else:
            get_object_or_404(Party, pk=data['party'])
            key = {'party_id': data['party']}
        rule, _ = PaymentPayerDefault.objects.update_or_create(
            **key, defaults={'payer': payer, 'updated_by': request.user})
        return Response(rule_data(rule))


class ResponsibilityInput(StrictSerializer):
    responsibility = serializers.ChoiceField(choices=PurchaseOrderPaymentResponsibility.Kind.choices)


class OCResponsibilityView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, oc_id):
        role = role_of(request.user)
        if role not in READ_ROLES:
            raise PermissionDenied()
        oc = get_object_or_404(PurchaseOrder.objects.select_related('proposal'), pk=oc_id)
        if not can_see(role, normalize_pc(oc.proposal.code), 'RH' if role == HR else 'COMUM'):
            raise PermissionDenied()
        return Response(self.data(oc))

    @staticmethod
    def data(oc):
        policy = PurchaseOrderPaymentResponsibility.objects.filter(purchase_order=oc).first()
        return {'purchase_order': oc.pk, 'pc': oc.proposal.code,
                'responsibility': policy.responsibility if policy else 'UNCONFIRMED',
                'confirmed_by': policy.confirmed_by_id if policy else None,
                'confirmed_at': policy.confirmed_at if policy else None}

    @transaction.atomic
    def put(self, request, oc_id):
        require_admin(request.user)
        serializer = ResponsibilityInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        value = serializer.validated_data['responsibility']
        # Same first lock as fiscal generation. Do not mutate policy under reservations.
        oc = get_object_or_404(PurchaseOrder.objects.select_for_update(), pk=oc_id)
        policy = PurchaseOrderPaymentResponsibility.objects.filter(purchase_order=oc).first()
        if policy and policy.responsibility == value:
            return Response(self.data(oc))
        if (PaymentInvoiceAllocation.objects.filter(invoice__purchase_order=oc).exists() or
                PaymentOrder.objects.filter(Q(purchase_order=oc) |
                    Q(pc=oc.proposal.code, purchase_order_reference=oc.code)).exists()):
            raise ValidationError('OC com vínculo financeiro: responsabilidade exige revisão específica.')
        PurchaseOrderPaymentResponsibility.objects.update_or_create(
            purchase_order=oc, defaults={'responsibility': value, 'confirmed_by': request.user})
        return Response(self.data(oc))
