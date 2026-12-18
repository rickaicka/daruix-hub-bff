"""Persistence for new Hub fiscal entries; never writes to the legacy database."""
from django.conf import settings
from django.db import models
from django.db.models import Q


class FiscalInvoice(models.Model):
    # Numeric values follow modNotaFiscalOC in the SGO. An entry is not
    # necessarily a real invoice: it can represent a provision or retention.
    class Kind(models.IntegerChoices):
        INVOICE = 0, 'Nota fiscal'
        PAYMENT_SCHEDULE = 1, 'Programação de pagamento'
        RENTAL_INVOICE = 2, 'Fatura de locação'
        ISS = 3, 'ISS'
        INSS = 4, 'INSS'
        RENTAL_REMITTANCE = 5, 'Remessa de locação'

    class Nature(models.IntegerChoices):
        UNDEFINED = 0, 'Não definida'
        MATERIAL = 1, 'Material'
        SERVICE = 2, 'Serviço'

    class Status(models.IntegerChoices):
        ACTIVE = 0, 'Ativa'
        CANCELLED = 1, 'Cancelada'

    pc = models.CharField(max_length=20)
    purchase_order = models.ForeignKey(
        'quotation_maps.PurchaseOrder', null=True, blank=True,
        on_delete=models.PROTECT, related_name='fiscal_invoices',
    )
    # Exact Requisição de Mat.codigo; never NUM or a generated sequence.
    legacy_oc_code = models.PositiveBigIntegerField(null=True, blank=True)
    kind = models.PositiveSmallIntegerField(choices=Kind.choices)
    nature = models.PositiveSmallIntegerField(choices=Nature.choices, default=Nature.UNDEFINED)
    status = models.PositiveSmallIntegerField(choices=Status.choices, default=Status.ACTIVE)
    invoice_number = models.CharField(max_length=255, blank=True)
    supplier = models.ForeignKey('quotation_maps.Supplier', null=True, blank=True,
                                 on_delete=models.PROTECT, related_name='fiscal_invoices')
    supplier_name = models.CharField(max_length=255, blank=True)
    document_description = models.TextField(blank=True)
    issue_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    amount = models.DecimalField(max_digits=36, decimal_places=4)
    gross_amount = models.DecimalField(max_digits=36, decimal_places=4, null=True, blank=True)
    # Origin is explicitly namespaced: Hub PK or T_Nota Fiscal.CODIGO.
    # The write service must validate origin, same OC/PC, and active state.
    origin_invoice = models.ForeignKey('self', null=True, blank=True,
                                       on_delete=models.PROTECT, related_name='retentions')
    legacy_origin_invoice_id = models.PositiveBigIntegerField(null=True, blank=True)
    tax_rate = models.DecimalField(max_digits=18, decimal_places=12, null=True, blank=True)
    calculated_tax_amount = models.DecimalField(max_digits=36, decimal_places=4, null=True, blank=True)
    adjustment_reason = models.TextField(blank=True)
    has_bank_slip = models.BooleanField(default=False)
    measurement = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                   related_name='fiscal_invoices_created')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    # Reserved for a later audited exclusion/recovery service, not an API yet.
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.PROTECT, related_name='fiscal_invoices_deleted')

    class Meta:
        ordering = ('id',)
        indexes = [models.Index(fields=['pc', 'legacy_oc_code'], name='fi_pc_legacy_oc_idx')]
        constraints = [
            models.CheckConstraint(condition=~Q(pc=''), name='fi_pc_not_empty'),
            models.CheckConstraint(
                condition=(Q(purchase_order__isnull=False, legacy_oc_code__isnull=True)
                           | Q(purchase_order__isnull=True, legacy_oc_code__isnull=False, legacy_oc_code__gt=0)),
                name='fi_exactly_one_oc_source',
            ),
            models.CheckConstraint(condition=Q(kind__in=[0, 1, 2, 3, 4, 5]), name='fi_valid_kind'),
            models.CheckConstraint(condition=Q(nature__in=[0, 1, 2]), name='fi_valid_nature'),
            models.CheckConstraint(condition=Q(status__in=[0, 1]), name='fi_valid_status'),
            models.CheckConstraint(
                condition=(Q(kind__in=[3, 4], origin_invoice__isnull=False, legacy_origin_invoice_id__isnull=True)
                           | Q(kind__in=[3, 4], origin_invoice__isnull=True, legacy_origin_invoice_id__isnull=False, legacy_origin_invoice_id__gt=0)
                           | Q(kind__in=[0, 1, 2, 5], origin_invoice__isnull=True, legacy_origin_invoice_id__isnull=True)),
                name='fi_retention_origin_source',
            ),
            models.CheckConstraint(
                condition=(Q(deleted_at__isnull=True, deleted_by__isnull=True)
                           | Q(deleted_at__isnull=False, deleted_by__isnull=False)),
                name='fi_deletion_actor_and_time',
            ),
        ]


class FiscalInvoiceEvent(models.Model):
    """Audit storage; events will be written by the future transactional service."""
    invoice = models.ForeignKey(FiscalInvoice, on_delete=models.PROTECT, related_name='events')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=32)
    changes = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-id',)


class PaymentInvoiceAllocation(models.Model):
    """A requested amount linked to a fiscal record, not a payment settlement.

    This storage is not a write API. A future transactional payment service
    must validate payer, PC, supplier, fiscal state, approval and outstanding
    amounts before inserting, changing or removing allocations.
    """
    payment_order = models.ForeignKey(
        'payment_orders.PaymentOrder', on_delete=models.PROTECT,
        related_name='invoice_allocations',
    )
    invoice = models.ForeignKey(
        FiscalInvoice, null=True, blank=True, on_delete=models.PROTECT,
        related_name='payment_allocations',
    )
    # Access T_Nota Fiscal.CODIGO, with exact PC and codreq for verification.
    # These references are not imported FiscalInvoice rows or local PKs.
    legacy_invoice_id = models.PositiveIntegerField(null=True, blank=True)
    legacy_pc = models.CharField(max_length=20, blank=True, default='')
    legacy_oc_code = models.PositiveIntegerField(null=True, blank=True)
    # Same monetary precision as PaymentOrder.amount. Never silently round
    # Access currency (four decimals) into a payment allocation.
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name='payment_invoice_allocations_created',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('id',)
        constraints = [
            models.CheckConstraint(
                condition=(Q(invoice__isnull=False, legacy_invoice_id__isnull=True,
                             legacy_pc='', legacy_oc_code__isnull=True)
                           | (Q(invoice__isnull=True, legacy_invoice_id__isnull=False,
                                legacy_invoice_id__gt=0, legacy_invoice_id__lte=2147483647,
                                legacy_oc_code__isnull=False, legacy_oc_code__gt=0,
                                legacy_oc_code__lte=2147483647) & ~Q(legacy_pc=''))),
                name='pia_exactly_one_nf_source',
            ),
            models.CheckConstraint(condition=Q(amount__gt=0), name='pia_positive_amount'),
            models.UniqueConstraint(fields=['payment_order', 'invoice'],
                                    condition=Q(invoice__isnull=False), name='pia_unique_hub_nf'),
            models.UniqueConstraint(fields=['payment_order', 'legacy_invoice_id'],
                                    condition=Q(legacy_invoice_id__isnull=False),
                                    name='pia_unique_legacy_nf'),
        ]
