"""Replay the approval and inspect committed rows before any redelivery."""

import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from btclab.ledger import JournalError
from btclab.research import ConflictError, Levels, PreTrade, ResearchRun, RunJournal, journal
from .fixtures import rows, signal, snapshot
from .pretrade_crash_child import BOUNDARIES, CONFIG, MARK, stream
from .run_crash_child import send
from .test_run_crash import disk
from .test_run_journal import stored, visible


class PreTradeJournal(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "run.sqlite"

    def test_scale_isolation_and_mark_retries(self):
        cfg = replace(CONFIG, pretrade=PreTrade("swing", "2.500", ".00500"))
        mark = replace(MARK, price="100000.0000")
        with RunJournal.create(self.path, "r", cfg, 10000) as j:
            j.process(1, mark)
            for obj in (cfg.pretrade, j.config.pretrade):
                object.__setattr__(obj, "risk_percent", D(1))
            for obj in (mark, j.last_operation.value):
                object.__setattr__(obj, "price", D(96000))
            self.assertEqual(str(j.config.pretrade.risk_percent), "2.500")
            self.assertEqual(str(j.last_operation.value.price), "100000.0000")
        meta, operations, events, _ = disk(self.path)
        self.assertIn('"pretrade":{"maintenance_rate":"0.00500","preset":"swing",'
                      '"risk_percent":"2.500","type":"PreTrade"}', meta[0][6])
        self.assertIn('"price":"100000.0000","source_id":"mark","type":"Mark"', operations[0][2])
        self.assertEqual(events, [])
        with RunJournal.open(self.path) as j:
            self.assertEqual(str(j.last_operation.value.price), "100000.0000")
            self.assertEqual(str(j.config.pretrade.risk_percent), "2.500")
            self.assertEqual(str(j.config.pretrade.maintenance_rate), "0.00500")
            again = replace(MARK, available_at=900)
            self.assertEqual(j.process(1, again), "duplicate")
            with self.assertRaises(ConflictError):
                j.process(1, replace(again, price=100001))
            j.resume(1)
            self.assertEqual(j.process(2, again), "duplicate")
            j.process(3, signal(price=100000))
            self.assertEqual(j.trace[-1].data["quantity"], D(".0625"))
            self.assertEqual(str(j.trace[-1].data["mark"]), "100000.0000")

    def test_edited_mark_or_option_refused(self):
        with RunJournal.create(self.path, "r", CONFIG, 10000) as j:
            j.process(1, MARK)
            j.process(2, signal(price=100000))
        original = self.path.read_bytes()
        for change in (
            "UPDATE metadata SET config=replace(config,'day','swing')",
            "UPDATE operations SET value=replace(value,'100000','100001') WHERE seq=1",
        ):
            with self.subTest(change=change):
                self.path.write_bytes(original)
                with closing(sqlite3.connect(self.path)) as db:
                    db.executescript(change)
                changed = self.path.read_bytes()
                self.assertNotEqual(changed, original)
                with self.assertRaisesRegex(JournalError, "checkpoint"):
                    RunJournal.open(self.path)
                self.assertEqual(self.path.read_bytes(), changed)

    def test_failed_checks_leave_sequence_free(self):
        config, calls = stream(True)
        with RunJournal.create(self.path, "r", config, 10000) as j:
            for seq, value in enumerate(calls[:6], 1):
                if seq in (2, 6):
                    before = visible(j), stored(j._db)
                    problem = RuntimeError("validation error")
                    with patch("btclab.research.run.validate_entry", side_effect=problem):
                        with self.assertRaises(RuntimeError) as caught:
                            send(j, seq, value)
                    self.assertIs(caught.exception, problem)
                    self.assertEqual((visible(j), stored(j._db)), before)
                self.assertEqual(send(j, seq, value), "accepted")
        with RunJournal.open(self.path) as j:
            self.assertEqual((j.sequence, j.position, j.protection, len(j.account.events)),
                             (6, D("-.05"), Levels(105000, 94000), 1))

    def test_digest_includes_approval_before_creation(self):
        stage = ResearchRun._stage

        def changed(run, call, value):
            state, result = stage(run, call, value)
            if state.approval:
                state.approval = replace(state.approval, risk_budget=D(251))
            return state, result

        with RunJournal.create(self.path, "r", CONFIG, 10000) as j:
            j.process(1, MARK)
            j.process(2, signal(price=100000))
        with patch.object(ResearchRun, "_stage", changed):
            with self.assertRaisesRegex(JournalError, "checkpoint"):
                RunJournal.open(self.path)

    def test_fingerprint_covers_each_validator_source(self):
        files = [self.root / name for name in ("pretrade.py", "sizing.py", "margin.py")]
        for path in files:
            path.write_bytes(b"original\n")
        with patch.object(journal, "__file__", str(self.root / "research" / "journal.py")):
            version = journal._fingerprint()
            for path in files:
                with self.subTest(name=path.name):
                    path.write_bytes(b"changed\n")
                    self.assertNotEqual(journal._fingerprint(), version)
                    path.write_bytes(b"original\r\n")
                    self.assertEqual(journal._fingerprint(), version)

    def controls(self, side):
        short = side == "short"
        config, calls = stream(short)
        plain = ResearchRun("r", config, 10000)
        path = self.root / side
        with RunJournal.create(path, "r", config, 10000):
            pass
        states, tables, images = [], [], []
        with RunJournal.create(self.root / (side + "-control"), "r", config, 10000) as control:
            for n in range(len(calls)+1):
                if n:
                    value = calls[n-1]
                    if isinstance(value, tuple):
                        getattr(plain, value[0])(value[1])
                    else:
                        self.assertEqual(plain.process(value), "accepted")
                    self.assertEqual(send(control, n, value), "accepted")
                self.assertEqual(snapshot(control), snapshot(plain))
                self.assertEqual(control.account.average_entry, plain.account.average_entry)
                self.assertEqual(repr(snapshot(control)), repr(snapshot(plain)))
                states.append(visible(control))
                tables.append(stored(control._db))
                images.append(path.read_bytes())
                self.assertEqual(disk(path), tables[n])
                with RunJournal.open(path) as j:
                    self.assertTrue(j.paused)
                    self.assertEqual(visible(j), states[n])
                    if n:
                        self.assertEqual(send(j, n, calls[n-1]), "duplicate")
                    self.assertEqual(repr(visible(j)), repr(states[n]))
                    self.assertEqual(stored(j._db), tables[n])
                    j.resume(n)
                    if n < len(calls):
                        self.assertEqual(send(j, n+1, calls[n]), "accepted")
                if n == 6:
                    self.assertEqual(control.position, D("-.05" if short else ".0625"))
                    self.assertEqual(control.protection,
                                     Levels(105000, 94000) if short else Levels(96000))
                    self.assertEqual(len(control.account.events), 1)
                    self.assertEqual([t.data["stop_source"] for t in rows(control, "PRETRADE")],
                                     ["derived", "derived"] if short else ["strategy", "strategy"])
            self.assertEqual((control.cash, control.position, control.protection),
                             (D("9749.75"), 0, None))
            self.assertEqual(len(control.account.events), 3)
        return calls, states, tables, images

    def exercise(self, side, seq, boundary, control):
        calls, states, tables, images = control
        path = self.root / f"{side}-{seq}-{boundary}.sqlite"
        path.write_bytes(images[seq-1])
        child = subprocess.run(
            [sys.executable, "-B", "-m", "tests.research.pretrade_crash_child",
             str(path), side, str(seq), boundary],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(child.returncode, BOUNDARIES[boundary], child.stderr)
        self.assertEqual(child.stdout.strip(), f"{side} {seq} {boundary}")
        committed = boundary == "after_commit"
        prefix = seq if committed else seq-1
        # A separate SQLite reader could roll back the interrupted write first.
        with RunJournal.open(path) as j:
            self.assertTrue(j.paused)
            self.assertEqual(stored(j._db), tables[prefix])
            self.assertEqual(visible(j), states[prefix])
            j.resume(prefix)
            self.assertEqual(send(j, seq, calls[seq-1]), "duplicate" if committed else "accepted")
            self.assertEqual(visible(j), states[seq])
            self.assertEqual(stored(j._db), tables[seq])
            for n in range(seq+1, len(calls)+1):
                self.assertEqual(send(j, n, calls[n-1]), "accepted")
                self.assertEqual(visible(j), states[n])
        self.assertEqual(disk(path), tables[-1])

    def test_restart_and_redelivery_after_every_call_and_abrupt_exit(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            for side in ("long", "short"):
                control = self.controls(side)
                jobs = {(n, b): pool.submit(self.exercise, side, n, b, control)
                        for n in range(2, 7) for b in BOUNDARIES}
                for (seq, boundary), job in jobs.items():
                    with self.subTest(side=side, seq=seq, boundary=boundary):
                        job.result()
