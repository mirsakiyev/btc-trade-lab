"""Validated inputs for one synthetic instrument."""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal, localcontext
from typing import Mapping, NamedTuple

from btclab.ledger.money import ARITHMETIC, number

MINUTE = 60_000


class ResearchError(ValueError):
    """Invalid input or stream order."""


class ConflictError(ResearchError):
    """An identity or a known minute has competing content."""


def require(ok, message):
    if not ok:
        raise ResearchError(message)


def text(*values):
    require(all(type(v) is str and v.strip() for v in values), "expected nonempty text")


def millis(*values):
    require(all(type(v) is int for v in values), "expected integer milliseconds")


def amounts(obj, *names, signed=False, positive=False):
    for name in names:
        try:
            value = number(getattr(obj, name))
        except (TypeError, ValueError) as exc:
            raise ResearchError(f"invalid {name}") from exc
        if not signed:
            require(value > 0 if positive else value >= 0, f"invalid {name}")
        object.__setattr__(obj, name, value)


@dataclass(frozen=True)
class Levels:
    stop: Decimal | None
    target: Decimal | None = None
    target_order: str = "market"

    def __post_init__(self):
        text(self.target_order)
        if self.stop is not None:
            amounts(self, "stop", positive=True)
        if self.target is not None:
            amounts(self, "target", positive=True)


@dataclass(frozen=True)
class PreTrade:
    preset: str
    risk_percent: Decimal
    maintenance_rate: Decimal

    def __post_init__(self):
        text(self.preset)
        require(self.preset in ("day", "swing"), "invalid preset")
        amounts(self, "risk_percent", positive=True)
        amounts(self, "maintenance_rate")
        require(self.risk_percent <= 100, "invalid risk_percent")
        require(self.maintenance_rate < 1, "invalid maintenance_rate")


@dataclass(frozen=True)
class Config:
    contract: str
    quantity: Decimal
    quantity_step: Decimal
    minimum_quantity: Decimal
    tick: Decimal
    taker_fee_rate: Decimal
    gap_allowance: Decimal
    processing_ms: int = 10
    order_delay_ms: int = 200
    entry_lifetime_ms: int = 500
    quote_age_ms: int = 250
    signal_deadline_ms: int = 5000
    long: Levels | None = None
    short: Levels | None = None
    entry_order: str = "market"
    trigger_basis: str = "last"
    pretrade: PreTrade | None = None
    liquidation: bool = False
    consecutive: bool = False
    reversals: bool = False
    partial_exits: bool = False
    mark_age_ms: int | None = None

    @property
    def mark_limit_ms(self) -> int:
        return self.quote_age_ms if self.mark_age_ms is None else self.mark_age_ms

    def __post_init__(self):
        require(type(self.liquidation) is bool, "expected boolean liquidation")
        require(not self.liquidation or self.pretrade is not None, "liquidation requires PreTrade")
        require(type(self.consecutive) is bool, "expected boolean consecutive")
        require(not self.consecutive or self.pretrade is not None, "consecutive requires PreTrade")
        require(type(self.reversals) is bool, "expected boolean reversals")
        require(not self.reversals or self.consecutive, "reversals requires consecutive")
        require(type(self.partial_exits) is bool, "expected boolean partial_exits")
        if self.pretrade is None:
            for levels in (self.long, self.short):
                if type(levels) is Levels:
                    require(levels.stop is not None, "invalid stop")
        text(self.contract, self.entry_order, self.trigger_basis)
        amounts(self, "quantity", signed=True)  # Lot validity is an order decision.
        amounts(self, "quantity_step", "minimum_quantity", "tick", positive=True)
        amounts(self, "taker_fee_rate", "gap_allowance")
        if self.partial_exits:
            # Every part and remainder must fit the ledger's 34 significant digits.
            with localcontext(ARITHMETIC):
                place = self.quantity_step.normalize().as_tuple().exponent
                require(self.quantity < Decimal(1).scaleb(34 + place),
                        "quantity too large for partial exits at this quantity_step")
        times = (self.processing_ms, self.order_delay_ms, self.entry_lifetime_ms,
                 self.quote_age_ms, self.signal_deadline_ms, self.mark_limit_ms)
        millis(*times)
        require(min(times) >= 0, "negative duration")
        if self.pretrade is not None:
            require(type(self.pretrade) is PreTrade, "expected PreTrade")
            object.__setattr__(self, "pretrade", replace(self.pretrade))
        for side in ("long", "short"):
            levels = getattr(self, side)
            if levels is not None:
                require(type(levels) is Levels, "expected Levels")
                object.__setattr__(self, side, replace(levels))


@dataclass(frozen=True)
class _Source:
    source_id: str
    contract: str

    def __post_init__(self):
        text(self.source_id, self.contract)


@dataclass(frozen=True)
class MinuteBar(_Source):
    basis: str
    start: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal | None = None
    final: bool = False

    def __post_init__(self):
        super().__post_init__()
        text(self.basis)
        millis(self.start)
        require(self.start % MINUTE == 0 and type(self.final) is bool, "invalid minute")
        amounts(self, "open", "high", "low", "close", positive=True)
        require(self.low <= self.open <= self.high and self.low <= self.close <= self.high,
                "invalid price range")
        if self.volume is not None:
            amounts(self, "volume")

    @property
    def end(self):
        return self.start + MINUTE


@dataclass(frozen=True)
class Signal(_Source):
    bar: MinuteBar
    available_at: int = field(compare=False)
    reverse: bool = False
    direction: str | None = None

    def __post_init__(self):
        super().__post_init__()
        millis(self.available_at)
        require(type(self.bar) is MinuteBar, "expected MinuteBar")
        object.__setattr__(self, "bar", replace(self.bar))
        require(not self.bar.final or self.available_at >= self.bar.end, "early final signal")
        require(type(self.reverse) is bool, "expected boolean reverse")
        if self.direction is not None:
            require(type(self.direction) is str and self.direction in ("long", "short"), "invalid direction")


@dataclass(frozen=True)
class CloseRequest(_Source):
    decided_at: int
    available_at: int = field(compare=False)

    def __post_init__(self):
        super().__post_init__()
        millis(self.decided_at, self.available_at)
        require(self.decided_at <= self.available_at, "early close request")


@dataclass(frozen=True)
class Quote(_Source):
    side: str
    event_time: int
    available_at: int = field(compare=False)
    price: Decimal | None
    size: Decimal | None

    def __post_init__(self):
        super().__post_init__()
        millis(self.event_time, self.available_at)
        text(self.side)
        require(self.side in ("bid", "ask") and self.event_time <= self.available_at, "invalid quote")
        if self.price is not None or self.size is not None:
            amounts(self, "price", "size", positive=True)


@dataclass(frozen=True)
class Mark(_Source):
    event_time: int
    available_at: int = field(compare=False)
    price: Decimal

    def __post_init__(self):
        super().__post_init__()
        millis(self.event_time, self.available_at)
        require(self.event_time <= self.available_at, "early mark")
        amounts(self, "price", positive=True)


@dataclass(frozen=True)
class Trade(_Source):
    basis: str
    event_time: int
    available_at: int = field(compare=False)
    price: Decimal

    def __post_init__(self):
        super().__post_init__()
        text(self.basis)
        millis(self.event_time, self.available_at)
        require(self.event_time <= self.available_at, "early trade")
        amounts(self, "price", positive=True)


@dataclass(frozen=True)
class Settlement(_Source):
    effective_at: int
    available_at: int = field(compare=False)
    amount: Decimal

    def __post_init__(self):
        super().__post_init__()
        millis(self.effective_at, self.available_at)
        require(self.effective_at <= self.available_at, "early settlement")
        amounts(self, "amount", signed=True)


@dataclass(frozen=True)
class _Gap(_Source):
    at: int

    def __post_init__(self):
        super().__post_init__()
        millis(self.at)


@dataclass(frozen=True)
class GapStart(_Gap):
    pass


@dataclass(frozen=True)
class GapEnd(_Gap):
    pass


@dataclass(frozen=True)
class Backfill(_Source):
    discovered_at: int = field(compare=False)
    bars: tuple[MinuteBar, ...]

    def __post_init__(self):
        super().__post_init__()
        millis(self.discovered_at)
        require(isinstance(self.bars, Sequence) and not isinstance(self.bars, (str, bytes)),
                "expected a sequence of bars")
        bars = tuple(self.bars)
        require(all(type(b) is MinuteBar for b in bars), "expected MinuteBar")
        object.__setattr__(self, "bars", tuple(replace(b) for b in bars))


class Trace(NamedTuple):
    time: int
    kind: str
    data: Mapping
