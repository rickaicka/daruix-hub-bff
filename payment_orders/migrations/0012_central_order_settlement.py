"""Audited payment records; no mutations to the official ledger."""

import django.db.models.deletion
from django.db import migrations, models


FORWARD = "REVOKE ALL ON public.payment_orders_central_settlement FROM PUBLIC;"
REVERSE = """
LOCK TABLE public.payment_orders_central_order_event, public.payment_orders_central_settlement
IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.payment_orders_central_settlement)
       OR EXISTS (SELECT 1 FROM public.payment_orders_central_order_event WHERE action='SETTLED') THEN
        RAISE EXCEPTION 'Financeiro: rollback bloqueado; existe historico de baixas.';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    atomic = True

    dependencies = [
        ('payment_orders', '0011_central_order_workflow'),
    ]

    operations = [
        migrations.AlterField(
            model_name='centralpaymentorderevent',
            name='action',
            field=models.CharField(choices=[('CREATED', 'Criação'), ('UPDATED', 'Edição'), ('APPROVED', 'Aprovação'), ('REJECTED', 'Reprovação'), ('SETTLED', 'Baixa de pagamento')], max_length=10),
        ),
        migrations.CreateModel(
            name='CentralPaymentOrderSettlement',
            fields=[
                ('settlement_id', models.UUIDField(primary_key=True, serialize=False)),
                ('amount', models.DecimalField(decimal_places=2, max_digits=16)),
                ('paid_on', models.DateField()),
                ('fingerprint', models.CharField(max_length=64)),
                ('event', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='settlement', to='payment_orders.centralpaymentorderevent')),
            ],
            options={
                'db_table': 'payment_orders_central_settlement',
                'constraints': [models.CheckConstraint(condition=models.Q(('amount__gt', 0)), name='op_central_settlement_positive'), models.CheckConstraint(condition=models.Q(('fingerprint__regex', '^[0-9a-f]{64}$')), name='op_central_settlement_fingerprint')],
            },
        ),
        migrations.RunSQL(FORWARD, REVERSE),
    ]
