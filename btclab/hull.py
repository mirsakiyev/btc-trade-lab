# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
#
# "Hull Suite Strategy", Pine v4, by DashTrader, converted from an indicator
# by InSilico: https://www.tradingview.com/script/Q9OQye4C/
# The source names no licence; MPL 2.0 is TradingView's default.
# Modified: translated to Python, default settings and signals only.

"""Signals based on "Hull Suite Strategy" by DashTrader.

No parity with TradingView is claimed.
"sell" closes an existing long and never permits a short.
"""

from dataclasses import dataclass
from decimal import Decimal

from btclab.candles import Candle
from btclab.indicators import hma
from btclab.research.records import require


# The source gives its dates without a time zone. Pine reads such dates in the
# time zone of the exchange of the chart. UTC is assumed here, not verified.
_START = 1_451_606_400_000  # 2016-01-01 00:00 UTC
_END = 1_924_819_200_000  # 2030-12-30 00:00 UTC


@dataclass(frozen=True)
class HullSuite:
    end: int
    available_at: int | None
    hma: Decimal | None
    earlier: Decimal | None
    comparison: str | None
    signal: str | None


def hull_suite(candles: list[Candle] | tuple[Candle, ...]) -> tuple[HullSuite, ...]:
    readings = hma(candles)
    if not readings:
        return ()
    require(candles[0].timeframe == "4h" and candles[0].basis == "last", "expected 4h last candles")

    result = []
    for i, (bar, current) in enumerate(zip(candles, readings, strict=True)):
        if i < 2 or readings[i - 2].value is None:
            result.append(HullSuite(current.end, current.available_at, current.value, None, None, None))
            continue

        earlier = readings[i - 2]
        at = max(current.available_at, earlier.available_at)
        if current.value > earlier.value:
            comparison, signal = "above", "buy"
        elif current.value < earlier.value:
            comparison, signal = "below", "sell"
        else:
            comparison, signal = "equal", None
        if not _START <= bar.start <= _END:
            signal = None
        result.append(HullSuite(current.end, at, current.value, earlier.value, comparison, signal))
    return tuple(result)
