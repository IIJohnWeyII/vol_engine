from __future__ import annotations

from decimal import Decimal, getcontext


def configure_decimal() -> None:
    ctx = getcontext()
    ctx.prec = 50


def d(value: str | int | float | Decimal) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, str)):
        return Decimal(str(value))
    return Decimal(str(value))


def safe_div(n: Decimal, dnm: Decimal) -> Decimal:
    if dnm == 0:
        return Decimal("0")
    return n / dnm

