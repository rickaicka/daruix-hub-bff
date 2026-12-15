from rest_framework import serializers
from rest_framework.exceptions import APIException, NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from integrations.legacy_bridge.client import LegacyBridgeClient, LegacyBridgeHttpError
from .contract import validate_page


class LegacyFiscalUnavailable(APIException):
    status_code = 503
    default_detail = 'Rastreamento fiscal legado indisponível.'
    default_code = 'legacy_fiscal_unavailable'


class FiscalQuery(serializers.Serializer):
    pc = serializers.CharField(max_length=20, trim_whitespace=True)
    oc_code = serializers.IntegerField(min_value=1, max_value=2147483647)
    after_id = serializers.IntegerField(required=False, min_value=0, max_value=2147483647)
    limit = serializers.IntegerField(min_value=1, max_value=200, default=100)

    def validate_pc(self, value):
        return value.upper()


class LegacyFiscalInvoicesView(APIView):
    # Deliberately independent of OP group policies: all authenticated users
    # may consult fiscal records. No write access is introduced here.
    permission_classes = [IsAuthenticated]
    http_method_names = ['get', 'head', 'options']

    def get(self, request):
        query = FiscalQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        args = dict(query.validated_data)
        args.setdefault('after_id', None)
        try:
            payload = LegacyBridgeClient().list_fiscal_invoices(**args)
            result = validate_page(payload, **args)
        except LegacyBridgeHttpError as exc:
            if exc.status_code == 404:
                raise NotFound('OC não localizada no PC informado.') from None
            raise LegacyFiscalUnavailable() from None
        except (ValueError, TypeError, KeyError):
            raise LegacyFiscalUnavailable() from None
        return Response(result)
