from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("budgeting", "0026_budget_item_subtotal_override")]

    operations = [
        migrations.RemoveField(model_name="servicecomposition", name="group"),
        migrations.DeleteModel(name="ServiceCompositionGroup"),
    ]
