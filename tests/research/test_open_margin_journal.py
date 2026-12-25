"""Rebuild a pending exit, a breaching instant and its funding cutoff."""

import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from btclab.ledger import JournalError
from btclab.research import Backfill, GapEnd, GapStart, ResearchRun, RunJournal
from .fixtures import C, M, bar, quote, rows, snapshot, trade
from .pretrade_crash_child import BOUNDARIES
from .run_crash_child import send
from .test_open_margin import (
    MONITOR, OPTIONS, PENDING, QUIET, SIDES, breach, check, frozen, mark, opening, payment, posted,
    safe, uncertain,
)
from .test_run_crash import disk
from .test_run_journal import JournalCase, stored, visible
from .test_run_pretrade import entry


def stream(short, stop, side, price, amount):
    return [
        *opening(short), ("advance", 220), trade(250, stop), mark(440, price),
        quote(450, stop, side, name="exit"), mark(450, 100000, "replacement"),
        payment(450, 1, "credit", 445), payment(450, amount, effective=445),
        ("advance", 450), payment(460, -1, "held", 449), payment(460, -1, "uncertain", 450),
        quote(470, stop, side, name="later"), mark(471, price, "late"), ("conclude", 500),
    ]


class MarginJournal(JournalCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def controls(self, side, calls):
        path = self.root / side
        plain = ResearchRun("r", OPTIONS, 10000)
        states, tables, image = [], [], None
        with RunJournal.create(path, "r", OPTIONS, 10000):
            pass
        with RunJournal.create(self.root / (side+"-control"), "r", OPTIONS, 10000) as control:
            for n in range(len(calls)+1):
                if n:
                    value = calls[n-1]
                    if isinstance(value, tuple):
                        getattr(plain, value[0])(value[1])
                    else:
                        self.assertEqual(plain.process(value), "accepted")
                    self.assertEqual(send(control, n, value), "accepted")
                self.assertEqual(snapshot(control), snapshot(plain))
                self.assertEqual(repr(snapshot(control)), repr(snapshot(plain)))
                self.assertEqual(control.account.average_entry, plain.account.average_entry)
                states.append(visible(control))
                tables.append(stored(control._db))
                if n < len(calls) and calls[n] == ("advance", 450):
                    image = path.read_bytes()
                self.assertEqual(disk(path), tables[n])
                with RunJournal.open(path) as j:
                    self.assertTrue(j.paused)
                    self.assertEqual(visible(j), states[n])
                    self.assertEqual(repr(visible(j)), repr(states[n]))
                    self.assertEqual(stored(j._db), tables[n])
                    if n:
                        self.unchanged(j, lambda: send(j, n, calls[n-1]))
                    j.resume(n)
                    if n < len(calls):
                        self.assertEqual(send(j, n+1, calls[n]), "accepted")
        return plain, (states, tables, image)

    def exercise(self, side, calls, control, boundary):
        states, tables, image = control
        seq = calls.index(("advance", 450)) + 1
        path = self.root / f"{side}-{boundary}.sqlite"
        path.write_bytes(image)
        child = subprocess.run(
            [sys.executable, "-B", "-m", "tests.research.open_margin_crash_child",
             str(path), str(seq), boundary], capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(child.returncode, BOUNDARIES[boundary], child.stderr)
        self.assertEqual(child.stdout.strip(), f"{seq} {boundary}")
        committed = boundary == "after_commit"
        prefix = seq if committed else seq-1
        with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as db:
            self.assertEqual(stored(db), tables[prefix])
        with RunJournal.open(path) as j:
            self.assertTrue(j.paused)
            self.assertEqual(visible(j), states[prefix])
            self.assertEqual(stored(j._db), tables[prefix])
            j.resume(prefix)
            for n in range(seq, len(calls)+1):
                result = "duplicate" if n == seq and committed else "accepted"
                self.assertEqual(send(j, n, calls[n-1]), result)
                self.assertEqual(visible(j), states[n])
                self.assertEqual(stored(j._db), tables[n])
        self.assertEqual(disk(path), tables[-1])

    def test_every_prefix_retry_and_abrupt_exit_during_breach(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            for short, stop, side, price, amount, _ in SIDES:
                name = "short" if short else "long"
                calls = stream(short, stop, side, price, amount)
                plain, control = self.controls(name, calls)
                m = mark(440, price)
                last = breach(short, 450, m, confirmed=".50" if short else -9750)
                self.assertEqual(rows(plain, "MARGIN"), [safe(short, m), last])
                self.assertEqual(rows(plain, "UNRESOLVED"), [frozen(450)])
                self.assertEqual((plain.status, plain.pending_exit, plain.cash, len(plain.account.events)),
                                 ("UNRESOLVED", PENDING, D("9999.5" if short else 249), 4))
                self.assertEqual(rows(plain, "EXCLUDED")[0].data["interval"], (450, None))
                jobs = {b: pool.submit(self.exercise, name, calls, control, b) for b in BOUNDARIES}
                for boundary, job in jobs.items():
                    with self.subTest(side=name, boundary=boundary):
                        job.result()

    def test_every_prefix_of_late_exit_repair_and_conclusion(self):
        for short, stop, side, price, amount, cash in SIDES:
            prefix = [*opening(short), ("advance", 220)]
            with self.subTest(short=short, outcome="fill"):
                m = mark(440, price)
                plain, _ = self.controls(side + "-fill", [
                    *prefix, trade(250, stop), m, ("advance", 450),
                    quote(460, stop, side, name="exit"), payment(460, "-.49", effective=455),
                    ("advance", 460), mark(461, 200000 if short else 1, "flat"),
                    payment(470, 1, "late", 459), ("advance", 470),
                ])
                last = (check(True, 460, "SAFE", m, "-.49", "99.51", "99.5", ".01") if short else
                        check(False, 460, "SAFE", m, "-.49", "9799.51", 49, "9750.51"))
                self.assertEqual(rows(plain, "MARGIN"), [safe(short, m), last])
                self.assertEqual((plain.status, plain.position, plain.cash), ("HEALTHY", 0, D("9800.51")))
            m = mark(120001, price)
            for outcome, at, calls in (
                ("repair", 120002, [GapStart("gap", C, M), payment(90000, amount), GapEnd("end", C, 2*M),
                                    m, Backfill("batch", C, 120002, (bar(prices=QUIET),)), ("advance", 120002)]),
                ("conclude", 120100, [trade(119980, stop), GapStart("gap", C, 119990), payment(119995, amount),
                                      GapEnd("end", C, 2*M), m, ("conclude", 120100)]),
            ):
                with self.subTest(short=short, outcome=outcome):
                    plain, _ = self.controls(side + "-" + outcome, prefix + calls)
                    self.assertEqual(rows(plain, "MARGIN"), [safe(short, m), breach(short, at, m)])
                    self.assertEqual([t.kind for t in plain.trace[-3:]], ["MARGIN", "FUNDING", "UNRESOLVED"])
                    self.assertEqual((plain.status, plain.cash), ("UNRESOLVED", D(cash)))

    def test_failed_check_retry_and_other_engine_refused_unchanged(self):
        path = self.root / "version.sqlite"
        calls = stream(True, 102000, "ask", 199000, "-.50")
        with RunJournal.create(path, "r", OPTIONS, 10000) as j:
            for seq, value in enumerate(calls, 1):
                if value == ("advance", 450):
                    with patch(MONITOR, side_effect=RuntimeError("monitor failed")):
                        self.unchanged(j, lambda: send(j, seq, value), RuntimeError)
                self.assertEqual(send(j, seq, value), "accepted")
            self.assertEqual(rows(j, "UNRESOLVED"), [frozen(450)])
        with closing(sqlite3.connect(path)) as db:
            db.executescript("UPDATE metadata SET engine_version='other'")
        before = path.read_bytes()
        with self.assertRaisesRegex(JournalError, "different engine version"):
            RunJournal.open(path)
        self.assertEqual(path.read_bytes(), before)

    def test_every_prefix_of_a_credit_and_a_held_debit_at_conclusion(self):
        for short, stop, side, price, amount, _ in SIDES:
            with self.subTest(short=short):
                m = mark(120001, price)
                plain, _ = self.controls(side + "-credit", [
                    *opening(short), ("advance", 220), trade(119980, stop), GapStart("lost", C, 119990),
                    payment(119995, amount), GapEnd("back", C, 120000), m, payment(120100, 1, "credit", 119989),
                    ("advance", 120100), ("conclude", 120100), payment(120101, 2, "late", 120100),
                    ("advance", 120101),
                ])
                self.assertEqual(rows(plain, "MARGIN")[-1],
                                 breach(short, 120100, m, confirmed=".50" if short else -9750))
                self.assertEqual(plain.cash, D("10000.50" if short else 250))

    def test_every_prefix_and_abrupt_exit_with_an_uncertain_payment(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            for short, stop, side, price, amount, _ in SIDES:
                m, f = mark(440, price), payment(450, amount)
                late = payment(451, -1, "late", 450)
                calls = [
                    *opening(short), ("advance", 220), trade(250, stop), m, quote(450, stop, side, name="exit"),
                    f, ("advance", 450), late, payment(451, -1, "early", 449), ("conclude", 500),
                ]
                plain, control = self.controls(side, calls)
                self.assertEqual(rows(plain, "MARGIN"), [safe(short, m), breach(short, 450, m, confirmed=0)])
                self.assertEqual(rows(plain, "UNRESOLVED"), [frozen(450)])
                self.assertEqual(rows(plain, "EXCLUDED"), [uncertain(f, 450), uncertain(late, 450)])
                self.assertEqual(plain.account.events, (entry(short, qty=".10"), posted(-1, "early")))
                self.assertEqual((plain.cash, plain.position, plain.pending_exit, plain.status),
                                 (9999, D("-.10" if short else ".10"), PENDING, "UNRESOLVED"))
                before = snapshot(plain)
                self.assertEqual(plain.process(f), "duplicate")
                self.assertEqual(snapshot(plain), before)
                jobs = {b: pool.submit(self.exercise, side, calls, control, b) for b in BOUNDARIES}
                for boundary, job in jobs.items():
                    with self.subTest(short=short, boundary=boundary):
                        job.result()
