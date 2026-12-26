"""Signals based on "SuperTrend STRATEGY" by KivancOzbilgic.

TradingView script P5Gu6F8k, Pine v4, MPL 2.0. No parity with TradingView is claimed.
"""

from dataclasses import dataclass
from decimal import Decimal, localcontext

from btclab.candles import Candle
from btclab.indicators import _EXACT, atr
from btclab.research.records import require


_MULTIPLIER = 3
_START = 1_535_760_000_000  # 2018-09-01 00:00 UTC
_END = 253_370_851_140_000  # 9999-01-01 23:59 UTC


@dataclass(frozen=True)
class SuperTrend:
    end: int
    available_at: int | None
    atr: Decimal | None
    lower: Decimal | None
    upper: Decimal | None
    trend: int | None
    flip: str | None
    signal: str | None


def supertrend(candles: list[Candle] | tuple[Candle, ...]) -> tuple[SuperTrend, ...]:
    readings = atr(candles)
    if not readings:
        return ()
    require(candles[0].timeframe == "5m" and candles[0].basis == "last", "expected 5m last candles")

    result = []
    trend = 1
    previous_lower = previous_upper = None
    with localcontext(_EXACT):
        for i, (bar, reading) in enumerate(zip(candles, readings, strict=True)):
            if reading.value is None:
                result.append(SuperTrend(reading.end, None, None, None, None, None, None, None))
                continue

            midpoint = (bar.high + bar.low) * Decimal("0.5")
            offset = _MULTIPLIER * reading.value
            lower, upper = midpoint - offset, midpoint + offset
            if previous_lower is None:
                previous_lower, previous_upper = lower, upper
            previous_close = candles[i - 1].close
            if previous_close > previous_lower:
                lower = max(lower, previous_lower)
            if previous_close < previous_upper:
                upper = min(upper, previous_upper)

            flip = None
            if trend == 1 and bar.close < previous_lower:
                trend, flip = -1, "short"
            elif trend == -1 and bar.close > previous_upper:
                trend, flip = 1, "long"
            signal = flip if _START <= bar.start <= _END else None
            result.append(SuperTrend(reading.end, reading.available_at, reading.value,
                                     lower, upper, trend, flip, signal))
            previous_lower, previous_upper = lower, upper
    return tuple(result)
