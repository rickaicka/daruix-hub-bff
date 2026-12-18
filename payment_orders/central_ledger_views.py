"""Protected preview of the new ledger; never enables central writes."""
from django.conf import settings
from django.db import DatabaseError
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .central_ledger_read import MAX_ID, get_central_order, list_central_orders
from .views import require_role


class CentralOrderQuery(serializers.Serializer):
    after_id = serializers.IntegerField(default=0, min_value=0, max_value=MAX_ID)
    limit = serializers.IntegerField(default=100, min_value=1, max_value=200)
    pc = serializers.CharField(required=False, allow_blank=True, max_length=50)
    kind = serializers.CharField(required=False, allow_blank=True, max_length=255)
    status = serializers.CharField(required=False, allow_blank=True, max_length=50)
    search = serializers.CharField(required=False, allow_blank=True, max_length=100)


class CentralOrdersBase(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ['get', 'head', 'options']

    def get(self, request, *args, **kwargs):
        role = require_role(request)
        if not settings.PAYMENT_ORDER_CENTRAL_READ_ENABLED:
            return Response({'detail': 'Consulta central ainda não habilitada.', 'read_only': True}, status=503)
        try:
            return self.read(request, role, **kwargs)
        except DatabaseError:
            # Never fall back to Access/mirror or leak database error values.
            return Response({'detail': 'Consulta central indisponível.', 'read_only': True}, status=503)
        except PermissionError:
            raise PermissionDenied('Acesso não autorizado às solicitações de pagamento.') from None


class CentralOrdersView(CentralOrdersBase):
    def read(self, request, role):
        query = CentralOrderQuery(data=request.query_params)
        if any(key not in query.fields and key != 'format' for key in request.query_params):
            raise ValidationError('Filtro de consulta central inválido.')
        if any(len(request.query_params.getlist(key)) != 1 for key in request.query_params):
            raise ValidationError('Filtro duplicado.')
        query.is_valid(raise_exception=True)
        return Response(list_central_orders(role, **query.validated_data))


class CentralOrderDetailView(CentralOrdersBase):
    def read(self, request, role, codconta):
        row = get_central_order(role, codconta)
        if row is None:
            raise NotFound('Ordem de pagamento não localizada.')
        return Response(row)
