"""Replay every prefix and interrupt the two reductions and the intervening payment."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory

from . import test_consecutive_journal as consecutive
from . import test_reversal_journal as reversal
from .pretrade_crash_child import BOUNDARIES
from .test_consecutive import fields
from .test_open_margin import OPTIONS, mark, opening, payment
from .test_partial_exit import SIDES, part, stop_exit
from .test_run_journal import JournalCase


class PartialExitJournal(JournalCase):
    def test_reopen_redeliver_and_interrupt_each_boundary(self):
        cfg = replace(OPTIONS, partial_exits=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            for short, _, _, price in SIDES:
                root = Path(self.enterContext(TemporaryDirectory()))
                calls = [*opening(short), *stop_exit(short), ("advance", 500),
                         mark(600, 100000), payment(600, -10, effective=450), ("advance", 600),
                         part(short, 700, ".08", price), ("advance", 700)]
                r, states, images = reversal.ReversalJournal.prefixes(self, root, cfg, calls)
                self.assertEqual(fields(r, "FILL", "event_id", "quantity")[1:],
                                 [("r:exit:1", D(".04")), ("r:exit:2", D(".06"))])
                self.assertEqual(fields(r, "MARGIN", "confirmed_funding", "buffer"), [(-6, 5964)])
                self.assertEqual((r.cash, r.position, r.status), (9784, 0, "HEALTHY"))
                jobs = {(n, b): pool.submit(consecutive.ConsecutiveJournal.crash, self, root, calls,
                                             states, n, image, b)
                        for n, image in images.items() for b in BOUNDARIES}
                for (n, boundary), job in jobs.items():
                    with self.subTest(short=short, seq=n, boundary=boundary):
                        job.result()
