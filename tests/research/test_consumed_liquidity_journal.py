"""Recover the close and both refusals of its quote across journal restarts."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from . import test_consecutive_journal as consecutive
from . import test_reversal_journal as reversal
from .fixtures import M, quote, signal, trade
from .pretrade_crash_child import BOUNDARIES
from .test_consecutive import BASE, SIDES, fields, next_entry
from .test_consumed_liquidity import closed
from .test_open_margin import mark
from .test_run_journal import JournalCase


class ConsumedLiquidityJournal(JournalCase):
    def test_reopen_redelivery_and_abrupt_exits(self):
        cfg = replace(BASE, quote_age_ms=61000)
        with ThreadPoolExecutor(max_workers=2) as pool:
            for short, side, _, stop in SIDES:
                root = Path(self.enterContext(TemporaryDirectory()))
                calls = [*closed(short, side), ("advance", 120005),
                         signal(not short, 120010, M, "miss", 100000),
                         mark(120220, 100000, "check"), ("advance", 120220),
                         *next_entry(short, 3*M), trade(180300, stop),
                         quote(180500, 100000, side, event=120005, name="same"), ("advance", 180500),
                         quote(180501, 100000, side, ".0600", 120006, "new"), mark(180502, 100000, "end")]
                plain, states, images = reversal.ReversalJournal.prefixes(self, root, cfg, calls)
                self.assertEqual(fields(plain, "MISSED", "signal_id", "reason", "quote_id"),
                                 [("miss", "OLD_QUOTE", "used")])
                self.assertEqual(fields(plain, "TRIGGER", "reason", "order_id", "eligible_at"),
                                 [("STRATEGY", "r:1:exit", 119200), ("STOP", "r:3:exit", 180500)])
                self.assertEqual(fields(plain, "FILL", "posted_at", "quote_id"), [
                    (220, "q"), (120005, "used"), (180220, "q180000"), (180501, "new")])
                self.assertEqual((plain.cash, plain.position, plain.protection, plain.pending_exit,
                                  plain.status), (10000, 0, None, None, "HEALTHY"))
                jobs = {(n, b): pool.submit(consecutive.ConsecutiveJournal.crash, self, root, calls,
                                             states, n, image, b)
                        for n, image in images.items() for b in BOUNDARIES}
                for (n, boundary), job in jobs.items():
                    with self.subTest(short=short, seq=n, boundary=boundary):
                        job.result()
