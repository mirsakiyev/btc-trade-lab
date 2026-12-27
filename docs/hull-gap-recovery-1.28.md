# Task 1.28 — Hull Suite: recovery from one gap

Status: accepted by the owner on 2026-12-27, including the seven approved decisions and all documented limitations. Published on `main` as
`067e2bd` on the same day with one normal fast-forward push, whose authorization is used and has expired. The first independent review ended with
FAIL, the second one, of the final version, with PASS (see Results). Project-authored specification; all values are synthetic.

## Purpose and interface

The offline Hull Suite simulation (`docs/hull-replay-1.25.md`) can recover from one declared gap in the market data, while the account is flat or
with an open long position:

`run_hull_suite(run_id, config, opening_cash, minutes, market, *, recovery=())`

`recovery` is a list or tuple with one `GapStart`, one `GapEnd` and one `Backfill`, as for `run_supertrend_trades`. Without it nothing changes.
Both strategies share the private preparation of the records in `btclab/supertrend_replay.py`. The replay, its journal, the ledger and the behavior
of the SuperTrend simulations do not change. The strategy stays inactive.

## Rules

The rules of `docs/gap-recovery-1.26.md` (flat account) and `docs/open-gap-recovery-1.27.md` (open position) apply with these differences:

1. **Candles.** The 4h candles, the HMA and its comparisons are calculated from all minutes together, including the repaired ones, with the real
   times of arrival. An instruction waits until all minutes that it needs have arrived.
2. **Missed instructions.** An instruction that arrives from the start of the gap to the end of the recovery is never carried out, also not later.
   A buy is recorded as `MISSED` (`GAP` or `RECOVERING`), a sell as `SKIPPED` (`RECOVERING`, or `FLAT` without a position); in an account that is
   already frozen the reason can be `UNRESOLVED`. A skipped sell has no effect: the position and its stop are treated as if there had been no
   sell. There are no shorts and no reversals.
3. **Resuming.** Hull Suite repeats its instructions, so the next candle can give the same one again. Unless the account is frozen, it is treated
   as usual.
4. **Identity.** IDs that begin with `hull:` are refused in `recovery` and in the repaired minutes too, in place of `supertrend:`.

## Example

The account of Task 1.25, but with a request of 0.0965 BTC and an allowance of 12.34 USDT per BTC. Times are UTC on 2024-03-11. Before 04:00 there
are 62 candles at 100,000. The next closes are 100,479 at 08:00, 98,510 at 12:00, 98,700 at 16:00 and 104,000 at 20:00. They give a buy, a sell,
a sell and a buy.

| UTC | Event | Cash |
|---|---|---|
| 08:00:00.210 | entry of 0.0965 BTC at 100,470, fee 4.8476775, fallback stop 98,000 | 9,995.1523225 |
| 10:00:00 | payment −1.20 | 9,993.9523225 |
| 11:57:00 | `GapStart`; the minutes 11:57 and 11:58 are missing | |
| 11:59:00 | `GapEnd` | |
| 11:59:10 | payment +0.80, effective 11:57:30: waits for the repair | |
| 11:59:20 | payment −0.50, effective now: waits for the repair | |
| 12:00:01 | `Backfill` with both minutes. The candle of 08:00 to 12:00 gives a sell: `SKIPPED` (`RECOVERING`), although quotes are there | see below |

The minute 11:58 decides what follows at 12:00:01. The minute 11:57 stays at 98,700 or above.

| Minute 11:58, open/high/low/close | 98,800/98,800/98,500/98,600 | 98,800/98,800/98,000/98,300 | 97,500/98,400/97,400/98,300 |
|---|---|---|---|
| Outcome | position and stop stay | stop, reference 98,000 | stop, reference 97,500 |
| Estimated exit, fee | | 97,987.6, 4.7279017 | 97,487.6, 4.7037767 |
| Payments posted at 12:00:01 | +0.80 and −0.50 | +0.80 | +0.80 |
| Cash at 12:00:01 | 9,994.2523225 | 9,750.4728208 | 9,702.2469458 |
| Sell at 16:00:00 | exit at 98,690 at 16:00:00.200, fee 4.7617925 | `SKIPPED` (`FLAT`) | `SKIPPED` (`FLAT`) |
| Cash afterwards | 9,817.72053 | 9,750.4728208 | 9,702.2469458 |
| Buy at 20:00:00, entry at 103,990 at 20:00:00.210 | 0.0943 BTC, stop 101,512.4 | 0.0937 BTC, stop 101,513.7 | 0.0932 BTC, stop 101,512.7 |
| Risk budget of this buy | 245.44301325 | 243.76182052 | 242.556173645 |
| Cash after its fee | 9,812.8174015 | 9,745.6008893 | 9,697.4010118 |

The payment of −0.50 takes effect after the minute of the estimated exits, so it is posted only if the position stays.

## Results

- Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed). The first fresh Critical inspect review ended with FAIL on 2026-12-27 with one
  minor finding that affected two documents: `docs/hull-replay-1.25.md` and `PROJECT_STATE.md` still said that every stop of Hull Suite needs a
  `Trade` record. It found no error in the modules or the tests
  and calculated the example with the same numbers. The first of the two allowed corrections changed only documents. The second fresh
  review, of the complete result, ended with PASS on the same day without a finding.
- 738 supported tests pass in a clean copy: the 725 earlier ones, unchanged, and 13 new. The experimental replay (not published, not part of the
  supported tests) keeps the same 602 failure entries.
- The example was calculated independently with fractions, also the HMA, and agrees in every number.
- A separate simulator with its own HMA agrees in 1,364 random runs on 50 histories. In 547 of these runs a long was open when the gap started: 133
  times it survived the recovery, 210 times an estimated exit was booked, and 204 times the account was frozen. 111 sells with an open long and 374
  buys were missed, and none of them traded.
- Without `recovery`, the results and errors of `9a65873` are unchanged in 27 random calls of Hull Suite. Those of both SuperTrend simulations are
  unchanged in 1,200 calls, 800 of them with a gap.
- The engine version is unchanged. Run files of the three example cases, written by `9a65873` up to 11:58, open and end in the same state.
- The new tests do not notice at least 30 wrong variants, each in calls with a gap; the exact total is not confirmed. The function is right in these
  cases:
  - refused: another contract than `BTC`, a gap of more than an hour, more than two repaired minutes, repaired minutes without a volume, two
    repaired minutes with a touch, a gap after a completed trade, an account that is already frozen when the gap starts, a repair
    that also contains minutes beside the gap;
  - accepted: an ID that begins with `hull:` on the `GapEnd` or the `Backfill`;
  - settings fixed at the values of the tests: allowance, fee, delays, age of quotes, deadline, maintenance rate, quantity step, tick, quantity,
    opening balance;
  - ignored: payments after the recovery, payments of zero, last trades during the recovery, marks between the end of the gap and the repair,
    withdrawn quotes, quotes for less than 1 BTC, a missed buy while a long is open, a sell in the millisecond of the `GapStart`, a
    sell that waits only for a repaired minute of an earlier candle, a buy of the candle with the gap if the repair came before its end.

## Limits

- One gap and one repair, long only, only offline. More gaps, partial fills and simulated liquidation are not covered. A restart of the process
  follows in Task 1.30 (`docs/hull-restart-1.30.md`).
  This is not a complete recovery from gaps.
- The limits of Tasks 1.26 and 1.27 on the repair, on estimated exits and on a frozen account also hold here.
- A skipped sell can leave the long position open for four more hours or longer. Until then only its stop protects it.
- A last trade that contradicts a live minute during the recovery is noticed only if a buy carries that minute. With a sell it counts as an
  ordinary trade, as without a gap. A last trade that contradicts a repaired minute always refuses the call.
- No permanent test covers a margin breach of Hull Suite during the recovery. Both reviews checked it separately: the account freezes.
- No parity with TradingView is claimed; the signal comparison (A9) is open. All values are synthetic and say nothing about profitability.
