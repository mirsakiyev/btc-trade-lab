"""Offline indicators for a consecutive series of complete UTC candles."""

from dataclasses import dataclass
from decimal import MAX_EMAX, MIN_EMIN, Decimal, Inexact, Rounded, localcontext

from btclab.candles import Candle, _MINUTES
from btclab.ledger.money import ARITHMETIC
from btclab.research.records import MINUTE, MinuteBar, ResearchError, millis, require, text


_ATR = 10
_HALF, _FULL, _SMOOTH = 27, 55, 7

# Preserve long price scales and allow ATR to decay through long flat histories.
_EXACT = ARITHMETIC.copy()
_EXACT.Emin = MIN_EMIN
_EXACT.Emax = MAX_EMAX
_DIVISION = _EXACT.copy()
_DIVISION.prec = 50
_DIVISION.traps[Inexact] = _DIVISION.traps[Rounded] = False


@dataclass(frozen=True)
class Reading:
    end: int
    value: Decimal | None
    available_at: int | None


def _checked(candles):
    require(type(candles) is list or type(candles) is tuple, "expected a list or tuple of candles")
    bars, ends, times = [], [], []
    expected = None
    for candle in tuple(candles):
        require(type(candle) is Candle, "expected Candle")
        try:
            series = candle.contract, candle.basis, candle.timeframe
            start, end, at = candle.start, candle.end, candle.available_at
            prices = candle.open, candle.high, candle.low, candle.close
        except AttributeError as exc:
            raise ResearchError("incomplete Candle") from exc
        contract, basis, frame = series
        text(*series)
        millis(start, end, at)
        require(all(type(p) is Decimal for p in prices), "expected Decimal prices")
        require(frame in _MINUTES, "unknown timeframe")
        span = _MINUTES[frame] * MINUTE
        require(start % span == 0 and end == start + span and at >= end, "invalid candle interval or arrival")
        require(expected is None or expected == (series, start), "expected consecutive candles of one series")
        expected = series, end
        bars.append(MinuteBar("candle", contract, basis, start, *prices))
        ends.append(end)
        times.append(at)
    return bars, ends, times


def _weighted(window):
    return sum(weight * value for weight, value in enumerate(window, 1))


def true_range(candles) -> tuple[Reading, ...]:
    bars, ends, times = _checked(candles)
    result = []
    with localcontext(_EXACT):
        for i, bar in enumerate(bars):
            # The first close is inside its own range, leaving exactly high minus low.
            previous = bars[i - 1].close if i else bar.close
            value = max(bar.high, previous) - min(bar.low, previous)
            at = max(times[i - 1], times[i]) if i else times[i]
            result.append(Reading(ends[i], value, at))
    return tuple(result)


def atr(candles) -> tuple[Reading, ...]:
    result = []
    total, latest = Decimal(0), None
    with localcontext(_EXACT):
        for i, tr in enumerate(true_range(candles), 1):
            latest = tr.available_at if latest is None else max(latest, tr.available_at)
            total += tr.value
            if i < _ATR:
                result.append(Reading(tr.end, None, None))
                continue
            value = _DIVISION.divide(total, Decimal(_ATR))
            result.append(Reading(tr.end, value, latest))
            total = (_ATR - 1) * value
    return tuple(result)


def wma(candles, length) -> tuple[Reading, ...]:
    require(type(length) is int and length > 0, "expected positive integer length")
    bars, ends, times = _checked(candles)
    result = [Reading(end, None, None) for end in ends[:length - 1]]
    if length <= len(bars):
        closes = [bar.close for bar in bars]
        divisor = Decimal(length * (length + 1) // 2)
        with localcontext(_EXACT):
            for i in range(length, len(bars) + 1):
                value = _DIVISION.divide(_weighted(closes[i - length:i]), divisor)
                result.append(Reading(ends[i - 1], value, max(times[i - length:i])))
    return tuple(result)


def hma(candles) -> tuple[Reading, ...]:
    bars, ends, times = _checked(candles)
    closes = [bar.close for bar in bars]
    half, full, smooth = (n * (n + 1) // 2 for n in (_HALF, _FULL, _SMOOTH))
    divisor = Decimal(half * full * smooth)
    window = _FULL + _SMOOTH - 1
    result = [Reading(end, None, None) for end in ends[:window - 1]]
    differences = []
    with localcontext(_EXACT):
        for i in range(_FULL, len(bars) + 1):
            # Keep each difference over the common denominator half * full.
            differences.append(2 * full * _weighted(closes[i - _HALF:i])
                               - half * _weighted(closes[i - _FULL:i]))
            if i >= window:
                value = _DIVISION.divide(_weighted(differences[-_SMOOTH:]), divisor)
                result.append(Reading(ends[i - 1], value, max(times[i - window:i])))
    return tuple(result)
