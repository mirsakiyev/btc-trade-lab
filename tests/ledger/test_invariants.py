"""Independent rational arithmetic for reproducible synthetic sequences."""

import unittest
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from fractions import Fraction
from random import Random

from btclab.ledger import Account, Fill, Funding


def round8(amount):
    # Fraction.__round__ breaks ties to even using integer arithmetic.
    return Fraction(round(amount * 100_000_000), 100_000_000)


def reported(amount):
    # Convert only the final expectation to the ledger's reporting precision.
    with localcontext(prec=50, rounding=ROUND_HALF_EVEN):
        return Decimal(amount.numerator) / Decimal(amount.denominator)


def trades(rng, cycle):
    """Generate a position from flat to flat in integer lots of 0.00001."""
    entry, exit_side = rng.choice((("buy", "sell"), ("sell", "buy")))
    lots = 0
    steps = rng.randint(6, 24)
    for step in range(steps + 1):
        event_id = f"{cycle}-{step}"
        if step == steps:
            size, side, intent = lots, exit_side, "reduce"
        elif step and rng.randrange(4) == 0:
            yield Funding(event_id, Decimal(rng.randint(-10**9, 10**9)).scaleb(-10))
            continue
        elif lots > 1 and rng.choice((True, False)):
            size, side, intent = rng.randint(1, lots - 1), exit_side, "reduce"
        else:
            size, side, intent = rng.randint(1, 5000), entry, "open"
        lots += size if intent == "open" else -size
        quantity = Decimal(size).scaleb(-5)
        price = Decimal(rng.randint(5_000_000_000, 7_000_000_000)).scaleb(-5)
        role = rng.choice(("maker", "taker"))
        yield Fill(event_id, side, quantity, price, "0.0005", role, intent)


class LedgerInvariantTests(unittest.TestCase):
    def test_position_fees_and_cash_beyond_reporting_precision(self):
        account = Account(10000)
        # Use opposite ends of the input range to span more than 50 digits.
        account.apply(Fill("large", "buy", "1e18", "1e18", "1e18", "maker", "open"))
        small = "1.0000000000000001e-18"
        account.apply(Fill("small", "buy", small, "1e18", "1e-8", "maker", "open"))
        quantity = 10**18 + Fraction(10**16 + 1, 10**34)
        fees = 10**54 + Fraction(1, 10**8)
        cash = 10000 - fees
        self.assertEqual(Fraction(account.position), quantity)
        self.assertEqual(Fraction(account.fees), fees)
        self.assertEqual(Fraction(account.cash), cash)
        mark = 10**18 - 1
        unrealized = reported(-quantity)
        self.assertEqual(account.unrealized_pnl(mark), unrealized)
        self.assertEqual(Fraction(account.equity(mark)), cash + Fraction(unrealized))

    def test_seeded_sequences(self):
        for seed in (11, 97, 2026, 41051):
            with self.subTest(seed=seed):
                self.check_sequence(Random(seed))

    def check_sequence(self, rng):
        account = Account(10000)
        closed_gross = fees = funding = Fraction(0)
        for cycle in range(30):
            buys = sells = partial_gross = Fraction(0)
            quantity = average = Fraction(0)
            for event in trades(rng, cycle):
                if isinstance(event, Funding):
                    funding += round8(Fraction(event.amount))
                else:
                    size, price = Fraction(event.quantity), Fraction(event.price)
                    notional = size * price
                    fees += round8(notional * Fraction(5, 10000))
                    if event.side == "buy":
                        buys += notional
                        change = size
                    else:
                        sells += notional
                        change = -size

                    if event.intent == "open":
                        average = (abs(quantity) * average + notional) / (abs(quantity) + size)
                    elif quantity + change:
                        partial_gross += round8(change * (average - price))
                    else:
                        # Flat cash depends only on this position's trade flows,
                        # independent of all prior partial profit allocations.
                        closed_gross += round8(sells - buys)
                        partial_gross = Fraction(0)
                    quantity += change

                self.assertEqual(account.apply(event), "accepted")
                mark = Decimal(rng.randint(4_000_000, 8_000_000)).scaleb(-2)
                gross = closed_gross + partial_gross
                cash = 10000 + gross - fees + funding
                floating = quantity * (Fraction(mark) - average)
                with self.subTest(event_id=event.event_id):
                    self.assertEqual(Fraction(account.position), quantity)
                    self.assertEqual(
                        account.average_entry, reported(average) if quantity else None
                    )
                    self.assertEqual(Fraction(account.gross_realized_pnl), gross)
                    self.assertEqual(Fraction(account.fees), fees)
                    self.assertEqual(Fraction(account.funding), funding)
                    self.assertEqual(Fraction(account.cash), cash)
                    unrealized = reported(floating)
                    self.assertEqual(account.unrealized_pnl(mark), unrealized)
                    # Convert before adding so the test's Decimal precision
                    # cannot hide rounding of the sum.
                    self.assertEqual(Fraction(account.equity(mark)), cash + Fraction(unrealized))

            self.assertEqual(quantity, 0)
            self.assertEqual(Fraction(account.cash), 10000 + closed_gross - fees + funding)
