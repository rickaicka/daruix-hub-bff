from rest_framework import serializers
from commercial.models import Proposal
from .models import PaymentOrder, PaymentOrderEvent
from .legacy_oc_catalog import list_legacy_purchase_orders
from .policy import can_see, normalize_pc, role_of, HR, ADMIN_PC_ROLES, administrative_pc_codes, can_edit, APPROVAL_ROLES, ADMIN


class PaymentOrderSerializer(serializers.ModelSerializer):
    origin = serializers.SerializerMethodField()
    actions = serializers.SerializerMethodField()

    def get_origin(self, obj):
        return "HUB"

    def get_actions(self, obj):
        user = self.context["request"].user
        role = role_of(user)
        return {"edit": can_edit(role, user.pk, obj), "approve": role in APPROVAL_ROLES,
                "reject": role in APPROVAL_ROLES, "delete": role == ADMIN}

    class Meta:
        model = PaymentOrder
        fields = ('id', 'origin', 'actions', 'pc', 'kind', 'status', 'payer', 'cost_center', 'cost_center_item',
                  'beneficiary', 'supplier', 'bank_account', 'purchase_order',
                  'purchase_order_reference', 'description', 'reference', 'invoice_number', 'notes', 'amount',
                  'due_date', 'payment_method', 'created_by', 'decided_by', 'decided_at',
                  'decision_reason', 'first_approved_at', 'created_at', 'updated_at')
        read_only_fields = ('id', 'kind', 'status', 'created_by', 'decided_by', 'decided_at',
                            'decision_reason', 'first_approved_at', 'created_at', 'updated_at')

    def validate(self, attrs):
        instance = self.instance
        def value(key):
            return attrs.get(key, getattr(instance, key, None))
        role = role_of(self.context['request'].user)
        pc = normalize_pc(value('pc'))
        kind = instance.kind if instance else ('RH' if role == HR else 'COMUM')
        if not pc or not can_see(role, pc, kind):
            raise serializers.ValidationError({'pc': 'PC indisponível para este usuário.'})
        # Validate new or changed references; preserve existing historical references.
        if (not instance or 'pc' in attrs) and not Proposal.objects.filter(code__iexact=pc).exists():
            if pc not in administrative_pc_codes():
                raise serializers.ValidationError({'pc': 'PC não cadastrado.'})
        if 'pc' in attrs:
            attrs['pc'] = pc
        center, item = value('cost_center'), value('cost_center_item')
        if item and (not center or item.cost_center_id != center.pk):
            raise serializers.ValidationError({'cost_center_item': 'Item não pertence ao centro de custo.'})
        account, beneficiary = value('bank_account'), value('beneficiary')
        if account and (not beneficiary or account.beneficiary_id != beneficiary.pk):
            raise serializers.ValidationError({'bank_account': 'Conta não pertence ao favorecido.'})
        for field in ('payer', 'cost_center', 'cost_center_item', 'beneficiary', 'bank_account', 'supplier'):
            obj = value(field)
            if obj is not None and (not instance or field in attrs):
                active = getattr(obj, 'is_active', getattr(obj, 'active', True))
                if not active:
                    raise serializers.ValidationError({field: 'Cadastro inativo.'})
        order = value('purchase_order')
        if order and normalize_pc(order.proposal.code) != pc:
            raise serializers.ValidationError({'purchase_order': 'OC não pertence ao PC.'})
        if order:
            if not instance or any(key in attrs for key in ('pc', 'purchase_order', 'purchase_order_reference')):
                # FK is authoritative for Hub OCs.
                attrs['purchase_order_reference'] = order.code
        elif not instance or any(key in attrs for key in ('pc', 'purchase_order', 'purchase_order_reference')):
            reference = str(value('purchase_order_reference') or '').strip()
            if reference:
                matches = [row for row in list_legacy_purchase_orders(pc) if row['code'] == reference]
                if len(matches) != 1:
                    raise serializers.ValidationError({'purchase_order_reference': 'OC legada não encontrada ou ambígua neste PC.'})
            attrs['purchase_order_reference'] = reference
        return attrs


class EventSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentOrderEvent
        fields = ('id', 'order_id', 'actor', 'action', 'changes', 'created_at')
