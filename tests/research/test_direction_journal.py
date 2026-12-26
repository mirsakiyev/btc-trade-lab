"""Restart a reversal whose signal contradicts its candle."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory

from btclab.research import ConflictError, Levels, RunJournal
from . import test_consecutive_journal as consecutive
from . import test_reversal_journal as reversal
from .fixtures import quote, snapshot
from .pretrade_crash_child import BOUNDARIES
from .test_consecutive import SIDES, fields
from .test_direction import turn, turn_events
from .test_open_margin import mark, opening
from .test_partial_exit import part
from .test_reversal import config, trigger
from .test_run_journal import JournalCase


class DirectionJournal(JournalCase):
    def test_reopen_redeliver_and_crash_at_each_fill(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            for short, side, price, _ in SIDES:
                calls = [*opening(short), turn(short), part(short, 60210, ".02", price), ("advance", 60210),
                         mark(60300, price), part(short, 60300, 1, price), ("advance", 60300),
                         quote(60510, price, side, name="new"), ("advance", 60510)]
                root = Path(self.enterContext(TemporaryDirectory()))
                cfg = config(short, partial_exits=True)
                r, states, images = reversal.ReversalJournal.prefixes(self, root, cfg, calls)
                self.assertEqual(r.account.events, turn_events(short))
                self.assertEqual(fields(r, "FILL", "posted_at"), [(220,), (60210,), (60300,), (60510,)])
                self.assertEqual((r.cash, r.position, r.status, r.protection, r.pending_exit),
                                 (10060, D(".0503" if short else "-.0503"), "HEALTHY",
                                  Levels(93800 if short else 106200), None))
                jobs = {(n, b): pool.submit(consecutive.ConsecutiveJournal.crash, self, root, calls,
                                             states, n, image, b)
                        for n, image in images.items() for b in BOUNDARIES}
                for (n, boundary), job in jobs.items():
                    with self.subTest(short=short, seq=n, boundary=boundary):
                        job.result()

    def test_new_sequence_after_partial_close(self):
        for short, side, price, stop in SIDES:
            with self.subTest(short=short), TemporaryDirectory() as folder:
                s = turn(short)
                path = Path(folder) / "run"
                with RunJournal.create(path, "r", config(short, partial_exits=True), 10000) as j:
                    for n, record in enumerate([*opening(short), s], 1):
                        self.assertEqual(j.process(n, record), "accepted")
                with RunJournal.open(path) as j:
                    self.assertEqual(j.last_operation.value.direction, "long" if short else "short")
                    self.assertEqual(j.last_operation.value.bar, s.bar)
                    j.resume(4)
                    j.process(5, part(short, 60210, ".02", price))
                    j.advance(6, 60210)
                    before = snapshot(j)
                with RunJournal.open(path) as j:
                    j.resume(6)
                    self.assertEqual(j.process(7, s), "duplicate")
                    self.assertEqual(j.sequence, 7)
                    self.assertEqual(snapshot(j), before)
                    changed = replace(s, direction="short" if short else "long")
                    self.unchanged(j, lambda: j.process(8, changed), ConflictError)
                with RunJournal.open(path) as j:
                    self.assertEqual(snapshot(j), before)
                    self.assertEqual(j.account.events, turn_events(short)[:2])
                    self.assertEqual(fields(j, "DECISION", "attempt_id"), [("r:1",)])
                    self.assertEqual((j.cash, j.position, j.status, j.protection, j.pending_exit),
                                     (10024, D("-.03" if short else ".03"), "HEALTHY", Levels(stop), trigger()))
                    j.resume(7)
                    j.process(8, mark(60300, price))
                    j.process(9, part(short, 60300, 1, price))
                    j.advance(10, 60300)
                    j.process(11, quote(60510, price, side, name="new"))
                    j.advance(12, 60510)
                    self.assertEqual(j.account.events, turn_events(short))
