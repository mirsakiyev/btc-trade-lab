"""Synthetic isolated margin examples and independent exact fraction checks."""

import unittest
from dataclasses import FrozenInstanceError
from decimal import ROUND_HALF_EVEN, ROUND_UP, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from inspect import Parameter, signature
from random import Random

from btclab.margin import EntryScreen, MarginError, MarginState, margin_state, screen_entry


BASE = dict(side="long", quantity="0.10", entry=100000, mark=100000,
            leverage=5, maintenance_rate=".005")
STATE = dict(**BASE, settled_funding=0)
SCREEN = dict(**BASE, stop=98000, tick=".01", entry_fee_rate=".0005", available=2005)
CALLS = ((margin_state, STATE), (screen_entry, SCREEN))
LONG_THRESHOLD = Decimal("80402.010050251256281407035175879396984924623115578")
SHORT_THRESHOLD = Decimal("119402.98507462686567164179104477611940298507462687")


def reported(value):
    """Round an exact Fraction once, after all arithmetic is complete."""
    with localcontext(prec=50, rounding=ROUND_HALF_EVEN):
        return Decimal(value.numerator) / Decimal(value.denominator)


class MarginTests(unittest.TestCase):
    def test_long_fee_and_exact_cash_boundary(self):
        at_mark = MarginState(Decimal(2000), Decimal(50), Decimal(2000), Decimal(1950),
                              LONG_THRESHOLD, False, "above_maintenance")
        at_stop = MarginState(Decimal(2000), Decimal(49), Decimal(1800), Decimal(1751),
                              LONG_THRESHOLD, False, "above_maintenance")
        for cash, reasons in (("2004.99", ("insufficient_funds",)), (2005, ()), (1000000, ())):
            self.assertEqual(screen_entry(**(SCREEN | dict(available=cash))),
                             EntryScreen(not reasons, reasons, Decimal(5), Decimal(2005),
                                         at_mark, at_stop))
        self.assertEqual(screen_entry(**(SCREEN | dict(entry_fee_rate=0, available=2000))),
                         EntryScreen(True, (), Decimal(0), Decimal(2000), at_mark, at_stop))
        self.assertEqual(margin_state(**STATE), at_mark)
        self.assertEqual(margin_state(**(STATE | dict(mark=98000))), at_stop)

    def test_short_stop_exhausts_isolated_equity_even_with_spare_cash(self):
        args = SCREEN | dict(side="short", quantity=".002", stop=225000)
        at_mark = MarginState(Decimal(40), Decimal(1), Decimal(40), Decimal(39),
                              SHORT_THRESHOLD, False, "above_maintenance")
        at_stop = MarginState(Decimal(40), Decimal("2.25"), Decimal(-210), Decimal("-212.25"),
                              SHORT_THRESHOLD, True, "below_maintenance")
        for cash, reasons in ((1000000, ("liquidation_at_stop",)),
                              (0, ("insufficient_funds", "liquidation_at_stop"))):
            self.assertEqual(screen_entry(**(args | dict(available=cash))),
                             EntryScreen(False, reasons, Decimal(".1"), Decimal("40.1"),
                                         at_mark, at_stop))

    def test_mark_moves_across_a_fixed_threshold(self):
        for side, mark, equity, maintenance, buffer, liquidation in (
            ("long", "80402.01", "40.201", "40.201005", "-.000005", True),
            ("long", "80402.02", "40.202", "40.20101", ".00099", False),
            ("short", "119402.99", "59.701", "59.701495", "-.000495", True),
            ("short", "119402.98", "59.702", "59.70149", ".00051", False),
            ("long", 81000, "100", "40.50", "59.50", False),
        ):
            with self.subTest(side=side, mark=mark):
                threshold = LONG_THRESHOLD if side == "long" else SHORT_THRESHOLD
                reason = "below_maintenance" if liquidation else "above_maintenance"
                self.assertEqual(margin_state(**(STATE | dict(side=side, mark=mark))),
                                 MarginState(Decimal(2000), Decimal(maintenance), Decimal(equity),
                                             Decimal(buffer), threshold, liquidation, reason))

    def test_funding_debits_credits_and_signed_zero(self):
        for mark, funding, equity, buffer, liquidation, reason in (
            (81000, "-59.50", "40.50", "0", True, "at_maintenance"),
            (81000, "-59.49", "40.51", ".01", False, "above_maintenance"),
            ("80402.01", ".01", "40.211", ".009995", False, "above_maintenance"),
        ):
            state = margin_state(**(BASE | dict(mark=mark, settled_funding=funding)))
            self.assertEqual((state.isolated_equity, state.buffer), (Decimal(equity), Decimal(buffer)))
            self.assertEqual((state.liquidation, state.reason), (liquidation, reason))
        self.assertEqual(margin_state(**(BASE | dict(settled_funding=Decimal("-0")))),
                         margin_state(**STATE))

    def test_nonpositive_thresholds_and_small_debit(self):
        for side, leverage, funding, flagged in (
            ("long", 1, 0, False), ("long", ".5", 0, False),
            ("short", 5, -12000, True), ("short", 5, -12001, True),
        ):
            for mark in ("1e-18", ".01", 100000, "1e18"):
                state = margin_state(**(BASE | dict(side=side, leverage=leverage, mark=mark,
                                                    settled_funding=funding)))
                self.assertIsNone(state.liquidation_threshold)
                self.assertIs(state.liquidation, flagged)
        for mark, flagged in (("10.05", True), ("10.06", False)):
            state = margin_state(**(BASE | dict(leverage=1, mark=mark, settled_funding=-1)))
            self.assertIs(state.liquidation, flagged)
            self.assertEqual(state.liquidation_threshold, reported(Fraction(2000, 199)))

    def test_stop_on_threshold_and_one_tick_inside(self):
        for side, leverage, rate, threshold, safe in (
            ("long", 4, ".0625", 80000, "80000.01"),
            ("short", 2, ".25", 120000, "119999.99"),
        ):
            args = SCREEN | dict(side=side, leverage=leverage, maintenance_rate=rate, available=5005)
            on = screen_entry(**(args | dict(stop=threshold)))
            self.assertFalse(on.accepted)
            self.assertEqual(on.reasons, ("liquidation_at_stop",))
            self.assertEqual(on.at_stop.liquidation_threshold, threshold)
            self.assertEqual(on.at_stop.buffer, 0)
            self.assertTrue(on.at_stop.liquidation)
            self.assertEqual(on.at_stop.reason, "at_maintenance")
            inside = screen_entry(**(args | dict(stop=safe)))
            self.assertTrue(inside.accepted)
            self.assertEqual(inside.reasons, ())
            self.assertGreater(inside.at_stop.buffer, 0)

    def test_every_failure_in_order(self):
        # A valid stop is strictly worse than the mark, so a failing mark implies a failing stop.
        both = ("liquidation_at_mark", "liquidation_at_stop")
        for side, mark, stop in (("long", 80000, 79000), ("short", 120000, 121000)):
            for cash, reasons in ((0, ("insufficient_funds",) + both), (2005, both)):
                args = SCREEN | dict(side=side, mark=mark, stop=stop, available=cash)
                result = screen_entry(**args)
                self.assertFalse(result.accepted)
                self.assertEqual(result.reasons, reasons)
                self.assertTrue(result.at_mark.liquidation)
                self.assertTrue(result.at_stop.liquidation)

    def test_nonterminating_initial_margin(self):
        for cash, reasons in (("3338.34", ()), ("3338.33", ("insufficient_funds",))):
            result = screen_entry(**(SCREEN | dict(leverage=3, available=cash)))
            self.assertEqual(result.at_mark.initial_margin, Decimal("3333." + "3" * 46))
            self.assertEqual(result.required_funds, Decimal("3338." + "3" * 46))
            self.assertEqual(result.reasons, reasons)
            self.assertIs(result.accepted, not reasons)

    def test_safe_even_when_rounded_threshold_equals_price(self):
        # d = 1e-33. Initial margin is 1/(1+d), strictly above its report 1-d.
        # At either chosen price, maintenance minus P&L is exactly 1-d.
        leverage = "2." + "0" * 32 + "2"
        cash = "0." + "9" * 33
        for side, price, last_digit, farther in (("long", "1.25", "2", 1),
                                                ("short", "2.50", "6", 3)):
            args = BASE | dict(side=side, entry=2, mark=2, quantity=1, leverage=leverage,
                               maintenance_rate="0.1" + "9" * 32 + last_digit)
            state = margin_state(**(args | dict(mark=price, settled_funding=0)))
            self.assertEqual(state.liquidation_threshold, Decimal(price))
            self.assertEqual(state.buffer, reported(Fraction(1, 10**33 * (10**33 + 1))))
            self.assertFalse(state.liquidation)
            self.assertEqual(state.reason, "above_maintenance")
            screen = SCREEN | args | dict(entry_fee_rate=0, stop=price, available=cash)
            shortfall = screen_entry(**screen)
            self.assertEqual(shortfall.required_funds, Decimal(cash))
            self.assertEqual(shortfall.reasons, ("insufficient_funds",))
            self.assertEqual(shortfall.at_stop, state)
            self.assertTrue(screen_entry(**(screen | dict(available=1))).accepted)
            moved = screen_entry(**(screen | dict(mark=price, stop=farther, available=1)))
            self.assertEqual(moved.at_mark, state)
            self.assertEqual(moved.reasons, ("liquidation_at_stop",))

    def refused(self, function, args, name, bad):
        reason = "invalid_stop" if name == "stop" else "invalid_input"
        with self.subTest(function=function.__name__, name=name, value=bad):
            with self.assertRaises(MarginError) as caught:
                function(**(args | {name: bad}))
            self.assertIsInstance(caught.exception, ValueError)
            self.assertEqual(caught.exception.reason, reason)
            self.assertIn(name, str(caught.exception))

    def test_required_keyword_only_arguments(self):
        for function, args in CALLS:
            parameters = signature(function).parameters
            self.assertEqual(parameters.keys(), args.keys())
            for parameter in parameters.values():
                self.assertIs(parameter.kind, Parameter.KEYWORD_ONLY)
                self.assertIs(parameter.default, Parameter.empty)

    def test_malformed_numbers_and_sides(self):
        for function, args in CALLS:
            for bad in ("Long", "buy", "", None, True, [], Decimal("sNaN")):
                self.refused(function, args, "side", bad)
            for name in args.keys() - {"side"}:
                for bad in (0.0, 1.25, True, False, None, [], "", "bad", "NaN", Decimal("NaN"),
                            Decimal("sNaN"), "Infinity", "-Infinity", Decimal("Infinity"),
                            Decimal("-Infinity"), "1e-19", "1e19", "0." + "1" * 35):
                    self.refused(function, args, name, bad)
                if name != "settled_funding":
                    self.refused(function, args, name, "-.01")
                if name in ("maintenance_rate", "entry_fee_rate"):
                    for bad in (1, "1.01"):
                        self.refused(function, args, name, bad)
                if name in ("quantity", "entry", "mark", "leverage", "tick", "stop"):
                    for bad in (0, "-0"):
                        self.refused(function, args, name, bad)

    def test_tick_and_stop_constraints(self):
        self.refused(screen_entry, SCREEN, "entry", "100000.001")
        for side, mark, stops in (
            ("long", 101000, (100000, 100001, "99999.999")),
            ("long", 99000, (99000, 99001)),
            ("short", 99000, (100000, 99999, "100000.001")),
            ("short", 101000, (101000, 100999)),
        ):
            for stop in stops:
                self.refused(screen_entry, SCREEN | dict(side=side, mark=mark), "stop", stop)
        self.assertTrue(screen_entry(**(SCREEN | dict(mark="98000.001"))).accepted)

    def test_frozen_and_independent_of_caller_context(self):
        args = STATE | dict(leverage=3, settled_funding="-59.49")
        proposal = SCREEN | dict(leverage=3, available=5000)
        state, screen = margin_state(**args), screen_entry(**proposal)
        with self.assertRaises(FrozenInstanceError):
            state.liquidation = True
        with self.assertRaises(FrozenInstanceError):
            screen.reasons = ()
        with localcontext() as context:
            context.prec = 3
            context.Emin, context.Emax = -3, 3
            context.rounding = ROUND_UP
            context.traps[Inexact] = context.traps[Rounded] = True
            self.assertEqual(margin_state(**args), state)
            self.assertEqual(screen_entry(**proposal), screen)
            self.assertEqual(context.prec, 3)

    def check_state(self, state, side, q, entry, mark, margin, rate, funding):
        pnl = q * (mark - entry if side == "long" else entry - mark)
        equity = margin + funding + pnl
        maintenance = q * mark * rate
        buffer = equity - maintenance
        reason = ("above_maintenance" if buffer > 0 else
                  "below_maintenance" if buffer < 0 else "at_maintenance")
        if side == "long":
            threshold = (q * entry - margin - funding) / (q * (1 - rate))
        else:
            threshold = (q * entry + margin + funding) / (q * (1 + rate))
        if threshold > 0:
            self.assertEqual(state.liquidation_threshold, reported(threshold))
            self.assertIs(state.liquidation, mark <= threshold if side == "long" else mark >= threshold)
        else:
            self.assertIsNone(state.liquidation_threshold)
            self.assertIs(state.liquidation, side == "short")
        self.assertEqual(state.initial_margin, reported(margin))
        self.assertEqual(state.maintenance_margin, maintenance)
        self.assertEqual(state.isolated_equity, reported(equity))
        self.assertEqual(state.buffer, reported(buffer))
        self.assertIs(state.liquidation, buffer <= 0)
        self.assertEqual(state.reason, reason)
        return buffer

    def check_screen_and_state(self, args, funding, stop, tick, fee_rate, cash):
        q, entry, mark, leverage, rate = (Fraction(args[key]) for key in
                                         ("quantity", "entry", "mark", "leverage", "maintenance_rate"))
        side = args["side"]
        margin = q * entry / leverage
        state = margin_state(**args, settled_funding=funding)
        self.check_state(state, side, q, entry, mark, margin, rate, Fraction(funding))
        screen = screen_entry(**args, stop=stop, tick=tick, entry_fee_rate=fee_rate, available=cash)
        mark_buffer = self.check_state(screen.at_mark, side, q, entry, mark, margin, rate, 0)
        stop_buffer = self.check_state(screen.at_stop, side, q, entry, Fraction(stop), margin, rate, 0)
        self.assertLess(stop_buffer, mark_buffer)
        fee = q * entry * Fraction(fee_rate)
        self.assertEqual(screen.entry_fee, fee)
        self.assertEqual(screen.required_funds, reported(margin + fee))
        reasons = []
        if Fraction(cash) < margin + fee:
            reasons.append("insufficient_funds")
        if mark_buffer <= 0:
            reasons.append("liquidation_at_mark")
        if stop_buffer <= 0:
            reasons.append("liquidation_at_stop")
        self.assertEqual(screen.reasons, tuple(reasons))
        self.assertIs(screen.accepted, not reasons)

    def test_full_precision_products_and_smallest_tick(self):
        args = BASE | dict(quantity="1." + "2" * 33, entry="9." + "8" * 18 + "e18",
                           mark="2." + "3" * 33, maintenance_rate="0." + "9" * 34,
                           leverage="1e18")
        self.check_screen_and_state(args, "-1e-18", "1e-18", "1e-18", "0." + "7" * 34, "1e18")

    def test_seeded_fraction_boundaries(self):
        rng = Random(16016)
        rates = (0, ".0001", ".005", ".0625", ".25", ".75", ".9999")
        for side in ("long", "short"):
            for case in range(1600):
                entry = 1000 * rng.randint(1, 200)
                tick = Decimal(rng.choice((".01", ".25", "1", "5")))
                q = Decimal(rng.randint(1, 30000)).scaleb(-4)
                leverage = rng.choice((".25", ".75", 1, "1.5", 3, "7.25", 20, 37, 100))
                rate = rng.choice(rates)
                funding = rng.choice((0, rng.randint(-5000, 5000), 2 * q * entry, -3 * q * entry))
                if case % 5 == 0:
                    # Exactly on the boundary or a tick either side, with no funding.
                    leverage, rate, percent = (4, ".0625", 80) if side == "long" else (2, ".25", 120)
                    funding = 0
                    mark = entry * percent // 100 + tick * rng.choice((-1, 0, 1))
                elif case % 5 in (1, 2):
                    # Adjacent ticks to a funded or unfunded root, including repeating quotients.
                    collateral = Fraction(entry) / Fraction(leverage)
                    if case % 5 == 1:
                        collateral += Fraction(funding) / Fraction(q)
                    if side == "long":
                        root = (entry - collateral) / (1 - Fraction(rate))
                    else:
                        root = (entry + collateral) / (1 + Fraction(rate))
                    mark = tick * max(2, root // Fraction(tick) + rng.randrange(2))
                else:
                    mark = Decimal(entry * rng.randint(1, 250)) / 100
                gap = tick * rng.randint(1, 1000)
                if side == "long":
                    stop = max(tick, min(mark, entry) - gap)
                else:
                    stop = max(mark, entry) + gap
                args = dict(side=side, quantity=q, entry=entry, mark=mark, leverage=leverage,
                            maintenance_rate=rate)
                fee_rate = rng.choice(rates)
                cash = rng.choice((0, rng.randint(1, 50000), 5 * q * entry))
                with self.subTest(case=case, **args, funding=funding, stop=stop, tick=tick,
                                  fee_rate=fee_rate, cash=cash):
                    self.check_screen_and_state(args, funding, stop, tick, fee_rate, cash)
