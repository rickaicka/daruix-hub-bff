from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("quotation_maps", "0014_contract_number_text")]
    operations = [
        migrations.AddField(model_name="supplier", name="supplier_name",
                            field=models.CharField(max_length=255, blank=True, default="")),
    ]
