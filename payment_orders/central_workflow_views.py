"""Workflow endpoint contracts, separately gated from central consultation."""
from django.db import DatabaseError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .central_ledger_workflow import DecisionInput, EditInput, decide, edit, workflow
from .central_ledger_write import CentralUnavailable, require_central_enabled
from .policy import APPROVAL_ROLES
from .views import require_role


class CentralWorkflowView(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ['get', 'patch', 'head', 'options']

    def get(self, request, codconta):
        require_role(request)
        try:
            return Response(workflow(codconta, request.user))
        except DatabaseError:
            raise CentralUnavailable('Consulta do fluxo central indisponível.') from None

    def patch(self, request, codconta):
        require_role(request)
        require_central_enabled()
        serializer = EditInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            return Response(edit(codconta, serializer.validated_data, request.user))
        except DatabaseError:
            raise CentralUnavailable('Edição central indisponível.') from None


class CentralDecisionView(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ['post', 'options']
    approve = False

    def post(self, request, codconta):
        require_role(request, APPROVAL_ROLES)
        require_central_enabled()
        serializer = DecisionInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            return Response(decide(codconta, serializer.validated_data, request.user, approve=self.approve))
        except DatabaseError:
            raise CentralUnavailable('Decisão central indisponível.') from None


class CentralSettlementView(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ['post', 'options']

    def post(self, request, codconta):
        from .central_ledger_settlement import SettlementInput, settle
        require_role(request)
        require_central_enabled()
        serializer = SettlementInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            result = settle(codconta, serializer.validated_data, request.user)
            return Response(result, status=200 if result['replayed'] else 201)
        except DatabaseError:
            raise CentralUnavailable('Baixa central indisponível.') from None
