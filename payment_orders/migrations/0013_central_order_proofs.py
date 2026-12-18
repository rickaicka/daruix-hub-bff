"""Proof links only; preserve the official ledger and attachment rows."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


FORWARD = """
ALTER TABLE public.payment_orders_central_proof
ADD CONSTRAINT op_central_proof_attachment_fk
FOREIGN KEY (attachment_id) REFERENCES financeiro.payment_order_attachments(id) ON DELETE RESTRICT;
REVOKE ALL ON public.payment_orders_central_proof FROM PUBLIC;
"""
REVERSE = """
LOCK TABLE public.payment_orders_central_proof IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.payment_orders_central_proof) THEN
        RAISE EXCEPTION 'Financeiro: rollback bloqueado; existem comprovantes de baixas.';
    END IF;
END;
$$;
ALTER TABLE public.payment_orders_central_proof DROP CONSTRAINT op_central_proof_attachment_fk;
"""


class Migration(migrations.Migration):
    atomic = True

    dependencies = [
        ('payment_orders', '0012_central_order_settlement'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='CentralPaymentOrderProof',
            fields=[
                ('upload_id', models.UUIDField(primary_key=True, serialize=False)),
                ('attachment_id', models.PositiveBigIntegerField(unique=True)),
                ('attachment_fingerprint', models.CharField(max_length=64)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('settlement', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='proofs', to='payment_orders.centralpaymentordersettlement')),
                ('uploader', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='central_payment_order_proofs', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'db_table': 'payment_orders_central_proof',
                'constraints': [models.CheckConstraint(condition=models.Q(('attachment_id__gt', 0)), name='op_central_proof_positive'), models.CheckConstraint(condition=models.Q(('attachment_fingerprint__regex', '^[0-9a-f]{64}$')), name='op_central_proof_fingerprint')],
            },
        ),
        migrations.RunSQL(FORWARD, REVERSE),
    ]
