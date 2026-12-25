"""O que o resto do sistema lê dos presentes, sempre do ponto de vista de uma pessoa."""

from datetime import date
from decimal import Decimal

from .services import DateView, get_saving_plan, load_dates


def get_planned_by_month(user, member, today: date) -> dict[date, Decimal]:
    """Previsto para presentes em cada mês. O que já foi comprado não entra."""
    return get_saving_plan(load_dates(user, member, today), Decimal(0), today).by_month


def get_notices(user, member, today: date) -> list[DateView]:
    """Datas próximas que ainda pedem um presente."""
    return [view for view in load_dates(user, member, today) if view.needs_notice]
