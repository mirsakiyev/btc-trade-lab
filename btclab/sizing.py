"""Offline sizing of one linear BTC entry and its protective stop."""

from dataclasses import dataclass
from decimal import Decimal, localcontext

from btclab.ledger.money import ARITHMETIC, Number, number, ratio


class SizingError(ValueError):
    """A proposed entry could not be sized."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class Sizing:
    requested_quantity: Decimal
    quantity: Decimal
    stop: Decimal
    stop_source: str
    notional: Decimal
    effective_leverage: Decimal
    collateral_used: Decimal
    collateral_unused: Decimal
    risk_budget: Decimal
    loss_before_costs: Decimal
    loss_after_costs: Decimal
    adjustments: tuple[str, ...]


def _amount(name: str, value: Number, *, allow_zero=False) -> Decimal:
    reason = "invalid_stop" if name == "stop" else "invalid_input"
    try:
        amount = number(value)
    except (TypeError, ValueError) as exc:
        raise SizingError(reason, f"invalid {name}: {exc}") from exc
    if amount < 0 or (amount == 0 and not allow_zero):
        raise SizingError(reason, f"{name} must be {'nonnegative' if allow_zero else 'positive'}")
    return amount


def _derived_stop(entry, direction, tick, quantity, budget, fixed_cost, exit_rate):
    # Each adverse tick lowers the exit fee for a long and raises it for a short.
    remaining = budget - quantity * (fixed_cost + exit_rate * entry)
    per_tick = quantity * tick * (1 + direction * exit_rate)
    stop = entry + direction * tick * (remaining // per_tick)
    if stop <= 0:
        raise SizingError("no_valid_stop", "derived stop would be zero or negative")
    return stop


def size_entry(
    *, side: str, preset: str, equity: Number, entry: Number, tick: Number,
    quantity_step: Number, minimum_quantity: Number, entry_fee_rate: Number,
    exit_fee_rate: Number, minimum_notional: Number = 0, stop: Number | None = None,
    quantity: Number | None = None, available: Number | None = None,
    allocation: Number | None = None, leverage: Number | None = None,
    risk_percent: Number = "2.5", slippage: Number = 0, funding: Number = 0,
) -> Sizing:
    """Fit the largest allowed whole-step quantity, then derive a stop if needed."""
    if type(side) is not str or side not in ("long", "short"):
        raise SizingError("invalid_input", "side must be long or short")
    if type(preset) is not str or preset not in ("day", "swing"):
        raise SizingError("invalid_input", "preset must be day or swing")
    direction = -1 if side == "long" else 1
    default_leverage = 5 if preset == "day" else 3

    with localcontext(ARITHMETIC):
        equity = _amount("equity", equity)
        entry = _amount("entry", entry)
        tick = _amount("tick", tick)
        step = _amount("quantity_step", quantity_step)
        minimum_quantity = _amount("minimum_quantity", minimum_quantity)
        minimum_notional = _amount("minimum_notional", minimum_notional, allow_zero=True)
        fi = _amount("entry_fee_rate", entry_fee_rate, allow_zero=True)
        fo = _amount("exit_fee_rate", exit_fee_rate, allow_zero=True)
        slippage = _amount("slippage", slippage, allow_zero=True)
        funding = _amount("funding", funding, allow_zero=True)
        risk_percent = _amount("risk_percent", risk_percent)
        leverage = _amount("leverage", default_leverage if leverage is None else leverage)
        available = equity if available is None else _amount("available", available)
        allocation = available if allocation is None else _amount("allocation", allocation)
        if entry % tick:
            raise SizingError("invalid_input", "entry must lie on a tick")
        if fi >= 1:
            raise SizingError("invalid_input", "entry_fee_rate must be below 1")
        if fo >= 1:
            raise SizingError("invalid_input", "exit_fee_rate must be below 1")
        if risk_percent > 100:
            raise SizingError("invalid_input", "risk_percent cannot exceed 100")
        if available > equity:
            raise SizingError("invalid_input", "available cannot exceed equity")
        if allocation > available:
            raise SizingError("invalid_input", "allocation cannot exceed available")

        budget = equity * risk_percent * Decimal("0.01")
        fixed_cost = fi * entry + slippage + funding
        capacity = allocation * leverage
        full_steps = capacity // (entry * step)
        requested = full_steps * step if quantity is None else _amount("quantity", quantity)
        # Scale the funds inequality by leverage to keep every step count exact.
        limits = {
            "step": requested // step,
            "leverage": full_steps,
            "funds": (available * leverage) // (step * entry * (1 + fi * leverage)),
        }
        source = "derived" if stop is None else "strategy"
        if stop is not None:
            stop = _amount("stop", stop)
            if stop % tick or direction * (stop - entry) <= 0:
                raise SizingError("invalid_stop", "stop must be on a tick on the losing side of entry")
        # Loss grows with distance, so a derived stop needs room for at least one tick.
        risk_price = entry + direction * tick if stop is None else stop
        loss_per_btc = abs(entry - risk_price) + fixed_cost + fo * risk_price
        limits["risk"] = budget // (step * loss_per_btc)

        steps = min(limits.values())
        q = steps * step
        adjustments = ()
        if q < requested:
            adjustments = tuple(name for name, limit in limits.items() if limit == steps)
        notional = q * entry
        detail = f" after reduction by {', '.join(adjustments)}" if adjustments else ""
        if q < minimum_quantity:
            raise SizingError("minimum_quantity", f"quantity below minimum_quantity{detail}")
        if notional < minimum_notional:
            raise SizingError("minimum_notional", f"notional below minimum_notional{detail}")
        if stop is None:
            stop = _derived_stop(entry, direction, tick, q, budget, fixed_cost, fo)

        before = q * abs(entry - stop)
        after = before + q * (fi * entry + fo * stop + slippage + funding)
        if not (
            minimum_quantity <= q <= requested and q % step == 0
            and minimum_notional <= notional <= allocation * leverage
            and notional <= (available - notional * fi) * leverage
            and stop > 0 and stop % tick == 0 and direction * (stop - entry) >= tick
            and after <= budget
        ):
            raise SizingError("recheck", "final quantity or stop violates a sizing rule")

        return Sizing(requested, q, stop, source, notional, ratio(notional, equity),
                      ratio(notional, leverage), ratio(capacity - notional, leverage),
                      budget, before, after, adjustments)
