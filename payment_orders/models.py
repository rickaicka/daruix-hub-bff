from django.conf import settings
from django.db import models


class CatalogBase(models.Model):
    legacy_id = models.PositiveBigIntegerField(null=True, blank=True, unique=True)
    name = models.CharField(max_length=255)
    is_active = models.BooleanField(default=True)

    class Meta:
        abstract = True
        ordering = ('name', 'id')

    def __str__(self):
        return self.name


class Beneficiary(CatalogBase):
    document = models.CharField(max_length=40, blank=True)
    suppliers = models.ManyToManyField('quotation_maps.Supplier', blank=True,
                                      related_name='payment_beneficiaries')


class Bank(CatalogBase):
    code = models.CharField(max_length=20, blank=True)


class BankAccount(CatalogBase):
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.PROTECT, related_name='bank_accounts')
    bank = models.ForeignKey(Bank, on_delete=models.PROTECT, null=True, blank=True)
    bank_label = models.CharField(max_length=255, blank=True)
    branch = models.CharField(max_length=40, blank=True)
    account_number = models.CharField(max_length=60, blank=True)
    account_digit = models.CharField(max_length=20, blank=True)
    account_type = models.CharField(max_length=40, blank=True)
    operation = models.CharField(max_length=40, blank=True)
    pix_type = models.CharField(max_length=40, blank=True)
    pix_key = models.CharField(max_length=255, blank=True)


class Payer(CatalogBase):
    pass


class CostCenter(CatalogBase):
    class Category(models.TextChoices):
        ADMINISTRATIVE = 'ADMINISTRATIVE', 'Administrativo'
        WORK = 'WORK', 'Obra'

    # IDs in the two legacy tables may overlap; use a composite identity.
    legacy_id = models.PositiveBigIntegerField(null=True, blank=True)
    category = models.CharField(max_length=20, choices=Category.choices)
    code = models.CharField(max_length=50, blank=True)

    class Meta(CatalogBase.Meta):
        constraints = [models.UniqueConstraint(fields=('category', 'legacy_id'),
                                               name='op_center_legacy_identity')]


class CostCenterItem(CatalogBase):
    cost_center = models.ForeignKey(CostCenter, on_delete=models.PROTECT, related_name='items')


class PaymentOrder(models.Model):
    class Kind(models.TextChoices):
        COMMON = 'COMUM', 'Comum'
        HR = 'RH', 'RH'

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Aguardando aprovação'
        APPROVED = 'APPROVED', 'Aprovada'
        REJECTED = 'REJECTED', 'Reprovada'

    pc = models.CharField(max_length=20, db_index=True)
    kind = models.CharField(max_length=10, choices=Kind.choices, db_index=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    payer = models.ForeignKey(Payer, on_delete=models.PROTECT)
    cost_center = models.ForeignKey(CostCenter, on_delete=models.PROTECT, null=True, blank=True)
    cost_center_item = models.ForeignKey(CostCenterItem, on_delete=models.PROTECT, null=True, blank=True)
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.PROTECT, null=True, blank=True)
    supplier = models.ForeignKey('quotation_maps.Supplier', on_delete=models.SET_NULL, null=True, blank=True)
    bank_account = models.ForeignKey(BankAccount, on_delete=models.PROTECT, null=True, blank=True)
    purchase_order = models.ForeignKey('quotation_maps.PurchaseOrder', on_delete=models.SET_NULL, null=True, blank=True)
    # Separate textual reference for legacy OCs; not used to update the OC.
    purchase_order_reference = models.CharField(max_length=80, blank=True)
    description = models.TextField(blank=True)
    reference = models.CharField(max_length=255, blank=True)
    invoice_number = models.CharField(max_length=255, blank=True)
    notes = models.TextField(blank=True)
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    due_date = models.DateField()
    payment_method = models.CharField(max_length=40, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='payment_orders_created')
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='payment_orders_decided')
    decided_at = models.DateTimeField(null=True, blank=True)
    first_approved_at = models.DateTimeField(null=True, blank=True)
    decision_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-id',)


class PaymentOrderEvent(models.Model):
    # Keep history even after an authorized deletion; no FK cascade to OP.
    order_id = models.PositiveBigIntegerField(db_index=True)
    pc = models.CharField(max_length=20)
    previous_pc = models.CharField(max_length=20, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=20)
    changes = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-id',)


class PurchaseOrderPaymentResponsibility(models.Model):
    """Explicit responsibility per Hub OC; absence means unconfirmed."""
    class Kind(models.TextChoices):
        DARUIX = 'DARUIX', 'Daruix'
        CLIENT = 'CLIENT', 'Cliente'

    purchase_order = models.OneToOneField('quotation_maps.PurchaseOrder', on_delete=models.PROTECT,
                                          related_name='payment_responsibility')
    responsibility = models.CharField(max_length=10, choices=Kind.choices)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    confirmed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(responsibility__in=['DARUIX', 'CLIENT']),
                                              name='op_valid_oc_responsibility')]


class PaymentCalendarDay(models.Model):
    """Explicitly verified date; absence is not evidence of a working day."""
    date = models.DateField(primary_key=True)
    is_business_day = models.BooleanField()
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    confirmed_at = models.DateTimeField(auto_now=True)


class FiscalPaymentBatch(models.Model):
    """Idempotency record survives any later deletion of a requested OP."""
    request_id = models.UUIDField(primary_key=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    fingerprint = models.CharField(max_length=64)
    order_ids = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)


class PaymentHolidayYear(models.Model):
    """Atomic annual snapshot, separate from manually confirmed exceptions."""
    year = models.PositiveSmallIntegerField(primary_key=True)
    holidays = models.JSONField()
    source = models.CharField(max_length=40, default='BRASILAPI')
    synced_at = models.DateTimeField()

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(year__gte=2024, year__lte=2199),
                                              name='op_holiday_year_range')]


class PaymentPayerDefault(models.Model):
    """A suggestion only: exactly one PC or client, never payment liability."""
    pc = models.CharField(max_length=20, null=True, blank=True, unique=True)
    party = models.OneToOneField('commercial.Party', on_delete=models.PROTECT, null=True, blank=True)
    payer = models.ForeignKey(Payer, on_delete=models.PROTECT)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=(models.Q(pc__isnull=False, party__isnull=True) & ~models.Q(pc='')) |
                      models.Q(pc__isnull=True, party__isnull=False),
            name='op_payer_default_one_scope')]


class LegacyOCResponsibilityConfirmation(models.Model):
    """Append-only decision about a current legacy OC; not payment authorization."""
    legacy_oc_code = models.PositiveIntegerField()
    pc = models.CharField(max_length=20)
    revision = models.PositiveIntegerField()
    responsibility = models.CharField(max_length=10, choices=PurchaseOrderPaymentResponsibility.Kind.choices)
    source_snapshot = models.JSONField()
    source_fingerprint = models.CharField(max_length=64)
    reason = models.TextField(max_length=2000)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    confirmed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['legacy_oc_code', 'revision'], name='op_legacy_oc_resp_revision'),
            models.CheckConstraint(condition=models.Q(revision__gte=1, legacy_oc_code__gte=1), name='op_legacy_oc_resp_positive'),
            models.CheckConstraint(condition=models.Q(responsibility__in=['DARUIX', 'CLIENT']), name='op_legacy_oc_resp_valid'),
        ]


class LegacyInvoiceBalanceConfirmation(models.Model):
    """Append-only documentary reconciliation; never authorizes payment."""
    legacy_invoice_id = models.PositiveIntegerField()
    pc = models.CharField(max_length=20)
    legacy_oc_code = models.PositiveIntegerField()
    revision = models.PositiveIntegerField()
    responsibility = models.ForeignKey(LegacyOCResponsibilityConfirmation, on_delete=models.PROTECT)
    source_snapshot = models.JSONField()
    source_fingerprint = models.CharField(max_length=64)
    invoice_amount = models.DecimalField(max_digits=16, decimal_places=2)
    previously_paid = models.DecimalField(max_digits=16, decimal_places=2)
    hub_reserved_at_confirmation = models.DecimalField(max_digits=16, decimal_places=2)
    reason = models.TextField(max_length=2000)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    confirmed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['legacy_invoice_id', 'revision'], name='op_legacy_nf_balance_revision'),
            models.CheckConstraint(condition=models.Q(legacy_invoice_id__gte=1, legacy_oc_code__gte=1, revision__gte=1), name='op_legacy_nf_balance_positive'),
            models.CheckConstraint(condition=models.Q(invoice_amount__gt=0, previously_paid__gte=0, hub_reserved_at_confirmation__gte=0, invoice_amount__gte=models.F('previously_paid') + models.F('hub_reserved_at_confirmation')), name='op_legacy_nf_balance_amounts'),
        ]


class PaymentConsolidationRun(models.Model):
    """Successful full refresh of the read-only consultation mirror."""
    reference_date = models.DateField(db_index=True)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField()
    legacy_count = models.PositiveIntegerField()
    hub_count = models.PositiveIntegerField()
    legacy_scanned = models.PositiveIntegerField()


class ConsolidatedPaymentOrder(models.Model):
    """Derived consultation data, never a payable or an approval record."""
    class Origin(models.TextChoices):
        LEGACY = 'LEGACY', 'Access'
        HUB = 'HUB', 'Hub'

    origin = models.CharField(max_length=6, choices=Origin.choices)
    source_id = models.PositiveBigIntegerField()
    pc = models.CharField(max_length=255, blank=True, db_index=True)
    kind = models.CharField(max_length=255, blank=True)
    payload = models.JSONField()
    run = models.ForeignKey(PaymentConsolidationRun, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['origin', 'source_id'], name='op_consolidated_source_identity'),
            models.CheckConstraint(condition=models.Q(origin__in=['LEGACY', 'HUB'], source_id__gt=0),
                                   name='op_consolidated_source_valid'),
        ]


class CentralPaymentOrderRequest(models.Model):
    """Hub-specific authorship/idempotency, never a duplicate ledger.

    The migration adds a physical FK from codconta to the shared ledger.
    """
    request_id = models.UUIDField(primary_key=True)
    codconta = models.PositiveIntegerField(unique=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name='central_payment_order_requests')
    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Aguardando aprovação'
        APPROVED = 'APPROVED', 'Aprovada'
        REJECTED = 'REJECTED', 'Reprovada'

    fingerprint = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    workflow_status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    revision = models.PositiveIntegerField(default=1)
    # Blank for older requests: never silently adopt an unverified ledger row.
    ledger_fingerprint = models.CharField(max_length=64, blank=True, default='')
    first_approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'payment_orders_central_order_request'
        constraints = [
            models.CheckConstraint(condition=models.Q(codconta__gt=0),
                                   name='op_central_request_positive'),
            models.CheckConstraint(condition=models.Q(fingerprint__regex=r'^[0-9a-f]{64}$'),
                                   name='op_central_request_fingerprint'),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name='op_central_revision_positive'),
            models.CheckConstraint(condition=models.Q(workflow_status__in=['PENDING', 'APPROVED', 'REJECTED']),
                                   name='op_central_status_valid'),
            models.CheckConstraint(condition=models.Q(ledger_fingerprint='') |
                                   models.Q(ledger_fingerprint__regex=r'^[0-9a-f]{64}$'),
                                   name='op_central_ledger_fingerprint'),
            models.CheckConstraint(condition=~models.Q(workflow_status='APPROVED') |
                                   models.Q(first_approved_at__isnull=False),
                                   name='op_central_approval_timestamp'),
        ]


class CentralPaymentOrderEvent(models.Model):
    """Append-only service audit for Hub-managed central orders."""
    class Action(models.TextChoices):
        CREATED = 'CREATED', 'Criação'
        UPDATED = 'UPDATED', 'Edição'
        APPROVED = 'APPROVED', 'Aprovação'
        REJECTED = 'REJECTED', 'Reprovação'
        SETTLED = 'SETTLED', 'Baixa de pagamento'

    request = models.ForeignKey(CentralPaymentOrderRequest, on_delete=models.PROTECT,
                                related_name='workflow_events')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name='central_payment_order_events')
    revision = models.PositiveIntegerField()
    action = models.CharField(max_length=10, choices=Action.choices)
    pc_before = models.CharField(max_length=50)
    pc_after = models.CharField(max_length=50)
    kind = models.CharField(max_length=10)
    previous_status = models.CharField(max_length=10, blank=True)
    status = models.CharField(max_length=10)
    reason = models.TextField(blank=True)
    changes = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'payment_orders_central_order_event'
        ordering = ('-revision',)
        constraints = [
            models.UniqueConstraint(fields=['request', 'revision'], name='op_central_event_revision'),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name='op_central_event_positive'),
        ]


class CentralPaymentOrderSettlement(models.Model):
    """One audited, idempotent recording of an actual payment; no second OP.

    The event supplies author, request, revision, record timestamp and reason.
    No bank instruction or payment execution is performed.
    """
    settlement_id = models.UUIDField(primary_key=True)
    event = models.OneToOneField(CentralPaymentOrderEvent, on_delete=models.PROTECT,
                                 related_name='settlement')
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    paid_on = models.DateField()
    fingerprint = models.CharField(max_length=64)

    class Meta:
        db_table = 'payment_orders_central_settlement'
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name='op_central_settlement_positive'),
            models.CheckConstraint(condition=models.Q(fingerprint__regex=r'^[0-9a-f]{64}$'),
                                   name='op_central_settlement_fingerprint'),
        ]


class CentralPaymentOrderProof(models.Model):
    """Audited evidence of a payment, staged before integral discharge.

    Migration 0013 adds a physical FK to financeiro.payment_order_attachments.
    The fingerprint protects the attachment metadata against silent changes.
    """
    upload_id = models.UUIDField(primary_key=True)
    request = models.ForeignKey(CentralPaymentOrderRequest, on_delete=models.PROTECT,
                                related_name='proofs')
    settlement = models.ForeignKey(CentralPaymentOrderSettlement, on_delete=models.PROTECT,
                                   related_name='proofs', null=True, blank=True)
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    order_revision = models.PositiveIntegerField()
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                  related_name='voided_central_payment_order_proofs', null=True, blank=True)
    void_reason = models.TextField(blank=True, default='')
    attachment_id = models.PositiveBigIntegerField(unique=True)
    uploader = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                 related_name='central_payment_order_proofs')
    attachment_fingerprint = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'payment_orders_central_proof'
        constraints = [
            models.CheckConstraint(condition=models.Q(attachment_id__gt=0), name='op_central_proof_positive'),
            models.CheckConstraint(condition=models.Q(attachment_fingerprint__regex=r'^[0-9a-f]{64}$'),
                                   name='op_central_proof_fingerprint'),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name='op_central_proof_amount_positive'),
            models.CheckConstraint(condition=models.Q(order_revision__gte=1), name='op_central_proof_order_revision'),
            models.CheckConstraint(
                condition=(models.Q(voided_at__isnull=True, voided_by__isnull=True, void_reason='') |
                           (models.Q(voided_at__isnull=False, voided_by__isnull=False, settlement__isnull=True)
                            & ~models.Q(void_reason=''))),
                name='op_central_proof_void_state'),
        ]
