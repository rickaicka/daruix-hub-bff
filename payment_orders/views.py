import json
from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet
from commercial.models import Proposal
from quotation_maps.models import Supplier, PurchaseOrder
from integrations.legacy_bridge.client import LegacyBridgeClient, LegacyBridgeHttpError
from .models import (PaymentOrder, PaymentOrderEvent, Beneficiary, Bank, BankAccount,
                     Payer, CostCenter, CostCenterItem)
from .policy import (ADMIN, BOARD, HR, READ_ROLES, CREATE_ROLES, ADMIN_PC_ROLES,
                     APPROVAL_ROLES, can_see, can_edit, role_of, normalize_pc, operational_pc,
                     administrative_pc_codes)
from .serializers import PaymentOrderSerializer, EventSerializer
from .central_ledger_write import reject_old_write_during_pilot
from .legacy_oc_catalog import list_legacy_purchase_orders
from .fiscal_payments import (FiscalPaymentInput, create_batch, allocation_snapshot,
                              validate_linked_decision, CandidateQuery, candidates, candidate_data,
                              ScheduleInput, preview_schedule)


class Pagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


def require_role(request, allowed=READ_ROLES):
    role = role_of(request.user)
    if role not in allowed:
        raise PermissionDenied('Acesso não autorizado às solicitações de pagamento.')
    return role


def snapshot(order):
    names = ('pc', 'kind', 'status', 'payer_id', 'cost_center_id', 'cost_center_item_id',
             'beneficiary_id', 'supplier_id', 'bank_account_id', 'purchase_order_id',
             'purchase_order_reference', 'description', 'reference', 'invoice_number', 'notes', 'amount',
             'due_date', 'payment_method', 'decision_reason', 'decided_by_id', 'decided_at')
    return json.loads(json.dumps({key: getattr(order, key) for key in names}, cls=DjangoJSONEncoder))


def event(order, user, action, changes=None, previous_pc=""):
    PaymentOrderEvent.objects.create(order_id=order.pk, pc=order.pc, previous_pc=previous_pc, actor=user, action=action,
                                     changes=changes if changes is not None else snapshot(order))


class PaymentOrderViewSet(ModelViewSet):
    permission_classes = [IsAuthenticated]
    serializer_class = PaymentOrderSerializer
    pagination_class = Pagination
    filter_backends = []
    http_method_names = ['get', 'post', 'put', 'patch', 'delete', 'head', 'options']

    def get_queryset(self):
        role = require_role(self.request)
        qs = PaymentOrder.objects.all()
        if role != ADMIN:
            qs = qs.filter(kind__in=("COMUM", "RH"))
        if role not in ADMIN_PC_ROLES:
            qs = qs.filter(pc__regex=r'^PC[0-9]{5}$').exclude(pc__in=administrative_pc_codes())
        if self.action == 'list':
            for field in ('pc', 'kind', 'status'):
                if val := self.request.query_params.get(field):
                    qs = qs.filter(**{field: val.upper()})
            if search := self.request.query_params.get('search', '').strip():
                qs = qs.filter(Q(pc__icontains=search) | Q(description__icontains=search)
                               | Q(reference__icontains=search) | Q(invoice_number__icontains=search) | Q(purchase_order_reference__icontains=search))
        return qs

    def _locked(self):
        obj = get_object_or_404(self.get_queryset().select_for_update(), pk=self.kwargs['pk'])
        self.check_object_permissions(self.request, obj)
        return obj

    def create(self, request, *args, **kwargs):
        require_role(request, CREATE_ROLES)
        reject_old_write_during_pilot()
        return super().create(request, *args, **kwargs)

    @transaction.atomic
    def perform_create(self, serializer):
        role = require_role(self.request, CREATE_ROLES)
        obj = serializer.save(created_by=self.request.user, kind='RH' if role == HR else 'COMUM')
        event(obj, self.request.user, 'CREATED')

    @action(detail=False, methods=['post'], url_path='schedule-preview')
    def schedule_preview(self, request):
        require_role(request, CREATE_ROLES)
        serializer = ScheduleInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(preview_schedule(serializer.validated_data))

    @action(detail=False, methods=['get'], url_path='fiscal-candidates')
    def fiscal_candidates(self, request):
        require_role(request, CREATE_ROLES)
        query = CandidateQuery(data={key: request.query_params.get(key)
                                     for key in ('pc', 'supplier')})
        query.is_valid(raise_exception=True)
        page = self.paginate_queryset(candidates(**query.validated_data, user=request.user))
        return self.get_paginated_response([candidate_data(nf) for nf in page])

    @action(detail=False, methods=['post'], url_path='from-invoices')
    def from_invoices(self, request):
        require_role(request, CREATE_ROLES)
        reject_old_write_during_pilot()
        serializer = FiscalPaymentInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        ids, replay = create_batch(serializer.validated_data, request)
        return Response({'order_ids': ids, 'replayed': replay},
                        status=status.HTTP_200_OK if replay else status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'], url_path='invoice-allocations')
    def invoice_allocations(self, request, pk=None):
        return Response({'items': allocation_snapshot(self.get_object())})

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        role = require_role(request)
        reject_old_write_during_pilot()
        obj = self._locked()
        if not can_edit(role, request.user.pk, obj):
            raise PermissionDenied('Edição não autorizada.')
        serializer = self.get_serializer(obj, data=request.data, partial=kwargs.get('partial', False))
        serializer.is_valid(raise_exception=True)
        # Until financial reallocation is implemented, do not let the ordinary
        # edit endpoint silently invalidate any existing invoice allocation.
        if obj.invoice_allocations.exists() and any(
            getattr(obj, name) != value
            for name, value in serializer.validated_data.items()
            if name not in {'description', 'notes'}
        ):
            raise ValidationError('OP vinculada a notas fiscais. Alteração financeira exige revisão dos vínculos.')
        before = snapshot(obj)
        obj = serializer.save()
        after = snapshot(obj)
        changed = {key: {'before': before[key], 'after': value} for key, value in after.items() if before[key] != value}
        event(obj, request.user, 'UPDATED', {'fields': changed}, previous_pc=before['pc'])
        return Response(serializer.data)

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        require_role(request, {ADMIN})
        reject_old_write_during_pilot()
        obj = self._locked()
        if obj.invoice_allocations.exists():
            raise ValidationError('OP vinculada a notas fiscais. Revise os vínculos antes da exclusão.')
        event(obj, request.user, 'DELETED')
        obj.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    def _decide(self, request, decision):
        require_role(request, APPROVAL_ROLES)
        reject_old_write_during_pilot()
        with transaction.atomic():
            obj = self._locked()
            validate_linked_decision(obj, approve=decision == PaymentOrder.Status.APPROVED)
            reason = serializers.CharField(required=False, allow_blank=True, max_length=5000)
            raw = request.data.get('reason', '')
            reason = reason.run_validation(raw)
            previous = obj.status
            obj.status = decision
            obj.decided_by = request.user
            obj.decided_at = timezone.now()
            obj.decision_reason = reason
            if decision == PaymentOrder.Status.APPROVED and obj.first_approved_at is None:
                obj.first_approved_at = obj.decided_at
            obj.save(update_fields=['status', 'decided_by', 'decided_at', 'decision_reason', 'first_approved_at', 'updated_at'])
            event(obj, request.user, decision, {'previous_status': previous, 'status': decision, 'reason': reason})
            return Response(self.get_serializer(obj).data)

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        return self._decide(request, PaymentOrder.Status.APPROVED)

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        return self._decide(request, PaymentOrder.Status.REJECTED)

    @action(detail=True, methods=['get'])
    def history(self, request, pk=None):
        obj = self.get_object()
        qs = PaymentOrderEvent.objects.filter(order_id=obj.pk)
        if role_of(request.user) not in ADMIN_PC_ROLES:
            qs = qs.filter(pc__regex=r'^PC[0-9]{5}$').exclude(pc__in=administrative_pc_codes())
            qs = qs.filter(Q(previous_pc='') | Q(previous_pc__regex=r'^PC[0-9]{5}$')).exclude(previous_pc__in=administrative_pc_codes())
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(EventSerializer(page, many=True).data)

    @action(detail=False, methods=['get'], url_path='capabilities')
    def capabilities(self, request):
        role = require_role(request)
        enabled = not settings.PAYMENT_ORDER_CENTRAL_WRITE_ENABLED
        return Response({'create': enabled and role in CREATE_ROLES, 'approve': enabled and role in APPROVAL_ROLES,
                         'reject': enabled and role in APPROVAL_ROLES, 'delete': enabled and role == ADMIN,
                         'edit_approved': enabled and role == BOARD, 'administrative_pcs': role in ADMIN_PC_ROLES})


LEGACY_FIELDS = ('CODCONTA', 'TIPO', 'pc', 'lancamentoTipo', 'AUT', 'statusD',
                 'cancelada', 'opDescartada', 'ocultarRegistro', 'dataDeEmissao',
                 'VENCIMENTO', 'PAGAMENTO', 'VALORD', 'VALOR QUITADO', 'centronome',
                 'LANÇAMENTO', 'ordemDeCompraNumero', 'fornecedorID', 'favorecidoID', 'pagadorID')


class LegacyOrdersView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        role = require_role(request)
        try:
            after = request.query_params.get('after_id')
            after = int(after) if after is not None else None
            limit = int(request.query_params.get('limit', 100))
            if not 1 <= limit <= 200 or (after is not None and not 0 <= after <= 2147483647):
                raise ValueError
        except ValueError:
            raise ValidationError('Cursor ou limite inválido.')
        try:
            page = LegacyBridgeClient().list_payment_orders(after_id=after, limit=limit)
            rows = page['items']
            cursor = page['next_after_id']
            if not isinstance(rows, list) or len(rows) > limit or (cursor is not None and (type(cursor) is not int or not (after or 0) < cursor <= 2147483647)):
                raise ValueError
            result = []
            last = after if after is not None else -1
            for row in rows:
                if not isinstance(row, dict) or type(row.get('CODCONTA')) is not int or row['CODCONTA'] <= last or (cursor is not None and row['CODCONTA'] > cursor):
                    raise ValueError
                last = row['CODCONTA']
                if str(row.get('TIPO') or '').strip().upper() != 'D':
                    raise ValueError
                kind = str(row.get('lancamentoTipo') or '').strip().upper()
                if can_see(role, row.get('pc'), kind):
                    result.append({**{key: row.get(key) for key in LEGACY_FIELDS}, 'origin': 'LEGACY', 'read_only': True})
        except (LegacyBridgeHttpError, KeyError, TypeError, ValueError):
            return Response({'detail': 'Base de pagamentos legada indisponível.'}, status=503)
        return Response({'items': result, 'next_after_id': cursor, 'read_only': True})


CATALOGS = {
    'beneficiaries': (Beneficiary, ('id', 'name', 'document', 'legacy_id')),
    'banks': (Bank, ('id', 'name', 'code', 'legacy_id')),
    'bank-accounts': (BankAccount, ('id', 'name', 'beneficiary_id', 'bank_id', 'bank_label', 'branch', 'account_number', 'account_digit', 'account_type', 'operation', 'pix_type', 'pix_key')),
    'payers': (Payer, ('id', 'name', 'legacy_id')),
    'cost-centers': (CostCenter, ('id', 'name', 'category', 'code', 'legacy_id')),
    'cost-center-items': (CostCenterItem, ('id', 'name', 'cost_center_id', 'legacy_id')),
    'suppliers': (Supplier, ('id', 'name', 'document')),
    'pcs': (Proposal, ('id', 'code', 'work_name')),
    'purchase-orders': (PurchaseOrder, ('id', 'code', 'proposal__code', 'supplier_id')),
}


class CatalogView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, resource):
        role = require_role(request)
        if resource not in CATALOGS:
            from rest_framework.exceptions import NotFound
            raise NotFound()
        model, fields = CATALOGS[resource]
        qs = model.objects.all()
        if resource == 'suppliers':
            qs = qs.filter(active=True)
        elif resource not in ('pcs', 'purchase-orders'):
            qs = qs.filter(is_active=True)
        if resource == 'beneficiaries' and (supplier := request.query_params.get('supplier')):
            if not supplier.isdigit():
                raise ValidationError('Fornecedor inválido.')
            qs = qs.filter(suppliers__pk=supplier)
        if resource == 'bank-accounts':
            beneficiary = request.query_params.get('beneficiary')
            if not beneficiary or not beneficiary.isdigit():
                raise ValidationError('Informe o favorecido.')
            qs = qs.filter(beneficiary_id=beneficiary, beneficiary__is_active=True)
        if resource == 'cost-center-items':
            center = request.query_params.get('cost_center')
            if not center or not center.isdigit():
                raise ValidationError('Informe o centro de custo.')
            qs = qs.filter(cost_center_id=center, cost_center__is_active=True)
        if role not in ADMIN_PC_ROLES:
            if resource == 'pcs': qs = qs.filter(code__regex=r'^PC[0-9]{5}$').exclude(code__in=administrative_pc_codes())
            if resource == 'purchase-orders': qs = qs.filter(proposal__code__regex=r'^PC[0-9]{5}$').exclude(proposal__code__in=administrative_pc_codes())
        if resource == 'purchase-orders' and (pc := request.query_params.get('pc')):
            qs = qs.filter(proposal__code__iexact=normalize_pc(pc))
        field = 'code' if resource in ('pcs', 'purchase-orders') else 'name'
        if search := request.query_params.get('search', '').strip():
            qs = qs.filter(**{f'{field}__icontains': search})
        paginator = Pagination()
        records = qs.order_by(field, 'id').values(*fields)
        if resource == 'purchase-orders':
            records = [{**row, 'origin': 'HUB'} for row in records]
            # Legacy lookups are scoped to the selected PC; do not fetch the
            # full Access OC history when a form has not selected a PC yet.
            pc = normalize_pc(request.query_params.get('pc'))
            if len(pc) > 20:
                raise ValidationError('PC inválido.')
            if pc and can_see(role, pc, 'COMUM'):
                query = request.query_params.get('search', '').strip().casefold()
                legacy = list_legacy_purchase_orders(pc)
                records.extend(row for row in legacy if query in row['code'].casefold())
            records.sort(key=lambda row: (row['code'], row['origin'], row.get('id') or row.get('legacy_id') or 0))
        if resource == 'pcs' and role in ADMIN_PC_ROLES:
            records = list(records)
            existing = {normalize_pc(row['code']) for row in records}
            query = request.query_params.get('search', '').strip().upper()
            records.extend({'id': None, 'code': code, 'work_name': 'PC administrativo'}
                           for code in administrative_pc_codes() - existing if query in code)
            records.sort(key=lambda row: row['code'])
        page = paginator.paginate_queryset(records, request, view=self)
        return paginator.get_paginated_response(page)
