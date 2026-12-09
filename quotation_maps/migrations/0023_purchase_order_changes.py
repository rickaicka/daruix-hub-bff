from django.db import migrations, models
import django.db.models.deletion as deletion


class Migration(migrations.Migration):
    dependencies = [('quotation_maps', '0022_purchase_order_menu')]
    operations = [
        migrations.AddField('purchaseorder', 'revision', models.PositiveIntegerField(default=1)),
        migrations.CreateModel(name='PurchaseOrderChange', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('status', models.CharField(max_length=12, choices=[('PENDING','Aguardando aprovação'),('APPROVED','Alteração autorizada'),('REJECTED','Reprovada'),('CANCELLED','Cancelada'),('APPLIED','Concluída')], default='PENDING')),
            ('reason', models.TextField()), ('decision_note', models.TextField(blank=True)),
            ('base_revision', models.PositiveIntegerField()), ('before', models.JSONField()),
            ('after', models.JSONField(null=True, blank=True)),
            ('previous_pdf', models.BinaryField(null=True, editable=False)), ('revised_pdf', models.BinaryField(null=True, editable=False)),
            ('requested_at', models.DateTimeField(auto_now_add=True)), ('decided_at', models.DateTimeField(null=True, blank=True)), ('applied_at', models.DateTimeField(null=True, blank=True)),
            ('order', models.ForeignKey(on_delete=deletion.PROTECT, related_name='change_requests', to='quotation_maps.purchaseorder')),
            ('requester', models.ForeignKey(on_delete=deletion.PROTECT, related_name='+', to='accounts.user')),
            ('cancelled_at', models.DateTimeField(null=True, blank=True)),
            ('cancelled_by', models.ForeignKey(null=True, blank=True, on_delete=deletion.PROTECT, related_name='+', to='accounts.user')),
            ('decided_by', models.ForeignKey(null=True, blank=True, on_delete=deletion.PROTECT, related_name='+', to='accounts.user')),
        ], options={'ordering':['-id']}),
        migrations.AddConstraint('purchaseorderchange', models.UniqueConstraint(fields=['order'], condition=models.Q(status__in=['PENDING','APPROVED']), name='unique_open_oc_change')),
    ]
