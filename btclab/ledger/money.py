"""Decimal arithmetic for the offline simulator.

These simulator conventions are subject to later contract validation.
Numeric inputs must be finite, with at most 34 normalized coefficient digits
and an adjusted exponent in [-18, 18]. Allowed zeros are exempt from the
exponent limit. Prices and quantities retain their input scale.
Cash postings use eight USDT places with half-even rounding.
A negative fee rate (a maker rebate) is rejected in this task. Rebates are a later decision.
"""

from decimal import (
    MAX_PREC,
    ROUND_HALF_EVEN,
    Clamped,
    Context,
    Decimal,
    DivisionByZero,
    FloatOperation,
    Inexact,
    InvalidOperation,
    Overflow,
    Rounded,
    Subnormal,
    Underflow,
    localcontext,
)
from math import gcd

Number = Decimal | str | int
USDT_QUANTUM = Decimal("0.00000001")
ZERO = Decimal(0)

# Set every field explicitly, including those normally taken from DefaultContext.
ARITHMETIC = Context(
    prec=MAX_PREC,
    rounding=ROUND_HALF_EVEN,
    Emin=-999999,
    Emax=999999,
    capitals=1,
    clamp=0,
    flags=[],
    traps=[
        InvalidOperation, DivisionByZero, Overflow, Underflow, Subnormal,
        Clamped, Inexact, Rounded, FloatOperation,
    ],
)

# Only bounded division may discard coefficient digits.
_DIVISION = ARITHMETIC.copy()
_DIVISION.prec = 50
_DIVISION.traps[Inexact] = _DIVISION.traps[Rounded] = False


def number(value: Number) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, str, int)):
        raise TypeError("expected a Decimal, string or integer")
    with localcontext(ARITHMETIC):
        try:
            result = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("invalid decimal") from exc
        if not result.is_finite():
            raise ValueError("expected a finite number")
        if result.is_zero():
            # Discard arbitrary exponents on zero before using it in arithmetic.
            return ZERO
        if not -18 <= result.adjusted() <= 18:
            raise ValueError("adjusted exponent must be in [-18, 18]")
        if len(result.normalize().as_tuple().digits) > 34:
            raise ValueError("expected at most 34 normalized coefficient digits")
        return result


def positive(value: Number) -> Decimal:
    result = number(value)
    if result <= 0:
        raise ValueError("expected a positive number")
    return result


def ratio(value: Decimal, divisor: Decimal) -> Decimal:
    """Report average entry and marked values at 50 significant digits."""
    with localcontext(_DIVISION):
        return value / divisor


def reduce_ratio(value: Decimal, divisor: Decimal) -> tuple[Decimal, Decimal]:
    """Cancel common factors so successive partial exits don't compound the scale."""
    value_num, value_den = value.as_integer_ratio()
    divisor_num, divisor_den = divisor.as_integer_ratio()
    numerator = value_num * divisor_den
    denominator = value_den * divisor_num
    common = gcd(numerator, denominator)
    return Decimal(numerator // common), Decimal(denominator // common)


def posting(value: Decimal, divisor: Decimal = Decimal(1)) -> Decimal:
    """Round a cash amount or a proportional allocation to the nearest USDT tick."""
    with localcontext(ARITHMETIC):
        if divisor != 1:
            # In ticks, write the ratio as integers N/D. A non-tie is at
            # least 1/(2D) from a half tick. Keep all digits of N plus two
            # guard digits so the division cannot turn a near-tie into a tie.
            numerator, denominator = reduce_ratio(value, divisor)
            tick_digits = numerator.adjusted() + 1 - USDT_QUANTUM.adjusted()
            with localcontext(_DIVISION, prec=tick_digits + 2):
                value = numerator / denominator
        # Single-argument round on Decimal gives an integer (ties to even)
        # without relaxing either trap in the exact arithmetic context.
        ticks = round(value.scaleb(-USDT_QUANTUM.adjusted()))
        return USDT_QUANTUM * ticks
