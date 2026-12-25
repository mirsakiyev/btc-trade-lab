"""Reopen each prefix and interrupt the close, a late payment and the opposite entry."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory

from btclab.research import ResearchRun, RunJournal
from . import test_consecutive_journal as consecutive
from .fixtures import M, quote, snapshot
from .pretrade_crash_child import BOUNDARIES
from .run_crash_child import send
from .test_consecutive import SIDES, fields
from .test_open_margin import mark, opening, payment
from .test_reversal import config, reversal
from .test_run_journal import JournalCase, stored, visible


class ReversalJournal(JournalCase):
    def prefixes(self, root, cfg, calls):
        path = root / "retry"
        plain = ResearchRun("r", cfg, 10000)
        states, images = [], {}
        with RunJournal.create(path, "r", cfg, 10000):
            pass
        with RunJournal.create(root / "control", "r", cfg, 10000) as control:
            states.append((visible(control), stored(control._db)))
            for n, value in enumerate(calls, 1):
                if isinstance(value, tuple):
                    self.assertEqual(value, ("advance", plain.clock))
                    images[n] = path.read_bytes()
                    plain.advance(value[1])
                else:
                    self.assertEqual(plain.process(value), "accepted")
                self.assertEqual(send(control, n, value), "accepted")
                self.assertEqual(repr(snapshot(control)), repr(snapshot(plain)))
                states.append((visible(control), stored(control._db)))
                with RunJournal.open(path) as j:
                    self.assertTrue(j.paused)
                    self.assertEqual((visible(j), stored(j._db)), states[n-1])
                    if n > 1:
                        self.unchanged(j, lambda: send(j, n-1, calls[n-2]))
                    j.resume(n-1)
                    self.assertEqual(send(j, n, value), "accepted")
                    self.assertEqual((visible(j), stored(j._db)), states[n])
        with RunJournal.open(path) as j:
            self.assertEqual((visible(j), stored(j._db)), states[-1])
            self.unchanged(j, lambda: send(j, len(calls), calls[-1]))
        self.assertEqual(len(images), 3)
        return plain, states, images

    def test_reopen_redelivery_and_abrupt_exits(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            for short, side, price, _ in SIDES:
                root = Path(self.enterContext(TemporaryDirectory()))
                s = reversal(short)
                skip = replace(s, source_id="skip", available_at=60100)
                calls = [*opening(short), payment(400, -1), s, skip, mark(60210, price),
                         quote(60210, price, side, name="exit"), ("advance", 60210),
                         payment(60300, -2, "late", M), ("advance", 60300),
                         quote(60420, price, side, name="next"), ("advance", 60420)]
                plain, states, images = self.prefixes(root, config(short, taker_fee_rate=".0005"), calls)
                self.assertEqual(fields(plain, "IGNORED", "signal_id", "reason"), [("skip", "EXIT_PENDING")])
                self.assertEqual(fields(plain, "TRIGGER", "reversal_id"), [("turn",)])
                self.assertEqual(fields(plain, "FUNDING", "attempt_id"), [("r:1",), ("r:1",)])
                self.assertEqual((plain.cash, plain.position, plain.status),
                                 (D("10048.38392" if short else "10048.38108"),
                                  D(".0493" if short else "-.0492"), "HEALTHY"))
                jobs = {(n, b): pool.submit(consecutive.ConsecutiveJournal.crash, self, root, calls,
                                             states, n, image, b)
                        for n, image in images.items() for b in BOUNDARIES}
                for (n, boundary), job in jobs.items():
                    with self.subTest(short=short, seq=n, boundary=boundary):
                        job.result()
