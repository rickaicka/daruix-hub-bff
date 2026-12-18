"""Full, read-only source scan; publish only a complete consultation mirror.

No writes to Access or to the authoritative PaymentOrder model. No inferred
cross-source deduplication, settlement, authorization or allocation.
"""
import json
import logging
from zoneinfo import ZoneInfo

from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from django.utils import timezone

from integrations.legacy_bridge.client import LegacyBridgeClient
from .models import ConsolidatedPaymentOrder, PaymentConsolidationRun, PaymentOrder
from .policy import normalize_pc

# Explicit projection from the deployed /v1/payment-orders/ service contract.
LEGACY_FIELDS = ('CODCONTA', 'TIPO', 'pc', 'lancamentoTipo', 'AUT', 'statusD',
                 'cancelada', 'opDescartada', 'ocultarRegistro', 'dataDeEmissao',
                 'VENCIMENTO', 'PAGAMENTO', 'VALORD', 'VALOR QUITADO', 'centronome',
                 'LANÇAMENTO', 'ordemDeCompraNumero', 'fornecedorID', 'favorecidoID', 'pagadorID')
HUB_FIELDS = ('id', 'pc', 'kind', 'status', 'payer_id', 'payer__name',
              'beneficiary_id', 'beneficiary__name', 'supplier_id', 'cost_center_id',
              'cost_center__name', 'cost_center_item_id', 'purchase_order_id',
              'purchase_order__code', 'purchase_order_reference', 'description',
              'reference', 'invoice_number', 'amount', 'due_date', 'payment_method',
              'created_at', 'updated_at', 'decided_at')
LIMIT = 200
MAX_PAGES = 1000
MAX_SCAN_ATTEMPTS = 3
logger = logging.getLogger(__name__)
LOCK_KEY = 621773004  # dedicated PostgreSQL advisory lock for mirror publication


class ConsolidationError(ValueError):
    pass


class UnstableSource(ConsolidationError):
    pass


def count_source(client):
    ready = client._request('GET', '/v1/payment-orders/health/ready')
    if (not isinstance(ready, dict) or ready.get('status') != 'ok'
            or ready.get('read_only') is not True or ready.get('database') != 'reachable'
            or ready.get('table') != 'T_LANÇAMENTOS'
            or type(ready.get('row_count')) is not int or ready['row_count'] < 0):
        raise ConsolidationError('Base de pagamentos legada não verificável.')
    return ready['row_count']


def source_record(origin, source_id, pc, kind, payload):
    pc, kind = normalize_pc(pc), str(kind or '').strip().upper()
    if len(pc) > 255 or len(kind) > 255:
        raise ConsolidationError('PC ou tipo de OP fora do contrato.')
    return ConsolidatedPaymentOrder(origin=origin, source_id=source_id, pc=pc, kind=kind,
        payload=json.loads(json.dumps(payload, cls=DjangoJSONEncoder, allow_nan=False)))


def scan_legacy_records(client):
    # Jackcess row_count is advisory: the real indexed scan can exceed it.
    expected = count_source(client)
    after = None
    result = []
    total_scanned = 0
    for _ in range(MAX_PAGES):
        page = client.list_payment_orders(after_id=after, limit=LIMIT)
        if not isinstance(page, dict) or not {'items', 'next_after_id', 'scanned', 'limit'} <= page.keys():
            raise ConsolidationError('Página de OPs legadas incompleta.')
        rows, cursor, scanned = page['items'], page['next_after_id'], page['scanned']
        if (not isinstance(rows, list) or page['limit'] != LIMIT or len(rows) > LIMIT
                or type(scanned) is not int or not len(rows) <= scanned <= LIMIT * 5
                or (cursor is not None and (type(cursor) is not int or not (after or 0) < cursor <= 2147483647 or scanned == 0))):
            raise ConsolidationError('Paginação de OPs legadas inválida.')
        last = after or 0
        for row in rows:
            if (not isinstance(row, dict) or not set(LEGACY_FIELDS) <= row.keys()
                    or type(row['CODCONTA']) is not int or not last < row['CODCONTA'] <= 2147483647
                    or (cursor is not None and row['CODCONTA'] > cursor)
                    or str(row['TIPO'] or '').strip().upper() != 'D'):
                raise ConsolidationError('Registro de OP legada inválido ou repetido.')
            last = row['CODCONTA']
            result.append(source_record('LEGACY', last, row['pc'], row['lancamentoTipo'],
                                        {key: row[key] for key in LEGACY_FIELDS}))
        total_scanned += scanned
        if cursor is None:
            if count_source(client) != expected:
                raise UnstableSource('Contagem informada pelo Access mudou durante a leitura.')
            # Fail closed if the scan falls short of the reported count. The
            # count is not an exact total, but a short scan deserves review.
            if total_scanned < expected:
                raise ConsolidationError('Leitura do Access inferior à contagem informada; publicação bloqueada.')
            if not result:
                raise ConsolidationError('Nenhuma OP legada retornada; publicação bloqueada.')
            return result, total_scanned, expected
        after = cursor
    raise ConsolidationError('Limite de páginas excedido; consolidação não publicada.')


def legacy_records(client):
    # Compare two complete scans, including the full projected payload, not
    # merely the number of debit rows. This is not a transactional snapshot.
    for attempt in range(1, MAX_SCAN_ATTEMPTS + 1):
        try:
            first, scanned, reported = scan_legacy_records(client)
            second, second_scanned, second_reported = scan_legacy_records(client)
            if (scanned != second_scanned or reported != second_reported
                    or len(first) != len(second)
                    or any(a.source_id != b.source_id or a.payload != b.payload
                           for a, b in zip(first, second))):
                raise UnstableSource('As duas leituras completas do Access divergiram.')
        except UnstableSource as exc:
            logger.warning('Consolidação: tentativa %s/%s instável: %s',
                           attempt, MAX_SCAN_ATTEMPTS, exc)
            if attempt == MAX_SCAN_ATTEMPTS:
                raise ConsolidationError('Access instável após três tentativas de leitura.') from exc
            continue
        if scanned != reported:
            logger.warning('Consolidação: contagem Jackcess=%s, índice=%s, OPs=%s; '
                           'duas leituras completas coincidentes.', reported, scanned, len(second))
        return second, second_scanned


def hub_records():
    # One SQL statement, including related display names; no per-row queries.
    return [source_record('HUB', row['id'], row['pc'], row['kind'], row)
            for row in PaymentOrder.objects.order_by('id').values(*HUB_FIELDS).iterator(chunk_size=2000)]


def sync_payment_orders(*, apply=False, client=None):
    started = timezone.now()
    legacy, scanned = legacy_records(client if client is not None else LegacyBridgeClient())
    summary = {'legacy_count': len(legacy), 'legacy_scanned': scanned}
    if not apply:
        return {**summary, 'hub_count': len(hub_records()), 'published': False}
    with transaction.atomic():
        # Do not hold a DB transaction while the remote Access scan runs.
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock(%s)', [LOCK_KEY])
        previous = PaymentConsolidationRun.objects.order_by('-id').first()
        if previous and previous.started_at >= started:
            raise ConsolidationError('Uma consolidação mais recente já foi publicada.')
        hub = hub_records()
        run = PaymentConsolidationRun.objects.create(
            reference_date=started.astimezone(ZoneInfo('America/Sao_Paulo')).date(),
            started_at=started, finished_at=timezone.now(), hub_count=len(hub), **summary)
        # Only the derived mirror is replaced. Failure rolls back this entire
        # transaction, including removal of the previous mirror and run metadata.
        ConsolidatedPaymentOrder.objects.all().delete()
        records = legacy + hub
        for row in records:
            row.run_id = run.pk
        ConsolidatedPaymentOrder.objects.bulk_create(records, batch_size=1000)
        run.finished_at = timezone.now()
        run.save(update_fields=['finished_at'])
    return {**summary, 'hub_count': len(hub), 'published': True, 'run_id': run.pk}
