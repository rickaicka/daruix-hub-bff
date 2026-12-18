from django.db.models import Q
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .crud_serializers import StrictSerializer, InvoiceSerializer
from .extensions_views import fetch_extension
from .models import FiscalInvoice
from .search_contract import normalized, validate_search

MAX_ACCESS_ID = 2147483647
MAX_HUB_ID = 9223372036854775807


class SearchQuery(StrictSerializer):
    origin = serializers.ChoiceField(choices=['HUB', 'LEGACY'], default='HUB')
    pc = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    oc_code = serializers.CharField(max_length=40, required=False, allow_blank=True, default='')
    invoice_number = serializers.CharField(max_length=255, required=False, allow_blank=True, default='')
    supplier = serializers.CharField(max_length=255, required=False, allow_blank=True, default='')
    amount = serializers.DecimalField(max_digits=36, decimal_places=4, required=False)
    kind = serializers.IntegerField(min_value=0, max_value=5, required=False)
    situation = serializers.IntegerField(min_value=0, max_value=1, required=False)
    after_id = serializers.IntegerField(min_value=0, max_value=MAX_HUB_ID, default=0)
    limit = serializers.IntegerField(min_value=1, max_value=100, default=50)
    deleted = serializers.BooleanField(default=False)

    def validate_pc(self, value):
        return normalized(value)

    def validate(self, attrs):
        if attrs['origin'] == 'LEGACY':
            if attrs['deleted'] or attrs['after_id'] > MAX_ACCESS_ID:
                raise serializers.ValidationError('Filtro ou cursor incompatível com o legado.')
            code = attrs['oc_code']
            if code and (not code.isascii() or not code.isdecimal() or not 0 < int(code) <= MAX_ACCESS_ID):
                raise serializers.ValidationError({'oc_code': 'Informe o código numérico da OC legada.'})
        return attrs


def hub_search(*, pc, oc_code, invoice_number, supplier, amount=None, kind=None,
               situation=None, after_id, limit, deleted):
    rows = FiscalInvoice.objects.filter(id__gt=after_id, deleted_at__isnull=not deleted)
    if pc:
        rows = rows.filter(pc__iexact=pc)
    if oc_code:
        criterion = Q(purchase_order__code__iexact=oc_code)
        if oc_code.isascii() and oc_code.isdecimal() and 0 < int(oc_code) <= MAX_ACCESS_ID:
            criterion |= Q(legacy_oc_code=int(oc_code))
        rows = rows.filter(criterion)
    if invoice_number:
        rows = rows.filter(invoice_number__icontains=invoice_number)
    if supplier:
        rows = rows.filter(supplier_name__icontains=supplier)
    if amount is not None:
        rows = rows.filter(amount=amount)
    if kind is not None:
        rows = rows.filter(kind=kind)
    if situation is not None:
        rows = rows.filter(status=situation)
    page = list(rows.select_related('purchase_order').order_by('id')[:limit + 1])
    items = []
    for row in page[:limit]:
        item = dict(InvoiceSerializer(row).data)
        item['oc_code'] = row.purchase_order.code if row.purchase_order_id else str(row.legacy_oc_code)
        items.append(item)
    return {'items': items, 'limit': limit, 'next_after_id': page[limit - 1].pk if len(page) > limit else None,
            'read_only': True, 'oc_verified': False}


class FiscalSearchView(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ['get', 'head', 'options']

    def get(self, request):
        serializer = SearchQuery(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        args = dict(serializer.validated_data)
        origin = args.pop('origin')
        if origin == 'HUB':
            result = hub_search(**args)
        else:
            args.pop('deleted')
            args['oc_code'] = int(args['oc_code']) if args['oc_code'] else None
            # Decimal is passed as a string to preserve precision over HTTP.
            query = {**args, 'amount': str(args['amount'])} if 'amount' in args else args
            result = fetch_extension('/v1/fiscal-invoices/search/', query, validate_search, **args)
        return Response(dict(result, origin=origin))
