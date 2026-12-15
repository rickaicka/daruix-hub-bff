"""Validate the read-only Bridge contract; never infer payment eligibility."""
from decimal import Decimal, InvalidOperation

OC_FIELDS = ('codigo', 'pc', 'fornec', 'fornecedorID', 'vconf', 'aut', 'cancel',
             'pgCli', 'pgDaruix', 'pgOpcional', 'quitado', 'encerrado')
NF_FIELDS = ('CODIGO', 'codreq', 'pc', 'numnf', 'fornecnf', 'doc', 'emissao', 'vr',
             'valor', 'nfTipoLancamento', 'nfNatureza', 'nfSituacao', 'notaFiscalOrigemID',
             'nfValorBruto', 'issRegraID', 'nfAliquotaCalculada', 'nfValorCalculado',
             'boleto', 'notaf', 'notacancelada', 'ISS', 'INSS', 'status', 'autpg',
             'dataPagamentoReal', 'valorQuitado', 'usadaNaOP', 'solicitacaoDePagamentoID')
MONEY_FIELDS = {'vconf', 'valor', 'nfValorBruto', 'nfValorCalculado', 'valorQuitado'}
BOOL_FIELDS = {'aut', 'cancel', 'pgCli', 'pgDaruix', 'pgOpcional', 'quitado', 'encerrado',
               'boleto', 'notaf', 'notacancelada', 'ISS', 'INSS', 'autpg'}
INT_FIELDS = {'codigo', 'CODIGO', 'codreq', 'fornecedorID', 'nfTipoLancamento', 'nfNatureza',
              'nfSituacao', 'notaFiscalOrigemID', 'issRegraID', 'usadaNaOP', 'solicitacaoDePagamentoID'}


def _project(row, fields):
    if not isinstance(row, dict) or not set(fields).issubset(row):
        raise ValueError('Incomplete fiscal record')
    result = {name: row[name] for name in fields}
    for name, value in result.items():
        if value is None:
            continue
        if name in MONEY_FIELDS:
            if not isinstance(value, str):
                raise ValueError('Invalid monetary value')
            try:
                if not Decimal(value).is_finite():
                    raise ValueError('Invalid monetary value')
            except InvalidOperation as exc:
                raise ValueError('Invalid monetary value') from exc
        elif name in INT_FIELDS:
            if type(value) is not int:
                raise ValueError('Invalid integer')
        elif name in BOOL_FIELDS:
            if type(value) is not bool:
                raise ValueError('Invalid boolean')
        elif name == 'nfAliquotaCalculada':
            from math import isfinite
            if type(value) not in (int, float) or not isfinite(value):
                raise ValueError('Invalid tax rate')
        elif not isinstance(value, str):
            raise ValueError('Invalid text value')
    return result


def validate_page(payload, *, pc, oc_code, after_id, limit):
    if not isinstance(payload, dict) or payload.get('read_only') is not True:
        raise ValueError('Invalid fiscal response')
    order = _project(payload.get('purchase_order'), OC_FIELDS)
    if order['codigo'] != oc_code or order['pc'] != pc:
        raise ValueError('Unexpected purchase order')
    rows = payload.get('items')
    count = payload.get('count')
    if (not isinstance(rows, list) or type(count) is not int or count < len(rows)
            or len(rows) > limit or type(payload.get('limit')) is not int
            or payload['limit'] != limit or 'next_after_id' not in payload):
        raise ValueError('Invalid pagination')
    items = []
    last = after_id or 0
    for row in rows:
        item = _project(row, NF_FIELDS)
        identifier = item['CODIGO']
        if (item['codreq'] != oc_code or item['pc'] != pc
                or type(identifier) is not int or not last < identifier <= 2147483647):
            raise ValueError('Invalid fiscal reference or ordering')
        last = identifier
        items.append(item)
    cursor = payload['next_after_id']
    if cursor is not None and (type(cursor) is not int or not items
                               or cursor != last or len(items) != limit or count <= len(items)):
        raise ValueError('Invalid fiscal cursor')
    return {'purchase_order': order, 'items': items, 'count': count,
            'limit': limit, 'next_after_id': cursor, 'read_only': True}
