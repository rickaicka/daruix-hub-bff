from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('memorando_remessas', '0014_invoice_issue_date')]
    operations = [
        migrations.AddField(
            model_name='shipmentmemofile',
            name='invoice',
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE,
                related_name='original_attachment', to='memorando_remessas.shipmentmemoinvoice'),
        ),
    ]
