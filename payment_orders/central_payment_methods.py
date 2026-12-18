"""Explicit legacy payment flag contract for the central ledger.

Historic flags may be empty or combined. New Hub requests require exactly
one choice. Do not infer a bank destination from a payment flag.
"""

METHODS = {
    'CHEQUE': 'cheque',
    'CARTAO_DE_CREDITO': 'cartaoDeCredito',
    'DUPLICATA': 'duplicata',
    'DEPOSITO': 'deposito',
    'DINHEIRO': 'dinheiro',
    'DEBITO_CC': 'debitoCC',
    'DDA': 'dda',
    'PIX': 'pix',
}
ALL_FLAGS = tuple(METHODS.values())


def selected_methods(flags):
    """Accept actual booleans only; preserve any historic combination."""
    return [method for method, column in METHODS.items() if flags.get(column) is True]
