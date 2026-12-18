"""Allow null historic payers confirmed by the read-only Access preflight.

The existing Access table declares pagador Required, but the full snapshot
contains records with NULL in that column. Do not invent or rewrite a payer.
New operational writes will enforce the rule at the later cutover.
"""
from django.db import migrations


class Migration(migrations.Migration):
    atomic = True
    dependencies = [('payment_orders', '0008_central_financial_ledger')]
    operations = [
        migrations.RunSQL(
            sql='ALTER TABLE financeiro."T_LANÇAMENTOS" ALTER COLUMN "pagador" DROP NOT NULL;',
            reverse_sql='ALTER TABLE financeiro."T_LANÇAMENTOS" ALTER COLUMN "pagador" SET NOT NULL;',
        ),
    ]
