"""Read-only projection of the official PostgreSQL finance ledger.

No ORM writes, legacy Bridge calls, Hub orders, consolidation mirror, or
inference of approval/settlement. A future writer must be separately designed.
"""
from datetime import date, datetime
from decimal import Decimal

from django.db import connection, transaction

from .policy import ADMIN, ADMIN_PC_ROLES, READ_ROLES, administrative_pc_codes, can_see, normalize_pc
from .central_payment_methods import ALL_FLAGS, selected_methods


LEDGER = 'financeiro."T_LANÇAMENTOS"'
ATTACHMENTS = 'financeiro.payment_order_attachments'
START_DATE = date(2020, 1, 1)
MAX_ID = 2147483647

# Existing legacy consultation contract, plus explicitly selected invoice
# and display-name fields. Never expose banking, payroll, Pix, free-text
# reference/OBS, attachment filenames/keys or the 80-column raw row.
FIELDS = (
    'CODCONTA', 'TIPO', 'pc', 'lancamentoTipo', 'AUT', 'statusD',
    'cancelada', 'opDescartada', 'ocultarRegistro', 'dataDeEmissao',
    'VENCIMENTO', 'PAGAMENTO', 'VALORD', 'VALOR QUITADO', 'centronome',
    'LANÇAMENTO', 'ordemDeCompraNumero', 'fornecedorID', 'favorecidoID',
    'pagadorID', 'notaFiscalID', 'notaFiscalNúmero', 'fornec',
    'favorecido', 'pagador',
)
PC_SQL = """UPPER(BTRIM(COALESCE(l."pc", '')))"""
KIND_SQL = """UPPER(BTRIM(COALESCE(l."lancamentoTipo", '')))"""
TYPE_SQL = """UPPER(BTRIM(COALESCE(l."TIPO", '')))"""
STATUS_SQL = """UPPER(BTRIM(COALESCE(l."statusD", '')))"""
PROJECTION = ', '.join(f'l."{name}"' for name in FIELDS + ALL_FLAGS)
PROJECTION += f', (SELECT COUNT(*) FROM {ATTACHMENTS} a WHERE a.codconta = l."CODCONTA")'
SEARCH_FIELDS = ('pc', 'LANÇAMENTO', 'ordemDeCompraNumero', 'notaFiscalNúmero', 'fornec', 'favorecido', 'centronome')


def _where(role, *, pc='', kind='', status='', search=''):
    if role not in READ_ROLES:
        raise PermissionError('Leitura de OP nao autorizada.')
    clauses = [f"{TYPE_SQL} = 'D'", 'l."dataDeEmissao" >= %s']
    params = [START_DATE]
    if role != ADMIN:
        clauses.append(f"{KIND_SQL} IN ('COMUM', 'RH')")
    if role not in ADMIN_PC_ROLES:
        # Same rules as policy.can_see. SQL is deliberately fail closed for
        # malformed whitespace/nonstandard PCs. No filtering after pagination.
        clauses.append(f"{PC_SQL} ~ %s")
        params.append('^PC[0-9]{5}$')
        admin_pcs = sorted(administrative_pc_codes())
        if admin_pcs:
            clauses.append(f'{PC_SQL} <> ALL(%s)')
            params.append(admin_pcs)
    if pc:
        clauses.append(f'{PC_SQL} = %s')
        params.append(normalize_pc(pc))
    if kind:
        clauses.append(f'{KIND_SQL} = %s')
        params.append(normalize_pc(kind))
    if status:
        clauses.append(f'{STATUS_SQL} = %s')
        params.append(normalize_pc(status))
    if search:
        # Literal, case-insensitive substring, not user-controlled LIKE patterns.
        terms = [f'''STRPOS(UPPER(COALESCE(l."{field}", '')), %s) > 0''' for field in SEARCH_FIELDS]
        terms.append('STRPOS(CAST(l."CODCONTA" AS text), %s) > 0')
        clauses.append('(' + ' OR '.join(terms) + ')')
        params.extend([search.strip().upper()] * len(terms))
    return clauses, params


def _scalar(value):
    if isinstance(value, Decimal):
        return format(value, '.4f')
    if isinstance(value, (datetime, date)):
        # Date/Time in this table is civil time without timezone; never label UTC.
        return value.isoformat()
    return value


def _record(role, row):
    raw = dict(zip(FIELDS, row[:len(FIELDS)]))
    flags = dict(zip(ALL_FLAGS, row[len(FIELDS):-1]))
    pc = normalize_pc(raw['pc'])
    kind = normalize_pc(raw['lancamentoTipo'])
    # Defense in depth against policy drift, without leaking restricted rows.
    if not can_see(role, pc, kind):
        raise PermissionError('Leitura de OP nao autorizada.')
    return {
        'origin': 'CENTRAL',
        'source_id': raw['CODCONTA'],
        'pc': pc,
        'kind': kind,
        'read_only': True,
        'attachment_count': row[-1],
        'payment_methods': selected_methods(flags),
        'data': {name: _scalar(value) for name, value in raw.items()},
    }


def list_central_orders(role, *, after_id=0, limit=100, pc='', kind='', status='', search=''):
    if type(after_id) is not int or not 0 <= after_id <= MAX_ID or type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError('Cursor ou limite invalido.')
    clauses, params = _where(role, pc=pc, kind=kind, status=status, search=search)
    clauses.append('l."CODCONTA" > %s')
    params.extend([after_id, limit + 1])
    where = ' AND '.join(clauses)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f'SELECT {PROJECTION} FROM {LEDGER} l WHERE {where} ORDER BY l."CODCONTA" LIMIT %s', params)
        rows = cursor.fetchall()
    visible = rows[:limit]
    return {
        'items': [_record(role, row) for row in visible],
        'next_after_id': visible[-1][0] if len(rows) > limit else None,
        'read_only': True,
        'source': 'POSTGRESQL',
    }


def get_central_order(role, codconta):
    if type(codconta) is not int or not 1 <= codconta <= MAX_ID:
        return None
    clauses, params = _where(role)
    clauses.append('l."CODCONTA" = %s')
    params.append(codconta)
    where = ' AND '.join(clauses)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f'SELECT {PROJECTION} FROM {LEDGER} l WHERE {where}', params)
        row = cursor.fetchone()
    return _record(role, row) if row is not None else None
