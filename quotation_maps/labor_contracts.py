from decimal import Decimal

from django.db import transaction
from django.db.models import Prefetch, Q
from django.shortcuts import get_object_or_404
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from commercial.models import Proposal
from .models import LaborContract, PurchaseOrder, Supplier
from .views import ManageQuotations, Pagination


def contract_number(pc, name):
    digits = pc.strip()
    if digits[:2].upper() == "PC":
        digits = digits[2:].strip()
    if not digits.isascii() or not digits.isdigit():
        raise serializers.ValidationError({"proposal": "O PC precisa ter um código numérico."})
    if not name.strip():
        raise serializers.ValidationError({"supplier": "Preencha o Contato no cadastro do fornecedor para gerar o n?mero do contrato."})
    return f"{digits}-{name.strip()}"


class Adjustment(serializers.Serializer):
    kind = serializers.ChoiceField(choices=["ADITIVO", "SUPRESSAO"])
    number = serializers.CharField(max_length=40)
    date = serializers.DateField()
    amount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    description = serializers.CharField(allow_blank=True)


def order_summary(order):
    return {"id": order.pk, "code": order.code, "name": order.supplier.name,
            "description": ", ".join(dict.fromkeys(
                line["description"] for line in order.lines if line.get("description")
            ))}


class ContractData(serializers.ModelSerializer):
    adjustments = Adjustment(many=True)
    initial_amount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal(0))
    order_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), write_only=True)
    version = serializers.IntegerField(required=False)
    pc = serializers.CharField(source="proposal.code", read_only=True)
    provider = serializers.CharField(source="supplier.name", read_only=True)
    provider_contact = serializers.CharField(source="supplier.contact", read_only=True)
    orders = serializers.SerializerMethodField()
    current_amount = serializers.SerializerMethodField()

    class Meta:
        read_only_fields = ["number"]
        model = LaborContract
        fields = ["id", "number", "proposal", "pc", "supplier", "provider", "provider_contact", "service", "scope",
                  "initial_amount", "current_amount", "adjustments", "orders", "order_ids", "version"]

    def get_orders(self, obj):
        return [order_summary(o) for o in obj.orders.all()]

    def get_current_amount(self, obj):
        amount = obj.initial_amount
        for row in obj.adjustments:
            value = Decimal(row["amount"])
            amount += value if row["kind"] == "ADITIVO" else -value
        return format(amount, ".2f")


class LaborContractView(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    permission_classes = [ManageQuotations]
    serializer_class = ContractData
    pagination_class = Pagination

    def get_queryset(self):
        query = LaborContract.objects.select_related("proposal", "supplier").prefetch_related(
            Prefetch("orders", queryset=PurchaseOrder.objects.select_related("supplier").order_by("code")))
        search = self.request.query_params.get("search", "").strip()
        return query.filter(Q(number__icontains=search) | Q(proposal__code__icontains=search) |
                            Q(supplier__name__icontains=search) | Q(supplier__trade_name__icontains=search) | Q(supplier__contact__icontains=search)).order_by("-pk")

    @action(detail=False)
    def options(self, request):
        params = request.query_params
        search = params.get("search", "").strip()
        if params.get("kind") == "pc":
            rows = Proposal.objects.filter(Q(code__icontains=search) | Q(work_name__icontains=search))
            return Response(list(rows.order_by("code", "pk").values("id", "code", "work_name")[:30]))
        if params.get("kind") == "supplier":
            rows = Supplier.objects.filter(active=True).filter(
                Q(name__icontains=search) | Q(trade_name__icontains=search) |
                Q(contact__icontains=search) | Q(document__icontains=search)
            ).order_by("name", "pk")
            return Response(list(rows.values("id", "name", "trade_name", "contact")[:30]))
        if not params.get("proposal", "").isdigit():
            return Response([])
        rows = PurchaseOrder.objects.filter(labor_contract__isnull=True,
                                            proposal_id=params["proposal"],
                                            code__icontains=search)
        return Response([order_summary(o) for o in rows.select_related("supplier").order_by("-pk")[:30]])

    def create(self, request):
        return self._save(request)

    def update(self, request, pk=None):
        return self._save(request, pk)

    @transaction.atomic
    def _save(self, request, pk=None):
        obj = get_object_or_404(LaborContract.objects.select_for_update(), pk=pk) if pk else None
        serializer = ContractData(obj, data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        version = data.pop("version", None)
        if obj and version != obj.version:
            return Response({"detail": "Contrato alterado. Reabra o cadastro."}, status=409)
        # Serializa a numeração por PC, inclusive na criação concorrente.
        Proposal.objects.select_for_update().get(pk=data["proposal"].pk)
        if obj and obj.proposal_id != data["proposal"].pk and (obj.quotation_maps.exists() or obj.orders.exists()):
            raise serializers.ValidationError({"proposal": "Contrato vinculado a um mapa deste PC."})
        data["number"] = contract_number(data["proposal"].code, data["supplier"].contact)
        duplicates = LaborContract.objects.filter(proposal=data["proposal"], number=data["number"])
        if duplicates.exclude(pk=pk).exists():
            raise serializers.ValidationError({"number": "Número já cadastrado neste PC."})
        ids = set(data.pop("order_ids"))
        orders = list(PurchaseOrder.objects.select_for_update(of=("self",)).filter(pk__in=ids)
                      .order_by("pk"))
        for order in orders:
            if (order.labor_contract_id not in (None, getattr(obj, "pk", None))
                    or order.proposal_id != data["proposal"].pk):
                raise serializers.ValidationError({"orders": "OC incompatível ou vinculada a outro contrato."})
        if len(orders) != len(ids):
            raise serializers.ValidationError({"orders": "OC inexistente."})
        existing_ids = set(obj.orders.values_list("pk",flat=True)) if obj else set()
        if ids != existing_ids:
            raise serializers.ValidationError({"orders": "Vínculos de OCs emitidas exigem autorização na tela de Ordens de Compra. Salve o contrato sem alterar os vínculos."})
        data["adjustments"] = Adjustment(data["adjustments"], many=True).data
        contract = serializer.save(version=(obj.version + 1 if obj else 1))
        return Response(ContractData(contract).data, status=200 if obj else 201)
