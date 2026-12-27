"""Interrupt a single numbered call or report the completed simulation."""

import os
import sys
from pathlib import Path
from unittest.mock import patch

from btclab.research import RunJournal
from btclab.research.journal import _dump
from btclab.supertrend_restart import resume_supertrend_trades, start_supertrend_trades


EXIT = 73
SUPER_TREND = start_supertrend_trades, resume_supertrend_trades


def interrupt(path, data, number, boundary, stop, functions=SUPER_TREND):
    """Inject the failure through the journal, including on an already committed prefix."""
    start = not path.exists()
    create, resume = functions
    simulate = create if start else resume
    method = "create" if start else "open"
    factory = getattr(RunJournal, method)

    def hook(name):
        if name == boundary and journal.sequence + 1 == number:
            stop()

    def attach(*args):
        nonlocal journal
        journal = factory(*args, _test_hook=hook)
        return journal

    journal = None
    with patch.object(RunJournal, method, attach), simulate(path, **data):
        raise AssertionError("requested boundary was never reached")


def main():
    file, case, *target = sys.argv[1:]
    path = Path(file)
    if case == "hull":
        from btclab.hull_restart import resume_hull_suite, start_hull_suite
        from tests.test_hull_restart import example

        data = example()
        functions = start_hull_suite, resume_hull_suite
    else:
        from tests.test_supertrend_restart import gap, trades

        data = {"gap": gap, "trades": trades}[case]()
        functions = SUPER_TREND
    if target:
        number, boundary = target

        def crash():
            print(number, boundary, flush=True)
            os._exit(EXIT)

        interrupt(path, data, int(number), boundary, crash, functions)
    else:
        _, resume = functions
        with resume(path, **data) as journal:
            journal.advance(journal.sequence + 1, journal.clock)
            print(_dump((journal.run_id, journal.sequence, vars(journal._run._state))))


if __name__ == "__main__":
    main()
