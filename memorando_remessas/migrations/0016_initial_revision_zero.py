from django.db import migrations, models


def renumber(apps, schema_editor):
    Memo = apps.get_model('memorando_remessas', 'ShipmentMemo')
    History = apps.get_model('memorando_remessas', 'ShipmentMemoHistory')
    db = schema_editor.connection.alias
    memos = Memo.objects.using(db)
    if memos.filter(revision=0).exists():
        raise RuntimeError('Memorandos com revisão zero já existentes: audite antes de migrar.')
    # O menor número de cada família é atualizado primeiro para não colidir
    # com a restrição única (code, revision). IDs e vínculos não mudam.
    for pk, revision in memos.order_by('revision', 'pk').values_list('pk', 'revision').iterator(chunk_size=1000):
        memos.filter(pk=pk).update(revision=revision - 1)
    # Ajustar snapshots e preservar descrições anteriores como evidência de auditoria.
    for h in History.objects.using(db).all().iterator(chunk_size=500):
        updates = {}
        for field in ('before_data', 'after_data', 'metadata'):
            data = getattr(h, field)
            if not isinstance(data, dict):
                continue
            updated = dict(data)
            keys = ('new_revision_number', 'source_revision') if field == 'metadata' else ('revision',)
            for key in keys:
                value = updated.get(key)
                if type(value) is int and value > 0:
                    updated[key] = value - 1
            if updated != data:
                updates[field] = updated
        metadata = updates.get('metadata', h.metadata)
        if isinstance(metadata, dict) and h.action == 'REVISAO_CRIADA':
            # Apenas descrições geradas pelo sistema; preservar o texto anterior
            # em metadados de auditoria, sem reescrever observações de usuários.
            new_number = metadata.get('new_revision_number')
            source_number = metadata.get('source_revision')
            description = None
            if type(new_number) is int and metadata.get('new_revision_code'):
                description = f"Nova revisão criada: {metadata['new_revision_code']} - Rev. {new_number:02d}."
            elif type(source_number) is int and metadata.get('source_code'):
                current_number = memos.values_list('revision', flat=True).get(pk=h.shipment_memo_id)
                base = str(metadata['source_code']) + (f' - Rev. {source_number:02d}' if source_number else '')
                description = f'Rev. {current_number:02d} criada a partir de {base}.'
            if description is not None and description != h.description:
                updates['description'] = description
                updates['metadata'] = dict(metadata, description_before_revision_normalization=h.description)
        if updates:
            History.objects.using(db).filter(pk=h.pk).update(**updates)


class Migration(migrations.Migration):
    dependencies = [('memorando_remessas', '0015_invoice_original_attachment')]
    operations = [
        migrations.RemoveConstraint(model_name='shipmentmemo', name='memo_revision_gte_1'),
        migrations.AlterField(model_name='shipmentmemo', name='revision', field=models.PositiveSmallIntegerField(default=0, db_column='revisao', verbose_name='Revisão')),
        migrations.RunPython(renumber),
        migrations.AddConstraint(model_name='shipmentmemo', constraint=models.CheckConstraint(condition=models.Q(revision__gte=0), name='memo_revision_gte_0')),
    ]
