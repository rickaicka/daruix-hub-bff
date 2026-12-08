from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("quotation_maps", "0018_purchaseorderdocument")]
    operations = [
        migrations.AddField(model_name="supplier", name="address_details",
                            field=models.JSONField(default=dict, blank=True)),
    ]
