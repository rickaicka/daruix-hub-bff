from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('memorando_remessas', '0013_alter_shipmentmemoinvoice_access_key')]
    operations = [
        migrations.AddField(
            model_name='shipmentmemoinvoice', name='issue_date',
            field=models.DateField(null=True, blank=True),
        ),
    ]
