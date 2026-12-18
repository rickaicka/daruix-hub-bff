"""Idempotency and creator metadata for central OPs, not a second ledger."""
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


FORWARD = """
ALTER TABLE public.payment_orders_central_order_request
ADD CONSTRAINT op_central_request_ledger_fk
FOREIGN KEY (codconta) REFERENCES financeiro."T_LANÇAMENTOS" ("CODCONTA") ON DELETE RESTRICT;
REVOKE ALL ON public.payment_orders_central_order_request FROM PUBLIC;
"""

REVERSE = """
LOCK TABLE public.payment_orders_central_order_request IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.payment_orders_central_order_request) THEN
        RAISE EXCEPTION 'Financeiro: rollback bloqueado; existem solicitacoes de OP central.';
    END IF;
END;
$$;
ALTER TABLE public.payment_orders_central_order_request
DROP CONSTRAINT op_central_request_ledger_fk;
"""


class Migration(migrations.Migration):
    atomic = True
    dependencies = [
        ('payment_orders', '0009_preserve_legacy_null_payer'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name='CentralPaymentOrderRequest',
            fields=[
                ('request_id', models.UUIDField(primary_key=True, serialize=False)),
                ('codconta', models.PositiveIntegerField(unique=True)),
                ('fingerprint', models.CharField(max_length=64)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                            related_name='central_payment_order_requests',
                                            to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'db_table': 'payment_orders_central_order_request',
                'constraints': [
                    models.CheckConstraint(condition=models.Q(codconta__gt=0), name='op_central_request_positive'),
                    models.CheckConstraint(condition=models.Q(fingerprint__regex=r'^[0-9a-f]{64}$'),
                                           name='op_central_request_fingerprint'),
                ],
            },
        ),
        migrations.RunSQL(FORWARD, REVERSE),
    ]
