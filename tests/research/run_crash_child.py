"""Shared synthetic streams and the abrupt-exit writer for test_run_crash."""

import os
import sqlite3
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from btclab.research import Backfill, GapEnd, GapStart, Levels, RunJournal, Settlement
from tests.research.fixtures import BASE, C, M, STOP, bar, quote, signal, trade


def stream(name):
    if name.startswith(("r1", "withdraw")):
        short = name.endswith("short")
        side = "ask" if short else "bid"
        price = 60550 if short else 59450
        config = replace(BASE, quantity=".01", long=Levels(59500, 61000), short=Levels(60500, 59000))
        calls = [
            signal(short, price=60000), ("advance", 20),
            quote(price=60000, side="bid" if short else "ask"), ("advance", 220),
            Settlement("pay", C, 230, 230, ".06" if short else "-.06"),
            trade(300, 60500 if short else 59500), ("advance", 400),
            trade(450, 59000 if short else 61000, name="reversal"),
            quote(500, price, side, name="exit"),
        ]
        if name.startswith("withdraw"):
            calls += [quote(500, None, side, None, name="gone"), ("advance", 500),
                      quote(550, price, side, name="later"), ("advance", 550)]
        else:
            calls += [("advance", 500)]
        return config, calls + [("advance", 600)]

    entry = [signal(), quote(), ("advance", 220)]
    gap = GapStart("lost", C, M)
    if name in ("estimate", "contradicted"):
        last = (Settlement("c", C, M+4, 3*M, ".05") if name == "estimate"
                else trade(3*M, 107, event=M+1))
        return BASE, entry + [
            gap, Settlement("b", C, M+2, M+2, "-.02"), Settlement("a", C, M+1, M+3, 1),
            GapEnd("back", C, 3*M), Backfill("batch", C, 3*M, (bar(2*M, STOP, "stop"), bar())),
            last, ("advance", 3*M), ("advance", 3*M+1),
        ]
    if name == "frozen":
        return BASE, entry + [
            trade(300, 98), GapStart("lost", C, 400), GapEnd("back", C, M),
            Backfill("quiet", C, M, (bar(0),)), quote(M, 99, "bid", name="fresh"),
            Settlement("confirmed", C, 499, M+1, "-.02"), ("advance", M+1),
            quote(M+2, 101, "bid", name="after-repair"), ("advance", M+2), ("advance", M+3),
        ]
    if name == "reserved":
        return BASE, [
            gap, replace(gap, source_id="repeat"), GapEnd("back", C, 2*M),
            Backfill("batch", C, 2*M, (bar(),)), ("advance", 2*M),
            Backfill("again", C, 3*M, (bar(), bar(2*M, name="extra"))),
            trade(3*M, 100, name="extra"), ("advance", 3*M),
        ]
    if name == "conclude":
        return BASE, entry + [gap, ("conclude", 2*M), ("advance", 2*M+1)]
    if name == "spill":
        return BASE, entry + [Settlement("s" * (256 * 1024), C, 230, 230, "-.02"), ("advance", 230)]
    raise ValueError(name)


def send(journal, seq, value):
    if isinstance(value, tuple):
        call, at = value
        return getattr(journal, call)(seq, at)
    return journal.process(seq, value)


def main():
    path, marker, name, number, target = sys.argv[1:]
    codes = {"before_write": 71, "before_commit": 72, "after_commit": 73}

    def crash(boundary):
        if boundary == target:
            Path(marker).write_text(f"{name} {number} {boundary}", encoding="ascii")
            os._exit(codes[boundary])

    if name == "foreign":
        with closing(sqlite3.connect(path, isolation_level=None)) as db:
            db.execute("PRAGMA cache_size=2")
            db.execute("PRAGMA cache_spill=ON")
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE other SET value='uncommitted'")
            db.execute("INSERT INTO payload VALUES (zeroblob(262144))")
            crash("before_commit")
        raise AssertionError("foreign database did not crash")

    with RunJournal.open(path, _test_hook=crash) as journal:
        journal.resume(int(number) - 1)
        if name == "spill":
            journal._db.execute("PRAGMA cache_size=2")
            journal._db.execute("PRAGMA cache_spill=ON")
        send(journal, int(number), stream(name)[1][int(number) - 1])
    raise AssertionError("requested boundary was never reached")


if __name__ == "__main__":
    main()
