from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('fiscal_invoices', '0001_initial'),
        ('payment_orders', '0001_initial'),
    ]
    operations = [
        migrations.CreateModel(
            name='PaymentInvoiceAllocation',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('legacy_invoice_id', models.PositiveIntegerField(blank=True, null=True)),
                ('legacy_pc', models.CharField(blank=True, default='', max_length=20)),
                ('legacy_oc_code', models.PositiveIntegerField(blank=True, null=True)),
                ('amount', models.DecimalField(decimal_places=2, max_digits=16)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('payment_order', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='invoice_allocations', to='payment_orders.paymentorder')),
                ('invoice', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='payment_allocations', to='fiscal_invoices.fiscalinvoice')),
                ('created_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='payment_invoice_allocations_created', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'ordering': ('id',),
                'constraints': [
                    models.CheckConstraint(
                        condition=(models.Q(invoice__isnull=False, legacy_invoice_id__isnull=True,
                                            legacy_pc='', legacy_oc_code__isnull=True)
                                   | (models.Q(invoice__isnull=True, legacy_invoice_id__isnull=False,
                                               legacy_invoice_id__gt=0, legacy_invoice_id__lte=2147483647,
                                               legacy_oc_code__isnull=False, legacy_oc_code__gt=0,
                                               legacy_oc_code__lte=2147483647) & ~models.Q(legacy_pc=''))),
                        name='pia_exactly_one_nf_source',
                    ),
                    models.CheckConstraint(condition=models.Q(amount__gt=0), name='pia_positive_amount'),
                    models.UniqueConstraint(fields=['payment_order', 'invoice'], condition=models.Q(invoice__isnull=False), name='pia_unique_hub_nf'),
                    models.UniqueConstraint(fields=['payment_order', 'legacy_invoice_id'], condition=models.Q(legacy_invoice_id__isnull=False), name='pia_unique_legacy_nf'),
                ],
            },
        ),
    ]
