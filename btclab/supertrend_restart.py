"""Restart of the offline SuperTrend simulation from a run journal. This gives no permission to trade."""

from decimal import Decimal
from hashlib import sha256
from itertools import chain
from pathlib import Path

from btclab.research import Config, ContinuityError, RunJournal
from btclab.research.journal import _dump
from btclab.supertrend_replay import _deliveries, _inputs, _Market, _Minutes, _Recovery, _trades


def _prepare(run_id, config, opening_cash, minutes, market, recovery):
    """Simulate first. Return what identifies the run, and all its calls."""
    minutes = _deliveries(minutes)
    approved, records = _inputs(config, opening_cash, minutes, market, True, recovery)
    run, calls = _trades(run_id, approved, opening_cash, records)
    return _identity("supertrend trades", run_id, approved, run, minutes, calls), calls


def _identity(simulation, run_id, approved, run, minutes, calls):
    """Return the run ID with the fingerprint, the Config and the opening cash."""
    # The journal knows only the calls made so far. The fingerprint also pins the minutes and the later calls.
    digest = sha256(simulation.encode() + b"\n")
    # Item by item, so that _dump also checks the range of the times.
    for item in chain.from_iterable(chain(minutes, calls)):
        digest.update(_dump(item).encode() + b"\n")
    return f"{run_id}:{digest.hexdigest()}", approved, run.account.opening_cash


def _complete(journal, identity, calls):
    """Check the stored calls, then make the remaining ones. After an error the file is closed."""
    try:
        if journal.paused:
            # A retry through the journal would ignore times of receipt. Compare the stored text instead.
            stored = [(call, value) for _, call, value, _ in journal._ops]
            due = [(call, _dump(value)) for call, value in calls[:len(stored)]]
            if ((journal.run_id, journal.config, journal.opening_cash) != identity or stored[:len(due)] != due
                    or any(call == "process" for call, _ in stored[len(due):])):
                raise ContinuityError("different run, strategy, configuration, opening cash or input history")
            journal.resume(journal.sequence)
        for call, value in calls[journal.sequence:]:
            getattr(journal, call)(journal.sequence + 1, value)
        return journal
    except BaseException:
        journal.close()
        raise


def start_supertrend_trades(
    path: Path | str, run_id: str, config: Config, opening_cash: Decimal | str | int,
    minutes: _Minutes, market: list[_Market] | tuple[_Market, ...],
    *, recovery: list[_Recovery] | tuple[_Recovery, ...] = (),
) -> RunJournal:
    """Simulate as run_supertrend_trades does, and store every call in a new file."""
    identity, calls = _prepare(run_id, config, opening_cash, minutes, market, recovery)
    return _complete(RunJournal.create(path, *identity), identity, calls)


def resume_supertrend_trades(
    path: Path | str, run_id: str, config: Config, opening_cash: Decimal | str | int,
    minutes: _Minutes, market: list[_Market] | tuple[_Market, ...],
    *, recovery: list[_Recovery] | tuple[_Recovery, ...] = (),
) -> RunJournal:
    """Open the file of an interrupted simulation with the same input and complete it."""
    identity, calls = _prepare(run_id, config, opening_cash, minutes, market, recovery)
    return _complete(RunJournal.open(path), identity, calls)
