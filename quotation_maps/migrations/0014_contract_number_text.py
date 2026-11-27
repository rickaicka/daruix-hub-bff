from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("quotation_maps", "0013_labor_contract")]
    operations = [
        migrations.AlterField(model_name="laborcontract", name="number", field=models.TextField()),
    ]
