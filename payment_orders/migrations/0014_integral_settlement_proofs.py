"""Require declared proof values before the single integral settlement."""
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

GUARD = """
LOCK TABLE public.payment_orders_central_settlement,
           public.payment_orders_central_proof IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.payment_orders_central_settlement)
       OR EXISTS (SELECT 1 FROM public.payment_orders_central_proof) THEN
        RAISE EXCEPTION 'Financeiro: migracao bloqueada; existem baixas ou comprovantes Hub a conciliar.';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [('payment_orders', '0013_central_order_proofs'),
                    migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    atomic = True
    operations = [
        migrations.RunSQL(GUARD, migrations.RunSQL.noop),
        migrations.AddField('centralpaymentorderproof', 'request', models.ForeignKey(
            on_delete=django.db.models.deletion.PROTECT, related_name='proofs',
            to='payment_orders.centralpaymentorderrequest')),
        migrations.AddField('centralpaymentorderproof', 'amount',
                            models.DecimalField(max_digits=16, decimal_places=2)),
        migrations.AddField('centralpaymentorderproof', 'order_revision', models.PositiveIntegerField()),
        migrations.AddField('centralpaymentorderproof', 'voided_at', models.DateTimeField(null=True, blank=True)),
        migrations.AddField('centralpaymentorderproof', 'voided_by', models.ForeignKey(
            on_delete=django.db.models.deletion.PROTECT, related_name='voided_central_payment_order_proofs',
            to=settings.AUTH_USER_MODEL, null=True, blank=True)),
        migrations.AddField('centralpaymentorderproof', 'void_reason', models.TextField(blank=True, default='')),
        migrations.AlterField('centralpaymentorderproof', 'settlement', models.ForeignKey(
            on_delete=django.db.models.deletion.PROTECT, related_name='proofs',
            to='payment_orders.centralpaymentordersettlement', null=True, blank=True)),
        migrations.AddConstraint('centralpaymentorderproof', models.CheckConstraint(
            condition=models.Q(amount__gt=0), name='op_central_proof_amount_positive')),
        migrations.AddConstraint('centralpaymentorderproof', models.CheckConstraint(
            condition=models.Q(order_revision__gte=1), name='op_central_proof_order_revision')),
        migrations.AddConstraint('centralpaymentorderproof', models.CheckConstraint(
            condition=(models.Q(voided_at__isnull=True, voided_by__isnull=True, void_reason='') |
                       (models.Q(voided_at__isnull=False, voided_by__isnull=False, settlement__isnull=True)
                        & ~models.Q(void_reason=''))), name='op_central_proof_void_state')),
        migrations.RunSQL(migrations.RunSQL.noop, GUARD),
    ]
