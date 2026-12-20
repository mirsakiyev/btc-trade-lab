"""Accepted history must outlive any mutation of public event objects."""

import copy
import pickle
import unittest
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal

from btclab.ledger import Account, Fill, Funding, OrderRejection


CASES = (
    (Fill("x", "buy", "0.0100", 60000, "0.0005", "maker", "open"), "price", Decimal(59000)),
    (Funding("x", "42"), "amount", Decimal(13)),
    (OrderRejection("x", "expired"), "reason", "cancelled"),
)


def balances(account):
    return (
        account.cash, account.position, account.average_entry, account.fees,
        account.funding, account.gross_realized_pnl, account.equity(60500),
    )


class HistoryTests(unittest.TestCase):
    def test_account_copies_have_independent_history_and_ids(self):
        for clone in (copy.copy, copy.deepcopy):
            with self.subTest(copy=clone.__name__):
                original = Account(10000)
                entry = CASES[0][0]
                original.apply(entry)
                before = balances(original)
                other = clone(original)
                self.assertIsNot(other, original)
                self.assertEqual(balances(other), before)
                self.assertEqual(other.apply(entry), "duplicate")
                credit = Funding("next", 42)
                debit = Funding("next", -13)
                self.assertEqual(other.apply(credit), "accepted")
                self.assertEqual(original.events, (entry,))
                self.assertEqual(balances(original), before)
                self.assertEqual(original.apply(debit), "accepted")
                self.assertEqual(other.events, (entry, credit))
                self.assertEqual(other.funding, 42)
                self.assertEqual(original.events, (entry, debit))
                self.assertEqual(original.funding, -13)

    def test_metaclass_cannot_alias_an_event_type(self):
        class Alias(type):
            def __eq__(cls, other):
                return other is Funding

        class Impostor(Funding, metaclass=Alias):
            pass

        account = Account(10000)
        account.apply(Funding("prior", 1))
        before = account.events, balances(account)
        with self.assertRaises(TypeError):
            account.apply(Impostor("x", 42))
        self.assertEqual((account.events, balances(account)), before)
        self.assertEqual(account.apply(Funding("x", 42)), "accepted")

    def check_mutation(self, via_history, force=False):
        for original, field, value in CASES:
            with self.subTest(kind=type(original).__name__):
                account = Account(10000)
                incoming = replace(original)
                conflict = replace(original, **{field: value})
                self.assertEqual(account.apply(incoming), "accepted")
                before = balances(account)
                target = account.events[0] if via_history else incoming
                if force:
                    object.__setattr__(target, field, value)
                else:
                    try:
                        target.__setstate__(conflict.__getstate__())
                    except FrozenInstanceError:
                        pass

                self.assertEqual(account.events, (original,))
                self.assertEqual(balances(account), before)
                self.assertEqual(account.apply(original), "duplicate")
                with self.assertRaises(ValueError):
                    account.apply(conflict)
                replay = Account(account.opening_cash)
                for event in account.events:
                    self.assertEqual(replay.apply(event), "accepted")
                self.assertEqual(balances(replay), before)
                self.assertEqual(balances(account), before)

    def test_setstate_on_caller_reference(self):
        self.check_mutation(via_history=False)

    def test_setstate_on_history_reference(self):
        self.check_mutation(via_history=True)

    def test_bypassing_frozen_setters_cannot_change_history(self):
        self.check_mutation(via_history=False, force=True)
        self.check_mutation(via_history=True, force=True)

    def test_restore_only_initializes_fresh_instances(self):
        for original, _, _ in CASES:
            with self.subTest(kind=type(original).__name__):
                with self.assertRaises(FrozenInstanceError):
                    original.__setstate__(original.__getstate__())
                for clone in (copy.copy(original), copy.deepcopy(original),
                              pickle.loads(pickle.dumps(original))):
                    self.assertIsNot(clone, original)
                    self.assertEqual(clone, original)

    def test_revalidate_before_accepting(self):
        for original, field, bad in (
            (CASES[0][0], "quantity", Decimal(-1)),
            (CASES[1][0], "amount", Decimal("NaN")),
            (CASES[2][0], "reason", ""),
        ):
            with self.subTest(field=field):
                account = Account(10000)
                incoming = replace(original)
                object.__setattr__(incoming, field, bad)
                with self.assertRaises(ValueError):
                    account.apply(incoming)
                self.assertEqual(account.events, ())
                self.assertEqual(account.apply(original), "accepted")

    def test_arithmetic_uses_the_validated_fields(self):
        account = Account(10000)
        incoming = Funding("x", "42")
        object.__setattr__(incoming, "amount", "13.00")
        self.assertEqual(account.apply(incoming), "accepted")
        self.assertEqual(account.cash, Decimal(10013))
        self.assertEqual(account.events[0].amount.as_tuple(), Decimal("13.00").as_tuple())
        self.assertEqual(account.apply(Funding("x", 13)), "duplicate")
