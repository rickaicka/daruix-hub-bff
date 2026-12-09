"""Ordenação alfabética estável do catálogo combinado de OCs."""
from unicodedata import normalize, combining


def catalog_sort_key(entry):
    name, kind, pk = entry
    folded = name.strip().casefold()
    primary = ''.join(ch for ch in normalize('NFKD', folded) if not combining(ch))
    # Desempate determinístico, inclusive IDs iguais entre os catálogos.
    return primary, folded, kind, pk
