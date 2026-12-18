from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import BasePermission, IsAuthenticated, SAFE_METHODS
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet

from . import services
from .crud_serializers import (CreateEntrySerializer, EventSerializer, InvoiceSerializer,
                               ReasonSerializer, RetentionSerializer, ScopeSerializer,
                               UpdateEntrySerializer)
from .models import FiscalInvoice


class FiscalListQuery(ScopeSerializer):
    deleted = serializers.BooleanField(default=False)
    page = serializers.IntegerField(min_value=1, required=False)
    page_size = serializers.IntegerField(min_value=1, max_value=100, required=False)


class Pagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = 'page_size'
    max_page_size = 100


class FiscalWritePermission(BasePermission):
    # No group restrictions. Preserve existing authenticated read access.
    # Do not let temporary/external auction accounts mutate company records.
    message = 'Alterações fiscais são restritas a colaboradores autenticados.'

    def has_permission(self, request, view):
        return request.method in SAFE_METHODS or (
            getattr(request.user, 'is_active', False)
            and getattr(request.user, 'user_type', '') == 'COLABORADOR'
        )


class FiscalInvoiceViewSet(GenericViewSet):
    permission_classes = [IsAuthenticated, FiscalWritePermission]
    serializer_class = InvoiceSerializer
    pagination_class = Pagination
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']
    queryset = FiscalInvoice.objects.all()
    lookup_value_regex = '[0-9]+'

    def list(self, request):
        query = FiscalListQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        scope = dict(query.validated_data)
        deleted = scope.pop('deleted')
        scope.pop('page', None)
        scope.pop('page_size', None)
        rows = services.scoped(scope).filter(deleted_at__isnull=not deleted)
        page = self.paginate_queryset(rows)
        return self.get_paginated_response(InvoiceSerializer(page, many=True).data)

    def retrieve(self, request, pk=None):
        return Response(InvoiceSerializer(self.get_object()).data)

    def create(self, request):
        serializer = CreateEntrySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = services.create_entry(serializer.validated_data, request.user)
        return Response(InvoiceSerializer(item).data, status=status.HTTP_201_CREATED)

    def partial_update(self, request, pk=None):
        serializer = UpdateEntrySerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        item = services.update_entry(pk, serializer.validated_data, request.user)
        return Response(InvoiceSerializer(item).data)

    def destroy(self, request, pk=None):
        reason = self._reason(request)
        services.delete_entry(pk, request.user, reason)
        return Response(status=status.HTTP_204_NO_CONTENT)

    def _reason(self, request):
        serializer = ReasonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return serializer.validated_data.get('reason', '')

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        return Response(InvoiceSerializer(services.set_cancelled(pk, True, request.user, self._reason(request))).data)

    @action(detail=True, methods=['post'])
    def reactivate(self, request, pk=None):
        return Response(InvoiceSerializer(services.set_cancelled(pk, False, request.user, self._reason(request))).data)

    @action(detail=True, methods=['post'])
    def restore(self, request, pk=None):
        return Response(InvoiceSerializer(services.restore_entry(pk, request.user, self._reason(request))).data)

    @action(detail=True, methods=['post'])
    def retentions(self, request, pk=None):
        serializer = RetentionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = services.create_retention(pk, serializer.validated_data, request.user)
        return Response(InvoiceSerializer(item).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'])
    def history(self, request, pk=None):
        item = self.get_object()
        page = self.paginate_queryset(item.events.all())
        return self.get_paginated_response(EventSerializer(page, many=True).data)

    @action(detail=False, methods=['get'])
    def summary(self, request):
        query = ScopeSerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        return Response(services.fiscal_summary(query.validated_data))
