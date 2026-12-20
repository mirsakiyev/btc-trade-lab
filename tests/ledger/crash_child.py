"""Abrupt-exit helper invoked as a script by test_crash."""

import os
import sys
from pathlib import Path


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from btclab.ledger import Fill, Funding, Journal

    path, marker, kind, target = sys.argv[1:]
    codes = {"before_write": 71, "before_commit": 72, "after_commit": 73}
    events = {
        "fill": Fill("target", "sell", "0.0100", 59450, "0.0005", "taker", "reduce"),
        "funding": Funding("target", "-0.0700"),
    }

    def crash(boundary):
        if boundary == target:
            Path(marker).write_text(f"{kind} {boundary}", encoding="ascii")
            os._exit(codes[boundary])

    with Journal.open(path, _test_hook=crash) as journal:
        if kind == "spill":
            # Force dirty pages out of SQLite's cache before the commit call.
            journal._db.execute("PRAGMA cache_size=2")
            journal._db.execute("PRAGMA cache_spill=ON")
            events[kind] = Funding("s" * (256 * 1024), "-0.0700")
        journal.apply(events[kind])
    raise AssertionError("requested crash boundary was never reached")


if __name__ == "__main__":
    main()
