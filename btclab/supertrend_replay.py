"""Offline simulation of SuperTrend in the research replay. This gives no permission to trade."""

from dataclasses import dataclass, fields, replace
from decimal import Decimal
from types import NoneType

from btclab.candles import Candle, aggregate
from btclab.research import (
    Backfill, Config, ConflictError, GapEnd, GapStart, Levels, Mark, MinuteBar, PreTrade, Quote, ResearchError,
    ResearchRun, Settlement, Signal, Trade,
)
from btclab.research.records import MINUTE, require
from btclab.supertrend import SuperTrend, supertrend


_Minutes = list[tuple[MinuteBar, int]] | tuple[tuple[MinuteBar, int], ...]
_Market = Quote | Mark | Trade | Settlement
_Recovery = GapStart | GapEnd | Backfill


def _rebuild(record):
    """Copy a record once from its stored fields. Only the copy is used afterwards."""
    values = {}
    try:
        stored = vars(record)
        # Another kind of dictionary or key could answer differently each time.
        require(type(stored) is dict and all(type(name) is str for name in stored), "invalid record")
        for field in fields(type(record)):
            # A deleted field would otherwise resolve to its class default.
            require(field.name in stored, f"missing {field.name}")
            value = stored[field.name]
            if type(record) is Config and (type(value) is Levels or type(value) is PreTrade):
                value = _rebuild(value)
            elif type(record) is Backfill and field.name == "bars":
                require(type(value) is tuple and all(type(bar) is MinuteBar for bar in value), "invalid bars")
                value = tuple(_rebuild(bar) for bar in value)
            elif type(record) is MinuteBar and field.name in ("open", "high", "low", "close", "volume"):
                # Keep aggregate's stored types before MinuteBar can convert strings or integers.
                require(type(value) is Decimal or (field.name == "volume" and value is None),
                        f"invalid type for MinuteBar {field.name}")
            else:
                require(any(type(value) is kind for kind in (str, int, bool, Decimal, NoneType)),
                        f"invalid type for {field.name}")
            values[field.name] = value
        return type(record)(**values)
    except (AttributeError, TypeError) as exc:
        raise ResearchError("invalid record") from exc


@dataclass(frozen=True)
class StrategySignal:
    candle: Candle
    result: SuperTrend
    signal: Signal


def _deliveries(minutes):
    require(type(minutes) is list or type(minutes) is tuple, "expected a list or tuple of deliveries")
    copies = []
    for pair in minutes:
        require(type(pair) is tuple and len(pair) == 2 and type(pair[0]) is MinuteBar, "expected a (bar, time) tuple")
        copies.append((_rebuild(pair[0]), pair[1]))
    return copies


def _candles(deliveries, contract, timeframe, reserved):
    """Aggregate gapless minutes. Also return the earliest delivery of each final minute by its end."""
    candles = aggregate(deliveries, contract=contract, basis="last", timeframe=timeframe)
    finals = {}
    for bar, at in deliveries:
        require(not bar.source_id.startswith(reserved), "reserved minute ID")
        if not bar.final:
            continue
        known = finals.get(bar.end)
        if known is None or (at, bar.source_id) < (known[0], known[1].source_id):
            finals[bar.end] = (at, bar)

    # Distinct, minute-aligned ends must fill the span, including partial edges.
    if finals:
        require(max(finals) - min(finals) == (len(finals) - 1) * MINUTE, "missing final minute")
    return candles, finals


def _signals(deliveries, contract):
    candles, finals = _candles(deliveries, contract, "5m", "supertrend:")
    signals = []
    for candle, result in zip(candles, supertrend(candles), strict=True):
        if result.signal is None:
            continue
        _, bar = finals[candle.end]
        signal = Signal(f"supertrend:{contract}:5m:{candle.start}", contract, bar,
                        result.available_at, direction=result.signal)
        signals.append(StrategySignal(candle, result, signal))
    return tuple(signals), finals


def strategy_signals(minutes: _Minutes, *, contract: str) -> tuple[StrategySignal, ...]:
    """Link each eligible 5m flip to its last final minute."""
    signals, _ = _signals(_deliveries(minutes), contract)
    return signals


def _approve(config, opening_cash, strategy, preset, **options):
    """Copy the Config and require the limits approved for this strategy."""
    require(type(config) is Config, "expected Config")
    config = _rebuild(config)
    require(config.pretrade is not None, "expected PreTrade")
    approved = replace(config, long=Levels(None),
                       pretrade=PreTrade(preset, "2.5", config.pretrade.maintenance_rate),
                       entry_order="market", trigger_basis="last", liquidation=False,
                       partial_exits=False, **options)
    require(config == approved and config.signal_deadline_ms <= 5000, f"unsupported {strategy} configuration")
    require(any(type(opening_cash) is kind for kind in (Decimal, str, int)), "invalid opening cash")
    return approved


def _market_records(market, contract, reserved, kinds=(Quote, Mark, Trade, Settlement)):
    """Copy the market records and require the approved kinds."""
    require(type(market) is list or type(market) is tuple, "expected a list or tuple")
    records = []
    for record in market:
        require(any(type(record) is kind for kind in kinds), "expected a market record")
        record = _rebuild(record)
        require(record.contract == contract, "wrong contract")
        require(type(record) is not Trade or record.basis == "last", "wrong trade basis")
        require(not record.source_id.startswith(reserved), "reserved market ID")
        records.append(record)
    return records


def _time(record):
    if type(record) is GapStart or type(record) is GapEnd:
        return record.at
    return record.discovered_at if type(record) is Backfill else record.available_at


def _ordered(deliveries, records, instructions):
    """Refuse conflicting IDs and return market records and instructions by availability."""
    # Minutes and market records share one namespace. The reserved prefix keeps instructions apart.
    seen = {bar.source_id: bar for bar, _ in deliveries}
    for record in records:
        if seen.setdefault(record.source_id, record) != record:
            raise ConflictError("source ID has different content")
    # Stable sorting keeps market records before instructions at the same millisecond.
    return sorted([*records, *instructions], key=_time)


def _one_gap(recovery, contract, reserved):
    """Keep the earliest copy of each of the three recovery records."""
    records = _market_records(recovery, contract, reserved, (GapStart, GapEnd, Backfill))
    if not records:
        return None
    found = {}
    for record in sorted(records, key=_time):
        content = frozenset(record.bars) if type(record) is Backfill else record.at
        known, first = found.setdefault(type(record), (content, record))
        require(record.source_id == first.source_id, "only one gap and one repair are supported")
        if content != known:
            raise ConflictError("source ID has different content")
    require(len(found) == 3, "expected GapStart, GapEnd and Backfill")
    return found[GapStart][1], found[GapEnd][1], found[Backfill][1]


def _check_repair(repair, finals, records):
    """Check history at discovery and trades in every minute supplied by the repair."""
    at = repair.discovered_at
    # _candles already checked for holes between the first and last final minutes.
    last_end = at - at % MINUTE
    require(last_end in finals and all(arrived <= at for end, (arrived, _) in finals.items() if end <= at),
            "incomplete history at the repair")

    repaired = {bar.start // MINUTE: bar for bar in repair.bars}
    for record in records:
        if type(record) is Trade:
            bar = repaired.get(record.event_time // MINUTE)
            require(bar is None or bar.low <= record.price <= bar.high, "trade outside its repaired minute")


def _stream(minutes, market, recovery, contract, reserved, instructions, record):
    """Check and copy the data, and return it in order with the records of the strategy's instructions."""
    records = _market_records(market, contract, reserved)
    deliveries = _deliveries(minutes)
    gap = _one_gap(recovery, contract, reserved)
    if gap:
        start, end, repair = gap
        deliveries.extend((bar, repair.discovered_at) for bar in repair.bars)
    items, finals = instructions(deliveries, contract)
    if gap:
        _check_repair(repair, finals, records)
        records = [start, end, *records, repair]
    return _ordered(deliveries, records, [record(item) for item in items])


def _inputs(config, opening_cash, minutes, market, several, recovery=()):
    """Check and copy every input, and return the approved Config with all records in order."""
    approved = _approve(config, opening_cash, "SuperTrend", "day", short=Levels(None),
                        consecutive=several, reversals=several)
    return approved, _stream(minutes, market, recovery, approved.contract, "supertrend:", _signals,
                             lambda item: item.signal)


def run_supertrend(
    run_id: str, config: Config, opening_cash: Decimal | str | int,
    minutes: _Minutes, market: list[_Market] | tuple[_Market, ...],
) -> ResearchRun:
    """Simulate one fresh run with at most one trade. The caller advances it."""
    approved, records = _inputs(config, opening_cash, minutes, market, False)
    run = ResearchRun(run_id, approved, opening_cash)
    for record in records:
        run.process(record)
    return run


def run_supertrend_trades(
    run_id: str, config: Config, opening_cash: Decimal | str | int,
    minutes: _Minutes, market: list[_Market] | tuple[_Market, ...],
    *, recovery: list[_Recovery] | tuple[_Recovery, ...] = (),
) -> ResearchRun:
    """Simulate consecutive trades and reversals with at most one gap. The caller advances it."""
    approved, records = _inputs(config, opening_cash, minutes, market, True, recovery)
    run, _ = _trades(run_id, approved, opening_cash, records)
    return run


def _trades(run_id, approved, opening_cash, records):
    """Simulate consecutive trades. Also return every call of the run in order."""
    run, calls = ResearchRun(run_id, approved, opening_cash), []
    for record in records:
        if type(record) is Signal:
            # Execute what is due before this millisecond. Only then does the position tell the truth.
            if run.clock is None or run.clock < record.available_at:
                calls.append(("advance", record.available_at - 1))
                run.advance(record.available_at - 1)
            if run.position and (run.position > 0) != (record.direction == "long"):
                record = replace(record, reverse=True)
        calls.append(("process", record))
        run.process(record)
    return run, calls
