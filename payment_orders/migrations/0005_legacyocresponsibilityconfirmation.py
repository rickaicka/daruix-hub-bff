from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('payment_orders', '0004_paymentpayerdefault'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [migrations.CreateModel(
        name='LegacyOCResponsibilityConfirmation',
        fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('legacy_oc_code', models.PositiveIntegerField()),
            ('pc', models.CharField(max_length=20)),
            ('revision', models.PositiveIntegerField()),
            ('responsibility', models.CharField(choices=[('DARUIX', 'Daruix'), ('CLIENT', 'Cliente')], max_length=10)),
            ('source_snapshot', models.JSONField()),
            ('source_fingerprint', models.CharField(max_length=64)),
            ('reason', models.TextField(max_length=2000)),
            ('confirmed_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ('confirmed_at', models.DateTimeField(auto_now_add=True)),
        ],
        options={'constraints': [
            models.UniqueConstraint(fields=('legacy_oc_code', 'revision'), name='op_legacy_oc_resp_revision'),
            models.CheckConstraint(condition=models.Q(revision__gte=1, legacy_oc_code__gte=1), name='op_legacy_oc_resp_positive'),
            models.CheckConstraint(condition=models.Q(responsibility__in=['DARUIX', 'CLIENT']), name='op_legacy_oc_resp_valid'),
        ]},
    )]
