from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('payment_orders', '0001_initial'),
        ('quotation_maps', '0025_initial_revision_zero'),
    ]
    operations = [
        migrations.CreateModel(
            name='PurchaseOrderPaymentResponsibility',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('responsibility', models.CharField(choices=[('DARUIX', 'Daruix'), ('CLIENT', 'Cliente')], max_length=10)),
                ('confirmed_at', models.DateTimeField(auto_now=True)),
                ('confirmed_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ('purchase_order', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='payment_responsibility', to='quotation_maps.purchaseorder')),
            ],
            options={'constraints': [models.CheckConstraint(condition=models.Q(responsibility__in=['DARUIX', 'CLIENT']), name='op_valid_oc_responsibility')]},
        ),
        migrations.CreateModel(
            name='PaymentCalendarDay',
            fields=[
                ('date', models.DateField(primary_key=True, serialize=False)),
                ('is_business_day', models.BooleanField()),
                ('confirmed_at', models.DateTimeField(auto_now=True)),
                ('confirmed_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name='FiscalPaymentBatch',
            fields=[
                ('request_id', models.UUIDField(primary_key=True, serialize=False)),
                ('fingerprint', models.CharField(max_length=64)),
                ('order_ids', models.JSONField(default=list)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
