from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('payment_orders', '0002_fiscal_payment_policy')]
    operations = [
        migrations.CreateModel(
            name='PaymentHolidayYear',
            fields=[
                ('year', models.PositiveSmallIntegerField(primary_key=True, serialize=False)),
                ('holidays', models.JSONField()),
                ('source', models.CharField(default='BRASILAPI', max_length=40)),
                ('synced_at', models.DateTimeField()),
            ],
            options={'constraints': [models.CheckConstraint(condition=models.Q(year__gte=2024, year__lte=2199),
                                                             name='op_holiday_year_range')]},
        ),
    ]
