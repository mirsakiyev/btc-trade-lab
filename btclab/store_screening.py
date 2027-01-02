"""Signal-only screening from a single verified minute store."""

import sys
from itertools import groupby

from btclab import gap_screening as gs, minute_store as ms, signal_report as sr, trade_import as ti
from btclab.research.records import require
from btclab.ut_bot import ut_bot


_WARMUP = 10


def _screen(store):
    def marks(frame):
        return tuple(interval.mark for interval in ms._candles(store, frame))

    starts = frozenset(r.start - r.start % gs._FIVE for r in store.rows if r.exceptions)
    return gs._Screen(store.first, store.end, marks("5m"), marks("4h"), store.affected, store.market,
                      store.gaps, store.absent, store.exception_used, store.price_hours, starts)


def _comparisons(candles, marks, signals):
    """Compare UT Bot by completion, including both endpoints in the damage test."""
    pairs = {s.index: s.completed for s in signals if s.completed}
    outcomes = {}
    for affected, group in groupby(range(len(marks)), key=lambda i: marks[i].affected):
        indices = list(group)
        start = indices[0]
        if not affected:
            stretch = candles[start:indices[-1] + 1]
            ti._check_memory("UT Bot")
            events, _ = sr._classify(stretch, ut_bot(stretch))
            restarted = {e.index + start: (e.completed.start + start, e.completed.direction)
                         for e in events if e.completed}
        for i in indices:
            if i not in pairs:
                continue
            pair = pairs[i]
            if affected or pair.start < start:
                result = "affected"
            elif pair.start < start + _WARMUP:
                result = "warm-up"
            elif restarted.get(i) == (pair.start, pair.direction):
                result = "initial" if start == 0 else "reproduced"
            else:
                result = "not reproduced"
            outcomes[i] = result
    return outcomes


def _ut_section(marks, periods):
    if any(m.candle is None for m in marks):
        return "UT Bot (5m) | refused | at least one 5m interval without a market trade"
    candles = tuple(m.candle for m in marks)
    ti._check_memory("UT Bot")
    signals, active = gs._classify(candles, marks, ut_bot(candles))
    outcomes = {s.index: gs._next_minute(candles, marks, s) for s in signals if s.opens}
    comparisons = _comparisons(candles, marks, signals)
    unfinished = "none" if active is None else f"{active.opens} opened {sr._month(candles[active.index])}"
    sections = [f"UT Bot (5m) | unfinished pair {unfinished}", "Continuous run | approximate and exploratory"]
    for label, start, stop in periods:
        events = [s for s in signals if start * 288 <= s.index < stop * 288]
        sections.append(gs._section(label, candles, start * 288, (stop - start) * 288, _WARMUP,
                                    ("long", "short"), events, outcomes, comparisons))
    return "\n".join(sections)


def report(store, digest):
    screen = _screen(ms._read(store, digest))
    periods = tuple(gs._periods(screen.first, screen.end))
    return "\n\n".join([
        f"Signal-only screening | UTC [{screen.first}, {screen.end})\n"
        "Built from a minute store. Trade files were not read again.\n"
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
        "Incomplete volume is marked and no strategy used it. Absent numbers do not measure missing volume.\n"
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
        "UT Bot is approximate and exploratory. Missing highs, lows or closes can change its ATR, line "
        "and signals for an unknown time. Its line is no protective stop. Each unaffected stretch "
        "restarts with ten warm-up candles.\n"
        "Pairs across an affected candle can never be compared, which favours shorter pairs. "
        "In the stretch starting with the period both calculations are identical, so agreement says nothing. "
        "Reproduction is no proof of accuracy and gives no bound on the error.",
        gs._quality(screen, periods),
        gs._strategy(screen.five, "5m", periods),
        _ut_section(screen.five, periods),
        gs._strategy(screen.four, "4h", periods),
    ])


def main(argv=None):
    writing = False
    try:
        args = sys.argv[1:] if argv is None else argv
        require(len(args) == 2, ms._REPORT_USAGE)
        output = report(*args) + "\n"
        writing = True
        sr._write(sys.stdout, output)
        return 0
    except Exception as exc:
        failure = exc
    return ms._fail(failure, False, writing)


if __name__ == "__main__":
    sys.exit(main())
