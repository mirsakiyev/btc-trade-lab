"""Rebuild the liquidation and its payments across each storage boundary."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from decimal import Decimal as D
from unittest.mock import patch

from btclab.ledger import Fill, JournalError
from btclab.research import RunJournal
from . import test_open_margin_journal as margin
from .fixtures import rows
from .test_liquidation import bad_mark, close_quote, start
from .test_open_margin import OPTIONS, entry, payment, posted, uncertain


class LiquidationJournal(margin.JournalCase):
    setUp = margin.MarginJournal.setUp
    controls = margin.MarginJournal.controls
    exercise = margin.MarginJournal.exercise

    def test_every_prefix_redelivery_and_crash_during_liquidation(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            for short, name, side, price, cash in ((True, "short", "buy", 199500, 49),
                                                   (False, "long", "sell", 98500, "98.50")):
                tie = payment(470, 1, "tie", 450)
                calls = [*start(short), close_quote(short, 449), bad_mark(short, 450),
                         payment(450, 1, "credit", 449), ("advance", 450),
                         payment(460, -2, "held", 449), tie, payment(480, -1, "late", 451),
                         ("conclude", 500)]
                with patch.object(margin, "OPTIONS", replace(OPTIONS, liquidation=True)):
                    plain, control = self.controls(name, calls)
                before = () if short else (posted("-9750.50", "initial"),)
                self.assertEqual(plain.account.events, (
                    entry(short, qty=".10"), *before,
                    Fill("r:liquidation", side, ".10", price, 0, "taker", "reduce"),
                    posted(1, "credit"), posted(-2, "held")))
                self.assertEqual((plain.cash, plain.position, plain.status), (D(cash), 0, "UNRESOLVED"))
                self.assertEqual(rows(plain, "EXCLUDED")[0], uncertain(tie, 450, end=451))
                jobs = {b: pool.submit(self.exercise, name, calls, control, b) for b in margin.BOUNDARIES}
                for boundary, job in jobs.items():
                    with self.subTest(side=name, boundary=boundary):
                        job.result()

    def test_other_engine_refused_unchanged(self):
        path = self.root / "version.sqlite"
        with RunJournal.create(path, "r", replace(OPTIONS, liquidation=True), 10000) as j:
            for seq, item in enumerate([*start(True), close_quote(True, 449), bad_mark(True, 450)], 1):
                j.process(seq, item)
            j.advance(seq+1, 450)
            self.assertEqual(j.account.events[-1].event_id, "r:liquidation")
        with closing(sqlite3.connect(path)) as db:
            db.executescript("UPDATE metadata SET engine_version='other'")
        before = path.read_bytes()
        with self.assertRaisesRegex(JournalError, "different engine version"):
            RunJournal.open(path)
        self.assertEqual(path.read_bytes(), before)
