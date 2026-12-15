from django.db import models


class Supplier(models.Model):
    rg = models.CharField(max_length=40, blank=True, default="")
    """Cadastro comercial importado do Access, independente de conta de acesso."""

    portal_profile = models.OneToOneField(
        "accounts.Supplier", null=True, blank=True, on_delete=models.SET_NULL, related_name="quotation_supplier",
    )
    trade_name = models.TextField(blank=True)
    business_segment = models.TextField(blank=True)
    website = models.TextField(blank=True)
    payment_terms = models.TextField(blank=True)
    delivery_terms = models.TextField(blank=True)
    address = models.TextField(blank=True)
    address_details = models.JSONField(default=dict, blank=True)
    notes = models.TextField(blank=True)
    source_key = models.CharField(max_length=255, unique=True)
    name = models.TextField()
    document = models.TextField(blank=True)
    contact = models.TextField(blank=True)
    phone = models.TextField(blank=True)
    email = models.TextField(blank=True)
    fax = models.TextField(blank=True)
    active = models.BooleanField(default=True)
    source = models.JSONField(default=dict)
    # Pontuação manual de condições de pagamento: 0 a 5. Entregas serão medidas pelas OCs.
    payment_score = models.PositiveSmallIntegerField(null=True, blank=True)


class QuotationMap(models.Model):
    labor_contract = models.ForeignKey("LaborContract", blank=True, null=True,
                                       related_name="quotation_maps", on_delete=models.PROTECT)

    class Status(models.TextChoices):
        READY = "READY", "Pronto para cotar"
        DRAFT = "DRAFT", "Em cotação"
        FINAL = "FINAL", "Finalizado"
        ORDERED = "ORDERED", "Ordens geradas"
        CANCELLED = "CANCELLED", "Cancelado"

    requisition = models.OneToOneField("material_requisitions.MaterialRequisition", on_delete=models.PROTECT)
    approved_revision = models.ForeignKey("material_requisitions.MaterialRequisitionRevision", on_delete=models.PROTECT)
    revision_number = models.PositiveIntegerField(default=0)
    tender_opened_at = models.DateTimeField(null=True, blank=True)
    tender_closed_at = models.DateTimeField(null=True, blank=True)
    tender_deadline = models.DateTimeField(null=True, blank=True)
    code = models.CharField(max_length=100, unique=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.READY, db_index=True)
    version = models.PositiveIntegerField(default=1)
    items = models.JSONField(default=list)
    quotes = models.JSONField(default=list)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    buyer = models.ForeignKey("accounts.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="quotation_maps_bought")


class PurchaseOrder(models.Model):
    labor_contract = models.ForeignKey("LaborContract", null=True, blank=True, on_delete=models.PROTECT, related_name="orders")
    class Origin(models.TextChoices):
        QUOTATION_MAP = "QUOTATION_MAP", "Mapa de Cotação"
        MANUAL = "MANUAL", "Avulsa"

    revision = models.PositiveIntegerField(default=0)
    origin = models.CharField(max_length=20, choices=Origin.choices, default=Origin.QUOTATION_MAP, db_index=True)
    proposal = models.ForeignKey("commercial.Proposal", on_delete=models.PROTECT, related_name="purchase_orders")
    issuer = models.ForeignKey("accounts.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="purchase_orders_issued")
    # Código comercial único compartilhado por PC.
    code = models.CharField(max_length=40, unique=True)
    quotation_map = models.ForeignKey(QuotationMap, null=True, blank=True, on_delete=models.PROTECT, related_name="orders")
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT)
    supplier_snapshot = models.JSONField()
    lines = models.JSONField()
    terms = models.JSONField()
    total = models.DecimalField(max_digits=34, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)
    promised_delivery_at = models.DateField(null=True, blank=True)
    delivered_at = models.DateField(null=True, blank=True)

    def save(self, *args, **kwargs):
        # Compatibilidade com chamadas existentes que ainda criam OC pelo mapa.
        if self.quotation_map_id and not self.proposal_id:
            self.proposal_id = self.quotation_map.requisition.proposal_id
            self.issuer_id = self.issuer_id or self.quotation_map.buyer_id
        return super().save(*args, **kwargs)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["quotation_map", "supplier"], name="unique_order_per_map_supplier"),
            models.CheckConstraint(condition=(models.Q(origin="MANUAL", quotation_map__isnull=True) |
                                              models.Q(origin="QUOTATION_MAP", quotation_map__isnull=False)),
                                   name="oc_origin_matches_map"),
        ]


class TenderBid(models.Model):
    quotation = models.ForeignKey(QuotationMap, on_delete=models.PROTECT, related_name="tender_bids")
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT)
    offer = models.JSONField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    # Um convite/credencial por mapa e fornecedor, sem alterar a senha permanente do Hub.
    temp_username = models.CharField(max_length=120, blank=True, db_index=True)
    temp_password_hash = models.CharField(max_length=128, blank=True)
    invitation_token_hash = models.CharField(max_length=64, blank=True, db_index=True)
    access_token_hash = models.CharField(max_length=64, blank=True, db_index=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    invited_at = models.DateTimeField(null=True, blank=True)
    emailed_at = models.DateTimeField(null=True, blank=True)
    email_error = models.TextField(blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["quotation", "supplier"], name="unique_tender_bid_per_supplier"),
        ]


class TenderOutcomeNotification(models.Model):
    """Registro idempotente do agradecimento a fornecedor participante não contemplado."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pendente"
        SENDING = "SENDING", "Enviando"
        SENT = "SENT", "Enviado"
        FAILED = "FAILED", "Falha"

    quotation = models.ForeignKey(QuotationMap, on_delete=models.PROTECT, related_name="outcome_notifications")
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT)
    recipient_email = models.EmailField(max_length=254)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["quotation", "supplier"], name="unique_tender_outcome_notification"),
        ]


class LaborContract(models.Model):
    proposal = models.ForeignKey("commercial.Proposal", on_delete=models.PROTECT)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT)
    number = models.TextField()
    service = models.CharField(max_length=180)
    scope = models.TextField(blank=True)
    initial_amount = models.DecimalField(max_digits=18, decimal_places=2)
    adjustments = models.JSONField(default=list, blank=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["proposal", "number"], name="labor_contract_pc_number"),
        ]


class PurchaseOrderDocument(models.Model):
    legacy_revision_numbering = models.BooleanField(default=False)
    order = models.OneToOneField(PurchaseOrder, primary_key=True, on_delete=models.CASCADE)
    content = models.BinaryField(editable=False)


class PurchaseOrderChange(models.Model):
    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Aguardando aprovação'
        APPROVED = 'APPROVED', 'Alteração autorizada'
        REVIEW = 'REVIEW', 'Aguardando aprovação da revisão'
        REJECTED = 'REJECTED', 'Reprovada'
        CANCELLED = 'CANCELLED', 'Cancelada'
        APPLIED = 'APPLIED', 'Concluída'

    order = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT, related_name='change_requests')
    requester = models.ForeignKey('accounts.User', on_delete=models.PROTECT, related_name='+')
    decided_by = models.ForeignKey('accounts.User', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    cancelled_by = models.ForeignKey('accounts.User', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    cancelled_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    reason = models.TextField()
    decision_note = models.TextField(blank=True)
    base_revision = models.PositiveIntegerField()
    previous_pdf_legacy_numbering = models.BooleanField(default=False)
    revised_pdf_legacy_numbering = models.BooleanField(default=False)
    before = models.JSONField()
    after = models.JSONField(null=True, blank=True)
    proposed = models.JSONField(null=True, blank=True)
    approval_limit_used = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    revision_delta = models.DecimalField(max_digits=34, decimal_places=2, null=True, blank=True)
    final_decided_by = models.ForeignKey('accounts.User', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    final_decided_at = models.DateTimeField(null=True, blank=True)
    final_decision_note = models.TextField(blank=True)
    previous_pdf = models.BinaryField(null=True, editable=False)
    revised_pdf = models.BinaryField(null=True, editable=False)
    requested_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    applied_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-id']
        constraints = [models.UniqueConstraint(fields=['order'], condition=models.Q(status__in=['PENDING', 'APPROVED', 'REVIEW']), name='unique_open_oc_change')]
