"""Standalone purchase orders using the same model, sequence and PDF as quotations."""
from decimal import Decimal
from django.db import transaction
from django.db.models import F, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from accounts.services.permission_service import user_has_permission
from budgeting.models import Supply, ServiceComposition, UnitMeasure
from commercial.models import Proposal
from .models import LaborContract, PurchaseOrder, PurchaseOrderDocument, Supplier
from .order_numbering import allocate_order_codes
from .order_pdf import order_context, proposal_addresses, render
from .services import can_manage
from .order_calculation import RATE_FIELDS, line_amounts, order_amounts
from .catalog_ordering import catalog_sort_key
from .order_changes import OrderChangeActions, changes_data, can_request, can_approve, OPEN
from django.db.models import Exists, OuterRef, Subquery
from .models import PurchaseOrderChange


class OrderPermission(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        has = lambda code: (user.is_authenticated and user.is_active and
                            (user.is_superuser or (user.group_id and user.group.is_active)) and
                            user_has_permission(user, code))
        if view.action == 'create':
            return has('purchase_order.view') and has('purchase_order.create') and user.user_type == 'COLABORADOR'
        if view.action == 'delivery':
            return can_manage(user)
        if view.action == 'pdf':
            return has('purchase_order.view') or can_manage(user)
        if view.action == 'order_options':
            return has('purchase_order.view') and can_request(user)
        return has('purchase_order.view')


class NumberingConflict(APIException):
    status_code = 409


class ManualLine(serializers.Serializer):
    description = serializers.CharField(max_length=500)
    unit = serializers.CharField(max_length=30)
    quantity = serializers.DecimalField(max_digits=16, decimal_places=6, min_value=Decimal('0.000001'))
    unit_price = serializers.DecimalField(max_digits=18, decimal_places=6, min_value=Decimal('0'))
    icms_rate = serializers.DecimalField(max_digits=7, decimal_places=4, min_value=0, max_value=100, required=False, allow_null=True)
    ipi_rate = serializers.DecimalField(max_digits=7, decimal_places=4, min_value=0, max_value=100, required=False, allow_null=True)
    period = serializers.IntegerField(min_value=1, max_value=999999, required=False, allow_null=True, default=None)
    period_unit = serializers.CharField(max_length=30, allow_blank=True, default='')
    notes = serializers.CharField(max_length=2000, allow_blank=True, default='')
    brand = serializers.CharField(max_length=200, allow_blank=True, default='')
    catalog_kind = serializers.ChoiceField(choices=['supply', 'composition'], required=False, allow_null=True, default=None)
    catalog_id = serializers.IntegerField(min_value=1, required=False, allow_null=True, default=None)

    def validate(self, attrs):
        if bool(attrs['period']) != bool(attrs['period_unit']):
            raise ValidationError('Informe período e sua unidade juntos.')
        kind, pk = attrs['catalog_kind'], attrs['catalog_id']
        if bool(kind) != bool(pk):
            raise ValidationError('Referência de catálogo incompleta.')
        if kind:
            model = Supply if kind == 'supply' else ServiceComposition
            if not model.objects.filter(pk=pk, is_active=True).exists():
                raise ValidationError('Item de catálogo inexistente ou inativo.')
        return attrs


class AddressOverrides(serializers.Serializer):
    invoice = serializers.CharField(max_length=2000, allow_blank=True, default='')
    billing = serializers.CharField(max_length=2000, allow_blank=True, default='')
    delivery = serializers.CharField(max_length=2000, allow_blank=True, default='')


class ManualOrderWrite(serializers.Serializer):
    proposal = serializers.PrimaryKeyRelatedField(queryset=Proposal.objects.all())
    supplier = serializers.PrimaryKeyRelatedField(queryset=Supplier.objects.filter(active=True))
    labor_contract = serializers.PrimaryKeyRelatedField(queryset=LaborContract.objects.all(), allow_null=True, default=None)
    lines = ManualLine(many=True, allow_empty=False, max_length=500)
    promised_delivery_at = serializers.DateField(allow_null=True, default=None)
    due_date = serializers.DateField(allow_null=True, default=None)
    payment = serializers.CharField(max_length=1000, allow_blank=True, default='')
    delivery = serializers.CharField(max_length=1000, allow_blank=True, default='')
    delivery_time = serializers.CharField(max_length=100, allow_blank=True, default='')
    contact = serializers.CharField(max_length=200, allow_blank=True, required=False)
    phone = serializers.CharField(max_length=40, allow_blank=True, required=False)
    notes = serializers.CharField(max_length=5000, allow_blank=True, default='')
    cno = serializers.CharField(max_length=40, allow_blank=True, default='')
    warranty = serializers.CharField(max_length=500, allow_blank=True, default='')
    measurement = serializers.CharField(max_length=500, allow_blank=True, default='')
    addresses = AddressOverrides(required=False, default=dict)
    freight = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal(0), default=Decimal(0))
    discount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal(0), default=Decimal(0))
    other = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal(0), default=Decimal(0))
    ipi = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal(0), default=Decimal(0))
    icms = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal(0), default=Decimal(0))

    def validate(self, attrs):
        if any(any(k in line for k in RATE_FIELDS) for line in attrs["lines"]) and (attrs["icms"] or attrs["ipi"]):
            raise ValidationError("Não combine impostos por item com valores manuais no cabeçalho.")
        contract = attrs['labor_contract']
        if contract and contract.proposal_id != attrs['proposal'].pk:
            raise ValidationError({'labor_contract': 'Selecione um contrato deste PC.'})
        return attrs


def amounts(lines, terms):
    per_item = any(any(k in line for k in RATE_FIELDS) for line in lines)
    result = []
    for i, line in enumerate(lines, 1):
        calculated = line_amounts(line['quantity'], line['unit_price'], line['period'],
                                  line.get('icms_rate'), line.get('ipi_rate'))
        if not per_item:
            calculated = {'total': calculated['total']}
        result.append(dict(line, id=i, stage='', quote_notes='', quantity=str(line['quantity']),
                           unit_price=str(line['unit_price']), **calculated))
    try:
        totals, total = order_amounts(result, terms, per_item=per_item)
    except ValueError as exc:
        raise ValidationError({'discount': str(exc)}) from exc
    terms.update(totals)
    return result, total


def summary(order, detail=False):
    data = dict(id=order.pk, code=order.code, proposal=order.proposal_id, pc=order.proposal.code,
                work=order.proposal.work_name, origin=order.origin, supplier=order.supplier_id, revision=order.revision, change_status=getattr(order,'change_status',None),
                pdf_legacy_numbering=bool(getattr(order, 'pdf_legacy_numbering', False)),
                supplier_name=order.supplier_snapshot.get('name', order.supplier.name),
                quotation_map=order.quotation_map.code if order.quotation_map else None,
                labor_contract=order.labor_contract_id, labor_contract_number=order.labor_contract.number if order.labor_contract else None,
                created_at=order.created_at, promised_delivery_at=order.promised_delivery_at, delivered_at=order.delivered_at,
                status='DELIVERED' if order.delivered_at else 'GENERATED', total=str(order.total))
    if detail:
        if not hasattr(order, 'pdf_legacy_numbering'):
            data['pdf_legacy_numbering'] = PurchaseOrderDocument.objects.filter(order=order, legacy_revision_numbering=True).exists()
        data.update(lines=order.lines, terms=order.terms, supplier_snapshot=order.supplier_snapshot,
                    issuer=getattr(order.issuer, 'name', '') or getattr(order.issuer, 'username', ''))
    return data


class ManualOrderActions(OrderChangeActions):
    """Mixin for existing PurchaseOrderDeliveryView; URL and PDF stay unchanged."""
    def get_queryset(self):
        return PurchaseOrder.objects.select_related('proposal', 'supplier', 'labor_contract', 'quotation_map', 'issuer').annotate(pdf_legacy_numbering=Exists(PurchaseOrderDocument.objects.filter(order_id=OuterRef('pk'), legacy_revision_numbering=True)), change_status=Subquery(PurchaseOrderChange.objects.filter(order_id=OuterRef('pk'),status__in=OPEN).values('status')[:1])).order_by('-created_at', '-pk')

    def list(self, request):
        qs = self.get_queryset()
        p = request.query_params
        search = p.get('search', '').strip()[:200]
        if search:
            qs = qs.filter(Q(code__icontains=search) | Q(proposal__code__icontains=search) | Q(proposal__work_name__icontains=search) | Q(supplier__name__icontains=search) | Q(supplier_snapshot__name__icontains=search) | Q(labor_contract__number__icontains=search))
        for key, field in {'code':'code','pc':'proposal__code','work':'proposal__work_name','supplier_name':'supplier_snapshot__name','labor_contract_number':'labor_contract__number'}.items():
            if p.get(key):
                qs = qs.filter(**{field+'__icontains': p[key]})
        if p.get('change_status') == 'PENDING':
            qs = qs.filter(change_status__in=['PENDING','REVIEW'])
        elif p.get('change_status') in OPEN:
            qs = qs.filter(change_status=p['change_status'])
        if p.get('origin'):
            qs = qs.filter(origin=p['origin'])
        if p.get('status') in ('GENERATED','DELIVERED'):
            qs = qs.filter(delivered_at__isnull=p['status']=='GENERATED')
        for key, field in [('date_from','created_at__date__gte'),('date_to','created_at__date__lte'),('created_at','created_at__date'),('promised_delivery_at','promised_delivery_at')]:
            if p.get(key):
                qs = qs.filter(**{field: serializers.DateField().run_validation(p[key])})
        sort = {'code':'code','pc':'proposal__code','work':'proposal__work_name','supplier_name':'supplier__name','created_at':'created_at','total':'total','origin':'origin','promised_delivery_at':'promised_delivery_at'}.get(p.get('sort'))
        if sort:
            qs = qs.order_by(('-' if p.get('direction')=='desc' else '')+sort, '-pk')
        page = self.paginate_queryset(qs)
        response = self.get_paginated_response([summary(o) for o in page])
        response.data['can_approve_changes'] = can_approve(request.user)
        response.data['can_create'] = request.user.user_type == 'COLABORADOR' and user_has_permission(request.user, 'purchase_order.create')
        return response

    def retrieve(self, request, pk=None):
        order = self.get_object()
        return Response(dict(summary(order, True), **changes_data(order,request.user)))

    @action(detail=False, methods=['get'], url_path='options')
    def order_options(self, request):
        p = request.query_params
        search = p.get('search','').strip()[:200]
        kind = p.get('kind')
        if kind == 'pc':
            rows = Proposal.objects.filter(code__regex=r'^PC[0-9]{5}$').filter(Q(code__icontains=search)|Q(work_name__icontains=search)).order_by('code','pk')
            convert = lambda o: dict(id=o.pk, code=o.code, name=o.work_name, description=o.party.legal_name, addresses=proposal_addresses(o))
            rows = rows.select_related('party', 'work_address')
        elif kind == 'supplier':
            rows = Supplier.objects.filter(active=True).filter(Q(name__icontains=search)|Q(trade_name__icontains=search)|Q(document__icontains=search)|Q(contact__icontains=search)).order_by('name','pk')
            convert = lambda o: dict(id=o.pk, name=o.name, description=o.document, contact=o.contact, phone=o.phone, payment=o.payment_terms, delivery=o.delivery_terms)
        elif kind == 'contract':
            if not p.get('proposal','').isdigit():
                raise ValidationError({'proposal':'Selecione o PC.'})
            rows = LaborContract.objects.filter(proposal_id=p['proposal']).filter(Q(number__icontains=search)|Q(service__icontains=search)|Q(supplier__name__icontains=search)).select_related('supplier').order_by('number','pk')
            convert = lambda o: dict(id=o.pk, code=o.number, name=o.supplier.name, description=o.service)
        elif kind == 'catalog':
            # Ordenar a lista combinada ANTES de paginar. A identidade inclui o tipo.
            supplies = Supply.objects.filter(is_active=True).filter(
                Q(description__icontains=search) | Q(full_description__icontains=search))
            compositions = ServiceComposition.objects.filter(is_active=True, versions__isnull=False).filter(
                Q(name__icontains=search) | Q(code__icontains=search)).order_by().distinct()
            # Carregar somente os identificadores e nomes dos resultados, não os objetos completos.
            entries = [(name, 'supply', pk) for pk, name in supplies.order_by().values_list('pk', 'description')]
            entries.extend((name, 'composition', pk) for pk, name in compositions.values_list('pk', 'name'))
            entries.sort(key=catalog_sort_key)
            page = self.paginate_queryset(entries)
            supply_ids = [pk for _, entry_kind, pk in page if entry_kind == 'supply']
            composition_ids = [pk for _, entry_kind, pk in page if entry_kind == 'composition']
            supply_rows = Supply.objects.select_related('unit_measure').in_bulk(supply_ids)
            # Unidade da versão mais recente, igual à pesquisa individual existente.
            from budgeting.models import ServiceCompositionVersion
            from django.db.models import Exists, OuterRef, Subquery
            latest_unit = ServiceCompositionVersion.objects.filter(composition_id=OuterRef('pk')).order_by('-number').values('unit')[:1]
            composition_units = dict(ServiceComposition.objects.filter(pk__in=composition_ids).annotate(catalog_unit=Subquery(latest_unit)).values_list('pk', 'catalog_unit'))
            results = []
            for name, entry_kind, pk in page:
                if entry_kind == 'supply':
                    supply = supply_rows.get(pk)
                    if supply is None:
                        continue
                    unit = supply.unit_measure.sigla if supply.unit_measure else supply.unit
                else:
                    if pk not in composition_units:
                        continue
                    unit = composition_units[pk] or ''
                results.append(dict(id=pk, name=name, unit=unit, kind=entry_kind))
            return self.get_paginated_response(results)
        elif kind == 'supply':
            rows = Supply.objects.filter(is_active=True).filter(Q(description__icontains=search)|Q(full_description__icontains=search)).select_related('unit_measure').order_by('description','pk')
            convert = lambda o: dict(id=o.pk, name=o.description, unit=o.unit_measure.sigla if o.unit_measure else o.unit)
        elif kind == 'composition':
            rows = ServiceComposition.objects.filter(is_active=True,versions__isnull=False).filter(Q(name__icontains=search)|Q(code__icontains=search)).distinct().order_by('name','pk')
            convert = lambda o: dict(id=o.pk,name=o.name,unit=o.latest_version.unit)
        elif kind == 'unit':
            rows = UnitMeasure.objects.filter(ativo=True).filter(Q(nome__icontains=search)|Q(sigla__icontains=search)).order_by('sigla','pk')
            convert = lambda o: dict(id=o.pk, name=o.sigla, description=o.nome)
        else:
            raise ValidationError({'kind':'Tipo de pesquisa inválido.'})
        return self.get_paginated_response([convert(o) for o in self.paginate_queryset(rows)])

    @transaction.atomic
    def create(self, request):
        form = ManualOrderWrite(data=request.data)
        form.is_valid(raise_exception=True)
        data = dict(form.validated_data)
        proposal, supplier, contract = (data.pop(k) for k in ('proposal','supplier','labor_contract'))
        if contract:
            contract = LaborContract.objects.select_for_update().filter(pk=contract.pk, proposal_id=proposal.pk).first()
            if contract is None:
                raise ValidationError({'labor_contract':'O contrato mudou de PC.'})
        try:
            code, = allocate_order_codes(proposal.pk)
        except ValueError as exc:
            raise NumberingConflict(str(exc)) from exc
        supplier = Supplier.objects.get(pk=supplier.pk)
        if not supplier.active:
            raise ValidationError({'supplier':'Fornecedor inativo.'})
        snapshot = {k:getattr(supplier,k) for k in ('id','name','document','contact','phone','email','fax','address','trade_name')}
        for key in ('contact','phone'):
            if key in data:
                snapshot[key] = data.pop(key)
        lines, total = amounts(data.pop('lines'), data)
        promised = data.pop('promised_delivery_at')
        if promised is None:
            from .delivery_deadlines import parse_delivery_terms, expected_delivery_date
            deadline = parse_delivery_terms(data['delivery'])
            if deadline:
                promised = expected_delivery_date(timezone.localdate(), *deadline)
        data['addresses'] = {k: data['addresses'].get(k) or v for k,v in proposal_addresses(proposal).items()}
        terms = {k: str(v) if isinstance(v,Decimal) else v for k,v in data.items()}
        terms['due_date'] = data['due_date'].isoformat() if data['due_date'] else None
        order = PurchaseOrder.objects.create(code=code, origin=PurchaseOrder.Origin.MANUAL, proposal=proposal,
            issuer=request.user, supplier=supplier, supplier_snapshot=snapshot, labor_contract=contract,
            lines=lines, terms=terms, total=total, promised_delivery_at=promised)
        if contract:
            LaborContract.objects.filter(pk=contract.pk).update(version=F('version')+1)
        PurchaseOrderDocument.objects.create(order=order,content=render(order_context(order)))
        return Response(summary(order,True),status=201)
