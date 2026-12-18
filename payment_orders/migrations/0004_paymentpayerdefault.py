from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('payment_orders', '0003_paymentholidayyear'),
        ('commercial', '0010_proposal_commercial_details'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [migrations.CreateModel(
        name='PaymentPayerDefault',
        fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('pc', models.CharField(blank=True, max_length=20, null=True, unique=True)),
            ('party', models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to='commercial.party')),
            ('payer', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='payment_orders.payer')),
            ('updated_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ('updated_at', models.DateTimeField(auto_now=True)),
        ],
        options={'constraints': [models.CheckConstraint(
            condition=(models.Q(pc__isnull=False, party__isnull=True) & ~models.Q(pc='')) |
                      models.Q(pc__isnull=True, party__isnull=False), name='op_payer_default_one_scope')]},
    )]
