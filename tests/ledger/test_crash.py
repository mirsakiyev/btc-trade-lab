"""Inspect real on-disk state after abrupt child exits, before redelivery."""

import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from btclab.ledger import Fill, Funding, Journal


PRIOR = (
    Fill("entry", "buy", "0.0200", 60000, "0.0005", "maker", "open"),
    Fill("add", "buy", "0.0100", 60002, "0.0005", "maker", "open"),
    Funding("credit", "0.06"),
    Fill("partial", "sell", "0.0030", 59950, "0.0005", "taker", "reduce"),
)
TARGETS = {
    "fill": Fill("target", "sell", "0.0100", 59450, "0.0005", "taker", "reduce"),
    "funding": Funding("target", "-0.0700"),
    "spill": Funding("s" * (256 * 1024), "-0.0700"),
}
# Independent expectations in position, fees, funding, gross P&L, cash order.
EXPECTED = {
    "prior": ("0.0270", "0.989935", "0.06", "-0.152", "9998.918065"),
    "fill": ("0.0170", "1.287185", "0.06", "-5.65866667", "9993.11414833"),
    "funding": ("0.0270", "0.989935", "-0.01", "-0.152", "9998.848065"),
}


def inspect_disk(path):
    # SQLite may need to roll back a hot journal on the first read. mode=rw
    # allows that recovery but cannot create a missing file.
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        return (
            db.execute("SELECT * FROM events ORDER BY seq").fetchall(),
            db.execute("SELECT * FROM checkpoint").fetchall(),
        )


def state(journal):
    # Checkpoint includes position, fees, funding, realized P&L and cash.
    return journal.events, journal.checkpoint, journal.average_entry, journal.equity(60500)


class CrashTests(unittest.TestCase):
    def assert_balances(self, journal, phase):
        checkpoint = journal.checkpoint
        self.assertEqual(
            (checkpoint.position, checkpoint.fees, checkpoint.funding,
             checkpoint.gross_realized_pnl, checkpoint.cash),
            tuple(map(Decimal, EXPECTED[phase])),
        )

    def check_hot_recovery(self, path, prior_bytes, prior):
        # Until Journal.open, read only raw files. Even a SQLite SELECT can
        # perform recovery, which would bypass the code under test.
        rollback = Path(str(path) + "-journal")
        self.assertTrue(rollback.is_file())
        self.assertGreater(rollback.stat().st_size, 512)
        with rollback.open("rb") as stream:
            self.assertEqual(stream.read(8), bytes.fromhex("d9d505f920a163d7"))
        dirty = path.read_bytes()
        self.assertGreater(len(dirty), len(prior_bytes))
        self.assertNotEqual(dirty[:len(prior_bytes)], prior_bytes, "no original page changed")

        with Journal.open(path) as recovered:
            self.assertEqual(state(recovered), prior)
            self.assert_balances(recovered, "prior")
        self.assertEqual(path.read_bytes(), prior_bytes)

    def exercise(self, kind, boundary, code):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "crash.sqlite"
            control = root / "control.sqlite"
            marker = root / "reached"
            target = TARGETS[kind]
            phase = "funding" if kind == "spill" else kind
            committed = boundary == "after_commit"

            with Journal.create(control, 10000) as uninterrupted:
                for event in (*PRIOR, target):
                    self.assertEqual(uninterrupted.apply(event), "accepted")
                self.assert_balances(uninterrupted, phase)
                expected = state(uninterrupted)
            complete_disk = inspect_disk(control)

            with Journal.create(path, 10000) as journal:
                for event in PRIOR:
                    self.assertEqual(journal.apply(event), "accepted")
                self.assert_balances(journal, "prior")
                prior = state(journal)
            prior_disk = inspect_disk(path)
            prior_bytes = path.read_bytes()

            result = subprocess.run(
                [sys.executable, "-B", str(Path(__file__).with_name("crash_child.py")),
                 str(path), str(marker), kind, boundary],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertTrue(marker.is_file())
            self.assertEqual(marker.read_text(encoding="ascii"), f"{kind} {boundary}")

            if kind == "spill":
                self.check_hot_recovery(path, prior_bytes, prior)

            # Inspect the complete prefix and checkpoint independently of Journal.open.
            disk = inspect_disk(path)
            self.assertEqual(disk, complete_disk if committed else prior_disk)
            self.assertEqual(sum(row[1] == target.event_id for row in disk[0]), int(committed))

            with Journal.open(path) as recovered:
                self.assertEqual(state(recovered), expected if committed else prior)
                self.assert_balances(recovered, phase if committed else "prior")
                self.assertEqual(recovered.apply(target), "duplicate" if committed else "accepted")
                self.assertEqual(state(recovered), expected)
                self.assert_balances(recovered, phase)
            self.assertEqual(inspect_disk(path), complete_disk)

    def test_fill_before_write(self):
        self.exercise("fill", "before_write", 71)

    def test_funding_before_write(self):
        self.exercise("funding", "before_write", 71)

    def test_fill_before_commit(self):
        self.exercise("fill", "before_commit", 72)

    def test_funding_before_commit(self):
        self.exercise("funding", "before_commit", 72)

    def test_journal_open_recovers_spilled_pages_before_commit(self):
        self.exercise("spill", "before_commit", 72)

    def test_fill_after_commit(self):
        self.exercise("fill", "after_commit", 73)

    def test_funding_after_commit(self):
        self.exercise("funding", "after_commit", 73)
