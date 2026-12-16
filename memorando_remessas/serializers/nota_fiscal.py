from rest_framework import serializers
from memorando_remessas.models.nota_fiscal import ShipmentMemoInvoice

from memorando_remessas.services.documento_emitente import documento_valido, normalizar_documento


class InvoiceSerializer(serializers.ModelSerializer):
    # Preservar o ID durante a edição para não perder o arquivo original.
    id = serializers.IntegerField(required=False, min_value=1)
    original_file_name = serializers.CharField(source='original_attachment.original_name', read_only=True, default='')
    class Meta:
        model = ShipmentMemoInvoice
        fields = ['id','number','series','issue_date','issuer_name','trade_name','issuer_document','total_value','access_key','description','source','original_file_name']
        read_only_fields = ['original_file_name']

    def validate_issuer_document(self, value):
        if not documento_valido(value):
            raise serializers.ValidationError('CPF/CNPJ inválido. Confira o documento do emitente.')
        return normalizar_documento(value)

    def validate_number(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Número da NF obrigatório.')
        return value

class InvoiceBatchSerializer(serializers.Serializer):
    invoices = InvoiceSerializer(many=True, allow_empty=True)
