"""Pure schedule calculation; every adjusted weekday requires confirmation."""
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal


class ScheduleError(ValueError):
    pass


def plan_schedule(*, start, count, mode, amount, amount_mode, business_day,
                  interval_days=None, fixed_day=None):
    if not 1 <= count <= 60 or mode not in ('MONTHLY', 'INTERVAL') or amount_mode not in ('TOTAL', 'REPEAT'):
        raise ScheduleError('Configuração de parcelas inválida.')
    if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal('0.01')):
        raise ScheduleError('Informe um valor positivo com até duas casas decimais.')
    if mode == 'MONTHLY':
        if interval_days is not None:
            raise ScheduleError('Intervalo não se aplica ao modo mensal.')
        day = start.day if fixed_day is None else fixed_day
        if not 1 <= day <= 31 or start.day != min(day, monthrange(start.year, start.month)[1]):
            raise ScheduleError('O primeiro vencimento deve corresponder ao dia fixo informado.')
    elif fixed_day is not None or interval_days is None or not 1 <= interval_days <= 366:
        raise ScheduleError('Informe um intervalo válido, em dias.')
    cents = int(amount * 100)
    if amount_mode == 'TOTAL':
        per, remainder = divmod(cents, count)
        if per < 1:
            raise ScheduleError('Valor insuficiente para gerar parcelas positivas.')
        values = [per] * (count - 1) + [per + remainder]
    else:
        values = [cents] * count
    result = []
    for i, value in enumerate(values):
        try:
            if mode == 'MONTHLY':
                year, month = divmod(start.year * 12 + start.month - 1 + i, 12)
                month += 1
                nominal = date(year, month, min(day, monthrange(year, month)[1]))
            else:
                nominal = start + timedelta(days=interval_days * i)
            due = nominal
            for _ in range(32):
                if due.weekday() < 5:
                    verified = business_day(due)
                    if verified is None:
                        raise ScheduleError(f'Calendário não confirmado para {due.isoformat()}.')
                    if verified is True:
                        break
                due += timedelta(days=1)
            else:
                raise ScheduleError('Não foi localizado um dia útil nos próximos 31 dias.')
        except (OverflowError, ValueError) as exc:
            if isinstance(exc, ScheduleError):
                raise
            raise ScheduleError('Data fora do intervalo permitido.') from exc
        result.append({'number': i + 1, 'nominal_date': nominal.isoformat(),
                       'due_date': due.isoformat(), 'amount': format(Decimal(value) / 100, '.2f')})
    return result
