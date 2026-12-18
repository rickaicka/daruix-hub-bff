"""Record physical receipt independently of electronic delivery success."""
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from memorando_remessas.models import ShipmentMemo, ShipmentMemoHistoryAction, ShipmentMemoStatus
from memorando_remessas.services.historico_service import (
    register_shipment_memo_history,
    serialize_shipment_memo_state,
)
from memorando_remessas.services.memorando_service import _validate_actor


RECEIPT_FIELDS = frozenset({'received_by_name', 'received_at'})
RECEIPT_ALLOWED_STATUSES = frozenset({ShipmentMemoStatus.SENT, ShipmentMemoStatus.FAILED})
# Old web/mobile clients submit the original form envelope when saving receipt.
# Those fields are never written by the receipt operation.
LEGACY_RECEIPT_FIELDS = RECEIPT_FIELDS | {
    'legacy_work_id', 'shipping_date', 'subject', 'attention_to', 'notes', 'option_ids',
}


class ShipmentMemoReceiptSerializer(serializers.Serializer):
    received_by_name = serializers.CharField(max_length=180, allow_blank=False, trim_whitespace=True)
    received_at = serializers.DateField()

    def to_internal_value(self, data):
        if hasattr(data, 'keys') and set(data.keys()) - RECEIPT_FIELDS:
            raise serializers.ValidationError({'detail': 'Informe somente os dados do recebimento.'})
        return super().to_internal_value(data)


def _receipt_snapshot(memo):
    return {
        **serialize_shipment_memo_state(memo),
        'received_by_name': memo.received_by_name,
        'received_at': memo.received_at.isoformat() if memo.received_at else None,
    }


@transaction.atomic
def register_receipt(*, shipment_memo, validated_data, user):
    _validate_actor(user)
    memo = ShipmentMemo.objects.select_for_update().get(pk=shipment_memo.pk)
    if memo.status not in RECEIPT_ALLOWED_STATUSES:
        raise serializers.ValidationError({'detail': 'Somente memorandos enviados ou com falha no envio podem ter o recebimento registrado.'})

    name = validated_data['received_by_name']
    date = validated_data['received_at']
    if memo.received_by_name == name and memo.received_at == date:
        return memo

    before = _receipt_snapshot(memo)
    memo.received_by_name = name
    memo.received_at = date
    memo.updated_by = user
    memo.updated_at = timezone.now()
    # All receipt values are validated by the dedicated serializer. Avoid
    # full-model save/normalization of historical content; touch only these fields.
    ShipmentMemo.objects.filter(pk=memo.pk).update(
        received_by_name=name, received_at=date,
        updated_by=user, updated_at=memo.updated_at,
    )
    register_shipment_memo_history(
        shipment_memo=memo, action=ShipmentMemoHistoryAction.UPDATED,
        actor=user, description='Recebimento do memorando registrado/alterado.',
        before_data=before, after_data=_receipt_snapshot(memo),
        metadata={'operation': 'RECEIPT'},
    )
    return memo
