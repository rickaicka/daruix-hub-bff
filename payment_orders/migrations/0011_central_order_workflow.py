"""Workflow metadata and audit; no changes to official ledger rows."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


FORWARD = "REVOKE ALL ON public.payment_orders_central_order_event FROM PUBLIC;"
REVERSE = """
LOCK TABLE public.payment_orders_central_order_request, public.payment_orders_central_order_event
IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.payment_orders_central_order_event)
       OR EXISTS (SELECT 1 FROM public.payment_orders_central_order_request WHERE ledger_fingerprint <> '') THEN
        RAISE EXCEPTION 'Financeiro: rollback bloqueado; existe historico de fluxo central.';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    atomic = True

    dependencies = [
        ('payment_orders', '0010_central_payment_order_requests'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='CentralPaymentOrderEvent',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('revision', models.PositiveIntegerField()),
                ('action', models.CharField(choices=[('CREATED', 'Criação'), ('UPDATED', 'Edição'), ('APPROVED', 'Aprovação'), ('REJECTED', 'Reprovação')], max_length=10)),
                ('pc_before', models.CharField(max_length=50)),
                ('pc_after', models.CharField(max_length=50)),
                ('kind', models.CharField(max_length=10)),
                ('previous_status', models.CharField(blank=True, max_length=10)),
                ('status', models.CharField(max_length=10)),
                ('reason', models.TextField(blank=True)),
                ('changes', models.JSONField(default=dict)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'db_table': 'payment_orders_central_order_event',
                'ordering': ('-revision',),
            },
        ),
        migrations.AddField(
            model_name='centralpaymentorderrequest',
            name='first_approved_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='centralpaymentorderrequest',
            name='ledger_fingerprint',
            field=models.CharField(blank=True, default='', max_length=64),
        ),
        migrations.AddField(
            model_name='centralpaymentorderrequest',
            name='revision',
            field=models.PositiveIntegerField(default=1),
        ),
        migrations.AddField(
            model_name='centralpaymentorderrequest',
            name='workflow_status',
            field=models.CharField(choices=[('PENDING', 'Aguardando aprovação'), ('APPROVED', 'Aprovada'), ('REJECTED', 'Reprovada')], default='PENDING', max_length=10),
        ),
        migrations.AddConstraint(
            model_name='centralpaymentorderrequest',
            constraint=models.CheckConstraint(condition=models.Q(('revision__gte', 1)), name='op_central_revision_positive'),
        ),
        migrations.AddConstraint(
            model_name='centralpaymentorderrequest',
            constraint=models.CheckConstraint(condition=models.Q(('workflow_status__in', ['PENDING', 'APPROVED', 'REJECTED'])), name='op_central_status_valid'),
        ),
        migrations.AddConstraint(
            model_name='centralpaymentorderrequest',
            constraint=models.CheckConstraint(condition=models.Q(('ledger_fingerprint', ''), ('ledger_fingerprint__regex', '^[0-9a-f]{64}$'), _connector='OR'), name='op_central_ledger_fingerprint'),
        ),
        migrations.AddConstraint(
            model_name='centralpaymentorderrequest',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('workflow_status', 'APPROVED'), _negated=True), ('first_approved_at__isnull', False), _connector='OR'), name='op_central_approval_timestamp'),
        ),
        migrations.AddField(
            model_name='centralpaymentorderevent',
            name='actor',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='central_payment_order_events', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name='centralpaymentorderevent',
            name='request',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='workflow_events', to='payment_orders.centralpaymentorderrequest'),
        ),
        migrations.AddConstraint(
            model_name='centralpaymentorderevent',
            constraint=models.UniqueConstraint(fields=('request', 'revision'), name='op_central_event_revision'),
        ),
        migrations.AddConstraint(
            model_name='centralpaymentorderevent',
            constraint=models.CheckConstraint(condition=models.Q(('revision__gte', 1)), name='op_central_event_positive'),
        ),
        migrations.RunSQL(FORWARD, REVERSE),
    ]
