from rest_framework import serializers
from rest_framework.exceptions import APIException, NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from integrations.legacy_bridge.client import LegacyBridgeClient, LegacyBridgeHttpError
from .extensions_contract import validate_historical, validate_rates
from .views import FiscalQuery, LegacyFiscalUnavailable


class HistoricalConflict(APIException):
    status_code = 409
    default_detail = 'Código de OC associado a referências divergentes no legado.'


def fetch_extension(path, query, validator, **args):
    try:
        payload = LegacyBridgeClient()._request('GET', path, query=query)
        return validator(payload, **args)
    except LegacyBridgeHttpError as exc:
        if exc.status_code == 404:
            raise NotFound('Referência fiscal não localizada.') from None
        if exc.status_code == 409:
            raise HistoricalConflict() from None
        raise LegacyFiscalUnavailable() from None
    except (ValueError, TypeError, KeyError, ArithmeticError):
        raise LegacyFiscalUnavailable() from None


def configured_rates(pc, reference_date):
    return fetch_extension('/v1/fiscal-invoices/tax-rates/',
                           {'pc': pc, 'reference_date': reference_date.isoformat()},
                           validate_rates, pc=pc, reference_date=reference_date)


class TaxQuery(serializers.Serializer):
    pc = serializers.CharField(max_length=20)
    reference_date = serializers.DateField()

    def validate_pc(self, value):
        return value.upper()


class HistoricalFiscalInvoicesView(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ['get', 'head', 'options']

    def get(self, request):
        query = FiscalQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        args = dict(query.validated_data)
        args.setdefault('after_id', None)
        return Response(fetch_extension('/v1/fiscal-invoices/historical/', args,
                                        validate_historical, **args))


class FiscalTaxRatesView(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ['get', 'head', 'options']

    def get(self, request):
        query = TaxQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        return Response(configured_rates(**query.validated_data))
