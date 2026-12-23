"""Offline isolated margin and entry checks for one linear BTC/USDT position."""

from dataclasses import dataclass
from decimal import Decimal, localcontext

from btclab.ledger.money import ARITHMETIC, Number, number, ratio


class MarginError(ValueError):
    """Malformed position or proposed entry."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class MarginState:
    initial_margin: Decimal
    maintenance_margin: Decimal
    isolated_equity: Decimal
    buffer: Decimal
    liquidation_threshold: Decimal | None
    liquidation: bool
    reason: str


@dataclass(frozen=True)
class EntryScreen:
    accepted: bool
    reasons: tuple[str, ...]
    entry_fee: Decimal
    required_funds: Decimal
    at_mark: MarginState
    at_stop: MarginState


def _amount(name: str, value: Number) -> Decimal:
    reason = "invalid_stop" if name == "stop" else "invalid_input"
    try:
        amount = number(value)
    except (TypeError, ValueError) as exc:
        raise MarginError(reason, f"invalid {name}: {exc}") from exc
    if name in ("maintenance_rate", "entry_fee_rate"):
        if not 0 <= amount < 1:
            raise MarginError(reason, f"{name} must be nonnegative and below 1")
    elif name == "available":
        if amount < 0:
            raise MarginError(reason, "available must be nonnegative")
    elif name != "settled_funding" and amount <= 0:
        raise MarginError(reason, f"{name} must be positive")
    return amount


def _inputs(side, quantity, entry, mark, leverage, maintenance_rate):
    if type(side) is not str or side not in ("long", "short"):
        raise MarginError("invalid_input", "side must be long or short")
    direction = 1 if side == "long" else -1
    return (direction, _amount("quantity", quantity), _amount("entry", entry),
            _amount("mark", mark), _amount("leverage", leverage),
            _amount("maintenance_rate", maintenance_rate))


def _state(direction, quantity, entry, mark, leverage, rate, funding):
    notional = quantity * entry
    pnl = direction * quantity * (mark - entry)
    maintenance = quantity * mark * rate

    # Keep the common denominator (leverage) until reporting each quotient.
    scaled_collateral = notional + funding * leverage
    scaled_equity = scaled_collateral + pnl * leverage
    scaled_buffer = scaled_equity - maintenance * leverage
    if scaled_buffer > 0:
        reason = "above_maintenance"
    elif scaled_buffer == 0:
        reason = "at_maintenance"
    else:
        reason = "below_maintenance"

    numerator = notional * leverage - direction * scaled_collateral
    denominator = quantity * leverage * (1 - direction * rate)
    threshold = ratio(numerator, denominator) if numerator > 0 else None
    return MarginState(ratio(notional, leverage), maintenance, ratio(scaled_equity, leverage),
                       ratio(scaled_buffer, leverage), threshold, scaled_buffer <= 0, reason)


def margin_state(
    *, side: str, quantity: Number, entry: Number, mark: Number, leverage: Number,
    maintenance_rate: Number, settled_funding: Number,
) -> MarginState:
    """Check isolated equity at the mark, including signed settled funding."""
    with localcontext(ARITHMETIC):
        inputs = _inputs(side, quantity, entry, mark, leverage, maintenance_rate)
        return _state(*inputs, _amount("settled_funding", settled_funding))


def screen_entry(
    *, side: str, quantity: Number, entry: Number, mark: Number, stop: Number, tick: Number,
    leverage: Number, maintenance_rate: Number, entry_fee_rate: Number, available: Number,
) -> EntryScreen:
    """Check funds and both marks for a proposed entry with zero settled funding."""
    with localcontext(ARITHMETIC):
        direction, q, entry, mark, leverage, rate = _inputs(
            side, quantity, entry, mark, leverage, maintenance_rate)
        stop = _amount("stop", stop)
        tick = _amount("tick", tick)
        fee_rate = _amount("entry_fee_rate", entry_fee_rate)
        available = _amount("available", available)
        if entry % tick:
            raise MarginError("invalid_input", "entry must lie on a tick")
        if stop % tick or direction * (entry - stop) <= 0 or direction * (mark - stop) <= 0:
            raise MarginError("invalid_stop", "stop must be on a tick beyond both entry and mark "
                              "in the adverse direction")

        at_mark = _state(direction, q, entry, mark, leverage, rate, 0)
        at_stop = _state(direction, q, entry, stop, leverage, rate, 0)
        notional = q * entry
        fee = notional * fee_rate
        scaled_required = notional + fee * leverage
        reasons = []
        if scaled_required > available * leverage:
            reasons.append("insufficient_funds")
        if at_mark.liquidation:
            reasons.append("liquidation_at_mark")
        if at_stop.liquidation:
            reasons.append("liquidation_at_stop")
        return EntryScreen(not reasons, tuple(reasons), fee, ratio(scaled_required, leverage),
                           at_mark, at_stop)
