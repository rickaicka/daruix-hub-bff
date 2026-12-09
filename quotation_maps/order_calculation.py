"""Commercial OC totals, not a tax determination engine. JSON snapshots are immutable.
Rates are percentages (up to four decimal places), supplied by the user.
Round each base and each tax to cents, HALF_UP, consistent with Hub monetary totals.
"""
from decimal import Decimal, ROUND_HALF_UP, localcontext

CENT = Decimal("0.01")
ZERO = Decimal(0)
RATE_FIELDS = ("icms_rate", "ipi_rate")


def decimal(value):
    return Decimal(str(value if value is not None and value != "" else 0))


def cents(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def declared_rate(value):
    """None means not declared; zero is an explicit declaration."""
    return None if value is None or str(value).strip() == "" else str(decimal(value))


def line_amounts(quantity, unit_price, period=1, icms_rate=0, ipi_rate=0):
    with localcontext() as ctx:
        ctx.prec = 64
        base = cents(decimal(quantity) * decimal(unit_price) * decimal(period or 1))
        icms, ipi = decimal(icms_rate), decimal(ipi_rate)
        if any(not r.is_finite() or r < 0 or r > 100 for r in (icms, ipi)):
            raise ValueError("Alíquota fora do intervalo de 0 a 100%.")
        return dict(total=str(base), icms_rate=declared_rate(icms_rate), ipi_rate=declared_rate(ipi_rate),
                    icms_value=str(cents(base * icms / 100)),
                    ipi_value=str(cents(base * ipi / 100)))


def order_amounts(lines, terms, *, per_item=True):
    with localcontext() as ctx:
        ctx.prec = 64
        subtotal = sum((decimal(line["total"]) for line in lines), ZERO)
        if per_item:
            ipi = sum((decimal(line.get("ipi_value")) for line in lines), ZERO)
            icms = sum((decimal(line.get("icms_value")) for line in lines), ZERO)
        else:
            ipi, icms = decimal(terms.get("ipi")), decimal(terms.get("icms"))
        total = subtotal + ipi + decimal(terms.get("freight")) + decimal(terms.get("other")) - decimal(terms.get("discount"))
        if total < 0 or total >= Decimal(10) ** 32:
            raise ValueError("Total da OC inválido. Confira os valores.")
        return {"subtotal": str(cents(subtotal)), "ipi": str(cents(ipi)), "icms": str(cents(icms)),
                "calculation_version": "ITEM_TAX_V1" if per_item else "HEADER_TAX_V1"}, cents(total)
