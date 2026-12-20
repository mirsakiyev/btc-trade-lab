"""Immutable events. Keep unrounded numeric content for identity checks."""

from dataclasses import FrozenInstanceError, dataclass
from decimal import Decimal

from .money import Number, number, positive


def _text(value: str, field: str) -> str:
    if type(value) is not str:
        raise TypeError(f"{field} must be a built-in str")
    if not value.strip():
        raise ValueError(f"{field} must be a nonempty string")
    return value


def _init_id(event: "Event", event_id: str) -> None:
    # A frozen dataclass still permits explicit calls to its constructor.
    # Guard the first write before any field can be replaced.
    if hasattr(event, "event_id"):
        raise FrozenInstanceError("event is already initialized")
    object.__setattr__(event, "event_id", _text(event_id, "event_id"))


def _restore(event: "Event", state: list) -> None:
    # Replace the slot dataclass setter, which bypasses the initialization
    # guard. Copy and pickle restore into a fresh, uninitialized instance.
    event.__init__(*state)


@dataclass(frozen=True, slots=True)
class Fill:
    __setstate__ = _restore

    event_id: str
    side: str
    quantity: Decimal
    price: Decimal
    fee_rate: Decimal
    role: str
    intent: str

    def __init__(
        self,
        event_id: str,
        side: str,
        quantity: Number,
        price: Number,
        fee_rate: Number,
        role: str,
        intent: str,
    ):
        _init_id(self, event_id)
        if _text(side, "side") not in ("buy", "sell"):
            raise ValueError("invalid side")
        if _text(role, "role") not in ("maker", "taker"):
            raise ValueError("invalid role")
        if _text(intent, "intent") not in ("open", "reduce"):
            raise ValueError("invalid intent")
        rate = number(fee_rate)
        if rate < 0:
            raise ValueError("negative fee rate")
        object.__setattr__(self, "side", side)
        object.__setattr__(self, "quantity", positive(quantity))
        object.__setattr__(self, "price", positive(price))
        object.__setattr__(self, "fee_rate", rate)
        object.__setattr__(self, "role", role)
        object.__setattr__(self, "intent", intent)


@dataclass(frozen=True, slots=True)
class Funding:
    __setstate__ = _restore

    event_id: str
    amount: Decimal

    def __init__(self, event_id: str, amount: Number):
        _init_id(self, event_id)
        object.__setattr__(self, "amount", number(amount))


@dataclass(frozen=True, slots=True)
class OrderRejection:
    __setstate__ = _restore

    event_id: str
    reason: str

    def __init__(self, event_id: str, reason: str):
        _init_id(self, event_id)
        object.__setattr__(self, "reason", _text(reason, "reason"))


Event = Fill | Funding | OrderRejection
