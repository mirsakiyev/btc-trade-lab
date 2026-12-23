"""Observe committed prefixes before recovery, then redeliver and finish each stream."""

import sqlite3
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

from btclab.ledger import Funding, Journal, JournalError
from btclab.research import ConflictError, ContinuityError, ResearchRun, RunJournal
from tests.research.fixtures import M, ReplayCase, rows, snapshot, trade
from tests.research.run_crash_child import send, stream
from tests.research.test_run_journal import JournalCase, stored, visible


# Shared prefixes only need crashing once. Every stream also restarts after every call.
TARGETS = {
    "r1-long": range(1, 11), "r1-short": range(1, 11),
    "withdraw-long": range(9, 14), "withdraw-short": range(9, 14),
    "estimate": range(4, 11), "contradicted": (8, 9, 10),
    "frozen": range(4, 13), "reserved": (2, 6), "conclude": (5,),
}
BOUNDARIES = {"before_write": 71, "before_commit": 72, "after_commit": 73}


def disk(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        return stored(db)


def result(name, seq):
    return "duplicate" if name == "reserved" and seq in (2, 6) else "accepted"


def crash(path, name, seq, boundary):
    marker = path.with_name("reached")
    child = subprocess.run(
        [sys.executable, "-B", "-m", "tests.research.run_crash_child",
         str(path), str(marker), name, str(seq), boundary],
        capture_output=True, text=True, timeout=30,
    )
    if child.returncode != BOUNDARIES[boundary]:
        raise AssertionError(f"{name} {seq} {boundary}: {child.returncode} {child.stderr}")
    if marker.read_text(encoding="ascii") != f"{name} {seq} {boundary}":
        raise AssertionError("wrong boundary marker")


class RunCrashTests(JournalCase, ReplayCase):
    def check_prefix(self, j, name, n):
        self.assertEqual(j.sequence, n)
        if name.startswith(("r1", "withdraw")):
            short = name.endswith("short")
            withdrawn = name.startswith("withdraw")
            end = 13 if withdrawn else 10
            if n >= 2:
                created, = rows(j, "CREATED")
                self.assertEqual((created.time, created.data["eligible_at"], created.data["expires_at"]),
                                 (20, 220, 510))
            if n < 4:
                self.assertEqual((j.position, j.protection, j.account.events, j.cash), (0, None, (), 10000))
            elif n < end:
                self.assertEqual((j.position, j.protection.stop, j.account.fees, len(rows(j, "FILL"))),
                                 (D("-.01" if short else ".01"), 60500 if short else 59500, D(".30"), 1))
                self.assertEqual(j.cash, D("9999.70" if n < 6 else "9999.76" if short else "9999.64"))
                if n >= 6:
                    self.check_pending(j)
            else:
                self.check_exit(j, short, "STOP", 60550 if short else 59450,
                                ".60275" if short else ".59725", "9993.95725" if short else "9993.84275",
                                qty=".01", entry_fee=".30", minute=None, at=550 if withdrawn else 500)
                self.assertEqual(j.account.funding, D(".06" if short else "-.06"))
                self.assertEqual(j.account.gross_realized_pnl, D("-5.50"))
                self.assertEqual(rows(j, "FILL")[-1].data["quote_id"], "later" if withdrawn else "exit")
                self.assertEqual(len(j.account.events), 3)
        elif name in ("estimate", "contradicted") and n >= 4:
            self.assertEqual(len(rows(j, "GAP_START")), 1)
            self.assertEqual(len(rows(j, "GAP_END")), int(n >= 7))
            if n < 10:
                self.check_open(j, "RECOVERING")
                self.assertEqual(j.account.funding, 0)
                self.assertFalse(rows(j, "TRIGGER"))
            elif name == "estimate":
                self.check_exit(j, False, "STOP", "97.90", ".009895", "10000.810105",
                                minute=2*M, at=3*M)
                self.assertEqual(j.account.events[1:4], (Funding("r:funding:a", 1),
                                                        Funding("r:funding:b", "-.02"),
                                                        Funding("r:funding:c", ".05")))
                self.assertEqual((len(j.account.events), j.account.funding), (5, D("1.03")))
            else:
                self.check_open(j, "UNRESOLVED")
                self.assertEqual(j.account.funding, 0)
                self.assertEqual([t.data["reason"] for t in rows(j, "UNRESOLVED")], ["TRADE_OUTSIDE_BAR"])
        elif name == "frozen" and n >= 5:
            self.check_pending(j)
            self.check_open(j, "UNRESOLVED", cash="9999.975" if n >= 10 else "9999.995")
            self.assertEqual(j.account.events[1:], (Funding("r:funding:confirmed", "-.02"),) if n >= 10 else ())
            if n >= 11:
                self.assertGreater(j.clock, M)
                self.assertEqual(len(rows(j, "FUNDING")), 1)
                self.assertEqual(j.account.funding, D("-.02"))
        elif name == "reserved" and n >= 2:
            self.assertEqual(len(rows(j, "GAP_START")), 1)
            self.assertEqual(j.clock, M if n == 2 else 2*M if n <= 6 else 3*M)
            self.assertEqual(j.cash, 10000)
        elif name == "conclude" and n >= 5:
            self.check_open(j, "UNRESOLVED")
            self.assertEqual([t.data["reason"] for t in rows(j, "UNRESOLVED")], ["UNREPAIRED"])
        elif name == "spill" and n >= 3:
            self.check_open(j, cash="9999.975" if n == 5 else "9999.995")
            self.assertEqual(j.account.funding, D("-.02") if n == 5 else 0)

    def check_pending(self, j):
        self.assertEqual((j.pending_exit.time, dict(j.pending_exit.data)), (300, {
            "reason": "STOP", "trade_id": "trade", "order_id": "r:exit",
            "event_time": 300, "eligible_at": 500,
        }))
        self.assertEqual(len(rows(j, "TRIGGER")), 1)

    def controls(self, root, name):
        cfg, calls = stream(name)
        path = root / "restart"
        states, tables, images = [], [], []
        plain = ResearchRun("r", cfg, 10000)
        with RunJournal.create(root / "control", "r", cfg, 10000) as control:
            with RunJournal.create(path, "r", cfg, 10000) as first:
                self.assertEqual(visible(first), visible(control))
            for n in range(len(calls) + 1):
                if n:
                    value = calls[n-1]
                    if isinstance(value, tuple):
                        getattr(plain, value[0])(value[1])
                    else:
                        self.assertEqual(plain.process(value), result(name, n))
                    self.assertEqual(send(control, n, value), result(name, n))
                self.assertEqual(snapshot(control), snapshot(plain))
                self.check_prefix(control, name, n)
                states.append(visible(control))
                tables.append(stored(control._db))
                images.append(path.read_bytes())
                self.assertEqual(disk(path), tables[n])
                with RunJournal.open(path) as j:
                    self.assertEqual(visible(j), states[n])
                    self.assertTrue(j.paused)
                    if n:
                        self.unchanged(j, lambda: send(j, n, calls[n-1]))
                    j.resume(n)
                    if n < len(calls):
                        self.assertEqual(send(j, n+1, calls[n]), result(name, n+1))
        if name == "estimate":
            with RunJournal.open(path) as j, Journal.create(root / "ledger", 10000) as ledger:
                for event in j.account.events:
                    self.assertEqual(ledger.apply(event), "accepted")
            with Journal.open(root / "ledger") as ledger:
                self.assertEqual(ledger.checkpoint[2:], tuple(map(D, ("10000.810105", "0", ".009895",
                                                                      "1.03", "-.21"))))
        return calls, states, tables, images

    def exercise(self, control, name, seq, boundary):
        calls, states, tables, images = control
        committed = boundary == "after_commit"
        prefix = seq if committed else seq-1
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "crash.sqlite"
            path.write_bytes(images[seq-1])
            crash(path, name, seq, boundary)
            raw = disk(path)
            self.assertEqual(raw, tables[prefix])
            _, operations, events, checkpoints = raw
            self.assertEqual([op[0] for op in operations], list(range(1, prefix+1)))
            self.assertEqual(checkpoints[0][1], prefix)
            if name == "estimate" and seq == 10:
                self.assertEqual([e[-1] for e in events], [3, 10, 10, 10, 10] if committed else [3])
                self.assertEqual(checkpoints[0][5], "10000.81010500" if committed else "9999.99500000")
            if name.startswith(("r1", "withdraw")) and 6 <= prefix <= 9:
                self.assertEqual(checkpoints[0][-3:-1], ("STOP", 500))
            with RunJournal.open(path) as j:
                self.assertEqual(visible(j), states[prefix])
                self.check_prefix(j, name, prefix)
                self.unchanged(j, lambda: send(j, seq, calls[seq-1]), None if committed else ContinuityError)
                j.resume(prefix)
                self.assertEqual(send(j, seq, calls[seq-1]), "duplicate" if committed else result(name, seq))
                self.assertEqual(visible(j), states[seq])
                if name == "reserved":
                    key = "repeat" if seq == 2 else "again"
                    self.unchanged(j, lambda: j.process(seq+1, trade(3*M, 99, name=key)), ConflictError)
                for n in range(seq+1, len(calls)+1):
                    self.assertEqual(send(j, n, calls[n-1]), result(name, n))
                    self.assertEqual(visible(j), states[n])
                self.check_prefix(j, name, len(calls))
            self.assertEqual(disk(path), tables[-1])

    def test_abrupt_exits_and_every_call_restart(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            for name, targets in TARGETS.items():
                with tempfile.TemporaryDirectory() as directory:
                    control = self.controls(Path(directory), name)
                    jobs = {(n, b): pool.submit(self.exercise, control, name, n, b)
                            for n in targets for b in BOUNDARIES}
                    for (n, b), job in jobs.items():
                        with self.subTest(stream=name, seq=n, boundary=b):
                            job.result()

    def test_hot_rollback_version_refusal_then_normal_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hot"
            rollback = Path(str(path) + "-journal")
            control = self.controls(path.parent, "spill")
            calls, states, tables, images = control
            for boundary in BOUNDARIES:
                self.exercise(control, "spill", 4, boundary)
                if boundary != "before_commit":
                    self.exercise(control, "spill", 5, boundary)
            clean = images[4]
            path.write_bytes(clean)
            crash(path, "spill", 5, "before_commit")
            dirty, log = path.read_bytes(), rollback.read_bytes()
            self.assertGreater(len(log), 512)
            self.assertEqual(log[:8], bytes.fromhex("d9d505f920a163d7"))
            self.assertGreater(len(dirty), len(clean))
            self.assertTrue(dirty[:len(clean)] != clean, "no original page was changed")
            # Inspect a copy with plain SQLite. Only RunJournal may recover the original.
            probe = path.with_name("probe")
            probe.write_bytes(dirty)
            Path(str(probe) + "-journal").write_bytes(log)
            self.assertEqual(disk(probe), tables[4])
            # Deny the version read on an otherwise recoverable run. No
            # writable connection may even be attempted after the failed read.
            connect = sqlite3.connect
            attempts = []

            def deny_metadata(database, **kwargs):
                attempts.append(database)
                db = connect(database, **kwargs)
                if "immutable=1" in database:
                    db.set_authorizer(lambda action, table, *_: sqlite3.SQLITE_DENY
                                      if action == sqlite3.SQLITE_READ and table == "metadata"
                                      else sqlite3.SQLITE_OK)
                return db

            with patch("sqlite3.connect", deny_metadata), self.assertRaises(JournalError):
                with RunJournal.open(path):
                    self.fail("opened without a readable version probe")
            self.assertEqual(attempts, [path.as_uri() + "?mode=ro&immutable=1"])
            self.assertEqual((path.read_bytes(), rollback.read_bytes()), (dirty, log))
            for setting in ("_ENGINE_VERSION", "_VERSION"):
                with patch("btclab.research.journal." + setting, "other"):
                    with self.assertRaisesRegex(JournalError, "version"):
                        with RunJournal.open(path):
                            self.fail("opened an incompatible journal")
                self.assertEqual((path.read_bytes(), rollback.read_bytes()), (dirty, log))
            with RunJournal.open(path) as j:
                self.assertEqual(visible(j), states[4])
                self.check_open(j)
                self.assertEqual(path.read_bytes(), clean)
                self.assertEqual(stored(j._db), tables[4])
                j.resume(4)
                self.assertEqual(send(j, 5, calls[4]), "accepted")
                self.assertEqual((j.cash, j.account.funding), (D("9999.975"), D("-.02")))
                self.assertEqual(stored(j._db), tables[5])
                self.assertEqual(visible(j), states[5])
            with RunJournal.open(path) as j:
                self.assertEqual(visible(j), states[5])

    def test_foreign_hot_rollback_is_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "unrelated.sqlite"
            rollback = Path(str(path) + "-journal")
            with closing(sqlite3.connect(path)) as db:
                db.executescript("""CREATE TABLE other(value TEXT);
                                    CREATE TABLE payload(data BLOB);
                                    INSERT INTO other VALUES ('original');""")
            clean = path.read_bytes()
            crash(path, "foreign", 1, "before_commit")
            dirty, log = path.read_bytes(), rollback.read_bytes()
            self.assertGreater(len(log), 512)
            self.assertEqual(log[:8], bytes.fromhex("d9d505f920a163d7"))
            self.assertGreater(len(dirty), len(clean))
            self.assertNotEqual(dirty[:len(clean)], clean, "no original page changed")
            with self.assertRaises(JournalError):
                with RunJournal.open(path):
                    self.fail("opened an unrelated SQLite file")
            self.assertEqual((path.read_bytes(), rollback.read_bytes()), (dirty, log))
            # Only its own SQLite reader may roll it back.
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT * FROM other").fetchall(), [("original",)])
                self.assertEqual(db.execute("SELECT count(*) FROM payload").fetchone(), (0,))
            self.assertEqual(path.read_bytes(), clean)
