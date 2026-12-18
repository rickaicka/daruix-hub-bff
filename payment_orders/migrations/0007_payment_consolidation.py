from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('payment_orders', '0006_legacyinvoicebalanceconfirmation')]
    operations = [
        migrations.CreateModel(name='PaymentConsolidationRun', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('reference_date', models.DateField(db_index=True)),
            ('started_at', models.DateTimeField()),
            ('finished_at', models.DateTimeField()),
            ('legacy_count', models.PositiveIntegerField()),
            ('hub_count', models.PositiveIntegerField()),
            ('legacy_scanned', models.PositiveIntegerField()),
        ]),
        migrations.CreateModel(name='ConsolidatedPaymentOrder', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('origin', models.CharField(choices=[('LEGACY', 'Access'), ('HUB', 'Hub')], max_length=6)),
            ('source_id', models.PositiveBigIntegerField()),
            ('pc', models.CharField(blank=True, db_index=True, max_length=255)),
            ('kind', models.CharField(blank=True, max_length=255)),
            ('payload', models.JSONField()),
            ('run', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='payment_orders.paymentconsolidationrun')),
        ], options={'constraints': [
            models.UniqueConstraint(fields=('origin', 'source_id'), name='op_consolidated_source_identity'),
            models.CheckConstraint(condition=models.Q(origin__in=['LEGACY', 'HUB'], source_id__gt=0),
                                   name='op_consolidated_source_valid'),
        ]}),
    ]
