# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
#
# "UT Bot Strategy", Pine v4, by QuantNomad
# https://www.tradingview.com/script/VKMgZdYr/
# Yo_adriiiiaan wrote the original UT Bot indicator based on HPotter's original idea.
# The source names no licence. TradingView's terms make the Mozilla Public
# License 2.0 the default. The code was modified for Python, keeping only
# the default settings and signals.

"""UT Bot signals on ordinary closes. No parity with TradingView is claimed."""

from dataclasses import dataclass
from decimal import Decimal, localcontext

from btclab.candles import Candle
from btclab.indicators import _EXACT, atr
from btclab.research.records import require


@dataclass(frozen=True)
class UTBot:
    end: int
    available_at: int | None
    atr: Decimal | None
    line: Decimal | None
    signal: str | None


def ut_bot(candles: list[Candle] | tuple[Candle, ...]) -> tuple[UTBot, ...]:
    readings = atr(candles)
    if not readings:
        return ()
    require(candles[0].timeframe == "5m" and candles[0].basis == "last", "expected 5m last candles")

    result = []
    previous = None
    with localcontext(_EXACT):
        for i, reading in enumerate(readings):
            a = reading.value
            if a is None:
                result.append(UTBot(reading.end, None, None, None, None))
                continue

            close, prior = candles[i].close, candles[i - 1].close
            p = Decimal(0) if previous is None else previous
            if close > p and prior > p:
                line = max(p, close - a)
            elif close < p and prior < p:
                line = min(p, close + a)
            elif close > p:
                line = close - a
            else:
                line = close + a

            signal = None
            if previous is not None:
                if close > line and prior <= p:
                    signal = "long"
                elif close < line and prior >= p:
                    signal = "short"
            # ATR already depends on every candle since the start of this run.
            result.append(UTBot(reading.end, reading.available_at, a, line, signal))
            previous = line
    return tuple(result)
