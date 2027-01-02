"""Offline screening of observed trades, with explicit limits at discontinuities."""

import re
import sys
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
from heapq import merge
from itertools import groupby
from operator import attrgetter
from typing import NamedTuple

from btclab import signal_report as sr, trade_import as ti
from btclab.candles import Candle
from btclab.hull import hull_suite
from btclab.ledger.money import ARITHMETIC
from btclab.research.records import MINUTE, ResearchError, require
from btclab.supertrend import supertrend
from btclab.trade_import import _EARLIEST, _HOUR, _NS, _PRICE, _QUANTITY


_FIVE = 5 * MINUTE
_EXCEPTION_DAY = ti._midnight(date(2026, 10, 8))
_EXCEPTION_HOUR = _EXCEPTION_DAY + _HOUR
_PRICE_DAY = ti._midnight(date(2026, 11, 21))
_EXCEPTION_PRICE = re.compile(r"[0-9]{1,15}\.[0-9][1-9]0*").fullmatch
_TENTH, _HUNDREDTH = Decimal("0.1"), Decimal("0.01")
_ENTRY = re.compile(
    rb"([0-9a-f]{64}) [ *](binance_futures/([0-9]{4}-[0-9]{2}-[0-9]{2})/"
    rb"(?:[01][0-9]|2[0-3])/BTCUSDT_trades\.parquet)\r?\n"
).fullmatch


class _Window(NamedTuple):
    """Five minutes of observed prices and evidence at the right boundary."""
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    volume: Decimal | None
    first_chain: int | None
    last_chain: int | None
    boundary_chain: int
    receipt_ns: int
    available_at: int


@dataclass(frozen=True)
class _Mark:
    candle: Candle | None
    affected: bool
    confirmed: bool
    receipt_ns: int
    next_minute: bool


@dataclass(frozen=True)
class _Screen:
    first: date
    end: date
    five: tuple[_Mark, ...]
    four: tuple[_Mark, ...]
    affected: bytes
    market: bytes
    gaps: Counter
    absent: Counter
    exception_used: bool
    price_hours: Counter
    price_windows: frozenset[int]


def _entries(record):
    ti._check_memory(record)
    entries = {}
    with record.open("rb") as stream:
        while line := stream.readline(256):
            match = _ENTRY(line)
            require(match, "invalid digest record")
            try:
                date.fromisoformat(match[3].decode("ascii"))
            except ValueError:
                raise ResearchError("invalid digest record") from None
            key = match[2]
            require(key not in entries, "repeated hour digest")
            entries[key] = match[1]
    return entries


def _snapshot(path, digest):
    ti._check_memory(path)
    data = ti._bytes(path)
    require(sha256(data).hexdigest().encode("ascii") == digest, "hour file digest mismatch")
    return data


def _hours(raw, entries, first):
    lo = ti._midnight(first)
    for hour in range(-1, ((2**63 - 1) // _NS - lo) // _HOUR + 1):
        day = first + timedelta(days=hour // 24)
        name = f"binance_futures/{day}/{hour % 24:02}/BTCUSDT_trades.parquet"
        key = name.encode("ascii")
        require(key in entries, "missing hour digest")
        yield lo + hour * _HOUR, raw / name, entries[key]
    raise ResearchError("no end boundary within the receipt timestamp range")


def _affect(flags, lo, left, right):
    start = max(0, (left - lo) // MINUTE)
    stop = min(len(flags), (right - lo) // MINUTE + 1)
    if start < stop:
        flags[start:stop] = b"\1" * (stop - start)


def _observe(hours, lo, stop, affected, market):
    windows, used = [], []
    gaps, absent = Counter(), Counter()
    exception_used = False
    price_hours, price_windows = Counter(), set()
    previous = first_chain = last_chain = None
    last_time = latest = chain = 0
    boundary = lo + _FIVE
    o = h = l = c = volume = None
    for hour, path, digest in hours:
        lower, upper = hour * _NS, min(2**63, (hour + _HOUR) * _NS)
        data = _snapshot(path, digest)
        number = None
        for receipt, event, symbol, number, price, qty, execution, maker, kind in ti.read_trades(path, data):
            require(type(number) is int and 0 < number < 2**63
                    and (previous is None or number > previous), "invalid or nonincreasing trade number")
            require(type(receipt) is int and type(event) is int and type(execution) is int
                    and type(maker) is bool and type(symbol) is str and symbol == "BTCUSDT",
                    "wrong value type or symbol")
            require(lower <= receipt < upper and execution >= _EARLIEST and execution >= last_time
                    and execution * _NS < receipt and event * _NS <= receipt, "invalid trade times")
            if execution > event:
                require(hour == _EXCEPTION_HOUR and not exception_used and execution == event + 1
                        and _EXCEPTION_DAY <= event and execution < _EXCEPTION_DAY + 24 * _HOUR,
                        "invalid trade times")
                exception_used = True
                _affect(affected, lo, event, execution)
            require(type(price) is str and type(qty) is str and _QUANTITY(qty), "invalid price or quantity")
            if not _PRICE(price):
                require(type(kind) is str and kind == "MARKET" and _PRICE_DAY <= hour < _PRICE_DAY + 24 * _HOUR
                        and execution >= _PRICE_DAY and _EXCEPTION_PRICE(price), "invalid price or quantity")
                # Limits cover every file read. Candle membership follows execution time.
                price_hours[hour] += 1
                require(len(price_hours) <= 3 and price_hours.total() <= 44, "invalid price or quantity")
                price_windows.add(execution - execution % _FIVE)
            require(type(kind) is str and kind in ("MARKET", "INSURANCE_FUND", "NA"), "unknown trade type")
            if kind == "MARKET":
                # Longer validated prices can only have extra fractional zeros.
                if len(price) > 18:
                    price = price.rstrip("0")
                p, q = Decimal(price), Decimal(qty[:19])
                require(p and q, "zero market price or quantity")

            # Two observations belong to the same chain iff no number between them is absent.
            if previous is not None and number != previous + 1:
                chain += 1
                if last_time < stop and execution >= lo:
                    day = max(0, (last_time - lo) // (24 * _HOUR))
                    gaps[day] += 1
                    absent[day] += number - previous - 1
                    _affect(affected, lo, last_time, execution)
            previous, last_time = number, execution
            if receipt > latest:
                latest = receipt
            while execution >= boundary and boundary <= stop:
                windows.append(_Window(o, h, l, c, volume, first_chain, last_chain,
                                       chain, receipt, (latest + _NS - 1) // _NS))
                boundary += _FIVE
                first_chain = last_chain = o = h = l = c = volume = None
            if kind != "MARKET" or execution < lo or execution >= stop:
                continue
            market[(execution - lo) // MINUTE] = 1
            if first_chain is None:
                first_chain = chain
                o = h = l = p
                volume = q
            else:
                if p > h:
                    h = p
                if p < l:
                    l = p
                volume += q
            c, last_chain = p, chain
        require(number is not None, "empty hour")
        del data, price, qty
        used.append((path, digest))
        if last_time >= stop:
            break

    for path, digest in used:
        _snapshot(path, digest)
    return windows, gaps, absent, exception_used, price_hours, frozenset(price_windows)


def _candle_price(value):
    price = value.normalize()
    return price if price.same_quantum(_HUNDREDTH) else price.quantize(_TENTH)


def _series(windows, lo, market, affected, frame, minutes):
    width = minutes // 5
    for i in range(0, len(windows), width):
        j = i + width
        boundary = windows[j - 1]
        damaged = any(affected[5*i:5*j])
        prices = [w for w in windows[i:j] if w.open is not None]
        if not prices:
            yield _Mark(None, damaged, False, boundary.receipt_ns, False)
            continue
        start = lo + i * _FIVE
        values = (prices[0].open, max(w.high for w in prices), min(w.low for w in prices), prices[-1].close)
        volume = None if damaged else Decimal(format(sum(w.volume for w in prices), ".3f"))
        bar = Candle("BTCUSDT", "last", frame, start, start + minutes * MINUTE,
                     boundary.available_at, *map(_candle_price, values), volume)
        last = prices[-1].last_chain
        following = j < len(windows) and market[5*j] and windows[j].first_chain == last
        yield _Mark(bar, damaged, last == boundary.boundary_chain, boundary.receipt_ns, bool(following))


def _build(raw, record, first, end):
    """Return both series in UTC slots with their marks, including empty slots."""
    first, end = ti._dates(first, end)
    require((end - first).days <= 100, "period exceeds 100 days")
    raw, record = ti._folder(raw), ti._folder(record)
    lo, stop = ti._midnight(first), ti._midnight(end)
    affected = bytearray((stop - lo) // MINUTE)
    market = bytearray(len(affected))
    with localcontext(ARITHMETIC):
        hours = _hours(raw, _entries(record), first)
        windows, gaps, absent, used, price_hours, price_windows = _observe(hours, lo, stop, affected, market)
        five = tuple(_series(windows, lo, market, affected, "5m", 5))
        four = tuple(_series(windows, lo, market, affected, "4h", 240))
    return _Screen(first, end, five, four, bytes(affected), bytes(market), gaps, absent, used,
                   price_hours, price_windows)


def _periods(first, end):
    """Day offsets for the whole period and each (possibly partial) UTC month."""
    yield "Whole period", 0, (end - first).days
    day = first
    while day < end:
        following = min(end, (day.replace(day=1) + timedelta(days=31)).replace(day=1))
        yield day.strftime("%Y-%m"), (day - first).days, (following - first).days
        day = following


def _counts(frame, marks):
    missing = sum(m.candle is None for m in marks)
    affected = sum(m.affected for m in marks)
    confirmed = received_late = available_late = 0
    for mark in marks:
        if mark.confirmed:
            confirmed += 1
            deadline = mark.candle.end + sr._DEADLINE
            received_late += mark.receipt_ns > deadline * _NS
            available_late += mark.candle.available_at > deadline
    return (f"  {frame} candles {len(marks)} | affected {affected} | without a market trade {missing} "
            f"| confirmed {confirmed} | not confirmed {len(marks) - missing - confirmed} "
            f"| built {len(marks) - missing}\n"
            f"    Among confirmed | confirming trade received late {received_late} "
            f"| calculated availability late {available_late}")


def _price_counts(frame, marks, starts):
    bars = [m.candle for m in marks if m.candle is not None and m.candle.start in starts]

    def count(field):
        return sum(getattr(bar, field).same_quantum(_HUNDREDTH) for bar in bars)

    close = "4h closes with a second decimal" if frame == "4h" else "close"
    return (f"  {frame} candles containing a price exception {len(bars)} | open {count('open')} "
            f"| high {count('high')} | low {count('low')} | {close} {count('close')}")


def _quality(screen, periods):
    lines = ["Data quality | approved timestamp exception used " + ("yes" if screen.exception_used else "no"),
             f"Approved price exception | trades {screen.price_hours.total()} | hour files {len(screen.price_hours)}",
             "These prices are used exactly as observed. The reason for their second decimal is unknown. "
             "This makes no statement about the tick size.",
             "Candle counts include empty intervals. Close counts cover built candles only."]
    four_starts = {t - t % (4 * _HOUR) for t in screen.price_windows}
    for label, start, stop in periods:
        days = range(start, stop)
        affected = screen.affected[start*1440:stop*1440]
        hours = sum(any(affected[i:i+60]) for i in range(0, len(affected), 60))
        five, four = screen.five[start*288:stop*288], screen.four[start*6:stop*6]
        lines.extend([
            f"{label} | discontinuities {sum(screen.gaps[d] for d in days)} "
            f"| absent numbers {sum(screen.absent[d] for d in days)}",
            f"  Affected minutes {sum(affected)} | affected hours {hours} "
            f"| minutes without a market trade {screen.market[start*1440:stop*1440].count(0)}",
            _counts("5m", five),
            _counts("4h", four),
            _price_counts("5m", five, screen.price_windows),
            _price_counts("4h", four, four_starts),
        ])
    return "\n".join(lines)


def _classify(candles, marks, readings):
    # Keep all indicator dependencies. Only withhold unknown signals from pairing.
    unknown = {i: sr._Signal(i, r.signal, "unknown")
               for i, (m, r) in enumerate(zip(marks, readings, strict=True))
               if r.signal is not None and not m.confirmed}
    if not unknown:
        return sr._classify(candles, readings)
    known, active = sr._classify(candles, (replace(r, signal=None) if i in unknown else r
                                            for i, r in enumerate(readings)))
    signals = []
    last_unknown = -1
    for event in merge(known, unknown.values(), key=attrgetter("index")):
        if event.kind == "unknown":
            last_unknown = event.index
        elif event.completed and last_unknown > event.completed.start:
            updated = replace(event, completed=replace(event.completed, contains_late=True))
            if active is event:
                active = updated
            event = updated
        signals.append(event)
    return signals, active


def _next_minute(candles, marks, event):
    if not marks[event.index].next_minute:
        return "not available"
    return sr._next_minute(candles, event)


def _comparisons(candles, marks, signals):
    """Index by completion. A pair fits iff it starts in its final candle's stretch."""
    starts = [None] * len(marks)
    restarted = set()
    for damaged, group in groupby(range(len(marks)), key=lambda i: marks[i].affected):
        if damaged:
            continue
        indices = list(group)
        start, end = indices[0], indices[-1] + 1
        starts[start:end] = [start] * len(indices)
        stretch = candles[start:end]
        ti._check_memory("SuperTrend")
        events, _ = sr._classify(stretch, supertrend(stretch))
        for event in events:
            if event.completed:
                restarted.add((event.completed.start + start, event.index + start, event.completed.direction))

    outcomes = {}
    for event in signals:
        pair = event.completed
        if pair is None:
            continue
        start = starts[event.index]
        if start is None or pair.start < start:
            result = "affected"
        elif pair.start < start + 9:
            result = "warm-up"
        elif (pair.start, event.index, pair.direction) in restarted:
            result = "initial" if start == 0 else "reproduced"
        else:
            result = "not reproduced"
        outcomes[event.index] = result
    return outcomes


def _comparison_lines(events, comparisons):
    counts = Counter(comparisons[e.index] for e in events)
    reproduced = [e.completed for e in events if comparisons[e.index] in ("initial", "reproduced")]
    comparable = len(reproduced) + counts["not reproduced"]
    return (f"  Restart comparison | completed pairs {len(events)} | comparable {comparable} "
            f"| reproduced {len(reproduced)} | not reproduced {counts['not reproduced']}\n"
            f"  Not comparable | affected candle {counts['affected']} | warm-up {counts['warm-up']}\n"
            f"  Reproduced pairs {len(reproduced)} | in the stretch starting with the period {counts['initial']}\n"
            + sr._movements(reproduced))


def _section(label, candles, start, count, warmup, directions, signals, outcomes, comparisons):
    warming = min(count, max(0, warmup - start))
    heading = f"{label} | candles {count} | warm-up {warming}"
    if warming == count:
        heading += " | not covered"
    elif warming:
        heading += f" | partly covered from {sr._utc(candles[warmup]):%Y-%m-%d %H:%M} UTC"

    lines = [heading]
    classes = Counter((s.signal, s.kind) for s in signals)
    for direction in directions:
        used, late, unknown, ignored = (classes[direction, k] for k in ("used", "late", "unknown", "ignored"))
        lines.append(f"  {direction} signals {used + late + unknown + ignored} | used {used} "
                     f"| late {late} | unknown {unknown} | ignored {ignored}")
    events = [s for s in signals if s.completed]
    pairs = [s.completed for s in events]
    completed = f"  Completed pairs {len(pairs)}"
    if "short" in directions:
        longs = sum(p.direction == "long" for p in pairs)
        completed += f" | long {longs} | short {len(pairs) - longs}"
    lines.append(f"{completed} | containing a late or unknown signal {sum(p.contains_late for p in pairs)}")
    lines.append(sr._movements(pairs))
    lines.append(sr._diagnostic(outcomes[s.index] for s in signals if s.opens))
    if comparisons is not None:
        lines.append(_comparison_lines(events, comparisons))
    return "\n".join(lines)


def _strategy(marks, frame, periods):
    if frame == "5m":
        name, warmup, directions = "SuperTrend (5m)", 9, ("long", "short")
        calculate, per_day = supertrend, 288
        label = "Continuous run | approximate and exploratory"
    else:
        name, warmup, directions = "Hull Suite (4h, long only)", 62, ("buy", "sell")
        calculate, per_day = hull_suite, 6
        label = ("Closes supported by consecutive trade numbers in the provider's files, "
                 "not independently confirmed. First possible signal on candle 63.")
    if any(m.candle is None for m in marks):
        return f"{name} | refused | at least one {frame} interval without a market trade"
    if frame == "4h" and not all(m.confirmed for m in marks):
        return f"{name} | refused | at least one 4h close is not confirmed"

    candles = tuple(m.candle for m in marks)
    ti._check_memory(frame)
    signals, active = _classify(candles, marks, calculate(candles))
    outcomes = {s.index: _next_minute(candles, marks, s) for s in signals if s.opens}
    comparisons = _comparisons(candles, marks, signals) if frame == "5m" else None
    unfinished = "none" if active is None else f"{active.opens} opened {sr._month(candles[active.index])}"
    sections = [f"{name} | unfinished pair {unfinished}", label]
    by_month = {}
    for event in signals:
        by_month.setdefault(sr._month(candles[event.index]), []).append(event)
    for period, start, stop in periods:
        events = signals if period == "Whole period" else by_month.get(period, ())
        sections.append(_section(period, candles, start * per_day, (stop - start) * per_day,
                                 warmup, directions, events, outcomes, comparisons))
    return "\n".join(sections)


def report(raw, record, first, end) -> str:
    screen = _build(raw, record, first, end)
    periods = tuple(_periods(screen.first, screen.end))
    return "\n\n".join([
        f"Signal-only screening | UTC [{screen.first}, {screen.end})\n"
        "No fills, no protective stop, no account result, no funding (unknown).\n"
        "Not an approval of a strategy. No parity with TradingView (A9 is INCOMPLETE).\n"
        "This report does not replace the strict screening of Task 1.36.\n"
        "Used signals open or complete a pair. Movements compare signal closes.\n"
        "Break-even assumes equal entry value per pair and the same rate on entry and exit values.\n"
        "Next minute open versus signal close is a diagnostic, not an executable price. "
        "Shares use all opening signals.\n"
        "Next minute is not available (N/A) on the last candle, if no market trade executes in that minute, "
        "or if numbers break between the candle's last market trade and the next minute's first.",
        "A discontinuity means adjacent observed trade numbers differ by more than one. "
        "The intervening numbers are absent. No independent evidence confirms they were trades. "
        "Unbroken numbers do not prove completeness.\n"
        "The affected interval includes both execution times and everything between them. "
        "Marking every minute, hour and candle it touches is a conservative convention. "
        "It does not prove where anything is missing. The timestamp exception marks event through execution.\n"
        "A confirmed close requires unbroken numbers from the last market trade through the first trade "
        "of any type at or after the boundary.\n"
        "Calculated availability uses observed receipts only. A candle waits for the latest receipt "
        "from the start of reading through the confirming trade, rounded up to a millisecond. "
        "A signal also waits for its indicator dependencies. Receipts of absent trades are unknown.\n"
        "The deadline includes 5,000 ms after candle end. An unconfirmed close makes signal availability "
        "unknown. Late and unknown signals never open or complete a pair.",
        "SuperTrend is approximate and exploratory. Missing highs, lows or closes can change ATR, bands "
        "and trend for an unknown time. Each unaffected stretch restarts with its own assumed trend "
        "and nine warm-up candles.\n"
        "Pairs across an affected candle can never be compared, which favours shorter pairs. "
        "In the stretch starting with the period both calculations are identical, so agreement says nothing. "
        "Reproduction is no proof of accuracy and gives no bound on the error.",
        _quality(screen, periods),
        _strategy(screen.five, "5m", periods),
        _strategy(screen.four, "4h", periods),
    ])


_MEMORY = "insufficient memory for signal report"
_LIMIT = "available physical memory or remaining commit capacity below 2 GiB or unknown"


def _refusal(exc):
    if isinstance(exc, MemoryError) or isinstance(exc.__cause__, MemoryError):
        return _MEMORY
    if isinstance(exc, OSError) or isinstance(exc.__cause__, OSError):
        return "cannot read trade files or digest record"
    if not isinstance(exc, ResearchError):
        return "cannot build signal report"
    if len(exc.args) == 1 and type(exc.args[0]) is str:
        message = exc.args[0]
        if message.startswith("invalid folder: "):
            return "invalid input location"
        for reason in (_LIMIT, "folder inside repository", "file size exceeds 256 MiB",
                       "decompressed size exceeds 256 MiB", "file size changed"):
            if message.endswith(": " + reason):
                return reason
        for reason in ("expected RAW RECORD FIRST END", "invalid UTC date", "invalid day range",
                       "period exceeds 100 days", "invalid digest record", "missing hour digest",
                       "repeated hour digest", "hour file digest mismatch", "empty hour",
                       "no end boundary within the receipt timestamp range", "invalid trade times",
                       "invalid or nonincreasing trade number", "wrong value type or symbol",
                       "invalid price or quantity", "unknown trade type", "zero market price or quantity"):
            if message == reason:
                return reason
    return "invalid trade data"


def main(argv=None):
    output = None
    try:
        args = sys.argv[1:] if argv is None else argv
        require(len(args) == 4, "expected RAW RECORD FIRST END")
        output = report(*args) + "\n"
        sr._write(sys.stdout, output)
        return 0
    except Exception as exc:
        failure = exc

    # As in Task 1.36, keep both diagnostics outside the previous exception handler.
    try:
        reason = _refusal(failure) if output is None else "cannot write signal report"
    except MemoryError:
        reason = _MEMORY
    except Exception:
        reason = "cannot determine why the signal report failed"
    del failure
    try:
        sr._write(sys.stderr, reason + "\n")
    except Exception:
        pass
    return 1


if __name__ == "__main__":
    sys.exit(main())
