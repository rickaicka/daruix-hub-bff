from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("quotation_maps", "0019_supplier_address_details")]
    operations = [
        migrations.AddField(
            model_name="quotationmap",
            name="labor_contract",
            field=models.ForeignKey("quotation_maps.LaborContract", blank=True, null=True,
                                    related_name="quotation_maps", on_delete=models.PROTECT),
        ),
    ]
