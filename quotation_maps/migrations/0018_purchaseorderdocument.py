from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("quotation_maps", "0017_supplier_rg")]
    operations = [migrations.CreateModel(
        name="PurchaseOrderDocument",
        fields=[("order", models.OneToOneField(on_delete=models.CASCADE, primary_key=True,
                                               serialize=False, to="quotation_maps.purchaseorder")),
                ("content", models.BinaryField(editable=False))],
    )]
