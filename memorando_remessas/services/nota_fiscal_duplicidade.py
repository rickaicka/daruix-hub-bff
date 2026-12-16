"""Regra global de NF: número + identidade do emitente, independente do PC."""
import re
import unicodedata

from django.db import connection
from django.db.models import F
from rest_framework.exceptions import ValidationError

from memorando_remessas.models.nota_fiscal import ShipmentMemoInvoice
from memorando_remessas.services.documento_emitente import normalizar_documento, documento_valido


def normalizar_numero(value):
    value = re.sub(r'[.\s-]', '', str(value or '')).upper()
    return (value.lstrip('0') or '0') if value.isdigit() else value


def normalizar_nome(value):
    value = unicodedata.normalize('NFKD', str(value or '').casefold())
    return ''.join(c for c in value if c.isalnum())


def identidade(item):
    doc = normalizar_documento(item.get('issuer_document'))
    if not documento_valido(doc):
        doc = ''
    return normalizar_numero(item.get('number')), doc, normalizar_nome(item.get('issuer_name'))


def mesma_nota(a, b):
    n1, d1, s1 = a
    n2, d2, s2 = b
    if not n1 or n1 != n2:
        return False
    if d1 and d2:
        return d1 == d2
    return bool(s1 and s1 == s2)


def bloquear_concorrencia_notas():
    # Todas as gravações e o envio usam o mesmo lock transacional no PostgreSQL.
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock(%s)', [742180531])


def localizar_duplicidade(items, memo=None, *, require_identity=True):
    identities = []
    for item in items:
        key = identidade(item)
        if not key[0] or not (key[1] or key[2]):
            if require_identity:
                raise ValidationError({'detail': 'Informe o número da nota e o fornecedor (razão social ou CPF/CNPJ válido).'})
            continue
        if any(mesma_nota(key, previous) for previous in identities):
            return {'detail': 'Não é possível fazer esse upload. Número da nota e fornecedor já utilizados neste memorando.', 'memo_code': memo.code if memo else None, 'code': 'duplicate_invoice'}
        identities.append(key)
    if not identities:
        return None
    qs = ShipmentMemoInvoice.objects.select_related('memo')
    if memo is not None:
        qs = qs.exclude(memo_id=memo.pk)
        # Revisões do mesmo memorando não são memorandos diferentes.
        if memo.code:
            qs = qs.exclude(memo__code=memo.code)
    for row in qs.order_by(F('memo__sent_at').desc(nulls_last=True), 'id').values('number', 'issuer_document', 'issuer_name', 'memo__code', 'memo_id', 'memo__status').iterator(chunk_size=1000):
        if any(mesma_nota(key, identidade(row)) for key in identities):
            code = row['memo__code'] or str(row['memo_id'])
            labels = {'RASCUNHO': 'rascunho', 'PROCESSANDO_ENVIO': 'processando envio', 'FALHA_ENVIO': 'falha no envio', 'CANCELADO': 'cancelado'}
            label = labels.get(row['memo__status'])
            suffix = f' ({label})' if label else ''
            return {'detail': f'Não é possível fazer esse upload. Número da nota e fornecedor já utilizados no memorando {code}{suffix}.', 'memo_code': code, 'code': 'duplicate_invoice'}
    return None


def validar_duplicidade(items, memo):
    conflict = localizar_duplicidade(items, memo)
    if conflict:
        raise ValidationError(conflict)
