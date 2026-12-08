import re


def normalizar_documento(valor):
    return re.sub(r'[./\s-]', '', valor or '').upper()


def documento_valido(valor):
    doc = normalizar_documento(valor)
    if not doc:
        return not (valor or '').strip()
    if len(set(doc)) == 1:
        return False
    if re.fullmatch(r'[0-9]{11}', doc):
        pesos = list(range(11, 1, -1))
    elif re.fullmatch(r'[A-Z0-9]{12}[0-9]{2}', doc):
        pesos = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    else:
        return False
    for base, pesos_dv, esperado in [(doc[:-2], pesos[1:], doc[-2]), (doc[:-1], pesos, doc[-1])]:
        resto = sum((ord(c) - 48) * p for c, p in zip(base, pesos_dv)) % 11
        if int(esperado) != (0 if resto < 2 else 11 - resto):
            return False
    return True
