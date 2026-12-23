from collections import UserList
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal as D
from unittest.mock import patch

from btclab.ledger import Account, Funding
from btclab.research import (
    Backfill, Config, ConflictError, GapEnd, GapStart, Levels, ResearchRun, Settlement, Signal,
)
from .fixtures import (
    BASE, C, M, ReplayCase, bar, fresh, gap, opened, quote, repair, rows, signal, trade,
)


class Inputs(ReplayCase):
    def test_revalidate_before_copying_account(self):
        for short in (False, True):
            with self.subTest(short=short):
                r = opened(short)
                malformed = trade(300, 100)
                object.__setattr__(malformed, "price", 0)

                def submit():
                    with patch.object(Account, "__copy__", side_effect=AssertionError("already staged")):
                        r.process(malformed)

                self.refuse(r, submit, lambda: r.process(trade(300, 100)))
                self.check_open(r, short=short)

    def test_nested_calls_during_record_copy_are_atomic_and_guard_is_released(self):
        for short in (False, True):
            for method in ("process", "advance", "conclude"):
                with self.subTest(short=short, method=method):
                    r = opened(short)
                    gap(r)
                    good = Backfill("repair", C, 2*M, [bar(prices=(100, 101, 99, 100))])
                    incoming = replace(good)
                    arg = Settlement("nested", C, 221, 2*M, 1) if method == "process" else 2*M

                    class Reenter(list):
                        def __iter__(self):
                            getattr(r, method)(arg)
                            return super().__iter__()

                    object.__setattr__(incoming, "bars", Reenter(good.bars))
                    self.refuse(r, lambda: r.process(incoming), lambda: r.process(good))
                    r.advance(2*M)
                    self.check_open(r, short=short)
                    r.process(Settlement("nested", C, 221, 2*M+1, 1))
                    r.conclude(2*M+1)
                    self.check_open(r, short=short, cash="10000.995")

    def test_nested_calls_during_advance_and_conclude_leave_outer_posting_retryable(self):
        for short in (False, True):
            for outer in ("advance", "conclude"):
                for inner in ("advance", "conclude", "process"):
                    with self.subTest(short=short, outer=outer, inner=inner):
                        r = opened(short)
                        r.process(Settlement("f", C, 221, 300, "-.02"))
                        arg = trade(300, 100) if inner == "process" else 300

                        def submit():
                            original = Account.apply

                            def reenter(account, event):
                                with patch.object(Account, "apply", original):
                                    getattr(r, inner)(arg)
                                return original(account, event)

                            with patch.object(Account, "apply", reenter):
                                getattr(r, outer)(300)

                        self.refuse(r, submit, lambda: getattr(r, outer)(300))
                        self.check_open(r, short=short, cash="9999.975")
                        self.assertEqual(r.account.events[1:], (Funding("r:funding:f", "-.02"),))

    def test_records_and_config(self):
        with self.assertRaises(TypeError):
            Config(C, 1, 1, 1, 1, 0)
        for value in (1.0, True, D("NaN"), D("Infinity"), "-Infinity", "1e-19", "bad"):
            for make in (lambda: quote(price=value), lambda: quote(size=value),
                         lambda: bar(volume=value), lambda: Levels(value),
                         lambda: fresh(taker_fee_rate=value), lambda: fresh(quantity=value),
                         lambda: fresh(gap_allowance=value), lambda: ResearchRun("r", BASE, value),
                         lambda: Settlement("s", C, 1, 1, value)):
                with self.subTest(value=value):
                    r = fresh()
                    self.refuse(r, make, lambda: r.process(quote()))
        for make in (
            lambda: bar(1), lambda: bar(prices=(99, 98, 1, 1)),
            lambda: bar(low=101), lambda: bar(close=105), lambda: bar(close=98),
            lambda: bar(low=0), lambda: bar(volume=-1), lambda: bar(final=1),
            lambda: bar(start=True), lambda: bar(basis=""),
            lambda: signal(at=-1), lambda: Signal("s", C, 1, 2),
            lambda: quote(size=0), lambda: quote(price=0), lambda: quote(price=None),
            lambda: quote(size=None), lambda: quote(side="buy"), lambda: quote(name=" "),
            lambda: quote(event=221), lambda: quote(at=True), lambda: trade(0, 0),
            lambda: trade(0, 1, 1), lambda: trade(1, 1, False), lambda: Settlement("s", C, 2, 1, 0),
            lambda: GapStart("g", "", 1), lambda: GapEnd("g", C, 1.0),
            lambda: Backfill("b", C, True, ()), lambda: Backfill("b", C, 2*M, [None]),
            lambda: fresh(tick=0), lambda: fresh(quantity_step=0), lambda: fresh(minimum_quantity=-1),
            lambda: fresh(taker_fee_rate=-1), lambda: fresh(gap_allowance=-1), lambda: fresh(short=1),
            lambda: fresh(order_delay_ms=False), lambda: fresh(quote_age_ms=-1),
            lambda: ResearchRun("", BASE, 10000),
        ):
            r = fresh()
            self.refuse(r, make, lambda: r.process(signal()))
        self.refuse(r, lambda: r.process(object()), lambda: r.process(quote()))
        items = [bar()]
        batch = Backfill("b", C, 2*M, items)
        items.clear()
        self.assertEqual(batch.bars, (bar(),))
        self.assertIsInstance(quote().price, D)

    def test_public_views(self):
        r = opened()
        prefix = r.trace
        self.assertIsInstance(prefix, tuple)
        for obj, key in ((BASE, "tick"), (BASE.long, "stop"), (signal(), "bar"),
                         (bar(), "open"), (prefix[-1], "kind")):
            with self.assertRaises((FrozenInstanceError, AttributeError)):
                setattr(obj, key, 0)
        with self.assertRaises(TypeError):
            prefix[-1].data["fee"] = 42
        for key in ("account", "position", "cash", "clock", "status", "trace", "pending_exit", "protection"):
            with self.assertRaises(AttributeError):
                setattr(r, key, None)
        r.account.apply(Funding("outside", 100))
        self.check_open(r)
        r.process(trade(230, 98))
        self.assertEqual(r.trace[:len(prefix)], prefix)

    def test_overlap_only_with_an_extra_supplied_minute(self):
        r = opened()
        gap(r, 2*M, 3*M)
        before = bar()
        repair(r, before, bar(2*M, name="inside"), at=3*M)
        self.duplicate(r, Backfill("overlap", C, 4*M, [before]))
        self.check_open(r)

    def test_backfill_accepts_a_sequence_and_isolates_bar_inputs(self):
        source = UserList([bar()])
        batch = Backfill("repair", C, 2*M, source)
        source.clear()
        self.assertEqual(batch.bars, (bar(),))

    def test_clock_atomicity_and_identity_first(self):
        r = fresh()
        r.process(signal())
        r.process(quote())
        self.refuse(r, lambda: r.process(trade(219, 98)), lambda: r.process(trade(220, 100)))
        self.refuse(r, lambda: r.process(replace(trade(300, 98, name="new"), basis="mark")),
                    lambda: r.process(trade(221, 100, name="new")))
        self.check_open(r)
        r.advance(221)
        for at in (220, 221):
            self.refuse(r, lambda: r.process(quote(at, name=str(at))),
                        lambda: r.process(quote(222, name=str(at))))
        self.refuse(r, lambda: r.advance(221), lambda: r.advance(222))
        self.refuse(r, lambda: r.advance(True), lambda: r.advance(223))
        self.refuse(r, lambda: r.conclude(1.5), lambda: r.conclude(224))
        self.duplicate(r, signal())
        self.duplicate(r, replace(signal(), available_at=5000))
        self.duplicate(r, replace(quote(), available_at=2000))
        self.duplicate(r, trade(5000, 100, 220))
        for bad in (quote(220, 99), replace(quote(), contract="wrong"),
                    trade(220, 98, name="q"), quote(220, name="signal-bar")):
            self.refuse(r, lambda: r.process(bad), lambda: self.duplicate(r, quote()), ConflictError)
        r.process(Settlement("f", C, 223, 225, 1))
        self.refuse(r, lambda: r.process(Settlement("f", C, 223, 226, 2)),
                    lambda: self.duplicate(r, Settlement("f", C, 223, 227, 1)), ConflictError)
        r.advance(225)
        self.assertEqual(r.account.funding, 1)

    def test_contract_and_gap_protocol(self):
        for correct in (signal(), trade(1, 99), quote(), Settlement("f", C, 0, 1, 2), GapStart("g", C, M)):
            r = fresh()
            self.refuse(r, lambda: r.process(replace(correct, contract="other")), lambda: r.process(correct))
        r = opened()
        end = GapEnd("end", C, 2*M)
        self.refuse(r, lambda: r.process(end), lambda: r.process(GapStart("start", C, M)))
        self.refuse(r, lambda: repair(r, bar()), lambda: r.process(end))
        repair(r, bar())
        self.check_open(r)

    def test_bad_batches_are_atomic_and_ids_reusable(self):
        a, b = bar(), bar(2*M, name="b")
        for bad, at in (
            ((), 3*M), ((b,), 3*M), ((a,), 3*M), ((a, b, bar(4*M, name="hole")), 5*M),
            ((a, b, bar(high=104, source_id="conflict")), 3*M),
            ((a, b, replace(b, close=100)), 3*M), ((a, replace(b, final=False)), 3*M),
            ((a, replace(b, basis="index")), 3*M), ((a, replace(b, contract="other")), 3*M),
            ((a, b, bar(3*M, name="early")), 4*M-1), ((a, replace(b, low=100)), 3*M),
            ((a, replace(b, source_id="lost")), 3*M),
        ):
            with self.subTest(bad=bad):
                r = opened()
                gap(r, M, 3*M)
                r.process(trade(3*M, 99, 2*M))
                self.check_open(r, "RECOVERING")
                self.refuse(r, lambda: repair(r, *bad, at=at), lambda: repair(r, a, b, at=3*M))
                self.check_open(r)

    def test_known_signal_minute_and_completed_retries(self):
        r = fresh()
        gap(r)
        sig = signal(at=2*M, start=M)
        r.process(sig)
        self.refuse(r, lambda: repair(r, bar()), lambda: repair(r, sig.bar))
        self.duplicate(r, Backfill("batch", C, 3*M, [sig.bar]))
        self.duplicate(r, Backfill("repeat", C, 3*M, [bar(2*M), sig.bar]))
        self.refuse(r, lambda: repair(r, bar(), name="retry", at=3*M),
                    lambda: self.duplicate(r, Backfill("retry", C, 3*M, [sig.bar])))
        r = opened()
        gap(r, M, 3*M)
        a, b = bar(prices=(100, 101, 98, 99)), bar(2*M, name="second")
        repair(r, b, a, at=3*M)
        r.advance(4*M)
        self.duplicate(r, Backfill("batch", C, 3*M, (a, b, b)))
        self.duplicate(r, Backfill("subset", C, 5*M, [b]))
        self.refuse(r, lambda: repair(r, replace(b, close=100), name="x", at=5*M),
                    lambda: self.duplicate(r, Backfill("x", C, 5*M, [b])), ConflictError)
        self.assertEqual(len(rows(r, "FILL")), 2)
