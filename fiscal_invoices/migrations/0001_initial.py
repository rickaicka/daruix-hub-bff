from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('quotation_maps', '0025_initial_revision_zero'),
    ]
    operations = [
        migrations.CreateModel(
            name='FiscalInvoice',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('pc', models.CharField(max_length=20)),
                ('legacy_oc_code', models.PositiveBigIntegerField(blank=True, null=True)),
                ('kind', models.PositiveSmallIntegerField(choices=[(0, 'Nota fiscal'), (1, 'Programação de pagamento'), (2, 'Fatura de locação'), (3, 'ISS'), (4, 'INSS'), (5, 'Remessa de locação')])),
                ('nature', models.PositiveSmallIntegerField(choices=[(0, 'Não definida'), (1, 'Material'), (2, 'Serviço')], default=0)),
                ('status', models.PositiveSmallIntegerField(choices=[(0, 'Ativa'), (1, 'Cancelada')], default=0)),
                ('invoice_number', models.CharField(blank=True, max_length=255)),
                ('supplier_name', models.CharField(blank=True, max_length=255)),
                ('document_description', models.TextField(blank=True)),
                ('issue_date', models.DateField(blank=True, null=True)),
                ('due_date', models.DateField(blank=True, null=True)),
                ('amount', models.DecimalField(decimal_places=4, max_digits=36)),
                ('gross_amount', models.DecimalField(blank=True, decimal_places=4, max_digits=36, null=True)),
                ('legacy_origin_invoice_id', models.PositiveBigIntegerField(blank=True, null=True)),
                ('tax_rate', models.DecimalField(blank=True, decimal_places=12, max_digits=18, null=True)),
                ('calculated_tax_amount', models.DecimalField(blank=True, decimal_places=4, max_digits=36, null=True)),
                ('adjustment_reason', models.TextField(blank=True)),
                ('has_bank_slip', models.BooleanField(default=False)),
                ('measurement', models.CharField(blank=True, max_length=255)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('deleted_at', models.DateTimeField(blank=True, null=True)),
                ('purchase_order', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='fiscal_invoices', to='quotation_maps.purchaseorder')),
                ('supplier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='fiscal_invoices', to='quotation_maps.supplier')),
                ('origin_invoice', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='retentions', to='fiscal_invoices.fiscalinvoice')),
                ('created_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='fiscal_invoices_created', to=settings.AUTH_USER_MODEL)),
                ('deleted_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='fiscal_invoices_deleted', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'ordering': ('id',),
                'indexes': [models.Index(fields=['pc', 'legacy_oc_code'], name='fi_pc_legacy_oc_idx')],
                'constraints': [
                    models.CheckConstraint(condition=~models.Q(pc=''), name='fi_pc_not_empty'),
                    models.CheckConstraint(condition=(models.Q(purchase_order__isnull=False, legacy_oc_code__isnull=True) | models.Q(purchase_order__isnull=True, legacy_oc_code__isnull=False, legacy_oc_code__gt=0)), name='fi_exactly_one_oc_source'),
                    models.CheckConstraint(condition=models.Q(kind__in=[0, 1, 2, 3, 4, 5]), name='fi_valid_kind'),
                    models.CheckConstraint(condition=models.Q(nature__in=[0, 1, 2]), name='fi_valid_nature'),
                    models.CheckConstraint(condition=models.Q(status__in=[0, 1]), name='fi_valid_status'),
                    models.CheckConstraint(condition=(models.Q(kind__in=[3, 4], origin_invoice__isnull=False, legacy_origin_invoice_id__isnull=True) | models.Q(kind__in=[3, 4], origin_invoice__isnull=True, legacy_origin_invoice_id__isnull=False, legacy_origin_invoice_id__gt=0) | models.Q(kind__in=[0, 1, 2, 5], origin_invoice__isnull=True, legacy_origin_invoice_id__isnull=True)), name='fi_retention_origin_source'),
                    models.CheckConstraint(condition=(models.Q(deleted_at__isnull=True, deleted_by__isnull=True) | models.Q(deleted_at__isnull=False, deleted_by__isnull=False)), name='fi_deletion_actor_and_time'),
                ],
            },
        ),
        migrations.CreateModel(
            name='FiscalInvoiceEvent',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('action', models.CharField(max_length=32)),
                ('changes', models.JSONField(default=dict)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('invoice', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='events', to='fiscal_invoices.fiscalinvoice')),
                ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
            options={'ordering': ('-id',)},
        ),
    ]
