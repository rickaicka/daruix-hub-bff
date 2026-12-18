from django.db import connection, transaction
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .consolidation import LOCK_KEY
from .models import ConsolidatedPaymentOrder, PaymentConsolidationRun
from .policy import ADMIN, ADMIN_PC_ROLES, administrative_pc_codes, normalize_pc
from .views import Pagination, require_role


class ConsolidatedOrdersView(APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def get(self, request):
        role = require_role(request)
        origin = request.query_params.get('origin', '').strip().upper()
        pc = normalize_pc(request.query_params.get('pc'))
        if origin and origin not in ('LEGACY', 'HUB'):
            raise ValidationError('Origem inválida.')
        if len(pc) > 255:
            raise ValidationError('PC inválido.')
        # Keep metadata, count and page consistent during mirror publication.
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock_shared(%s)', [LOCK_KEY])
        run = PaymentConsolidationRun.objects.order_by('-id').first()
        if run is None:
            return Response({'detail': 'Consolidação ainda não executada.', 'read_only': True}, status=503)
        qs = ConsolidatedPaymentOrder.objects.filter(run=run)
        if role != ADMIN:
            qs = qs.filter(kind__in=('COMUM', 'RH'))
        if role not in ADMIN_PC_ROLES:
            qs = qs.filter(pc__regex=r'^PC[0-9]{5}$').exclude(pc__in=administrative_pc_codes())
        if origin:
            qs = qs.filter(origin=origin)
        if pc:
            qs = qs.filter(pc=pc)
        paginator = Pagination()
        page = paginator.paginate_queryset(qs.order_by('origin', 'source_id'), request, view=self)
        response = paginator.get_paginated_response([
            {'origin': row.origin, 'source_id': row.source_id, 'pc': row.pc, 'kind': row.kind,
             'read_only': True, 'data': row.payload} for row in page])
        response.data.update({'reference_date': run.reference_date.isoformat(),
                              'consolidated_at': run.finished_at.isoformat(), 'read_only': True})
        return response
