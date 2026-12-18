from decimal import Decimal

from rest_framework import serializers
from .models import FiscalInvoice, FiscalInvoiceEvent


class StrictSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if hasattr(data, 'keys'):
            unknown = set(data.keys()) - set(self.fields)
            if unknown:
                raise serializers.ValidationError({key: 'Campo não editável ou desconhecido.' for key in sorted(unknown)})
        return super().to_internal_value(data)


class ScopeSerializer(StrictSerializer):
    pc = serializers.CharField(max_length=20)
    purchase_order_id = serializers.IntegerField(min_value=1, max_value=9223372036854775807, required=False)
    legacy_oc_code = serializers.IntegerField(min_value=1, max_value=2147483647, required=False)

    def validate_pc(self, value):
        return value.strip().upper()

    def validate(self, attrs):
        if ('purchase_order_id' in attrs) == ('legacy_oc_code' in attrs):
            raise serializers.ValidationError('Informe exatamente uma referência de OC: Hub ou legado.')
        return attrs


class EntryFields(StrictSerializer):
    nature = serializers.ChoiceField(choices=FiscalInvoice.Nature.choices, required=False)
    invoice_number = serializers.CharField(max_length=255, allow_blank=True, required=False)
    amount = serializers.DecimalField(max_digits=36, decimal_places=4, min_value=Decimal('0.0001'), required=False)
    document_description = serializers.CharField(max_length=5000, allow_blank=True, required=False)
    issue_date = serializers.DateField(required=False, allow_null=True)
    due_date = serializers.DateField(required=False, allow_null=True)
    has_bank_slip = serializers.BooleanField(required=False)
    measurement = serializers.CharField(max_length=255, allow_blank=True, required=False)


class CreateEntrySerializer(ScopeSerializer, EntryFields):
    kind = serializers.ChoiceField(choices=[(v, label) for v, label in FiscalInvoice.Kind.choices if v not in (3, 4)])
    amount = serializers.DecimalField(max_digits=36, decimal_places=4, min_value=Decimal('0.0001'))


class UpdateEntrySerializer(EntryFields):
    pass


class RetentionSerializer(StrictSerializer):
    kind = serializers.ChoiceField(choices=[(3, 'ISS'), (4, 'INSS')])
    tax_rate = serializers.DecimalField(max_digits=18, decimal_places=12, min_value=Decimal('0.000000000001'), max_value=Decimal('1'), required=False)
    due_date = serializers.DateField(required=False, allow_null=True)
    adjustment_reason = serializers.CharField(max_length=5000, required=False, allow_blank=True)


class ReasonSerializer(StrictSerializer):
    reason = serializers.CharField(max_length=5000, required=False, allow_blank=True)


class InvoiceSerializer(serializers.ModelSerializer):
    origin = serializers.SerializerMethodField()
    purchase_order_id = serializers.IntegerField(read_only=True, allow_null=True)
    supplier_id = serializers.IntegerField(read_only=True, allow_null=True)
    origin_invoice_id = serializers.IntegerField(read_only=True, allow_null=True)
    created_by_id = serializers.IntegerField(read_only=True)
    deleted_by_id = serializers.IntegerField(read_only=True, allow_null=True)

    def get_origin(self, instance):
        return 'HUB'

    class Meta:
        model = FiscalInvoice
        fields = ('id', 'origin', 'pc', 'purchase_order_id', 'legacy_oc_code', 'kind',
                  'nature', 'status', 'invoice_number', 'supplier_id', 'supplier_name',
                  'document_description', 'issue_date', 'due_date', 'amount', 'gross_amount',
                  'origin_invoice_id', 'legacy_origin_invoice_id', 'tax_rate',
                  'calculated_tax_amount', 'adjustment_reason', 'has_bank_slip', 'measurement',
                  'created_by_id', 'created_at', 'updated_at', 'deleted_at', 'deleted_by_id')
        read_only_fields = fields


class EventSerializer(serializers.ModelSerializer):
    actor_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = FiscalInvoiceEvent
        fields = ('id', 'action', 'actor_id', 'changes', 'created_at')
        read_only_fields = fields
