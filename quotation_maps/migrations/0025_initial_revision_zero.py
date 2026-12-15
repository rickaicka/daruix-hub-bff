from django.db import migrations, models
from django.db.models import F


def renumber(apps, schema_editor):
    Order = apps.get_model('quotation_maps', 'PurchaseOrder')
    Change = apps.get_model('quotation_maps', 'PurchaseOrderChange')
    Document = apps.get_model('quotation_maps', 'PurchaseOrderDocument')
    db = schema_editor.connection.alias
    orders = Order.objects.using(db)
    changes = Change.objects.using(db)
    if orders.filter(revision=0).exists() or changes.filter(base_revision=0).exists():
        raise RuntimeError('OCs com revisão zero já existentes: audite antes de migrar.')
    # PDF emitido é evidência imutável; sinalizar numeração anterior, sem renderizar novamente.
    Document.objects.using(db).filter(order__revision__gt=1).update(legacy_revision_numbering=True)
    changes.filter(base_revision__gt=1, previous_pdf__isnull=False).update(previous_pdf_legacy_numbering=True)
    changes.filter(revised_pdf__isnull=False).update(revised_pdf_legacy_numbering=True)
    # Alterações pendentes dependem da igualdade exata entre before e snapshot(order).
    # Migrar todos os números estruturados juntos, sem tocar em valores, alçadas ou IDs.
    for c in changes.only('pk', 'base_revision', 'before', 'after', 'proposed').iterator(chunk_size=500):
        updates = {'base_revision': c.base_revision - 1}
        for field in ('before', 'after', 'proposed'):
            value = getattr(c, field)
            if isinstance(value, dict) and 'revision' in value:
                revision = value['revision']
                if type(revision) is not int or revision < 1:
                    raise RuntimeError(f'Revisão inválida no snapshot da alteração {c.pk}: {field}')
                updates[field] = dict(value, revision=revision - 1)
        changes.filter(pk=c.pk).update(**updates)
    orders.update(revision=F('revision') - 1)


class Migration(migrations.Migration):
    dependencies = [('quotation_maps', '0024_purchase_order_approval_limit')]
    operations = [
        migrations.AddField('purchaseorderdocument', 'legacy_revision_numbering', models.BooleanField(default=False)),
        migrations.AddField('purchaseorderchange', 'previous_pdf_legacy_numbering', models.BooleanField(default=False)),
        migrations.AddField('purchaseorderchange', 'revised_pdf_legacy_numbering', models.BooleanField(default=False)),
        migrations.AlterField('purchaseorder', 'revision', models.PositiveIntegerField(default=0)),
        migrations.RunPython(renumber),
    ]
