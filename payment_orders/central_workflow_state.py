"""Internal, exact row fingerprint and workflow audit. Never expose bank data."""

import hashlib
import json
from decimal import Decimal

from .central_ledger_read import LEDGER
from .models import CentralPaymentOrderEvent


def row_snapshot(cursor, codconta, *, lock=False):
    # PostgreSQL JSONB text includes every actual scalar value, including
    # fractional precision, dates, bank and previously unmapped fields.
    # Only the digest is stored; the raw snapshot remains inside the service.
    suffix = ' FOR UPDATE OF l' if lock else ''
    cursor.execute(f'SELECT to_jsonb(l)::text FROM {LEDGER} l WHERE l."CODCONTA" = %s{suffix}', [codconta])
    entry = cursor.fetchone()
    if entry is None:
        return None, None
    raw = entry[0]
    return json.loads(raw, parse_float=Decimal), hashlib.sha256(raw.encode('utf-8')).hexdigest()


def record_event(metadata, user, action, *, pc_before, pc_after, kind, previous_status='', reason='', changes=None):
    return CentralPaymentOrderEvent.objects.create(
        request=metadata, actor=user, revision=metadata.revision, action=action,
        pc_before=pc_before, pc_after=pc_after, kind=kind, previous_status=previous_status,
        status=metadata.workflow_status, reason=reason, changes=changes or {},
    )
