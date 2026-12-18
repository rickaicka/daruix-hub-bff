"""BrasilAPI calendar contract and company-wide financial closure rules.

No database or network access on import. Never treat an incomplete response
as a valid calendar. Dates are local civil dates, not UTC instants.
"""
from datetime import date, timedelta
import json
from urllib.request import Request, urlopen
from urllib.error import URLError

API = 'https://brasilapi.com.br/api/feriados/v1/{year}'
MIN_YEAR, MAX_YEAR = 2024, 2199


class HolidayProviderError(ValueError):
    pass


def easter(year):
    # Gregorian computus (Meeus/Jones/Butcher).
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def required_dates(year):
    # Fixed national dates since 2024, plus Good Friday. Completeness guard,
    # not a substitute for obtaining a successful API response.
    return {date(year, m, d) for m, d in ((1, 1), (4, 21), (5, 1), (9, 7),
            (10, 12), (11, 2), (11, 15), (11, 20), (12, 25))} | {easter(year) - timedelta(days=2)}


def validate_year(year):
    if type(year) is not int or not MIN_YEAR <= year <= MAX_YEAR:
        raise HolidayProviderError(f'Ano suportado: {MIN_YEAR} a {MAX_YEAR}.')


def parse_holidays(year, payload):
    validate_year(year)
    if not isinstance(payload, list) or not 1 <= len(payload) <= 366:
        raise HolidayProviderError('Resposta de feriados vazia ou inválida.')
    holidays = {}
    seen = set()
    for item in payload:
        if not isinstance(item, dict):
            raise HolidayProviderError('Registro de feriado inválido.')
        raw, name, kind = item.get('date'), item.get('name'), item.get('type')
        try:
            day = date.fromisoformat(raw)
        except (TypeError, ValueError) as exc:
            raise HolidayProviderError('Data de feriado inválida.') from exc
        if (raw != day.isoformat() or day.year != year or day in seen
                or not isinstance(name, str) or not name.strip() or len(name) > 255
                or not isinstance(kind, str) or not kind.strip()):
            raise HolidayProviderError('Feriado duplicado ou incompatível com o ano solicitado.')
        seen.add(day)
        if kind.strip().lower() == 'national':
            holidays[raw] = {'name': name.strip(), 'source': 'BRASILAPI'}
    if not {d.isoformat() for d in required_dates(year)}.issubset(holidays):
        raise HolidayProviderError('BrasilAPI não retornou todos os feriados nacionais esperados.')
    # Bank closures regardless of whether the provider classifies them as
    # national or optional. Preserve the company's existing SP-wide July 9 rule.
    pascoa = easter(year)
    for day, name, source in (
        (pascoa - timedelta(days=48), 'Carnaval (segunda-feira)', 'BANK_RULE'),
        (pascoa - timedelta(days=47), 'Carnaval (terça-feira)', 'BANK_RULE'),
        (pascoa + timedelta(days=60), 'Corpus Christi', 'BANK_RULE'),
        (date(year, 7, 9), 'Revolução Constitucionalista (SP)', 'SP_RULE'),
    ):
        holidays.setdefault(day.isoformat(), {'name': name, 'source': source})
    return dict(sorted(holidays.items()))


def fetch_holidays(year):
    validate_year(year)
    request = Request(API.format(year=year), headers={
        'Accept': 'application/json', 'User-Agent': 'Daruix-Hub/holiday-calendar'})
    try:
        with urlopen(request, timeout=10) as response:
            if response.status != 200:
                raise HolidayProviderError('Resposta HTTP inesperada da BrasilAPI.')
            raw = response.read(262145)
        if len(raw) > 262144:
            raise HolidayProviderError('Resposta da BrasilAPI excede o limite.')
        payload = json.loads(raw)
    except (URLError, OSError, UnicodeError, ValueError) as exc:
        if isinstance(exc, HolidayProviderError):
            raise
        raise HolidayProviderError('Não foi possível consultar a BrasilAPI.') from exc
    return parse_holidays(year, payload)
