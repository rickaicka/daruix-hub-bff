from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('payment_orders', '0005_legacyocresponsibilityconfirmation'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [migrations.CreateModel(
        name='LegacyInvoiceBalanceConfirmation',
        fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('legacy_invoice_id', models.PositiveIntegerField()),
            ('pc', models.CharField(max_length=20)),
            ('legacy_oc_code', models.PositiveIntegerField()),
            ('revision', models.PositiveIntegerField()),
            ('responsibility', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='payment_orders.legacyocresponsibilityconfirmation')),
            ('source_snapshot', models.JSONField()),
            ('source_fingerprint', models.CharField(max_length=64)),
            ('invoice_amount', models.DecimalField(max_digits=16, decimal_places=2)),
            ('previously_paid', models.DecimalField(max_digits=16, decimal_places=2)),
            ('hub_reserved_at_confirmation', models.DecimalField(max_digits=16, decimal_places=2)),
            ('reason', models.TextField(max_length=2000)),
            ('confirmed_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ('confirmed_at', models.DateTimeField(auto_now_add=True)),
        ],
        options={'constraints': [
            models.UniqueConstraint(fields=('legacy_invoice_id', 'revision'), name='op_legacy_nf_balance_revision'),
            models.CheckConstraint(condition=models.Q(legacy_invoice_id__gte=1, legacy_oc_code__gte=1, revision__gte=1), name='op_legacy_nf_balance_positive'),
            models.CheckConstraint(condition=models.Q(invoice_amount__gt=0, previously_paid__gte=0, hub_reserved_at_confirmation__gte=0, invoice_amount__gte=models.F('previously_paid') + models.F('hub_reserved_at_confirmation')), name='op_legacy_nf_balance_amounts'),
        ]},
    )]
