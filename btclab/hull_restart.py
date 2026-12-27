"""Restart of the offline Hull Suite simulation from a run journal. This gives no permission to trade."""

from decimal import Decimal
from pathlib import Path

from btclab.hull_replay import _inputs, _trades
from btclab.research import Config, RunJournal
from btclab.supertrend_replay import _deliveries, _Market, _Minutes, _Recovery
from btclab.supertrend_restart import _complete, _identity


def _prepare(run_id, config, opening_cash, minutes, market, recovery):
    """Simulate first. Return what identifies the run, and all its calls."""
    minutes = _deliveries(minutes)
    approved, records = _inputs(config, opening_cash, minutes, market, recovery)
    run = _trades(run_id, approved, opening_cash, records)
    calls = [("process", record) for record in records]
    return _identity("hull suite", run_id, approved, run, minutes, calls), calls


def start_hull_suite(
    path: Path | str, run_id: str, config: Config, opening_cash: Decimal | str | int,
    minutes: _Minutes, market: list[_Market] | tuple[_Market, ...],
    *, recovery: list[_Recovery] | tuple[_Recovery, ...] = (),
) -> RunJournal:
    """Simulate as run_hull_suite does, and store every call in a new file."""
    identity, calls = _prepare(run_id, config, opening_cash, minutes, market, recovery)
    return _complete(RunJournal.create(path, *identity), identity, calls)


def resume_hull_suite(
    path: Path | str, run_id: str, config: Config, opening_cash: Decimal | str | int,
    minutes: _Minutes, market: list[_Market] | tuple[_Market, ...],
    *, recovery: list[_Recovery] | tuple[_Recovery, ...] = (),
) -> RunJournal:
    """Open the file of an interrupted simulation with the same input and complete it."""
    identity, calls = _prepare(run_id, config, opening_cash, minutes, market, recovery)
    return _complete(RunJournal.open(path), identity, calls)
