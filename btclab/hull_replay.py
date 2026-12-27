"""Offline simulation of Hull Suite in the research replay. This gives no permission to trade."""

from dataclasses import dataclass
from decimal import Decimal

from btclab.candles import Candle
from btclab.hull import HullSuite, hull_suite
from btclab.research import CloseRequest, Config, ResearchRun, Signal
from btclab.supertrend_replay import (
    _approve, _candles, _deliveries, _Market, _market_records, _Minutes, _ordered,
)


@dataclass(frozen=True)
class HullInstruction:
    candle: Candle
    result: HullSuite
    record: Signal | CloseRequest


def _instructions(deliveries, contract):
    candles, finals = _candles(deliveries, contract, "4h", "hull:")
    instructions = []
    for candle, result in zip(candles, hull_suite(candles), strict=True):
        if result.signal is None:
            continue
        source_id = f"hull:{contract}:4h:{candle.start}"
        if result.signal == "buy":
            _, bar = finals[candle.end]
            record = Signal(source_id, contract, bar, result.available_at, direction="long")
        else:
            # "sell" closes a long and never opens a short.
            record = CloseRequest(source_id, contract, candle.end, result.available_at)
        instructions.append(HullInstruction(candle, result, record))
    return tuple(instructions)


def hull_instructions(minutes: _Minutes, *, contract: str) -> tuple[HullInstruction, ...]:
    """Link each eligible 4h instruction to its record for the replay."""
    return _instructions(_deliveries(minutes), contract)


def run_hull_suite(
    run_id: str, config: Config, opening_cash: Decimal | str | int,
    minutes: _Minutes, market: list[_Market] | tuple[_Market, ...],
) -> ResearchRun:
    """Simulate one fresh run with consecutive long trades. The caller advances it."""
    approved = _approve(config, opening_cash, "Hull Suite", "swing", short=None,
                        consecutive=True, reversals=False)
    records = _market_records(market, approved.contract, "hull:")
    deliveries = _deliveries(minutes)
    instructions = _instructions(deliveries, approved.contract)
    ordered = _ordered(deliveries, records, [item.record for item in instructions])
    run = ResearchRun(run_id, approved, opening_cash)
    for record in ordered:
        run.process(record)
    return run
