from django.db import migrations, models
import django.db.models.deletion as deletion


def populate(apps, schema_editor):
    Order = apps.get_model('quotation_maps', 'PurchaseOrder')
    db = schema_editor.connection.alias
    for order in Order.objects.using(db).select_related('quotation_map__requisition').iterator(chunk_size=500):
        order.proposal_id = order.quotation_map.requisition.proposal_id
        order.issuer_id = order.quotation_map.buyer_id
        order.save(using=db, update_fields=['proposal', 'issuer'])


class Migration(migrations.Migration):
    dependencies = [('quotation_maps', '0020_quotationmap_labor_contract'), ('commercial', '0010_proposal_commercial_details')]
    operations = [
        migrations.AddField('purchaseorder', 'proposal', models.ForeignKey(null=True, on_delete=deletion.PROTECT, related_name='purchase_orders', to='commercial.proposal')),
        migrations.AddField('purchaseorder', 'issuer', models.ForeignKey(null=True, blank=True, on_delete=deletion.SET_NULL, related_name='purchase_orders_issued', to='accounts.user')),
        migrations.AddField('purchaseorder', 'origin', models.CharField(max_length=20, choices=[('QUOTATION_MAP', 'Mapa de Cotação'), ('MANUAL', 'Avulsa')], default='QUOTATION_MAP', db_index=True)),
        migrations.RunPython(populate, migrations.RunPython.noop),
        migrations.AlterField('purchaseorder', 'proposal', models.ForeignKey(on_delete=deletion.PROTECT, related_name='purchase_orders', to='commercial.proposal')),
        migrations.AlterField('purchaseorder', 'quotation_map', models.ForeignKey(null=True, blank=True, on_delete=deletion.PROTECT, related_name='orders', to='quotation_maps.quotationmap')),
        migrations.AddConstraint('purchaseorder', models.CheckConstraint(condition=(models.Q(origin='MANUAL', quotation_map__isnull=True) | models.Q(origin='QUOTATION_MAP', quotation_map__isnull=False)), name='oc_origin_matches_map')),
    ]
