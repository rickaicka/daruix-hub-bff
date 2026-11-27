from django.db import migrations


def preserve_missing_contacts(apps, schema_editor):
    Supplier = apps.get_model("quotation_maps", "Supplier")
    suppliers = Supplier.objects.using(schema_editor.connection.alias)
    for supplier in suppliers.exclude(supplier_name="").only("pk", "contact", "supplier_name").iterator():
        if not (supplier.contact or "").strip() and supplier.supplier_name.strip():
            suppliers.filter(pk=supplier.pk).update(contact=supplier.supplier_name.strip())


class Migration(migrations.Migration):
    dependencies = [("quotation_maps", "0015_supplier_name")]
    operations = [
        migrations.RunPython(preserve_missing_contacts, migrations.RunPython.noop),
        migrations.RemoveField(model_name="supplier", name="supplier_name"),
    ]
