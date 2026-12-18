"""Complemento conservador para fotos de DANFE e documentos comerciais.

Não consulta URLs, não completa dígitos desconhecidos e não altera o arquivo
original. Recortes são tentativas de leitura, não fontes de valores presumidos.
"""
from memorando_remessas.services.nota_fiscal_runtime import ocr as _budgeted_ocr
import logging
import re
import time
import unicodedata
from decimal import Decimal, InvalidOperation

from .nota_fiscal_codigo import fiscal_key_fields

log = logging.getLogger(__name__)


def _normalize(text):
    return ''.join(c for c in unicodedata.normalize('NFD', text.upper())
                   if not unicodedata.combining(c))


def printed_keys(text):
    """Aceita bordas de tabela e rótulo OCR danificado, nunca dígitos corrigidos."""
    lines = _normalize(text or '').splitlines()
    keys = set()
    for i, line in enumerate(lines):
        # O rótulo precisa existir, mas o sufixo NF-E pode sofrer erro do OCR.
        label = re.search(r'\bCHAVE\s+DE\s+A(?:[CG]ESSO|COSSO)\b', line)
        if not label:
            continue
        tail = line[label.end():]
        rows = [tail] + [v for v in lines[i + 1:i + 4] if v.strip()][:1]
        for row in rows:
            # Uma única sequência, 44/50 dígitos completos, separadores visuais.
            for m in re.finditer(r'(?<!\d)(\d(?:[0-9 .\t]*\d)?)(?!\d)', row):
                key = re.sub(r'\D', '', m[1])
                if fiscal_key_fields(key):
                    keys.add(key)
    return keys


class PhotoOCR:
    """Orçamento total para o complemento, além do OCR legado."""
    def __init__(self, upload, seconds=25):
        from PIL import Image, ImageOps
        upload.seek(0)
        with Image.open(upload) as original:
            if original.width * original.height > 25_000_000:
                raise ValueError('Imagem muito grande.')
            self.gray = ImageOps.exif_transpose(original).convert('L')
        self.end = time.monotonic() + seconds

    def region(self, box, *, scale=4, angle=0, psm=6, sharpen=False, lang='por+eng'):
        from PIL import Image, ImageOps, ImageFilter
        import pytesseract
        remaining = self.end - time.monotonic()
        if remaining <= 0:
            return ''
        w, h = self.gray.size
        crop = self.gray.crop(tuple(round(v * (w if i % 2 == 0 else h)) for i, v in enumerate(box)))
        if angle:
            crop = crop.rotate(angle, Image.Resampling.BICUBIC, expand=True, fillcolor=200)
        crop = ImageOps.autocontrast(crop)
        scale = min(scale, 2600 / max(crop.size))
        crop = crop.resize((max(1, round(crop.width * scale)), max(1, round(crop.height * scale))), Image.Resampling.LANCZOS)
        if sharpen:
            crop = crop.filter(ImageFilter.UnsharpMask(2, 180, 1))
        crop = ImageOps.expand(crop, border=16, fill=255)
        try:
            return _budgeted_ocr(crop, lang=lang, config=f'--psm {psm}', timeout=max(.1, min(6, remaining)))
        except (RuntimeError, OSError):
            return ''


def recover_printed_keys(ocr, raw):
    keys = printed_keys(raw)
    if keys:
        return keys
    # DANFE costuma ter a chave no quadrante superior direito. Fotografias
    # podem conter fundo acima do papel, por isso há janelas sobrepostas.
    regions = [(.50, .23, .98, .32), (.55, .24, .96, .30),
               (.47, .08, .99, .23), (.47, .16, .99, .31),
               (.05, .02, .98, .20)]
    for box in regions:
        for angle in (0, -3, 3):
            keys.update(printed_keys(ocr.region(box, angle=angle)))
            if keys:
                return keys
    return keys


def _unique(values):
    values = {v for v in values if v not in (None, '')}
    return next(iter(values)) if len(values) == 1 else None


def _issuer_names(text, number=None):
    """Use issuer block, including OCR rows containing the actual NF number."""
    names = set()
    # REMETENTE remains readable even if DESTINATÁRIO is mangled.
    head = re.split(r'\bDESTINAT[ÁA]RIO\b|\bREMETENTE\b|\bTOMADOR\b|\bC[ÁA]LCULO\s+DO\s+IMPOSTO\b', text, maxsplit=1, flags=re.I)[0]
    for line in head.splitlines():
        line = line.strip(' |:;.-_')
        # Strip only a labeled NF number that agrees with the validated key.
        if number:
            suffix = re.search(r'\s+N(?:[º°O.]|[ÚU]MERO)\s*[:.]?\s*(\d[\d.]*)\b', line, re.I)
            if suffix and re.sub(r'\D', '', suffix[1]).lstrip('0') == str(number).lstrip('0'):
                line = line[:suffix.start()].rstrip(' |:;.-_')
        m = re.fullmatch(r'([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ .&\-]{3,90}\s+(?:LTDA\.?|EIRELI|S/A|S\.A\.))', line, re.I)
        if m and not re.search(r'RECEBEMOS|DESTINATARIO|TOMADOR|FATURA|RAZAO SOCIAL|RECEBEDOR', _normalize(m[1])):
            names.add(m[1].rstrip('.').strip())
    # Cabeçalho DANFE em duas colunas: a razão social pode continuar na
    # linha seguinte, enquanto o OCR intercala o título da coluna direita.
    for match in re.finditer(
            r'(?im)^\s*([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ .&-]{3,90})[ \t]+DANFE[ \t]*$'
            r'\n[ \t]*([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ .&-]{2,90}\b(?:LTDA\.?|EIRELI|S/A|S\.A\.)(?:[ \t]+ME)?)[ \t]+DOCUMENTO[ \t]+AUXILIAR\b',
            head):
        name = (match[1].strip() + ' ' + match[2].strip()).rstrip('.')
        if not re.search(r'RECEBEMOS|DESTINATARIO|TOMADOR|FATURA|RAZAO SOCIAL|RECEBEDOR', _normalize(name)):
            names.add(name)
    return names


def recover_danfe_issuer_spelling(result):
    """Reutiliza nome legível do cabeçalho sem inferir nova identidade fiscal.

    Somente corrige posições de caracteres anômalos. O restante do nome
    deve coincidir, e o mesmo cabeçalho deve conter o CNPJ da chave válida.
    Não faz novas passagens OCR nem consulta externa.
    """
    from .documento_emitente import documento_valido, normalizar_documento
    from .nota_fiscal_codigo import keys_from_text

    if result.get('source') != 'OCR':
        return result
    old = result.get('issuer_name') or ''
    noise = '[]{}|<>�'
    count = sum(c in noise for c in old)
    if not 1 <= count <= 3:
        return result
    key = fiscal_key_fields(result.get('access_key') or '')
    if not key or len(key['access_key']) != 44 or key['access_key'][20:22] != '55':
        return result
    doc = normalizar_documento(result.get('issuer_document'))
    if not doc or not documento_valido(doc) or doc != key['issuer_document']:
        return result
    if str(result.get('number') or '').lstrip('0') != key['number']:
        return result
    raw = result.get('raw_text') or ''
    keys = printed_keys(raw) | keys_from_text(raw)
    if keys - {key['access_key']} or any('mais de uma chave fiscal' in w.lower() for w in result.get('warnings', [])):
        return result
    # Aceita só uma letra ausente/trocada por ruído, ou um ruído a mais.
    # Não expande abreviações nem troca letras/dígitos previamente lidos.
    pattern = ''.join('[A-Z]?' if c in noise else re.escape(c)
                      for c in _normalize(old) if c.isalnum() or c in noise)
    # CNPJ com pontuação ou 14 dígitos isolados junto ao rótulo CNPJ.
    # Não contar os dígitos embutidos na própria chave de acesso como
    # segunda evidência de identidade.
    formatted_doc = (r'(?<!\d)' + doc[:2] + r'\s*\.\s*' + doc[2:5] + r'\s*\.\s*'
                     + doc[5:8] + r'\s*/\s*' + doc[8:12] + r'\s*-\s*' + doc[12:] + r'(?!\d)')
    bare_doc = r'(?<!\d)' + doc + r'(?!\d)'
    candidates = {}
    for reading in re.split(r'(?m)^--- OCR alternativo ---[ \t]*$', raw):
        # Não tratar recortes de total/data como se fossem o emitente.
        reading = re.split(r'(?m)^--- OCR[^\n]*---[ \t]*$', reading, maxsplit=1)[0]
        head = re.split(r'\bDESTINAT[ÁA]RIO\b|\bREMETENTE\b|\bTOMADOR\b|'
                        r'\bTRANSPORTADOR\b|\bC[ÁA]LCULO\s+DO\s+IMPOSTO\b|\bDADOS DOS PRODUTOS\b',
                        reading, maxsplit=1, flags=re.I)[0]
        has_doc = bool(re.search(formatted_doc, head))
        if not has_doc:
            lines = head.splitlines()
            has_doc = any(re.search(bare_doc, line) and (
                'CNPJ' in _normalize(line) or (i > 0 and 'CNPJ' in _normalize(lines[i-1])))
                for i, line in enumerate(lines))
        if not has_doc:
            continue
        for name in _issuer_names(head, key['number']):
            if any(c in noise for c in name):
                continue
            normalized = ''.join(c for c in _normalize(name) if c.isalnum())
            if re.fullmatch(pattern, normalized):
                candidates.setdefault(normalized, set()).add(name)
    if len(candidates) == 1:
        result['issuer_name'] = sorted(next(iter(candidates.values())))[0]
        warnings = result.setdefault('warnings', [])
        warnings[:] = [w for w in warnings if not w.startswith('Razão social contém caracteres de OCR duvidosos')]
        warnings.append('Razão social: grafia recuperada no cabeçalho com CNPJ correspondente à chave. Confira antes de salvar.')
    return result


def _distance(a, b):
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        next_row = [i]
        for j, y in enumerate(b, 1):
            next_row.append(min(next_row[-1] + 1, row[j] + 1, row[j-1] + (x != y)))
        row = next_row
    return row[-1]


def _danfe_total_digits(text):
    """Candidate digits only, associated with the final TOTAL DA NOTA cell.

    A whole tax-table row is accepted only when the final label is the total
    and preceding monetary columns are present. No product/base/ICMS fallback.
    """
    values = set()
    lines = _normalize(text or '').splitlines()
    for i, line in enumerate(lines[:-1]):
        # Last column heading must end in TOTAL DA NOTA (OCR NA for DA).
        compact = re.sub(r'[^A-Z]', '', line)
        suffix = re.search(r'(?<![A-Z])([A-Z]{3,6})\s*TOTAL\s*[DN][AE]\s*NOTA[ |]*$', line)
        if not suffix or _distance(suffix[1], 'VALOR') > 3:
            continue
        row = next((x.strip(' |') for x in lines[i+1:i+3] if x.strip(' |')), '')
        if not re.fullmatch(r'[0-9.,|()\[\] \t]+', row):
            continue
        tokens = re.findall(r'\d+(?:[.,]\d+)*', row)
        if not tokens:
            continue
        # If other columns share the heading, require several other values.
        if len(compact) > 25 and len(tokens) < 3:
            continue
        last = tokens[-1]
        if re.fullmatch(r'\d{4,12}', last):
            values.add(last)
    return values


def _danfe_confirmed_total(raw, localized):
    """Explicit decimal first; recover missing separator only with agreement.

    Both full OCR and a separate crop must read the same full sequence in the
    total field. DANFE monetary cells print cents; the reconstruction is only
    a suggestion and the caller must flag it for human review.
    """
    direct = set().union(*(_danfe_total_values(x) for x in [raw, *localized]))
    if len(direct) == 1:
        return next(iter(direct)), False
    if direct:
        return None, False
    original = _danfe_total_digits(raw)
    crops = set().union(*(_danfe_total_digits(x) for x in localized))
    if len(original) == 1 and original == crops:
        digits = next(iter(original))
        return str((Decimal(digits) / 100).quantize(Decimal('.01'))), True
    return None, False


def _rental_receipt_names(text):
    """Extract only the company after 'recebemos de' in a rental receipt."""
    found = set()
    for line in text.splitlines():
        m = re.match(r'^\s*\|?\s*([A-Za-zÀ-ÿ]{7,12})[)\s]*\s+DE\s+(.+?\b(?:LTDA\.?|EIRELI|S/A|S\.A\.))(?=\s*[.,]?\s+A\s+\S{3,12}\s+DE\s+LOCA)', line, re.I)
        if m and _distance(_normalize(m[1]), 'RECEBEMOS') <= 3:
            name = m[2].strip(' .')
            if re.fullmatch(r'[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ .&\-]{5,90}', name):
                found.add(name)
    return found


def _danfe_total_values(text):
    # Do not take the first numeric cell of a merged tax-table row.
    lines = _normalize(text or '').splitlines()
    values = set()
    money = r'(?:\d{1,3}(?:\.\d{3})*,\d{2}|\d+[,.]\d{2})'
    for i, line in enumerate(lines):
        label = re.search(r'\bVALOR\s+TOTAL\s+D[AE]\s+NOTA\b', line)
        if not label:
            continue
        prefix = line[:label.start()].strip(' |:')
        tail = line[label.end():].strip(' |:')
        if tail:
            m = re.fullmatch(r'(?:R\$[ \t]*)?(' + money + r')', tail)
            if not m:
                continue
            raw = m[1]
        else:
            row = next((x.strip(' |') for x in lines[i+1:i+3] if x.strip(' |')), '')
            if prefix:
                if not re.fullmatch(r'[0-9.,|()\[\] \t]+', row):
                    continue
                tokens = re.findall(r'\d+(?:[.,]\d+)*', row)
                if len(tokens) < 2 or not re.fullmatch(money, tokens[-1]):
                    continue
                raw = tokens[-1]
            else:
                m = re.fullmatch(r'(?:R\$[ \t]*)?(' + money + r')', row)
                if not m:
                    continue
                raw = m[1]
        try:
            values.add(str(Decimal(raw.replace('.', '').replace(',', '.') if ',' in raw else raw).quantize(Decimal('.01'))))
        except InvalidOperation:
            pass
    return values


def _danfe_total(text):
    return _unique(_danfe_total_values(text))


def supplement_danfe(ocr, result, fields):
    """Só DANFE modelo 55 com chave fiscal íntegra; nunca supõe dia/valor."""
    from .nota_fiscal_reader import _fiscal_metadata
    key = fields['access_key']
    if len(key) != 44 or key[20:22] != '55':
        return result
    raw = result.get('raw_text', '')
    if not result.get('issuer_name'):
        # Reuse valid text before spending time on extra OCR. Never use the
        # customer block or a mismatched number on the same line.
        names = set()
        for reading in raw.split('--- OCR alternativo ---'):
            names.update(_issuer_names(reading, fields['number']))
        if not names:
            names = _issuer_names(ocr.region((.06, .21, .43, .31), scale=3), fields['number'])
        if not names:
            names = _issuer_names(ocr.region((.03, .06, .46, .23), scale=3), fields['number'])
        name = _unique(names)
        if name:
            result['issuer_name'] = name
    if not result.get('issue_date'):
        for box in ((.75, .34, .96, .39), (.68, .23, .98, .36), (.62, .10, .98, .28)):
            dates = []
            for psm in (11, 6):
                text = ocr.region(box, scale=4, psm=psm, sharpen=True)
                d = _fiscal_metadata(text).get('issue_date')
                if d and d.startswith(fields['year_month'] + '-'):
                    dates.append(d)
            d = _unique(dates)
            if d:
                result['issue_date'] = d
                break
    if result.get('total_value') in (None, '', '0.00', '0'):
        readings = []
        direct = _danfe_total_values(raw)
        if len(direct) == 1:
            result['total_value'] = next(iter(direct))
            return result
        # Process total before more broad fallback crops; total must carry its own label.
        for box in ((.77, .448, .96, .48), (.77, .445, .95, .485), (.65, .43, .96, .49), (.65, .30, .99, .45)):
            readings.append(ocr.region(box, scale=5, psm=6, lang='por'))
            value, reconstructed = _danfe_confirmed_total(raw, readings)
            if value is not None:
                result['total_value'] = value
                if reconstructed:
                    result.setdefault('warnings', []).append('Valor total: separador decimal reconstituído após duas leituras concordantes; confira os centavos no documento.')
                break
    return result


def confirm_rental_number(ocr, result):
    """Sem DV, exigir leitura do mesmo número em duas áreas independentes.

Não considera coincidência de sufixo uma confirmação, nem aceita inferências
pela quantidade de dígitos. Um número não confirmado fica para digitação.
    """
    from .nota_fiscal_reader import _rental_heading_numbers, _rental_receipt_numbers, _rental_written_amount
    if 'locação' not in result.get('description', '').lower():
        return result
    raw = result.get('raw_text', '')
    top = ocr.region((.02, .14, .99, .45), scale=3)
    # A zona do resumo contém o rótulo NÚMERO, não o número da OC.
    mid = ocr.region((.01, .34, .99, .49), scale=3)
    # A zona do canhoto contém uma segunda impressão da mesma identificação.
    bottom = ocr.region((.72, .76, .99, .96), scale=4)
    first = _rental_heading_numbers(top) | _rental_heading_numbers(mid)
    second = _rental_receipt_numbers(bottom)
    # Aproveitar também as áreas semânticas quando o OCR integral preserva
    # o separador entre corpo e canhoto, inclusive em fotos bem enquadradas.
    for reading in raw.split('--- OCR alternativo ---'):
        parts = re.split(r'NAO\s+VALE\s+COMO\s+RECIBO', _normalize(reading), maxsplit=1)
        if len(parts) == 2:
            first.update(_rental_heading_numbers(parts[0]))
            second.update(_rental_receipt_numbers(parts[1]))
    # Se só um OCR leu 32534 ou dois números divergem, não gravar a sugestão.
    confirmed = _unique(first & second) if len(first) == len(second) == 1 else None
    if not confirmed:
        result['number'] = ''
        warnings = result.setdefault('warnings', [])
        warnings[:] = [w for w in warnings if 'númer' not in w.lower()]
        warnings.append('Número da fatura não confirmado em duas regiões; confira e digite manualmente.')
    else:
        result['number'] = confirmed
    if not result.get('issuer_name'):
        name = _unique(_rental_receipt_names(raw))
        if name:
            # Uma única leitura do canhoto pode trocar letras do fornecedor.
            # Exiba como sugestão, sem preencher automaticamente o campo.
            result.setdefault('warnings', []).append(f'Possível locador no canhoto: {name}. Confira no cabeçalho antes de preencher.')
    if result.get('total_value') in (None, '', '0.00', '0'):
        # Valor por extenso é uma fonte independente do número da fatura.
        amount = _rental_written_amount(raw)
        if amount is None:
            amount = _rental_written_amount(ocr.region((.01, .70, .99, .84), scale=3))
        if amount is not None:
            result['total_value'] = amount
    return result


def photo_context(upload):
    try:
        return PhotoOCR(upload)
    except (ImportError, OSError, ValueError) as exc:
        log.warning('Complemento OCR de foto indisponível: %s', type(exc).__name__)
        return None
    finally:
        upload.seek(0)


# Evidence for the last monetary cell of a DANFE. OCR often joins the label
# and drops the decimal separator. Do not infer the amount from product totals.
def danfe_amount_evidence(text):
    """Return explicit amounts and bare cents candidates, never a guessed value.

    Restrict to the final, labelled total column. A fuzzy label is usable only
    when the line also contains other tax/charge column headings. Bare digits
    must agree with an independent AI suggestion before being accepted.
    """
    explicit, cents = set(), set()
    money = r'(?:\d{1,3}(?:[. \t]\d{3})+,\d{2}|\d+[,.]\d{2})'
    token = money + r'|\d+'
    lines = _normalize(text or '').splitlines()
    for i, line in enumerate(lines):
        # A heading of the whole section is not the total cell.
        if 'DOS PRODUTOS E TOTAL' in line:
            continue
        label = re.search(r'\bVALOR\s*TOTAL\s*D[AE]\s*NOTA\b', line)
        if not label:
            # At most two edits in VALOR; require surrounding table context.
            m = re.search(r'\b([A-Z]{3,7})\s*TOTAL\s*[BDN][AE]\s*NOTA\b', line)
            if not m or _distance(m[1], 'VALOR') > 3 or not re.search(r'FRETE|SEGURO|DESCONTO|ACESSORIAS|IPI', line[:m.start()]):
                continue
            label = m
        prefix = line[:label.start()].strip(' |:.-')
        tail = line[label.end():].strip(' |:.-')
        if tail:
            match = re.fullmatch(r'(?:R\$\s*)?(' + token + r')', tail)
            if not match:
                continue
            last = match[1]
        else:
            row = next((v.strip(' |') for v in lines[i+1:i+3] if v.strip(' |')), '')
            if not re.fullmatch(r'[0-9.,|()\[\] \t]+', row):
                continue
            if prefix:
                # Only a numeric row with multiple actual cells is useful.
                # A single amount after multiple labels is ambiguous.
                tokens = re.findall(token, row)
                if len(tokens) < 2:
                    continue
                last = tokens[-1]
            else:
                if not re.fullmatch(token, row):
                    continue
                last = row
        if re.fullmatch(money, last):
            raw = re.sub(r'\s+', '', last)
            if ',' in raw:
                raw = raw.replace('.', '').replace(',', '.')
            try:
                explicit.add(format(Decimal(raw), '.2f'))
            except InvalidOperation:
                continue
        elif re.fullmatch(r'\d{4,12}', last):
            cents.add(format(Decimal(last) / 100, '.2f'))
    return explicit, cents
