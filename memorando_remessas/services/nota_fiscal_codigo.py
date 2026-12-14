"""Decode fiscal keys locally. No HTTP requests and no claim of authorization."""
import re
from urllib.parse import parse_qs, urlsplit


def _valid_dv(key):
    remainder = sum(int(digit) * (2 + i % 8) for i, digit in enumerate(reversed(key[:-1]))) % 11
    return int(key[-1]) == (0 if remainder < 2 else 11 - remainder)


def fiscal_key_fields(key):
    if not re.fullmatch(r'(?:[0-9]{44}|[0-9]{50})', key or '') or not _valid_dv(key):
        return None
    if len(key) == 50:
        if key[7] not in '12' or key[8] not in '12' or key[:2] not in _UF:
            return None
        document, number, period = key[9:23], key[23:36], key[36:40]
        if key[8] == '1':
            if not document.startswith('000'):
                return None
            document = document[3:]
        series = ''
    else:
        if key[:2] not in _UF or key[20:22] not in ('55', '65'):
            return None
        document, number, period, series = key[6:20], key[25:34], key[2:6], str(int(key[22:25]))
    if not int(document) or not int(number) or not 1 <= int(period[2:]) <= 12:
        return None
    return {'access_key': key, 'number': str(int(number)), 'issuer_document': document,
            'series': series, 'year_month': f'20{period[:2]}-{period[2:]}' }


_UF = set('11 12 13 14 15 16 17 21 22 23 24 25 26 27 28 29 31 32 33 35 41 42 43 50 51 52 53'.split())


def key_from_payload(payload):
    payload = payload.strip()
    if fiscal_key_fields(payload):
        return payload
    try:
        url = urlsplit(payload)
        host = url.hostname or ''
        if url.scheme not in ('http', 'https') or url.username or url.password:
            return None
        params = parse_qs(url.query, max_num_fields=25)
        if host in ('www.nfse.gov.br', 'nfse.gov.br', 'www.producaorestrita.nfse.gov.br') and url.path.rstrip('/').lower() == '/consultapublica':
            keys = params.get('chave', [])
            if len(keys) == 1 and len(keys[0]) == 50 and fiscal_key_fields(keys[0]):
                return keys[0]
        # NFC-e QR code includes the key followed by version and other fields.
        if host.endswith('.gov.br'):
            keys = params.get('p', [])
            if len(keys) == 1:
                key = keys[0].split('|', 1)[0]
                if len(key) == 44 and fiscal_key_fields(key):
                    return key
    except ValueError:
        pass
    return None


def _decode_image(image):
    from PIL import ImageOps
    from pyzbar.pyzbar import decode, ZBarSymbol
    gray = ImageOps.grayscale(image)
    gray.thumbnail((3200, 3200))
    results = set()
    for symbol in decode(gray, symbols=[ZBarSymbol.QRCODE, ZBarSymbol.CODE128]):
        try:
            key = key_from_payload(symbol.data.decode('ascii'))
        except UnicodeError:
            continue
        if key:
            results.add(key)
    return results


def decode_upload(upload):
    """Optional bounded decoding; the original reader still validates the file."""
    import logging
    keys = set()
    try:
        upload.seek(0)
        if upload.name.lower().endswith('.pdf'):
            import pypdfium2 as pdfium
            data = upload.read(10 * 1024 * 1024 + 1)
            if len(data) > 10 * 1024 * 1024:
                return keys
            doc = pdfium.PdfDocument(data)
            try:
                if not 1 <= len(doc) <= 5:
                    return keys
                for index in range(len(doc)):
                    page = doc[index]
                    try:
                        w, h = page.get_size()
                        scale = min(3, 3200 / max(w, h))
                        bitmap = page.render(scale=scale)
                        try:
                            keys.update(_decode_image(bitmap.to_pil()))
                        finally:
                            bitmap.close()
                    finally:
                        page.close()
            finally:
                doc.close()
        else:
            from PIL import Image, ImageOps
            with Image.open(upload) as image:
                if image.width * image.height <= 25_000_000:
                    keys.update(_decode_image(ImageOps.exif_transpose(image)))
    except (ImportError, OSError) as exc:
        logging.getLogger(__name__).warning('Leitor de código fiscal indisponível: %s', type(exc).__name__)
    except Exception:
        # Invalid files are handled by the original reader. Never fetch a QR URL.
        pass
    finally:
        upload.seek(0)
    return keys


def keys_from_text(text):
    # Only an explicit fiscal access-key label; never arbitrary numeric strings.
    pattern = r'(?im)^\s*CHAVE\s+DE\s+ACESSO(?:\s+DA\s+(?:NFS\s*-?\s*E|NF\s*-?\s*E))?\s*[:\-]?\s*([0-9][0-9 .\t]{42,75}[0-9])\s*$'
    return {key for value in re.findall(pattern, text or '')
            if fiscal_key_fields(key := re.sub(r'\D', '', value))}


def enrich_from_key(result, keys):
    warnings = result.setdefault('warnings', [])
    if len(keys) != 1:
        if len(keys) > 1:
            warnings.append('Mais de uma chave fiscal encontrada; confira o documento antes de salvar.')
        return result
    fields = fiscal_key_fields(next(iter(keys)))
    if not fields:
        return result
    for field in ('number', 'issuer_document', 'series', 'access_key'):
        if result.get(field) and str(result[field]).lstrip('0') != fields[field].lstrip('0'):
            warnings.append(f'Campo {field} divergente da chave fiscal; confira antes de salvar.')
        result[field] = fields[field]
    if result.get('issue_date') and not str(result['issue_date']).startswith(fields['year_month'] + '-'):
        result['issue_date'] = None
        warnings.append('Data de emissão divergente do mês/ano da chave; confira manualmente.')
    warnings[:] = [w for w in warnings if not (('número' in w.lower() or 'cnpj' in w.lower()) and ('não foi possível' in w.lower()))]
    warnings.append('Chave fiscal com dígito verificador válido; não confirma autorização ou situação fiscal.')
    return result
