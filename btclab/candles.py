"""Complete UTC candles from an offline batch of minute deliveries."""

from dataclasses import dataclass
from decimal import Decimal, localcontext
from itertools import groupby
from operator import attrgetter

from btclab.ledger.money import ARITHMETIC
from btclab.research.records import MINUTE, ConflictError, MinuteBar, ResearchError, millis, require, text


_MINUTES = {"5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}
_BAR_TYPES = {
    "source_id": str, "contract": str, "basis": str, "start": int,
    "open": Decimal, "high": Decimal, "low": Decimal, "close": Decimal,
    "volume": Decimal, "final": bool,
}


@dataclass(frozen=True)
class Candle:
    contract: str
    basis: str
    timeframe: str
    start: int
    end: int
    available_at: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal | None


def aggregate(
    minutes: list[tuple[MinuteBar, int]] | tuple[tuple[MinuteBar, int], ...],
    *, contract: str, basis: str, timeframe: str,
) -> tuple[Candle, ...]:
    """Return complete intervals in order, available at the last required arrival."""
    text(contract, basis, timeframe)
    require(timeframe in _MINUTES, "unknown timeframe")
    require(type(minutes) is list or type(minutes) is tuple, "expected a list or tuple of deliveries")

    # Check even repeated deliveries before resolving identities.
    deliveries = []
    for pair in tuple(minutes):
        require(type(pair) is tuple and len(pair) == 2, "expected a (bar, time) tuple")
        bar, at = pair
        require(type(bar) is MinuteBar, "expected MinuteBar")
        millis(at)
        # Ignore instance metadata and check stored types before any numeric conversion.
        try:
            fields = {name: getattr(bar, name) for name in _BAR_TYPES}
        except AttributeError as exc:
            raise ResearchError("incomplete MinuteBar") from exc
        for name, value in fields.items():
            require(type(value) is _BAR_TYPES[name] or (name == "volume" and value is None),
                    f"invalid type for MinuteBar {name}")
        bar = MinuteBar(**fields)
        require(bar.contract == contract and bar.basis == basis, "wrong contract or basis")
        require(not bar.final or at >= bar.end, "early final minute")
        deliveries.append((bar, at))

    seen = {}
    finals = {}
    values = attrgetter("open", "high", "low", "close", "volume")
    for pair in deliveries:
        bar, at = pair
        if bar.source_id in seen and seen[bar.source_id] != bar:
            raise ConflictError("source ID has different content")
        seen[bar.source_id] = bar
        if not bar.final:
            continue
        if bar.start in finals:
            known, earliest = finals[bar.start]
            if values(bar) != values(known):
                raise ConflictError("competing minute bars")
            if earliest <= at:
                continue
        finals[bar.start] = pair

    count = _MINUTES[timeframe]
    span = count * MINUTE
    candles = []
    with localcontext(ARITHMETIC):
        for start, group in groupby(sorted(finals), key=lambda t: t - t % span):
            bars, times = zip(*(finals[t] for t in group))
            # Distinct, minute-aligned starts fill the interval exactly at this count.
            if len(bars) != count:
                continue
            volumes = [bar.volume for bar in bars]
            candles.append(Candle(
                contract, basis, timeframe, start, start + span, max(times),
                bars[0].open, max(bar.high for bar in bars), min(bar.low for bar in bars),
                bars[-1].close, None if None in volumes else sum(volumes),
            ))
    return tuple(candles)
