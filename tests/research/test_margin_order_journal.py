"""Rebuild tied marks, the breach cutoff and the start of a second gap."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal as D

from btclab.research import GapStart
from . import test_open_margin_journal as margin
from .fixtures import C, quote, rows, trade
from .test_liquidation import bad_mark, before_second_gap, prior
from .test_margin_order import PENDING, SECOND, at_entry_price
from .test_open_margin import (
    PENDING as DUE, SIDES, breach, check, entry, frozen, half_buffer, mark, opening, payment, posted,
    uncertain,
)


class MarginOrderJournal(margin.JournalCase):
    setUp = margin.MarginJournal.setUp
    controls = margin.MarginJournal.controls
    exercise = margin.MarginJournal.exercise

    def test_every_prefix_and_abrupt_exit_during_tied_mark_breach(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            for short, stop, side, price, amount, _ in SIDES:
                with self.subTest(short=short):
                    near, good = mark(440, price), mark(440, 100000, "good")
                    late = payment(460, -2, "late", 450)
                    calls = [*opening(short), ("advance", 220), trade(250, stop), near, good,
                             quote(450, stop, side, name="exit"), payment(450, amount, effective=445),
                             ("advance", 450), payment(460, -1, "early", 449), late, ("conclude", 500)]
                    plain, control = self.controls(side, calls)
                    self.assertEqual(rows(plain, "MARGIN"), [
                        check(short, 440, "SAFE", good, 0, 10000, 50, 9950), breach(short, 450, near)])
                    self.assertEqual(rows(plain, "UNRESOLVED"), [frozen(450)])
                    self.assertEqual(rows(plain, "EXCLUDED"), [uncertain(late, 450)])
                    self.assertEqual(plain.account.events, (entry(short, qty=".10"), posted(amount),
                                                            posted(-1, "early")))
                    self.assertEqual((plain.cash, plain.position, plain.pending_exit, plain.status),
                                     (D("9998.50" if short else 248), D("-.10" if short else ".10"),
                                      DUE, "UNRESOLVED"))
                    jobs = {b: pool.submit(self.exercise, side, calls, control, b) for b in margin.BOUNDARIES}
                    for boundary, job in jobs.items():
                        with self.subTest(boundary=boundary):
                            job.result()

    def test_every_prefix_at_and_inside_second_gap(self):
        for short, stop, _, price, *_ in SIDES:
            with self.subTest(short=short):
                prefix = before_second_gap(short, stop)
                near = replace(mark(120010, price, "near"), event_time=120005)
                calls = [*prefix, GapStart("second", C, 120010), near, bad_mark(short, 120020),
                         payment(120021, -1), ("advance", 120021)]
                plain, _ = self.controls("short" if short else "long", calls)
                checks, events = prior(short)
                total, cash = (-1, 9999) if short else ("-9751.50", "248.50")
                self.assertEqual(rows(plain, "MARGIN"), [
                    *checks, at_entry_price(short, prefix[-1]), half_buffer(short, near),
                    check(short, 120021, "NO_MARK", None, total)])
                self.assertEqual(rows(plain, "UNRESOLVED"), SECOND)
                self.assertEqual(rows(plain, "EXCLUDED"), [])
                self.assertEqual(plain.account.events, (entry(short, qty=".10"), *events, posted(-1)))
                self.assertEqual((plain.cash, plain.position, plain.pending_exit, plain.status),
                                 (D(cash), D("-.10" if short else ".10"), PENDING, "UNRESOLVED"))
