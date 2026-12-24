"""Synthetic entry decisions and comparisons with both checks called directly."""

import unittest
from contextlib import contextmanager
from dataclasses import FrozenInstanceError
from decimal import Decimal
from inspect import Parameter, signature
from itertools import product
from unittest.mock import patch

from btclab.margin import EntryScreen, MarginError, screen_entry
from btclab.pretrade import EntryDecision, validate_entry
from btclab.sizing import Sizing, SizingError, size_entry


BASE = dict(side="long", preset="day", equity=10000, entry=100000, tick=".01",
            quantity_step=".0001", minimum_quantity=".0001", entry_fee_rate=0,
            exit_fee_rate=0, mark=100000, maintenance_rate=".005")
FEES = dict(entry_fee_rate=".0005", exit_fee_rate=".0005")


@contextmanager
def wrapped_checks():
    with (patch("btclab.pretrade.size_entry", wraps=size_entry) as size,
          patch("btclab.pretrade.screen_entry", wraps=screen_entry) as screen):
        yield size, screen


def proposals():
    for side, preset in product(("long", "short"), ("day", "swing")):
        stop, beyond, adverse = (98000, 97000, 98500) if side == "long" else (102000, 103000, 101500)
        for price, quantity, leverage, available, allocation, fees, costs, mark in product(
            (None, stop), (None, ".002", ".10007"), (None, 100), (None, "2004.99"),
            (None, 1500), ({}, FEES), ({}, dict(slippage=40, funding=10)),
            ("100000.001", stop, beyond, adverse),
        ):
            yield BASE | fees | costs | dict(side=side, preset=preset, stop=price, quantity=quantity,
                                            leverage=leverage, available=available,
                                            allocation=allocation, mark=mark)
    for changes in (dict(leverage=0), dict(stop=100000), dict(quantity=".00009"),
                    dict(minimum_notional=50001), dict(mark=0), dict(maintenance_rate=1)):
        yield BASE | changes


class PretradeTests(unittest.TestCase):
    def test_signature_and_frozen_decision(self):
        parameters = dict(signature(validate_entry).parameters)
        for name in ("mark", "maintenance_rate"):
            parameter = parameters.pop(name)
            self.assertIs(parameter.kind, Parameter.KEYWORD_ONLY)
            self.assertIs(parameter.default, Parameter.empty)
        self.assertEqual(parameters, signature(size_entry).parameters)
        for name in BASE:
            args = BASE.copy()
            del args[name]
            with self.subTest(missing=name), self.assertRaises(TypeError):
                validate_entry(**args)
        decision = validate_entry(**BASE)
        with self.assertRaises(FrozenInstanceError):
            decision.approved = False

    def test_approved_entries(self):
        request = FEES | dict(stop=98000, quantity=".10")
        for changes, quantity, stop, effective, margin, funds, adjustments in (
            (dict(stop=98000), ".125", 98000, "1.25", 2500, 2500, ("risk",)),
            (request | dict(available=2005), ".10", 98000, 1, 2000, 2005, ()),
            (request | dict(available="2004.99"), ".0999", 98000, ".999", 1998, "2002.995", ("funds",)),
            (dict(quantity=".0128"), ".0128", "80468.75", ".128", 256, 256, ()),
            (dict(side="short", quantity=".0129"), ".0129", "119379.84", ".129", 258, 258, ()),
            (dict(preset="swing"), ".3", "99166.67", 3, 10000, 10000, ()),
            (dict(stop=98000, leverage=10), ".125", 98000, "1.25", 1250, 1250, ("risk",)),
            (FEES | dict(allocation=2000), ".1", "97598.80", 1, 2000, 2005, ()),
            (dict(stop=98000, slippage=40, funding=10), ".1219", 98000, "1.219", 2438, 2438, ("risk",)),
        ):
            with self.subTest(**changes):
                result = validate_entry(**(BASE | changes))
                self.assertIsInstance(result, EntryDecision)
                self.assertIs(result.approved, True)
                self.assertIsNone(result.stage)
                self.assertEqual(result.reasons, ())
                self.assertIsNone(result.message)
                self.assertIsInstance(result.sizing, Sizing)
                self.assertEqual(result.sizing.quantity, Decimal(quantity))
                self.assertEqual(result.sizing.stop, Decimal(stop))
                self.assertEqual(result.sizing.effective_leverage, Decimal(effective))
                self.assertEqual(result.sizing.adjustments, adjustments)
                self.assertIsInstance(result.screen, EntryScreen)
                self.assertIs(result.screen.accepted, True)
                self.assertEqual(result.screen.reasons, ())
                self.assertEqual(result.screen.at_mark.initial_margin, margin)
                self.assertEqual(result.screen.required_funds, Decimal(funds))

    def test_liquidation_rejections_keep_both_results_and_reason_order(self):
        at_stop = ("liquidation_at_stop",)
        both = ("liquidation_at_mark", "liquidation_at_stop")
        for changes, quantity, stop, reasons in (
            (dict(side="short", quantity=".002"), ".002", 225000, at_stop),
            (dict(side="short", quantity=".0128"), ".0128", "119531.25", at_stop),
            (dict(quantity=".0127", mark=80350), ".0127", "80314.97", both),
            (dict(stop=99000, leverage=100), ".25", 99000, at_stop),
        ):
            with self.subTest(**changes):
                result = validate_entry(**(BASE | changes))
                self.assertIs(result.approved, False)
                self.assertEqual(result.stage, "screening")
                self.assertEqual(result.reasons, reasons)
                self.assertIsNone(result.message)
                self.assertIsInstance(result.sizing, Sizing)
                self.assertEqual(result.sizing.quantity, Decimal(quantity))
                self.assertEqual(result.sizing.stop, Decimal(stop))
                self.assertIsInstance(result.screen, EntryScreen)
                self.assertIs(result.screen.accepted, False)
                self.assertEqual(result.screen.reasons, reasons)

    def test_sizing_refusals_skip_screening(self):
        for changes, reason, message in (
            (dict(quantity=".002"), "no_valid_stop", "derived stop would be zero or negative"),
            (dict(leverage=0), "invalid_input", "leverage must be positive"),
            (dict(available=0), "invalid_input", "available must be positive"),
            (dict(preset="week"), "invalid_input", "preset must be day or swing"),
            (dict(preset=[]), "invalid_input", "preset must be day or swing"),
            (dict(leverage=False), "invalid_input",
             "invalid leverage: expected a Decimal, string or integer"),
            (dict(available=""), "invalid_input", "invalid available: invalid decimal"),
        ):
            with self.subTest(**changes), wrapped_checks() as (size, screen):
                result = validate_entry(**(BASE | changes))
                self.assertEqual(result, EntryDecision(False, "sizing", (reason,), message, None, None))
                size.assert_called_once()
                screen.assert_not_called()

    def test_screen_errors_keep_only_sizing(self):
        invalid_stop = "stop must be on a tick beyond both entry and mark in the adverse direction"
        for changes, reason, message in (
            (dict(mark=98000), "invalid_stop", invalid_stop),
            (dict(side="short", stop=102000, mark=102000), "invalid_stop", invalid_stop),
            (dict(mark="bad"), "invalid_input", "invalid mark: invalid decimal"),
            (dict(maintenance_rate="bad"), "invalid_input", "invalid maintenance_rate: invalid decimal"),
        ):
            with self.subTest(**changes), wrapped_checks() as (size, screen):
                args = BASE | dict(stop=98000) | changes
                result = validate_entry(**args)
                size.assert_called_once()
                screen.assert_called_once()
                self.assertIs(result.approved, False)
                self.assertEqual(result.stage, "screening")
                self.assertEqual(result.reasons, (reason,))
                self.assertEqual(result.message, message)
                self.assertIsInstance(result.sizing, Sizing)
                self.assertEqual(result.sizing.quantity, Decimal(".125"))
                self.assertEqual(result.sizing.stop, args["stop"])
                self.assertIsNone(result.screen)

    def test_shared_defaults_resolved_before_sizing(self):
        for preset, leverage in (("day", 5), ("swing", 3)):
            with self.subTest(preset=preset), wrapped_checks() as (size, screen):
                validate_entry(**(BASE | dict(preset=preset, allocation=2000)))
                for check in (size, screen):
                    check.assert_called_once()
                    self.assertEqual(check.call_args.kwargs["leverage"], leverage)
                    self.assertEqual(check.call_args.kwargs["available"], 10000)

    def test_all_arguments_and_one_attempt(self):
        args = dict(side="short", preset="swing", equity=12345, entry=90000, tick=".25",
                    quantity_step=".001", minimum_quantity=".002", minimum_notional=73,
                    entry_fee_rate=".0004", exit_fee_rate=".0006", available="3501.75",
                    allocation=1800, leverage=7, risk_percent="2.25", slippage=17, funding=11)
        for stop, request, final, approved in ((91250, ".3219", ".14", True),
                                               (None, ".0027", ".002", False)):
            with self.subTest(stop=stop), wrapped_checks() as (size, screen):
                sizing_args = args | dict(stop=stop, quantity=request)
                result = validate_entry(**sizing_args, mark="90024.125", maintenance_rate=".006")
                size.assert_called_once_with(**sizing_args)
                self.assertIs(result.approved, approved)
                self.assertEqual(result.sizing.quantity, Decimal(final))
                screen.assert_called_once_with(
                    side="short", quantity=result.sizing.quantity, entry=90000, mark="90024.125",
                    stop=result.sizing.stop, tick=".25", leverage=7, maintenance_rate=".006",
                    entry_fee_rate=".0004", available="3501.75")
                self.assertIs(screen.call_args.kwargs["quantity"], result.sizing.quantity)
                self.assertIs(screen.call_args.kwargs["stop"], result.sizing.stop)

    def test_funds_rejection_is_final(self):
        # Sizing enforces the same funds limit, so inject this otherwise unreachable refusal.
        refusal = screen_entry(side="long", quantity=".125", entry=100000, mark=100000,
                               stop=98000, tick=".01", leverage=5, maintenance_rate=".005",
                               entry_fee_rate=0, available=2499)
        with wrapped_checks() as (size, screen):
            screen.return_value = refusal
            result = validate_entry(**BASE, stop=98000)
            size.assert_called_once()
            screen.assert_called_once()
        self.assertIs(result.approved, False)
        self.assertEqual(result.stage, "screening")
        self.assertEqual(result.reasons, ("insufficient_funds",))
        self.assertIsNone(result.message)
        self.assertIsInstance(result.sizing, Sizing)
        self.assertIs(result.screen, refusal)

    def test_unexpected_errors_propagate_unchanged(self):
        for check, error in (
            ("size_entry", SizingError("recheck", "sizing defect")),
            ("size_entry", MarginError("invalid_input", "wrong stage")),
            ("size_entry", RuntimeError("sizing failed")),
            ("screen_entry", SizingError("invalid_input", "wrong stage")),
            ("screen_entry", RuntimeError("screening failed")),
        ):
            with self.subTest(check=check, error=error), wrapped_checks() as (size, screen):
                failed = size if check == "size_entry" else screen
                failed.side_effect = error
                with self.assertRaises(type(error)) as caught:
                    validate_entry(**BASE)
                self.assertIs(caught.exception, error)
                size.assert_called_once()
                if check == "size_entry":
                    screen.assert_not_called()
                else:
                    screen.assert_called_once()

    def test_matches_direct_checks(self):
        outcomes = set()
        for args in proposals():
            with self.subTest(**args):
                result = validate_entry(**args)
                outcomes.add((result.stage, result.reasons))
                inputs = args.copy()
                mark = inputs.pop("mark")
                rate = inputs.pop("maintenance_rate")
                if inputs.get("leverage") is None:
                    inputs["leverage"] = 5 if inputs["preset"] == "day" else 3
                if inputs.get("available") is None:
                    inputs["available"] = inputs["equity"]
                try:
                    sizing = size_entry(**inputs)
                except SizingError as exc:
                    self.assertNotEqual(exc.reason, "recheck")
                    self.assertEqual(result, EntryDecision(False, "sizing", (exc.reason,),
                                                           str(exc), None, None))
                    continue
                self.assertEqual(result.sizing, sizing)
                try:
                    screen = screen_entry(
                        side=args["side"], quantity=sizing.quantity, entry=args["entry"], mark=mark,
                        stop=sizing.stop, tick=args["tick"], leverage=inputs["leverage"],
                        maintenance_rate=rate, entry_fee_rate=args["entry_fee_rate"],
                        available=inputs["available"])
                except MarginError as exc:
                    self.assertEqual(result, EntryDecision(False, "screening", (exc.reason,),
                                                           str(exc), sizing, None))
                    continue
                self.assertEqual(result.screen, screen)
                self.assertIs(result.approved, screen.accepted)
                self.assertEqual(result.stage, None if screen.accepted else "screening")
                self.assertEqual(result.reasons, screen.reasons)
                self.assertIsNone(result.message)
        self.assertEqual(outcomes, {
            (None, ()),
            ("sizing", ("invalid_input",)), ("sizing", ("invalid_stop",)),
            ("sizing", ("minimum_quantity",)), ("sizing", ("minimum_notional",)),
            ("sizing", ("no_valid_stop",)),
            ("screening", ("invalid_input",)), ("screening", ("invalid_stop",)),
            ("screening", ("liquidation_at_stop",)),
            ("screening", ("liquidation_at_mark", "liquidation_at_stop")),
        })
