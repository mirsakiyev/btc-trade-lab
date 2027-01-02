"""Offline close-to-close signal screening for SuperTrend and Hull Suite."""

import io
import os
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from fractions import Fraction
from statistics import median

from btclab import trade_import
from btclab.hull import hull_suite
from btclab.research.records import ResearchError, require
from btclab.supertrend import supertrend


_DEADLINE = 5_000
_OPENS = {"long": "long", "short": "short", "buy": "long", "sell": None}
_OUTCOMES = ("worse", "equal", "better", "not available")


@dataclass(frozen=True)
class _Pair:
    start: int
    direction: str
    ratio: Fraction
    contains_late: bool


@dataclass(frozen=True)
class _Signal:
    index: int
    signal: str
    kind: str
    opens: str | None = None
    completed: _Pair | None = None


def _classify(candles, readings):
    """Only the current signal can change the open pair. Indices are candle indices."""
    signals = []
    active = None
    contains_late = False
    for i, (bar, result) in enumerate(zip(candles, readings, strict=True)):
        signal = result.signal
        if signal is None:
            continue
        if result.available_at > bar.end + _DEADLINE:
            signals.append(_Signal(i, signal, "late"))
            if active is not None:
                contains_late = True
            continue

        # A Hull sell leaves no pair open, so it also changes nothing when flat.
        opens = _OPENS[signal]
        if opens == (active.opens if active else None):
            signals.append(_Signal(i, signal, "ignored"))
            continue

        completed = None
        if active is not None:
            ratio = Fraction(bar.close) / Fraction(candles[active.index].close)
            completed = _Pair(active.index, active.opens, ratio, contains_late)
        event = _Signal(i, signal, "used", opens, completed)
        signals.append(event)
        active = event if opens else None
        contains_late = False
    return signals, active


def _next_minute(candles, event):
    i = event.index
    if i + 1 == len(candles):
        return "not available"
    # Consecutive complete candles start with the open of their first minute.
    close, following = candles[i].close, candles[i + 1].open
    if following == close:
        return "equal"
    return "worse" if (following > close) == (event.opens == "long") else "better"


def _percent(n, d):
    if not d:
        return "N/A"
    # Round exactly once, ties to even. Preserve the sign even below one display unit.
    units, remainder = divmod(abs(n) * 1_000_000, d)
    if 2 * remainder > d or (2 * remainder == d and units % 2):
        units += 1
    return f"{'-' if n < 0 else ''}{units // 10000}.{units % 10000:04d}%"


def _measure(pairs):
    """Individual moves, then total movement and fee base over a common denominator."""
    moves, terms = [], []
    for pair in pairs:
        x, e = pair.ratio.as_integer_ratio()
        change = x - e if pair.direction == "long" else e - x
        moves.append(Fraction(change, e))
        terms.append((change, e + x, e))

    # A running rational sum can grow by a denominator on every addition.
    # Merge similar-sized terms, keeping both sums on the same scale.
    while len(terms) > 1:
        it = iter(terms)
        merged = [(a * f + b * d, u * f + v * d, d * f)
                  for (a, u, d), (b, v, f) in zip(it, it)]
        if len(terms) % 2:
            merged.append(terms[-1])
        terms = merged
    gross, base, scale = terms[0]
    return moves, gross, base, scale


def _movements(pairs):
    mean = middle = positive = fee = "N/A"
    if pairs:
        moves, gross, base, scale = _measure(pairs)
        mean = _percent(gross, scale * len(pairs))
        mid = median(moves)
        middle = _percent(mid.numerator, mid.denominator)
        positive = _percent(sum(m > 0 for m in moves), len(pairs))
        fee = _percent(gross, base) if gross > 0 else "none"
    return (f"  Gross movement | mean {mean} | median {middle} | above zero {positive}\n"
            f"  Break-even fee per side {fee} | modeled taker fee 0.05% per side (assumption)")


def _diagnostic(outcomes):
    counts = Counter(outcomes)
    total = counts.total()
    parts = [f"{name} {counts[name]} ({_percent(counts[name], total)})" for name in _OUTCOMES]
    return f"  Next minute | openings {total} | " + " | ".join(parts)


def _utc(bar):
    return datetime.fromtimestamp(bar.start // 1000, timezone.utc)


def _month(bar):
    return _utc(bar).strftime("%Y-%m")


def _section(label, candles, start, count, warmup, directions, signals, outcomes):
    warming = min(count, max(0, warmup - start))
    heading = f"{label} | candles {count} | warm-up {warming}"
    if warming == count:
        heading += " | not covered"
    elif warming:
        heading += f" | partly covered from {_utc(candles[warmup]):%Y-%m-%d %H:%M} UTC"

    lines = [heading]
    classes = Counter((s.signal, s.kind) for s in signals)
    for direction in directions:
        used, late, ignored = (classes[direction, k] for k in ("used", "late", "ignored"))
        lines.append(f"  {direction} signals {used + late + ignored} | used {used} "
                     f"| late {late} | ignored {ignored}")
    pairs = [s.completed for s in signals if s.completed is not None]
    completed = f"  Completed pairs {len(pairs)}"
    if "short" in directions:
        longs = sum(p.direction == "long" for p in pairs)
        completed += f" | long {longs} | short {len(pairs) - longs}"
    lines.append(f"{completed} | containing a late signal {sum(p.contains_late for p in pairs)}")
    lines.append(_movements(pairs))
    lines.append(_diagnostic(outcomes[s.index] for s in signals if s.opens))
    return "\n".join(lines)


def _strategy(candles, timeframe):
    if timeframe == "5m":
        name, warmup, directions = "SuperTrend (5m)", 9, ("long", "short")
        calculate = supertrend
    else:
        name, warmup, directions = "Hull Suite (4h, long only)", 62, ("buy", "sell")
        calculate = hull_suite
    signals, active = _classify(candles, calculate(candles))
    outcomes = {s.index: _next_minute(candles, s) for s in signals if s.opens}
    months = Counter(_month(bar) for bar in candles)
    by_month = defaultdict(list)
    for event in signals:
        by_month[_month(candles[event.index])].append(event)

    unfinished = "none" if active is None else f"{active.opens} opened {_month(candles[active.index])}"
    sections = [f"{name} | unfinished pair {unfinished}",
                _section("Whole period", candles, 0, len(candles), warmup, directions, signals, outcomes)]
    start = 0
    for month, count in months.items():
        sections.append(_section(month, candles, start, count, warmup, directions, by_month[month], outcomes))
        start += count
    return "\n".join(sections)


def report(folder, first, end) -> str:
    """Build both sections before publishing anything. The end day is exclusive."""
    first, end = trade_import._dates(first, end)
    require((end - first).days <= 366, "period exceeds 366 days")
    parts = [
        f"Signal-only screening | UTC [{first}, {end})\n"
        "No fills, no protective stop, no account result, no funding (unknown).\n"
        "Not an approval of a strategy. No parity with TradingView (A9 is INCOMPLETE).\n"
        "Used signals open or complete a pair. Movements compare signal closes.\n"
        "Break-even assumes equal entry value per pair and the same rate on entry and exit values.\n"
        "Next minute open versus signal close is a diagnostic, not an executable price. "
        "Shares use all opening signals."
    ]
    for timeframe in ("5m", "4h"):
        trade_import._check_memory(timeframe)
        candles = trade_import.load_candles(folder, first, end, timeframe)
        trade_import._check_memory(timeframe)
        parts.append(_strategy(candles, timeframe))
        del candles
    return "\n\n".join(parts)


def _refusal(exc):
    if isinstance(exc, MemoryError):
        return "insufficient memory for signal report"
    # _read may wrap a refusal from the folder, memory or continuity check.
    if isinstance(exc, ResearchError) and isinstance(exc.__cause__, ResearchError):
        exc = exc.__cause__
    if isinstance(exc, OSError) or isinstance(exc.__cause__, OSError):
        return "cannot read candle files or folder"
    if not isinstance(exc, ResearchError):
        return "cannot build signal report"

    # Only return our own literals. Even a conversion error can quote a private field.
    if len(exc.args) == 1 and type(exc.args[0]) is str:
        message = exc.args[0]
        if message.startswith("invalid folder: "):
            return "invalid candle folder"
        for reason in ("expected FOLDER FIRST END", "invalid UTC date", "invalid day range",
                       "period exceeds 366 days", "folder inside repository", "missing minutes",
                       "discontinuity in minutes, numbers or availability",
                       "available physical memory or remaining commit capacity below 2 GiB or unknown"):
            if message == reason or message.endswith(": " + reason):
                return reason
    return "invalid candle data"


def _write(stream, text):
    if not isinstance(stream, io.TextIOWrapper):
        if stream.write(text) != len(text):
            raise OSError("incomplete text write")
        stream.flush()
        return

    # A failed BufferedWriter.flush() can leave bytes queued for shutdown.
    # Drain earlier output first, then keep our bytes local until accepted.
    stream.flush()
    target = stream.buffer
    while isinstance(target, (io.BufferedWriter, io.BufferedRandom)):
        target.flush()
        target = target.raw
    pending = memoryview(text.replace("\n", os.linesep).encode(stream.encoding, stream.errors))
    while pending:
        written = target.write(pending)
        if written is None or not 0 < written <= len(pending):
            raise OSError("incomplete output write")
        pending = pending[written:]
    target.flush()


def main(argv=None):
    output = None
    try:
        args = sys.argv[1:] if argv is None else argv
        require(len(args) == 3, "expected FOLDER FIRST END")
        output = report(*args) + "\n"
        _write(sys.stdout, output)
        return 0
    except Exception as exc:
        failure = exc

    # Leave each handler before the next operation so a new failure cannot
    # inherit the private exception as its context.
    try:
        reason = _refusal(failure) if output is None else "cannot write signal report"
    except MemoryError:
        reason = "insufficient memory for signal report"
    except Exception:
        reason = "cannot determine why the signal report failed"
    del failure
    try:
        _write(sys.stderr, reason + "\n")
    except Exception:
        pass  # No other channel is safe for a refusal.
    return 1


if __name__ == "__main__":
    sys.exit(main())
