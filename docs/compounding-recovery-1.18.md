# Task 1.18 — End-to-end compounding and recovery

Status: accepted by the owner on 2026-12-26 with its documented limitations. Published on `main` as `3fbb3aa`; the authorization for
that one push is used and has expired. The first independent review ended with FAIL, the second one, of the corrected tests, with PASS
(see Results). Project-authored specification; all values are synthetic.

## Purpose and scope

Permanent tests that run two trades end to end through the offline 1× replay with `PreTrade` and `consecutive`, without `reversals`.
The balance of the second trade always comes from the simulated fills of the first one. The tests are in
`tests/research/test_compounding.py`. No scenario showed a defect, so the engine is unchanged and run files of `34373db` stay readable.

Out of scope: new features and settings, known test gaps of earlier tasks that these scenarios do not touch.

## Compounding

10,000 USDT, Day, risk 2.5%, request 0.10 BTC, step 0.0001, zero costs, every entry at 100,000, stop 4% away: 96,000 for a long,
104,000 for a short. Trade 1 is a long, budget 250, 0.0625 BTC, filled at 220. The run is closed and opened again after its exit.

| Trade 1 ends at 500 | Cash | Next budget | Trade 2, filled at 60,220 |
|---|---|---|---|
| Close request at 300, bid 132,000 | 12,000 | 300 | 0.0750 BTC long, stop 96,000; or short, stop 104,000 |
| Trade at the stop of 96,000 at 300, first eligible bid 68,000 | 8,000 | 200 | 0.0500 BTC long, stop 96,000; or short, stop 104,000 |

The mirrored first short (close at an ask of 68,000; stop at 104,000 with an ask of 132,000) gives the same amounts.

## Direction after a closed trade

The external check of Task 1.17 as a permanent test. Request 0.05 BTC, fee 0.05%, stops 98,000 and 102,000, so that the risk budget
does not reduce the size. Trade 1 opens at 100,000 and closes on a request at 101,200 (a short at 98,800). The second candle closes
at 100,000. At 60,215 come an ask of 100,010 and a bid of 99,990.

| Second candle opens at | Direction | Trade 2 | Fee |
|---|---|---|---|
| 100,200 (red) | `"long"` | buys 0.05 at 100,010 | 2.50025 |
| 99,800 (green) | `"short"` | sells 0.05 at 99,990 | 2.49975 |
| 100,200 (red) | none | sells 0.05 at 99,990 | 2.49975 |
| 99,800 (green) | none | buys 0.05 at 100,010 | 2.50025 |

| Trade 1 | Its fees | Cash after it | Cash after a long, a short trade 2 |
|---|---|---|---|
| long | 2.50, 2.53 | 10,054.97 | 10,052.46975; 10,052.47025 |
| short | 2.50, 2.47 | 10,055.03 | 10,052.52975; 10,052.53025 |

Always exactly three fills, also if every record is delivered twice and if the run is opened again before every call.

## Recovery

Two runs from the table of compounding, both with a direction that contradicts the second candle: the win with a long on a red
candle, and the loss with a short on a green one. The process ends abruptly in the call that closes trade 1, and in separate runs
in the call that fills the second entry:
- before the write: after reopening, the call has not happened. Trade 1 is still open with its stop and its pending exit, or the
  second entry is still pending;
- after the commit, before the acknowledgment: after reopening, the call has happened once.

The call is then sent again with its number, and the rest of the stream follows. After reopening and after every call the cash, ledger,
quantity, direction, pending orders, protection and trace equal those of an uninterrupted run, and nothing happens twice. The
complete live state of the run is compared, not only what the file and the public properties show. So a pending entry order or a
wrong direction for the stop would be noticed also after the last call.

All 568 existing tests pass unchanged.

## Coverage of A4 and A11

Only what these tests demonstrate, in the offline synthetic replay at 1×:
- **A11**: the size of a second trade follows from the equity that the replay itself has settled, after one win and after one loss,
  for both sides, up to the actual fill and the active stop, also after a restart between the trades.
- **A4**: an abrupt process exit in the call of the first close and in that of the second entry, before the write and after the commit.
  Position, cash, orders and protection are recovered, and no fill is repeated.

The rest of both tests stays open.

## Results

Python 3.12.10.

- **Tests**: 571 pass in a clean copy: the 568 existing ones unchanged and 3 new. Separately, full discovery keeps the same 602
  failure entries of the experimental replay.
- **Separate checks by Claude, not part of the repository**:
  - the numbers of the compounding table in 16 runs with own streams, for both sides of both trades, with and without an explicit
    direction. 152 abrupt exits with an own crash process, before the write and after the commit: in all runs at the first close and
    at the second entry, in four of them at every call. The complete live state always equalled that of the uninterrupted run;
  - 40 wrong engines. The new tests notice 39. The other one adds paid fees back when it sizes; a test of Task 1.13 notices it;
  - four of the 22 original test gaps of Task 1.17 now have permanent tests: a direction ignored for ordinary entries in consecutive
    runs, there only without `reversals`, after a closed trade, or with fees. The list of Task 1.17 stays as recorded.
- **Correction**: one of the two allowed runs, in the new tests only. It added the comparison of the complete live state.
- **Independent reviews** (fresh Critical sessions, read-only). Their verdicts stay as recorded. The sandbox blocked 91 tests that
  need real files, the three new ones among them; they pass in a clean copy outside it.
  - The first, FAIL: the recovery test did not notice a live state that was wrong after the last call. Examples are an entry order
    armed again by the repeated call, and a wrong direction in use after opening the run. The engine was right. Claude reproduced both.
  - The second, of the corrected tests, PASS, with one minor finding, which is kept as a limit: the candle ranges below.
- **Known test gaps**: the reviews named ten wrong engines in these scenarios that the new tests do not notice. Earlier tests notice five
  of them. No test notices these five; the engine is right in them:
  - a stop filled far beyond its level that records the trade instead of the quote as its source;
  - the recheck of the second entry with the opening equity after a loss, or without a recheck if there are fees and the request was
    not reduced;
  - with fees, the second size from the opening cash if the request is not reduced;
  - the direction ignored only without fees and with a request of 0.05 BTC.

## External verification before the push

Required by the owner and passed on 2026-12-26, on an export of the committed files. It is not an automated test and is separate from
the results above.

In the loss cases the second candle was widened to include the stop trade of trade 1: a low of 96,000 after a first long, a high of
104,000 after a first short. This changed no execution or accounting outcome: the three tests passed, and 152 abrupt exits recovered
identically. The committed fixtures are unchanged, so the last limit below stays, as do the five test gaps. A4 and A11 remain partially covered.

## Limits

- Two trades, one win or one loss, zero costs in the compounding table. Nothing is shown about longer series, leverage or real data.
- The process ends abruptly, but the computer does not: safety against power loss is not tested. There are no exchange orders and no
  reconciliation.
- The comparison of the live state uses the serialization of the journal, which does not see differences of type only
  (`docs/run-recovery-1.4.md`, Limits).
- The trade at the stop of trade 1 lies in the minute of the second candle but outside its range. The replay does not compare them
  without a gap, and no result depends on it.
