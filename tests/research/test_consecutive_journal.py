"""Reopen each prefix and crash between trades and at the second close."""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory

from btclab.research import ResearchRun, RunJournal
from .fixtures import M, quote, snapshot, trade
from .pretrade_crash_child import BOUNDARIES
from .run_crash_child import send
from .test_consecutive import FEES, SIDES, fields, next_entry, win
from .test_open_margin import payment
from .test_run_journal import JournalCase, stored, visible


class ConsecutiveJournal(JournalCase):
    def prefixes(self, root, calls):
        path = root / "retry"
        plain = ResearchRun("r", FEES, 10000)
        states, images = [], {}
        with RunJournal.create(path, "r", FEES, 10000):
            pass
        with RunJournal.create(root / "control", "r", FEES, 10000) as control:
            for n in range(len(calls)+1):
                if n:
                    value = calls[n-1]
                    if isinstance(value, tuple):
                        getattr(plain, value[0])(value[1])
                    else:
                        self.assertEqual(plain.process(value), "accepted")
                    self.assertEqual(send(control, n, value), "accepted")
                self.assertEqual(repr(snapshot(control)), repr(snapshot(plain)))
                states.append((visible(control), stored(control._db)))
                if n < len(calls) and calls[n] in (("advance", 501), ("advance", 60500)):
                    images[n+1] = path.read_bytes()
                with RunJournal.open(path) as j:
                    self.assertTrue(j.paused)
                    self.assertEqual((visible(j), stored(j._db)), states[n])
                    if n:
                        self.unchanged(j, lambda: send(j, n, calls[n-1]))
                    j.resume(n)
                    if n < len(calls):
                        self.assertEqual(send(j, n+1, calls[n]), "accepted")
        self.assertEqual(len(images), 2)
        return plain, states, images

    def crash(self, root, calls, states, seq, image, boundary):
        path = root / f"{seq}-{boundary}"
        path.write_bytes(image)
        child = subprocess.run(
            [sys.executable, "-B", "-m", "tests.research.consecutive_crash_child",
             str(path), str(seq), boundary], capture_output=True, text=True, timeout=30)
        self.assertEqual(child.returncode, BOUNDARIES[boundary], child.stderr)
        self.assertEqual(child.stdout.strip(), f"{seq} {boundary}")
        prefix = seq if boundary == "after_commit" else seq-1
        with RunJournal.open(path) as j:
            self.assertTrue(j.paused)
            self.assertEqual((visible(j), stored(j._db)), states[prefix])
            j.resume(prefix)
            for n in range(seq, len(calls)+1):
                self.assertEqual(send(j, n, calls[n-1]), "duplicate" if n == prefix else "accepted")
                self.assertEqual((visible(j), stored(j._db)), states[n])
        with RunJournal.open(path) as j:
            self.assertEqual((visible(j), stored(j._db)), states[-1])

    def test_all_prefixes_and_abrupt_exits(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            for short, side, price, stop in SIDES:
                root = Path(self.enterContext(TemporaryDirectory()))
                first = win(short, side, price)
                skip = replace(first[1], source_id="skip", available_at=501)
                calls = [*first, ("advance", 500), skip, payment(501, -1, effective=400), ("advance", 501),
                         *next_entry(short), ("advance", 60220), trade(60300, stop),
                         payment(60300, -2, "late", 450), quote(60500, stop, side, name="loss"),
                         ("advance", 60500), *next_entry(short, 2*M), ("conclude", 120220)]
                plain, states, images = self.prefixes(root, calls)
                self.assertEqual(fields(plain, "IGNORED", "reason"), [("OLD_CANDLE",)])
                self.assertEqual(fields(plain, "TRIGGER", "reason"), [("STRATEGY",), ("STOP",)])
                self.assertEqual(fields(plain, "FUNDING", "attempt_id"), [("r:1",), ("r:1",)])
                self.assertEqual((plain.cash, plain.position, plain.status),
                                 (D("9797.37634" if short else "9797.16385"),
                                  D("-.0480" if short else ".0480"), "HEALTHY"))
                jobs = {(n, b): pool.submit(self.crash, root, calls, states, n, image, b)
                        for n, image in images.items() for b in BOUNDARIES}
                for (n, boundary), job in jobs.items():
                    with self.subTest(short=short, seq=n, boundary=boundary):
                        job.result()
