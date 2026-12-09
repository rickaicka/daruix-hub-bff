"""Alçada financeira de uma revisão, em BRL (não é o valor integral da OC)."""
from decimal import Decimal, localcontext


def revision_impact(current_total, proposed_total, limit):
    with localcontext() as ctx:
        ctx.prec = 48
        delta = abs(Decimal(str(proposed_total)) - Decimal(str(current_total)))
        allowed = max(Decimal('0.00'), Decimal(str(limit or 0)))
        return delta, allowed, delta > allowed
