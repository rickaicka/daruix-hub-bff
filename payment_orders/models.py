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
