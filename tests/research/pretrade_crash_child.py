"""Synthetic pre-trade streams and abrupt exits during one numbered call."""

import os
import sys
from dataclasses import replace

from btclab.research import Config, Levels, Mark, PreTrade, RunJournal, Settlement
from tests.research.fixtures import C, quote, signal, trade
from tests.research.run_crash_child import send


CONFIG = Config(C, ".10", ".0001", ".0001", ".01", 0, 0,
                long=Levels(96000), short=Levels(104000), pretrade=PreTrade("day", "2.5", ".005"))
MARK = Mark("mark", C, 5, 5, 100000)
BOUNDARIES = {"before_write": 71, "before_commit": 72, "after_commit": 73}


def stream(short):
    config = CONFIG
    if short:
        config = replace(CONFIG, quantity=".05", short=Levels(None, 94000))
    stop = 105000 if short else 96000
    return config, [
        MARK, signal(short, price=100000), ("advance", 20),
        quote(215, 100000, "bid" if short else "ask", ".0625"),
        Mark("update", C, 219, 220, "100010.00"), ("advance", 220),
        Settlement("payment", C, 230, 230, "-.25"), trade(300, stop),
        quote(500, stop, "ask" if short else "bid", ".0625", name="exit"),
        ("conclude", 500),
    ]


def main():
    path, side, number, target = sys.argv[1:]
    seq = int(number)

    def crash(boundary):
        if boundary == target:
            print(side, seq, boundary, flush=True)
            os._exit(BOUNDARIES[boundary])

    with RunJournal.open(path, _test_hook=crash) as j:
        j.resume(seq-1)
        send(j, seq, stream(side == "short")[1][seq-1])
    raise AssertionError("requested boundary was never reached")


if __name__ == "__main__":
    main()
