"""Literal examples for the synthetic account and its event boundary."""

import subprocess
import sys
import unittest
from collections import UserString
from dataclasses import FrozenInstanceError, replace
from decimal import (
    ROUND_DOWN, Clamped, Decimal, Inexact, InvalidOperation, Overflow, Rounded,
    Subnormal, Underflow, localcontext,
)
from textwrap import dedent
from unittest.mock import patch

from btclab.ledger import Account, Fill, Funding, OrderRejection
from btclab.ledger.money import ARITHMETIC


RATE = "0.0005"


class AccountingTests(unittest.TestCase):
    def setUp(self):
        self.account = Account(10000)

    def assert_flat(self, account, expected):
        self.assertEqual(account.position, Decimal("0"))
        self.assertIsNone(account.average_entry)
        self.assertEqual(account.unrealized_pnl(60000), Decimal("0"))
        self.assertEqual(account.cash, Decimal(expected))
        self.assertEqual(account.equity(60000), Decimal(expected))

    def test_a1(self):
        account = self.account
        entry = Fill("entry", "buy", "0.01", 60000, RATE, "taker", "open")
        debit = Funding("funding", "-0.06")
        close = Fill("close", "sell", "0.01", 59450, RATE, "maker", "reduce")

        self.assertEqual(account.apply(entry), "accepted")
        entry_fee = account.fees
        self.assertEqual(entry_fee, Decimal("0.30000"))
        self.assertEqual(account.cash, Decimal("9999.70000"))
        account.apply(debit)
        self.assertEqual(account.funding, Decimal("-0.06"))
        self.assertEqual(account.cash, Decimal("9999.64000"))
        account.apply(close)
        self.assertEqual(account.events, (entry, debit, close))
        self.assertEqual(account.opening_cash, Decimal("10000"))
        self.assertEqual(account.gross_realized_pnl, Decimal("-5.50"))
        self.assertEqual(account.fees - entry_fee, Decimal("0.29725"))
        self.assertEqual(account.cash - account.opening_cash, Decimal("-6.15725"))
        self.assert_flat(account, "9993.84275")

    def test_short(self):
        account = self.account
        account.apply(Fill("entry", "sell", "0.01", 60000, RATE, "taker", "open"))
        account.apply(Fill("close", "buy", "0.01", 60550, RATE, "maker", "reduce"))
        self.assertEqual(account.gross_realized_pnl, Decimal("-5.50"))
        self.assertEqual(account.fees, Decimal("0.60275"))
        self.assert_flat(account, "9993.89725")

    def test_partial_exits(self):
        account = self.account
        account.apply(Fill("entry", "buy", "0.10", 100000, RATE, "maker", "open"))
        account.apply(Fill("first", "sell", "0.04", 99800, RATE, "taker", "reduce"))
        first = account.gross_realized_pnl
        self.assertEqual(first, Decimal("-8"))
        self.assertEqual(account.position, Decimal("0.06"))
        self.assertEqual(account.average_entry, Decimal("100000"))
        account.apply(Fill("last", "sell", "0.06", 99700, RATE, "taker", "reduce"))
        self.assertEqual(account.gross_realized_pnl - first, Decimal("-18"))
        self.assertEqual(account.fees, Decimal("9.987"))
        self.assert_flat(account, "9964.013")

    def check_rounding(self, side, first_price, second_price, exit_side):
        split, single = self.account, Account(10000)
        for account in (split, single):
            account.apply(Fill("1", side, "0.01", first_price, 0, "maker", "open"))
            account.apply(Fill("2", side, "0.02", second_price, 0, "maker", "open"))
        for index, total in enumerate(("0.00333333", "0.00666666", "0.01000000")):
            split.apply(Fill(f"x{index}", exit_side, "0.01", second_price, 0, "taker", "reduce"))
            self.assertEqual(split.gross_realized_pnl, Decimal(total))
        single.apply(Fill("all", exit_side, "0.03", second_price, 0, "taker", "reduce"))
        self.assertEqual(single.gross_realized_pnl, Decimal("0.01000000"))
        self.assertEqual(split.gross_realized_pnl, single.gross_realized_pnl)
        self.assert_flat(split, "10000.01000000")
        self.assert_flat(single, "10000.01000000")

    def test_rounding_long(self):
        self.check_rounding("buy", 100, 101, "sell")

    def test_rounding_short(self):
        self.check_rounding("sell", 101, 100, "buy")

    def test_signed_marked_pnl(self):
        for side, quantity, pnl, equity in (
            ("buy", "0.01", "0.50", "10000.20"),
            ("sell", "-0.01", "-0.50", "9999.20"),
        ):
            with self.subTest(side=side):
                account = Account("10000")
                account.apply(Fill("entry", side, "0.01", 60000, RATE, "maker", "open"))
                self.assertEqual(account.position, Decimal(quantity))
                self.assertEqual(account.average_entry, Decimal("60000"))
                self.assertEqual(account.unrealized_pnl("60050"), Decimal(pnl))
                self.assertEqual(account.equity(Decimal("60050")), Decimal(equity))
                self.assertEqual(account.cash, Decimal("9999.70"))

    def test_add_after_partial_uses_only_remaining_cost(self):
        account = self.account
        account.apply(Fill("1", "buy", "0.10", 100, RATE, "maker", "open"))
        account.apply(Fill("2", "buy", "0.30", 120, RATE, "maker", "open"))
        self.assertEqual(account.average_entry, Decimal("115"))
        account.apply(Fill("3", "sell", "0.20", 105, RATE, "taker", "reduce"))
        account.apply(Fill("4", "buy", "0.60", 135, RATE, "maker", "open"))
        self.assertEqual(account.position, Decimal("0.80"))
        self.assertEqual(account.average_entry, Decimal("130"))
        self.assertEqual(account.gross_realized_pnl, Decimal("-2"))
        self.assertEqual(account.unrealized_pnl(125), Decimal("-4"))

    def test_funding_credit(self):
        self.account.apply(Funding("credit", Decimal("+0.06")))
        self.assertEqual(self.account.funding, Decimal("0.06"))
        self.assert_flat(self.account, "10000.06")

    def test_rejection_is_an_audit_event(self):
        rejection = OrderRejection("reject", "synthetic rejection")
        self.assertEqual(self.account.apply(rejection), "accepted")
        self.assertEqual(self.account.events, (rejection,))
        self.assertEqual(self.account.fees, Decimal("0"))
        self.assertEqual(self.account.gross_realized_pnl, Decimal("0"))
        self.assertEqual(self.account.funding, Decimal("0"))
        self.assert_flat(self.account, "10000")

    def test_half_even_per_posting_and_final_settlement(self):
        account = self.account
        account.apply(Funding("credit", "0.000000005"))
        self.assertEqual(account.funding, Decimal("0.00000000"))
        account.apply(Funding("debit", "-0.000000015"))
        self.assertEqual(account.funding, Decimal("-0.00000002"))
        account.apply(Fill("a", "buy", "0.01", 100, "0.000000005", "maker", "open"))
        self.assertEqual(account.fees, Decimal("0.00000000"))
        account.apply(Fill("b", "buy", "0.01", 100, "0.000000015", "maker", "open"))
        self.assertEqual(account.fees, Decimal("0.00000002"))
        account.apply(Fill("c", "sell", "0.01", "100.0000005", 0, "taker", "reduce"))
        self.assertEqual(account.gross_realized_pnl, Decimal("0.00000000"))
        account.apply(Fill("d", "sell", "0.01", "100.0000010", 0, "taker", "reduce"))
        self.assertEqual(account.gross_realized_pnl, Decimal("0.00000002"))
        for amount in (account.gross_realized_pnl, account.fees, account.funding):
            self.assertEqual(amount.as_tuple().exponent, -8)
        self.assert_flat(account, "9999.99999998")

    def test_partial_profit_just_above_half_a_tick(self):
        # The small add lowers average entry by about 1e-61. This puts the
        # first exit just above half a tick, beyond reporting precision.
        account = self.account
        account.apply(Fill("1", "buy", 1, "2e-18", 0, "maker", "open"))
        price = "1.9999999999999999999999999e-18"
        account.apply(Fill("2", "buy", "1e-18", price, 0, "maker", "open"))
        account.apply(Fill("3", "sell", 1, "5.000000002e-9", 0, "taker", "reduce"))
        self.assertEqual(account.gross_realized_pnl, Decimal("0.00000001"))
        account.apply(Fill("4", "sell", "1e-18", "2e-18", 0, "taker", "reduce"))
        self.assert_flat(account, "10000.00000001")

    def test_each_closed_position_rounds_separately(self):
        account = self.account
        account.apply(Fill("1", "buy", "0.01", 100, 0, "maker", "open"))
        account.apply(Fill("2", "sell", "0.01", "100.0000006", 0, "taker", "reduce"))
        self.assert_flat(account, "10000.00000001")
        account.apply(Fill("3", "sell", "0.01", 200, 0, "maker", "open"))
        account.apply(Fill("4", "buy", "0.01", "199.9999994", 0, "taker", "reduce"))
        self.assertEqual(account.gross_realized_pnl, Decimal("0.00000002"))
        self.assert_flat(account, "10000.00000002")

    def test_caller_context_does_not_change_results_or_receive_flags(self):
        with localcontext() as caller:
            caller.prec = 2
            caller.rounding = ROUND_DOWN
            caller.Emax = 2
            caller.Emin = -2
            caller.traps[Inexact] = caller.traps[Rounded] = True
            caller.traps[InvalidOperation] = False
            caller.clear_flags()
            with self.assertRaises(ValueError):
                Funding("bad", "invalid")
            account = Account("10000")
            account.apply(Fill("1", "sell", "0.0100", "60000.00", RATE, "maker", "open"))
            account.apply(Funding("2", "0.060000015"))
            self.assertEqual(account.average_entry, Decimal("60000"))
            self.assertEqual(account.equity(60500), Decimal("9994.76000002"))
            account.apply(Fill("3", "buy", "0.004", 60550, RATE, "taker", "reduce"))
            self.assertEqual(account.gross_realized_pnl, Decimal("-2.20"))
            account.apply(Fill("4", "buy", "0.006", 60550, RATE, "taker", "reduce"))
            self.assert_flat(account, "9993.95725002")
            self.assertFalse(any(caller.flags.values()))

    def test_default_context_at_import_cannot_affect_a1(self):
        program = dedent("""
            import decimal

            defaults = decimal.DefaultContext
            original = defaults.Emax, defaults.prec
            try:
                defaults.Emax = 2
                defaults.prec = 2
                from btclab.ledger import Account, Fill, Funding
            finally:
                defaults.Emax, defaults.prec = original

            account = Account(10000)
            account.apply(Fill("1", "buy", "0.01", 60000, "0.0005", "taker", "open"))
            account.apply(Funding("2", "-0.06"))
            account.apply(Fill("3", "sell", "0.01", 59450, "0.0005", "maker", "reduce"))
            print(account.equity(60000))
        """)
        result = subprocess.run(
            [sys.executable, "-B", "-c", program], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Decimal(result.stdout.strip()), Decimal("9993.84275"))

    def test_exact_context_traps_loss_of_precision(self):
        for signal in (Underflow, Subnormal, Clamped, Inexact, Rounded):
            with self.subTest(signal=signal):
                self.assertTrue(ARITHMETIC.traps[signal])

    def test_zero_unrealized_preserves_exact_cash(self):
        for opening, credit, expected in (
            (10**17, "0.00000001", "100000000000000000.00000001"),
            # The total spans 53 significant digits, more than a reported ratio.
            (
                "1.0000000000000001e-18",
                "1e18",
                "1000000000000000000.0000000000000000010000000000000001",
            ),
        ):
            with self.subTest(opening=opening):
                account = Account(opening)
                account.apply(Funding("credit", credit))
                account.apply(Fill("buy", "buy", 1, 1, 0, "maker", "open"))
                self.assertEqual(account.cash, Decimal(expected))
                self.assertEqual(account.unrealized_pnl(1), Decimal("0"))
                self.assertEqual(account.equity(1), account.cash)


class EventTests(unittest.TestCase):
    def setUp(self):
        self.account = Account(10000)
        self.entry = Fill("entry", "buy", "0.01", 60000, RATE, "maker", "open")
        self.close = Fill("close", "sell", "0.01", 59450, RATE, "taker", "reduce")

    def snapshot(self):
        account = self.account
        return (
            account.opening_cash, account.cash, account.position, account.average_entry,
            account.gross_realized_pnl, account.fees, account.funding,
            account.equity(60050), account.events,
        )

    def assert_duplicate(self, event):
        before = self.snapshot()
        self.assertEqual(self.account.apply(event), "duplicate")
        self.assertEqual(self.snapshot(), before)

    def assert_invalid(self, event):
        before = self.snapshot()
        with self.assertRaises(ValueError):
            self.account.apply(event)
        self.assertEqual(self.snapshot(), before)

    def test_immutable_events_and_history_preserve_input_precision(self):
        quantity = Decimal("0.010000000000123400")
        price = Decimal("60000.000000000000000012300")
        entry = replace(self.entry, quantity=quantity, price=str(price))
        self.account.apply(entry)
        history = self.account.events
        self.assertEqual(history[0].quantity.as_tuple(), quantity.as_tuple())
        self.assertEqual(history[0].price.as_tuple(), price.as_tuple())
        self.assertEqual(self.account.position, quantity)
        self.account.apply(Funding("fund", "0.06"))
        self.account.apply(OrderRejection("reject", "invalid"))
        self.assertEqual(history, (entry,))
        for event in self.account.events:
            with self.assertRaises(FrozenInstanceError):
                event.event_id = "changed"
        with self.assertRaises(AttributeError):
            self.account.opening_cash = 0

    def test_event_text_requires_builtin_strings(self):
        class StringSubclass(str):
            pass

        for event, fields in (
            (self.entry, ("event_id", "side", "role", "intent")),
            (Funding("credit", 1), ("event_id",)),
            (OrderRejection("reject", "invalid"), ("event_id", "reason")),
        ):
            for field in fields:
                text = getattr(event, field)
                for value in (UserString(text), StringSubclass(text), None):
                    with self.subTest(event=type(event), field=field, kind=type(value)):
                        with self.assertRaises(TypeError):
                            replace(event, **{field: value})

    def test_reinitializing_accepted_events_cannot_change_history_or_ids(self):
        for event in (self.entry, Funding("fund", "0.06"), OrderRejection("reject", "invalid")):
            self.account.apply(event)
        # Take independent copies so an in-place mutation cannot change the expectation.
        originals = tuple(replace(event) for event in self.account.events)
        for index, arguments in enumerate((
            ("changed", "sell", 2, 30000, 0, "taker", "open"),
            ("changed", -10),
            ("changed", "new reason"),
        )):
            with self.assertRaises(FrozenInstanceError):
                self.account.events[index].__init__(*arguments)
            self.assertEqual(self.account.events, originals)
        for original in originals:
            self.assert_duplicate(original)
        self.assertEqual(self.account.apply(Funding("changed", 0)), "accepted")

    def test_replay_reproduces_the_account(self):
        for event in (
            self.entry, Funding("fund", "-0.06"), OrderRejection("reject", "invalid"),
            replace(self.close, quantity="0.004"),
            replace(self.entry, event_id="add", quantity="0.02", price=61000),
        ):
            self.account.apply(event)
        replayed = Account(self.account.opening_cash)
        for event in self.account.events:
            self.assertEqual(replayed.apply(event), "accepted")
        self.assertEqual(replayed.events, self.account.events)
        self.assertEqual(replayed.cash, self.account.cash)
        self.assertEqual(replayed.position, self.account.position)
        self.assertEqual(replayed.fees, self.account.fees)
        self.assertEqual(replayed.average_entry, self.account.average_entry)
        self.assertEqual(replayed.equity(60500), self.account.equity(60500))

    def test_duplicate_funding_and_rejection(self):
        self.account.apply(Funding("fund", "0.06"))
        self.assert_duplicate(Funding("fund", Decimal("0.060")))
        rejection = OrderRejection("reject", "invalid")
        self.account.apply(rejection)
        self.assert_duplicate(rejection)

    def test_duplicate_reductions_after_close_and_reopening(self):
        self.account.apply(self.entry)
        partial = replace(self.close, event_id="partial", quantity="0.006")
        last = replace(self.close, quantity="0.004")
        self.account.apply(partial)
        self.assert_duplicate(partial)
        self.account.apply(last)
        self.assert_duplicate(last)
        self.assert_duplicate(partial)
        self.account.apply(replace(self.close, event_id="short", intent="open"))
        self.assertEqual(self.account.position, Decimal("-0.01"))
        self.assertEqual(self.account.average_entry, Decimal("59450"))
        self.assert_duplicate(self.entry)
        self.assert_duplicate(last)

    def test_conflicting_id_including_amounts_that_round_alike(self):
        credit = Funding("fund", "0.060000001")
        self.account.apply(credit)
        self.assert_invalid(Funding("fund", "0.060000002"))
        self.assert_invalid(OrderRejection("fund", "invalid"))
        self.assert_duplicate(credit)
        self.account.apply(self.entry)
        self.assert_invalid(replace(self.entry, role="taker"))
        self.assert_invalid(replace(self.entry, price=60001))
        self.assert_duplicate(self.entry)

    def test_position_failures_are_atomic_and_ids_remain_available(self):
        self.assert_invalid(self.close)
        self.account.apply(self.entry)
        self.assert_invalid(replace(self.close, quantity="0.011"))
        self.assert_invalid(replace(self.close, side="buy"))
        self.assert_invalid(replace(self.close, intent="open"))
        self.assertEqual(self.account.apply(self.close), "accepted")
        self.assertEqual(self.account.events, (self.entry, self.close))
        self.assert_invalid(replace(self.close, event_id="stale"))
        self.assertEqual(self.account.apply(Funding("stale", 0)), "accepted")

    def test_cash_failure_does_not_publish_event(self):
        before = self.snapshot()
        credit = Funding("credit", 90000)
        # The credit fits in this context, but adding the opening 10000 overflows.
        narrow = ARITHMETIC.copy()
        narrow.Emax = 4
        with patch("btclab.ledger.account.ARITHMETIC", narrow):
            with self.assertRaises(Overflow):
                self.account.apply(credit)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.account.apply(credit), "accepted")
        self.assertEqual(self.account.cash, Decimal("100000"))

    def test_short_cannot_reverse_or_reduce_in_same_direction(self):
        self.account.apply(replace(self.entry, side="sell"))
        self.assert_invalid(self.close)
        self.assert_invalid(replace(self.close, side="buy", quantity="0.02"))
        self.assert_invalid(replace(self.close, side="buy", intent="open"))
        self.account.apply(replace(self.close, side="buy"))
        self.assertEqual(self.account.position, Decimal("0"))

    def test_invalid_numbers(self):
        self.account.apply(self.entry)
        before = self.snapshot()
        for value in (
            1.0, True, False, "bad", "NaN", Decimal("sNaN"), "Infinity", Decimal("-Infinity"),
        ):
            for field in ("quantity", "price", "fee_rate"):
                with self.subTest(value=value, field=field):
                    with self.assertRaises((TypeError, ValueError)):
                        self.account.apply(replace(self.close, **{field: value}))
            for operation in (Account, self.account.equity, self.account.unrealized_pnl):
                with self.subTest(value=value, operation=operation):
                    with self.assertRaises((TypeError, ValueError)):
                        operation(value)
            with self.assertRaises((TypeError, ValueError)):
                self.account.apply(Funding("close", value))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.account.apply(self.close), "accepted")

    def test_extreme_exponents_are_rejected_at_construction(self):
        for value in ("1e-1000000000000999998", "1e-1000000"):
            with self.subTest(quantity=value), self.assertRaises(ValueError):
                replace(self.entry, quantity=value)
        with self.assertRaises(ValueError):
            Account("9e999999")

    def test_numeric_boundaries_include_normalized_34_digits(self):
        digits34 = "1." + "2" * 33
        for value in ("1e-18", "9e18", digits34, digits34 + "000"):
            with self.subTest(value=value):
                account = Account(value)
                entry = replace(self.entry, quantity=value, price=value, fee_rate=value)
                account.apply(entry)
                account.apply(Funding("fund", value))
                self.assertEqual(entry.quantity.as_tuple(), Decimal(value).as_tuple())
                self.assertEqual(entry.price.as_tuple(), Decimal(value).as_tuple())
                self.assertEqual(account.position, Decimal(value))
                self.assertEqual(account.average_entry, Decimal(value))
                self.assertEqual(account.equity(value), account.cash)

    def test_zero_exempt_from_exponent_bounds_where_allowed(self):
        account = Account("0e999999")
        account.apply(Funding("zero", "0e-1000000"))
        account.apply(replace(self.entry, fee_rate="0e999999"))
        self.assertEqual(account.cash, Decimal("0"))
        self.assertEqual(account.fees, Decimal("0"))
        with self.assertRaises(ValueError):
            account.equity("0e999999")

    def test_out_of_range_inputs_are_rejected_without_state_changes(self):
        self.account.apply(self.entry)
        before = self.snapshot()
        for value in ("9e-19", "1e19", "1." + "2" * 34):
            with self.subTest(value=value):
                for field in ("quantity", "price", "fee_rate"):
                    with self.subTest(field=field), self.assertRaises(ValueError):
                        replace(self.close, **{field: value})
                with self.assertRaises(ValueError):
                    Funding("fund", value)
                for operation in (Account, self.account.equity, self.account.unrealized_pnl):
                    with self.subTest(operation=operation), self.assertRaises(ValueError):
                        operation(value)
                self.assertEqual(self.snapshot(), before)

    def test_invalid_fill_fields_and_marks(self):
        before = self.snapshot()
        for changes in (
            {"quantity": 0}, {"quantity": "-0.1"}, {"price": 0}, {"price": -1},
            {"fee_rate": "-0.0001"}, {"side": "long"}, {"role": "provider"},
            {"intent": "reverse"}, {"event_id": " "},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.account.apply(replace(self.entry, **changes))
        with self.assertRaises(ValueError):
            OrderRejection("reject", "")
        for mark in (0, -1):
            with self.assertRaises(ValueError):
                self.account.equity(mark)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.account.apply(self.entry), "accepted")
