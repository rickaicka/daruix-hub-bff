"""Opt-in endpoint for the first central manual OP creation pilot."""
from django.db import DatabaseError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .central_ledger_write import CentralCreateInput, CentralUnavailable, create_central_order, require_central_enabled
from .policy import CREATE_ROLES
from .views import require_role


class CentralOrderCreateView(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ['post', 'options']

    def post(self, request):
        require_role(request, CREATE_ROLES)
        require_central_enabled()
        serializer = CentralCreateInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            order, replayed = create_central_order(serializer.validated_data, request.user)
        except DatabaseError:
            # Atomic rollback; never echo DB errors or try another source.
            raise CentralUnavailable() from None
        return Response({'codconta': order['source_id'], 'replayed': replayed, 'order': order},
                        status=200 if replayed else 201)
