"""Offline sizing examples and independent rational boundary checks."""

import unittest
from dataclasses import FrozenInstanceError
from decimal import ROUND_UP, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from random import Random
from unittest.mock import patch

from btclab.sizing import Sizing, SizingError, size_entry


BASE = dict(side="long", preset="day", equity=10000, entry=100000, tick="0.01",
            quantity_step="0.0001", minimum_quantity="0.0001",
            entry_fee_rate=0, exit_fee_rate=0)
FEES = dict(entry_fee_rate="0.0005", exit_fee_rate="0.0005")
LOW_RISK = dict(risk_percent=".4", quantity_step=".01", minimum_quantity=".01", **FEES)
SIDES = (("long", 98000), ("short", 102000))


def expected(requested, quantity, stop, source, notional, effective, used, unused,
             budget, before, after, adjustments=()):
    return Sizing(Decimal(requested), Decimal(quantity), Decimal(stop), source,
                  Decimal(notional), Decimal(effective), Decimal(used), Decimal(unused),
                  Decimal(budget), Decimal(before), Decimal(after), adjustments)


class SizingTests(unittest.TestCase):
    def refused(self, reason, *words, **changes):
        with self.assertRaises(SizingError) as caught:
            size_entry(**(BASE | changes))
        self.assertIsInstance(caught.exception, ValueError)
        self.assertEqual(caught.exception.reason, reason)
        self.assertTrue(str(caught.exception).strip())
        for word in words:
            self.assertIn(word, str(caught.exception))

    def checked(self, **changes):
        """Check feasibility and the adjacent step and tick with exact fractions."""
        args = BASE | changes

        def value(name, default=0):
            return Fraction(default if args.get(name) is None else args[name])

        equity, entry = value("equity"), value("entry")
        tick, step = value("tick"), value("quantity_step")
        available = value("available", equity)
        allocation = value("allocation", available)
        leverage = value("leverage", 5 if args["preset"] == "day" else 3)
        budget = equity * value("risk_percent", "2.5") / 100
        entry_fee = value("entry_fee_rate") * entry
        direction = -1 if args["side"] == "long" else 1
        derived = args.get("stop") is None

        def loss(q, price):
            return q * (abs(entry - price) + entry_fee + value("exit_fee_rate") * price
                        + value("slippage") + value("funding"))

        capacity = allocation * leverage / entry
        request = value("quantity", (capacity // step) * step)
        risk_price = entry + direction * tick if derived else value("stop")
        maximum = min(request, capacity, available / (entry / leverage + entry_fee),
                      budget / loss(1, risk_price))
        q = (maximum // step) * step
        if q < value("minimum_quantity"):
            return self.refused("minimum_quantity", **changes)
        if q * entry < value("minimum_notional"):
            return self.refused("minimum_notional", **changes)
        if derived and direction == -1 and loss(q, 0) <= budget:
            return self.refused("no_valid_stop", **changes)

        result = size_entry(**args)
        self.assertEqual(result.requested_quantity, request)
        self.assertEqual(result.quantity, q)
        self.assertEqual(result.notional, q * entry)
        self.assertEqual(result.risk_budget, budget)
        self.assertLessEqual(q * entry / leverage + q * entry_fee, available)
        self.assertLessEqual(q * entry, allocation * leverage)
        more = Fraction(result.quantity) + step
        exceeded = {
            "step": more > request,
            "leverage": more * entry > allocation * leverage,
            "funds": more * entry / leverage + more * entry_fee > available,
            "risk": loss(more, risk_price) > budget,
        }
        broken = tuple(name for name, over in exceeded.items() if over)
        self.assertTrue(broken)
        self.assertEqual(result.adjustments, broken if q < request else ())

        stop = Fraction(result.stop)
        self.assertGreater(stop, 0)
        self.assertEqual(stop % tick, 0)
        self.assertGreaterEqual(direction * (stop - entry), tick)
        self.assertEqual(result.loss_before_costs, q * abs(entry - stop))
        self.assertEqual(result.loss_after_costs, loss(q, stop))
        self.assertLessEqual(loss(q, stop), budget)
        if derived:
            self.assertEqual(result.stop_source, "derived")
            self.assertGreater(loss(q, stop + direction * tick), budget)
        else:
            self.assertEqual(result.stop_source, "strategy")
            self.assertEqual(stop, value("stop"))
        return result

    def test_day_and_swing(self):
        for side, day, swing in (("long", 99500, "99166.67"), ("short", 100500, "100833.33")):
            self.assertEqual(self.checked(side=side),
                             expected(".5", ".5", day, "derived", 50000, 5, 10000, 0,
                                      250, 250, 250))
            self.assertEqual(self.checked(side=side, preset="swing"),
                             expected(".3", ".3", swing, "derived", 30000, 3, 10000, 0,
                                      250, "249.999", "249.999"))

    def test_strategy_stop_and_smaller_request(self):
        for side, stop in SIDES:
            self.assertEqual(self.checked(side=side, stop=stop),
                             expected(".5", ".125", stop, "strategy", 12500, "1.25",
                                      2500, 7500, 250, 250, 250, ("risk",)))
            self.assertEqual(self.checked(side=side, stop=stop, quantity=Decimal("0.100")),
                             expected(".100", ".100", stop, "strategy", 10000, 1,
                                      2000, 8000, 250, 200, 200))

    def test_fees_at_strategy_prices(self):
        for side, stop, q, notional, effective, used, unused, before, after, next_loss in (
            ("long", 98000, ".119", 11900, "1.19", 2380, 7620, 238, "249.781", "251.88"),
            ("short", 102000, ".118", 11800, "1.18", 2360, 7640, 236, "247.918", "250.019"),
        ):
            result = self.checked(side=side, stop=stop, quantity_step=".001", **FEES)
            self.assertEqual(result, expected(".5", q, stop, "strategy", notional, effective,
                                              used, unused, 250, before, after, ("risk",)))
            next_q = Fraction(q) + Fraction(".001")
            self.assertEqual(next_q * (2000 + 50 + stop * Fraction(".0005")), Fraction(next_loss))
            self.assertGreater(Fraction(next_loss), 250)

    def test_leverage_one_and_wider_stop(self):
        for side, stop in (("long", 96000), ("short", 104000)):
            self.assertEqual(self.checked(side=side, stop=stop, leverage=1),
                             expected(".1", ".0625", stop, "strategy", 6250, ".625",
                                      6250, 3750, 250, 250, 250, ("risk",)))

    def test_budget_tracks_equity(self):
        for side, stop in SIDES:
            self.assertEqual(self.checked(side=side, stop=stop, equity=12000),
                             expected(".6", ".15", stop, "strategy", 15000, "1.25",
                                      3000, 9000, 300, 300, 300, ("risk",)))
            self.assertEqual(self.checked(side=side, stop=stop, equity=8000),
                             expected(".4", ".1", stop, "strategy", 10000, "1.25",
                                      2000, 6000, 200, 200, 200, ("risk",)))

    def test_allowances_once_per_btc(self):
        for side, stop in SIDES:
            self.assertEqual(self.checked(side=side, stop=stop, slippage=40, funding=10),
                             expected(".5", ".1219", stop, "strategy", 12190, "1.219",
                                      2438, 7562, 250, "243.8", "249.895", ("risk",)))
            result = self.checked(side=side, slippage=40, funding=10)
            self.assertEqual(result.stop, 99550 if side == "long" else 100450)
            self.assertEqual(result.loss_after_costs, 250)

    def test_fees_limit_funds_before_deriving_stop(self):
        for side, stop, before, after in (
            ("long", "99598.50", "200.22805", "249.997935975"),
            ("short", "100401.10", "200.02857", "249.998584285"),
        ):
            self.assertEqual(self.checked(side=side, **FEES),
                             expected(".5", ".4987", stop, "derived", 49870, "4.987",
                                      9974, 26, 250, before, after, ("funds",)))

    def test_risk_limits_size_before_deriving_stop(self):
        # Collateral plus the entry fee costs 20,050 per BTC, so funds permit 0.49.
        self.assertLessEqual(Fraction(".49") * 20050, 10000)
        self.assertGreater(Fraction(".50") * 20050, 10000)
        for side, stop, after, one_tick, next_tick in (
            ("long", "99997.44", "39.9979008", "99999.99", "99997.43"),
            ("short", "100002.56", "39.9988992", "100000.01", "100002.57"),
        ):
            with self.subTest(side=side):
                result = self.checked(side=side, **LOW_RISK)
                self.assertEqual(result, expected(".5", ".39", stop, "derived", 39000, "3.9",
                                                  7800, 2200, 40, ".9984", after, ("risk",)))
                for q, price in ((Fraction(".40"), Fraction(one_tick)),
                                 (Fraction(".39"), Fraction(next_tick))):
                    loss = q * (abs(100000 - price) + 50 + Fraction(".0005") * price)
                    self.assertGreater(loss, 40)

    def test_minimums_after_derived_stop_risk_reduction(self):
        for side, _ in SIDES:
            with self.subTest(side=side, minimum="quantity"):
                self.refused("minimum_quantity", "risk", side=side,
                             **(LOW_RISK | dict(minimum_quantity=".40")))
            with self.subTest(side=side, minimum="notional"):
                self.refused("minimum_notional", "risk", side=side,
                             minimum_notional="39000.01", **LOW_RISK)

    def test_smaller_request_already_fits_derived_stop(self):
        for side, stop, before in (("long", "99899.95", "20.01"), ("short", "100099.95", "19.99")):
            self.assertEqual(self.checked(side=side, quantity=".20", **LOW_RISK),
                             expected(".20", ".20", stop, "derived", 20000, 2,
                                      4000, 6000, 40, before, "39.999995"))

    def test_derived_stop_risk_ties_funds_at_existing_size(self):
        for side, stop, before, after in (
            ("long", "99997.96", ".9996", "49.9991002"),
            ("short", "100002.03", ".9947", "49.99519735"),
        ):
            with self.subTest(side=side):
                result = self.checked(side=side, risk_percent=".5", quantity_step=".01", **FEES)
                self.assertEqual(result, expected(".5", ".49", stop, "derived", 49000, "4.9",
                                                  9800, 200, 50, before, after, ("funds", "risk")))

    def test_large_size_with_fine_step(self):
        # Reaching the risk limit by decrementing the request would take 3.75e34 steps.
        result = self.checked(equity="1e18", entry=100, tick=1, funding=1,
                              quantity_step="1e-18", minimum_quantity="1e-18")
        self.assertEqual(result, expected("5e16", "1.25e16", 99, "derived", "1.25e18", "1.25",
                                          "2.5e17", "7.5e17", "2.5e16", "1.25e16", "2.5e16",
                                          ("risk",)))

    def test_allocation_and_available_below_equity(self):
        for side, stop, half_distance in (("long", 97500, 98750), ("short", 102500, 101250)):
            self.assertEqual(self.checked(side=side, allocation=2000),
                             expected(".1", ".1", stop, "derived", 10000, 1, 2000, 0,
                                      250, 250, 250))
            self.assertEqual(self.checked(side=side, available=4000),
                             expected(".2", ".2", half_distance, "derived", 20000, 2,
                                      4000, 0, 250, 250, 250))
            self.assertEqual(self.checked(side=side, available=4000, allocation=2000, quantity=".2"),
                             expected(".2", ".1", stop, "derived", 10000, 1, 2000, 0,
                                      250, 250, 250, ("leverage",)))

    def test_leverage_never_increases_budget(self):
        for side, stop in SIDES:
            for leverage in (1, 5, 20, 100):
                result = self.checked(side=side, stop=stop, leverage=leverage)
                self.assertEqual(result.risk_budget, 250)
                self.assertEqual(result.quantity, Decimal(".1" if leverage == 1 else ".125"))

    def test_off_step_and_tied_limits_in_order(self):
        for side, stop in (("long", "99500.01"), ("short", "100499.99")):
            result = self.checked(side=side, quantity=".10009", stop=stop)
            self.assertEqual(result.quantity, Decimal(".1"))
            self.assertEqual(result.adjustments, ("step",))
            tied = self.checked(side=side, quantity=".50009", stop=stop)
            self.assertEqual(tied.adjustments, ("step", "leverage", "funds", "risk"))
            self.assertEqual(self.checked(side=side, quantity=".5", stop=stop).adjustments, ())
            self.refused("minimum_quantity", "step", "leverage", "funds", "risk",
                         side=side, quantity=".50009", stop=stop, minimum_quantity=".50001")

    def test_exactly_one_adverse_tick_with_exit_fee(self):
        # At entry the fee is 99. A tick costs 0.01 long or 1.99 short, net of the fee change.
        for side, risk, stop, loss in (("long", "49.505", 99, "99.01"),
                                       ("short", "50.495", 101, "100.99")):
            args = dict(side=side, entry=100, tick=1, quantity=1, quantity_step=1,
                        equity=200, exit_fee_rate=".99")
            result = self.checked(**args, risk_percent=risk)
            self.assertEqual(result.stop, stop)
            self.assertEqual(result.loss_after_costs, Decimal(loss))
            with self.subTest(side=side):
                self.refused("minimum_quantity", "risk", **args,
                             risk_percent=Decimal(risk) - Decimal(".001"))

    def test_low_risk_with_fine_step(self):
        for side, stop, after in (("long", "99999.98", "39.997994001"),
                                  ("short", "100000.02", "39.998001999")):
            with self.subTest(side=side):
                self.assertEqual(self.checked(side=side, risk_percent=".4", **FEES),
                                 expected(".5", ".3999", stop, "derived", 39990, "3.999",
                                          7998, 2002, 40, ".007998", after, ("risk",)))

    def test_coarse_tick_and_funding_reduce_derived_size(self):
        for side, one_tick, funded in (("long", 99000, "99999.90"), ("short", 101000, "100000.10")):
            with self.subTest(side=side, tick=1000):
                self.assertEqual(self.checked(side=side, tick=1000),
                                 expected(".5", ".25", one_tick, "derived", 25000, "2.5",
                                          5000, 5000, 250, 250, 250, ("risk",)))
            with self.subTest(side=side, funding=500):
                self.assertEqual(self.checked(side=side, funding=500),
                                 expected(".5", ".4999", funded, "derived", 49990, "4.999",
                                          9998, 2, 250, ".04999", "249.99999", ("risk",)))

    def test_stop_cannot_fit_without_resizing_or_clamping(self):
        self.refused("no_valid_stop", quantity=".002")
        self.refused("no_valid_stop", quantity=".0025")
        self.assertEqual(self.checked(quantity=".0025", risk_percent="2.49999975").stop,
                         Decimal(".01"))
        self.assertEqual(self.checked(quantity=".002", side="short").stop, 225000)

    def test_invalid_strategy_stops(self):
        for side, bad in (("long", (100000, 100001, "99999.999", 0, -1)),
                          ("short", (100000, 99999, "100000.001", 0, -1))):
            for stop in bad:
                self.refused("invalid_stop", "stop", side=side, stop=stop)

    def test_minimums_are_inclusive_and_never_round_up(self):
        for side, stop in SIDES:
            self.refused("minimum_quantity", "risk", side=side, stop=stop, minimum_quantity=".12501")
            self.refused("minimum_notional", "risk", side=side, stop=stop, minimum_notional="12500.01")
            self.refused("minimum_quantity", "step", side=side, quantity=".00009")
            self.refused("minimum_notional", "funds", side=side, minimum_notional=49871, **FEES)
            self.assertEqual(self.checked(side=side, stop=stop, minimum_notional=12500,
                                          minimum_quantity=".125").quantity, Decimal(".125"))

    def test_required_fees_and_keyword_only_interface(self):
        for key in ("entry_fee_rate", "exit_fee_rate"):
            args = BASE.copy()
            del args[key]
            with self.assertRaisesRegex(TypeError, key):
                size_entry(**args)
        with self.assertRaises(TypeError):
            size_entry(*BASE.values())

    def test_only_none_selects_defaults(self):
        result = self.checked(quantity=None, stop=None, available=None, allocation=None, leverage=None)
        self.assertEqual(result, expected(".5", ".5", 99500, "derived", 50000, 5,
                                          10000, 0, 250, 250, 250))
        for name in ("quantity", "available", "allocation", "leverage"):
            for bad in (0, "-0", -1):
                self.refused("invalid_input", name, **{name: bad})

    def test_bad_argument_values(self):
        for name, values in {
            "side": ("buy", "Long", [], None, True),
            "preset": ("Day", "scalp", {}, None, 5),
            "equity": (0, -1, None),
            "entry": (0, -1, None, "99999.999"),
            "tick": (0, -1, None),
            "quantity_step": (0, -1, None),
            "minimum_quantity": (0, -1, None),
            "minimum_notional": (-1, None),
            "entry_fee_rate": (-1, 1, "1.00001", None),
            "exit_fee_rate": (-1, 1, 2, None),
            "risk_percent": (0, -1, "100.0001", None),
            "slippage": (-1, None),
            "funding": (-1, None),
            "available": ("10000.01",),
            "allocation": (10001,),
        }.items():
            for bad in values:
                with self.subTest(name=name, value=bad):
                    self.refused("invalid_input", name, **{name: bad})
        self.refused("invalid_input", "allocation", available=100, allocation=101)
        self.refused("invalid_input", "preset", preset="other", leverage=2)

    def test_malformed_numbers_name_the_argument(self):
        for name in ("equity", "entry", "tick", "quantity_step", "minimum_quantity",
                     "entry_fee_rate", "exit_fee_rate", "minimum_notional", "quantity",
                     "stop", "leverage", "available", "allocation", "risk_percent",
                     "slippage", "funding"):
            reason = "invalid_stop" if name == "stop" else "invalid_input"
            for bad in (0.0, 1.5, True, False, [], "", "bad", "NaN", Decimal("sNaN"),
                        Decimal("Infinity"), "-Infinity", "1e-19", "1e19", "0." + "1" * 35):
                with self.subTest(name=name, value=bad):
                    self.refused(reason, name, **{name: bad})

    def test_recheck_rejects_faulty_derived_prices(self):
        # Simulate a calculation error, including an on-tick price just over budget.
        for bad in ("99499.99", "99500.001", "100000", "100001", "0"):
            with patch("btclab.sizing._derived_stop", return_value=Decimal(bad)):
                self.refused("recheck")

    def test_independent_rounding_of_reported_ratios(self):
        args = dict(equity=3, entry=1, quantity=1, quantity_step=1,
                    leverage=3, stop=".99", risk_percent=100)
        result = self.checked(**args)
        self.assertEqual(result.effective_leverage, Decimal("0." + "3" * 50))
        self.assertEqual(result.collateral_used, Decimal("0." + "3" * 50))
        self.assertEqual(result.collateral_unused, Decimal("2." + "6" * 48 + "7"))
        near = self.checked(**args, allocation="0." + "3" * 33 + "4")
        self.assertEqual(near.collateral_unused, Decimal("6." + "6" * 48 + "7e-35"))

    def test_decisions_beyond_fifty_significant_digits(self):
        # With d = 1e-33, (1 - d)(1 + d) is strictly below 1.
        below = "0." + "9" * 33
        above = "1." + "0" * 32 + "1"
        args = dict(entry=1, quantity=1, quantity_step=".5", risk_percent=100, stop=".99")
        capped = self.checked(**args, equity=below, leverage=above)
        self.assertEqual(capped.quantity, Decimal(".5"))
        self.assertEqual(capped.adjustments, ("leverage", "funds"))
        funds = self.checked(**args, equity="1.0" + "9" * 32, leverage=above, entry_fee_rate=".1")
        self.assertEqual(funds.adjustments, ("funds",))

        # A budget of (1 - d^2)/10 cannot cover a distance of 0.1 for one BTC.
        for side, strategy, derived in (("long", ".9", ".95"), ("short", "1.1", "1.05")):
            args = dict(side=side, equity=below, entry=1, tick=".05", quantity_step=".5",
                        quantity=1, risk_percent="10." + "0" * 31 + "1")
            self.assertEqual(self.checked(**args, stop=strategy).quantity, Decimal(".5"))
            self.assertEqual(self.checked(**args).stop, Decimal(derived))

    def test_frozen_repeatable_and_independent_of_decimal_context(self):
        for stop in (None, 98000):
            args = BASE | FEES | dict(leverage=3, stop=stop)
            first = size_entry(**args)
            with self.assertRaises(FrozenInstanceError):
                first.quantity = Decimal(1)
            self.assertEqual(first, size_entry(**args))
            with localcontext() as context:
                context.prec = 3
                context.Emin, context.Emax = -3, 3
                context.rounding = ROUND_UP
                context.traps[Inexact] = context.traps[Rounded] = True
                self.assertEqual(size_entry(**args), first)
                self.assertEqual(context.prec, 3)

    def test_seeded_fraction_boundaries(self):
        rng = Random(15015)
        for side, direction in (("long", -1), ("short", 1)):
            for derived in (False, True):
                fitted = 0
                cost_reductions = 0
                for case in range(1000):
                    entry = 1000 * rng.randint(2, 180)
                    tick = Decimal(rng.choice((".01", ".25", "1", "5", "50", "125", "500")))
                    equity = 500 * rng.randint(1, 200)
                    available = equity * rng.randint(2, 10) // 10
                    args = dict(
                        side=side, preset=rng.choice(("day", "swing")), equity=equity,
                        entry=entry, tick=tick, available=available,
                        allocation=available * rng.randint(2, 10) // 10,
                        quantity_step=rng.choice((".0001", ".001", ".0025", ".01", ".05", ".125")),
                        leverage=rng.choice((None, ".75", "1.5", 3, "7.25", 10, 20, 50)),
                        risk_percent=rng.choice((".25", ".8", "1.25", "2.5", "4", "7.5", 10)),
                        entry_fee_rate=rng.choice((0, ".0001", ".0005", ".0012")),
                        exit_fee_rate=rng.choice((0, ".0002", ".0005", ".0017")),
                        slippage=rng.randint(0, 30), funding=rng.randint(0, 20),
                    )
                    if not derived:
                        distance = tick * rng.randint(1, max(1, int(entry // (5 * tick))))
                        args["stop"] = entry + direction * distance
                    if rng.randrange(2):
                        args["quantity"] = Decimal(rng.randint(1, 30000)).scaleb(-4)
                    with self.subTest(case=case, **args):
                        result = self.checked(**args)
                        if result is not None:
                            fitted += 1
                            if derived and result.adjustments == ("risk",):
                                # The next step fits the tick alone, but fails after costs.
                                more = Fraction(result.quantity) + Fraction(args["quantity_step"])
                                if more * Fraction(tick) <= result.risk_budget:
                                    cost_reductions += 1
                self.assertGreater(fitted, 500)
                if derived:
                    self.assertGreaterEqual(cost_reductions, 50, side)
