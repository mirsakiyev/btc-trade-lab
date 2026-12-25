"""Seal the current millisecond and exit abruptly at one journal boundary."""

import os
import sys

from btclab.research import RunJournal
from .pretrade_crash_child import BOUNDARIES


def main():
    path, number, target = sys.argv[1:]

    def crash(boundary):
        if boundary == target:
            print(number, boundary, flush=True)
            os._exit(BOUNDARIES[boundary])

    with RunJournal.open(path, _test_hook=crash) as j:
        j.resume(int(number)-1)
        j.advance(int(number), j.clock)
    raise AssertionError("requested boundary was never reached")


if __name__ == "__main__":
    main()
