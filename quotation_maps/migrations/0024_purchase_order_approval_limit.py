from django.db import migrations, models
import django.db.models.deletion as deletion


class Migration(migrations.Migration):
    dependencies = [('quotation_maps', '0023_purchase_order_changes')]
    operations = [
        migrations.AddField('purchaseorderchange', 'proposed', models.JSONField(null=True, blank=True)),
        migrations.AddField('purchaseorderchange', 'approval_limit_used', models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)),
        migrations.AddField('purchaseorderchange', 'revision_delta', models.DecimalField(max_digits=34, decimal_places=2, null=True, blank=True)),
        migrations.AddField('purchaseorderchange', 'final_decided_by', models.ForeignKey(null=True, blank=True, on_delete=deletion.PROTECT, related_name='+', to='accounts.user')),
        migrations.AddField('purchaseorderchange', 'final_decided_at', models.DateTimeField(null=True, blank=True)),
        migrations.AddField('purchaseorderchange', 'final_decision_note', models.TextField(blank=True, default=''), preserve_default=False),
        migrations.AlterField('purchaseorderchange', 'status', models.CharField(max_length=12, choices=[('PENDING','Aguardando aprovação'),('APPROVED','Alteração autorizada'),('REVIEW','Aguardando aprovação da revisão'),('REJECTED','Reprovada'),('CANCELLED','Cancelada'),('APPLIED','Concluída')], default='PENDING')),
        migrations.RemoveConstraint('purchaseorderchange', 'unique_open_oc_change'),
        migrations.AddConstraint('purchaseorderchange', models.UniqueConstraint(fields=['order'], condition=models.Q(status__in=['PENDING','APPROVED','REVIEW']), name='unique_open_oc_change')),
    ]
