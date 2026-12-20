"""One paper account with an append-only record and a single net position."""

from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from typing import Literal

from .events import Event, Fill, Funding, OrderRejection
from .money import ARITHMETIC, ZERO, Number, number, positive, posting, ratio, reduce_ratio


@dataclass(frozen=True, slots=True)
class _Position:
    quantity: Decimal = ZERO
    # Signed remaining entry cost is cost / scale. Carry the fraction
    # through reductions so a later add never uses a rounded average.
    cost: Decimal = ZERO
    scale: Decimal = Decimal(1)
    proceeds: Decimal = ZERO  # All sells minus all buys since opening.
    posted: Decimal = ZERO  # Gross P&L already posted for this position.

    def marked_profit(self, price: Decimal) -> Decimal:
        """Unrealized P&L in the same scale as cost."""
        return self.quantity * price * self.scale - self.cost

    def fill(self, event: Fill) -> tuple["_Position", Decimal]:
        delta = event.quantity if event.side == "buy" else -event.quantity
        remaining = self.quantity + delta
        trade = delta * event.price
        proceeds = self.proceeds - trade
        same_side = (self.quantity > 0) == (delta > 0)

        if event.intent == "open":
            if self.quantity and not same_side:
                raise ValueError("opening fill opposes the open position")
            return replace(
                self,
                quantity=remaining,
                cost=self.cost + trade * self.scale,
                proceeds=proceeds,
            ), ZERO

        if not self.quantity or same_side or event.quantity > abs(self.quantity):
            raise ValueError("reduction must oppose and fit the open position")
        if not remaining:
            # Round the whole position once, then settle only the balance.
            return _Position(), posting(proceeds) - self.posted

        # Allocate the fraction sold or covered, and carry the complementary
        # fraction of the original cost on the remaining units.
        scale = self.scale * abs(self.quantity)
        realized = posting(self.marked_profit(event.price) * event.quantity, scale)
        cost, scale = reduce_ratio(self.cost * abs(remaining), scale)
        return _Position(
            quantity=remaining,
            cost=cost,
            scale=scale,
            proceeds=proceeds,
            posted=self.posted + realized,
        ), realized


class Account:
    """Opening cash plus accepted events, folded into balances as they arrive."""

    def __init__(self, opening_cash: Number):
        self._opening_cash = number(opening_cash)
        self._cash = self._opening_cash
        self._events: dict[str, Event] = {}
        self._position = _Position()
        self._gross = self._fees = self._funding = ZERO

    def apply(self, event: Event) -> Literal["accepted", "duplicate"]:
        if type(event) not in (Fill, Funding, OrderRejection):
            raise TypeError("unsupported event")
        previous = self._events.get(event.event_id)
        if previous is not None:
            if previous == event:
                return "duplicate"
            raise ValueError("event ID already used with different content")

        # Finish all validation and arithmetic before publishing any changes.
        position = self._position
        gross, fees, funding = self._gross, self._fees, self._funding
        with localcontext(ARITHMETIC):
            if isinstance(event, Fill):
                position, realized = position.fill(event)
                gross += realized
                fees += posting(event.quantity * event.price * event.fee_rate)
            elif isinstance(event, Funding):
                funding += posting(event.amount)
            cash = self.opening_cash + gross + funding - fees

        # Insertion order is the audit history. The keys also index accepted IDs.
        self._events[event.event_id] = event
        self._cash = cash
        self._position = position
        self._gross, self._fees, self._funding = gross, fees, funding
        return "accepted"

    @property
    def events(self) -> tuple[Event, ...]:
        return tuple(self._events.values())

    @property
    def opening_cash(self) -> Decimal:
        return self._opening_cash

    @property
    def cash(self) -> Decimal:
        return self._cash

    @property
    def gross_realized_pnl(self) -> Decimal:
        return self._gross

    @property
    def fees(self) -> Decimal:
        return self._fees

    @property
    def funding(self) -> Decimal:
        return self._funding

    @property
    def position(self) -> Decimal:
        return self._position.quantity

    @property
    def average_entry(self) -> Decimal | None:
        if not self.position:
            return None
        with localcontext(ARITHMETIC):
            return ratio(self._position.cost, self.position * self._position.scale)

    def unrealized_pnl(self, mark: Number) -> Decimal:
        with localcontext(ARITHMETIC):
            return ratio(self._position.marked_profit(positive(mark)), self._position.scale)

    def equity(self, mark: Number) -> Decimal:
        with localcontext(ARITHMETIC):
            return self.cash + self.unrealized_pnl(mark)
