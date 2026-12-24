"""Offline sizing and isolated margin screening for one proposed BTC entry."""

from dataclasses import dataclass

from btclab.ledger.money import Number
from btclab.margin import EntryScreen, MarginError, screen_entry
from btclab.sizing import Sizing, SizingError, size_entry


@dataclass(frozen=True)
class EntryDecision:
    approved: bool
    stage: str | None
    reasons: tuple[str, ...]
    message: str | None
    sizing: Sizing | None
    screen: EntryScreen | None


def validate_entry(
    *, side: str, preset: str, equity: Number, entry: Number, tick: Number,
    quantity_step: Number, minimum_quantity: Number, entry_fee_rate: Number,
    exit_fee_rate: Number, minimum_notional: Number = 0, stop: Number | None = None,
    quantity: Number | None = None, available: Number | None = None,
    allocation: Number | None = None, leverage: Number | None = None,
    risk_percent: Number = "2.5", slippage: Number = 0, funding: Number = 0,
    mark: Number, maintenance_rate: Number,
) -> EntryDecision:
    """Size once, then screen the resulting quantity and stop at the configured leverage."""
    if leverage is None and type(preset) is str:
        leverage = {"day": 5, "swing": 3}.get(preset)
    if available is None:
        available = equity

    try:
        sizing = size_entry(
            side=side, preset=preset, equity=equity, entry=entry, tick=tick,
            quantity_step=quantity_step, minimum_quantity=minimum_quantity,
            entry_fee_rate=entry_fee_rate, exit_fee_rate=exit_fee_rate,
            minimum_notional=minimum_notional, stop=stop, quantity=quantity,
            available=available, allocation=allocation, leverage=leverage,
            risk_percent=risk_percent, slippage=slippage, funding=funding,
        )
    except SizingError as exc:
        if exc.reason == "recheck":
            raise
        return EntryDecision(False, "sizing", (exc.reason,), str(exc), None, None)

    try:
        screen = screen_entry(
            side=side, quantity=sizing.quantity, entry=entry, mark=mark, stop=sizing.stop,
            tick=tick, leverage=leverage, maintenance_rate=maintenance_rate,
            entry_fee_rate=entry_fee_rate, available=available,
        )
    except MarginError as exc:
        return EntryDecision(False, "screening", (exc.reason,), str(exc), sizing, None)

    stage = None if screen.accepted else "screening"
    return EntryDecision(screen.accepted, stage, screen.reasons, None, sizing, screen)
