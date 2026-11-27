from django.db import migrations, models


def add_menu(apps, schema_editor):
    Module = apps.get_model("accounts", "HubModule")
    Menu = apps.get_model("accounts", "HubMenuItem")
    Permission = apps.get_model("accounts", "Permission")
    module = Module.objects.filter(slug__in=["gestao-administrativa", "cadastros"]).first()
    if not module:
        return
    sibling = Menu.objects.filter(module=module, route__endswith="/fornecedores-cotacao").first()
    parent = sibling.parent if sibling else None
    if not parent:
        parent, _ = Menu.objects.get_or_create(module=module, slug="cadastros-contratacao",
                                                defaults={"name": "Contratação", "favoritable": False})
    base = sibling.route.rsplit("/", 1)[0] if sibling else module.route.rstrip("/")
    item, _ = Menu.objects.get_or_create(slug="contratos-mao-de-obra", defaults={
        "module": module, "parent": parent, "name": "Contratos de mão de obra",
        "route": base + "/contratos-mao-de-obra", "icon": "description",
    })
    item.permissions.add(Permission.objects.get(code="quotation_map.manage"))


class Migration(migrations.Migration):
    dependencies = [("quotation_maps", "0012_tender_outcome_notification"),
                    ("commercial", "0010_proposal_commercial_details")]
    operations = [
        migrations.CreateModel(name="LaborContract", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("proposal", models.ForeignKey(to="commercial.proposal", on_delete=models.PROTECT)),
            ("supplier", models.ForeignKey(to="quotation_maps.supplier", on_delete=models.PROTECT)),
            ("number", models.CharField(max_length=100)),
            ("service", models.CharField(max_length=180)),
            ("scope", models.TextField(blank=True)),
            ("initial_amount", models.DecimalField(max_digits=18, decimal_places=2)),
            ("adjustments", models.JSONField(default=list, blank=True)),
            ("version", models.PositiveIntegerField(default=1)),
        ], options={"constraints": [models.UniqueConstraint(fields=["proposal", "number"], name="labor_contract_pc_number")]}),
        migrations.AddField(model_name="purchaseorder", name="labor_contract",
                            field=models.ForeignKey(to="quotation_maps.laborcontract", null=True, blank=True,
                                                    related_name="orders", on_delete=models.PROTECT)),
        migrations.RunPython(add_menu, migrations.RunPython.noop),
    ]
