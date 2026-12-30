"""Offline XBTUSDTM replay. Cash across a funding settlement is incomplete."""

from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from itertools import pairwise
from operator import itemgetter
from pathlib import Path
from typing import Literal, NamedTuple

from btclab import hull_replay, hull_restart, supertrend_replay, supertrend_restart
from btclab.ledger.money import ARITHMETIC, Number, positive
from btclab.research import (
    Backfill, Config, ConflictError, GapEnd, GapStart, Mark, MinuteBar, PreTrade, Quote,
    ResearchError, ResearchRun, RunJournal, Trade,
)
from btclab.research.records import MINUTE, millis, require, text

SYMBOL = "XBTUSDTM"
_UNIT, _TICK = Decimal(".001"), Decimal(".1")
_FIXED = dict(contract=SYMBOL, tick=_TICK, minimum_quantity=_UNIT, quantity_step=_UNIT,
              quote_age_ms=250, mark_age_ms=1500, signal_deadline_ms=5000, processing_ms=10, order_delay_ms=200)


def config(*, pretrade: PreTrade, **settings) -> Config:
    """Supply the contract and fixed research limits."""
    require(type(pretrade) is PreTrade, "expected PreTrade")
    require(not _FIXED.keys() & settings.keys(), "fixed KuCoin setting")
    return Config(**_FIXED, pretrade=pretrade, **settings)


@dataclass(frozen=True)
class Observation:
    event_time: int
    received_at: int
    available_at: int
    symbol: str = field(default=SYMBOL, kw_only=True)

@dataclass(frozen=True)
class Match(Observation):
    trade_id: str
    price: Number
    contracts: Number

@dataclass(frozen=True)
class Book(Observation):
    """Each side is (price, contracts) or None for a withdrawal."""
    sequence: int
    bid: tuple[Number, Number] | None
    ask: tuple[Number, Number] | None

@dataclass(frozen=True)
class MarkPrice(Observation):
    price: Number

@dataclass(frozen=True)
class Candle(Observation):
    """One closed minute. event_time is its exclusive end."""
    open: Number
    high: Number
    low: Number
    close: Number
    contracts: Number

class Loss(Observation):
    """Complete up to event_time, detected at available_at."""

class Restored(Observation):
    """Complete again from event_time, known at available_at."""

@dataclass(frozen=True)
class Repair(Observation):
    """Use supplied Candles covering [start, end) as the Backfill."""
    start: int
    end: int


class Conversion(NamedTuple):
    minutes: tuple[tuple[MinuteBar, int], ...]
    market: tuple[Quote | Trade | Mark, ...]
    recovery: tuple[GapStart | GapEnd | Backfill, ...]
    originals: dict[str, Observation]
    omitted: tuple[tuple[Observation, str], ...]


def _number(value, step=None):
    require(type(value) in (str, int, Decimal), "expected an exact number")
    try:
        n = positive(value).normalize()
    except (TypeError, ValueError, ArithmeticError) as exc:
        raise ResearchError("invalid amount") from exc
    require(step is None or not n % step, "invalid tick or fractional contract")
    return n


def _btc(contracts):
    return _number(contracts, 1) * _UNIT


def _level(side):
    if side is None:
        return None, None
    require(type(side) is tuple and len(side) == 2, "invalid book side")
    return _number(side[0], _TICK), _btc(side[1])


def _decode(o):
    """Return identity within kind and content independent of delivery times."""
    kind, t, at = type(o), o.event_time, o.available_at
    if kind is Match:
        text(o.trade_id)
        try:
            o.trade_id.encode()
        except UnicodeError as exc:
            raise ResearchError("invalid trade ID") from exc
        trade = Trade(f"kucoin:trade:{o.trade_id}", SYMBOL, "last", t, at, _number(o.price, _TICK))
        return o.trade_id, (trade, _btc(o.contracts))
    if kind is Book:
        require(type(o.sequence) is int and 0 <= o.sequence < 2**64, "invalid sequence")
        bid, ask = _level(o.bid), _level(o.ask)
        require(None in (bid[0], ask[0]) or bid[0] < ask[0], "locked or crossed book")
        return o.sequence, tuple(Quote(f"kucoin:{side}:{o.sequence}", SYMBOL, side, t, at, *level)
                                 for side, level in (("bid", bid), ("ask", ask)))
    if kind is MarkPrice:
        return t, (Mark(f"kucoin:mark:{t}", SYMBOL, t, at, _number(o.price)),)
    if kind is Candle:
        prices = (_number(p, _TICK) for p in (o.open, o.high, o.low, o.close))
        return t, (MinuteBar(f"kucoin:minute:{t - MINUTE}", SYMBOL, "last", t - MINUTE,
                             *prices, _btc(o.contracts), True),)
    if kind is Repair:
        millis(o.start, o.end)
        require(o.start % MINUTE == o.end % MINUTE == 0 and 0 <= o.start < o.end <= t, "invalid repair interval")
        return t, (o.start, o.end)
    return t, ()


def _ordered(observations):
    require(type(observations) in (list, tuple), "expected a list or tuple")
    rows = []
    for o in observations:
        require(type(o) in (Match, Book, MarkPrice, Candle, Loss, Restored, Repair), "invalid observation")
        require(type(o.symbol) is str and o.symbol == SYMBOL, "wrong symbol")
        millis(o.event_time, o.received_at, o.available_at)
        require(0 <= o.event_time <= o.received_at <= o.available_at <= 2**60, "invalid times")
        key, content = _decode(o)
        order = o.available_at, o.event_time, type(o) is Book, type(o).__name__, key, o.received_at, repr(o)
        rows.append((order, o, key, content))
    return sorted(rows, key=itemgetter(0))


def _recovery(gap, bars):
    if not gap:
        return ()
    loss, end, repair = (gap.get(k) for k in (Loss, Restored, Repair))
    require(loss and (not end or loss.event_time <= end.event_time), "invalid loss interval")
    start = GapStart(f"kucoin:loss:{loss.event_time}", SYMBOL, loss.available_at)
    if not repair:
        return (start,)
    at = repair.available_at
    require(end and end.available_at <= at, "repair without an ended loss")
    require(start.at < end.available_at, "invalid loss interval")
    require(loss.event_time // MINUTE == start.at // MINUTE, "loss detected in a later minute")
    require(repair.start <= start.at and end.available_at <= repair.end, "incomplete repair")
    require(repair.start + MINUTE in bars and repair.end in bars, "missing repaired minute")
    batch = tuple(bars[t][1] for t in sorted(bars) if repair.start < t <= repair.end)
    return (start, GapEnd(f"kucoin:end:{end.event_time}", SYMBOL, end.available_at),
            Backfill(f"kucoin:repair:{repair.event_time}", SYMBOL, at, batch))


def _validate(seen, bars):
    books = sorted((key, o.event_time) for (k, key), (o, _) in seen.items() if k is Book)
    if any(a[1] > b[1] for a, b in pairwise(books)):
        raise ConflictError("book sequence contradicts event time")
    volume = {}
    missing = {end: {bar.open, bar.high, bar.low, bar.close} for end, (_, bar) in bars.items()}
    for (kind, _), (o, content) in seen.items():
        end = o.event_time - o.event_time % MINUTE + MINUTE
        if kind is Match and end in bars:
            bar, price = bars[end][1], content[0].price
            volume[end] = volume.get(end, 0) + content[1]
            if not bar.low <= price <= bar.high or volume[end] > bar.volume:
                raise ConflictError("trade contradicts minute")
            missing[end].discard(price)
    for end, prices in missing.items():
        if bars[end][1].volume - volume.get(end, 0) < len(prices) * _UNIT:
            raise ConflictError("insufficient contracts for candle prices")


def _prepare(observations, strategy):
    require(type(strategy) is str and strategy in ("supertrend", "hull"), "unknown strategy")
    seen, bars, gap, omitted = {}, {}, {}, []
    for _, o, key, content in _ordered(observations):
        kind = type(o)
        if (kind, key) in seen:
            first, previous = seen[kind, key]
            if first.event_time != o.event_time or previous != content:
                raise ConflictError("conflicting observation")
            omitted.append((o, "repeat"))
            continue
        seen[kind, key] = o, content
        if kind is Candle:
            bars[key] = o.available_at, content[0]
        if kind in (Loss, Restored, Repair):
            require(kind not in gap, "only one loss, end and repair supported")
            gap[kind] = o
    _validate(seen, bars)
    recovery = _recovery(gap, bars)
    cut = recovery[0].at if len(recovery) == 1 else None
    originals = {r.source_id: gap[k] for r, k in zip(recovery, (Loss, Restored, Repair))}
    latest, market = -1, []
    for (kind, key), (o, records) in seen.items():
        if cut is not None and (kind is Restored or o.available_at > cut or o.available_at == cut and kind is Candle):
            omitted.append((o, "unrepaired loss"))
        elif kind is Book and key < latest:
            omitted.append((o, "older sequence"))
        elif kind is Candle:
            originals[records[0].source_id] = o
        elif kind in (Match, Book, MarkPrice):
            if kind is Book:
                latest = key
            for record in records[:1] if kind is Match else records:
                originals[record.source_id] = o
                market.append(record)
    history = tuple((bars[t][1], bars[t][0]) for t in sorted(bars))
    minutes = history
    if cut is not None:
        minutes = tuple((b, at) for b, at in history if at < cut)
        # Keep late dependencies inside the usable span. Only a never-supplied minute is missing.
        history = tuple((b, at) for b, at in history if minutes and minutes[0][0].end <= b.end <= minutes[-1][0].end)
    require(not history or history[-1][0].end - history[0][0].start == len(history) * MINUTE, "missing final minute")
    if len(recovery) == 3:
        coverage, known = gap[Restored].event_time, recovery[1].at
        if coverage < known:
            require(coverage % MINUTE != 0 and coverage // MINUTE == known // MINUTE,
                    "late gap end changes minute coverage")
            require(not any(type(r) in (Quote, Mark) and coverage <= r.event_time < known for r in market),
                    "late gap end changes quote or mark coverage")
        supertrend_replay._check_repair(recovery[-1], bars, market)
    if strategy == "supertrend":
        _check_start(history)
    return Conversion(minutes, tuple(market), recovery, originals, tuple(omitted)), history


_Observations = list[Observation] | tuple[Observation, ...]
_Strategy = Literal["supertrend", "hull"]


def convert(observations: _Observations, *, strategy: _Strategy = "supertrend") -> Conversion:
    """Validate the whole batch for the chosen strategy, including its journal path."""
    with localcontext(ARITHMETIC):
        return _prepare(observations, strategy)[0]


def _check_start(history):
    """Check each displaced 5m start just before older history becomes usable."""
    span, deadline = 5 * MINUTE, _FIXED["signal_deadline_ms"]
    first, end = 2**60, 0
    for bar, at in sorted(history, key=itemgetter(1)):
        # A partial leading candle is excluded, even if some of its minutes are missing.
        start = bar.start + (-bar.start % span)
        if start < first < end:
            i = (first - history[0][0].start) // MINUTE
            # All flips depend on the first minute. Skip already expired pages.
            if history[i][1] < at and history[i][1] <= end + deadline:
                prior = history[i:i + (end - first) // MINUTE]
                for item in supertrend_replay.strategy_signals(prior, contract=SYMBOL):
                    ready = item.signal.available_at  # Includes every late dependency in the slice.
                    if ready < at and ready <= item.candle.end + deadline:
                        raise ResearchError("late history would retract a SuperTrend signal")
        first = min(first, start)
        end = max(end, bar.end - bar.end % span)


def _checked(config, observations, strategy, *, stored=False):
    require(type(config) is Config and config.pretrade is not None and
            all(getattr(config, k) == v for k, v in _FIXED.items()), "invalid KuCoin configuration")
    with localcontext(ARITHMETIC):
        data, history = _prepare(observations, strategy)
    require(not stored or len(data.recovery) != 1, "cannot journal an unrepaired loss")
    return data, history


def replay(run_id: str, config: Config, opening_cash: Number, observations: _Observations,
           *, strategy: _Strategy) -> ResearchRun:
    """The caller advances the run, except at an unrepaired loss, which concludes it."""
    data, history = _checked(config, observations, strategy)
    trend = strategy == "supertrend"
    if len(data.recovery) != 1:
        runner = supertrend_replay.run_supertrend_trades if trend else hull_replay.run_hull_suite
        return runner(run_id, config, opening_cash, data.minutes, data.market, recovery=data.recovery)

    # Deliver only instructions already usable before the loss, never one at the cutoff.
    start, = data.recovery
    args = config, opening_cash, history, data.market
    approved, records = supertrend_replay._inputs(*args, True) if trend else hull_replay._inputs(*args, ())
    stream = [r for r in records if r.available_at < start.at]
    stream.append(start)
    stream.extend(r for r in data.market if r.available_at == start.at)
    calls = run_id, approved, opening_cash, stream
    run = supertrend_replay._trades(*calls)[0] if trend else hull_replay._trades(*calls)
    run.conclude(start.at)
    return run


def start(path: Path | str, run_id: str, config: Config, opening_cash: Number,
          observations: _Observations, *, strategy: _Strategy) -> RunJournal:
    """Validate the replay and start a new journal."""
    data, _ = _checked(config, observations, strategy, stored=True)
    runner = supertrend_restart.start_supertrend_trades if strategy == "supertrend" else hull_restart.start_hull_suite
    return runner(path, run_id, config, opening_cash, data.minutes, data.market, recovery=data.recovery)


def resume(path: Path | str, run_id: str, config: Config, opening_cash: Number,
           observations: _Observations, *, strategy: _Strategy) -> RunJournal:
    """Validate the replay and complete its interrupted journal."""
    data, _ = _checked(config, observations, strategy, stored=True)
    runner = supertrend_restart.resume_supertrend_trades if strategy == "supertrend" else hull_restart.resume_hull_suite
    return runner(path, run_id, config, opening_cash, data.minutes, data.market, recovery=data.recovery)
