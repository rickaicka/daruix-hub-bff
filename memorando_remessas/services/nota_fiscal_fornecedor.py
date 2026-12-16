"""Conservative registry matching; never invent a supplier tax ID."""
import re
import unicodedata
from memorando_remessas.services.documento_emitente import documento_valido, normalizar_documento


def normalized_name(value):
    value = unicodedata.normalize('NFKD', value or '')
    return ''.join(c for c in value.casefold() if c.isalnum() and not unicodedata.combining(c))


def match_supplier(data, rows):
    """Rows are (legal name, trade name, document), already filtered to active."""
    doc = normalizar_documento(data.get('issuer_document'))
    name = normalized_name(data.get('issuer_name'))
    if doc and not documento_valido(doc):
        return None
    if not doc and not name:
        return None
    matches = []
    for legal, trade, raw_doc in rows:
        candidate = normalizar_documento(raw_doc)
        if (doc and candidate == doc) or (not doc and normalized_name(legal) == name):
            matches.append((legal, trade, candidate))
    if not matches:
        return None
    # Repeated imports with the same document and same legal name are harmless.
    # Distinct branches/documents or conflicting legal names remain ambiguous.
    identities = {(normalized_name(legal), candidate) for legal, _, candidate in matches}
    if len(identities) != 1 or not next(iter(identities))[0]:
        return None
    legal, trade, candidate = matches[0]
    trades = {normalized_name(t): t for _, t, _ in matches if normalized_name(t)}
    trade = next(iter(trades.values())) if len(trades) == 1 else ''
    if not candidate or not documento_valido(candidate):
        return None
    return legal, trade, candidate


def enrich_supplier(data, rows):
    rows = list(rows)
    match = match_supplier(data, rows)
    if not match:
        if data.get('issuer_name') or data.get('issuer_document'):
            warning = ('Cadastro de fornecedores: nenhum registro ativo correspondente; confira ou selecione o fornecedor manualmente.' if not rows else 'Cadastro de fornecedores: identificação ambígua ou documento cadastral inválido; selecione o fornecedor manualmente.')
            if warning not in data.setdefault('warnings', []):
                data['warnings'].append(warning)
        return
    data['warnings'] = [w for w in data.get('warnings', []) if not w.startswith('Cadastro de fornecedores:')]
    legal, trade, doc = match
    missing = not data.get('issuer_document')
    data['issuer_document'] = doc
    if legal and legal.strip():
        data['issuer_name'] = legal.strip()
    if trade and trade.strip() and not data.get('trade_name'):
        data['trade_name'] = trade.strip()
    if missing:
        warnings = data.setdefault('warnings', [])
        warnings[:] = [w for w in warnings if not ('não foi possível identificar' in w.lower() and ('cnpj' in w.lower() or 'cpf' in w.lower()))]
        warnings.append('CPF/CNPJ sugerido pelo cadastro de fornecedor ativo com razão social correspondente. Confira com o documento original.')


def clean_warnings(data):
    """Remove obsolete absence messages only; preserve real conflicts and AI provenance."""
    labels = {'number': ('número','numero'), 'issuer_name': ('locador','razão social','nome do prestador','nome do fornecedor'), 'issuer_document': ('cpf','cnpj'), 'issue_date': ('data de emissão',), 'total_value': ('valor total','valor')}
    warnings = []
    for msg in data.get('warnings', []):
        low = msg.casefold()
        if low.startswith(('não foi possível identificar','não foi possível reconhecer')):
            # CPF/CNPJ messages must not be removed just because the name exists.
            if 'cpf' in low or 'cnpj' in low:
                if data.get('issuer_document'): continue
            elif any(data.get(field) and any(label in low for label in words) for field,words in labels.items() if field != 'issuer_document'):
                continue
        if data.get('issuer_name') and low.startswith('possível locador no canhoto:'):
            name = msg.split(':', 1)[1].split('. Confira',1)[0].strip()
            if normalized_name(name) == normalized_name(data['issuer_name']): continue
        if data.get('number') and low.startswith('número da fatura não confirmado'):
            msg = 'Número da fatura preenchido sem confirmação em duas regiões. Confira o original.'
        if msg not in warnings: warnings.append(msg)
    data['warnings'] = warnings


def supplier_candidates(data, queryset):
    """Filter in PostgreSQL, not by loading the entire registry into Python."""
    from django.db import connection
    from django.db.models import F, Func, Value, TextField
    if connection.vendor != 'postgresql':
        doc = normalizar_documento(data.get('issuer_document'))
        name = normalized_name(data.get('issuer_name'))
        return (row for row in queryset.values_list('name','trade_name','document').iterator(chunk_size=1000)
                if (doc and normalizar_documento(row[2]) == doc) or (not doc and name and normalized_name(row[0]) == name))
    from django.db.models.functions import Upper, Lower
    doc = normalizar_documento(data.get('issuer_document'))
    if doc:
        if not documento_valido(doc): return []
        expression = Func(Upper(F('document')), Value(r'[./\s-]'), Value(''), Value('g'), function='REGEXP_REPLACE', output_field=TextField())
        return queryset.annotate(invoice_doc=expression).filter(invoice_doc=doc).values_list('name','trade_name','document').distinct()
    name = normalized_name(data.get('issuer_name'))
    if not name: return []
    # Accent and punctuation normalization for Portuguese legal names.
    accents = 'áàâãäéèêëíìîïóòôõöúùûüçñýÿ'
    ascii_letters = 'aaaaaeeeeiiiiooooouuuucnyy'
    translated = Func(Lower(F('name')), Value(accents), Value(ascii_letters), function='TRANSLATE', output_field=TextField())
    expression = Func(translated, Value('[^[:alnum:]]'), Value(''), Value('g'), function='REGEXP_REPLACE', output_field=TextField())
    return queryset.annotate(invoice_name=expression).filter(invoice_name=name).values_list('name','trade_name','document').distinct()
